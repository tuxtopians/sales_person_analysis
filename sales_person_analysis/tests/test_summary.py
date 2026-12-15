# Copyright (c) 2026, Savad Ibrahim and Contributors
# License: MIT

from __future__ import annotations

from io import BytesIO

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_months, cint, flt, getdate, today
from openpyxl import load_workbook

from sales_person_analysis.api.analysis import get_customer_wise_sales
from sales_person_analysis.api.summary import export_month_on_month, get_sales_person_summary
from sales_person_analysis.constants import MAX_EXPORT_FILENAME
from sales_person_analysis.tests import utils as tu


class TestSalesPersonSummary(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = tu.company()
		cls._previous_company_default = tu.current_user_company()
		if cls.company:
			frappe.defaults.set_user_default("company", cls.company)
			frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		if getattr(cls, "company", None):
			tu.restore_user_company(getattr(cls, "_previous_company_default", None))
			frappe.db.commit()
		super().tearDownClass()

	def _require_setup(self):
		if not self.company:
			self.skipTest("No company configured")
		item, customer_name = tu.first_item_and_customer()
		if not item or not customer_name:
			self.skipTest("Need Item and Customer")
		customer = tu.ensure_customer("_SPA Summary Customer")
		return item, customer

	def _filters(self, **extra):
		filters = {
			"doctype": "Sales Invoice",
			"year": getdate().year,
			"page": 1,
			"page_size": 50,
		}
		filters.update(extra)
		return filters

	def test_year_required(self):
		with self.assertRaises(frappe.ValidationError):
			get_sales_person_summary({"doctype": "Sales Invoice"})

	def test_team_counts_shared_document_once(self):
		item, customer = self._require_setup()
		person_a = tu.ensure_sales_person("_SPA Summary A")
		person_b = tu.ensure_sales_person("_SPA Summary B")
		posting_date = today()
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=400,
			sales_persons=[person_a, person_b],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si.name))
		amount = flt(si.base_grand_total)
		year = getdate(posting_date).year
		filters = self._filters(year=year, sales_persons=[person_a, person_b])

		team = get_sales_person_summary(filters)
		self.assertAlmostEqual(flt(team["actual"]), amount, places=2)
		self.assertGreaterEqual(cint_docs(team, person_a) + cint_docs(team, person_b), 2)

		person_a_summary = get_sales_person_summary({**filters, "sales_persons": [person_a]})
		person_b_summary = get_sales_person_summary({**filters, "sales_persons": [person_b]})
		table_a = get_customer_wise_sales({**filters, "sales_persons": [person_a]})
		table_b = get_customer_wise_sales({**filters, "sales_persons": [person_b]})
		self.assertAlmostEqual(flt(person_a_summary["actual"]), flt(table_a["grand_total"]), places=2)
		self.assertAlmostEqual(flt(person_b_summary["actual"]), flt(table_b["grand_total"]), places=2)
		self.assertAlmostEqual(flt(person_a_summary["actual"]), amount, places=2)
		self.assertAlmostEqual(flt(person_b_summary["actual"]), amount, places=2)
		self.assertEqual(person_a_summary["view"], "person")
		self.assertEqual(person_a_summary["sales_person"], person_a)

		by_name = {row["sales_person"]: row for row in team["people"]}
		self.assertAlmostEqual(flt(by_name[person_a]["actual"]), amount, places=2)
		self.assertAlmostEqual(flt(by_name[person_b]["actual"]), amount, places=2)
		self.assertLess(
			abs(flt(team["actual"]) - amount),
			0.02,
			"team actual must not double-count a two-person invoice",
		)

	def test_targets_use_monthly_distribution(self):
		item, customer = self._require_setup()
		person = tu.ensure_sales_person("_SPA Summary Target")
		posting_date = today()
		fiscal_year = tu.fiscal_year_on(posting_date)
		if not fiscal_year:
			self.skipTest("Need a Fiscal Year covering today")
		distribution = tu.ensure_monthly_distribution("_SPA Summary Dist", fiscal_year)
		tu.set_sales_person_targets(
			person,
			[
				{
					"fiscal_year": fiscal_year,
					"target_amount": 1200,
					"distribution_id": distribution,
				}
			],
		)
		self.addCleanup(lambda: tu.set_sales_person_targets(person, []))
		year = getdate(posting_date).year
		month_abbr = posting_date[5:7]
		month_names = {
			"01": "Jan",
			"02": "Feb",
			"03": "Mar",
			"04": "Apr",
			"05": "May",
			"06": "Jun",
			"07": "Jul",
			"08": "Aug",
			"09": "Sep",
			"10": "Oct",
			"11": "Nov",
			"12": "Dec",
		}
		month = month_names[month_abbr]
		summary = get_sales_person_summary(
			self._filters(year=year, sales_persons=[person], months=[month])
		)
		self.assertAlmostEqual(flt(summary["target"]), 100.0, places=2)
		self.assertEqual(len(summary["months"]), 1)
		self.assertAlmostEqual(flt(summary["months"][0]["target"]), 100.0, places=2)
		month_num = cint(month_abbr)
		self.assertTrue(summary["people"])
		self.assertAlmostEqual(flt(summary["people"][0]["target_by_month"][month_num]), 100.0, places=2)

	def test_item_group_chip_falls_back_to_overall_target(self):
		item, customer = self._require_setup()
		other = tu.second_item_different_group(item.item_group) or _ensure_other_group_item(item.item_group)
		if not other:
			self.skipTest("Need a second item group")
		person = tu.ensure_sales_person("_SPA Summary IG")
		posting_date = today()
		fiscal_year = tu.fiscal_year_on(posting_date)
		if not fiscal_year:
			self.skipTest("Need a Fiscal Year covering today")
		distribution = tu.ensure_monthly_distribution("_SPA Summary Dist", fiscal_year)
		tu.set_sales_person_targets(
			person,
			[
				{
					"item_group": item.item_group,
					"fiscal_year": fiscal_year,
					"target_amount": 2400,
					"distribution_id": distribution,
				},
				{
					"fiscal_year": fiscal_year,
					"target_amount": 1200,
					"distribution_id": distribution,
				},
			],
		)
		self.addCleanup(lambda: tu.set_sales_person_targets(person, []))
		year = getdate(posting_date).year
		matched = get_sales_person_summary(
			self._filters(year=year, sales_persons=[person], item_groups=[item.item_group])
		)
		fallback = get_sales_person_summary(
			self._filters(year=year, sales_persons=[person], item_groups=[other.item_group])
		)
		overall = get_sales_person_summary(self._filters(year=year, sales_persons=[person]))
		self.assertAlmostEqual(flt(matched["target"]), 2 * flt(overall["target"]), places=2)
		self.assertAlmostEqual(flt(fallback["target"]), flt(overall["target"]), places=2)
		self.assertGreater(flt(overall["target"]), 0)

	def test_january_compares_with_previous_december(self):
		item, customer = self._require_setup()
		person = tu.ensure_sales_person("_SPA Summary MoM")
		this_year = getdate().year
		january = f"{this_year}-01-15"
		december = add_months(january, -1)
		if tu.fiscal_year_on(january) is None:
			self.skipTest("Need a Fiscal Year covering January")
		_ensure_fiscal_year(december)
		jan_si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=january,
			qty=1,
			rate=80,
			sales_persons=[person],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", jan_si.name))
		dec_si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=december,
			qty=1,
			rate=50,
			sales_persons=[person],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", dec_si.name))
		summary = get_sales_person_summary(
			self._filters(year=this_year, sales_persons=[person], months=["Jan"])
		)
		self.assertEqual(len(summary["months"]), 1)
		row = summary["months"][0]
		self.assertEqual(row["month"], 1)
		self.assertEqual(row["previous_month"], 12)
		self.assertEqual(row["previous_year"], this_year - 1)
		self.assertAlmostEqual(flt(row["actual"]), flt(jan_si.base_grand_total), places=2)
		self.assertAlmostEqual(flt(row["previous_actual"]), flt(dec_si.base_grand_total), places=2)
		self.assertAlmostEqual(
			flt(row["change"]),
			flt(jan_si.base_grand_total) - flt(dec_si.base_grand_total),
			places=2,
		)

	def test_person_by_month_splits_january_and_february(self):
		item, customer = self._require_setup()
		person = tu.ensure_sales_person("_SPA Summary Pivot")
		this_year = getdate().year
		january = f"{this_year}-01-15"
		february = f"{this_year}-02-15"
		_ensure_fiscal_year(january)
		_ensure_fiscal_year(february)
		jan_si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=january,
			qty=1,
			rate=80,
			sales_persons=[person],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", jan_si.name))
		feb_si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=february,
			qty=1,
			rate=120,
			sales_persons=[person],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", feb_si.name))
		summary = get_sales_person_summary(
			self._filters(year=this_year, sales_persons=[person], months=["Jan", "Feb"])
		)
		self.assertTrue(summary["people"])
		by_month = summary["people"][0]["by_month"]
		self.assertAlmostEqual(flt(by_month[1]), flt(jan_si.base_grand_total), places=2)
		self.assertAlmostEqual(flt(by_month[2]), flt(feb_si.base_grand_total), places=2)

	def test_customer_filter_limits_summary_actual(self):
		item, _customer = self._require_setup()
		person = tu.ensure_sales_person("_SPA Summary Customer Filter")
		customer_a = tu.ensure_customer("_SPA Summary Filter A")
		customer_b = tu.ensure_customer("_SPA Summary Filter B")
		posting_date = today()
		si_a = tu.make_si(
			company_name=self.company,
			customer=customer_a,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=120,
			sales_persons=[person],
		)
		si_b = tu.make_si(
			company_name=self.company,
			customer=customer_b,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=80,
			sales_persons=[person],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si_a.name))
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si_b.name))
		filters = self._filters(
			year=getdate(posting_date).year,
			sales_persons=[person],
			customers=[customer_a],
		)
		summary = get_sales_person_summary(filters)
		self.assertAlmostEqual(flt(summary["actual"]), flt(si_a.base_grand_total), places=2)
		self.assertEqual(cint_docs(summary, person), 1)
		table = get_customer_wise_sales({**filters, "group_by": "Invoice"})
		self.assertAlmostEqual(flt(summary["actual"]), flt(table["grand_total"]), places=2)
		unfiltered = get_sales_person_summary({**filters, "customers": []})
		self.assertAlmostEqual(
			flt(unfiltered["actual"]),
			flt(si_a.base_grand_total) + flt(si_b.base_grand_total),
			places=2,
		)
		by_argument = get_sales_person_summary({**filters, "customers": []}, customers=[customer_a])
		self.assertAlmostEqual(flt(by_argument["actual"]), flt(si_a.base_grand_total), places=2)
		display_name = "AL NATHIR COMPUTER FOR IMPORT"
		frappe.db.set_value("Sales Invoice", si_a.name, "customer_name", display_name)
		by_name = get_sales_person_summary({**filters, "customers": [display_name]})
		self.assertAlmostEqual(flt(by_name["actual"]), flt(si_a.base_grand_total), places=2)

	def test_month_on_month_excel_matches_person_months(self):
		item, customer = self._require_setup()
		person = tu.ensure_sales_person("_SPA MoM Export")
		this_year = getdate().year
		january = f"{this_year}-01-15"
		february = f"{this_year}-02-15"
		_ensure_fiscal_year(january)
		_ensure_fiscal_year(february)
		jan_si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=january,
			qty=1,
			rate=80,
			sales_persons=[person],
		)
		feb_si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=february,
			qty=1,
			rate=120,
			sales_persons=[person],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", jan_si.name))
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", feb_si.name))
		filters = self._filters(year=this_year, sales_persons=[person], months=["Jan", "Feb"])
		export_month_on_month(filters)
		filename = frappe.response["filename"]
		self.assertEqual(filename, f"SPA_Month_on_Month_{this_year}.xlsx")
		self.assertLessEqual(len(filename), MAX_EXPORT_FILENAME)
		content = frappe.response["filecontent"]
		self.assertTrue(isinstance(content, bytes | bytearray) and content[:2] == b"PK")
		sheet = load_workbook(BytesIO(content)).active
		headers = [sheet.cell(1, col).value for col in range(1, sheet.max_column + 1)]
		self.assertEqual(headers[0], "Sales Person")
		self.assertIn("Jan", headers)
		self.assertIn("Feb", headers)
		self.assertEqual(headers[-2], "Total")
		self.assertEqual(sheet.cell(2, 1).value, person)
		jan_col = headers.index("Jan") + 1
		feb_col = headers.index("Feb") + 1
		self.assertAlmostEqual(flt(sheet.cell(2, jan_col).value), flt(jan_si.base_grand_total), places=2)
		self.assertAlmostEqual(flt(sheet.cell(2, feb_col).value), flt(feb_si.base_grand_total), places=2)
		self.assertAlmostEqual(
			flt(sheet.cell(2, len(headers) - 1).value),
			flt(jan_si.base_grand_total) + flt(feb_si.base_grand_total),
			places=2,
		)
		self.assertEqual(sheet.cell(3, 1).value, "Total")

	def test_guest_cannot_call_without_permission(self):
		frappe.set_user("Guest")
		try:
			with self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
				get_sales_person_summary({"doctype": "Sales Invoice", "year": getdate().year})
		finally:
			frappe.set_user("Administrator")


def _ensure_other_group_item(exclude_group: str):
	group = frappe.db.get_value(
		"Item Group",
		{"name": ["!=", exclude_group], "is_group": 0},
		"name",
		order_by="name asc",
	) or frappe.db.get_value("Item Group", {"name": ["!=", exclude_group]}, "name")
	if not group:
		return None
	existing = frappe.db.get_value(
		"Item",
		{"item_code": "_SPA Summary Other Item"},
		["name", "item_group"],
		as_dict=True,
	)
	if existing:
		return existing
	uom = frappe.db.get_value("UOM", {"enabled": 1}, "name") or "Nos"
	doc = frappe.get_doc(
		{
			"doctype": "Item",
			"item_code": "_SPA Summary Other Item",
			"item_name": "_SPA Summary Other Item",
			"item_group": group,
			"stock_uom": uom,
			"is_sales_item": 1,
			"is_stock_item": 0,
		}
	)
	doc.insert(ignore_permissions=True)
	return frappe._dict(name=doc.name, item_group=doc.item_group)


def _ensure_fiscal_year(posting_date: str) -> str | None:
	existing = tu.fiscal_year_on(posting_date)
	if existing:
		return existing
	day = getdate(posting_date)
	name = str(day.year)
	if frappe.db.exists("Fiscal Year", name):
		return name
	doc = frappe.get_doc(
		{
			"doctype": "Fiscal Year",
			"year": name,
			"year_start_date": f"{day.year}-01-01",
			"year_end_date": f"{day.year}-12-31",
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def cint_docs(summary, sales_person: str) -> int:
	row = next((r for r in summary.get("people") or [] if r["sales_person"] == sales_person), None)
	return int(row["document_count"]) if row else 0



# Copyright (c) 2026, Savad Ibrahim and Contributors
# License: MIT

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, getdate, today

from sales_person_analysis.api.dashboard import get_sales_person_dashboard
from sales_person_analysis.api.summary import get_sales_person_summary
from sales_person_analysis.tests import utils as tu


class TestSalesPersonDashboard(IntegrationTestCase):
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
		customer = tu.ensure_customer("_SPA Dashboard Customer")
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
			get_sales_person_dashboard({"doctype": "Sales Invoice"})

	def test_invoice_covers_customers_and_item_groups(self):
		item, customer = self._require_setup()
		person = tu.ensure_sales_person("_SPA Dashboard Person")
		posting_date = today()
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=2,
			rate=150,
			sales_persons=[person],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si.name))
		year = getdate(posting_date).year
		month = getdate(posting_date).month
		dash = get_sales_person_dashboard(
			self._filters(year=year, sales_persons=[person], dashboard_month=month)
		)
		self.assertEqual(dash["view"], "person")
		self.assertEqual(dash["sales_person"], person)
		self.assertEqual(dash["dashboard_month"], month)
		self.assertGreaterEqual(cint_safe(dash["customer_count"]), 1)
		self.assertAlmostEqual(flt(dash["period_actual"]), flt(si.base_grand_total), places=2)
		self.assertTrue(dash["customers"])
		self.assertEqual(dash["customers"][0]["customer"], customer)
		self.assertGreater(flt(dash["customers"][0]["amount"]), 0)
		self.assertTrue(dash["categories"])
		self.assertEqual(dash["categories"][0]["name"], item.item_group)
		self.assertTrue(dash["detail"])
		self.assertEqual(dash["detail"][0]["item_group"], item.item_group)
		self.assertAlmostEqual(flt(dash["qty"]), 2.0, places=2)
		self.assertIn("protect", dash["focus"])
		self.assertTrue(dash["focus"]["protect"])

		analysis_only = get_sales_person_summary(
			self._filters(year=year, sales_persons=[person], months=["Jan"] if month != 1 else ["Feb"])
		)
		dash_march = get_sales_person_dashboard(
			self._filters(
				year=year,
				sales_persons=[person],
				months=["Jan"] if month != 1 else ["Feb"],
				dashboard_month=month,
			)
		)
		self.assertEqual(len(analysis_only["months"]), 1)
		self.assertNotEqual(analysis_only["months"][0]["month"], month)
		self.assertEqual(dash_march["dashboard_month"], month)
		self.assertAlmostEqual(flt(dash_march["period_actual"]), flt(si.base_grand_total), places=2)

	def test_customer_filter_limits_dashboard(self):
		item, _customer = self._require_setup()
		person = tu.ensure_sales_person("_SPA Dashboard Customer Filter")
		customer_a = tu.ensure_customer("_SPA Dashboard Filter A")
		customer_b = tu.ensure_customer("_SPA Dashboard Filter B")
		posting_date = today()
		si_a = tu.make_si(
			company_name=self.company,
			customer=customer_a,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=140,
			sales_persons=[person],
		)
		si_b = tu.make_si(
			company_name=self.company,
			customer=customer_b,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=90,
			sales_persons=[person],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si_a.name))
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si_b.name))
		year = getdate(posting_date).year
		month = getdate(posting_date).month
		dash = get_sales_person_dashboard(
			self._filters(
				year=year,
				sales_persons=[person],
				dashboard_month=month,
				customers=[customer_a],
			)
		)
		self.assertAlmostEqual(flt(dash["period_actual"]), flt(si_a.base_grand_total), places=2)
		self.assertEqual(cint_safe(dash["customer_count"]), 1)
		self.assertEqual([row["customer"] for row in dash["customers"]], [customer_a])
		self.assertTrue(dash["detail"])
		self.assertTrue(all(row["customer"] == customer_a for row in dash["detail"]))
		by_argument = get_sales_person_dashboard(
			self._filters(year=year, sales_persons=[person], dashboard_month=month),
			customers=[customer_a],
		)
		self.assertAlmostEqual(flt(by_argument["period_actual"]), flt(si_a.base_grand_total), places=2)
		self.assertEqual([row["customer"] for row in by_argument["customers"]], [customer_a])
		display_name = "AL NATHIR COMPUTER FOR IMPORT"
		frappe.db.set_value("Sales Invoice", si_a.name, "customer_name", display_name)
		by_name = get_sales_person_dashboard(
			self._filters(
				year=year,
				sales_persons=[person],
				dashboard_month=month,
				customers=[display_name],
			)
		)
		self.assertAlmostEqual(flt(by_name["period_actual"]), flt(si_a.base_grand_total), places=2)
		self.assertEqual([row["customer"] for row in by_name["customers"]], [customer_a])

	def test_guest_cannot_call_without_permission(self):
		frappe.set_user("Guest")
		try:
			with self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
				get_sales_person_dashboard({"doctype": "Sales Invoice", "year": getdate().year})
		finally:
			frappe.set_user("Administrator")

	def test_own_only_rejects_other_sales_person(self):
		def reject(requested):
			requested = [name for name in (requested or []) if name]
			blocked = [name for name in requested if name != "_SPA Own Person"]
			if blocked:
				frappe.throw(
					frappe._("You are not permitted to view sales for {0}.").format(blocked[0]),
					frappe.PermissionError,
				)
			return requested or ["_SPA Own Person"]

		with patch(
			"sales_person_analysis.api.dashboard.enforce_sales_person_filter",
			side_effect=reject,
		):
			with self.assertRaises(frappe.PermissionError) as raised:
				get_sales_person_dashboard(
					self._filters(year=getdate().year, sales_persons=["_SPA Other Person"])
				)
			self.assertIn("_SPA Other Person", str(raised.exception))


def cint_safe(value) -> int:
	return int(value or 0)

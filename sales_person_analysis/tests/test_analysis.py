# Copyright (c) 2026, Savad Ibrahim and Contributors
# License: MIT

from __future__ import annotations

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, getdate, today

from sales_person_analysis.api.analysis import (
	_sales_order_amount_due_sql,
	export_customer_wise_sales,
	get_customer_wise_sales,
	get_filter_options,
	get_period_options,
	inclusive_line_amount,
)
from sales_person_analysis.api.period import week_of_month, week_of_month_sql
from sales_person_analysis.constants import MAX_EXPORT_FILENAME
from sales_person_analysis.tests import utils as tu


def _expected_item_amount(doc, item_code: str) -> float:
	"""VAT-inclusive amount for one saved item row, from stored tax rows."""
	item_doctype = "Sales Invoice Item" if doc.doctype == "Sales Invoice" else "Sales Order Item"
	row_name, net = frappe.db.get_value(
		item_doctype,
		{"parent": doc.name, "item_code": item_code},
		["name", "base_net_amount"],
	)
	return inclusive_line_amount(
		net,
		tu.customer_tax_amount(doc.name, doc.doctype, row_name),
		doc.base_net_total,
		tu.customer_tax_amount(doc.name, doc.doctype),
		doc.base_grand_total,
	)


class TestAnalysisAPI(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = tu.company()
		cls._previous_company_default = tu.current_user_company()
		if cls.company:
			frappe.defaults.set_user_default("company", cls.company)
			# setUpClass already committed. Commit again so a later rollback
			# cannot drop this default before the class finishes.
			frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		if getattr(cls, "company", None):
			tu.restore_user_company(getattr(cls, "_previous_company_default", None))
			# Class cleanup rolls back the open transaction afterwards.
			frappe.db.commit()
		super().tearDownClass()

	def _require_setup(self):
		if not self.company:
			self.skipTest("No company configured")
		item, customer = tu.first_item_and_customer()
		if not item or not customer:
			self.skipTest("Need Item and Customer")
		return item, customer

	def test_invalid_doctype(self):
		with self.assertRaises(frappe.ValidationError):
			get_customer_wise_sales({"doctype": "Purchase Invoice", "year": getdate().year})

	def test_invalid_group_by(self):
		with self.assertRaises(frappe.ValidationError):
			get_customer_wise_sales(
				{"doctype": "Sales Invoice", "year": getdate().year, "group_by": "Warehouse"}
			)

	def test_year_required(self):
		with self.assertRaises(frappe.ValidationError):
			get_customer_wise_sales({"doctype": "Sales Invoice"})

	def test_filters_as_json_string(self):
		if not self.company:
			self.skipTest("No company configured")
		result = get_customer_wise_sales(
			frappe.as_json({"doctype": "Sales Invoice", "year": 2099, "page": 1, "page_size": 5})
		)
		self.assertEqual(result["customer_count"], 0)

	def test_filter_options_si_and_so(self):
		if not self.company:
			self.skipTest("No company configured")
		for doctype in ("Sales Invoice", "Sales Order"):
			opts = get_filter_options(doctype)
			self.assertEqual(opts["company"], self.company)
			self.assertTrue(opts["currency"])
			self.assertIsInstance(opts["sales_persons"], list)
			self.assertIsInstance(opts["item_groups"], list)
			self.assertIn(getdate().year, opts["years"])
			self.assertEqual(opts["period"]["weeks"], [1, 2, 3, 4, 5, 6])
			self.assertEqual(opts["period"]["week_start"], 1)
			self.assertTrue(opts["period"].get("week_labels"))
			self.assertEqual(opts["invoiced"], 0)

	def test_filter_options_pending_delivery_for_both_doctypes(self):
		"""Year list uses the same delivery predicate as the report query."""
		if not self.company:
			self.skipTest("No company configured")
		for doctype in ("Sales Invoice", "Sales Order"):
			opts = get_filter_options(doctype, status="Pending", delivery_status="Pending")
			self.assertEqual(opts["status"], "Pending")
			self.assertEqual(opts["delivery_status"], "Pending")
			self.assertIn(getdate().year, opts["years"])

	def test_get_period_options_whitelist(self):
		opts = get_period_options(half="H1", quarter="Q3")
		self.assertEqual(opts["half"], "H1")
		self.assertEqual(opts["quarter"], "All")
		self.assertNotIn("Q3", opts["quarters"])
		self.assertEqual(opts["weeks"], [1, 2, 3, 4, 5, 6])

		labeled = get_period_options(half="H2", quarter="Q4", year=2026)
		self.assertEqual(labeled["week_labels"]["Oct"]["1"], "Week 1 (1-3 Oct)")
		self.assertEqual(labeled["week_labels"]["Oct"]["5"], "Week 5 (25-31 Oct)")
		self.assertNotIn("6", labeled["week_labels"]["Oct"])

	def test_empty_result_far_future_year(self):
		if not self.company:
			self.skipTest("No company configured")
		result = get_customer_wise_sales(
			{"doctype": "Sales Invoice", "year": 2099, "page": 1, "page_size": 20}
		)
		self.assertEqual(result["rows"], [])
		self.assertEqual(result["grand_total"], 0)
		self.assertEqual(result["customer_count"], 0)
		self.assertEqual(result["doctype"], "Sales Invoice")
		self.assertEqual(result["group_by"], "Customer")
		self.assertEqual(result["invoiced"], 0)

	def test_contradictory_period_empty(self):
		if not self.company:
			self.skipTest("No company configured")
		result = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"year": getdate().year,
				"half": "H1",
				"quarter": "Q3",
				"page": 1,
			}
		)
		self.assertEqual(result["customer_count"], 0)
		self.assertEqual(result["grand_total"], 0)

	def test_salesperson_no_double_count(self):
		item, customer = self._require_setup()
		sp_a = tu.ensure_sales_person("_SPA Cov A")
		sp_b = tu.ensure_sales_person("_SPA Cov B")
		posting_date = today()
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=1000,
			sales_persons=[sp_a, sp_b],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si.name))

		result = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"year": getdate(posting_date).year,
				"sales_persons": [sp_a, sp_b],
				"page": 1,
				"page_size": 100,
			}
		)
		amount = tu.amount_for_customer(result, customer)
		self.assertIsNotNone(amount)
		self.assertAlmostEqual(amount, flt(si.base_grand_total), places=2)

	def test_single_salesperson_match_any(self):
		item, customer = self._require_setup()
		sp_a = tu.ensure_sales_person("_SPA Cov SingleA")
		sp_b = tu.ensure_sales_person("_SPA Cov SingleB")
		posting_date = today()
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=250,
			sales_persons=[sp_a, sp_b],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si.name))

		for sp in (sp_a, sp_b):
			result = get_customer_wise_sales(
				{
					"doctype": "Sales Invoice",
					"year": getdate(posting_date).year,
					"sales_persons": [sp],
					"page": 1,
					"page_size": 100,
				}
			)
			self.assertAlmostEqual(
				tu.amount_for_customer(result, customer), flt(si.base_grand_total), places=2
			)

	def test_draft_excluded(self):
		item, customer = self._require_setup()
		sp = tu.ensure_sales_person("_SPA Cov Draft")
		posting_date = add_days(today(), -2)
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=777,
			sales_persons=[sp],
			submit=False,
		)
		self.addCleanup(
			lambda: frappe.delete_doc("Sales Invoice", si.name, force=True, ignore_permissions=True)
		)

		result = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"year": getdate(posting_date).year,
				"sales_persons": [sp],
				"page": 1,
				"page_size": 50,
			}
		)
		self.assertIsNone(tu.amount_for_customer(result, customer))
		pending = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"status": "Pending",
				"year": getdate(posting_date).year,
				"sales_persons": [sp],
				"page": 1,
				"page_size": 50,
			}
		)
		self.assertIsNone(tu.amount_for_customer(pending, customer))

	def test_payment_status_splits_invoices_and_orders(self):
		item, customer = self._require_setup()
		sp = tu.ensure_sales_person("_SPA Cov Payment")
		posting_date = add_days(today(), -2)
		unpaid = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=500,
			sales_persons=[sp],
		)
		partly = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=200,
			sales_persons=[sp],
		)
		paid = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=300,
			sales_persons=[sp],
		)
		frappe.db.set_value("Sales Invoice", partly.name, "outstanding_amount", flt(partly.grand_total) / 2)
		frappe.db.set_value("Sales Invoice", paid.name, "outstanding_amount", 0)

		open_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=400,
			sales_persons=[sp],
		)
		settled_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=150,
			sales_persons=[sp],
		)
		order_total = flt(settled_order.rounded_total) or flt(settled_order.grand_total)
		frappe.db.set_value("Sales Order", settled_order.name, "advance_paid", order_total)

		invoiced_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=80,
			sales_persons=[sp],
		)
		covering_invoice = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=80,
			sales_persons=[sp],
		)
		invoice_item = frappe.db.get_value("Sales Invoice Item", {"parent": covering_invoice.name}, "name")
		frappe.db.set_value("Sales Invoice Item", invoice_item, "sales_order", invoiced_order.name)
		frappe.db.set_value("Sales Invoice", covering_invoice.name, "outstanding_amount", 0)

		for name, doctype in (
			(unpaid.name, "Sales Invoice"),
			(partly.name, "Sales Invoice"),
			(paid.name, "Sales Invoice"),
			(covering_invoice.name, "Sales Invoice"),
			(open_order.name, "Sales Order"),
			(settled_order.name, "Sales Order"),
			(invoiced_order.name, "Sales Order"),
		):
			self.addCleanup(lambda n=name, dt=doctype: tu.cancel_and_delete(dt, n))

		filters = {
			"year": getdate(posting_date).year,
			"sales_persons": [sp],
			"page": 1,
			"page_size": 50,
		}

		def amount(doctype, status):
			result = get_customer_wise_sales({"doctype": doctype, "status": status, **filters})
			self.assertEqual(result["status"], status)
			return flt(tu.amount_for_customer(result, customer) or 0)

		invoice_pending = flt(unpaid.base_grand_total) + flt(partly.base_grand_total)
		invoice_paid = flt(paid.base_grand_total) + flt(covering_invoice.base_grand_total)
		self.assertAlmostEqual(amount("Sales Invoice", "Pending"), invoice_pending, places=2)
		self.assertAlmostEqual(amount("Sales Invoice", "Paid"), invoice_paid, places=2)
		self.assertAlmostEqual(amount("Sales Invoice", "All"), invoice_pending + invoice_paid, places=2)

		self.assertAlmostEqual(amount("Sales Order", "Pending"), flt(open_order.base_grand_total), places=2)
		self.assertAlmostEqual(
			amount("Sales Order", "Paid"),
			flt(settled_order.base_grand_total) + flt(invoiced_order.base_grand_total),
			places=2,
		)
		self.assertAlmostEqual(
			amount("Sales Order", "All"),
			flt(open_order.base_grand_total)
			+ flt(settled_order.base_grand_total)
			+ flt(invoiced_order.base_grand_total),
			places=2,
		)

	def test_delivery_status_splits_invoices_and_orders(self):
		_item, customer = self._require_setup()
		item = frappe.db.get_value(
			"Item",
			{"disabled": 0, "is_sales_item": 1, "is_stock_item": 1, "has_variants": 0},
			["name", "item_group"],
			as_dict=True,
		)
		if not item:
			self.skipTest("Need a stock Item")
		sp = tu.ensure_sales_person("_SPA Cov Delivery")
		posting_date = add_days(today(), -2)

		pending_invoice = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=2,
			rate=100,
			sales_persons=[sp],
		)
		delivered_invoice = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=50,
			sales_persons=[sp],
		)
		invoice_item = frappe.db.get_value("Sales Invoice Item", {"parent": delivered_invoice.name}, "name")
		frappe.db.set_value("Sales Invoice Item", invoice_item, "delivered_qty", 1)
		stock_invoice = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=25,
			sales_persons=[sp],
		)
		frappe.db.set_value("Sales Invoice", stock_invoice.name, "update_stock", 1)

		open_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=80,
			sales_persons=[sp],
		)
		frappe.db.set_value(
			"Sales Order",
			open_order.name,
			{"delivery_status": "Not Delivered", "per_delivered": 0, "skip_delivery_note": 0},
		)
		delivered_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=40,
			sales_persons=[sp],
		)
		frappe.db.set_value(
			"Sales Order",
			delivered_order.name,
			{"delivery_status": "Fully Delivered", "per_delivered": 100},
		)
		skip_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=15,
			sales_persons=[sp],
		)
		frappe.db.set_value(
			"Sales Order",
			skip_order.name,
			{"delivery_status": "Not Delivered", "per_delivered": 0, "skip_delivery_note": 1},
		)

		for name, doctype in (
			(pending_invoice.name, "Sales Invoice"),
			(delivered_invoice.name, "Sales Invoice"),
			(stock_invoice.name, "Sales Invoice"),
			(open_order.name, "Sales Order"),
			(delivered_order.name, "Sales Order"),
			(skip_order.name, "Sales Order"),
		):
			self.addCleanup(lambda n=name, dt=doctype: tu.cancel_and_delete(dt, n))

		filters = {
			"year": getdate(posting_date).year,
			"sales_persons": [sp],
			"page": 1,
			"page_size": 50,
		}

		def amount(doctype, delivery_status):
			result = get_customer_wise_sales(
				{"doctype": doctype, "delivery_status": delivery_status, **filters}
			)
			self.assertEqual(result["delivery_status"], delivery_status)
			return flt(tu.amount_for_customer(result, customer) or 0)

		invoice_pending = flt(pending_invoice.base_grand_total)
		invoice_delivered = flt(delivered_invoice.base_grand_total) + flt(stock_invoice.base_grand_total)
		self.assertAlmostEqual(amount("Sales Invoice", "Pending"), invoice_pending, places=2)
		self.assertAlmostEqual(amount("Sales Invoice", "Delivered"), invoice_delivered, places=2)
		self.assertAlmostEqual(amount("Sales Invoice", "All"), invoice_pending + invoice_delivered, places=2)

		self.assertAlmostEqual(amount("Sales Order", "Pending"), flt(open_order.base_grand_total), places=2)
		self.assertAlmostEqual(
			amount("Sales Order", "Delivered"),
			flt(delivered_order.base_grand_total) + flt(skip_order.base_grand_total),
			places=2,
		)

	def test_sales_invoice_pending_delivery_filter_runs(self):
		"""The reported Sales Invoice + delivery filter must not raise 1054.

		Both the customer count query and an item-level grouping use the same
		WHERE. Sales Order with the same filters still has to run.
		"""
		if not self.company:
			self.skipTest("No company configured")
		filters = {
			"status": "Pending",
			"delivery_status": "Pending",
			"year": 2026,
			"half": "All",
			"quarter": "All",
			"months": [],
			"weeks": [],
			"sales_persons": [],
			"item_groups": [],
			"page": 1,
			"page_size": 20,
		}
		for doctype in ("Sales Invoice", "Sales Order"):
			for group_by in ("Customer", "Item"):
				result = get_customer_wise_sales({"doctype": doctype, "group_by": group_by, **filters})
				self.assertEqual(result["doctype"], doctype)
				self.assertEqual(result["status"], "Pending")
				self.assertEqual(result["delivery_status"], "Pending")
				self.assertEqual(result["group_by"], group_by)
				self.assertIsInstance(result["rows"], list)
				self.assertGreaterEqual(result["customer_count"], 0)
				self.assertIn("payment_pending_total", result)
				self.assertIn("delivery_pending_total", result)
				for row in result["rows"]:
					self.assertIn("payment_pending", row)
					self.assertIn("delivery_pending", row)

		delivered_filters = {
			**filters,
			"doctype": "Sales Invoice",
			"group_by": "Customer",
			"delivery_status": "Delivered",
		}
		delivered = get_customer_wise_sales(delivered_filters)
		self.assertEqual(delivered["delivery_status"], "Delivered")
		self.assertIsInstance(delivered["rows"], list)
		self.assertIn("payment_pending_total", delivered)
		self.assertNotIn("delivery_pending_total", delivered)
		for row in delivered["rows"]:
			self.assertIn("payment_pending", row)
			self.assertNotIn("delivery_pending", row)

	def test_pending_value_is_the_open_balance_not_the_document_total(self):
		"""Payment Pending is what is still owed. Delivery Pending is what is still to ship."""
		_item, customer = self._require_setup()
		item = frappe.db.get_value(
			"Item",
			{"disabled": 0, "is_sales_item": 1, "is_stock_item": 1, "has_variants": 0},
			"name",
		)
		if not item:
			self.skipTest("Need a stock Item")
		sp = tu.ensure_sales_person("_SPA Pending Value")
		posting_date = add_days(today(), -2)
		invoice = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item,
			posting_date=posting_date,
			qty=2,
			rate=100,
			sales_persons=[sp],
		)
		outstanding = flt(invoice.grand_total) / 2
		frappe.db.set_value("Sales Invoice", invoice.name, "outstanding_amount", outstanding)
		invoice_item = frappe.db.get_value("Sales Invoice Item", {"parent": invoice.name}, "name")
		frappe.db.set_value("Sales Invoice Item", invoice_item, "delivered_qty", 1)
		invoice.reload()

		order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item,
			transaction_date=posting_date,
			qty=2,
			rate=80,
			sales_persons=[sp],
		)
		# Half the line qty is still to ship. per_delivered stays 0 so the
		# column has to use the line, not a percent of the order.
		frappe.db.set_value(
			"Sales Order",
			order.name,
			{"delivery_status": "Partly Delivered", "per_delivered": 0, "skip_delivery_note": 0},
		)
		order_item = frappe.db.get_value("Sales Order Item", {"parent": order.name}, "name")
		frappe.db.set_value("Sales Order Item", order_item, "delivered_qty", 1)
		order.reload()

		for name, doctype in ((invoice.name, "Sales Invoice"), (order.name, "Sales Order")):
			self.addCleanup(lambda n=name, dt=doctype: tu.cancel_and_delete(dt, n))

		filters = {
			"year": getdate(posting_date).year,
			"sales_persons": [sp],
			"page": 1,
			"page_size": 50,
		}

		def load(doctype, **extra):
			return get_customer_wise_sales({"doctype": doctype, **filters, **extra})

		def row_for(result):
			return next(row for row in result["rows"] if row["customer"] == customer)

		rate = flt(invoice.conversion_rate) or 1
		expected_payment = outstanding * rate
		expected_delivery = flt(invoice.base_grand_total) / 2
		payment = load("Sales Invoice", status="Pending", delivery_status="All")
		payment_row = row_for(payment)
		self.assertAlmostEqual(payment_row["amount"], flt(invoice.base_grand_total), places=2)
		self.assertAlmostEqual(payment_row["payment_pending"], expected_payment, places=2)
		self.assertAlmostEqual(payment["payment_pending_total"], expected_payment, places=2)
		self.assertNotIn("delivery_pending", payment_row)
		self.assertNotIn("delivery_pending_total", payment)
		self.assertLess(payment_row["payment_pending"], payment_row["amount"])

		delivery = load("Sales Invoice", status="All", delivery_status="Pending")
		delivery_row = row_for(delivery)
		self.assertAlmostEqual(delivery_row["delivery_pending"], expected_delivery, places=2)
		self.assertAlmostEqual(delivery["delivery_pending_total"], expected_delivery, places=2)
		self.assertNotIn("payment_pending", delivery_row)
		self.assertNotIn("payment_pending_total", delivery)

		by_item = load("Sales Invoice", status="All", delivery_status="Pending", group_by="Item")
		self.assertAlmostEqual(by_item["delivery_pending_total"], expected_delivery, places=2)

		both = load("Sales Invoice", status="Pending", delivery_status="Pending")
		both_row = row_for(both)
		self.assertAlmostEqual(both_row["payment_pending"], expected_payment, places=2)
		self.assertAlmostEqual(both_row["delivery_pending"], expected_delivery, places=2)

		settled_view = load("Sales Invoice", status="All", delivery_status="All")
		self.assertNotIn("payment_pending_total", settled_view)
		self.assertNotIn("delivery_pending_total", settled_view)
		self.assertNotIn("payment_pending", row_for(settled_view))
		self.assertNotIn("delivery_pending", row_for(settled_view))

		order_rate = flt(order.conversion_rate) or 1
		order_due = (flt(order.rounded_total) or flt(order.grand_total)) * order_rate
		order_delivery = flt(order.base_grand_total) / 2
		order_payment = load("Sales Order", status="Pending", delivery_status="All")
		order_payment_row = row_for(order_payment)
		self.assertAlmostEqual(order_payment_row["payment_pending"], order_due, places=2)
		self.assertNotIn("delivery_pending", order_payment_row)
		order_ship = load("Sales Order", status="All", delivery_status="Pending")
		self.assertAlmostEqual(row_for(order_ship)["delivery_pending"], order_delivery, places=2)
		self.assertAlmostEqual(order_ship["delivery_pending_total"], order_delivery, places=2)

	def test_delivery_pending_totals_only_undelivered_lines(self):
		"""Delivered lines drop out. The column is the remaining lines' value."""
		if not self.company:
			self.skipTest("No company configured")
		_item, customer = self._require_setup()
		item = frappe.db.get_value(
			"Item",
			{"disabled": 0, "is_sales_item": 1, "is_stock_item": 1, "has_variants": 0},
			"name",
		)
		if not item:
			self.skipTest("Need a stock Item")
		sp = tu.ensure_sales_person("_SPA Undelivered Lines")
		posting_date = add_days(today(), -2)
		order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item,
			transaction_date=posting_date,
			qty=1,
			rate=100000,
			sales_persons=[sp],
			extra_items=[{"item_code": item, "qty": 1, "rate": 30500}],
		)
		invoice = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item,
			posting_date=posting_date,
			qty=1,
			rate=80000,
			sales_persons=[sp],
			extra_items=[{"item_code": item, "qty": 1, "rate": 20000}],
		)
		order_lines = frappe.get_all(
			"Sales Order Item",
			filters={"parent": order.name},
			fields=["name", "item_code", "qty"],
			order_by="idx asc",
		)
		invoice_lines = frappe.get_all(
			"Sales Invoice Item",
			filters={"parent": invoice.name},
			fields=["name", "item_code", "qty"],
			order_by="idx asc",
		)
		frappe.db.set_value(
			"Sales Order",
			order.name,
			{"delivery_status": "Partly Delivered", "per_delivered": 50, "skip_delivery_note": 0},
		)
		frappe.db.set_value("Sales Order Item", order_lines[0].name, "delivered_qty", order_lines[0].qty)
		frappe.db.set_value("Sales Invoice Item", invoice_lines[0].name, "delivered_qty", invoice_lines[0].qty)
		order.reload()
		invoice.reload()
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Order", order.name))
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", invoice.name))

		def pending(doctype):
			return get_customer_wise_sales(
				{
					"doctype": doctype,
					"delivery_status": "Pending",
					"year": getdate(posting_date).year,
					"sales_persons": [sp],
					"page": 1,
					"page_size": 20,
				}
			)

		def open_line_value(doc, row_name: str) -> float:
			item_doctype = "Sales Invoice Item" if doc.doctype == "Sales Invoice" else "Sales Order Item"
			net = frappe.db.get_value(item_doctype, row_name, "base_net_amount")
			return inclusive_line_amount(
				net,
				tu.customer_tax_amount(doc.name, doc.doctype, row_name),
				doc.base_net_total,
				tu.customer_tax_amount(doc.name, doc.doctype),
				doc.base_grand_total,
			)

		order_result = pending("Sales Order")
		order_row = next(row for row in order_result["rows"] if row["customer"] == customer)
		open_order_line = open_line_value(order, order_lines[1].name)
		self.assertAlmostEqual(order_row["delivery_pending"], open_order_line, places=2)
		self.assertLess(order_row["delivery_pending"], flt(order.base_grand_total))
		self.assertNotAlmostEqual(order_row["delivery_pending"], flt(order.base_grand_total) / 2, places=2)

		invoice_result = pending("Sales Invoice")
		invoice_row = next(row for row in invoice_result["rows"] if row["customer"] == customer)
		open_invoice_line = open_line_value(invoice, invoice_lines[1].name)
		self.assertAlmostEqual(invoice_row["delivery_pending"], open_invoice_line, places=2)
		self.assertLess(invoice_row["delivery_pending"], flt(invoice.base_grand_total))

	def test_sales_order_delivery_pending_keeps_full_total_when_nothing_is_delivered(self):
		"""A pending non-stock order line with nothing delivered keeps its line value.

		Bundles and non-stock rows are still order lines. delivered_qty at 0
		means the whole line is still to ship.
		"""
		if not self.company:
			self.skipTest("No company configured")
		_item, customer = self._require_setup()
		item = "_SPA Nonstock Pending"
		if not frappe.db.exists("Item", item):
			item_group = frappe.db.get_value("Item Group", {"is_group": 0}, "name") or "All Item Groups"
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": item,
					"item_name": item,
					"item_group": item_group,
					"stock_uom": "Nos",
					"is_stock_item": 0,
					"is_sales_item": 1,
				}
			).insert(ignore_permissions=True)
		sp = tu.ensure_sales_person("_SPA Pending Undelivered")
		posting_date = add_days(today(), -2)
		order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item,
			transaction_date=posting_date,
			qty=1,
			rate=130500,
			sales_persons=[sp],
		)
		frappe.db.set_value(
			"Sales Order",
			order.name,
			{
				"status": "To Deliver and Bill",
				"delivery_status": "Not Delivered",
				"per_delivered": 0,
				"skip_delivery_note": 0,
			},
		)
		order.reload()
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Order", order.name))

		result = get_customer_wise_sales(
			{
				"doctype": "Sales Order",
				"status": "All",
				"delivery_status": "Pending",
				"year": getdate(posting_date).year,
				"sales_persons": [sp],
				"page": 1,
				"page_size": 20,
			}
		)
		row = next(row for row in result["rows"] if row["customer"] == customer)
		self.assertAlmostEqual(row["amount"], flt(order.base_grand_total), places=2)
		self.assertAlmostEqual(row["delivery_pending"], flt(order.base_grand_total), places=2)
		self.assertGreater(row["delivery_pending"], 0)
		self.assertAlmostEqual(result["delivery_pending_total"], flt(order.base_grand_total), places=2)

	def test_sales_order_delivery_pending_falls_back_when_line_qty_looks_complete(self):
		"""Pending orders whose lines already have delivered_qty = qty must not show 0.

		Grouped by order, matching the desk report. per_delivered stays 0, so
		the undelivered share of the order total is the full sales amount.
		"""
		if not self.company:
			self.skipTest("No company configured")
		_item, customer = self._require_setup()
		item = frappe.db.get_value(
			"Item",
			{"disabled": 0, "is_sales_item": 1, "has_variants": 0},
			"name",
		)
		if not item:
			self.skipTest("Need a sales Item")
		sp = tu.ensure_sales_person("_SPA Pending Qty Covered")
		posting_date = add_days(today(), -2)
		order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item,
			transaction_date=posting_date,
			qty=1,
			rate=130500,
			sales_persons=[sp],
		)
		line = frappe.db.get_value("Sales Order Item", {"parent": order.name}, "name")
		qty = frappe.db.get_value("Sales Order Item", line, "qty")
		frappe.db.set_value("Sales Order Item", line, "delivered_qty", qty)
		frappe.db.set_value(
			"Sales Order",
			order.name,
			{
				"status": "To Deliver and Bill",
				"delivery_status": "Not Delivered",
				"per_delivered": 0,
				"skip_delivery_note": 0,
			},
		)
		order.reload()
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Order", order.name))

		result = get_customer_wise_sales(
			{
				"doctype": "Sales Order",
				"status": "All",
				"delivery_status": "Pending",
				"group_by": "Invoice",
				"year": getdate(posting_date).year,
				"sales_persons": [sp],
				"page": 1,
				"page_size": 20,
			}
		)
		row = next(row for row in result["rows"] if row.get("invoice") == order.name)
		self.assertAlmostEqual(row["amount"], flt(order.base_grand_total), places=2)
		self.assertAlmostEqual(row["delivery_pending"], flt(order.base_grand_total), places=2)
		self.assertGreater(row["delivery_pending"], 0)

	def test_delivery_pending_excludes_closed_orders_and_completed_invoices(self):
		"""Closed orders and invoices whose goods already shipped are not Pending."""
		_item, customer = self._require_setup()
		item = frappe.db.get_value(
			"Item",
			{"disabled": 0, "is_sales_item": 1, "is_stock_item": 1, "has_variants": 0},
			["name", "item_group"],
			as_dict=True,
		)
		if not item:
			self.skipTest("Need a stock Item")
		sp = tu.ensure_sales_person("_SPA Cov Delivery Closed")
		posting_date = add_days(today(), -2)

		closed_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=90,
			sales_persons=[sp],
		)
		# Close stops remaining fulfilment. ERPNext leaves delivery_status as
		# Not Delivered when per_delivered is still 0.
		frappe.db.set_value(
			"Sales Order",
			closed_order.name,
			{
				"status": "Closed",
				"delivery_status": "Not Delivered",
				"per_delivered": 0,
				"skip_delivery_note": 0,
			},
		)

		billed_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=70,
			sales_persons=[sp],
		)
		frappe.db.set_value(
			"Sales Order",
			billed_order.name,
			{
				"status": "To Bill",
				"delivery_status": "Fully Delivered",
				"per_delivered": 100,
				"skip_delivery_note": 0,
			},
		)

		open_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=55,
			sales_persons=[sp],
		)
		frappe.db.set_value(
			"Sales Order",
			open_order.name,
			{"status": "To Deliver and Bill", "delivery_status": "Not Delivered", "per_delivered": 0},
		)

		delivered_via_order = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=40,
			sales_persons=[sp],
		)
		linked_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=40,
			sales_persons=[sp],
		)
		frappe.db.set_value(
			"Sales Order",
			linked_order.name,
			{"delivery_status": "Fully Delivered", "per_delivered": 100, "status": "Completed"},
		)
		so_item = frappe.db.get_value("Sales Order Item", {"parent": linked_order.name}, "name")
		si_item = frappe.db.get_value("Sales Invoice Item", {"parent": delivered_via_order.name}, "name")
		frappe.db.set_value(
			"Sales Invoice Item",
			si_item,
			{"sales_order": linked_order.name, "so_detail": so_item, "delivered_qty": 0, "dn_detail": ""},
		)
		frappe.db.set_value("Sales Order Item", so_item, "delivered_qty", 1)

		still_pending_invoice = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=30,
			sales_persons=[sp],
		)

		for name, doctype in (
			(closed_order.name, "Sales Order"),
			(billed_order.name, "Sales Order"),
			(open_order.name, "Sales Order"),
			(linked_order.name, "Sales Order"),
			(delivered_via_order.name, "Sales Invoice"),
			(still_pending_invoice.name, "Sales Invoice"),
		):
			self.addCleanup(lambda n=name, dt=doctype: tu.cancel_and_delete(dt, n))

		filters = {
			"year": getdate(posting_date).year,
			"sales_persons": [sp],
			"page": 1,
			"page_size": 50,
		}

		def amount(doctype, delivery_status):
			result = get_customer_wise_sales(
				{"doctype": doctype, "delivery_status": delivery_status, **filters}
			)
			return flt(tu.amount_for_customer(result, customer) or 0)

		self.assertAlmostEqual(amount("Sales Order", "Pending"), flt(open_order.base_grand_total), places=2)
		self.assertAlmostEqual(
			amount("Sales Order", "Delivered"),
			flt(closed_order.base_grand_total)
			+ flt(billed_order.base_grand_total)
			+ flt(linked_order.base_grand_total),
			places=2,
		)

		self.assertAlmostEqual(
			amount("Sales Invoice", "Pending"),
			flt(still_pending_invoice.base_grand_total),
			places=2,
		)
		self.assertAlmostEqual(
			amount("Sales Invoice", "Delivered"),
			flt(delivered_via_order.base_grand_total),
			places=2,
		)

	def test_invoiced_flag_splits_sales_orders(self):
		item, customer = self._require_setup()
		sp = tu.ensure_sales_person("_SPA Cov Invoiced")
		posting_date = add_days(today(), -2)

		open_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=90,
			sales_persons=[sp],
		)
		frappe.db.set_value(
			"Sales Order",
			open_order.name,
			{"billing_status": "Not Billed", "per_billed": 0},
		)
		partly_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=60,
			sales_persons=[sp],
		)
		frappe.db.set_value(
			"Sales Order",
			partly_order.name,
			{"billing_status": "Partly Billed", "per_billed": 40},
		)
		invoiced_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=45,
			sales_persons=[sp],
		)
		frappe.db.set_value(
			"Sales Order",
			invoiced_order.name,
			{"billing_status": "Fully Billed", "per_billed": 100},
		)
		closed_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=20,
			sales_persons=[sp],
		)
		frappe.db.set_value(
			"Sales Order",
			closed_order.name,
			{"billing_status": "Closed", "per_billed": 0},
		)
		covering_invoice = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=30,
			sales_persons=[sp],
		)

		for name, doctype in (
			(open_order.name, "Sales Order"),
			(partly_order.name, "Sales Order"),
			(invoiced_order.name, "Sales Order"),
			(closed_order.name, "Sales Order"),
			(covering_invoice.name, "Sales Invoice"),
		):
			self.addCleanup(lambda n=name, dt=doctype: tu.cancel_and_delete(dt, n))

		filters = {
			"year": getdate(posting_date).year,
			"sales_persons": [sp],
			"page": 1,
			"page_size": 50,
		}

		def amount(doctype, invoiced=None):
			payload = {"doctype": doctype, **filters}
			if invoiced is not None:
				payload["invoiced"] = invoiced
			result = get_customer_wise_sales(payload)
			if doctype == "Sales Order":
				self.assertEqual(result["invoiced"], 0 if invoiced in (None, 0) else 1)
			return flt(tu.amount_for_customer(result, customer) or 0)

		pending = flt(open_order.base_grand_total) + flt(partly_order.base_grand_total)
		invoiced = flt(invoiced_order.base_grand_total) + flt(closed_order.base_grand_total)
		self.assertAlmostEqual(amount("Sales Order"), pending, places=2)
		self.assertAlmostEqual(amount("Sales Order", 0), pending, places=2)
		self.assertAlmostEqual(amount("Sales Order", 1), invoiced, places=2)
		self.assertAlmostEqual(amount("Sales Invoice", 1), flt(covering_invoice.base_grand_total), places=2)
		self.assertAlmostEqual(amount("Sales Invoice", 0), flt(covering_invoice.base_grand_total), places=2)

	def test_payment_pending_excludes_closed_orders_and_credit_notes(self):
		"""Closed orders and settled orders with a return are not Payment Pending."""
		item, customer = self._require_setup()
		sp = tu.ensure_sales_person("_SPA Cov Payment Closed Return")
		posting_date = add_days(today(), -2)

		closed_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=90,
			sales_persons=[sp],
		)
		frappe.db.set_value("Sales Order", closed_order.name, "status", "Closed")

		returned_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=70,
			sales_persons=[sp],
		)
		settled_invoice = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=70,
			sales_persons=[sp],
		)
		invoice_item = frappe.db.get_value("Sales Invoice Item", {"parent": settled_invoice.name}, "name")
		frappe.db.set_value("Sales Invoice Item", invoice_item, "sales_order", returned_order.name)
		# Return after the invoice is linked so the credit note copies sales_order.
		# Settled outstanding plus a negative credit-note total used to make the
		# order look unpaid.
		frappe.db.set_value("Sales Invoice", settled_invoice.name, "outstanding_amount", 0)
		credit = tu.make_return_against(
			settled_invoice.name,
			posting_date=posting_date,
			sales_persons=[sp],
		)
		credit_item = frappe.db.get_value("Sales Invoice Item", {"parent": credit.name}, "name")
		frappe.db.set_value("Sales Invoice Item", credit_item, "sales_order", returned_order.name)
		frappe.db.set_value("Sales Invoice", settled_invoice.name, "outstanding_amount", 0)
		frappe.db.set_value("Sales Invoice", credit.name, "outstanding_amount", 0)

		open_order = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=55,
			sales_persons=[sp],
		)

		for name, doctype in (
			(closed_order.name, "Sales Order"),
			(returned_order.name, "Sales Order"),
			(open_order.name, "Sales Order"),
			(settled_invoice.name, "Sales Invoice"),
			(credit.name, "Sales Invoice"),
		):
			self.addCleanup(lambda n=name, dt=doctype: tu.cancel_and_delete(dt, n))

		filters = {
			"year": getdate(posting_date).year,
			"sales_persons": [sp],
			"page": 1,
			"page_size": 50,
		}

		def amount(doctype, status):
			result = get_customer_wise_sales({"doctype": doctype, "status": status, **filters})
			return flt(tu.amount_for_customer(result, customer) or 0)

		self.assertAlmostEqual(amount("Sales Order", "Pending"), flt(open_order.base_grand_total), places=2)
		self.assertAlmostEqual(
			amount("Sales Order", "Paid"),
			flt(closed_order.base_grand_total) + flt(returned_order.base_grand_total),
			places=2,
		)
		self.assertAlmostEqual(
			amount("Sales Order", "All"),
			flt(open_order.base_grand_total)
			+ flt(closed_order.base_grand_total)
			+ flt(returned_order.base_grand_total),
			places=2,
		)
		# Credit notes stay Paid in Sales Invoice mode; they must not drag
		# the linked order back into Pending.
		self.assertAlmostEqual(amount("Sales Invoice", "Pending"), 0, places=2)
		self.assertAlmostEqual(
			amount("Sales Invoice", "Paid"),
			flt(settled_invoice.base_grand_total) + flt(credit.base_grand_total),
			places=2,
		)

	def test_allocated_order_advance_is_counted_once(self):
		"""An advance allocated to an invoice is not added again from advance_paid.

		Fully allocated, partly allocated, unbilled advance, and a partly paid
		order whose advance would have pushed the old sum over the total.
		"""
		item, _shared = self._require_setup()
		sp = tu.ensure_sales_person("_SPA Cov Advance Once")
		posting_date = add_days(today(), -2)

		def payable(order) -> float:
			rounded = flt(order.rounded_total)
			return flt(order.grand_total) if rounded == 0 else rounded

		def order_due(order_name: str) -> float:
			row = frappe.db.sql(
				f"""
				SELECT {_sales_order_amount_due_sql("so")}
				FROM `tabSales Order` so
				WHERE so.name = %s
				""",
				order_name,
			)
			return flt(row[0][0])

		def make_order(customer_label: str, rate: float):
			customer = tu.ensure_customer(customer_label)
			order = tu.make_so(
				company_name=self.company,
				customer=customer,
				item=item.name,
				transaction_date=posting_date,
				qty=1,
				rate=rate,
				sales_persons=[sp],
			)
			self.addCleanup(lambda n=order.name: tu.cancel_and_delete("Sales Order", n))
			total = payable(order)
			self.assertGreaterEqual(total, 1)
			return customer, order, total

		def make_linked_invoice(customer: str, order, total: float):
			invoice = tu.make_si(
				company_name=self.company,
				customer=customer,
				item=item.name,
				posting_date=posting_date,
				qty=1,
				rate=flt(order.items[0].rate) or 1,
				sales_persons=[sp],
			)
			self.addCleanup(lambda n=invoice.name: tu.cancel_and_delete("Sales Invoice", n))
			# Drop advances before cancel so a fake payment is not reconciled.
			self.addCleanup(lambda n=invoice.name: frappe.db.delete("Sales Invoice Advance", {"parent": n}))
			invoice_item = frappe.db.get_value("Sales Invoice Item", {"parent": invoice.name}, "name")
			frappe.db.set_value("Sales Invoice Item", invoice_item, "sales_order", order.name)
			# Keep the payment math on the order total. Tax can make the invoice
			# total differ, which would hide whether the advance was counted once.
			frappe.db.set_value("Sales Invoice", invoice.name, "grand_total", total)
			return invoice

		def insert_row(doctype: str, fields: dict) -> str:
			name = frappe.generate_hash(length=10)
			columns = [
				"name",
				"creation",
				"modified",
				"modified_by",
				"owner",
				"docstatus",
				*fields.keys(),
			]
			values = [
				name,
				frappe.utils.now(),
				frappe.utils.now(),
				frappe.session.user,
				frappe.session.user,
				1,
				*fields.values(),
			]
			holders = ", ".join(["%s"] * len(values))
			col_sql = ", ".join(f"`{column}`" for column in columns)
			frappe.db.sql(
				f"INSERT INTO `tab{doctype}` ({col_sql}) VALUES ({holders})",
				tuple(values),
			)
			self.addCleanup(lambda n=name, dt=doctype: frappe.db.delete(dt, {"name": n}))
			return name

		def payment_against_order(order_name: str, *, voucher: str, allocated: float) -> str:
			"""Submitted payment whose reference still names this Sales Order."""
			return insert_row(
				"Payment Entry Reference",
				{
					"parent": voucher,
					"parentfield": "references",
					"parenttype": "Payment Entry",
					"idx": 1,
					"reference_doctype": "Sales Order",
					"reference_name": order_name,
					"allocated_amount": allocated,
				},
			)

		def payment_allocated_to_invoice(order_name: str, invoice_name: str, voucher: str, allocated: float):
			insert_row(
				"Payment Entry Reference",
				{
					"parent": voucher,
					"parentfield": "references",
					"parenttype": "Payment Entry",
					"idx": 1,
					"reference_doctype": "Sales Invoice",
					"reference_name": invoice_name,
					"allocated_amount": allocated,
					"advance_voucher_type": "Sales Order",
					"advance_voucher_no": order_name,
				},
			)

		def advance_row(invoice_name: str, reference_type: str, reference_name: str, allocated: float):
			insert_row(
				"Sales Invoice Advance",
				{
					"parent": invoice_name,
					"parentfield": "advances",
					"parenttype": "Sales Invoice",
					"idx": 1,
					"reference_type": reference_type,
					"reference_name": reference_name,
					"advance_amount": allocated,
					"allocated_amount": allocated,
				},
			)

		full_customer, full_order, full_total = make_order("_SPA Adv Full", 500)
		full_invoice = make_linked_invoice(full_customer, full_order, full_total)
		frappe.db.set_value("Sales Order", full_order.name, "advance_paid", full_total)
		frappe.db.set_value("Sales Invoice", full_invoice.name, "outstanding_amount", 0)
		full_payment = insert_row(
			"Payment Entry",
			{"payment_type": "Receive", "posting_date": posting_date, "party": full_customer},
		)
		payment_allocated_to_invoice(full_order.name, full_invoice.name, full_payment, full_total)
		advance_row(full_invoice.name, "Payment Entry", full_payment, full_total)

		part_customer, part_order, part_total = make_order("_SPA Adv Partial", 400)
		part_invoice = make_linked_invoice(part_customer, part_order, part_total)
		part_advance = flt(part_total * 0.4, 2)
		part_allocated = flt(part_advance / 2, 2)
		part_other = flt(part_advance / 4, 2)
		part_outstanding = flt(part_total - part_allocated - part_other, 2)
		self.assertGreater(part_outstanding, 0)
		frappe.db.set_value("Sales Order", part_order.name, "advance_paid", part_advance)
		frappe.db.set_value("Sales Invoice", part_invoice.name, "outstanding_amount", part_outstanding)
		part_journal = insert_row("Journal Entry", {"posting_date": posting_date, "voucher_type": "Journal Entry"})
		insert_row(
			"Journal Entry Account",
			{
				"parent": part_journal,
				"parentfield": "accounts",
				"parenttype": "Journal Entry",
				"idx": 1,
				"reference_type": "Sales Order",
				"reference_name": part_order.name,
			},
		)
		insert_row(
			"Journal Entry Account",
			{
				"parent": part_journal,
				"parentfield": "accounts",
				"parenttype": "Journal Entry",
				"idx": 2,
				"reference_type": "Sales Invoice",
				"reference_name": part_invoice.name,
				"advance_voucher_type": "Sales Order",
				"advance_voucher_no": part_order.name,
			},
		)
		advance_row(part_invoice.name, "Journal Entry", part_journal, part_allocated)
		other_payment = insert_row(
			"Payment Entry",
			{"payment_type": "Receive", "posting_date": posting_date, "party": part_customer},
		)
		insert_row(
			"Payment Entry Reference",
			{
				"parent": other_payment,
				"parentfield": "references",
				"parenttype": "Payment Entry",
				"idx": 1,
				"reference_doctype": "Sales Invoice",
				"reference_name": part_invoice.name,
				"allocated_amount": part_other,
			},
		)
		advance_row(part_invoice.name, "Payment Entry", other_payment, part_other)

		open_customer, open_order, open_total = make_order("_SPA Adv Unbilled", 300)
		open_advance = flt(open_total * 0.25, 2)
		self.assertGreater(open_total - open_advance, 0)
		frappe.db.set_value("Sales Order", open_order.name, "advance_paid", open_advance)

		short_customer, short_order, short_total = make_order("_SPA Adv Partly Paid", 200)
		short_invoice = make_linked_invoice(short_customer, short_order, short_total)
		short_advance = flt(short_total * 0.6, 2)
		if short_advance * 2 < short_total:
			short_advance = flt(short_advance + 0.01, 2)
		short_outstanding = flt(short_total - short_advance, 2)
		self.assertGreater(short_outstanding, 0)
		self.assertLess(short_advance, short_total)
		# Old rule: advance_paid plus invoice collections covers the order.
		self.assertLessEqual(short_total - (short_advance + (short_total - short_outstanding)), 0)
		frappe.db.set_value("Sales Order", short_order.name, "advance_paid", short_advance)
		frappe.db.set_value("Sales Invoice", short_invoice.name, "outstanding_amount", short_outstanding)
		short_payment = insert_row(
			"Payment Entry",
			{"payment_type": "Receive", "posting_date": posting_date, "party": short_customer},
		)
		payment_against_order(short_order.name, voucher=short_payment, allocated=short_advance)
		advance_row(short_invoice.name, "Payment Entry", short_payment, short_advance)

		self.assertAlmostEqual(order_due(full_order.name), 0, places=2)
		self.assertAlmostEqual(
			order_due(part_order.name),
			part_total - part_advance - part_other,
			places=2,
		)
		self.assertAlmostEqual(order_due(open_order.name), open_total - open_advance, places=2)
		self.assertAlmostEqual(order_due(short_order.name), short_outstanding, places=2)

		filters = {
			"year": getdate(posting_date).year,
			"sales_persons": [sp],
			"page": 1,
			"page_size": 50,
		}

		def amounts(status: str) -> dict:
			result = get_customer_wise_sales({"doctype": "Sales Order", "status": status, **filters})
			self.assertEqual(result["status"], status)
			return {row["customer"]: flt(row["amount"]) for row in result["rows"]}

		paid = amounts("Paid")
		pending = amounts("Pending")
		everyone = amounts("All")

		orders = {
			full_customer: full_order,
			part_customer: part_order,
			open_customer: open_order,
			short_customer: short_order,
		}
		self.assertAlmostEqual(paid[full_customer], flt(full_order.base_grand_total), places=2)
		self.assertNotIn(full_customer, pending)
		for customer in (part_customer, open_customer, short_customer):
			self.assertNotIn(customer, paid)
			self.assertAlmostEqual(pending[customer], flt(orders[customer].base_grand_total), places=2)
		for customer, order in orders.items():
			self.assertAlmostEqual(everyone[customer], flt(order.base_grand_total), places=2)
			self.assertAlmostEqual(
				flt(paid.get(customer, 0)) + flt(pending.get(customer, 0)),
				everyone[customer],
				places=2,
			)

	def test_pending_excludes_cancelled(self):
		item, customer = self._require_setup()
		sp = tu.ensure_sales_person("_SPA Cov Pending Cancel")
		posting_date = add_days(today(), -3)
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=888,
			sales_persons=[sp],
		)
		si.cancel()
		self.addCleanup(
			lambda: frappe.delete_doc("Sales Invoice", si.name, force=True, ignore_permissions=True)
		)

		result = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"status": "Pending",
				"year": getdate(posting_date).year,
				"sales_persons": [sp],
				"page": 1,
				"page_size": 50,
			}
		)
		self.assertIsNone(tu.amount_for_customer(result, customer))

	def test_cancelled_excluded(self):
		item, customer = self._require_setup()
		sp = tu.ensure_sales_person("_SPA Cov Cancel")
		posting_date = add_days(today(), -3)
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=888,
			sales_persons=[sp],
		)
		si.cancel()
		self.addCleanup(
			lambda: frappe.delete_doc("Sales Invoice", si.name, force=True, ignore_permissions=True)
		)

		result = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"year": getdate(posting_date).year,
				"sales_persons": [sp],
				"page": 1,
				"page_size": 50,
			}
		)
		self.assertIsNone(tu.amount_for_customer(result, customer))

	def test_item_group_line_amounts(self):
		item, _shared = self._require_setup()
		customer = tu.ensure_customer("_SPA Item Group Line")
		sp = tu.ensure_sales_person("_SPA Cov ItemGroup")
		posting_date = today()
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=2,
			rate=100,
			sales_persons=[sp],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si.name))
		expected = _expected_item_amount(si, item.name)

		result = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"year": getdate(posting_date).year,
				"sales_persons": [sp],
				"item_groups": [item.item_group],
				"page": 1,
				"page_size": 50,
			}
		)
		self.assertAlmostEqual(tu.amount_for_customer(result, customer), expected, places=2)

	def test_multi_item_group_partial_sum(self):
		item, _shared = self._require_setup()
		other = tu.second_item_different_group(item.item_group)
		if not other:
			self.skipTest("Need a second item in another group")

		customer = tu.ensure_customer("_SPA Item Group Partial")
		sp = tu.ensure_sales_person("_SPA Cov ItemGroup Partial")
		posting_date = today()
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=100,
			sales_persons=[sp],
			extra_items=[{"item_code": other.name, "qty": 1, "rate": 200}],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si.name))

		expected = _expected_item_amount(si, item.name)
		result = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"year": getdate(posting_date).year,
				"sales_persons": [sp],
				"item_groups": [item.item_group],
				"page": 1,
				"page_size": 100,
			}
		)
		amount = tu.amount_for_customer(result, customer)
		self.assertIsNotNone(amount)
		self.assertAlmostEqual(amount, expected, places=2)
		self.assertLess(amount, flt(si.base_grand_total))

	def test_vat_inclusive_totals_mixed_item_rates(self):
		"""15% on one line and 0% on another: groups follow item tax, not a net share."""
		item, customer = self._require_setup()
		other = tu.second_item_different_group(item.item_group)
		if not other:
			self.skipTest("Need a second item in another group")
		account = tu.tax_account(self.company)
		cc = tu.cost_center(self.company)
		if not account or not cc:
			self.skipTest("Need a Tax or Chargeable account and a cost center")

		vat_template = tu.ensure_item_tax_template(self.company, account, "_SPA VAT 15", 15)
		zero_template = tu.ensure_item_tax_template(self.company, account, "_SPA Zero VAT", 0)
		sp = tu.ensure_sales_person("_SPA Cov VAT")
		posting_date = today()
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=100,
			sales_persons=[sp],
			item_tax_template=vat_template,
			extra_items=[
				{
					"item_code": other.name,
					"qty": 1,
					"rate": 200,
					"item_tax_template": zero_template,
				}
			],
			taxes=[
				{
					"charge_type": "On Net Total",
					"account_head": account,
					"description": "VAT 15",
					"rate": 15,
					"cost_center": cc,
				}
			],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si.name))

		self.assertGreater(flt(si.base_grand_total), flt(si.base_net_total))
		taxed_net = flt(
			frappe.db.get_value(
				"Sales Invoice Item", {"parent": si.name, "item_code": item.name}, "base_net_amount"
			)
		)
		zero_net = flt(
			frappe.db.get_value(
				"Sales Invoice Item", {"parent": si.name, "item_code": other.name}, "base_net_amount"
			)
		)
		taxed_row = frappe.db.get_value(
			"Sales Invoice Item", {"parent": si.name, "item_code": item.name}, "name"
		)
		zero_row = frappe.db.get_value(
			"Sales Invoice Item", {"parent": si.name, "item_code": other.name}, "name"
		)
		taxed_on_account = self._tax_on_account(si.name, taxed_row, account)
		zero_on_account = self._tax_on_account(si.name, zero_row, account)
		self.assertGreater(taxed_on_account, 0)
		self.assertAlmostEqual(zero_on_account, 0, places=2)

		filters = {
			"doctype": "Sales Invoice",
			"year": getdate(posting_date).year,
			"sales_persons": [sp],
			"page": 1,
			"page_size": 50,
		}
		full = get_customer_wise_sales(filters)
		full_amount = tu.amount_for_customer(full, customer)
		self.assertAlmostEqual(full_amount, flt(si.base_grand_total), places=2)
		self.assertGreater(full_amount, flt(si.base_net_total))

		taxed = get_customer_wise_sales({**filters, "item_groups": [item.item_group]})
		zero = get_customer_wise_sales({**filters, "item_groups": [other.item_group]})
		taxed_amount = tu.amount_for_customer(taxed, customer)
		zero_amount = tu.amount_for_customer(zero, customer)
		expected_taxed = _expected_item_amount(si, item.name)
		expected_zero = _expected_item_amount(si, other.name)
		self.assertAlmostEqual(taxed_amount, expected_taxed, places=2)
		self.assertAlmostEqual(zero_amount, expected_zero, places=2)
		self.assertGreater(taxed_amount, taxed_net)
		self.assertAlmostEqual(taxed_amount + zero_amount, flt(si.base_grand_total), places=2)

		# A net-share of the invoice tax would move VAT onto the zero-rated line.
		zero_tax = tu.customer_tax_amount(si.name, "Sales Invoice", zero_row)
		taxed_tax = tu.customer_tax_amount(si.name, "Sales Invoice", taxed_row)
		if abs(zero_tax) < 0.01 and taxed_tax > 0.01 and flt(si.base_net_total):
			proportional = zero_net * flt(si.base_grand_total) / flt(si.base_net_total)
			self.assertNotAlmostEqual(zero_amount, proportional, places=2)
			self.assertAlmostEqual(
				zero_amount,
				zero_net
				* flt(si.base_grand_total)
				/ (flt(si.base_net_total) + tu.customer_tax_amount(si.name, "Sales Invoice")),
				places=2,
			)

	def _tax_on_account(self, parent: str, item_row: str, account: str) -> float:
		row = frappe.db.sql(
			"""
			SELECT COALESCE(SUM(iwt.amount), 0)
			FROM `tabItem Wise Tax Detail` iwt
			INNER JOIN `tabSales Taxes and Charges` stc
				ON stc.name = iwt.tax_row
				AND stc.parent = iwt.parent
				AND stc.parenttype = iwt.parenttype
			WHERE iwt.parent = %s
				AND iwt.parenttype = 'Sales Invoice'
				AND iwt.item_row = %s
				AND stc.account_head = %s
			""",
			(parent, item_row, account),
		)
		return flt(row[0][0]) if row else 0.0

	def test_sales_order_mode_with_data(self):
		item, customer = self._require_setup()
		sp = tu.ensure_sales_person("_SPA Cov SO")
		txn_date = today()
		so = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=txn_date,
			qty=1,
			rate=150,
			sales_persons=[sp],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Order", so.name))

		result = get_customer_wise_sales(
			{
				"doctype": "Sales Order",
				"year": getdate(txn_date).year,
				"sales_persons": [sp],
				"page": 1,
				"page_size": 50,
			}
		)
		self.assertEqual(result["doctype"], "Sales Order")
		amount = tu.amount_for_customer(result, customer)
		self.assertIsNotNone(amount)
		self.assertAlmostEqual(amount, flt(so.base_grand_total), places=2)

	def test_si_and_so_not_combined(self):
		item, customer = self._require_setup()
		sp = tu.ensure_sales_person("_SPA Cov Mode")
		d = today()
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=d,
			qty=1,
			rate=111,
			sales_persons=[sp],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si.name))
		so = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=d,
			qty=1,
			rate=222,
			sales_persons=[sp],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Order", so.name))

		si_result = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"year": getdate(d).year,
				"sales_persons": [sp],
				"page": 1,
				"page_size": 20,
			}
		)
		self.assertAlmostEqual(
			tu.amount_for_customer(si_result, customer), flt(si.base_grand_total), places=2
		)

		so_result = get_customer_wise_sales(
			{
				"doctype": "Sales Order",
				"year": getdate(d).year,
				"sales_persons": [sp],
				"page": 1,
				"page_size": 20,
			}
		)
		self.assertAlmostEqual(
			tu.amount_for_customer(so_result, customer), flt(so.base_grand_total), places=2
		)
		self.assertNotAlmostEqual(flt(si.base_grand_total), flt(so.base_grand_total), places=2)

	def test_month_half_quarter_filters(self):
		item, customer = self._require_setup()
		sp = tu.ensure_sales_person("_SPA Cov Period")
		# Force mid-August date in current year for Q3/H2
		year = getdate().year
		posting_date = f"{year}-08-15"
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=333,
			sales_persons=[sp],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si.name))

		matched = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"year": year,
				"half": "H2",
				"quarter": "Q3",
				"months": ["Aug"],
				"sales_persons": [sp],
				"page": 1,
				"page_size": 20,
			}
		)
		self.assertAlmostEqual(tu.amount_for_customer(matched, customer), flt(si.base_grand_total), places=2)

		missed = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"year": year,
				"months": ["Jan"],
				"sales_persons": [sp],
				"page": 1,
				"page_size": 20,
			}
		)
		self.assertIsNone(tu.amount_for_customer(missed, customer))

	def test_week_of_month_filter(self):
		item, customer = self._require_setup()
		sp = tu.ensure_sales_person("_SPA Cov Week")
		year = getdate().year
		# Sunday-start weeks: the 15th is week 3 and the 29th is week 5 in every month,
		# so 29 Sep stays on the week-5 filter. The 2nd is week 1 unless the 1st is Saturday.
		early = getdate(f"{year}-09-02")
		mid = getdate(f"{year}-09-15")
		late = getdate(f"{year}-09-29")
		early_week = week_of_month(early)
		self.assertEqual(week_of_month(mid), 3)
		self.assertEqual(week_of_month(late), 5)
		self.assertIn(early_week, (1, 2))
		si_w3 = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=f"{year}-09-15",
			qty=1,
			rate=410,
			sales_persons=[sp],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si_w3.name))
		si_w1 = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=f"{year}-09-02",
			qty=1,
			rate=420,
			sales_persons=[sp],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si_w1.name))

		only_w3 = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"year": year,
				"months": ["Sep"],
				"weeks": [3],
				"sales_persons": [sp],
				"page": 1,
				"page_size": 20,
			}
		)
		self.assertAlmostEqual(
			tu.amount_for_customer(only_w3, customer), flt(si_w3.base_grand_total), places=2
		)

		only_w1 = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"year": year,
				"months": ["Sep"],
				"weeks": [early_week],
				"sales_persons": [sp],
				"page": 1,
				"page_size": 20,
			}
		)
		self.assertAlmostEqual(
			tu.amount_for_customer(only_w1, customer), flt(si_w1.base_grand_total), places=2
		)

		week5_day = f"{year}-09-29"
		si_w5 = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=week5_day,
			qty=1,
			rate=430,
			sales_persons=[sp],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si_w5.name))
		only_w5 = get_customer_wise_sales(
			{
				"doctype": "Sales Invoice",
				"year": year,
				"months": ["Sep"],
				"weeks": [5],
				"sales_persons": [sp],
				"page": 1,
				"page_size": 20,
			}
		)
		self.assertAlmostEqual(
			tu.amount_for_customer(only_w5, customer), flt(si_w5.base_grand_total), places=2
		)

	def test_calendar_week_sql_matches_python_for_2026(self):
		"""Run the MariaDB week expression for every day of 2026, including Oct and Aug."""
		cases = {
			"2026-10-03": 1,
			"2026-10-04": 2,
			"2026-10-10": 2,
			"2026-10-11": 3,
			"2026-10-31": 5,
			"2026-08-01": 1,
			"2026-08-02": 2,
			"2026-08-30": 6,
			"2026-08-31": 6,
		}
		for day, week in cases.items():
			self.assertEqual(week_of_month(day), week, day)

		expr = week_of_month_sql("d")
		rows = frappe.db.sql(
			f"""
			WITH RECURSIVE days AS (
				SELECT DATE('2026-01-01') AS d
				UNION ALL
				SELECT DATE_ADD(d, INTERVAL 1 DAY) FROM days WHERE d < DATE('2026-12-31')
			)
			SELECT d, {expr} AS week_no
			FROM days
			"""
		)
		self.assertEqual(len(rows), 365)
		for day, week_no in rows:
			key = str(day)[:10]
			self.assertEqual(int(week_no), week_of_month(key), key)
			if key in cases:
				self.assertEqual(int(week_no), cases[key], key)

	def test_grand_total_matches_sum_and_pagination(self):
		if not self.company:
			self.skipTest("No company configured")
		# Use live data: grand total must equal sum of all exported rows
		full = get_customer_wise_sales(
			{"doctype": "Sales Invoice", "year": getdate().year, "export": 1, "page": 1}
		)
		page = get_customer_wise_sales(
			{"doctype": "Sales Invoice", "year": getdate().year, "page": 1, "page_size": 2}
		)
		self.assertEqual(full["grand_total"], page["grand_total"])
		self.assertEqual(full["customer_count"], page["customer_count"])
		if full["customer_count"] > 2:
			self.assertEqual(len(page["rows"]), 2)
			self.assertGreater(page["total_pages"], 1)
			page2 = get_customer_wise_sales(
				{"doctype": "Sales Invoice", "year": getdate().year, "page": 2, "page_size": 2}
			)
			self.assertNotEqual(page["rows"][0]["customer"], page2["rows"][0]["customer"])
		row_sum = sum(flt(r["amount"]) for r in full["rows"])
		self.assertAlmostEqual(row_sum, flt(full["grand_total"]), places=2)

	def test_export_returns_all_matching_rows(self):
		if not self.company:
			self.skipTest("No company configured")
		paged = get_customer_wise_sales(
			{"doctype": "Sales Invoice", "year": getdate().year, "page": 1, "page_size": 1}
		)
		exported = get_customer_wise_sales(
			{"doctype": "Sales Invoice", "year": getdate().year, "export": 1, "page": 1}
		)
		if paged["customer_count"] > 1:
			self.assertEqual(len(exported["rows"]), exported["customer_count"])
			self.assertGreater(len(exported["rows"]), len(paged["rows"]))

	def test_sort_descending_by_amount(self):
		if not self.company:
			self.skipTest("No company configured")
		result = get_customer_wise_sales(
			{"doctype": "Sales Invoice", "year": getdate().year, "page": 1, "page_size": 10}
		)
		amounts = [flt(r["amount"]) for r in result["rows"]]
		self.assertEqual(amounts, sorted(amounts, reverse=True))

	def test_page_size_clamped(self):
		if not self.company:
			self.skipTest("No company configured")
		result = get_customer_wise_sales(
			{"doctype": "Sales Invoice", "year": getdate().year, "page": 1, "page_size": 9999}
		)
		self.assertLessEqual(result["page_size"], 200)
		result_zero = get_customer_wise_sales(
			{"doctype": "Sales Invoice", "year": getdate().year, "page": 0, "page_size": 0}
		)
		self.assertEqual(result_zero["page"], 1)
		self.assertGreaterEqual(result_zero["page_size"], 1)

	def test_excel_export_uses_short_xlsx_filename(self):
		if not self.company:
			self.skipTest("No company configured")
		year = getdate().year
		export_customer_wise_sales({"doctype": "Sales Invoice", "year": year})
		filename = frappe.response["filename"]
		self.assertEqual(filename, f"SPA_Sales_Invoice_{year}.xlsx")
		self.assertLessEqual(len(filename), MAX_EXPORT_FILENAME)
		self.assertNotIn(",", filename)
		content = frappe.response["filecontent"]
		self.assertTrue(isinstance(content, bytes | bytearray) and content[:2] == b"PK")

	def test_group_by_invoice_customer_item_and_item_group(self):
		item, customer = self._require_setup()
		other = tu.second_item_different_group(item.item_group)
		if not other:
			self.skipTest("Need a second item in another group")
		sp = tu.ensure_sales_person("_SPA GroupBy")
		posting_date = today()
		si = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=100,
			sales_persons=[sp],
			extra_items=[{"item_code": other.name, "qty": 1, "rate": 50}],
		)
		self.addCleanup(lambda: tu.cancel_and_delete("Sales Invoice", si.name))

		filters = {
			"doctype": "Sales Invoice",
			"year": getdate(posting_date).year,
			"sales_persons": [sp],
			"page": 1,
			"page_size": 50,
		}

		by_customer = get_customer_wise_sales({**filters, "group_by": "Customer"})
		self.assertEqual(by_customer["group_by"], "Customer")
		self.assertEqual(by_customer["customer_count"], 1)
		self.assertAlmostEqual(
			tu.amount_for_customer(by_customer, customer), flt(si.base_grand_total), places=2
		)

		by_invoice = get_customer_wise_sales({**filters, "group_by": "Invoice"})
		self.assertEqual(by_invoice["group_by"], "Invoice")
		self.assertEqual(by_invoice["customer_count"], 1)
		self.assertEqual(by_invoice["rows"][0]["invoice"], si.name)
		self.assertEqual(by_invoice["rows"][0]["customer"], customer)
		self.assertAlmostEqual(flt(by_invoice["rows"][0]["amount"]), flt(si.base_grand_total), places=2)

		by_item = get_customer_wise_sales({**filters, "group_by": "Item"})
		self.assertEqual(by_item["group_by"], "Item")
		item_codes = {row["item"] for row in by_item["rows"]}
		self.assertIn(item.name, item_codes)
		self.assertIn(other.name, item_codes)
		self.assertAlmostEqual(
			sum(flt(row["amount"]) for row in by_item["rows"]), flt(si.base_grand_total), places=2
		)
		self.assertAlmostEqual(
			flt(next(row["amount"] for row in by_item["rows"] if row["item"] == item.name)),
			_expected_item_amount(si, item.name),
			places=2,
		)

		by_group = get_customer_wise_sales({**filters, "group_by": "Item Group"})
		self.assertEqual(by_group["group_by"], "Item Group")
		groups = {row["item_group"] for row in by_group["rows"]}
		self.assertIn(item.item_group, groups)
		self.assertIn(other.item_group, groups)
		self.assertAlmostEqual(
			sum(flt(row["amount"]) for row in by_group["rows"]), flt(si.base_grand_total), places=2
		)

		filtered = get_customer_wise_sales(
			{**filters, "group_by": "Invoice", "item_groups": [item.item_group]}
		)
		self.assertEqual(filtered["rows"][0]["invoice"], si.name)
		self.assertAlmostEqual(
			flt(filtered["rows"][0]["amount"]), _expected_item_amount(si, item.name), places=2
		)
		self.assertLess(flt(filtered["rows"][0]["amount"]), flt(si.base_grand_total))

	def test_customer_filter_limits_invoices(self):
		item, _shared = self._require_setup()
		customer_a = tu.ensure_customer("_SPA Drill A")
		customer_b = tu.ensure_customer("_SPA Drill B")
		sp = tu.ensure_sales_person("_SPA Cov Drill")
		posting_date = today()
		si_a1 = tu.make_si(
			company_name=self.company,
			customer=customer_a,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=100,
			sales_persons=[sp],
		)
		si_a2 = tu.make_si(
			company_name=self.company,
			customer=customer_a,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=50,
			sales_persons=[sp],
		)
		si_b = tu.make_si(
			company_name=self.company,
			customer=customer_b,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=200,
			sales_persons=[sp],
		)
		for name in (si_a1.name, si_a2.name, si_b.name):
			self.addCleanup(lambda n=name: tu.cancel_and_delete("Sales Invoice", n))

		filters = {
			"doctype": "Sales Invoice",
			"year": getdate(posting_date).year,
			"sales_persons": [sp],
			"page": 1,
			"page_size": 50,
			"group_by": "Invoice",
			"customers": [customer_a],
		}
		result = get_customer_wise_sales(filters)
		self.assertEqual(result["group_by"], "Invoice")
		self.assertEqual(result["customers"], [customer_a])
		self.assertEqual(result["customer_count"], 2)
		invoices = {row["invoice"] for row in result["rows"]}
		self.assertEqual(invoices, {si_a1.name, si_a2.name})
		self.assertTrue(all(row["customer"] == customer_a for row in result["rows"]))
		self.assertAlmostEqual(
			flt(result["grand_total"]),
			flt(si_a1.base_grand_total) + flt(si_a2.base_grand_total),
			places=2,
		)

		singular = dict(filters)
		singular.pop("customers")
		singular["customer"] = customer_a
		from_singular = get_customer_wise_sales(singular)
		self.assertEqual({row["invoice"] for row in from_singular["rows"]}, invoices)

		unfiltered = get_customer_wise_sales({**filters, "customers": [], "group_by": "Customer"})
		customers = {row["customer"] for row in unfiltered["rows"]}
		self.assertIn(customer_a, customers)
		self.assertIn(customer_b, customers)

		display_name = "AL NATHIR COMPUTER FOR IMPORT"
		for name in (si_a1.name, si_a2.name):
			frappe.db.set_value("Sales Invoice", name, "customer_name", display_name)
		by_name = get_customer_wise_sales({**filters, "customers": [display_name]})
		self.assertEqual({row["invoice"] for row in by_name["rows"]}, invoices)
		self.assertNotIn(si_b.name, {row["invoice"] for row in by_name["rows"]})
		self.assertAlmostEqual(flt(by_name["grand_total"]), flt(result["grand_total"]), places=2)

		by_dict = get_customer_wise_sales({**filters, "customers": {"0": display_name}})
		self.assertEqual({row["invoice"] for row in by_dict["rows"]}, invoices)

		without_list = dict(filters)
		without_list.pop("customers")
		by_argument = get_customer_wise_sales(without_list, customers=[customer_a])
		self.assertEqual({row["invoice"] for row in by_argument["rows"]}, invoices)

		by_label = get_customer_wise_sales(
			{**filters, "customers": [], "customer_names": [display_name]}
		)
		self.assertEqual({row["invoice"] for row in by_label["rows"]}, invoices)

	def test_document_filter_limits_one_order_to_item_groups(self):
		item, _shared = self._require_setup()
		other = tu.second_item_different_group(item.item_group)
		customer = tu.ensure_customer("_SPA Order Drill")
		sp = tu.ensure_sales_person("_SPA Order Drill")
		posting_date = today()
		extra = [{"item_code": other.name, "qty": 1, "rate": 40}] if other else None
		si_clicked = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=1,
			rate=100,
			sales_persons=[sp],
			extra_items=extra,
		)
		si_other = tu.make_si(
			company_name=self.company,
			customer=customer,
			item=item.name,
			posting_date=posting_date,
			qty=2,
			rate=80,
			sales_persons=[sp],
		)
		for name in (si_clicked.name, si_other.name):
			self.addCleanup(lambda n=name: tu.cancel_and_delete("Sales Invoice", n))

		filters = {
			"doctype": "Sales Invoice",
			"year": getdate(posting_date).year,
			"sales_persons": [sp],
			"page": 1,
			"page_size": 50,
			"customers": [customer],
			"group_by": "Item Group",
			"documents": [si_clicked.name],
		}
		result = get_customer_wise_sales(filters)
		self.assertEqual(result["documents"], [si_clicked.name])
		self.assertEqual(result["group_by"], "Item Group")
		self.assertGreaterEqual(result["customer_count"], 1)
		groups = {row["item_group"] for row in result["rows"]}
		self.assertIn(item.item_group, groups)
		if other:
			self.assertIn(other.item_group, groups)
		self.assertAlmostEqual(flt(result["grand_total"]), flt(si_clicked.base_grand_total), places=2)
		self.assertNotAlmostEqual(
			flt(result["grand_total"]),
			flt(si_clicked.base_grand_total) + flt(si_other.base_grand_total),
			places=2,
		)

		both = get_customer_wise_sales({**filters, "documents": []})
		self.assertAlmostEqual(
			flt(both["grand_total"]),
			flt(si_clicked.base_grand_total) + flt(si_other.base_grand_total),
			places=2,
		)

		by_invoice_key = get_customer_wise_sales(
			{**filters, "documents": [], "invoices": {"0": si_clicked.name}}
		)
		self.assertEqual(by_invoice_key["documents"], [si_clicked.name])
		self.assertAlmostEqual(
			flt(by_invoice_key["grand_total"]), flt(si_clicked.base_grand_total), places=2
		)

		so_clicked = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=70,
			sales_persons=[sp],
			extra_items=extra,
		)
		so_other = tu.make_so(
			company_name=self.company,
			customer=customer,
			item=item.name,
			transaction_date=posting_date,
			qty=1,
			rate=30,
			sales_persons=[sp],
		)
		for name in (so_clicked.name, so_other.name):
			self.addCleanup(lambda n=name: tu.cancel_and_delete("Sales Order", n))
		orders = get_customer_wise_sales(
			{
				"doctype": "Sales Order",
				"year": getdate(posting_date).year,
				"sales_persons": [sp],
				"page": 1,
				"page_size": 50,
				"customers": [customer],
				"group_by": "Item Group",
				"orders": [so_clicked.name],
			}
		)
		self.assertEqual(orders["documents"], [so_clicked.name])
		self.assertAlmostEqual(flt(orders["grand_total"]), flt(so_clicked.base_grand_total), places=2)
		self.assertIn(item.item_group, {row["item_group"] for row in orders["rows"]})

# Copyright (c) 2026, Savad Ibrahim and Contributors
# License: MIT

from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase
from frappe.utils import flt

from sales_person_analysis.api import analysis as analysis_mod
from sales_person_analysis.api.analysis import DOCTYPE_META
from sales_person_analysis.api.period import week_of_month_sql
from sales_person_analysis.constants import MAX_EXPORT_FILENAME, MAX_EXPORT_ROWS, WEEK_START_DAYOFWEEK


class TestApiHelpers(UnitTestCase):
	def test_validate_doctype_allowlist(self):
		self.assertEqual(analysis_mod._validate_doctype("Sales Invoice"), "Sales Invoice")
		self.assertEqual(analysis_mod._validate_doctype(" Sales Order "), "Sales Order")
		with self.assertRaises(Exception):
			analysis_mod._validate_doctype("Purchase Invoice")
		with self.assertRaises(Exception):
			analysis_mod._validate_doctype("")

	def test_parse_names(self):
		self.assertEqual(analysis_mod._parse_names(None), [])
		self.assertEqual(analysis_mod._parse_names(""), [])
		self.assertEqual(analysis_mod._parse_names("Haroon"), ["Haroon"])
		self.assertEqual(analysis_mod._parse_names('["A","B"]'), ["A", "B"])
		self.assertEqual(analysis_mod._parse_names(["A", "", " B "]), ["A", "B"])
		self.assertEqual(analysis_mod._parse_names(123), [])

	def test_parse_customers(self):
		self.assertEqual(analysis_mod._parse_customers({}), [])
		self.assertEqual(analysis_mod._parse_customers({"customers": ["C1", "C2"]}), ["C1", "C2"])
		self.assertEqual(analysis_mod._parse_customers({"customer": "C1"}), ["C1"])
		self.assertEqual(analysis_mod._parse_customers({"customers": "C1"}), ["C1"])
		self.assertEqual(
			analysis_mod._parse_customers({"customers": ["C1"], "customer": "C2"}),
			["C1"],
		)

	def test_doctype_meta(self):
		self.assertEqual(DOCTYPE_META["Sales Invoice"]["date_field"], "posting_date")
		self.assertTrue(DOCTYPE_META["Sales Invoice"]["has_is_return"])
		self.assertEqual(DOCTYPE_META["Sales Order"]["date_field"], "transaction_date")
		self.assertFalse(DOCTYPE_META["Sales Order"]["has_is_return"])

	def test_limit_clause_pagination(self):
		sql, values = analysis_mod._limit_clause({"x": 1}, page=3, page_size=20, export=0, customer_count=100)
		self.assertIn("LIMIT", sql)
		self.assertEqual(values["limit"], 20)
		self.assertEqual(values["offset"], 40)

	def test_limit_clause_export_caps(self):
		_, values = analysis_mod._limit_clause({}, page=1, page_size=20, export=1, customer_count=50)
		self.assertEqual(values["limit"], 50)
		self.assertEqual(values["offset"], 0)

		_, values = analysis_mod._limit_clause({}, page=1, page_size=20, export=1, customer_count=999999)
		self.assertEqual(values["limit"], MAX_EXPORT_ROWS)

		_, values = analysis_mod._limit_clause({}, page=1, page_size=20, export=1, customer_count=0)
		self.assertEqual(values["limit"], MAX_EXPORT_ROWS)

	def test_validate_group_by(self):
		self.assertEqual(analysis_mod._validate_group_by(None), "Customer")
		self.assertEqual(analysis_mod._validate_group_by(" Invoice "), "Invoice")
		self.assertEqual(analysis_mod._validate_group_by("Item Group"), "Item Group")
		with self.assertRaises(Exception):
			analysis_mod._validate_group_by("Warehouse")

	def test_uses_item_level(self):
		self.assertFalse(analysis_mod._uses_item_level("Customer", []))
		self.assertFalse(analysis_mod._uses_item_level("Invoice", []))
		self.assertTrue(analysis_mod._uses_item_level("Item", []))
		self.assertTrue(analysis_mod._uses_item_level("Item Group", []))
		self.assertTrue(analysis_mod._uses_item_level("Customer", ["Products"]))
		self.assertTrue(analysis_mod._uses_item_level("Invoice", ["Products"]))

	def test_format_rows(self):
		rows = analysis_mod._format_rows(
			[
				frappe_dict(customer="C1", customer_name="Cust One", amount=10.5),
				frappe_dict(customer="C2", customer_name=None, amount=None),
			]
		)
		self.assertEqual(rows[0]["customer_name"], "Cust One")
		self.assertEqual(flt(rows[0]["amount"]), 10.5)
		self.assertNotIn("payment_pending", rows[0])
		self.assertNotIn("delivery_pending", rows[0])
		pending_rows = analysis_mod._format_rows(
			[frappe_dict(customer="C1", customer_name="Cust One", amount=10.5, payment_pending=4)],
			"Customer",
		)
		self.assertEqual(flt(pending_rows[0]["payment_pending"]), 4)
		self.assertNotIn("delivery_pending", pending_rows[0])
		self.assertEqual(rows[1]["customer_name"], "C2")
		self.assertEqual(flt(rows[1]["amount"]), 0.0)

	def test_format_rows_invoice_and_item(self):
		invoice_rows = analysis_mod._format_rows(
			[frappe_dict(invoice="SINV-1", customer="C1", customer_name="Alpha", amount=25)],
			"Invoice",
		)
		self.assertEqual(invoice_rows[0]["invoice"], "SINV-1")
		self.assertEqual(invoice_rows[0]["customer_name"], "Alpha")
		item_rows = analysis_mod._format_rows([frappe_dict(item="ITEM-1", item_name=None, amount=8)], "Item")
		self.assertEqual(item_rows[0]["item"], "ITEM-1")
		self.assertEqual(item_rows[0]["item_name"], "ITEM-1")
		group_rows = analysis_mod._format_rows([frappe_dict(item_group=None, amount=3)], "Item Group")
		self.assertEqual(group_rows[0]["item_group"], "(No Item Group)")

	def test_format_rows_sql_alias_fallbacks(self):
		"""MariaDB may return name/item_code instead of the AS aliases."""
		invoice_rows = analysis_mod._format_rows(
			[frappe_dict(name="ACC-SINV-2026-00001", customer="C1", customer_name="Alpha", amount=25)],
			"Invoice",
		)
		self.assertEqual(invoice_rows[0]["invoice"], "ACC-SINV-2026-00001")
		item_rows = analysis_mod._format_rows(
			[frappe_dict(item_code="SKU-1", item_name="Widget", amount=8)], "Item"
		)
		self.assertEqual(item_rows[0]["item"], "SKU-1")
		self.assertEqual(item_rows[0]["item_name"], "Widget")
		group_rows = analysis_mod._format_rows([frappe_dict(item_group="Products", amount=3)], "Item Group")
		self.assertEqual(group_rows[0]["item_group"], "Products")

	def test_export_filename_is_short_and_safe(self):
		name = analysis_mod._export_filename("Sales Invoice", 2026)
		self.assertEqual(name, "SPA_Sales_Invoice_2026.xlsx")
		self.assertLessEqual(len(name), MAX_EXPORT_FILENAME)
		for ch in '\\/:*?"<>|,':
			self.assertNotIn(ch, name)

		long_name = analysis_mod._export_filename("X" * 200, 2026)
		self.assertTrue(long_name.endswith(".xlsx"))
		self.assertLessEqual(len(long_name), MAX_EXPORT_FILENAME)

		# Customer rows used to become the download title. They must not.
		self.assertNotIn("Alpha Trading", analysis_mod._export_filename("Sales Invoice", 2026))

	def test_excel_rows_include_header_customers_and_total(self):
		rows = analysis_mod._excel_rows(
			{
				"currency": "AED",
				"rows": [
					{"customer": "C1", "customer_name": "Alpha", "amount": 10},
					{"customer": "C2", "customer_name": "", "amount": 2.5},
				],
				"grand_total": 12.5,
			}
		)
		self.assertEqual(rows[0][0], "Customer")
		self.assertIn("AED", rows[0][1])
		self.assertEqual(rows[1], ["Alpha", 10.0])
		self.assertEqual(rows[2][0], "C2")
		self.assertEqual(flt(rows[2][1]), 2.5)
		self.assertEqual(rows[-1][0], "Grand Total (incl. VAT)")
		self.assertEqual(flt(rows[-1][1]), 12.5)
		self.assertEqual(len(rows), 4)

	def test_excel_rows_invoice_item_and_item_group(self):
		invoice_rows = analysis_mod._excel_rows(
			{
				"group_by": "Invoice",
				"doctype": "Sales Invoice",
				"currency": "AED",
				"rows": [
					{"invoice": "SINV-1", "customer": "C1", "customer_name": "Alpha", "amount": 10},
				],
				"grand_total": 10,
			}
		)
		self.assertEqual(invoice_rows[0][0], "Invoice")
		self.assertEqual(invoice_rows[0][1], "Customer")
		self.assertEqual(invoice_rows[1], ["SINV-1", "Alpha", 10.0])
		self.assertEqual(invoice_rows[-1][0], "Grand Total (incl. VAT)")
		self.assertEqual(flt(invoice_rows[-1][-1]), 10.0)

		order_rows = analysis_mod._excel_rows(
			{
				"group_by": "Invoice",
				"doctype": "Sales Order",
				"rows": [{"invoice": "SO-1", "customer_name": "Beta", "amount": 4}],
				"grand_total": 4,
			}
		)
		self.assertEqual(order_rows[0][0], "Order")

		item_rows = analysis_mod._excel_rows(
			{
				"group_by": "Item",
				"rows": [{"item": "SKU", "item_name": "Widget", "amount": 7}],
				"grand_total": 7,
			}
		)
		self.assertEqual(item_rows[0][0], "Item")
		self.assertEqual(item_rows[1], ["Widget", 7.0])

		group_rows = analysis_mod._excel_rows(
			{
				"group_by": "Item Group",
				"rows": [{"item_group": "Products", "amount": 9}],
				"grand_total": 9,
			}
		)
		self.assertEqual(group_rows[0][0], "Item Group")
		self.assertEqual(group_rows[1], ["Products", 9.0])

	def test_excel_rows_include_pending_value_columns(self):
		rows = analysis_mod._excel_rows(
			{
				"currency": "AED",
				"rows": [
					{
						"customer": "C1",
						"customer_name": "Alpha",
						"amount": 10,
						"payment_pending": 4,
						"delivery_pending": 6,
					}
				],
				"grand_total": 10,
				"payment_pending_total": 4,
				"delivery_pending_total": 6,
			}
		)
		self.assertIn("Payment Pending", rows[0][2])
		self.assertIn("Delivery Pending", rows[0][3])
		self.assertIn("AED", rows[0][2])
		self.assertEqual(rows[1], ["Alpha", 10.0, 4.0, 6.0])
		self.assertEqual(rows[-1][0], "Grand Total (incl. VAT)")
		self.assertEqual([flt(value) for value in rows[-1][1:]], [10.0, 4.0, 6.0])

	def test_base_conditions_include_submitted_returns(self):
		meta = DOCTYPE_META["Sales Invoice"]
		conditions, values = analysis_mod._base_conditions(
			"Sales Invoice",
			"Co",
			meta,
			year=2026,
			month_nums=[8, 9],
			weeks=[1, 5],
			sales_persons=["SP1"],
		)
		joined = " ".join(conditions)
		week_sql = week_of_month_sql("doc.`posting_date`")
		self.assertIn("doc.docstatus = 1", joined)
		self.assertNotIn("outstanding_amount", joined)
		# Credit notes stay in the query. Their stored amounts are negative.
		self.assertNotIn("is_return", joined)
		self.assertIn("MONTH", joined)
		self.assertIn(week_sql, joined)
		self.assertIn("DAYOFWEEK", joined)
		self.assertIn(f"- {WEEK_START_DAYOFWEEK} + 7", week_sql)
		self.assertNotIn("(DAY(doc.`posting_date`) - 1) / 7", joined)
		self.assertIn("EXISTS", joined)
		self.assertEqual(values["company"], "Co")
		self.assertEqual(values["year"], 2026)
		self.assertEqual(values["months"], [8, 9])
		self.assertEqual(values["weeks"], [1, 5])
		self.assertEqual(values["sales_persons"], ["SP1"])

	def test_base_conditions_customer_filter(self):
		meta = DOCTYPE_META["Sales Invoice"]
		conditions, values = analysis_mod._base_conditions(
			"Sales Invoice",
			"Co",
			meta,
			year=2026,
			month_nums=None,
			weeks=[],
			sales_persons=[],
			customers=["CUST-1"],
		)
		joined = " ".join(conditions)
		self.assertIn("doc.customer IN %(customers)s", joined)
		self.assertEqual(values["customers"], ["CUST-1"])

		unfiltered, unfiltered_values = analysis_mod._base_conditions(
			"Sales Invoice",
			"Co",
			meta,
			year=2026,
			month_nums=None,
			weeks=[],
			sales_persons=[],
		)
		self.assertNotIn("doc.customer IN", " ".join(unfiltered))
		self.assertNotIn("customers", unfiltered_values)

	def test_payment_conditions(self):
		meta = DOCTYPE_META["Sales Invoice"]
		pending, _values = analysis_mod._base_conditions(
			"Sales Invoice",
			"Co",
			meta,
			year=2026,
			month_nums=None,
			weeks=[],
			sales_persons=[],
			status="Pending",
		)
		paid, _values = analysis_mod._base_conditions(
			"Sales Invoice",
			"Co",
			meta,
			year=2026,
			month_nums=None,
			weeks=[],
			sales_persons=[],
			status="Paid",
		)
		self.assertIn("outstanding_amount, 0) > 0", " ".join(pending))
		self.assertIn("outstanding_amount, 0) <= 0", " ".join(paid))
		self.assertIn("doc.docstatus = 1", " ".join(pending))

		so_pending = analysis_mod._payment_condition("Sales Order", "Pending")
		self.assertIn("advance_paid", so_pending)
		self.assertIn("sales_order", so_pending)
		self.assertIn("is_return", so_pending)
		self.assertIn("tabSales Invoice Advance", so_pending)
		self.assertIn("allocated_amount", so_pending)
		self.assertIn("advance_voucher_no", so_pending)
		self.assertIn("status = 'Closed'", so_pending)
		self.assertIn("NOT", so_pending)
		self.assertIn("> 0", so_pending)
		# Allocated advances are subtracted. The difference is not clamped.
		self.assertNotIn("GREATEST", so_pending.upper())
		self.assertNotIn("LEAST", so_pending.upper())
		so_paid = analysis_mod._payment_condition("Sales Order", "Paid")
		self.assertIn("tabSales Invoice Advance", so_paid)
		self.assertIn("status = 'Closed'", so_paid)
		self.assertIn("<= 0", so_paid)
		self.assertNotIn("NOT", so_paid)
		self.assertIsNone(analysis_mod._payment_condition("Sales Invoice", "All"))

	def test_delivery_conditions(self):
		meta = DOCTYPE_META["Sales Invoice"]
		pending, _values = analysis_mod._base_conditions(
			"Sales Invoice",
			"Co",
			meta,
			year=2026,
			month_nums=None,
			weeks=[],
			sales_persons=[],
			delivery_status="Pending",
		)
		delivered, _values = analysis_mod._base_conditions(
			"Sales Invoice",
			"Co",
			meta,
			year=2026,
			month_nums=None,
			weeks=[],
			sales_persons=[],
			delivery_status="Delivered",
		)
		pending_sql = " ".join(pending)
		delivered_sql = " ".join(delivered)
		self.assertIn("update_stock", pending_sql)
		self.assertIn("is_stock_item", pending_sql)
		self.assertIn("delivered_qty", pending_sql)
		self.assertIn("dn_detail", pending_sql)
		self.assertIn("delivery_note", pending_sql)
		self.assertIn("so_detail", pending_sql)
		self.assertIn("si_detail", pending_sql)
		self.assertIn("so.per_delivered", pending_sql)
		self.assertNotIn("doc.per_delivered", pending_sql)
		self.assertNotIn("doc.per_billed", pending_sql)
		self.assertNotIn("doc.advance_paid", pending_sql)
		self.assertNotIn("against_sales_invoice", pending_sql)
		self.assertIn("is_return", pending_sql)
		self.assertIn("tabSales Order", pending_sql)
		self.assertIn("tabDelivery Note", pending_sql)
		self.assertNotIn("outstanding_amount", pending_sql)
		self._assert_no_order_columns_on_alias(pending_sql, "doc")
		self._assert_no_order_columns_on_alias(delivered_sql, "doc")
		self.assertIn("so.per_delivered", delivered_sql)
		self.assertTrue(delivered_sql.strip().count("NOT") >= 1)
		self.assertIn("update_stock", delivered_sql)

		so_pending = analysis_mod._delivery_condition("Sales Order", "Pending")
		self.assertIn("doc.delivery_status", so_pending)
		self.assertIn("doc.per_delivered", so_pending)
		self.assertIn("doc.skip_delivery_note", so_pending)
		self.assertNotIn("doc.per_billed", so_pending)
		self.assertNotIn("doc.advance_paid", so_pending)
		self.assertIn("status IN ('Closed', 'Completed', 'To Bill')", so_pending)
		self.assertIn("NOT", so_pending)
		so_delivered = analysis_mod._delivery_condition("Sales Order", "Delivered")
		self.assertIn("Fully Delivered", so_delivered)
		self.assertIn("status IN ('Closed', 'Completed', 'To Bill')", so_delivered)
		self.assertNotIn("NOT", so_delivered)
		self.assertNotIn("To Deliver and Bill", so_delivered)
		self.assertIsNone(analysis_mod._delivery_condition("Sales Invoice", "All"))

	def test_sales_invoice_delivery_filter_sql_is_executable(self):
		"""Count and year queries for the reported filters must parse on MariaDB.

		The production failure was Unknown column 'doc.per_delivered' on
		Sales Invoice. per_delivered stays on the linked Sales Order only.
		"""
		invoice_cases = (
			("Pending", "Pending"),
			("Pending", "Delivered"),
			("Paid", "Pending"),
			("Paid", "Delivered"),
			("All", "Pending"),
			("All", "Delivered"),
			("Pending", "All"),
			("All", "All"),
		)
		meta = DOCTYPE_META["Sales Invoice"]
		for status, delivery_status in invoice_cases:
			conditions, values = analysis_mod._base_conditions(
				"Sales Invoice",
				"Co",
				meta,
				year=2026,
				month_nums=None,
				weeks=[],
				sales_persons=[],
				status=status,
				delivery_status=delivery_status,
			)
			where_sql = " AND ".join(conditions)
			self._assert_no_order_columns_on_alias(where_sql, "doc")
			if delivery_status != "All":
				self.assertIn("sii.delivered_qty", where_sql)
				self.assertIn("sii.qty", where_sql)
				self.assertIn("dni.si_detail", where_sql)
				self.assertIn("so.per_delivered", where_sql)
				self.assertIn("update_stock", where_sql)
				self.assertIn("is_return", where_sql)
			if status != "All":
				self.assertIn("outstanding_amount", where_sql)
				self.assertNotIn("advance_paid", where_sql)
			self._explain_count("Sales Invoice", "posting_date", where_sql, values)

		order_meta = DOCTYPE_META["Sales Order"]
		conditions, values = analysis_mod._base_conditions(
			"Sales Order",
			"Co",
			order_meta,
			year=2026,
			month_nums=None,
			weeks=[],
			sales_persons=[],
			status="Pending",
			delivery_status="Pending",
		)
		where_sql = " AND ".join(conditions)
		self.assertIn("doc.per_delivered", where_sql)
		self.assertIn("doc.advance_paid", where_sql)
		self.assertIn("doc.skip_delivery_note", where_sql)
		self.assertIn("doc.per_billed", where_sql)
		self.assertIn("doc.billing_status", where_sql)
		self.assertIn("status = 'Closed'", where_sql)
		self._explain_count("Sales Order", "transaction_date", where_sql, values)

		invoice_payment = analysis_mod._payment_condition("Sales Invoice", "Pending")
		self.assertIn("outstanding_amount", invoice_payment)
		self._assert_no_order_columns_on_alias(invoice_payment, "doc")

	def test_pending_value_sql_follows_the_pending_chip(self):
		"""Payment Pending and Delivery Pending are separate columns.

		Sales Invoice never reads per_delivered, per_billed, or advance_paid
		on the invoice. Those stay on the Sales Order balance and the linked order.
		"""
		payment = analysis_mod._payment_pending_amount_sql("Sales Invoice", False)
		self.assertIn("outstanding_amount", payment)
		self.assertIn("conversion_rate", payment)
		self._assert_no_order_columns_on_alias(payment, "doc")

		so_payment = analysis_mod._payment_pending_amount_sql("Sales Order", False)
		self.assertIn("advance_paid", so_payment)
		self.assertIn("conversion_rate", so_payment)
		self.assertIn("si.outstanding_amount", so_payment)
		self.assertNotIn("doc.outstanding_amount", so_payment)
		self.assertNotIn("per_billed", so_payment)

		line_payment = analysis_mod._payment_pending_amount_sql("Sales Invoice", True)
		self.assertIn("base_grand_total", line_payment)
		self.assertIn("outstanding_amount", line_payment)
		self._assert_no_order_columns_on_alias(line_payment, "doc")

		si_delivery = analysis_mod._delivery_pending_amount_sql("Sales Invoice", False)
		self.assertNotIn("doc.per_delivered", si_delivery)
		self.assertIn("so.per_delivered", si_delivery)
		self.assertIn("item_row.delivered_qty", si_delivery)
		self.assertIn("si_detail", si_delivery)
		self.assertNotIn("against_sales_invoice", si_delivery)
		self._assert_no_order_columns_on_alias(si_delivery, "doc")

		so_delivery = analysis_mod._delivery_pending_amount_sql("Sales Order", False)
		self.assertIn("doc.per_delivered", so_delivery)
		self.assertIn("item_row.delivered_qty", so_delivery)
		self.assertIn("item_row.base_net_amount", so_delivery)
		self.assertNotIn("is_stock_item", so_delivery)
		so_line = analysis_mod._delivery_pending_amount_sql("Sales Order", True)
		self.assertIn("item_row.delivered_qty", so_line)
		self.assertIn("item_row.base_net_amount", so_line)

		self.assertEqual(analysis_mod._pending_amount_exprs("Sales Invoice", "All", "All", False), [])
		payment_only = analysis_mod._pending_amount_exprs("Sales Invoice", "Pending", "Delivered", False)
		self.assertEqual([key for key, _sql in payment_only], ["payment_pending"])
		delivery_only = analysis_mod._pending_amount_exprs("Sales Invoice", "Paid", "Pending", False)
		self.assertEqual([key for key, _sql in delivery_only], ["delivery_pending"])

		frappe.db.sql(
			f"""
			EXPLAIN SELECT {payment} AS payment_pending, {si_delivery} AS delivery_pending
			FROM `tabSales Invoice` doc
			WHERE doc.docstatus = 1
			""",
			{"parenttype": "Sales Invoice"},
		)
		frappe.db.sql(
			f"""
			EXPLAIN SELECT {so_payment} AS payment_pending, {so_delivery} AS delivery_pending
			FROM `tabSales Order` doc
			WHERE doc.docstatus = 1
			""",
			{"parenttype": "Sales Order"},
		)
		line_delivery = analysis_mod._delivery_pending_amount_sql("Sales Invoice", True)
		frappe.db.sql(
			f"""
			EXPLAIN SELECT SUM({line_delivery}) AS delivery_pending
			FROM `tabSales Invoice` doc
			INNER JOIN `tabSales Invoice Item` item_row
				ON item_row.parent = doc.name AND item_row.parenttype = %(parenttype)s
			INNER JOIN `tabItem` item ON item.name = item_row.item_code
			{analysis_mod._item_tax_joins()}
			WHERE doc.docstatus = 1
			""",
			{"parenttype": "Sales Invoice"},
		)

	def _assert_no_order_columns_on_alias(self, sql: str, alias: str):
		for column in (
			"per_delivered",
			"per_billed",
			"advance_paid",
			"delivery_status",
			"billing_status",
			"skip_delivery_note",
		):
			self.assertNotIn(f"{alias}.{column}", sql)
			self.assertNotIn(f"{alias}.`{column}`", sql)

	def _explain_count(self, doctype: str, date_field: str, where_sql: str, values: dict):
		"""Parse the customer count query and the year-list query."""
		frappe.db.sql(
			f"""
			EXPLAIN SELECT COUNT(*) FROM (
				SELECT doc.customer
				FROM `tab{doctype}` doc
				WHERE {where_sql}
				GROUP BY doc.customer
			) t
			""",
			values,
		)
		frappe.db.sql(
			f"""
			EXPLAIN SELECT DISTINCT YEAR(doc.`{date_field}`) AS y
			FROM `tab{doctype}` doc
			WHERE {where_sql}
			""",
			values,
		)

	def test_validate_delivery_status(self):
		self.assertEqual(analysis_mod._validate_delivery_status(None), "All")
		self.assertEqual(analysis_mod._validate_delivery_status(" Delivered "), "Delivered")
		self.assertEqual(analysis_mod._validate_delivery_status("Pending"), "Pending")
		with self.assertRaises(Exception):
			analysis_mod._validate_delivery_status("Partly Delivered")

	def test_validate_status(self):
		self.assertEqual(analysis_mod._validate_status(None), "All")
		self.assertEqual(analysis_mod._validate_status(" Pending "), "Pending")
		self.assertEqual(analysis_mod._validate_status("Paid"), "Paid")
		with self.assertRaises(Exception):
			analysis_mod._validate_status("Submitted")
		with self.assertRaises(Exception):
			analysis_mod._validate_status("Cancelled")

	def test_validate_invoiced(self):
		self.assertEqual(analysis_mod._validate_invoiced(None), 0)
		self.assertEqual(analysis_mod._validate_invoiced(0), 0)
		self.assertEqual(analysis_mod._validate_invoiced("0"), 0)
		self.assertEqual(analysis_mod._validate_invoiced(1), 1)
		self.assertEqual(analysis_mod._validate_invoiced("1"), 1)
		self.assertEqual(analysis_mod._validate_invoiced(True), 1)

	def test_invoiced_conditions(self):
		self.assertIsNone(analysis_mod._invoiced_condition("Sales Invoice", 0))
		self.assertIsNone(analysis_mod._invoiced_condition("Sales Invoice", 1))

		pending = analysis_mod._invoiced_condition("Sales Order", 0)
		self.assertIn("NOT", pending)
		self.assertIn("billing_status", pending)
		self.assertIn("Fully Billed", pending)
		self.assertIn("Closed", pending)
		self.assertIn("per_billed", pending)

		invoiced = analysis_mod._invoiced_condition("Sales Order", 1)
		self.assertIn("Fully Billed", invoiced)
		self.assertIn("per_billed", invoiced)
		self.assertNotIn("NOT", invoiced)

		meta = DOCTYPE_META["Sales Order"]
		default, _values = analysis_mod._base_conditions(
			"Sales Order", "Co", meta, year=2026, month_nums=None, weeks=[], sales_persons=[]
		)
		default_sql = " ".join(default)
		self.assertIn("billing_status", default_sql)
		self.assertIn("NOT", default_sql)

		checked, _values = analysis_mod._base_conditions(
			"Sales Order",
			"Co",
			meta,
			year=2026,
			month_nums=None,
			weeks=[],
			sales_persons=[],
			invoiced=1,
		)
		checked_sql = " ".join(checked)
		self.assertIn("Fully Billed", checked_sql)
		self.assertNotIn("NOT", checked_sql)

		si_meta = DOCTYPE_META["Sales Invoice"]
		si_conditions, _values = analysis_mod._base_conditions(
			"Sales Invoice",
			"Co",
			si_meta,
			year=2026,
			month_nums=None,
			weeks=[],
			sales_persons=[],
			invoiced=1,
		)
		self.assertNotIn("billing_status", " ".join(si_conditions))
		self.assertNotIn("per_billed", " ".join(si_conditions))

	def test_base_conditions_so_no_is_return(self):
		meta = DOCTYPE_META["Sales Order"]
		conditions, _values = analysis_mod._base_conditions(
			"Sales Order", "Co", meta, year=2026, month_nums=None, weeks=[], sales_persons=[]
		)
		joined = " ".join(conditions)
		self.assertNotIn("is_return", joined)
		self.assertIn("transaction_date", joined)
		self.assertNotIn("DAYOFWEEK", joined)
		self.assertIn("billing_status", joined)

	def test_get_company_prefers_user_default(self):
		with (
			patch(
				"sales_person_analysis.api.analysis.frappe.defaults.get_user_default",
				return_value="User Co",
			) as get_default,
			patch(
				"sales_person_analysis.api.analysis.frappe.db.get_single_value",
			) as get_single,
		):
			self.assertEqual(analysis_mod._get_company(), "User Co")
		get_default.assert_called_once_with("Company")
		get_single.assert_not_called()

	def test_get_company_falls_back_to_global_defaults(self):
		with (
			patch(
				"sales_person_analysis.api.analysis.frappe.defaults.get_user_default",
				return_value=None,
			),
			patch(
				"sales_person_analysis.api.analysis.frappe.db.get_single_value",
				return_value="Global Co",
			) as get_single,
		):
			self.assertEqual(analysis_mod._get_company(), "Global Co")
		get_single.assert_called_once_with("Global Defaults", "default_company")

	def test_get_company_throws_when_unset(self):
		with (
			patch(
				"sales_person_analysis.api.analysis.frappe.defaults.get_user_default",
				return_value="",
			),
			patch(
				"sales_person_analysis.api.analysis.frappe.db.get_single_value",
				return_value=None,
			),
		):
			with self.assertRaises(Exception):
				analysis_mod._get_company()

	def test_get_years_falls_back_to_current(self):
		from frappe.utils import getdate

		with patch("sales_person_analysis.api.analysis.frappe.db.sql", return_value=[]):
			years = analysis_mod._get_years("Sales Invoice", "Any Co")
		self.assertEqual(years, [getdate().year])

	def test_inclusive_line_amount_keeps_mixed_rates(self):
		# Item A net 100 + 15 tax, item B net 200 + 0 tax, grand 315.
		# A net share of the invoice tax would be 105 and 210.
		taxed = analysis_mod.inclusive_line_amount(100, 15, 300, 15, 315)
		zero_rated = analysis_mod.inclusive_line_amount(200, 0, 300, 15, 315)
		self.assertAlmostEqual(taxed, 115)
		self.assertAlmostEqual(zero_rated, 200)
		self.assertAlmostEqual(taxed + zero_rated, 315)
		self.assertNotAlmostEqual(taxed, 105)
		self.assertNotAlmostEqual(zero_rated, 210)

	def test_inclusive_line_amount_scales_grand_total_discount(self):
		# Cash / non-trade discount leaves item nets and item tax unchanged
		# and reduces base_grand_total. 10% off 315 -> 283.5.
		taxed = analysis_mod.inclusive_line_amount(100, 15, 300, 15, 283.5)
		zero_rated = analysis_mod.inclusive_line_amount(200, 0, 300, 15, 283.5)
		self.assertAlmostEqual(taxed, 103.5)
		self.assertAlmostEqual(zero_rated, 180)
		self.assertAlmostEqual(taxed + zero_rated, 283.5)

	def test_inclusive_line_amount_keeps_credit_note_sign(self):
		# A full credit note is the positive case with every input negated.
		# Negative times negative over negative stays negative.
		taxed = analysis_mod.inclusive_line_amount(-100, -15, -300, -15, -315)
		zero_rated = analysis_mod.inclusive_line_amount(-200, 0, -300, -15, -315)
		self.assertAlmostEqual(taxed, -115)
		self.assertAlmostEqual(zero_rated, -200)
		self.assertAlmostEqual(taxed + zero_rated, -315)

		discounted = analysis_mod.inclusive_line_amount(-100, -15, -300, -15, -283.5)
		discounted_zero = analysis_mod.inclusive_line_amount(-200, 0, -300, -15, -283.5)
		self.assertAlmostEqual(discounted, -103.5)
		self.assertAlmostEqual(discounted_zero, -180)
		self.assertAlmostEqual(discounted + discounted_zero, -283.5)

	def test_return_amounts_are_not_negated_in_sql(self):
		sql = analysis_mod._parent_amount_sql() + analysis_mod._item_inclusive_amount_sql()
		self.assertIn("doc.base_grand_total", sql)
		self.assertNotIn("ABS(doc.base_grand_total)", sql)
		self.assertNotIn("-1 *", sql)
		self.assertNotIn("- doc.base_grand_total", sql)

	def test_format_accounting_amount_brackets_nonzero_returns(self):
		shown = analysis_mod.format_accounting_amount(-1234.56, precision=2)
		self.assertTrue(shown.startswith("(") and shown.endswith(")"))
		self.assertIn("1,234.56", shown)
		self.assertNotIn("-", shown)
		self.assertEqual(analysis_mod.format_accounting_amount(-1234.56, precision=2), shown)

		with_currency = analysis_mod.format_accounting_amount(-1234.56, currency="AED", precision=2)
		self.assertTrue(with_currency.startswith("(") and with_currency.endswith(")"))
		self.assertIn("1,234.56", with_currency)
		self.assertNotIn("-", with_currency)

	def test_format_accounting_amount_leaves_zero_and_positive_unbracketed(self):
		zero = analysis_mod.format_accounting_amount(0, precision=2)
		self.assertEqual(zero, "0.00")
		self.assertNotIn("(", zero)
		self.assertNotIn(")", zero)

		positive = analysis_mod.format_accounting_amount(1234.56, precision=2)
		self.assertEqual(positive, "1,234.56")
		self.assertNotIn("(", positive)

		# A rounded display zero must not pick up brackets.
		self.assertEqual(analysis_mod.format_accounting_amount(-0.001, precision=2), "0.00")

	def test_format_accounting_amount_does_not_change_net_math(self):
		invoice = 2500.0
		credit = -750.25
		net = invoice + credit
		self.assertAlmostEqual(net, 1749.75)
		self.assertLess(credit, 0)
		shown = analysis_mod.format_accounting_amount(credit, precision=2)
		self.assertTrue(shown.startswith("(") and shown.endswith(")"))
		self.assertEqual(analysis_mod.format_accounting_amount(net, precision=2), "1,749.75")
		# Display must not flip the stored sign and subtract the return again.
		self.assertNotAlmostEqual(invoice - credit, net)

	def test_excel_return_format_uses_brackets_and_keeps_numeric_amounts(self):
		plain = analysis_mod.accounting_excel_number_format()
		self.assertIn("(", plain)
		self.assertIn(")", plain)
		self.assertTrue(plain.endswith("#,##0.00") or plain.split(";")[-1] == "#,##0.00")

		with_currency = analysis_mod.accounting_excel_number_format("AED")
		self.assertIn("(", with_currency)
		self.assertIn("#,##0.00", with_currency)

		rows = analysis_mod._excel_rows(
			{
				"currency": "AED",
				"rows": [
					{"customer": "C1", "customer_name": "Alpha", "amount": 2500},
					{"customer": "C2", "customer_name": "Return Co", "amount": -1234.56},
					{"customer": "C3", "customer_name": "Zero Co", "amount": 0},
				],
				"grand_total": 1265.44,
			}
		)
		self.assertEqual(flt(rows[2][1]), -1234.56)
		self.assertEqual(flt(rows[3][1]), 0)
		self.assertAlmostEqual(flt(rows[1][1]) + flt(rows[2][1]) + flt(rows[3][1]), flt(rows[-1][1]))

		styles = analysis_mod._excel_accounting_styles(
			{"currency": "AED", "group_by": "Customer", "rows": [], "grand_total": 0}
		)
		self.assertEqual(styles["column_styles"][1], [1])
		self.assertIn("(", styles["styles"][1]["num_format"])
		self.assertNotIn("font_color", styles["styles"][1])
		self.assertNotIn("color", styles["styles"][1])
		self.assertNotIn("[Red]", styles["styles"][1]["num_format"])
		self.assertNotIn("[RED]", styles["styles"][1]["num_format"])

		invoice_styles = analysis_mod._excel_accounting_styles(
			{
				"currency": "AED",
				"group_by": "Invoice",
				"payment_pending_total": 0,
				"rows": [],
				"grand_total": 0,
			}
		)
		self.assertEqual(sorted(invoice_styles["column_styles"]), [2, 3])

	def test_inclusive_line_amount_no_tax_and_zero_base(self):
		self.assertAlmostEqual(analysis_mod.inclusive_line_amount(200, 0, 200, 0, 200), 200)
		self.assertAlmostEqual(analysis_mod.inclusive_line_amount(100, 15, 100, 15, 115), 115)
		self.assertAlmostEqual(analysis_mod.inclusive_line_amount(0, 0, 0, 0, 0), 0)
		self.assertAlmostEqual(analysis_mod.inclusive_line_amount(10, 0, 0, 0, 0), 10)

	def test_parent_amount_sql_is_vat_inclusive(self):
		sql = analysis_mod._parent_amount_sql()
		self.assertIn("base_grand_total", sql)
		self.assertNotIn("base_net_total", sql)
		self.assertNotIn("base_rounded_total", sql)

	def test_item_inclusive_sql_uses_item_wise_tax(self):
		joins = analysis_mod._item_tax_joins()
		expr = analysis_mod._item_inclusive_amount_sql()
		self.assertIn("tabItem Wise Tax Detail", joins)
		self.assertNotIn("category", joins)
		self.assertIn("doc_tax", joins)
		self.assertIn("item_tax", joins)
		self.assertIn("base_grand_total", expr)
		self.assertIn("base_net_amount", expr)
		self.assertIn("base_net_total", expr)

	def test_parent_query_sums_base_grand_total(self):
		captured = []

		def fake_sql(query, *args, **kwargs):
			captured.append(query)
			if "COUNT" in query:
				return [(0,)]
			if "COALESCE" in query:
				return [(0,)]
			return []

		with patch("sales_person_analysis.api.analysis.frappe.db.sql", side_effect=fake_sql):
			analysis_mod._query_parent_totals(
				"Sales Invoice",
				["doc.docstatus = 1"],
				{"parenttype": "Sales Invoice"},
				1,
				20,
				0,
			)
		joined = " ".join(captured)
		self.assertIn("doc.base_grand_total", joined)
		self.assertNotIn("base_net_total", joined)
		self.assertIn("GROUP BY doc.customer", joined)

	def test_parent_query_invoice_groups_by_document(self):
		captured = []

		def fake_sql(query, *args, **kwargs):
			captured.append(query)
			if "COUNT" in query:
				return [(0,)]
			if "COALESCE" in query:
				return [(0,)]
			return []

		with patch("sales_person_analysis.api.analysis.frappe.db.sql", side_effect=fake_sql):
			analysis_mod._query_parent_totals(
				"Sales Invoice",
				["doc.docstatus = 1"],
				{"parenttype": "Sales Invoice"},
				1,
				20,
				0,
				"Invoice",
			)
		joined = " ".join(captured)
		self.assertIn("doc.name AS invoice", joined)
		self.assertIn("GROUP BY doc.name, doc.customer", joined)
		self.assertIn("doc.base_grand_total", joined)
		self.assertNotIn("tabSales Invoice Item", joined)

	def test_parent_query_item_uses_line_amounts(self):
		captured = []

		def fake_sql(query, *args, **kwargs):
			captured.append(query)
			if "COUNT" in query:
				return [(0,)]
			if "COALESCE" in query:
				return [(0,)]
			return []

		with patch("sales_person_analysis.api.analysis.frappe.db.sql", side_effect=fake_sql):
			analysis_mod._query_parent_totals(
				"Sales Invoice",
				["doc.docstatus = 1"],
				{"parenttype": "Sales Invoice"},
				1,
				20,
				0,
				"Item",
			)
		joined = " ".join(captured)
		self.assertIn("item_row.item_code AS item", joined)
		self.assertIn("GROUP BY item_row.item_code", joined)
		self.assertIn("tabSales Invoice Item", joined)
		self.assertIn("tabItem Wise Tax Detail", joined)

	def test_item_group_query_sums_inclusive_lines(self):
		captured = []

		def fake_sql(query, *args, **kwargs):
			captured.append(query)
			if "COUNT" in query:
				return [(0,)]
			if "COALESCE" in query:
				return [(0,)]
			return []

		with patch("sales_person_analysis.api.analysis.frappe.db.sql", side_effect=fake_sql):
			analysis_mod._query_with_item_groups(
				"Sales Invoice",
				analysis_mod.DOCTYPE_META["Sales Invoice"],
				["doc.docstatus = 1"],
				{"parenttype": "Sales Invoice"},
				["Products"],
				1,
				20,
				0,
			)
		joined = " ".join(captured)
		self.assertIn("tabItem Wise Tax Detail", joined)
		self.assertNotIn("category", joined)
		self.assertIn("doc.base_grand_total", joined)
		self.assertNotIn("SUM(item_row.base_net_amount)", joined)
		self.assertIn("GROUP BY doc.customer", joined)

	def test_item_query_groups_by_item_group(self):
		captured = []

		def fake_sql(query, *args, **kwargs):
			captured.append(query)
			if "COUNT" in query:
				return [(0,)]
			if "COALESCE" in query:
				return [(0,)]
			return []

		with patch("sales_person_analysis.api.analysis.frappe.db.sql", side_effect=fake_sql):
			analysis_mod._query_with_item_groups(
				"Sales Invoice",
				analysis_mod.DOCTYPE_META["Sales Invoice"],
				["doc.docstatus = 1"],
				{"parenttype": "Sales Invoice"},
				["Products"],
				1,
				20,
				0,
				"Item Group",
			)
		joined = " ".join(captured)
		self.assertIn("item_row.item_group, item.item_group) AS item_group", joined)
		self.assertIn("GROUP BY IFNULL(item_row.item_group, item.item_group)", joined)
		self.assertIn("item.item_group IN %(item_groups)s", joined)


def frappe_dict(**kwargs):
	import frappe

	return frappe._dict(kwargs)

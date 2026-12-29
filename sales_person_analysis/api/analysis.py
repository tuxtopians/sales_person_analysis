# Copyright (c) 2026, Savad Ibrahim and Contributors
# License: MIT

"""Customer-wise sales APIs for Sales Person Wise Analysis.

Who can see rows is decided by Sales Person Analysis Settings (role scope),
not by where a Sales Person sits in the tree. See api.scope.

Amount rules
------------
- Amounts are VAT-inclusive and in company currency (base_*).
- No item-group filter: SUM(parent.base_grand_total) per customer.
  base_grand_total is the customer total after exclusive and inclusive tax.
  The rounded payable (base_rounded_total) is not used.
- With an item-group filter: each matching item row is base_net_amount plus
  that row's Item Wise Tax Detail amounts, scaled by
  base_grand_total / (base_net_total + the document's customer tax) so a
  document's rows sum to its base_grand_total. Mixed tax rates stay on the
  rows that were taxed. See inclusive_line_amount(). Sales Taxes and Charges
  has no category column in ERPNext v16, so sales tax rows are not filtered
  by tax category.
- Salesperson filter uses EXISTS on Sales Team so multi-person documents are
  counted once. Amounts are not weighted by allocated_percentage. A credit
  note with no Sales Team of its own inherits the team on return_against,
  so ERPNext's Return button still lets that invoice show and reduce the
  salesperson's figures.
- SI and SO amounts are never combined in one result set.
- Submitted credit notes (Sales Invoice, is_return = 1, docstatus = 1) are
  included. ERPNext already stores their base_grand_total, base_net_amount,
  and item-wise tax as negative numbers, so the SUM subtracts the return.
  Do not negate those amounts again. Week and month use the credit note's
  own posting_date. Drafts and cancelled credit notes stay out. Group by
  Invoice lists each credit note as its own row, marked is_return.
- Payment status filters submitted documents only. Pending means money is
  still due: a Sales Invoice with outstanding_amount > 0, or a Sales Order
  whose order total is not covered by payments on linked submitted invoices
  plus only the part of advance_paid that has not already been allocated to
  those invoices. Allocating an advance onto an invoice reduces the invoice
  outstanding and leaves advance_paid in place, so that slice is counted
  with the invoice and is not added again. Paid means nothing is left to
  collect. All is both, and it is the default. A credit note has no amount
  left to collect, so it is Paid, not Pending. Closed Sales Orders are Paid,
  not Pending: closing stops collection on this report. A credit note linked
  to an order is not treated as money still owed, so a settled invoice plus
  return does not keep the order Pending. Cancelled documents are never
  included.
- Delivery status is a separate filter on the same submitted documents.
  Pending means stock is still to deliver. Delivered means nothing is left
  to deliver (including Closed / Completed orders, and invoices whose
  linked order or Delivery Note is already done). All is both, and it is
  the default. See _delivery_condition. per_delivered, per_billed,
  advance_paid, delivery_status, and skip_delivery_note exist only on
  Sales Order. Sales Invoice delivery uses the invoice's own rows
  (delivered_qty, Delivery Note links, update_stock, credit notes) and
  reads those order columns only from a linked Sales Order.
- Clicking Payment Pending adds a Payment Pending column: the company-currency
  amount still to collect (invoice outstanding, or the order balance). Clicking
  Delivery Pending adds a Delivery Pending column: the VAT-inclusive value of
  the lines that are still not delivered, totalled. A Sales Order line counts
  while its delivered_qty is below qty, including bundles and non-stock rows.
  A partly shipped line contributes only the undelivered share of that line.
  If those lines already look fully delivered but the order is still pending,
  the column uses the order total times (100 - per_delivered) / 100 so it
  does not show zero. A Sales Invoice line counts when it is still company
  stock to ship. All and the settled chips leave those columns off. The sales
  amount column stays the document total either way.
- Sales Order has an Invoiced flag, unchecked by default. Unchecked means
  not fully billed (Not Billed or Partly Billed). Checked means invoiced:
  Fully Billed, Closed, or per_billed at ERPNext's 99.999999 cutoff. See
  _invoiced_condition. Sales Invoice ignores the flag.
- Sales Order has no return document of its own. When a submitted order
  has a linked invoice and a linked credit note (Sales Invoice Item.sales_order),
  Sales Order mode adds that credit note's already-negative base_grand_total
  so the order total is net of the return. An order with no linked return
  stays the submitted order total. Item and item-group rows scale to the
  same net so they still sum to the order figure.
- Group by Customer or Invoice without an item-group filter uses each
  document's base_grand_total (Sales Order: net of linked returns). Group
  by Item or Item Group, and any group once an item-group filter is on,
  uses inclusive_line_amount() so a document's lines still sum to that
  document total.
- A customer filter (customers / customer) limits rows to those documents.
  The desk page sets it when a customer row is clicked, then groups by Invoice.
"""

from __future__ import annotations

import re

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from sales_person_analysis.api.period import (
	hierarchy_options,
	parse_week_list,
	resolve_months,
	week_of_month_sql,
)
from sales_person_analysis.api.scope import (
	enforce_sales_person_filter,
	public_restriction,
	restriction_context,
)
from sales_person_analysis.constants import (
	ALLOWED_DOCTYPES,
	DEFAULT_PAGE_SIZE,
	DELIVERY_ALL,
	DELIVERY_DELIVERED,
	DELIVERY_PENDING,
	DELIVERY_STATUSES,
	DOCUMENT_STATUSES,
	GROUP_BY_OPTIONS,
	GROUP_CUSTOMER,
	GROUP_INVOICE,
	GROUP_ITEM,
	GROUP_ITEM_GROUP,
	INVOICED_NO,
	INVOICED_YES,
	MAX_EXPORT_FILENAME,
	MAX_EXPORT_ROWS,
	STATUS_ALL,
	STATUS_PAID,
	STATUS_PENDING,
)

# Guard for a document whose net and customer tax are both zero.
_TAX_EPSILON = 1e-7

DOCTYPE_META = {
	"Sales Invoice": {
		"date_field": "posting_date",
		"item_doctype": "Sales Invoice Item",
		# Credit notes use this field. Submitted ones are included; the amounts
		# are already negative. Sales Order has no return document.
		"has_is_return": True,
	},
	"Sales Order": {
		"date_field": "transaction_date",
		"item_doctype": "Sales Order Item",
		"has_is_return": False,
	},
}


@frappe.whitelist()
def get_filter_options(
	doctype: str = "Sales Invoice",
	status: str | None = None,
	delivery_status: str | None = None,
	invoiced=None,
):
	"""Return sales persons, item groups, years, and period hierarchy options."""
	doctype = _validate_doctype(doctype)
	status = _validate_status(status)
	delivery_status = _validate_delivery_status(delivery_status)
	invoiced = _validate_invoiced(invoiced)
	ctx = _scope_or_throw()
	company = _get_company()
	if ctx["restricted"]:
		sales_persons = list(ctx["allowed_sales_persons"])
		year_sales_persons = sales_persons
	else:
		sales_persons = _get_sales_persons()
		year_sales_persons = None

	return {
		"company": company,
		"currency": frappe.get_cached_value("Company", company, "default_currency") or "",
		"sales_persons": sales_persons,
		"item_groups": _get_item_groups(),
		"years": _get_years(doctype, company, year_sales_persons, status, delivery_status, invoiced),
		"status": status,
		"delivery_status": delivery_status,
		"invoiced": invoiced,
		"period": hierarchy_options(year=getdate().year),
		"restriction": public_restriction(ctx),
	}


@frappe.whitelist()
def get_period_options(half=None, quarter=None, year=None):
	"""Cascading Half → Quarter → Month options, plus week labels for year."""
	return hierarchy_options(half=half, quarter=quarter, year=year)


@frappe.whitelist()
def get_customer_wise_sales(filters=None):
	"""Paginated customer-wise sales for the selected document type and filters."""
	filters = frappe._dict(frappe.parse_json(filters) if isinstance(filters, str) else (filters or {}))
	# Ignore a client-supplied allow-list. Export uses this same method.
	filters.pop("allowed_sales_persons", None)
	doctype = _validate_doctype(filters.get("doctype") or "Sales Invoice")
	status = _validate_status(filters.get("status"))
	delivery_status = _validate_delivery_status(filters.get("delivery_status"))
	invoiced = _validate_invoiced(filters.get("invoiced"))
	group_by = _validate_group_by(filters.get("group_by"))

	page = max(cint(filters.get("page") or 1), 1)
	page_size = cint(filters.get("page_size") or DEFAULT_PAGE_SIZE)
	page_size = min(max(page_size, 1), 200)
	export = cint(filters.get("export"))

	year = cint(filters.get("year"))
	if not year:
		frappe.throw(_("Year is required"))

	# Apply the role scope before the empty-period shortcut, so a user with
	# no mapped role cannot hide behind an empty filter combination.
	sales_persons = enforce_sales_person_filter(_parse_names(filters.get("sales_persons")))
	company = _get_company()
	customers = _parse_customers(filters)

	month_nums = resolve_months(filters.get("half"), filters.get("quarter"), filters.get("months"))
	if month_nums is not None and not month_nums:
		return _empty_result(company, doctype, page, page_size, status, delivery_status, group_by, invoiced)

	weeks = parse_week_list(filters.get("weeks"))
	item_groups = _parse_names(filters.get("item_groups"))

	meta = DOCTYPE_META[doctype]
	conditions, values = _base_conditions(
		doctype,
		company,
		meta,
		year,
		month_nums,
		weeks,
		sales_persons,
		status,
		delivery_status,
		customers,
		invoiced,
	)

	if _uses_item_level(group_by, item_groups):
		rows, grand_total, group_count, pending_totals = _query_with_item_groups(
			doctype,
			meta,
			conditions,
			values,
			item_groups,
			page,
			page_size,
			export,
			group_by,
			status,
			delivery_status,
		)
	else:
		rows, grand_total, group_count, pending_totals = _query_parent_totals(
			doctype,
			conditions,
			values,
			page,
			page_size,
			export,
			group_by,
			status,
			delivery_status,
		)

	currency = frappe.get_cached_value("Company", company, "default_currency") or ""
	result = {
		"company": company,
		"currency": currency,
		"doctype": doctype,
		"status": status,
		"delivery_status": delivery_status,
		"invoiced": invoiced,
		"group_by": group_by,
		"customers": customers,
		"rows": rows,
		"grand_total": flt(grand_total),
		"customer_count": cint(group_count),
		"page": page,
		"page_size": page_size if not export else len(rows),
		"total_pages": max(1, (cint(group_count) + page_size - 1) // page_size) if page_size else 1,
	}
	return _attach_pending_totals(result, status, delivery_status, pending_totals)


@frappe.whitelist()
def export_customer_wise_sales(filters=None):
	"""Download the customer-wise report as a short-named Excel workbook.

	The desk page used to pass the result rows as downloadify's title, so the
	saved file was named after every customer and amount. Excel will not open
	that. This method keeps the name to SPA_<Doctype>_<Year>.xlsx and puts the
	rows in the workbook.
	"""
	parsed = frappe.parse_json(filters) if isinstance(filters, str) else (filters or {})
	parsed = frappe._dict(parsed)
	parsed["export"] = 1
	parsed["page"] = 1
	data = get_customer_wise_sales(parsed)

	from frappe.utils.xlsxutils import make_xlsx

	xlsx_file = make_xlsx(_excel_rows(data), _("Sales Person Analysis"))
	frappe.response["filename"] = _export_filename(data.get("doctype"), parsed.get("year"))
	frappe.response["filecontent"] = xlsx_file.getvalue()
	frappe.response["type"] = "binary"


def _export_filename(doctype: str | None = None, year=None) -> str:
	"""Short, filesystem-safe .xlsx name. Report data must never go in here."""
	parts = ["SPA"]
	slug = re.sub(r"[^A-Za-z0-9]+", "_", str(doctype or "").strip()).strip("_")
	if slug:
		parts.append(slug)
	year_num = cint(year)
	if year_num:
		parts.append(str(year_num))
	stem = "_".join(parts) or "SPA"
	max_stem = max(1, MAX_EXPORT_FILENAME - len(".xlsx"))
	stem = stem[:max_stem].rstrip("._") or "SPA"
	return f"{stem}.xlsx"


def _pending_column_keys(data) -> list[str]:
	"""Pending value columns present on this result, in sheet order."""
	data = data or {}
	keys = []
	if "payment_pending_total" in data:
		keys.append("payment_pending")
	if "delivery_pending_total" in data:
		keys.append("delivery_pending")
	return keys


def _pending_column_header(key: str, currency: str) -> str:
	label = _("Payment Pending") if key == "payment_pending" else _("Delivery Pending")
	if currency:
		return f"{label} ({currency})"
	return label


def _excel_rows(data) -> list:
	"""Grouped sheet: identity columns, VAT-inclusive amount, pending values, total."""
	data = data or {}
	group_by = _validate_group_by(data.get("group_by"))
	doctype = data.get("doctype") or "Sales Invoice"
	currency = data.get("currency") or ""
	amount_header = _("Sales Amount incl. VAT")
	if currency:
		amount_header = f"{amount_header} ({currency})"
	pending_keys = _pending_column_keys(data)
	headers = _excel_headers(group_by, doctype, amount_header)
	headers.extend(_pending_column_header(key, currency) for key in pending_keys)
	rows = [headers]
	for row in data.get("rows") or []:
		rows.append(_excel_data_row(group_by, row, pending_keys))
	money = [flt(data.get("grand_total"))]
	for key in pending_keys:
		total_key = "payment_pending_total" if key == "payment_pending" else "delivery_pending_total"
		money.append(flt(data.get(total_key)))
	identity_count = len(headers) - len(money)
	blank = [""] * max(identity_count - 1, 0)
	rows.append([_("Grand Total (incl. VAT)"), *blank, *money])
	return rows


def _excel_headers(group_by: str, doctype: str, amount_header: str) -> list:
	if group_by == GROUP_INVOICE:
		doc_label = _("Invoice") if doctype == "Sales Invoice" else _("Order")
		return [doc_label, _("Customer"), amount_header]
	if group_by == GROUP_ITEM:
		return [_("Item"), amount_header]
	if group_by == GROUP_ITEM_GROUP:
		return [_("Item Group"), amount_header]
	return [_("Customer"), amount_header]


def _excel_data_row(group_by: str, row, pending_keys: list[str] | None = None) -> list:
	amount = flt(row.get("amount"))
	if group_by == GROUP_INVOICE:
		invoice = row.get("invoice") or ""
		if cint(row.get("is_return")) and invoice:
			invoice = f"{invoice} ({_('Return')})"
		cells = [
			invoice,
			row.get("customer_name") or row.get("customer") or "",
			amount,
		]
	elif group_by == GROUP_ITEM:
		cells = [row.get("item_name") or row.get("item") or "", amount]
	elif group_by == GROUP_ITEM_GROUP:
		cells = [row.get("item_group") or "", amount]
	else:
		cells = [row.get("customer_name") or row.get("customer") or "", amount]
	for key in pending_keys or []:
		cells.append(flt(row.get(key)))
	return cells


def _empty_result(
	company,
	doctype,
	page,
	page_size,
	status=STATUS_ALL,
	delivery_status=DELIVERY_ALL,
	group_by=GROUP_CUSTOMER,
	invoiced=INVOICED_NO,
):
	currency = frappe.get_cached_value("Company", company, "default_currency") or ""
	result = {
		"company": company,
		"currency": currency,
		"doctype": doctype,
		"status": status,
		"delivery_status": delivery_status,
		"invoiced": _validate_invoiced(invoiced),
		"group_by": _validate_group_by(group_by),
		"customers": [],
		"rows": [],
		"grand_total": 0.0,
		"customer_count": 0,
		"page": page,
		"page_size": page_size,
		"total_pages": 1,
	}
	return _attach_pending_totals(result, status, delivery_status)


def _attach_pending_totals(result, status, delivery_status, pending_totals=None):
	"""Add pending-value totals only for the Pending chip that was clicked."""
	pending_totals = pending_totals or {}
	if status == STATUS_PENDING:
		result["payment_pending_total"] = flt(pending_totals.get("payment_pending"))
	if delivery_status == DELIVERY_PENDING:
		result["delivery_pending_total"] = flt(pending_totals.get("delivery_pending"))
	return result


def _validate_doctype(doctype: str) -> str:
	doctype = (doctype or "").strip()
	if doctype not in ALLOWED_DOCTYPES:
		frappe.throw(_("Document Type must be Sales Invoice or Sales Order"))
	return doctype


def _validate_status(status: str | None) -> str:
	status = (status or STATUS_ALL).strip()
	if status not in DOCUMENT_STATUSES:
		frappe.throw(_("Status must be Pending, Paid, or All"))
	return status


def _validate_delivery_status(delivery_status: str | None) -> str:
	delivery_status = (delivery_status or DELIVERY_ALL).strip()
	if delivery_status not in DELIVERY_STATUSES:
		frappe.throw(_("Delivery status must be All, Delivered, or Pending"))
	return delivery_status


def _validate_invoiced(invoiced) -> int:
	"""0 = not invoiced (default). 1 = invoiced. Sales Invoice ignores the value."""
	return INVOICED_YES if cint(invoiced) else INVOICED_NO


def _validate_group_by(group_by: str | None) -> str:
	group_by = (group_by or GROUP_CUSTOMER).strip()
	if group_by not in GROUP_BY_OPTIONS:
		frappe.throw(_("Group by must be Invoice, Customer, Item, or Item Group"))
	return group_by


def _uses_item_level(group_by: str, item_groups) -> bool:
	"""Item and Item Group always need lines. An item-group chip does too."""
	group_by = _validate_group_by(group_by)
	return bool(item_groups) or group_by in (GROUP_ITEM, GROUP_ITEM_GROUP)


def _group_spec(group_by: str, doctype: str | None = None):
	"""SELECT / GROUP BY / ORDER BY for one grouping. {amount} is filled later."""
	group_by = _validate_group_by(group_by)
	if group_by == GROUP_INVOICE:
		return_cols = ""
		if doctype == "Sales Invoice":
			return_cols = (
				", MAX(IFNULL(doc.is_return, 0)) AS is_return, "
				"MAX(IFNULL(doc.return_against, '')) AS return_against"
			)
		return frappe._dict(
			select=(
				"doc.name AS name, doc.name AS invoice, doc.customer AS customer, "
				f"MAX(doc.customer_name) AS customer_name, SUM({{amount}}) AS amount{return_cols}"
			),
			group="doc.name, doc.customer",
			order="amount DESC, name ASC",
			count_group="doc.name",
		)
	if group_by == GROUP_ITEM:
		return frappe._dict(
			select=(
				"item_row.item_code AS item_code, item_row.item_code AS item, "
				"MAX(IFNULL(NULLIF(item_row.item_name, ''), item.item_name)) AS item_name, "
				"SUM({amount}) AS amount"
			),
			group="item_row.item_code",
			order="amount DESC, item_code ASC",
			count_group="item_row.item_code",
		)
	if group_by == GROUP_ITEM_GROUP:
		return frappe._dict(
			select=("IFNULL(item_row.item_group, item.item_group) AS item_group, SUM({amount}) AS amount"),
			group="IFNULL(item_row.item_group, item.item_group)",
			order="amount DESC, item_group ASC",
			count_group="IFNULL(item_row.item_group, item.item_group)",
		)
	return frappe._dict(
		select=("doc.customer AS customer, MAX(doc.customer_name) AS customer_name, SUM({amount}) AS amount"),
		group="doc.customer",
		order="amount DESC, customer_name ASC",
		count_group="doc.customer",
	)


def _payment_condition(doctype: str, status: str, alias: str = "doc") -> str | None:
	"""SQL predicate for the payment filter. None means every submitted document.

	Sales Invoice uses outstanding_amount only. per_billed and advance_paid
	are Sales Order columns and are not read here for an invoice.
	"""
	status = _validate_status(status)
	if status == STATUS_ALL:
		return None
	if doctype == "Sales Invoice":
		compare = ">" if status == STATUS_PENDING else "<="
		return f"IFNULL({alias}.outstanding_amount, 0) {compare} 0"
	# Closing a Sales Order stops remaining work. It must not stay Pending
	# even when amount_due is still positive (returns, unbilled qty).
	closed = f"{alias}.status = 'Closed'"
	due = _sales_order_amount_due_sql(alias)
	if status == STATUS_PENDING:
		return f"(NOT ({closed}) AND {due} > 0)"
	if status == STATUS_PAID:
		return f"({closed} OR {due} <= 0)"
	return None


def _sales_order_amount_due_sql(alias: str = "doc") -> str:
	"""Order total still to collect, in the order's currency.

	Collected is payments on linked submitted invoices (grand_total minus
	outstanding_amount) plus the order advance that has not been allocated
	to those invoices. ERPNext keeps advance_paid after the advance is
	allocated: the Advance Payment Ledger still points at the order, and the
	invoice outstanding drops by the allocated amount. Adding advance_paid
	on top of the invoice payment counts that money twice. The allocated
	slice is the Sales Invoice Advance row whose Payment Entry or Journal
	Entry still references this order, and it is subtracted from advance_paid.
	The difference is not clamped. Credit notes are left out: their negative
	grand_total would otherwise look like money still owed after the original
	invoice is settled.
	"""
	order_total = (
		f"CASE WHEN IFNULL({alias}.rounded_total, 0) = 0 "
		f"THEN IFNULL({alias}.grand_total, 0) ELSE {alias}.rounded_total END"
	)
	# Submitted, non-return invoices billed from this order. One invoice once.
	linked_si = f"""si.docstatus = 1
			AND IFNULL(si.is_return, 0) = 0
			AND EXISTS (
				SELECT 1 FROM `tabSales Invoice Item` sii
				WHERE sii.parent = si.name
					AND sii.sales_order = {alias}.name
			)"""
	invoice_collections = f"""IFNULL((
		SELECT SUM(IFNULL(si.grand_total, 0) - IFNULL(si.outstanding_amount, 0))
		FROM `tabSales Invoice` si
		WHERE {linked_si}
	), 0)"""
	# Advance rows on those invoices whose payment was taken against this order.
	# After reconciliation the payment reference points at the invoice and keeps
	# advance_voucher_* on the order, or a remainder row still references the order.
	allocated_to_invoices = f"""IFNULL((
		SELECT SUM(IFNULL(sia.allocated_amount, 0))
		FROM `tabSales Invoice Advance` sia
		INNER JOIN `tabSales Invoice` si ON si.name = sia.parent
		WHERE sia.parenttype = 'Sales Invoice'
			AND {linked_si}
			AND (
				(
					sia.reference_type = 'Payment Entry'
					AND EXISTS (
						SELECT 1
						FROM `tabPayment Entry Reference` per
						INNER JOIN `tabPayment Entry` pe ON pe.name = per.parent
						WHERE per.parent = sia.reference_name
							AND per.parenttype = 'Payment Entry'
							AND pe.docstatus = 1
							AND (
								(
									per.advance_voucher_type = 'Sales Order'
									AND per.advance_voucher_no = {alias}.name
								)
								OR (
									per.reference_doctype = 'Sales Order'
									AND per.reference_name = {alias}.name
								)
							)
					)
				)
				OR (
					sia.reference_type = 'Journal Entry'
					AND EXISTS (
						SELECT 1
						FROM `tabJournal Entry Account` jea
						INNER JOIN `tabJournal Entry` je ON je.name = jea.parent
						WHERE jea.parent = sia.reference_name
							AND jea.parenttype = 'Journal Entry'
							AND je.docstatus = 1
							AND (
								(
									jea.advance_voucher_type = 'Sales Order'
									AND jea.advance_voucher_no = {alias}.name
								)
								OR (
									jea.reference_type = 'Sales Order'
									AND jea.reference_name = {alias}.name
								)
							)
					)
				)
			)
	), 0)"""
	# Unallocated advance can be negative when the books allocated more than
	# advance_paid. Leave that visible. Do not clamp it to zero or to the order.
	collected = (
		f"(IFNULL({alias}.advance_paid, 0) - ({allocated_to_invoices})) + ({invoice_collections})"
	)
	return f"(({order_total}) - ({collected}))"


def _delivery_condition(doctype: str, delivery_status: str, alias: str = "doc") -> str | None:
	"""SQL predicate for the delivery filter. None means every submitted document."""
	delivery_status = _validate_delivery_status(delivery_status)
	if delivery_status == DELIVERY_ALL:
		return None
	if doctype == "Sales Order":
		delivered = _sales_order_delivered_sql(alias)
		if delivery_status == DELIVERY_DELIVERED:
			return delivered
		return f"NOT {delivered}"
	pending = _sales_invoice_pending_delivery_sql(alias)
	if delivery_status == DELIVERY_PENDING:
		return pending
	return f"NOT ({pending})"


def _sales_order_delivered_sql(alias: str = "doc") -> str:
	"""Sales Order with nothing left for the company to ship.

	Closing a Sales Order sets status = Closed and leaves delivery_status as
	Not Delivered / Partly Delivered, so fulfilment reports must use status.
	Completed and To Bill mean delivery already finished. Fully Delivered,
	Not Applicable, skip-delivery, and the status_updater per_delivered
	cutoff are the same signals ERPNext uses on the order itself.
	"""
	return (
		f"(IFNULL({alias}.skip_delivery_note, 0) = 1 "
		f"OR {alias}.status IN ('Closed', 'Completed', 'To Bill') "
		f"OR {alias}.delivery_status IN ('Fully Delivered', 'Not Applicable', 'Closed') "
		f"OR IFNULL({alias}.per_delivered, 0) >= 99.999999)"
	)


def _si_line_awaiting_delivery_sql(doc_alias: str = "doc", row_alias: str = "sii") -> str:
	"""One Sales Invoice row that still has company stock to ship.

	Same rule as the delivery filter. per_delivered is read only from the
	linked Sales Order (`so`), never from the invoice.
	"""
	so_delivered = _sales_order_delivered_sql("so")
	return f"""IFNULL({doc_alias}.update_stock, 0) = 0
		AND IFNULL({doc_alias}.is_return, 0) = 0
		AND item.is_stock_item = 1
		AND IFNULL({row_alias}.delivered_by_supplier, 0) = 0
		AND IFNULL({row_alias}.dn_detail, '') = ''
		AND IFNULL({row_alias}.delivery_note, '') = ''
		AND IFNULL({row_alias}.qty, 0) - IFNULL({row_alias}.delivered_qty, 0) > 0.000001
		AND NOT EXISTS (
			SELECT 1
			FROM `tabDelivery Note Item` dni
			INNER JOIN `tabDelivery Note` dn ON dn.name = dni.parent
			WHERE dn.docstatus = 1
				AND IFNULL(dn.is_return, 0) = 0
				AND dni.si_detail = {row_alias}.name
		)
		AND (
			IFNULL({row_alias}.so_detail, '') = ''
			OR NOT EXISTS (
				SELECT 1
				FROM `tabSales Order Item` soi
				INNER JOIN `tabSales Order` so ON so.name = soi.parent
				WHERE soi.name = {row_alias}.so_detail
					AND so.docstatus = 1
					AND (
						{so_delivered}
						OR IFNULL(soi.delivered_qty, 0)
							>= IFNULL(soi.qty, 0) - 0.000001
					)
			)
		)"""


def _so_line_awaiting_delivery_sql(doc_alias: str = "doc", row_alias: str = "item_row") -> str:
	"""One Sales Order row that still has quantity to ship.

	Bundles and non-stock rows are included. ERPNext records what has already
	shipped on delivered_qty. A closed or fully delivered order contributes
	nothing even when a line qty was left behind.
	"""
	return f"""NOT {_sales_order_delivered_sql(doc_alias)}
		AND IFNULL({row_alias}.qty, 0) - IFNULL({row_alias}.delivered_qty, 0) > 0.000001"""


def _invoiced_condition(doctype: str, invoiced, alias: str = "doc") -> str | None:
	"""SQL predicate for the Sales Order invoiced flag. None for Sales Invoice.

	Unchecked (default) is still to bill: Not Billed or Partly Billed.
	Checked is invoiced: Fully Billed, Closed, or per_billed at ERPNext's
	99.999999 cutoff. Closed billing is done work, same as delivery Closed.
	"""
	if doctype != "Sales Order":
		return None
	invoiced = _validate_invoiced(invoiced)
	billed = (
		f"({alias}.billing_status IN ('Fully Billed', 'Closed') "
		f"OR IFNULL({alias}.per_billed, 0) >= 99.999999)"
	)
	if invoiced:
		return billed
	return f"NOT {billed}"


def _sales_invoice_pending_delivery_sql(alias: str = "doc") -> str:
	"""Invoice still has company stock to deliver.

	Sales Invoice has no per_delivered column (that percent lives on Sales
	Order, and on the linked order below as so.per_delivered). Pending is
	update_stock off, not a credit note, and a stock row whose qty is still
	above delivered_qty. ERPNext's status updater writes that delivered_qty
	from Delivery Note Item.si_detail, so a parent-level against_sales_invoice
	match is not used: one delivered line must not mark the whole invoice
	delivered.

	A row created from a Delivery Note (dn_detail or delivery_note) is
	already delivered, as is a row a submitted Delivery Note item points at
	(si_detail). Drop-ship rows are left out: ERPNext does not make a
	Delivery Note for them. Non-stock rows are not delivery work, so a
	service-only invoice is Delivered. An update_stock invoice is Delivered
	because the stock move happens on submit. A credit note is Delivered.
	An invoice billed from a Sales Order is Delivered once that order (or
	the order item) has nothing left to ship, which is the usual
	SO → DN → SI flow: dn_detail stays empty and delivered_qty stays 0.
	"""
	return f"""EXISTS (
		SELECT 1
		FROM `tabSales Invoice Item` sii
		INNER JOIN `tabItem` item ON item.name = sii.item_code
		WHERE sii.parent = {alias}.name
			AND {_si_line_awaiting_delivery_sql(alias, "sii")}
	)"""


def _company_rate_sql(alias: str = "doc") -> str:
	"""Transaction currency to company currency. A missing rate stays at 1."""
	return f"IF(IFNULL({alias}.conversion_rate, 0) = 0, 1, {alias}.conversion_rate)"


def _payment_pending_document_sql(doctype: str, alias: str = "doc") -> str:
	"""Company-currency amount still to collect on one document.

	Sales Invoice uses outstanding_amount. Sales Order uses the same balance
	as the payment filter, scaled by the order conversion rate. per_billed
	is not a Sales Invoice column and is not used.
	"""
	if doctype == "Sales Invoice":
		return f"(IFNULL({alias}.outstanding_amount, 0) * ({_company_rate_sql(alias)}))"
	return f"(({_sales_order_amount_due_sql(alias)}) * ({_company_rate_sql(alias)}))"


def _undelivered_fraction_sql(row_alias: str = "item_row") -> str:
	"""Share of the row qty that is still to ship. Over-delivery contributes nothing."""
	qty = f"IFNULL({row_alias}.qty, 0)"
	delivered = f"IFNULL({row_alias}.delivered_qty, 0)"
	return f"""CASE
		WHEN ABS({qty}) < 0.000001 THEN 0
		WHEN {qty} - {delivered} < 0 THEN 0
		ELSE ({qty} - {delivered}) / {qty}
	END"""


def _line_delivery_pending_sql(doctype: str) -> str:
	"""VAT-inclusive value of the quantity on one row that is still to ship.

	A row that is fully delivered contributes nothing. A partly delivered row
	contributes that line's value times the undelivered share of its qty.
	"""
	if doctype == "Sales Invoice":
		awaiting = _si_line_awaiting_delivery_sql("doc", "item_row")
	else:
		awaiting = _so_line_awaiting_delivery_sql("doc", "item_row")
	return f"""CASE
		WHEN {awaiting} THEN ({_item_inclusive_amount_sql()}) * ({_undelivered_fraction_sql("item_row")})
		ELSE 0
	END"""


def _payment_pending_amount_sql(doctype: str, item_level: bool) -> str:
	"""Pending collection for the query grain.

	A line takes its share of the document balance so filtered item groups
	still sum to the outstanding that belongs to those lines.
	"""
	document_pending = _payment_pending_document_sql(doctype)
	if not item_level:
		return document_pending
	return f"""CASE
		WHEN ABS(doc.base_grand_total) < 0.0000001 THEN 0
		ELSE ({_item_inclusive_amount_sql()}) * ({document_pending}) / doc.base_grand_total
	END"""


def _undelivered_line_sum_sql(doctype: str) -> str:
	"""Sum of VAT-inclusive values still to ship on one document's lines."""
	line_sql = _line_delivery_pending_sql(doctype)
	item_doctype = DOCTYPE_META[doctype]["item_doctype"]
	return f"""(
		SELECT IFNULL(SUM({line_sql}), 0)
		FROM `tab{item_doctype}` item_row
		INNER JOIN `tabItem` item ON item.name = item_row.item_code
		{_item_tax_joins()}
		WHERE item_row.parent = doc.name
			AND item_row.parenttype = %(parenttype)s
	)"""


def _delivery_pending_amount_sql(doctype: str, item_level: bool) -> str:
	"""Sum of VAT-inclusive line values still to ship.

	Customer and order rows add those line values. When a Sales Order is
	still pending but every line's delivered_qty already covers qty, the
	line sum is 0 and the order total times the undelivered share of
	per_delivered is used instead. Item rows keep the undelivered value of
	that line. Sales Invoice lines still have to be company stock that no
	Delivery Note or delivered Sales Order has already covered.
	"""
	if item_level:
		return _line_delivery_pending_sql(doctype)
	if doctype == "Sales Order":
		line_sum = _undelivered_line_sum_sql(doctype)
		# per_delivered 0 means ERPNext has not marked any of the order shipped.
		header_share = (
			"(IFNULL(doc.base_grand_total, 0) * (100 - IFNULL(doc.per_delivered, 0)) / 100)"
		)
		return f"""CASE
			WHEN {_sales_order_delivered_sql("doc")} THEN 0
			WHEN ({line_sum}) > 0.000001 THEN ({line_sum})
			ELSE {header_share}
		END"""
	return _undelivered_line_sum_sql(doctype)


def _pending_amount_exprs(doctype: str, status: str, delivery_status: str, item_level: bool) -> list[tuple[str, str]]:
	"""(column, sql) for each Pending chip that is on. All and settled chips add none."""
	status = _validate_status(status)
	delivery_status = _validate_delivery_status(delivery_status)
	exprs: list[tuple[str, str]] = []
	if status == STATUS_PENDING:
		exprs.append(("payment_pending", _payment_pending_amount_sql(doctype, item_level)))
	if delivery_status == DELIVERY_PENDING:
		exprs.append(("delivery_pending", _delivery_pending_amount_sql(doctype, item_level)))
	return exprs


def _get_company() -> str:
	# get_user_default("Company") reads the scrubbed key "company" on Frappe v16.
	company = frappe.defaults.get_user_default("Company") or frappe.db.get_single_value(
		"Global Defaults", "default_company"
	)
	if not company:
		frappe.throw(_("Please set a default Company in your user defaults"))
	return company


def _scope_or_throw():
	ctx = restriction_context()
	if ctx["error"]:
		frappe.throw(ctx["error"], frappe.PermissionError)
	return ctx


def _get_sales_persons() -> list[str]:
	# db.get_all skips DocPerm. See All includes System Manager, who has no
	# Sales Person permission row in stock ERPNext.
	rows = frappe.db.get_all(
		"Sales Person",
		filters={"enabled": 1},
		fields=["name"],
		order_by="name asc",
		limit=500,
	)
	return [r.name for r in rows]


def _get_item_groups() -> list[str]:
	rows = frappe.get_all(
		"Item Group",
		fields=["name"],
		order_by="name asc",
		limit=1000,
	)
	return [r.name for r in rows]


def _get_years(
	doctype: str,
	company: str,
	sales_persons: list[str] | None = None,
	status: str = STATUS_ALL,
	delivery_status: str = DELIVERY_ALL,
	invoiced=INVOICED_NO,
) -> list[int]:
	date_field = DOCTYPE_META[doctype]["date_field"]
	current_year = getdate().year
	conditions = [
		"doc.docstatus = 1",
		"doc.company = %s",
		f"doc.`{date_field}` IS NOT NULL",
	]
	values: list = [company]
	payment = _payment_condition(doctype, status)
	if payment:
		conditions.append(payment)
	delivery = _delivery_condition(doctype, delivery_status)
	if delivery:
		conditions.append(delivery)
	invoiced_sql = _invoiced_condition(doctype, invoiced)
	if invoiced_sql:
		conditions.append(invoiced_sql)
	if sales_persons is not None:
		# Restricted users only see years that contain their own documents.
		conditions.append(_sales_person_condition(doctype, named=False))
		person_tuple = tuple(sales_persons) or ("",)
		values.extend([doctype, person_tuple])
		if doctype == "Sales Invoice":
			values.append(person_tuple)
	rows = frappe.db.sql(
		f"""
		SELECT DISTINCT YEAR(doc.`{date_field}`) AS y
		FROM `tab{doctype}` doc
		WHERE {" AND ".join(conditions)}
		ORDER BY y DESC
		""",
		tuple(values),
	)
	years = [cint(r[0]) for r in rows if r and r[0]]
	if current_year not in years:
		years.insert(0, current_year)
	return years or [current_year]


def _parse_names(value) -> list[str]:
	if not value:
		return []
	if isinstance(value, str):
		value = frappe.parse_json(value) if value.strip().startswith("[") else [value]
	if not isinstance(value, list | tuple):
		return []
	return [str(v).strip() for v in value if v and str(v).strip()]


def _parse_customers(filters) -> list[str]:
	"""customers list, or a single customer, from the request filters."""
	customers = _parse_names(filters.get("customers"))
	if customers:
		return customers
	return _parse_names(filters.get("customer"))


def _sales_person_condition(doctype: str, alias: str = "doc", *, named: bool = True) -> str:
	"""Sales Team on this document, or on return_against when the credit note has none.

	ERPNext's Return action does not copy Sales Team. Without this, a credit
	note is dropped as soon as a salesperson chip is on, so it never shows
	under Group by Invoice and never reduces that person's totals.
	"""
	parenttype = "%(parenttype)s" if named else "%s"
	persons = "%(sales_persons)s" if named else "%s"
	own = f"""EXISTS (
			SELECT 1 FROM `tabSales Team` st
			WHERE st.parent = {alias}.name
				AND st.parenttype = {parenttype}
				AND st.sales_person IN {persons}
		)"""
	if doctype != "Sales Invoice":
		return own
	return f"""({own}
		OR (
			IFNULL({alias}.is_return, 0) = 1
			AND IFNULL({alias}.return_against, '') != ''
			AND NOT EXISTS (
				SELECT 1 FROM `tabSales Team` own_st
				WHERE own_st.parent = {alias}.name
					AND own_st.parenttype = 'Sales Invoice'
			)
			AND EXISTS (
				SELECT 1 FROM `tabSales Team` src
				WHERE src.parent = {alias}.return_against
					AND src.parenttype = 'Sales Invoice'
					AND src.sales_person IN {persons}
			)
		))"""


def _sales_order_return_total_sql(alias: str = "doc") -> str:
	"""Already-negative VAT-inclusive credit notes billed from this order.

	A credit note is linked when a Sales Invoice Item.sales_order points at
	the order. Adding the sum deducts the return. Zero when none exist.
	"""
	return f"""IFNULL((
		SELECT SUM(si.base_grand_total)
		FROM `tabSales Invoice` si
		WHERE si.docstatus = 1
			AND IFNULL(si.is_return, 0) = 1
			AND EXISTS (
				SELECT 1 FROM `tabSales Invoice Item` sii
				WHERE sii.parent = si.name
					AND sii.sales_order = {alias}.name
			)
	), 0)"""


def _sales_order_has_invoice_sql(alias: str = "doc") -> str:
	"""Submitted non-return invoice billed from this order."""
	return f"""EXISTS (
		SELECT 1 FROM `tabSales Invoice` si
		INNER JOIN `tabSales Invoice Item` sii ON sii.parent = si.name
		WHERE si.docstatus = 1
			AND IFNULL(si.is_return, 0) = 0
			AND sii.sales_order = {alias}.name
	)"""


def _base_conditions(
	doctype,
	company,
	meta,
	year,
	month_nums,
	weeks,
	sales_persons,
	status=STATUS_ALL,
	delivery_status=DELIVERY_ALL,
	customers=None,
	invoiced=INVOICED_NO,
):
	date_field = meta["date_field"]
	status = _validate_status(status)
	delivery_status = _validate_delivery_status(delivery_status)
	invoiced = _validate_invoiced(invoiced)
	conditions = [
		"doc.docstatus = 1",
		"doc.company = %(company)s",
		f"YEAR(doc.`{date_field}`) = %(year)s",
	]
	values = {"company": company, "year": year, "parenttype": doctype}

	# Submitted documents only. Credit notes stay in: their amounts are already
	# negative. Pending / Paid splits those submitted documents by what is
	# still due. All leaves the split off. Cancelled rows are excluded by
	# docstatus = 1. Dates use the document's own posting or transaction date.
	# Sales Order also splits by the Invoiced flag: default is not billed.

	payment = _payment_condition(doctype, status)
	if payment:
		conditions.append(payment)

	delivery = _delivery_condition(doctype, delivery_status)
	if delivery:
		conditions.append(delivery)

	invoiced_sql = _invoiced_condition(doctype, invoiced)
	if invoiced_sql:
		conditions.append(invoiced_sql)

	if month_nums is not None:
		conditions.append(f"MONTH(doc.`{date_field}`) IN %(months)s")
		values["months"] = month_nums

	if weeks:
		# Sunday-start week-of-month (WEEK_START_DAYOFWEEK). See period.week_of_month_sql.
		conditions.append(f"{week_of_month_sql(f'doc.`{date_field}`')} IN %(weeks)s")
		values["weeks"] = weeks

	if sales_persons:
		conditions.append(_sales_person_condition(doctype))
		values["sales_persons"] = sales_persons

	if customers:
		conditions.append("doc.customer IN %(customers)s")
		values["customers"] = customers

	return conditions, values


def inclusive_line_amount(
	base_net_amount,
	item_tax,
	base_net_total,
	invoice_tax,
	base_grand_total,
) -> float:
	"""Company-currency VAT-inclusive amount for one item row.

	Item rows have no tax-inclusive amount. Add that row's own Item Wise Tax
	Detail amounts (stored in company currency), then scale so the rows of
	one document sum to base_grand_total.

	A flat share of the invoice tax by net amount would put VAT on a
	zero-rated line when another line is taxed. Item-wise tax avoids that.
	The scale picks up cash / non-trade Grand Total discounts and inclusive-tax
	rounding dust, which change base_grand_total without being written back
	onto item nets. Net-total discounts are already inside base_net_amount.

	A credit note stores every one of these inputs as a negative number. The
	ratio stays negative, so the result must not be negated again.
	"""
	item_pre = flt(base_net_amount) + flt(item_tax)
	invoice_pre = flt(base_net_total) + flt(invoice_tax)
	if abs(invoice_pre) < _TAX_EPSILON:
		return item_pre
	return item_pre * flt(base_grand_total) / invoice_pre


def _parent_amount_sql(doctype: str | None = None, alias: str = "doc") -> str:
	"""VAT-inclusive document total in company currency.

	Sales Order adds linked credit notes when the order also has an invoice,
	so one order with invoice and return is shown net of the return.
	"""
	total = f"{alias}.base_grand_total"
	if doctype == "Sales Order":
		return f"""CASE
			WHEN {_sales_order_has_invoice_sql(alias)}
			THEN ({total}) + ({_sales_order_return_total_sql(alias)})
			ELSE {total}
		END"""
	return total


def _item_tax_joins() -> str:
	"""Per-row and per-document sums of customer taxes, in company currency.

	Document tax is joined on the parent, not the item row: a zero-rated
	line may have no Item Wise Tax Detail row, and its scale still has to
	include the other lines' tax. Sales Taxes and Charges has no category
	column in ERPNext v16, so the join does not filter on one.
	"""
	return """
		LEFT JOIN (
			SELECT
				iwt.parent,
				iwt.item_row,
				SUM(iwt.amount) AS tax_amount
			FROM `tabItem Wise Tax Detail` iwt
			INNER JOIN `tabSales Taxes and Charges` stc
				ON stc.name = iwt.tax_row
				AND stc.parent = iwt.parent
				AND stc.parenttype = %(parenttype)s
			WHERE iwt.parenttype = %(parenttype)s
			GROUP BY iwt.parent, iwt.item_row
		) item_tax
			ON item_tax.parent = doc.name
			AND item_tax.item_row = item_row.name
		LEFT JOIN (
			SELECT
				iwt.parent,
				SUM(iwt.amount) AS tax_amount
			FROM `tabItem Wise Tax Detail` iwt
			INNER JOIN `tabSales Taxes and Charges` stc
				ON stc.name = iwt.tax_row
				AND stc.parent = iwt.parent
				AND stc.parenttype = %(parenttype)s
			WHERE iwt.parenttype = %(parenttype)s
			GROUP BY iwt.parent
		) doc_tax
			ON doc_tax.parent = doc.name
	"""


def _item_inclusive_amount_sql(doctype: str | None = None) -> str:
	"""SQL twin of inclusive_line_amount()."""
	item_pre = "(item_row.base_net_amount + IFNULL(item_tax.tax_amount, 0))"
	invoice_pre = "(doc.base_net_total + IFNULL(doc_tax.tax_amount, 0))"
	line = f"""
		CASE
			WHEN ABS({invoice_pre}) < 0.0000001 THEN {item_pre}
			ELSE {item_pre} * doc.base_grand_total / {invoice_pre}
		END
	"""
	if doctype != "Sales Order":
		return line
	# Keep item rows summing to the net order total (order plus linked returns).
	net = _parent_amount_sql("Sales Order")
	return f"""
		CASE
			WHEN ABS(doc.base_grand_total) < 0.0000001 THEN {line}
			ELSE ({line}) * ({net}) / doc.base_grand_total
		END
	"""


def _query_parent_totals(
	doctype,
	conditions,
	values,
	page,
	page_size,
	export,
	group_by=GROUP_CUSTOMER,
	status=STATUS_ALL,
	delivery_status=DELIVERY_ALL,
):
	group_by = _validate_group_by(group_by)
	item_level = _uses_item_level(group_by, [])
	pending = _pending_amount_exprs(doctype, status, delivery_status, item_level)
	if item_level:
		return _query_item_level(
			doctype,
			DOCTYPE_META[doctype],
			conditions,
			values,
			[],
			page,
			page_size,
			export,
			group_by,
			pending,
		)
	return _query_grouped_sql(
		f"FROM `tab{doctype}` doc",
		conditions,
		values,
		_parent_amount_sql(doctype),
		page,
		page_size,
		export,
		group_by,
		pending,
		doctype,
	)


def _query_with_item_groups(
	doctype,
	meta,
	conditions,
	values,
	item_groups,
	page,
	page_size,
	export,
	group_by=GROUP_CUSTOMER,
	status=STATUS_ALL,
	delivery_status=DELIVERY_ALL,
):
	pending = _pending_amount_exprs(doctype, status, delivery_status, True)
	return _query_item_level(
		doctype, meta, conditions, values, item_groups, page, page_size, export, group_by, pending
	)


def _query_item_level(
	doctype, meta, conditions, values, item_groups, page, page_size, export, group_by, pending_exprs=None
):
	item_doctype = meta["item_doctype"]
	conditions = list(conditions)
	values = dict(values)
	if item_groups:
		conditions.append("item.item_group IN %(item_groups)s")
		values["item_groups"] = item_groups
	from_sql = f"""
		FROM `tab{doctype}` doc
		INNER JOIN `tab{item_doctype}` item_row
			ON item_row.parent = doc.name AND item_row.parenttype = %(parenttype)s
		INNER JOIN `tabItem` item ON item.name = item_row.item_code
		{_item_tax_joins()}
	"""
	return _query_grouped_sql(
		from_sql,
		conditions,
		values,
		_item_inclusive_amount_sql(doctype),
		page,
		page_size,
		export,
		group_by,
		pending_exprs,
		doctype,
	)


def _query_grouped_sql(
	from_sql,
	conditions,
	values,
	amount_sql,
	page,
	page_size,
	export,
	group_by,
	pending_exprs=None,
	doctype=None,
):
	spec = _group_spec(group_by, doctype)
	pending_exprs = list(pending_exprs or [])
	where_sql = " AND ".join(conditions)
	select_sql = spec.select.replace("{amount}", amount_sql)
	if pending_exprs:
		select_sql += ", " + ", ".join(f"SUM({expr}) AS {key}" for key, expr in pending_exprs)
	total_select = f"COALESCE(SUM({amount_sql}), 0)"
	if pending_exprs:
		total_select += ", " + ", ".join(f"COALESCE(SUM({expr}), 0)" for _key, expr in pending_exprs)

	count_row = frappe.db.sql(
		f"""
		SELECT COUNT(*) FROM (
			SELECT {spec.count_group}
			{from_sql}
			WHERE {where_sql}
			GROUP BY {spec.group}
		) t
		""",
		values,
	)
	group_count = cint(count_row[0][0]) if count_row else 0

	total_row = frappe.db.sql(
		f"""
		SELECT {total_select}
		{from_sql}
		WHERE {where_sql}
		""",
		values,
	)
	grand_total = flt(total_row[0][0]) if total_row else 0.0
	pending_totals = {key: 0.0 for key, _expr in pending_exprs}
	if total_row:
		for index, (key, _expr) in enumerate(pending_exprs, start=1):
			pending_totals[key] = flt(total_row[0][index])

	limit_sql, values = _limit_clause(values, page, page_size, export, group_count)
	rows = frappe.db.sql(
		f"""
		SELECT {select_sql}
		{from_sql}
		WHERE {where_sql}
		GROUP BY {spec.group}
		ORDER BY {spec.order}
		{limit_sql}
		""",
		values,
		as_dict=True,
	)
	return _format_rows(rows, group_by), grand_total, group_count, pending_totals


def _limit_clause(values, page, page_size, export, customer_count):
	if export:
		values = {**values, "limit": min(customer_count or MAX_EXPORT_ROWS, MAX_EXPORT_ROWS), "offset": 0}
	else:
		values = {**values, "limit": page_size, "offset": (page - 1) * page_size}
	return "LIMIT %(limit)s OFFSET %(offset)s", values


def _row_as_dict(row) -> frappe._dict:
	if not isinstance(row, dict):
		return frappe._dict(row)
	return frappe._dict({(k.decode() if isinstance(k, bytes) else k): v for k, v in row.items()})


def _row_val(row, *keys):
	"""First non-empty value among SQL aliases (invoice vs name, item vs item_code)."""
	row = _row_as_dict(row)
	for key in keys:
		val = row.get(key)
		if val not in (None, ""):
			return val
	return None


def _format_rows(rows, group_by=GROUP_CUSTOMER):
	group_by = _validate_group_by(group_by)
	formatted = []
	for row in rows:
		row = _row_as_dict(row)
		out = {"amount": flt(row.get("amount"))}
		if "payment_pending" in row:
			out["payment_pending"] = flt(row.get("payment_pending"))
		if "delivery_pending" in row:
			out["delivery_pending"] = flt(row.get("delivery_pending"))
		invoice = _row_val(row, "invoice", "name")
		customer = _row_val(row, "customer")
		customer_name = _row_val(row, "customer_name", "customer")
		item = _row_val(row, "item", "item_code")
		item_name = _row_val(row, "item_name", "item", "item_code")
		item_group = _row_val(row, "item_group")

		if group_by == GROUP_INVOICE or invoice:
			out["invoice"] = invoice or ""
			if group_by == GROUP_INVOICE:
				out["is_return"] = cint(row.get("is_return"))
				return_against = _row_val(row, "return_against")
				if return_against:
					out["return_against"] = return_against
		if group_by in (GROUP_CUSTOMER, GROUP_INVOICE) or customer or customer_name:
			out["customer"] = customer
			out["customer_name"] = customer_name or customer or _("(No Customer)")
		if group_by == GROUP_ITEM or item or item_name:
			out["item"] = item or ""
			out["item_name"] = item_name or item or _("(No Item)")
		if group_by == GROUP_ITEM_GROUP or item_group is not None:
			out["item_group"] = item_group or _("(No Item Group)")
		formatted.append(out)
	return formatted

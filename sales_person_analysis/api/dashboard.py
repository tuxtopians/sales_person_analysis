# Copyright (c) 2026, Savad Ibrahim and Contributors
# License: MIT

"""Dashboard tracker for Sales Person Wise Analysis.

Period chips on the Dashboard tab (`dashboard_month`) do not change Analysis
filters or the Month on Month year pivot.

Customer ranking uses each document's base_grand_total once. Mix, brand,
category, matrices, and the detail table use inclusive item lines so rows
still sum to the document total. Targets come from Sales Person Target Detail.
"""

from __future__ import annotations

import calendar
from datetime import date

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from sales_person_analysis.api.analysis import (
	DOCTYPE_META,
	_base_conditions,
	_get_company,
	_item_inclusive_amount_sql,
	_item_tax_joins,
	_parent_amount_sql,
	_parse_customers,
	_parse_names,
	_validate_delivery_status,
	_validate_doctype,
	_validate_invoiced,
	_validate_status,
)
from sales_person_analysis.api.period import ALL_MONTHS, NUM_TO_MONTH_ABBR
from sales_person_analysis.api.scope import enforce_sales_person_filter
from sales_person_analysis.api.summary import (
	_achievement,
	_actuals_by_month,
	_actuals_by_person,
	_actuals_by_person_month,
	_merge_months,
	_merge_people,
	_month_targets,
	_period_actuals,
	_targets_by_person,
)

NO_BRAND = "No Brand"
TOP_CUSTOMERS = 25
TOP_MIX = 10
MATRIX_KEYS = 12
DETAIL_ROWS = 40
KEY_ACCOUNT_SHARE = 10.0
CONCENTRATION_SHARE = 30.0
DROPPING_RATIO = 0.7
CROSS_SELL_MAX_GROUPS = 3


@frappe.whitelist()
def get_sales_person_dashboard(filters=None, customers=None):
	"""Period KPIs, mix, customers, focus, and year heatmap inputs."""
	filters = frappe._dict(frappe.parse_json(filters) if isinstance(filters, str) else (filters or {}))
	filters.pop("allowed_sales_persons", None)
	doctype = _validate_doctype(filters.get("doctype") or "Sales Invoice")
	status = _validate_status(filters.get("status"))
	delivery_status = _validate_delivery_status(filters.get("delivery_status"))
	invoiced = _validate_invoiced(filters.get("invoiced"))

	year = cint(filters.get("year"))
	if not year:
		frappe.throw(_("Year is required"))

	dashboard_month = cint(filters.get("dashboard_month"))
	if dashboard_month < 0 or dashboard_month > 12:
		dashboard_month = 0

	requested = _parse_names(filters.get("sales_persons"))
	sales_persons = enforce_sales_person_filter(requested)
	company = _get_company()
	meta = DOCTYPE_META[doctype]
	item_groups = _parse_names(filters.get("item_groups"))
	customers_filter = _parse_customers(filters, customers)
	period_months = [dashboard_month] if dashboard_month else list(ALL_MONTHS)
	year_months = list(ALL_MONTHS)

	base = dict(
		doctype=doctype,
		meta=meta,
		item_groups=item_groups,
		company=company,
		year=year,
		weeks=None,
		sales_persons=sales_persons,
		status=status,
		delivery_status=delivery_status,
		customers=customers_filter,
		invoiced=invoiced,
	)
	period_query = {**base, "month_nums": period_months}
	year_query = {**base, "month_nums": None}

	team_period = _period_actuals(**period_query)
	team_year = _period_actuals(**year_query)
	people_rows = _actuals_by_person(**year_query)
	person_month_rows = _actuals_by_person_month(**year_query)
	month_rows = _actuals_by_month(**year_query)

	if sales_persons:
		people_names = list(sales_persons)
		targets = _targets_by_person(people_names, year, year_months, item_groups)
	else:
		targets = _targets_by_person([], year, year_months, item_groups)
		people_names = sorted(set(people_rows) | set(targets))

	people = _merge_people(
		people_names,
		people_rows,
		targets,
		person_month_rows,
		year_months,
		keep_zeros=bool(requested),
	)
	ranked_names = [row["sales_person"] for row in people]
	month_targets = _month_targets(ranked_names, year, year_months, item_groups)
	months = _merge_months(year, year_months, month_rows, month_targets, {})

	selected = sales_persons[0] if len(sales_persons) == 1 else None
	if selected:
		person_row = next((row for row in people if row["sales_person"] == selected), None)
		year_actual = flt(person_row["actual"]) if person_row else 0.0
		year_target = flt(person_row["target"]) if person_row else 0.0
		if dashboard_month:
			period_actual = flt((person_row or {}).get("by_month", {}).get(dashboard_month))
			period_target = flt((person_row or {}).get("target_by_month", {}).get(dashboard_month))
		else:
			period_actual = year_actual
			period_target = year_target
	else:
		year_actual = team_year["actual"]
		year_target = flt(sum(row["target"] for row in people))
		period_actual = team_period["actual"]
		if dashboard_month:
			period_target = flt(month_targets.get(dashboard_month))
		else:
			period_target = year_target

	previous_actual = 0.0
	previous_customers = {}
	if dashboard_month:
		prev_month, prev_year = (12, year - 1) if dashboard_month == 1 else (dashboard_month - 1, year)
		previous_actual = _period_actuals(
			**{**base, "year": prev_year, "month_nums": [prev_month]}
		)["actual"]
		previous_customers = _customers_parent({**base, "year": prev_year, "month_nums": [prev_month]})

	customers = _customers_parent(period_query)
	ytd_customers = _customers_parent(year_query)
	ytd_by_name = {row["customer"]: row["amount"] for row in ytd_customers}
	period_total = flt(sum(row["amount"] for row in customers)) or flt(period_actual)
	for row in customers:
		share = (flt(row["amount"]) / period_total * 100.0) if period_total else 0.0
		row["share"] = share
		row["ytd"] = flt(ytd_by_name.get(row["customer"]))
		row["key_account"] = share >= KEY_ACCOUNT_SHARE
	customers = customers[:TOP_CUSTOMERS]

	qty, customer_count = _qty_and_customers(period_query)
	categories = _mix_groups(period_query, "item.item_group", TOP_MIX)
	brands = _mix_groups(period_query, _brand_sql(), TOP_MIX)
	person_categories = _person_matrix(period_query, "item.item_group", ranked_names)
	person_brands = _person_matrix(period_query, _brand_sql(), ranked_names)
	detail = _detail_rows(period_query) if selected else []

	focus = _focus(
		year=year,
		dashboard_month=dashboard_month,
		period_actual=period_actual,
		period_target=period_target,
		customers=customers,
		ytd_customers=ytd_customers,
		previous_customers=previous_customers,
		categories=categories,
		period_query=period_query,
	)

	currency = frappe.get_cached_value("Company", company, "default_currency") or ""
	return {
		"company": company,
		"currency": currency,
		"doctype": doctype,
		"year": year,
		"dashboard_month": dashboard_month,
		"view": "person" if selected else "team",
		"sales_person": selected,
		"customer_count": customer_count,
		"qty": qty,
		"period_actual": period_actual,
		"period_target": period_target,
		"period_achievement": _achievement(period_actual, period_target),
		"previous_actual": previous_actual,
		"year_actual": year_actual,
		"year_target": year_target,
		"year_achievement": _achievement(year_actual, year_target),
		"people": people,
		"months": months,
		"customers": customers,
		"categories": categories,
		"brands": brands,
		"person_categories": person_categories,
		"person_brands": person_brands,
		"detail": detail,
		"focus": focus,
	}


def _brand_sql() -> str:
	return f"IFNULL(NULLIF(item.brand, ''), '{NO_BRAND}')"


def _line_from(doctype, meta, item_groups, conditions, values):
	conditions = list(conditions)
	values = dict(values)
	if item_groups:
		conditions.append("item.item_group IN %(item_groups)s")
		values["item_groups"] = item_groups
	from_sql = f"""
		FROM `tab{doctype}` doc
		INNER JOIN `tab{meta["item_doctype"]}` item_row
			ON item_row.parent = doc.name AND item_row.parenttype = %(parenttype)s
		INNER JOIN `tabItem` item ON item.name = item_row.item_code
		{_item_tax_joins()}
	"""
	return from_sql, _item_inclusive_amount_sql(), conditions, values


def _customers_parent(query):
	conditions, values = _base_conditions(
		query["doctype"],
		query["company"],
		query["meta"],
		query["year"],
		query["month_nums"],
		query["weeks"],
		query["sales_persons"],
		query["status"],
		query["delivery_status"],
		query.get("customers"),
		invoiced=query.get("invoiced"),
	)
	where_sql = " AND ".join(conditions)
	rows = frappe.db.sql(
		f"""
		SELECT doc.customer AS customer,
			MAX(doc.customer_name) AS customer_name,
			COALESCE(SUM({_parent_amount_sql()}), 0) AS amount,
			COUNT(DISTINCT doc.name) AS document_count
		FROM `tab{query["doctype"]}` doc
		WHERE {where_sql}
		GROUP BY doc.customer
		ORDER BY amount DESC
		""",
		values,
		as_dict=True,
	)
	out = []
	for row in rows:
		if not row.customer:
			continue
		out.append(
			{
				"customer": row.customer,
				"customer_name": row.customer_name or row.customer,
				"amount": flt(row.amount),
				"document_count": cint(row.document_count),
			}
		)
	return out


def _qty_and_customers(query):
	parent_conditions, parent_values = _base_conditions(
		query["doctype"],
		query["company"],
		query["meta"],
		query["year"],
		query["month_nums"],
		query["weeks"],
		query["sales_persons"],
		query["status"],
		query["delivery_status"],
		query.get("customers"),
		invoiced=query.get("invoiced"),
	)
	count_row = frappe.db.sql(
		f"""
		SELECT COUNT(DISTINCT doc.customer)
		FROM `tab{query["doctype"]}` doc
		WHERE {" AND ".join(parent_conditions)}
		""",
		parent_values,
	)
	customer_count = cint(count_row[0][0]) if count_row else 0
	from_sql, _amount_sql, line_conditions, line_values = _line_from(
		query["doctype"], query["meta"], query["item_groups"], parent_conditions, parent_values
	)
	qty_row = frappe.db.sql(
		f"""
		SELECT COALESCE(SUM(item_row.qty), 0)
		{from_sql}
		WHERE {" AND ".join(line_conditions)}
		""",
		line_values,
	)
	qty = flt(qty_row[0][0]) if qty_row else 0.0
	return qty, customer_count


def _mix_groups(query, group_sql, limit):
	conditions, values = _base_conditions(
		query["doctype"],
		query["company"],
		query["meta"],
		query["year"],
		query["month_nums"],
		query["weeks"],
		query["sales_persons"],
		query["status"],
		query["delivery_status"],
		query.get("customers"),
		invoiced=query.get("invoiced"),
	)
	from_sql, amount_sql, conditions, values = _line_from(
		query["doctype"], query["meta"], query["item_groups"], conditions, values
	)
	where_sql = " AND ".join(conditions)
	rows = frappe.db.sql(
		f"""
		SELECT {group_sql} AS name, COALESCE(SUM({amount_sql}), 0) AS amount
		{from_sql}
		WHERE {where_sql}
		GROUP BY {group_sql}
		ORDER BY amount DESC
		LIMIT {int(limit)}
		""",
		values,
		as_dict=True,
	)
	total = flt(sum(flt(row.amount) for row in rows))
	names = [row.name or NO_BRAND for row in rows]
	top_by_group = _top_customers_for_groups(query, group_sql, names) if names else {}
	out = []
	for row in rows:
		name = row.name or NO_BRAND
		amount = flt(row.amount)
		out.append(
			{
				"name": name,
				"amount": amount,
				"share": (amount / total * 100.0) if total else 0.0,
				"top_customers": top_by_group.get(name, []),
			}
		)
	return out


def _top_customers_for_groups(query, group_sql, names):
	conditions, values = _base_conditions(
		query["doctype"],
		query["company"],
		query["meta"],
		query["year"],
		query["month_nums"],
		query["weeks"],
		query["sales_persons"],
		query["status"],
		query["delivery_status"],
		query.get("customers"),
		invoiced=query.get("invoiced"),
	)
	from_sql, amount_sql, conditions, values = _line_from(
		query["doctype"], query["meta"], query["item_groups"], conditions, values
	)
	values = dict(values)
	values["group_names"] = names
	conditions.append(f"{group_sql} IN %(group_names)s")
	where_sql = " AND ".join(conditions)
	rows = frappe.db.sql(
		f"""
		SELECT {group_sql} AS grp, doc.customer AS customer,
			MAX(doc.customer_name) AS customer_name,
			COALESCE(SUM({amount_sql}), 0) AS amount
		{from_sql}
		WHERE {where_sql}
		GROUP BY {group_sql}, doc.customer
		ORDER BY amount DESC
		""",
		values,
		as_dict=True,
	)
	by_group: dict[str, list] = {}
	for row in rows:
		name = row.grp or NO_BRAND
		bucket = by_group.setdefault(name, [])
		if len(bucket) >= 3:
			continue
		bucket.append(
			{
				"customer": row.customer,
				"customer_name": row.customer_name or row.customer,
				"amount": flt(row.amount),
			}
		)
	return by_group


def _person_matrix(query, group_sql, people_names):
	conditions, values = _base_conditions(
		query["doctype"],
		query["company"],
		query["meta"],
		query["year"],
		query["month_nums"],
		query["weeks"],
		query["sales_persons"],
		query["status"],
		query["delivery_status"],
		query.get("customers"),
		invoiced=query.get("invoiced"),
	)
	from_sql, amount_sql, conditions, values = _line_from(
		query["doctype"], query["meta"], query["item_groups"], conditions, values
	)
	where_sql = " AND ".join(conditions)
	rows = frappe.db.sql(
		f"""
		SELECT st.sales_person AS sales_person, {group_sql} AS grp,
			COALESCE(SUM({amount_sql}), 0) AS amount
		{from_sql}
		INNER JOIN `tabSales Team` st
			ON st.parent = doc.name AND st.parenttype = %(parenttype)s
		WHERE {where_sql}
		GROUP BY st.sales_person, {group_sql}
		""",
		values,
		as_dict=True,
	)
	totals: dict[str, float] = {}
	cells: dict[str, dict[str, float]] = {}
	person_totals: dict[str, float] = {}
	for row in rows:
		person = row.sales_person
		key = row.grp or NO_BRAND
		if not person:
			continue
		if query["sales_persons"] and person not in query["sales_persons"]:
			continue
		amount = flt(row.amount)
		totals[key] = flt(totals.get(key)) + amount
		cells.setdefault(person, {})[key] = flt(cells.get(person, {}).get(key)) + amount
		person_totals[person] = flt(person_totals.get(person)) + amount
	keys = sorted(totals, key=lambda name: (-totals[name], name))[:MATRIX_KEYS]
	names = people_names or sorted(cells)
	out_rows = []
	for person in names:
		person_cells = {key: flt((cells.get(person) or {}).get(key)) for key in keys}
		total = flt(person_totals.get(person))
		if total == 0 and not any(person_cells.values()):
			continue
		out_rows.append({"sales_person": person, "cells": person_cells, "total": total})
	out_rows.sort(key=lambda row: (-row["total"], row["sales_person"]))
	return {"keys": keys, "rows": out_rows}


def _detail_rows(query):
	conditions, values = _base_conditions(
		query["doctype"],
		query["company"],
		query["meta"],
		query["year"],
		query["month_nums"],
		query["weeks"],
		query["sales_persons"],
		query["status"],
		query["delivery_status"],
		query.get("customers"),
		invoiced=query.get("invoiced"),
	)
	from_sql, amount_sql, conditions, values = _line_from(
		query["doctype"], query["meta"], query["item_groups"], conditions, values
	)
	date_field = query["meta"]["date_field"]
	where_sql = " AND ".join(conditions)
	rows = frappe.db.sql(
		f"""
		SELECT doc.customer AS customer,
			MAX(doc.customer_name) AS customer_name,
			{_brand_sql()} AS brand,
			item.item_group AS item_group,
			COALESCE(SUM(item_row.qty), 0) AS qty,
			COALESCE(SUM({amount_sql}), 0) AS amount,
			MAX(doc.`{date_field}`) AS last_date
		{from_sql}
		WHERE {where_sql}
		GROUP BY doc.customer, {_brand_sql()}, item.item_group
		ORDER BY amount DESC
		LIMIT {int(DETAIL_ROWS)}
		""",
		values,
		as_dict=True,
	)
	return [
		{
			"customer": row.customer,
			"customer_name": row.customer_name or row.customer,
			"brand": row.brand or NO_BRAND,
			"item_group": row.item_group or "",
			"qty": flt(row.qty),
			"amount": flt(row.amount),
			"last_date": str(row.last_date) if row.last_date else "",
		}
		for row in rows
	]


def _customer_groups(query, customers):
	if not customers:
		return {}
	conditions, values = _base_conditions(
		query["doctype"],
		query["company"],
		query["meta"],
		query["year"],
		query["month_nums"],
		query["weeks"],
		query["sales_persons"],
		query["status"],
		query["delivery_status"],
		query.get("customers"),
		invoiced=query.get("invoiced"),
	)
	from_sql, _amount_sql, conditions, values = _line_from(
		query["doctype"], query["meta"], query["item_groups"], conditions, values
	)
	values = dict(values)
	values["customers"] = customers
	conditions.append("doc.customer IN %(customers)s")
	where_sql = " AND ".join(conditions)
	rows = frappe.db.sql(
		f"""
		SELECT doc.customer AS customer, item.item_group AS item_group
		{from_sql}
		WHERE {where_sql}
		GROUP BY doc.customer, item.item_group
		""",
		values,
		as_dict=True,
	)
	out: dict[str, set] = {}
	for row in rows:
		if row.customer and row.item_group:
			out.setdefault(row.customer, set()).add(row.item_group)
	return out


def _days_left(year: int, dashboard_month: int) -> int:
	today = getdate()
	if dashboard_month:
		last = calendar.monthrange(int(year), int(dashboard_month))[1]
		end = date(int(year), int(dashboard_month), last)
		start = date(int(year), int(dashboard_month), 1)
	else:
		start = date(int(year), 1, 1)
		end = date(int(year), 12, 31)
	today_d = date(today.year, today.month, today.day)
	if today_d > end:
		return 0
	if today_d < start:
		return (end - start).days + 1
	return (end - today_d).days


def _focus(
	*,
	year,
	dashboard_month,
	period_actual,
	period_target,
	customers,
	ytd_customers,
	previous_customers,
	categories,
	period_query,
):
	gap = max(0.0, flt(period_target) - flt(period_actual))
	exceeded = max(0.0, flt(period_actual) - flt(period_target))
	days_left = _days_left(year, dashboard_month)
	per_day = (gap / days_left) if days_left else None
	top = customers[0] if customers else None
	concentration = None
	if top and flt(top.get("share")) >= CONCENTRATION_SHARE:
		concentration = {
			"customer": top["customer"],
			"customer_name": top.get("customer_name") or top["customer"],
			"share": flt(top["share"]),
		}
	strongest_category = categories[0]["name"] if categories else None
	protect = [
		{
			"customer": row["customer"],
			"customer_name": row.get("customer_name") or row["customer"],
			"amount": flt(row["amount"]),
		}
		for row in customers[:5]
	]
	period_names = {row["customer"] for row in customers}
	lapsed = []
	if dashboard_month:
		for row in ytd_customers:
			if row["customer"] in period_names:
				continue
			lapsed.append(
				{
					"customer": row["customer"],
					"customer_name": row.get("customer_name") or row["customer"],
					"amount": flt(row["amount"]),
				}
			)
			if len(lapsed) >= 8:
				break
	dropping = []
	if dashboard_month and previous_customers:
		prev_map = {row["customer"]: flt(row["amount"]) for row in previous_customers}
		for row in customers:
			prev = prev_map.get(row["customer"])
			if not prev:
				continue
			if flt(row["amount"]) < DROPPING_RATIO * prev:
				dropping.append(
					{
						"customer": row["customer"],
						"customer_name": row.get("customer_name") or row["customer"],
						"amount": flt(row["amount"]),
						"previous_amount": prev,
					}
				)
			if len(dropping) >= 8:
				break
	cross_sell = []
	top_for_cross = [row["customer"] for row in customers[:10]]
	groups_by_customer = _customer_groups(period_query, top_for_cross)
	all_groups = [row["name"] for row in categories]
	for row in customers[:10]:
		bought = groups_by_customer.get(row["customer"]) or set()
		if not bought or len(bought) > CROSS_SELL_MAX_GROUPS:
			continue
		missing = [name for name in all_groups if name not in bought][:3]
		if not missing:
			continue
		cross_sell.append(
			{
				"customer": row["customer"],
				"customer_name": row.get("customer_name") or row["customer"],
				"groups": sorted(bought),
				"suggest": missing,
			}
		)
	if flt(period_target) == 0:
		status = "no_target"
		status_text = _("No target for this period")
	elif flt(period_actual) >= flt(period_target):
		status = "met"
		status_text = _("Target met")
	elif days_left > 0:
		status = "pace"
		status_text = _("Need {0} in {1} days left").format(
			frappe.format_value(gap, {"fieldtype": "Currency"}), days_left
		)
	else:
		status = "short"
		status_text = _("Short of target")
	return {
		"gap": gap,
		"exceeded": exceeded,
		"days_left": days_left,
		"per_day": per_day,
		"concentration": concentration,
		"strongest_category": strongest_category,
		"lapsed": lapsed,
		"protect": protect,
		"win_back": lapsed,
		"dropping": dropping,
		"cross_sell": cross_sell,
		"status": status,
		"status_text": status_text,
	}

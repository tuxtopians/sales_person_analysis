# Copyright (c) 2026, Savad Ibrahim and Contributors
# License: MIT

"""Team and person target summary for Sales Person Wise Analysis.

The desk page sends the same filters as the customer / invoice / item table.
Month on Month export writes that same table to a short-named Excel file.

Actuals
-------
- Team totals count each document once (EXISTS on Sales Team, no allocated_percentage).
- A person row is the same amount as clicking that person's chip on the table.
- With an item-group chip, amounts use inclusive_line_amount() like the table.

Targets
-------
Sales Person → Target Detail for fiscal years that overlap the selected
calendar months. A Monthly Distribution on the row splits the annual amount
across those months; otherwise each in-range month is one twelfth. An
item-group chip uses matching target rows, or the overall (blank item group)
target when none match.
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
	_export_filename,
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
from sales_person_analysis.api.period import (
	ALL_MONTHS,
	NUM_TO_MONTH_ABBR,
	parse_week_list,
	resolve_months,
)
from sales_person_analysis.api.scope import enforce_sales_person_filter

_MONTH_NAME = {
	1: "January",
	2: "February",
	3: "March",
	4: "April",
	5: "May",
	6: "June",
	7: "July",
	8: "August",
	9: "September",
	10: "October",
	11: "November",
	12: "December",
}


@frappe.whitelist()
def get_sales_person_summary(filters=None, customers=None):
	"""KPIs, per-person ranking, and month-on-month actual vs target."""
	filters = frappe._dict(frappe.parse_json(filters) if isinstance(filters, str) else (filters or {}))
	filters.pop("allowed_sales_persons", None)
	doctype = _validate_doctype(filters.get("doctype") or "Sales Invoice")
	status = _validate_status(filters.get("status"))
	delivery_status = _validate_delivery_status(filters.get("delivery_status"))
	invoiced = _validate_invoiced(filters.get("invoiced"))

	year = cint(filters.get("year"))
	if not year:
		frappe.throw(_("Year is required"))

	requested = _parse_names(filters.get("sales_persons"))
	sales_persons = enforce_sales_person_filter(requested)
	company = _get_company()
	meta = DOCTYPE_META[doctype]

	month_nums = resolve_months(filters.get("half"), filters.get("quarter"), filters.get("months"))
	if month_nums is not None and not month_nums:
		return _empty_summary(company, doctype, status, delivery_status, year)

	months_in_view = list(month_nums or ALL_MONTHS)
	weeks = parse_week_list(filters.get("weeks"))
	item_groups = _parse_names(filters.get("item_groups"))
	customers = _parse_customers(filters, customers)

	query = dict(
		doctype=doctype,
		meta=meta,
		item_groups=item_groups,
		company=company,
		year=year,
		month_nums=month_nums,
		weeks=weeks,
		sales_persons=sales_persons,
		status=status,
		delivery_status=delivery_status,
		customers=customers,
		invoiced=invoiced,
	)

	team = _period_actuals(**query)
	people_rows = _actuals_by_person(**query)
	person_month_rows = _actuals_by_person_month(**query)
	month_rows = _actuals_by_month(**query)

	if sales_persons:
		people_names = list(sales_persons)
		targets = _targets_by_person(people_names, year, months_in_view, item_groups)
	else:
		targets = _targets_by_person([], year, months_in_view, item_groups)
		people_names = sorted(set(people_rows) | set(targets))

	people = _merge_people(
		people_names,
		people_rows,
		targets,
		person_month_rows,
		months_in_view,
		keep_zeros=bool(requested),
	)
	ranked_names = [row["sales_person"] for row in people]
	month_targets = _month_targets(ranked_names, year, months_in_view, item_groups)
	prior_actuals = _prior_month_actuals(
		doctype,
		meta,
		item_groups,
		company,
		year,
		months_in_view,
		weeks,
		sales_persons,
		status,
		delivery_status,
		customers,
		invoiced,
	)
	months = _merge_months(year, months_in_view, month_rows, month_targets, prior_actuals)

	selected = sales_persons[0] if len(sales_persons) == 1 else None
	if selected:
		person_row = next((row for row in people if row["sales_person"] == selected), None)
		actual = flt(person_row["actual"]) if person_row else 0.0
		target = flt(person_row["target"]) if person_row else 0.0
		document_count = cint(person_row["document_count"]) if person_row else 0
	else:
		actual = team["actual"]
		target = flt(sum(row["target"] for row in people))
		document_count = team["document_count"]

	currency = frappe.get_cached_value("Company", company, "default_currency") or ""
	return {
		"company": company,
		"currency": currency,
		"doctype": doctype,
		"status": status,
		"delivery_status": delivery_status,
		"year": year,
		"view": "person" if selected else "team",
		"sales_person": selected,
		"actual": actual,
		"target": target,
		"achievement": _achievement(actual, target),
		"document_count": document_count,
		"people": people,
		"months": months,
	}


@frappe.whitelist()
def export_month_on_month(filters=None, customers=None):
	"""Download the Month on Month table as Excel.

	People are rows and months are columns, with the achievement percent beside
	each amount, matching the desk table. A period with no people exports the
	Sales, Target, Achievement, Change, and Change % rows instead.
	"""
	summary = get_sales_person_summary(filters, customers)

	from frappe.utils.xlsxutils import make_xlsx

	xlsx_file = make_xlsx(_month_on_month_rows(summary), _("Month on Month"))
	frappe.response["filename"] = _export_filename("Month on Month", summary.get("year"))
	frappe.response["filecontent"] = xlsx_file.getvalue()
	frappe.response["type"] = "binary"


def _month_value(mapping, month) -> float:
	mapping = mapping or {}
	if month in mapping:
		return flt(mapping[month])
	return flt(mapping.get(str(month)))


def _pace(year_actual, year_target) -> float:
	"""Even monthly pace used when a month has no target. Same rule as the page."""
	if flt(year_target) > 0:
		return flt(year_target) / 12
	if flt(year_actual) > 0:
		return flt(year_actual) / 12
	return 0.0


def _cell_pct(actual, target, pace):
	if flt(target) > 0:
		return flt(actual) * 100.0 / flt(target)
	if flt(pace) > 0:
		return flt(actual) * 100.0 / flt(pace)
	return None


def _month_on_month_rows(summary) -> list:
	summary = summary or {}
	months = list(summary.get("months") or [])
	people = list(summary.get("people") or [])
	labels = [row.get("label") or str(row.get("month")) for row in months]
	if people:
		return _people_month_rows(summary, months, people, labels)
	return _metric_month_rows(summary, months, labels)


def _people_month_rows(summary, months, people, labels) -> list:
	headers = [_("Sales Person")]
	for label in labels:
		headers.append(label)
		headers.append(f"{label} %")
	headers.extend([_("Total"), _("Total %")])
	rows = [headers]
	for person in people:
		pace = _pace(person.get("actual"), person.get("target"))
		line = [person.get("sales_person") or ""]
		for month in months:
			actual = _month_value(person.get("by_month"), month.get("month"))
			target = _month_value(person.get("target_by_month"), month.get("month"))
			line.append(flt(actual))
			line.append(_cell_pct(actual, target, pace))
		line.append(flt(person.get("actual")))
		line.append(person.get("achievement"))
		rows.append(line)

	team_pace = _pace(summary.get("actual"), summary.get("target"))
	total = [_("Total")]
	for month in months:
		total.append(flt(month.get("actual")))
		total.append(_cell_pct(month.get("actual"), month.get("target"), team_pace))
	total.append(flt(summary.get("actual")))
	total.append(summary.get("achievement"))
	rows.append(total)
	return rows


def _metric_month_rows(summary, months, labels) -> list:
	change_total = sum(flt(row.get("change")) for row in months)
	previous_total = sum(flt(row.get("previous_actual")) for row in months)
	change_percent_total = None if previous_total == 0 else change_total * 100.0 / previous_total
	pace = _pace(summary.get("actual"), summary.get("target"))
	metrics = [
		(_("Sales"), lambda row: flt(row.get("actual")), flt(summary.get("actual"))),
		(_("Target"), lambda row: flt(row.get("target")), flt(summary.get("target"))),
		(
			_("Achievement"),
			lambda row: _cell_pct(row.get("actual"), row.get("target"), pace),
			_cell_pct(summary.get("actual"), summary.get("target"), 0),
		),
		(_("Change"), lambda row: flt(row.get("change")), flt(change_total)),
		(_("Change %"), lambda row: row.get("change_percent"), change_percent_total),
	]
	rows = [[""] + labels + [_("Total")]]
	for label, cell, total in metrics:
		rows.append([label, *[cell(row) for row in months], total])
	return rows


def _empty_summary(company, doctype, status, delivery_status, year):
	currency = frappe.get_cached_value("Company", company, "default_currency") or ""
	return {
		"company": company,
		"currency": currency,
		"doctype": doctype,
		"status": status,
		"delivery_status": delivery_status,
		"year": year,
		"view": "team",
		"sales_person": None,
		"actual": 0.0,
		"target": 0.0,
		"achievement": None,
		"document_count": 0,
		"people": [],
		"months": [],
	}


def _achievement(actual, target) -> float | None:
	if flt(target) == 0:
		return None
	return flt(actual) * 100.0 / flt(target)


def _from_and_amount(doctype, meta, item_groups, conditions, values):
	"""Same amount SQL as the table: parent total, or inclusive lines when grouped."""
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
	from_sql = f"FROM `tab{doctype}` doc"
	return from_sql, _parent_amount_sql(), conditions, values


def _period_actuals(
	*,
	doctype,
	meta,
	item_groups,
	company,
	year,
	month_nums,
	weeks,
	sales_persons,
	status,
	delivery_status,
	customers=None,
	invoiced=0,
):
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
		invoiced=invoiced,
	)
	from_sql, amount_sql, conditions, values = _from_and_amount(
		doctype, meta, item_groups, conditions, values
	)
	where_sql = " AND ".join(conditions)
	row = frappe.db.sql(
		f"""
		SELECT COALESCE(SUM({amount_sql}), 0), COUNT(DISTINCT doc.name)
		{from_sql}
		WHERE {where_sql}
		""",
		values,
	)
	if not row:
		return {"actual": 0.0, "document_count": 0}
	return {"actual": flt(row[0][0]), "document_count": cint(row[0][1])}


def _actuals_by_person(
	*,
	doctype,
	meta,
	item_groups,
	company,
	year,
	month_nums,
	weeks,
	sales_persons,
	status,
	delivery_status,
	customers=None,
	invoiced=0,
):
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
		invoiced=invoiced,
	)
	from_sql, amount_sql, conditions, values = _from_and_amount(
		doctype, meta, item_groups, conditions, values
	)
	where_sql = " AND ".join(conditions)
	rows = frappe.db.sql(
		f"""
		SELECT st.sales_person AS sales_person,
			COALESCE(SUM({amount_sql}), 0) AS actual,
			COUNT(DISTINCT doc.name) AS document_count
		{from_sql}
		INNER JOIN `tabSales Team` st
			ON st.parent = doc.name AND st.parenttype = %(parenttype)s
		WHERE {where_sql}
		GROUP BY st.sales_person
		""",
		values,
		as_dict=True,
	)
	out = {}
	for row in rows:
		name = row.sales_person
		if not name:
			continue
		if sales_persons and name not in sales_persons:
			continue
		out[name] = {"actual": flt(row.actual), "document_count": cint(row.document_count)}
	return out


def _actuals_by_person_month(
	*,
	doctype,
	meta,
	item_groups,
	company,
	year,
	month_nums,
	weeks,
	sales_persons,
	status,
	delivery_status,
	customers=None,
	invoiced=0,
):
	"""Person actuals split by calendar month (same amount SQL as `_actuals_by_person`)."""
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
		invoiced=invoiced,
	)
	from_sql, amount_sql, conditions, values = _from_and_amount(
		doctype, meta, item_groups, conditions, values
	)
	date_field = meta["date_field"]
	where_sql = " AND ".join(conditions)
	rows = frappe.db.sql(
		f"""
		SELECT st.sales_person AS sales_person,
			MONTH(doc.`{date_field}`) AS month_num,
			COALESCE(SUM({amount_sql}), 0) AS actual
		{from_sql}
		INNER JOIN `tabSales Team` st
			ON st.parent = doc.name AND st.parenttype = %(parenttype)s
		WHERE {where_sql}
		GROUP BY st.sales_person, MONTH(doc.`{date_field}`)
		""",
		values,
		as_dict=True,
	)
	out = {}
	for row in rows:
		name = row.sales_person
		month = cint(row.month_num)
		if not name or not month:
			continue
		if sales_persons and name not in sales_persons:
			continue
		out.setdefault(name, {})[month] = flt(row.actual)
	return out


def _actuals_by_month(
	*,
	doctype,
	meta,
	item_groups,
	company,
	year,
	month_nums,
	weeks,
	sales_persons,
	status,
	delivery_status,
	customers=None,
	invoiced=0,
):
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
		invoiced=invoiced,
	)
	from_sql, amount_sql, conditions, values = _from_and_amount(
		doctype, meta, item_groups, conditions, values
	)
	date_field = meta["date_field"]
	where_sql = " AND ".join(conditions)
	rows = frappe.db.sql(
		f"""
		SELECT MONTH(doc.`{date_field}`) AS month_num,
			COALESCE(SUM({amount_sql}), 0) AS actual,
			COUNT(DISTINCT doc.name) AS document_count
		{from_sql}
		WHERE {where_sql}
		GROUP BY MONTH(doc.`{date_field}`)
		""",
		values,
		as_dict=True,
	)
	return {
		cint(row.month_num): {"actual": flt(row.actual), "document_count": cint(row.document_count)}
		for row in rows
		if cint(row.month_num)
	}


def _prior_month_actuals(
	doctype,
	meta,
	item_groups,
	company,
	year,
	months_in_view,
	weeks,
	sales_persons,
	status,
	delivery_status,
	customers=None,
	invoiced=0,
):
	"""Actuals for the calendar month before each visible month.

	January uses December of the previous year. Other filters stay the same.
	"""
	out = {}
	for month in months_in_view:
		prev_month, prev_year = (12, year - 1) if month == 1 else (month - 1, year)
		out[month] = _period_actuals(
			doctype=doctype,
			meta=meta,
			item_groups=item_groups,
			company=company,
			year=prev_year,
			month_nums=[prev_month],
			weeks=weeks,
			sales_persons=sales_persons,
			status=status,
			delivery_status=delivery_status,
			customers=customers,
			invoiced=invoiced,
		)
		out[month]["month"] = prev_month
		out[month]["year"] = prev_year
	return out


def _fiscal_years():
	return frappe.db.get_all(
		"Fiscal Year",
		fields=["name", "year_start_date", "year_end_date"],
		order_by="year_start_date asc",
	)


def _fy_name_for(day: date, years) -> str | None:
	for fy in years:
		start = getdate(fy.year_start_date)
		end = getdate(fy.year_end_date)
		if start and end and start <= day <= end:
			return fy.name
	return None


def _overlapping_fiscal_years(year: int, months: list[int]) -> list[str]:
	if not months:
		return []
	start = date(int(year), int(min(months)), 1)
	last_day = calendar.monthrange(int(year), int(max(months)))[1]
	end = date(int(year), int(max(months)), last_day)
	names = []
	for fy in _fiscal_years():
		fy_start = getdate(fy.year_start_date)
		fy_end = getdate(fy.year_end_date)
		if fy_start and fy_end and fy_start <= end and fy_end >= start:
			names.append(fy.name)
	return names


def _select_target_rows(rows, item_groups: list[str]):
	if not item_groups:
		return [row for row in rows if not row.item_group]
	matched = [row for row in rows if row.item_group in item_groups]
	if matched:
		return matched
	return [row for row in rows if not row.item_group]


def _distribution_share(distribution_id: str | None, month_num: int, cache: dict) -> float:
	if not distribution_id:
		return 1.0 / 12.0
	percents = cache.get(distribution_id)
	if percents is None:
		percent_rows = frappe.db.get_all(
			"Monthly Distribution Percentage",
			filters={"parent": distribution_id},
			fields=["month", "percentage_allocation"],
		)
		percents = {row.month: flt(row.percentage_allocation) for row in percent_rows}
		cache[distribution_id] = percents
	name = _MONTH_NAME.get(int(month_num))
	if name and name in percents:
		return flt(percents[name]) / 100.0
	return 1.0 / 12.0


def _load_target_rows(people_names: list[str] | None, fiscal_years: list[str]):
	filters = {"parenttype": "Sales Person"}
	if people_names is not None:
		if not people_names:
			return []
		filters["parent"] = ["in", people_names]
	if fiscal_years:
		filters["fiscal_year"] = ["in", fiscal_years]
	return frappe.db.get_all(
		"Target Detail",
		filters=filters,
		fields=["parent", "item_group", "fiscal_year", "target_amount", "distribution_id"],
	)


def _allocate_targets(rows, year: int, months: list[int], item_groups: list[str]):
	"""person -> {total, by_month} for months in the calendar year."""
	years = _fiscal_years()
	month_fy = {month: _fy_name_for(date(int(year), int(month), 1), years) for month in months}
	dist_cache: dict = {}
	by_person: dict[str, list] = {}
	for row in rows:
		by_person.setdefault(row.parent, []).append(row)

	out: dict[str, dict] = {}
	for person, person_rows in by_person.items():
		chosen = _select_target_rows(person_rows, item_groups)
		by_month = {month: 0.0 for month in months}
		for month in months:
			fy = month_fy.get(month)
			if not fy:
				continue
			for row in chosen:
				if row.fiscal_year != fy:
					continue
				by_month[month] += flt(row.target_amount) * _distribution_share(
					row.distribution_id, month, dist_cache
				)
		out[person] = {"total": flt(sum(by_month.values())), "by_month": by_month}
	return out


def _targets_by_person(people_names: list[str], year: int, months: list[int], item_groups: list[str]):
	fiscal_years = _overlapping_fiscal_years(year, months)
	if not fiscal_years:
		return {}
	names = people_names or None
	rows = _load_target_rows(names, fiscal_years)
	if not people_names:
		people_names = sorted({row.parent for row in rows if row.parent})
		rows = [row for row in rows if row.parent in set(people_names)]
	allocated = _allocate_targets(rows, year, months, item_groups)
	return {name: allocated.get(name, {"total": 0.0, "by_month": {m: 0.0 for m in months}}) for name in people_names}


def _month_targets(people_names: list[str] | None, year: int, months: list[int], item_groups: list[str]):
	"""Team monthly target is the sum of the people in view; None means everyone loaded."""
	fiscal_years = _overlapping_fiscal_years(year, months)
	if not fiscal_years:
		return {month: 0.0 for month in months}
	rows = _load_target_rows(people_names, fiscal_years)
	if people_names is not None:
		allowed = set(people_names)
		rows = [row for row in rows if row.parent in allowed]
	allocated = _allocate_targets(rows, year, months, item_groups)
	totals = {month: 0.0 for month in months}
	for person in allocated.values():
		for month, amount in person["by_month"].items():
			totals[month] = flt(totals[month] + amount)
	return totals


def _merge_people(
	people_names,
	people_rows,
	targets,
	person_months=None,
	months_in_view=None,
	keep_zeros=False,
):
	months_in_view = list(months_in_view or [])
	person_months = person_months or {}
	merged = []
	for name in people_names:
		actuals = people_rows.get(name) or {"actual": 0.0, "document_count": 0}
		target = flt((targets.get(name) or {}).get("total"))
		actual = flt(actuals["actual"])
		if not keep_zeros and actual == 0 and target == 0:
			continue
		raw_months = person_months.get(name) or {}
		by_month = {month: flt(raw_months.get(month)) for month in months_in_view}
		raw_targets = (targets.get(name) or {}).get("by_month") or {}
		target_by_month = {month: flt(raw_targets.get(month)) for month in months_in_view}
		merged.append(
			{
				"sales_person": name,
				"actual": actual,
				"target": target,
				"achievement": _achievement(actual, target),
				"document_count": cint(actuals["document_count"]),
				"by_month": by_month,
				"target_by_month": target_by_month,
			}
		)
	merged.sort(key=lambda row: (-row["actual"], row["sales_person"]))
	return merged


def _merge_months(year, months_in_view, month_rows, month_targets, prior_actuals):
	rows = []
	for month in months_in_view:
		actual = flt((month_rows.get(month) or {}).get("actual"))
		target = flt(month_targets.get(month))
		prior = prior_actuals.get(month) or {}
		previous_actual = flt(prior.get("actual"))
		change = actual - previous_actual
		if previous_actual == 0:
			change_percent = None
		else:
			change_percent = change * 100.0 / previous_actual
		prev_month = cint(prior.get("month")) or (12 if month == 1 else month - 1)
		prev_year = cint(prior.get("year")) or (year - 1 if month == 1 else year)
		rows.append(
			{
				"month": month,
				"label": NUM_TO_MONTH_ABBR.get(month, str(month)),
				"year": year,
				"actual": actual,
				"target": target,
				"achievement": _achievement(actual, target),
				"document_count": cint((month_rows.get(month) or {}).get("document_count")),
				"previous_actual": previous_actual,
				"previous_month": prev_month,
				"previous_year": prev_year,
				"previous_label": NUM_TO_MONTH_ABBR.get(prev_month, str(prev_month)),
				"change": change,
				"change_percent": change_percent,
			}
		)
	return rows

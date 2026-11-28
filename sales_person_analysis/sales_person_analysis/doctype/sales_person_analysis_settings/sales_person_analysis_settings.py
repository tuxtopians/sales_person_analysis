# Copyright (c) 2026, Savad Ibrahim and Contributors
# License: MIT

import frappe
from frappe import _
from frappe.model.document import Document


class SalesPersonAnalysisSettings(Document):
	def validate(self):
		seen = {}
		labels = {
			"own_only_roles": _("Own Only"),
			"team_roles": _("Team"),
			"see_all_roles": _("See All"),
		}
		for fieldname, label in labels.items():
			for row in self.get(fieldname) or []:
				role = row.role
				if not role:
					continue
				if role in seen:
					frappe.throw(
						_("{0} is already listed under {1}. A role can belong to only one scope.").format(
							frappe.bold(role), frappe.bold(seen[role])
						)
					)
				seen[role] = label

	def on_update(self):
		# A role in these tables is not enough: Frappe will not load the Page
		# unless that role is also on the Page document.
		from sales_person_analysis.install import sync_page_roles

		roles = []
		for fieldname in ("own_only_roles", "team_roles", "see_all_roles"):
			roles.extend(row.role for row in self.get(fieldname) or [] if row.role)
		sync_page_roles(extra_roles=roles)

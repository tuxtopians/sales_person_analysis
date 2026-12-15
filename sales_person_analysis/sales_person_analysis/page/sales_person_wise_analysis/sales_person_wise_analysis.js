// Copyright (c) 2026, Savad Ibrahim and Contributors
// License: MIT
// spa-colour-v10

const HEAD_FILTERS_KEY = "sales_person_analysis:head_filters";

frappe.pages["sales-person-wise-analysis"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Sales Person Wise Analysis"),
		single_column: true,
	});
	frappe.sales_person_wise_analysis = new SalesPersonWiseAnalysis(page);
};

class SalesPersonWiseAnalysis {
	constructor(page) {
		this.page = page;
		this.request_id = 0;
		this.loading = false;
		this.refresh_timer = null;
		this.page_size = 20;
		this.visible_chip_count = 8;

		this.state = {
			doctype: "Sales Invoice",
			status: "All",
			delivery_status: "All",
			group_by: "Customer",
			sales_persons: [],
			year: String(new Date().getFullYear()),
			half: "All",
			quarter: "All",
			months: [],
			weeks: [],
			item_groups: [],
			customers: [],
			customer_labels: {},
			documents: [],
			page: 1,
			expand_sales_persons: false,
			expand_weeks: false,
			expand_item_groups: false,
			item_group_search: "",
			tab: "dashboard",
			dashboard_month: new Date().getMonth() + 1,
		};
		this.restore_head_filters();
		this._restore_group_by = null;
		this._drilled_item_group = null;
		this._restore_item_groups = null;

		this.restriction = { restricted: false, read_only: false, scope: "see_all" };
		this._syncing_header = false;

		this.options = {
			sales_persons: [],
			item_groups: [],
			years: [this.state.year],
			currency: "",
			period: {
				halves: ["All", "H1", "H2"],
				quarters: ["All", "Q1", "Q2", "Q3", "Q4"],
				months: [],
				weeks: [1, 2, 3, 4, 5, 6],
				week_start: 1,
				week_labels: {},
			},
		};

		this.data = {
			rows: [],
			grand_total: 0,
			customer_count: 0,
			total_pages: 1,
			currency: "",
		};

		this.summary = {
			view: "team",
			sales_person: null,
			actual: 0,
			target: 0,
			achievement: null,
			document_count: 0,
			people: [],
			months: [],
			currency: "",
		};

		this.dashboard = {
			view: "team",
			sales_person: null,
			dashboard_month: this.state.dashboard_month,
			customers: [],
			categories: [],
			brands: [],
			people: [],
			months: [],
			focus: {},
			detail: [],
			person_categories: { keys: [], rows: [] },
			person_brands: { keys: [], rows: [] },
			currency: "",
		};

		this.make_actions();
		this.$root = $('<div class="spa-page"></div>').appendTo(page.main);
		this.render_shell();
		this.load_filter_options().then((loaded) => {
			if (loaded !== false) this.refresh();
		});
	}

	make_actions() {
		this.page.set_secondary_action(__("Clear All Filters"), () => this.clear_filters());
		this.page.set_primary_action(__("Refresh"), () => this.refresh(), "refresh");
		this.make_head_filters();
	}

	make_head_filters() {
		this.$head_filters = $(`
			<div class="spa-head-filters">
				<select class="form-control input-sm spa-head-sales-person" aria-label="${__(
					"Sales Person"
				)}"></select>
				<select class="form-control input-sm spa-head-year" aria-label="${__("Year")}"></select>
				<select class="form-control input-sm spa-head-period" aria-label="${__("Period")}"></select>
			</div>
		`);
		const $secondary = this.page.btn_secondary;
		if ($secondary && $secondary.length) {
			this.$head_filters.insertBefore($secondary);
		} else {
			this.page.page_actions.prepend(this.$head_filters);
		}
		this.$head_filters.on("change", ".spa-head-sales-person", (e) => {
			if (this._syncing_header) return;
			if (this.restriction && this.restriction.read_only) return;
			const name = String($(e.currentTarget).val() || "");
			this.state.sales_persons = name ? [name] : [];
			this.state.page = 1;
			this.save_head_filters();
			this.render_sales_persons();
			this.schedule_refresh();
		});
		this.$head_filters.on("change", ".spa-head-year", (e) => {
			if (this._syncing_header) return;
			this.state.year = String($(e.currentTarget).val() || this.state.year);
			this.state.page = 1;
			this.save_head_filters();
			this.refresh_period_options()
				.catch(() => {
					this.options.period.week_labels = {};
				})
				.finally(() => {
					this.render_date_controls();
					this.render_months();
					this.render_weeks();
					this.render_head_filters();
					this.schedule_refresh();
				});
		});
		this.$head_filters.on("change", ".spa-head-period", (e) => {
			if (this._syncing_header) return;
			this.state.dashboard_month = cint($(e.currentTarget).val());
			this.state.half = "All";
			this.state.quarter = "All";
			this.state.page = 1;
			this.save_head_filters();
			this.apply_months_from_dashboard();
			this.render_date_controls();
			this.render_months();
			this.render_weeks();
			this.schedule_refresh();
		});
		this.render_head_filters();
	}

	period_month_labels() {
		return (
			this.options.period.months || [
				"Jan",
				"Feb",
				"Mar",
				"Apr",
				"May",
				"Jun",
				"Jul",
				"Aug",
				"Sep",
				"Oct",
				"Nov",
				"Dec",
			]
		);
	}

	restore_head_filters() {
		try {
			const raw = localStorage.getItem(HEAD_FILTERS_KEY);
			if (!raw) return;
			const stored = JSON.parse(raw);
			if (!stored || typeof stored !== "object") return;
			const month = cint(stored.dashboard_month);
			if (month >= 0 && month <= 12) {
				this.state.dashboard_month = month;
			}
			if (typeof stored.year === "string" && /^\d{4}$/.test(stored.year)) {
				this.state.year = stored.year;
			}
		} catch (err) {
			// Ignore unreadable localStorage (private mode, bad JSON).
		}
	}

	save_head_filters() {
		try {
			localStorage.setItem(
				HEAD_FILTERS_KEY,
				JSON.stringify({
					year: String(this.state.year),
					dashboard_month: cint(this.state.dashboard_month),
				})
			);
		} catch (err) {
			// Ignore quota / private-mode write failures.
		}
	}

	apply_months_from_dashboard() {
		const labels = this.period_month_labels();
		const month = cint(this.state.dashboard_month);
		if (!month) {
			this.state.months = [];
			return;
		}
		const name = labels[month - 1];
		this.state.months = name ? [name] : [];
	}

	sync_dashboard_from_months() {
		const labels = this.period_month_labels();
		if (this.state.months.length === 1) {
			const idx = labels.indexOf(this.state.months[0]);
			this.state.dashboard_month = idx >= 0 ? idx + 1 : 0;
			return;
		}
		this.state.dashboard_month = 0;
	}

	render_head_filters() {
		if (!this.$head_filters) return;
		this._syncing_header = true;
		const people = this.options.sales_persons || [];
		const read_only = !!(this.restriction && this.restriction.read_only);
		const $person = this.$head_filters.find(".spa-head-sales-person");
		let person_html = `<option value="">${__("All Sales Persons")}</option>`;
		person_html += people
			.map(
				(name) =>
					`<option value="${frappe.utils.escape_html(name)}">${frappe.utils.escape_html(name)}</option>`
			)
			.join("");
		$person.html(person_html);
		$person.prop("disabled", read_only);
		if (read_only) {
			$person.val(people[0] || "");
		} else if (this.state.sales_persons.length === 1) {
			$person.val(this.state.sales_persons[0]);
		} else {
			$person.val("");
		}

		const $year = this.$head_filters.find(".spa-head-year");
		$year.html(
			(this.options.years || [])
				.map((year) => `<option value="${frappe.utils.escape_html(String(year))}">${frappe.utils.escape_html(
					String(year)
				)}</option>`)
				.join("")
		);
		$year.val(this.state.year);

		const labels = this.period_month_labels();
		const $period = this.$head_filters.find(".spa-head-period");
		let period_html = `<option value="0">${__("Full year")}</option>`;
		period_html += labels
			.map((label, idx) => `<option value="${idx + 1}">${__(label)}</option>`)
			.join("");
		$period.html(period_html);
		$period.val(String(cint(this.state.dashboard_month)));
		this._syncing_header = false;
	}

	render_shell() {
		this.$root.html(`
			<div class="spa-tabs" role="tablist">
				<button type="button" class="spa-tab is-active" data-tab="dashboard" role="tab" aria-selected="true">
					${__("Dashboard")}
				</button>
				<button type="button" class="spa-tab" data-tab="analysis" role="tab" aria-selected="false">
					${__("Analysis")}
				</button>
				<button type="button" class="spa-tab" data-tab="month_on_month" role="tab" aria-selected="false">
					${__("Month on Month")}
				</button>
			</div>
			<div class="spa-summary-section spa-tab-panel" data-tab-panel="dashboard"></div>
			<div class="spa-mom-section spa-tab-panel spa-hidden" data-tab-panel="month_on_month"></div>
			<div class="spa-tab-panel spa-hidden" data-tab-panel="analysis">
				<div class="spa-filter-panel">
					<div class="spa-filter-row spa-doctype-row"></div>
					<div class="spa-filter-row spa-sales-person-row"></div>
					<div class="spa-filter-row spa-date-row"></div>
					<div class="spa-filter-row spa-month-row"></div>
					<div class="spa-filter-row spa-week-row"></div>
					<div class="spa-filter-row spa-item-group-row"></div>
				</div>
				<div class="spa-table-section">
					<div class="spa-table-header">
						<div class="spa-table-title">
							<span class="spa-analysis-title">${__("Customer Wise Sales")}</span>
							<span class="spa-count-badge spa-count">0 ${__("customers")}</span>
							<span class="spa-customer-filter"></span>
						</div>
						<div class="spa-table-header-actions">
							<fieldset class="spa-group-by"></fieldset>
							<button type="button" class="btn btn-default btn-sm spa-export-btn">
								<span class="octicon octicon-desktop-download"></span> ${__("Export")}
							</button>
						</div>
					</div>
					<div class="spa-table-body"></div>
					<div class="spa-table-footer">
						<div class="spa-pagination"></div>
						<div class="spa-totals">
							<div class="spa-grand-total">
								${__("Grand Total (incl. VAT)")}
								<span class="spa-amount">0</span>
								<span class="spa-grand-achievement"></span>
							</div>
							<div class="spa-grand-total spa-payment-pending-total" style="display: none">
								${__("Payment Pending")}
								<span class="spa-amount">0</span>
							</div>
							<div class="spa-grand-total spa-delivery-pending-total" style="display: none">
								${__("Delivery Pending")}
								<span class="spa-amount">0</span>
							</div>
						</div>
					</div>
				</div>
			</div>
		`);

		this.$root.find(".spa-export-btn").on("click", () => this.export_csv());
		this.bind_filter_events();
		this.render_group_by();
		this.render_filters();
		this.render_tabs();
		this.render_table();
	}

	bind_filter_events() {
		this.$root.on("click", "[data-doctype]", (e) => {
			const doctype = $(e.currentTarget).data("doctype");
			if (doctype === this.state.doctype) return;
			this.state.doctype = doctype;
			this.state.documents = [];
			this.reset_item_group_drill();
			this.state.page = 1;
			this.load_filter_options().then(() => this.schedule_refresh());
		});

		this.$root.on("click", "[data-status]", (e) => {
			const status = String($(e.currentTarget).data("status"));
			if (status === this.state.status) return;
			this.state.status = status;
			this.state.page = 1;
			this.load_filter_options().then(() => this.schedule_refresh());
		});

		this.$root.on("click", "[data-delivery]", (e) => {
			const delivery_status = String($(e.currentTarget).data("delivery"));
			if (delivery_status === this.state.delivery_status) return;
			this.state.delivery_status = delivery_status;
			this.state.page = 1;
			this.load_filter_options().then(() => this.schedule_refresh());
		});

		this.$root.on("click", "[data-sales-person]", (e) => {
			if (this.restriction && this.restriction.read_only) return;
			const name = String($(e.currentTarget).data("sales-person"));
			if (name === "__all__") {
				this.state.sales_persons = [];
			} else {
				this.toggle_list(this.state.sales_persons, name);
			}
			this.state.page = 1;
			this.render_sales_persons();
			this.schedule_refresh();
		});

		this.$root.on("click", "[data-expand-sales]", () => {
			this.state.expand_sales_persons = !this.state.expand_sales_persons;
			this.render_sales_persons();
		});

		this.$root.on("change", ".spa-year-select, .spa-half-select, .spa-quarter-select", (e) => {
			const $el = $(e.currentTarget);
			if ($el.hasClass("spa-year-select")) {
				this.state.year = $el.val();
				this.state.page = 1;
				this.refresh_period_options()
					.catch(() => {
						this.options.period.week_labels = {};
					})
					.finally(() => {
						this.render_weeks();
						this.render_head_filters();
						this.schedule_refresh();
					});
				return;
			} else if ($el.hasClass("spa-half-select")) {
				this.state.half = $el.val();
				this.state.quarter = "All";
				this.state.months = [];
				this.sync_dashboard_from_months();
				this.refresh_period_options().then(() => {
					this.state.page = 1;
					this.render_filters();
					this.schedule_refresh();
				});
				return;
			} else {
				this.state.quarter = $el.val();
				this.state.months = [];
				this.sync_dashboard_from_months();
				this.refresh_period_options().then(() => {
					this.state.page = 1;
					this.render_filters();
					this.schedule_refresh();
				});
				return;
			}
		});

		this.$root.on("click", "[data-month]", (e) => {
			const month = String($(e.currentTarget).data("month"));
			if (month === "__all__") {
				this.state.months = [];
			} else {
				this.toggle_list(this.state.months, month);
			}
			this.sync_dashboard_from_months();
			this.state.page = 1;
			this.render_months();
			this.render_weeks();
			this.schedule_refresh();
		});

		this.$root.on("click", "[data-week]", (e) => {
			const week = String($(e.currentTarget).data("week"));
			if (week === "__all__") {
				this.state.weeks = [];
			} else {
				this.toggle_list(this.state.weeks, week);
			}
			this.state.page = 1;
			this.render_weeks();
			this.schedule_refresh();
		});

		this.$root.on("click", "[data-expand-weeks]", () => {
			this.state.expand_weeks = !this.state.expand_weeks;
			this.render_weeks();
		});

		this.$root.on("click", "[data-item-group]", (e) => {
			const name = String($(e.currentTarget).data("item-group"));
			this._drilled_item_group = null;
			this._restore_item_groups = null;
			if (name === "__all__") {
				this.state.item_groups = [];
			} else {
				this.toggle_list(this.state.item_groups, name);
			}
			this.state.page = 1;
			this.render_item_groups();
			this.render_customer_filter();
			this.schedule_refresh();
		});

		this.$root.on("click", "[data-expand-item-groups]", () => {
			this.state.expand_item_groups = !this.state.expand_item_groups;
			this.render_item_groups();
		});

		this.$root.on("input", ".spa-item-search", (e) => {
			this.state.item_group_search = e.target.value || "";
			this.render_item_groups();
		});

		this.$root.on("click", "[data-page]", (e) => {
			const page = cint($(e.currentTarget).data("page"));
			if (!page || page === this.state.page) return;
			this.state.page = page;
			this.refresh();
		});

		this.$root.on("change", "input[name='spa-group-by']", (e) => {
			const group_by = String($(e.currentTarget).val() || "");
			if (!group_by || group_by === this.state.group_by) return;
			this.state.group_by = group_by;
			this._restore_group_by = null;
			this.state.page = 1;
			this.$root.find(".spa-analysis-title").text(this.group_title());
			this.refresh();
		});

		this.$root.on("click", ".spa-tabs [data-tab]", (e) => {
			const tab = String($(e.currentTarget).data("tab") || "");
			if (!tab || tab === this.state.tab) return;
			this.state.tab = tab;
			this.render_tabs();
		});

		this.$root.on("click", "[data-summary-person]", (e) => {
			if (this.restriction && this.restriction.read_only) return;
			const name = String($(e.currentTarget).data("summary-person") || "");
			if (!name) return;
			this.state.sales_persons = [name];
			this.state.page = 1;
			this.render_sales_persons();
			this.schedule_refresh();
		});

		this.$root.on("click", "a[data-filter-customer]", (e) => {
			e.preventDefault();
			e.stopPropagation();
			const customer = String($(e.currentTarget).attr("data-filter-customer") || "");
			const customer_name = String($(e.currentTarget).attr("data-customer-name") || "");
			this.filter_to_customer(customer, customer_name);
		});

		this.$root.on("click", "[data-customer]", (e) => {
			if ($(e.target).closest("a, button").length) return;
			const customer = String($(e.currentTarget).attr("data-customer") || "");
			const customer_name = String($(e.currentTarget).attr("data-customer-name") || "");
			this.filter_to_customer(customer, customer_name);
		});

		this.$root.on("keydown", "[data-customer]", (e) => {
			if (e.key !== "Enter" && e.key !== " ") return;
			if ($(e.target).closest("a, button").length) return;
			e.preventDefault();
			const customer = String($(e.currentTarget).attr("data-customer") || "");
			const customer_name = String($(e.currentTarget).attr("data-customer-name") || "");
			this.filter_to_customer(customer, customer_name);
		});

		this.$root.on("click", "[data-clear-customer]", (e) => {
			e.preventDefault();
			e.stopPropagation();
			this.clear_customer_filter();
		});

		this.$root.on("click", "[data-filter-document]", (e) => {
			e.preventDefault();
			e.stopPropagation();
			const name = String($(e.currentTarget).attr("data-filter-document") || "");
			this.filter_to_document(name);
		});

		this.$root.on("click", "tr[data-document]", (e) => {
			if ($(e.target).closest("a, button").length) return;
			const name = String($(e.currentTarget).attr("data-document") || "");
			this.filter_to_document(name);
		});

		this.$root.on("keydown", "tr[data-document]", (e) => {
			if (e.key !== "Enter" && e.key !== " ") return;
			if ($(e.target).closest("a, button").length) return;
			e.preventDefault();
			const name = String($(e.currentTarget).attr("data-document") || "");
			this.filter_to_document(name);
		});

		this.$root.on("click", "[data-clear-document]", (e) => {
			e.preventDefault();
			e.stopPropagation();
			this.clear_document_filter();
		});

		this.$root.on("click", "[data-filter-item-group]", (e) => {
			e.preventDefault();
			e.stopPropagation();
			const name = String($(e.currentTarget).attr("data-filter-item-group") || "");
			this.filter_to_item_group(name);
		});

		this.$root.on("click", "tr[data-item-group-row]", (e) => {
			if ($(e.target).closest("a, button").length) return;
			const name = String($(e.currentTarget).attr("data-item-group-row") || "");
			this.filter_to_item_group(name);
		});

		this.$root.on("keydown", "tr[data-item-group-row]", (e) => {
			if (e.key !== "Enter" && e.key !== " ") return;
			if ($(e.target).closest("a, button").length) return;
			e.preventDefault();
			const name = String($(e.currentTarget).attr("data-item-group-row") || "");
			this.filter_to_item_group(name);
		});

		this.$root.on("click", "[data-clear-item-group]", (e) => {
			e.preventDefault();
			e.stopPropagation();
			this.clear_item_group_drill();
		});
	}

	filter_to_customer(customer, customer_name) {
		if (!customer) return;
		const already =
			this.state.customers.length === 1 &&
			this.state.customers[0] === customer &&
			this.state.group_by === "Invoice" &&
			!(this.state.documents || []).length;
		if (already) return;
		this.filter_generation = (this.filter_generation || 0) + 1;
		this.state.customers = [customer];
		this.state.documents = [];
		this.reset_item_group_drill();
		this.state.customer_labels = {
			...this.state.customer_labels,
			[customer]: customer_name || customer,
		};
		if (this.state.group_by !== "Invoice") {
			this._restore_group_by = this.state.group_by;
			this.state.group_by = "Invoice";
		}
		if (this.state.tab !== "analysis") {
			this.state.tab = "analysis";
			this.render_tabs();
		}
		this.state.page = 1;
		this.render_group_by();
		this.render_item_groups();
		this.render_customer_filter();
		this.refresh();
	}

	filter_to_document(name) {
		if (!name) return;
		const documents = this.state.documents || [];
		const already =
			documents.length === 1 && documents[0] === name && this.state.group_by === "Item Group";
		if (already) return;
		this.filter_generation = (this.filter_generation || 0) + 1;
		this.state.documents = [name];
		this.reset_item_group_drill();
		if (this.state.group_by !== "Item Group") {
			this.state.group_by = "Item Group";
		}
		if (this.state.tab !== "analysis") {
			this.state.tab = "analysis";
			this.render_tabs();
		}
		this.state.page = 1;
		this.render_group_by();
		this.render_item_groups();
		this.render_customer_filter();
		this.refresh();
	}

	filter_to_item_group(name) {
		if (!name || !(this.state.documents || []).length) return;
		const selected = this.state.item_groups || [];
		const already =
			this._drilled_item_group === name &&
			this.state.group_by === "Item" &&
			selected.length === 1 &&
			selected[0] === name;
		if (already) return;
		this.filter_generation = (this.filter_generation || 0) + 1;
		if (!this._drilled_item_group) {
			this._restore_item_groups = selected.slice();
		}
		this._drilled_item_group = name;
		this.state.item_groups = [name];
		this.state.group_by = "Item";
		if (this.state.tab !== "analysis") {
			this.state.tab = "analysis";
			this.render_tabs();
		}
		this.state.page = 1;
		this.render_group_by();
		this.render_item_groups();
		this.render_customer_filter();
		this.refresh();
	}

	clear_item_group_drill() {
		if (!this._drilled_item_group) return;
		this.filter_generation = (this.filter_generation || 0) + 1;
		this.state.item_groups = (this._restore_item_groups || []).slice();
		this._restore_item_groups = null;
		this._drilled_item_group = null;
		this.state.group_by = "Item Group";
		this.state.page = 1;
		this.render_group_by();
		this.render_item_groups();
		this.render_customer_filter();
		this.refresh();
	}

	reset_item_group_drill() {
		if (this._drilled_item_group) {
			this.state.item_groups = (this._restore_item_groups || []).slice();
		}
		this._drilled_item_group = null;
		this._restore_item_groups = null;
	}

	clear_document_filter() {
		if (!(this.state.documents || []).length && !this._drilled_item_group) return;
		this.filter_generation = (this.filter_generation || 0) + 1;
		this.state.documents = [];
		this.reset_item_group_drill();
		this.state.group_by = "Invoice";
		this.state.page = 1;
		this.render_group_by();
		this.render_item_groups();
		this.render_customer_filter();
		this.refresh();
	}

	clear_customer_filter() {
		if (!this.state.customers.length && !(this.state.documents || []).length) return;
		this.filter_generation = (this.filter_generation || 0) + 1;
		this.state.customers = [];
		this.state.documents = [];
		this.reset_item_group_drill();
		if (this._restore_group_by) {
			this.state.group_by = this._restore_group_by;
			this._restore_group_by = null;
		}
		this.state.page = 1;
		this.render_group_by();
		this.render_item_groups();
		this.render_customer_filter();
		this.refresh();
	}

	document_filter_label() {
		return this.state.doctype === "Sales Order" ? __("Order") : __("Invoice");
	}

	render_customer_filter() {
		const customers = this.state.customers || [];
		const documents = this.state.documents || [];
		const drilled_group = this._drilled_item_group || "";
		const $slot = this.$root.find(".spa-customer-filter");
		if (!customers.length && !documents.length && !drilled_group) {
			$slot.html("");
			return;
		}
		const chips = customers
			.map((id) => {
				const label = frappe.utils.escape_html(this.state.customer_labels[id] || id);
				const value = frappe.utils.escape_html(id);
				return `<button type="button" class="spa-chip is-selected spa-customer-chip" data-clear-customer="${value}" title="${__(
					"Clear customer filter"
				)}">${label}<span class="spa-chip-x" aria-hidden="true">&times;</span></button>`;
			})
			.join("");
		const document_chips = documents
			.map((id) => {
				const value = frappe.utils.escape_html(id);
				return `<button type="button" class="spa-chip is-selected spa-customer-chip" data-clear-document="${value}" title="${__(
					"Clear order filter"
				)}">${value}<span class="spa-chip-x" aria-hidden="true">&times;</span></button>`;
			})
			.join("");
		const parts = [];
		if (chips) {
			parts.push(`<span class="spa-filter-label">${__("Customer")}:</span>${chips}`);
		}
		if (document_chips) {
			parts.push(
				`<span class="spa-filter-label">${this.document_filter_label()}:</span>${document_chips}`
			);
		}
		if (drilled_group) {
			const value = frappe.utils.escape_html(drilled_group);
			parts.push(
				`<span class="spa-filter-label">${__("Item Group")}:</span><button type="button" class="spa-chip is-selected spa-customer-chip" data-clear-item-group="${value}" title="${__(
					"Clear item group filter"
				)}">${value}<span class="spa-chip-x" aria-hidden="true">&times;</span></button>`
			);
		}
		$slot.html(parts.join(""));
	}

	toggle_list(list, value) {
		const idx = list.indexOf(value);
		if (idx >= 0) {
			list.splice(idx, 1);
		} else {
			list.push(value);
		}
	}

	async load_filter_options() {
		try {
			const message = await frappe.xcall(
				"sales_person_analysis.api.analysis.get_filter_options",
				{
					doctype: this.state.doctype,
					status: this.state.status,
					delivery_status: this.state.delivery_status,
				}
			);
			this.options.sales_persons = message.sales_persons || [];
			this.restriction = message.restriction || {
				restricted: false,
				read_only: false,
				scope: "see_all",
			};
			if (this.restriction.read_only) {
				this.state.sales_persons = this.options.sales_persons.slice();
			}
			this.options.item_groups = message.item_groups || [];
			this.options.years = (message.years || []).map(String);
			this.options.currency = message.currency || "";
			this.options.period = message.period || this.options.period;

			if (!this.options.years.includes(this.state.year)) {
				this.state.year = this.options.years[0] || String(new Date().getFullYear());
			}
			this.state.sales_persons = this.state.sales_persons.filter((n) =>
				this.options.sales_persons.includes(n)
			);
			this.state.item_groups = this.state.item_groups.filter((n) =>
				this.options.item_groups.includes(n)
			);
			await this.refresh_period_options();
			if (this.state.dashboard_month == null || this.state.dashboard_month === "") {
				this.state.dashboard_month = new Date().getMonth() + 1;
			}
			this.apply_months_from_dashboard();
			this.render_filters();
			return true;
		} catch (err) {
			console.error(err);
			const text = server_message(err, __("Failed to load filter options"));
			frappe.show_alert({ message: text, indicator: "red" });
			this.$root.find(".spa-table-body").html(
				`<div class="spa-error">${frappe.utils.escape_html(text)}</div>`
			);
			return false;
		}
	}

	async refresh_period_options() {
		const message = await frappe.xcall("sales_person_analysis.api.analysis.get_period_options", {
			half: this.state.half,
			quarter: this.state.quarter,
			year: cint(this.state.year),
		});
		this.options.period = message;
		const allowed_months = message.months || [];
		this.state.months = this.state.months.filter((m) => allowed_months.includes(m));
		if (message.quarter && message.quarter !== this.state.quarter) {
			this.state.quarter = message.quarter;
		}
	}

	render_filters() {
		this.render_doctypes();
		this.render_sales_persons();
		this.render_date_controls();
		this.render_months();
		this.render_weeks();
		this.render_item_groups();
		this.render_group_by();
		this.render_customer_filter();
	}

	group_by_options() {
		const invoice_label = this.state.doctype === "Sales Order" ? __("Order") : __("Invoice");
		return [
			{ value: "Invoice", label: invoice_label },
			{ value: "Customer", label: __("Customer") },
			{ value: "Item", label: __("Item") },
			{ value: "Item Group", label: __("Item Group") },
		];
	}

	group_title() {
		switch (this.state.group_by) {
			case "Invoice":
				return this.state.doctype === "Sales Order"
					? __("Order Wise Sales")
					: __("Invoice Wise Sales");
			case "Item":
				return __("Item Wise Sales");
			case "Item Group":
				return __("Item Group Wise Sales");
			default:
				return __("Customer Wise Sales");
		}
	}

	group_count_text(count) {
		switch (this.state.group_by) {
			case "Invoice":
				if (this.state.doctype === "Sales Order") {
					return `${count} ${count === 1 ? __("order") : __("orders")}`;
				}
				return `${count} ${count === 1 ? __("invoice") : __("invoices")}`;
			case "Item":
				return `${count} ${count === 1 ? __("item") : __("items")}`;
			case "Item Group":
				return `${count} ${count === 1 ? __("item group") : __("item groups")}`;
			default:
				return `${count} ${count === 1 ? __("customer") : __("customers")}`;
		}
	}

	render_group_by() {
		const options = this.group_by_options()
			.map((opt) => {
				const checked = this.state.group_by === opt.value ? "checked" : "";
				return `<label class="spa-radio">
					<input type="radio" name="spa-group-by" value="${frappe.utils.escape_html(
						opt.value
					)}" ${checked}>
					${frappe.utils.escape_html(opt.label)}
				</label>`;
			})
			.join("");
		this.$root.find(".spa-group-by").html(
			`<legend class="spa-group-by-legend">${__("Group by")}</legend>${options}`
		);
		this.$root.find(".spa-analysis-title").text(this.group_title());
	}

	render_tabs() {
		const allowed = ["dashboard", "analysis", "month_on_month"];
		const tab = allowed.includes(this.state.tab) ? this.state.tab : "dashboard";
		this.state.tab = tab;
		this.$root.find(".spa-tabs [data-tab]").each((_, el) => {
			const $el = $(el);
			const selected = $el.data("tab") === tab;
			$el.toggleClass("is-active", selected).attr("aria-selected", selected ? "true" : "false");
		});
		this.$root.find("[data-tab-panel]").each((_, el) => {
			const $el = $(el);
			$el.toggleClass("spa-hidden", $el.data("tab-panel") !== tab);
		});
	}

	render_doctypes() {
		const doctypes = ["Sales Invoice", "Sales Order"]
			.map((dt) => {
				const selected = this.state.doctype === dt ? "is-selected" : "";
				return `<button type="button" class="spa-chip ${selected}" data-doctype="${dt}" aria-pressed="${
					this.state.doctype === dt
				}">${__(dt)}</button>`;
			})
			.join("");
		const payment = this.choice_group(
			__("Payment"),
			["All", "Paid", "Pending"],
			this.state.status,
			"status"
		);
		const delivery = this.choice_group(
			__("Delivery"),
			["All", "Delivered", "Pending"],
			this.state.delivery_status,
			"delivery"
		);
		this.$root.find(".spa-doctype-row").html(doctypes + payment + delivery);
	}

	choice_group(label, values, selected, attr) {
		const chips = values
			.map((value) => {
				const is_selected = selected === value;
				return `<button type="button" class="spa-chip ${
					is_selected ? "is-selected" : ""
				}" data-${attr}="${value}" aria-pressed="${is_selected}">${__(value)}</button>`;
			})
			.join("");
		return `<span class="spa-filter-group"><span class="spa-filter-label">${frappe.utils.escape_html(
			label
		)}:</span>${chips}</span>`;
	}

	render_sales_persons() {
		const read_only = !!(this.restriction && this.restriction.read_only);
		const all_selected = !this.state.sales_persons.length;
		let names = this.options.sales_persons.slice();
		const hidden = !this.state.expand_sales_persons
			? Math.max(0, names.length - this.visible_chip_count)
			: 0;
		if (hidden) {
			names = names.slice(0, this.visible_chip_count);
		}

		let html = "";
		if (!read_only) {
			html += `<button type="button" class="spa-chip ${
				all_selected ? "is-selected" : ""
			}" data-sales-person="__all__" aria-pressed="${all_selected}">${__("All Sales Persons")}</button>`;
		}

		html += names
			.map((name) => {
				const selected = read_only || this.state.sales_persons.includes(name);
				return `<button type="button" class="spa-chip ${
					selected ? "is-selected-soft" : ""
				}" data-sales-person="${frappe.utils.escape_html(name)}" aria-pressed="${selected}">${frappe.utils.escape_html(
					name
				)}</button>`;
			})
			.join("");

		if (hidden) {
			html += `<button type="button" class="spa-chip spa-more" data-expand-sales>+${hidden} ${__(
				"more"
			)}</button>`;
		} else if (this.state.expand_sales_persons && this.options.sales_persons.length > this.visible_chip_count) {
			html += `<button type="button" class="spa-chip spa-more" data-expand-sales>${__("Show less")}</button>`;
		}

		this.$root.find(".spa-sales-person-row").html(html);
		this.render_head_filters();
	}

	render_date_controls() {
		const years = this.options.years
			.map((y) => `<option value="${y}" ${y === this.state.year ? "selected" : ""}>${y}</option>`)
			.join("");
		const halves = (this.options.period.halves || ["All", "H1", "H2"])
			.map(
				(h) =>
					`<option value="${h}" ${h === this.state.half ? "selected" : ""}>${
						h === "All" ? __("All") : h
					}</option>`
			)
			.join("");
		const quarters = (this.options.period.quarters || ["All", "Q1", "Q2", "Q3", "Q4"])
			.map(
				(q) =>
					`<option value="${q}" ${q === this.state.quarter ? "selected" : ""}>${
						q === "All" ? __("All") : q
					}</option>`
			)
			.join("");

		this.$root.find(".spa-date-row").html(`
			<div class="spa-date-controls">
				<div class="spa-date-field">
					<label>${__("Year")}</label>
					<select class="form-control spa-year-select">${years}</select>
				</div>
				<div class="spa-date-field">
					<label>${__("Half Year")}</label>
					<select class="form-control spa-half-select">${halves}</select>
				</div>
				<div class="spa-date-field">
					<label>${__("Quarter")}</label>
					<select class="form-control spa-quarter-select">${quarters}</select>
				</div>
			</div>
		`);
		this.render_head_filters();
	}

	render_months() {
		const months = this.options.period.months || [];
		const all_selected = !this.state.months.length;
		let html = `<button type="button" class="spa-chip ${
			all_selected ? "is-selected" : ""
		}" data-month="__all__" aria-pressed="${all_selected}">${__("All Months")}</button>`;
		html += months
			.map((m) => {
				const selected = this.state.months.includes(m);
				return `<button type="button" class="spa-chip ${
					selected ? "is-selected-soft" : ""
				}" data-month="${m}" aria-pressed="${selected}">${__(m)}</button>`;
			})
			.join("");
		this.$root.find(".spa-month-row").html(html);
		this.render_head_filters();
	}

	render_weeks() {
		let weeks = (this.options.period.weeks || [1, 2, 3, 4, 5, 6]).map(String);
		const all_selected = !this.state.weeks.length;
		const hidden = !this.state.expand_weeks ? Math.max(0, weeks.length - 4) : 0;
		if (hidden) {
			weeks = weeks.slice(0, 4);
		}

		let html = `<button type="button" class="spa-chip ${
			all_selected ? "is-selected" : ""
		}" data-week="__all__" aria-pressed="${all_selected}">${__("All Weeks")}</button>`;
		html += weeks
			.map((w) => {
				const selected = this.state.weeks.includes(w);
				const label = frappe.utils.escape_html(this.week_chip_label(w));
				return `<button type="button" class="spa-chip ${
					selected ? "is-selected-soft" : ""
				}" data-week="${w}" aria-pressed="${selected}" title="${label}">${label}</button>`;
			})
			.join("");
		if (hidden) {
			html += `<button type="button" class="spa-chip spa-more" data-expand-weeks>+ ${__("more")}</button>`;
		} else if (this.state.expand_weeks && (this.options.period.weeks || []).length > 4) {
			html += `<button type="button" class="spa-chip spa-more" data-expand-weeks>${__("Show less")}</button>`;
		}
		this.$root.find(".spa-week-row").html(html);
	}

	week_chip_label(week) {
		// Date spans come from period.week_labels (week_of_month on the server).
		// Shown only when a single month is selected; otherwise the chip stays a number.
		if (this.state.months.length !== 1) {
			return String(week);
		}
		const labels = (this.options.period.week_labels || {})[this.state.months[0]];
		if (!labels) {
			return String(week);
		}
		return labels[String(week)] || `${__("Week")} ${week}`;
	}

	render_item_groups() {
		const search = (this.state.item_group_search || "").toLowerCase();
		let names = this.options.item_groups.filter((n) => !search || n.toLowerCase().includes(search));
		const all_selected = !this.state.item_groups.length;
		const hidden = !this.state.expand_item_groups
			? Math.max(0, names.length - this.visible_chip_count)
			: 0;
		if (hidden) {
			names = names.slice(0, this.visible_chip_count);
		}

		let html = `<button type="button" class="spa-chip ${
			all_selected ? "is-selected" : ""
		}" data-item-group="__all__" aria-pressed="${all_selected}">${__("All Item Groups")}</button>`;
		html += names
			.map((name) => {
				const selected = this.state.item_groups.includes(name);
				return `<button type="button" class="spa-chip ${
					selected ? "is-selected" : ""
				}" data-item-group="${frappe.utils.escape_html(name)}" aria-pressed="${selected}">${frappe.utils.escape_html(
					name
				)}</button>`;
			})
			.join("");
		if (hidden) {
			html += `<button type="button" class="spa-chip spa-more" data-expand-item-groups>+ ${__(
				"more"
			)}</button>`;
		} else if (
			this.state.expand_item_groups &&
			this.options.item_groups.filter((n) => !search || n.toLowerCase().includes(search)).length >
				this.visible_chip_count
		) {
			html += `<button type="button" class="spa-chip spa-more" data-expand-item-groups>${__(
				"Show less"
			)}</button>`;
		}
		html += `<input type="search" class="form-control spa-item-search" placeholder="${__(
			"Search item groups"
		)}" value="${frappe.utils.escape_html(this.state.item_group_search || "")}">`;
		this.$root.find(".spa-item-group-row").html(html);
	}

	schedule_refresh() {
		if (this.refresh_timer) {
			clearTimeout(this.refresh_timer);
		}
		this.refresh_timer = setTimeout(() => this.refresh(), 250);
	}

	get_filters(extra = {}) {
		return {
			doctype: this.state.doctype,
			status: this.state.status,
			delivery_status: this.state.delivery_status,
			group_by: this.state.group_by,
			year: cint(this.state.year),
			half: this.state.half,
			quarter: this.state.quarter,
			months: this.state.months.slice(),
			weeks: this.state.weeks.map((w) => cint(w)),
			sales_persons: this.state.sales_persons.slice(),
			item_groups: this.state.item_groups.slice(),
			customers: (this.state.customers || []).slice(),
			customer_names: (this.state.customers || []).map(
				(id) => (this.state.customer_labels || {})[id] || id
			),
			documents: (this.state.documents || []).slice(),
			page: this.state.page,
			page_size: this.page_size,
			...extra,
		};
	}

	async refresh() {
		if (this.loading) {
			this.pending_refresh = true;
			return;
		}
		this.loading = true;
		this.pending_refresh = false;
		const request_id = ++this.request_id;
		const filter_generation = this.filter_generation || 0;
		this.render_loading();

		try {
			const filters = this.get_filters();
			const requested_customers = (filters.customers || []).slice();
			const requested_documents = (filters.documents || []).slice();
			const dashboard_filters = {
				...filters,
				dashboard_month: this.state.dashboard_month,
			};
			const customers = JSON.stringify(requested_customers);
			const [message, summary, dashboard] = await Promise.all([
				frappe.xcall("sales_person_analysis.api.analysis.get_customer_wise_sales", {
					filters: JSON.stringify(filters),
					customers,
				}),
				frappe.xcall("sales_person_analysis.api.summary.get_sales_person_summary", {
					filters: JSON.stringify(filters),
					customers,
				}),
				frappe.xcall("sales_person_analysis.api.dashboard.get_sales_person_dashboard", {
					filters: JSON.stringify(dashboard_filters),
					customers,
				}),
			]);
			if (request_id !== this.request_id) return;
			if (
				filter_generation !== (this.filter_generation || 0) ||
				!this.same_customers(requested_customers, this.state.customers) ||
				!this.same_customers(requested_documents, this.state.documents)
			) {
				this.pending_refresh = true;
				return;
			}
			this.data = message;
			this.summary = summary;
			this.dashboard = this.dashboard_for_selected_customer(dashboard);
			this.options.currency = message.currency || summary.currency || dashboard.currency || this.options.currency;
			this.render_table();
			this.render_summary();
			this.render_month_on_month();
			this.save_head_filters();
		} catch (err) {
			if (request_id !== this.request_id) return;
			console.error(err);
			const text = server_message(err, __("Could not load sales data. Please try again."));
			const error = `<div class="spa-error">${frappe.utils.escape_html(text)}</div>`;
			this.$root.find(".spa-table-body").html(error);
			this.$root.find(".spa-summary-section").html(error);
			this.$root.find(".spa-mom-section").html(error);
		} finally {
			if (request_id === this.request_id) {
				this.loading = false;
				if (this.pending_refresh) {
					this.refresh();
				}
			}
		}
	}

	render_loading() {
		const loading = `<div class="spa-loading">${__("Loading...")}</div>`;
		this.$root.find(".spa-table-body").html(loading);
		this.$root.find(".spa-summary-section").html(loading);
		this.$root.find(".spa-mom-section").html(loading);
	}

	achievement_legend() {
		return `<div class="spa-dash-note">
			<span class="spa-pill spa-band-green">${__("Green")} ≥ 100%</span>
			<span class="spa-pill spa-band-amber">${__("Amber")} 70–99%</span>
			<span class="spa-pill spa-band-red">${__("Red")} &lt; 70%</span>
		</div>`;
	}

	heat_amount_cell(actual, pct, currency) {
		const tone = band_class(pct);
		return `<td class="spa-col-amount spa-heat-cell ${tone}"${band_style(tone)}>
			<div>${format_short_html(actual, currency)}</div>
			<div class="spa-heat-pct">${format_percent(pct)}</div>
		</td>`;
	}

	table_identity_headers() {
		switch (this.state.group_by) {
			case "Invoice":
				return [
					this.state.doctype === "Sales Order" ? __("Order") : __("Invoice"),
					__("Customer"),
				];
			case "Item":
				return [__("Item")];
			case "Item Group":
				return [__("Item Group")];
			default:
				return [__("Customer")];
		}
	}

	money_columns(currency) {
		// Pending value columns follow the Pending chip. All and the settled
		// chip keep the sales amount only.
		const with_currency = (label) =>
			currency ? `${label} (${frappe.utils.escape_html(currency)})` : label;
		const columns = [{ key: "amount", label: with_currency(__("Sales Amount incl. VAT")) }];
		if (this.data.status === "Pending") {
			columns.push({ key: "payment_pending", label: with_currency(__("Payment Pending")) });
		}
		if (this.data.delivery_status === "Pending") {
			columns.push({ key: "delivery_pending", label: with_currency(__("Delivery Pending")) });
		}
		return columns;
	}

	table_identity_cells(row) {
		switch (this.state.group_by) {
			case "Invoice": {
				const route = this.state.doctype === "Sales Order" ? "sales-order" : "sales-invoice";
				const invoice_id = row.invoice || row.name || "";
				const invoice = frappe.utils.escape_html(invoice_id);
				const customer_name = frappe.utils.escape_html(row.customer_name || row.customer || "");
				const drill = (this.state.customers || []).length > 0 && invoice_id;
				const invoice_cell = !invoice_id
					? invoice
					: drill
						? `<a href="#" class="spa-document-link" data-filter-document="${invoice}">${invoice}</a>`
						: `<a href="/app/${route}/${encodeURIComponent(invoice_id)}">${invoice}</a>`;
				const customer_cell = row.customer
					? `<a href="/app/customer/${encodeURIComponent(row.customer)}" class="spa-customer-link" data-filter-customer="${frappe.utils.escape_html(
							row.customer
					  )}" data-customer-name="${frappe.utils.escape_html(
							row.customer_name || row.customer
					  )}">${customer_name}</a>`
					: customer_name;
				return [invoice_cell, customer_cell];
			}
			case "Item": {
				const item_id = row.item || row.item_code || "";
				const name = frappe.utils.escape_html(row.item_name || item_id);
				return [
					item_id ? `<a href="/app/item/${encodeURIComponent(item_id)}">${name}</a>` : name,
				];
			}
			case "Item Group": {
				const group_id = row.item_group || "";
				const name = frappe.utils.escape_html(group_id);
				const drill = (this.state.documents || []).length > 0 && group_id;
				return [
					drill
						? `<a href="#" class="spa-item-group-link" data-filter-item-group="${name}">${name}</a>`
						: group_id
							? `<a href="/app/item-group/${encodeURIComponent(group_id)}">${name}</a>`
							: name,
				];
			}
			default: {
				const customer_name = frappe.utils.escape_html(row.customer_name || row.customer || "");
				return [customer_name];
			}
		}
	}

	render_totals(currency) {
		const total = flt(this.data.grand_total);
		const $grand = this.$root.find(".spa-grand-total").first().find(".spa-amount");
		$grand.toggleClass("spa-amount-neg", total < 0);
		$grand.text(format_currency(total, currency));
		const pace =
			cint(this.state.dashboard_month) || (this.state.months && this.state.months.length === 1)
				? this.dashboard_month_pace()
				: 0;
		this.$root.find(".spa-grand-achievement").html(
			band_pill(achievement_pct(this.summary.actual, this.summary.target, pace))
		);
		const pending = [
			[".spa-payment-pending-total", this.data.status === "Pending", this.data.payment_pending_total],
			[
				".spa-delivery-pending-total",
				this.data.delivery_status === "Pending",
				this.data.delivery_pending_total,
			],
		];
		for (const [selector, visible, value] of pending) {
			const $total = this.$root.find(selector);
			$total.toggle(!!visible);
			if (visible) {
				const amount = flt(value);
				const $amount = $total.find(".spa-amount");
				$amount.toggleClass("spa-amount-pending", amount > 0);
				$amount.text(format_currency(amount, currency));
			}
		}
	}

	map_month_value(map, month) {
		const src = map || {};
		return flt(src[month] ?? src[String(month)] ?? 0);
	}

	period_actual_of(person) {
		if (!this.state.dashboard_month) return flt(person.actual);
		return this.map_month_value(person.by_month, this.state.dashboard_month);
	}

	period_target_of(person) {
		if (!this.state.dashboard_month) return flt(person.target);
		return this.map_month_value(person.target_by_month, this.state.dashboard_month);
	}

	month_pace(year_actual, year_target) {
		if (flt(year_target) > 0) return flt(year_target) / 12;
		if (flt(year_actual) > 0) return flt(year_actual) / 12;
		return 0;
	}

	dashboard_month_pace() {
		const dash = this.dashboard || {};
		return this.month_pace(dash.year_actual, dash.year_target);
	}

	person_month_pace(person) {
		return this.month_pace(person && person.actual, person && person.target);
	}

	period_pct() {
		const dash = this.dashboard || {};
		if (dash.period_achievement != null && dash.period_achievement !== "") {
			return flt(dash.period_achievement);
		}
		if (!cint(this.state.dashboard_month)) return null;
		return achievement_pct(dash.period_actual, dash.period_target, this.dashboard_month_pace());
	}

	year_pct() {
		const dash = this.dashboard || {};
		if (dash.year_achievement != null && dash.year_achievement !== "") {
			return flt(dash.year_achievement);
		}
		return null;
	}

	cell_pct(actual, target, pace) {
		return achievement_pct(actual, target, pace);
	}

	bar_pct(actual, target, pace, max_actual) {
		const pct = achievement_pct(actual, target, pace);
		if (pct != null) return pct;
		if (flt(max_actual) > 0) return (flt(actual) / flt(max_actual)) * 100;
		return null;
	}

	kpi_cards(currency) {
		const dash = this.dashboard || {};
		const actual = format_short_html(dash.period_actual, currency);
		const target = format_short_html(dash.period_target, currency);
		const gap = flt(dash.focus && dash.focus.gap);
		const exceeded = flt(dash.focus && dash.focus.exceeded);
		const balance_label = exceeded > 0 ? __("Exceeded by") : __("Balance to target");
		const balance = format_short_html(exceeded > 0 ? exceeded : gap, currency);
		const billed = `${cint(dash.customer_count)} · ${flt(dash.qty, 2)} ${__("units")}`;
		const year_sales = format_short_html(dash.year_actual, currency);
		const period_pct = this.period_pct();
		const year_pct = this.year_pct();
		const period_band = band_class(period_pct);
		const year_band = band_class(year_pct);
		const period_width = period_pct == null ? 0 : Math.min(100, Math.max(0, flt(period_pct)));
		const year_width = year_pct == null ? 0 : Math.min(100, Math.max(0, flt(year_pct)));
		return `
			<div class="spa-kpi-grid spa-kpi-grid-six">
				<div class="spa-kpi">
					<div class="spa-kpi-label">${__("Target")}</div>
					<div class="spa-kpi-value">${target}</div>
				</div>
				<div class="spa-kpi ${period_band}"${band_style(period_band)}>
					<div class="spa-kpi-label">${__("Achieved")}</div>
					<div class="spa-kpi-value">${actual}</div>
					<div class="spa-target-bar-wrap spa-kpi-bar">${band_fill(period_band, period_width)}</div>
				</div>
				<div class="spa-kpi ${period_band}"${band_style(period_band)}>
					<div class="spa-kpi-label">${__("Achievement %")}</div>
					<div class="spa-kpi-value">${format_percent(period_pct)}</div>
					<div class="spa-target-bar-wrap spa-kpi-bar">${band_fill(period_band, period_width)}</div>
				</div>
				<div class="spa-kpi">
					<div class="spa-kpi-label">${balance_label}</div>
					<div class="spa-kpi-value">${balance}</div>
				</div>
				<div class="spa-kpi">
					<div class="spa-kpi-label">${__("Customers billed")}</div>
					<div class="spa-kpi-value spa-kpi-value-sm">${frappe.utils.escape_html(billed)}</div>
				</div>
				<div class="spa-kpi ${year_band}"${band_style(year_band)}>
					<div class="spa-kpi-label">${__("Year sales")}</div>
					<div class="spa-kpi-value">${year_sales}</div>
					<div class="spa-target-bar-wrap spa-kpi-bar">${band_fill(year_band, year_width)}</div>
				</div>
			</div>
		`;
	}

	status_banner(currency) {
		const focus = (this.dashboard && this.dashboard.focus) || {};
		const pct = this.period_pct();
		const tone = band_class(pct);
		const width = pct == null ? 0 : Math.min(100, Math.max(0, flt(pct)));
		const text = focus.status_text || "";
		return `
			<div class="spa-status-banner ${tone}"${band_style(tone)}>
				<div class="spa-status-text">${frappe.utils.escape_html(text)}</div>
				<div class="spa-target-bar-wrap">
					${band_fill(tone, width)}
				</div>
			</div>
		`;
	}

	month_bars(currency) {
		const months = this.dashboard.months || [];
		if (!months.length) return "";
		const max_actual = Math.max(0, ...months.map((row) => flt(row.actual)));
		const pace = this.dashboard_month_pace();
		const cols = months
			.map((row) => {
				const actual = flt(row.actual);
				const height = max_actual ? Math.max(8, (actual / max_actual) * 100) : 8;
				const pct = this.bar_pct(actual, row.target, pace, max_actual);
				const tone = band_class(pct) || (actual > 0 ? "spa-band-amber" : "");
				const fill = BAND_FILL[tone] || "#c4413a";
				const track = BAND_BG[tone] || "#eceff5";
				return `<div class="spa-month-bar-col">
					<div class="spa-month-bar-track" style="background-color: ${track}">
						<span class="spa-month-bar ${tone}" style="height: ${height}%; background-color: ${fill} !important"></span>
					</div>
					<div class="spa-month-bar-label">${frappe.utils.escape_html(row.label || String(row.month))}</div>
					<div class="spa-month-bar-amount">${format_short_html(actual, currency)}</div>
					${band_pill(pct)}
				</div>`;
			})
			.join("");
		return `<div class="spa-dash-block">
			<div class="spa-dash-heading">${__("Month by month")}</div>
			<div class="spa-month-bars">${cols}</div>
		</div>`;
	}

	leaderboard(currency) {
		if ((this.dashboard && this.dashboard.view) === "person") return "";
		const people = (this.dashboard.people || []).slice();
		if (!people.length) return "";
		people.sort((a, b) => this.period_actual_of(b) - this.period_actual_of(a));
		const body = people
			.map((row, idx) => {
				const name = frappe.utils.escape_html(row.sales_person);
				const period = this.period_actual_of(row);
				const target = this.period_target_of(row);
				const pace = cint(this.state.dashboard_month) ? this.person_month_pace(row) : 0;
				const pct = this.cell_pct(period, target, pace);
				return `<tr data-summary-person="${name}">
					<td class="spa-col-num">${idx + 1}</td>
					<td class="spa-mom-sticky">${name}</td>
					<td class="spa-col-amount">${format_short_html(period, currency)}</td>
					<td class="spa-col-amount">${format_short_html(target, currency)}</td>
					<td class="spa-col-amount">${band_pill(pct)}</td>
					<td class="spa-col-amount">${format_short_html(row.actual, currency)}</td>
				</tr>`;
			})
			.join("");
		return `<div class="spa-dash-block">
			<div class="spa-dash-heading">${__("Leaderboard")}</div>
			<div class="spa-table-wrap">
				<table class="spa-table table spa-click-rows spa-dash-table">
					<thead>
						<tr>
							<th class="spa-col-num">#</th>
							<th>${__("Sales Person")}</th>
							<th class="spa-col-amount">${__("Period sales")}</th>
							<th class="spa-col-amount">${__("Period target")}</th>
							<th class="spa-col-amount">${__("Achievement")}</th>
							<th class="spa-col-amount">${__("Year sales")}</th>
						</tr>
					</thead>
					<tbody>${body}</tbody>
				</table>
			</div>
		</div>`;
	}

	heatmap(currency) {
		if ((this.dashboard && this.dashboard.view) === "person") return "";
		const people = this.dashboard.people || [];
		const months = this.dashboard.months || [];
		if (!people.length || !months.length) return "";
		const ranked = people.slice().sort((a, b) => flt(b.actual) - flt(a.actual));
		const header = months
			.map(
				(row) =>
					`<th class="spa-col-amount">${frappe.utils.escape_html(row.label || String(row.month))}</th>`
			)
			.join("");
		const body = ranked
			.map((person, idx) => {
				const name = frappe.utils.escape_html(person.sales_person);
				const cells = months
					.map((row) => {
						const actual = this.map_month_value(person.by_month, row.month);
						const target = this.map_month_value(person.target_by_month, row.month);
						const pct = this.cell_pct(actual, target, this.person_month_pace(person));
						const tone = band_class(pct);
						return `<td class="spa-col-amount spa-heat-cell ${tone}"${band_style(tone)}>${band_pill(pct)}</td>`;
					})
					.join("");
				return `<tr data-summary-person="${name}">
					<td class="spa-mom-sticky">${name}</td>
					${cells}
					<td class="spa-col-amount">${format_short_html(person.actual, currency)}</td>
					<td class="spa-col-amount">${format_short_html(person.target, currency)}</td>
					<td class="spa-col-amount spa-heat-cell ${band_class(person.achievement)}"${band_style(band_class(person.achievement))}>${band_pill(person.achievement)}</td>
					<td class="spa-col-num">${idx + 1}</td>
				</tr>`;
			})
			.join("");
		return `<div class="spa-dash-block">
			<div class="spa-dash-heading">${__("Achievement heatmap")}</div>
			<div class="spa-table-wrap">
				<table class="spa-table table spa-mom-table spa-click-rows spa-dash-table">
					<thead>
						<tr>
							<th class="spa-mom-sticky">${__("Sales Person")}</th>
							${header}
							<th class="spa-col-amount">${__("YTD sales")}</th>
							<th class="spa-col-amount">${__("YTD target")}</th>
							<th class="spa-col-amount">${__("YTD %")}</th>
							<th class="spa-col-amount">${__("Rank")}</th>
						</tr>
					</thead>
					<tbody>${body}</tbody>
				</table>
			</div>
		</div>`;
	}

	focus_block(currency) {
		const focus = (this.dashboard && this.dashboard.focus) || {};
		const person = (this.dashboard && this.dashboard.view) === "person";
		const list = (rows, empty) => {
			if (!rows || !rows.length) return `<div class="spa-muted">${empty}</div>`;
			return `<ul class="spa-focus-list">${rows
				.map((row) => {
					const name = frappe.utils.escape_html(row.customer_name || row.customer || "");
					let extra = "";
					if (row.suggest && row.suggest.length) {
						extra = frappe.utils.escape_html(row.suggest.join(", "));
					} else if (row.amount != null) {
						extra = format_short_html(row.amount, currency);
					}
					return `<li${this.customer_click_attrs(row.customer, row.customer_name || row.customer)}>
						<div class="spa-focus-name">${name}</div>
						${extra ? `<div class="spa-muted">${extra}</div>` : ""}
					</li>`;
				})
				.join("")}</ul>`;
		};
		if (!person) {
			const bullets = [];
			if (focus.concentration) {
				bullets.push(
					`${__("Concentration")}: ${frappe.utils.escape_html(
						focus.concentration.customer_name || focus.concentration.customer
					)} (${format_percent(focus.concentration.share)})`
				);
			}
			if (focus.strongest_category) {
				bullets.push(`${__("Strongest item group")}: ${frappe.utils.escape_html(focus.strongest_category)}`);
			}
			if (focus.status_text) bullets.push(frappe.utils.escape_html(focus.status_text));
			(focus.protect || []).slice(0, 3).forEach((row) => {
				bullets.push(
					`${__("Keep happy")}: ${frappe.utils.escape_html(row.customer_name || row.customer)}`
				);
			});
			(focus.win_back || []).slice(0, 3).forEach((row) => {
				bullets.push(
					`${__("Win back")}: ${frappe.utils.escape_html(row.customer_name || row.customer)}`
				);
			});
			if (!bullets.length) {
				return `<div class="spa-dash-block"><div class="spa-dash-heading">${__("Focus")}</div>
					<div class="spa-muted">${__("No focus items for this period.")}</div></div>`;
			}
			return `<div class="spa-dash-block">
				<div class="spa-dash-heading">${__("Focus")}</div>
				<ul class="spa-focus-list">${bullets.map((item) => `<li>${item}</li>`).join("")}</ul>
			</div>`;
		}
		return `<div class="spa-dash-block">
			<div class="spa-dash-heading">${__("Focus")}</div>
			<div class="spa-focus-grid">
				<div class="spa-focus-card spa-focus-keep">
					<div class="spa-dash-heading">${__("Keep happy")}</div>
					${list(focus.protect, __("No top customers this period."))}
				</div>
				<div class="spa-focus-card spa-focus-win">
					<div class="spa-dash-heading">${__("Win back")}</div>
					${list(focus.win_back, __("No lapsed customers."))}
				</div>
				<div class="spa-focus-card spa-focus-drop">
					<div class="spa-dash-heading">${__("Buying less")}</div>
					${list(focus.dropping, __("No customers buying less than last month."))}
				</div>
				<div class="spa-focus-card spa-focus-cross">
					<div class="spa-dash-heading">${__("Sell more groups")}</div>
					${list(focus.cross_sell, __("No cross-sell suggestions."))}
				</div>
			</div>
		</div>`;
	}

	mix_bars(title, rows, currency) {
		const list = rows || [];
		if (!list.length) {
			return `<div class="spa-dash-block">
				<div class="spa-dash-heading">${title}</div>
				<div class="spa-muted">${__("No sales found for the selected filters.")}</div>
			</div>`;
		}
		const max = Math.max(0, ...list.map((row) => flt(row.amount)));
		const cards = list
			.map((row) => {
				const width = max ? Math.max(4, (flt(row.amount) / max) * 100) : 0;
				const tops = (row.top_customers || [])
					.map((c) => {
						const name = frappe.utils.escape_html(c.customer_name || c.customer || "");
						const amt =
							c.amount != null
								? `<span class="spa-muted">${format_short_html(c.amount, currency)}</span>`
								: "";
						return `<div class="spa-mini-cust"${this.customer_click_attrs(
							c.customer,
							c.customer_name || c.customer
						)}><span class="spa-focus-name">${name}</span> ${amt}</div>`;
					})
					.join("");
				return `<div class="spa-mini">
					<div class="spa-mix-name">${frappe.utils.escape_html(row.name)}</div>
					<div class="spa-mix-meta">${format_short_html(row.amount, currency)} · ${format_percent(
						row.share
					)}</div>
					<div class="spa-rank-bar-wrap spa-mini-bar"><span class="spa-rank-bar spa-hbar" style="width: ${width}%; background-color: ${BAND_FILL[band_class(width)] || "#2f5bd3"} !important"></span></div>
					${tops}
				</div>`;
			})
			.join("");
		return `<div class="spa-dash-block">
			<div class="spa-dash-heading">${title}</div>
			<div class="spa-mini-grid">${cards}</div>
		</div>`;
	}

	mix_hbar(title, rows, currency) {
		const list = rows || [];
		if (!list.length) {
			return `<div class="spa-dash-block spa-mix-chart">
				<div class="spa-dash-heading">${title}</div>
				<div class="spa-muted">${__("No sales found for the selected filters.")}</div>
			</div>`;
		}
		const max = Math.max(0, ...list.map((row) => flt(row.amount)));
		const items = list
			.map((row, index) => {
				const amount = flt(row.amount);
				const width = max ? Math.max(2, (amount / max) * 100) : 2;
				const opacity = Math.max(0.45, 1 - index * 0.055);
				const name = frappe.utils.escape_html(row.name || "");
				return `<div class="spa-hbar-row">
					<div class="spa-hbar-label" title="${name}">${name}</div>
					<div class="spa-hbar-track">
						<span class="spa-hbar" style="width: ${width}%; opacity: ${opacity}"></span>
					</div>
					<div class="spa-hbar-meta">${format_short_html(amount, currency)} · ${format_percent(
						row.share
					)}</div>
				</div>`;
			})
			.join("");
		return `<div class="spa-dash-block spa-mix-chart">
			<div class="spa-dash-heading">${title}</div>
			<div class="spa-hbar-list">${items}</div>
		</div>`;
	}

	matrix_table(title, matrix, currency) {
		const keys = (matrix && matrix.keys) || [];
		const rows = (matrix && matrix.rows) || [];
		if (!keys.length || !rows.length) return "";
		const header = keys
			.map((key) => `<th class="spa-col-amount">${frappe.utils.escape_html(key)}</th>`)
			.join("");
		const body = rows
			.map((row) => {
				const cells = keys
					.map((key) => {
						const map = row.cells || {};
						const value = map[key] ?? map[String(key)] ?? 0;
						return `<td class="spa-col-amount">${format_short_html(value, currency)}</td>`;
					})
					.join("");
				return `<tr>
					<td class="spa-mom-sticky">${frappe.utils.escape_html(row.sales_person)}</td>
					${cells}
					<td class="spa-col-amount">${format_short_html(row.total, currency)}</td>
				</tr>`;
			})
			.join("");
		return `<div class="spa-dash-block">
			<div class="spa-dash-heading">${title}</div>
			<div class="spa-table-wrap">
				<table class="spa-table table spa-mom-table spa-dash-table">
					<thead>
						<tr>
							<th class="spa-mom-sticky">${__("Sales Person")}</th>
							${header}
							<th class="spa-col-amount">${__("Total")}</th>
						</tr>
					</thead>
					<tbody>${body}</tbody>
				</table>
			</div>
		</div>`;
	}

	customer_click_attrs(customer, customer_name) {
		if (!customer) return "";
		return ` class="spa-row-clickable" tabindex="0" data-customer="${frappe.utils.escape_html(
			customer
		)}" data-customer-name="${frappe.utils.escape_html(
			customer_name || customer
		)}" title="${__("Show invoices for this customer")}"`;
	}

	customer_table(currency) {
		const rows = this.dashboard.customers || [];
		if (!rows.length) {
			return `<div class="spa-dash-block">
				<div class="spa-dash-heading">${__("Top customers")}</div>
				<div class="spa-muted">${__("No sales found for the selected filters.")}</div>
			</div>`;
		}
		const body = rows
			.map((row, idx) => {
				const star = row.key_account ? " ★" : "";
				const name = frappe.utils.escape_html(row.customer_name || row.customer || "");
				return `<tr${this.customer_click_attrs(row.customer, row.customer_name || row.customer)}>
					<td class="spa-col-num">${idx + 1}</td>
					<td>${name}${star}</td>
					<td class="spa-col-amount">${cint(row.document_count)}</td>
					<td class="spa-col-amount">${format_short_html(row.amount, currency)}</td>
					<td class="spa-col-amount">${format_percent(row.share)}</td>
					<td class="spa-col-amount">${format_short_html(row.ytd, currency)}</td>
				</tr>`;
			})
			.join("");
		return `<div class="spa-dash-block">
			<div class="spa-dash-heading">${__("Top customers")}</div>
			<div class="spa-table-wrap">
				<table class="spa-table table spa-dash-table">
					<thead>
						<tr>
							<th class="spa-col-num">#</th>
							<th>${__("Customer")}</th>
							<th class="spa-col-amount">${__("Invoices")}</th>
							<th class="spa-col-amount">${__("Sales")}</th>
							<th class="spa-col-amount">${__("Share")}</th>
							<th class="spa-col-amount">${__("Year sales")}</th>
						</tr>
					</thead>
					<tbody>${body}</tbody>
				</table>
			</div>
		</div>`;
	}

	detail_table(currency) {
		if ((this.dashboard && this.dashboard.view) !== "person") return "";
		const rows = this.dashboard.detail || [];
		if (!rows.length) return "";
		const body = rows
			.map((row) => {
				const name = frappe.utils.escape_html(row.customer_name || row.customer || "");
				return `<tr${this.customer_click_attrs(row.customer, row.customer_name || row.customer)}>
					<td>${name}</td>
					<td>${frappe.utils.escape_html(row.brand || "")}</td>
					<td>${frappe.utils.escape_html(row.item_group || "")}</td>
					<td class="spa-col-amount">${flt(row.qty, 2)}</td>
					<td class="spa-col-amount">${format_short_html(row.amount, currency)}</td>
					<td class="spa-col-amount">${frappe.utils.escape_html(row.last_date || "")}</td>
				</tr>`;
			})
			.join("");
		return `<div class="spa-dash-block">
			<div class="spa-dash-heading">${__("Customer, brand, item group")}</div>
			<div class="spa-table-wrap">
				<table class="spa-table table spa-dash-table">
					<thead>
						<tr>
							<th>${__("Customer")}</th>
							<th>${__("Brand")}</th>
							<th>${__("Item Group")}</th>
							<th class="spa-col-amount">${__("Qty")}</th>
							<th class="spa-col-amount">${__("Amount")}</th>
							<th class="spa-col-amount">${__("Last date")}</th>
						</tr>
					</thead>
					<tbody>${body}</tbody>
				</table>
			</div>
		</div>`;
	}

	render_summary() {
		const currency = this.dashboard.currency || this.summary.currency || this.options.currency || "";
		this.$root.find(".spa-summary-section").html(`
			${this.kpi_cards(currency)}
			${this.status_banner(currency)}
			${this.month_bars(currency)}
			${this.leaderboard(currency)}
			${this.heatmap(currency)}
			${this.focus_block(currency)}
			<div class="spa-mix-grid">
				${this.mix_bars(__("Sales by item group"), this.dashboard.categories, currency)}
				${
					(this.dashboard && this.dashboard.view) === "person"
						? this.mix_bars(__("Top brands"), this.dashboard.brands, currency)
						: this.mix_hbar(__("Top brands"), this.dashboard.brands, currency)
				}
			</div>
			${this.matrix_table(__("Person × Item Group"), this.dashboard.person_categories, currency)}
			${this.matrix_table(__("Person × Brand"), this.dashboard.person_brands, currency)}
			${this.customer_table(currency)}
			${this.detail_table(currency)}
		`);
	}

	render_month_on_month() {
		const currency = this.summary.currency || this.options.currency || "";
		const months = this.summary.months || [];
		const people = this.summary.people || [];
		const title = this.summary.sales_person
			? this.summary.sales_person
			: __("Month on Month");
		const first_label = people.length ? __("Sales Person") : "";
		const month_headers = months
			.map(
				(row) =>
					`<th class="spa-col-amount">${frappe.utils.escape_html(
						row.label || String(row.month)
					)}</th>`
			)
			.join("");
		const header_html = `
			<th class="spa-mom-sticky">${first_label}</th>
			${month_headers}
			<th class="spa-col-amount">${__("Total")}</th>
		`;
		const col_count = months.length + 2;
		let body = "";
		let foot = "";

		if (!months.length) {
			body = `<tr><td class="spa-empty" colspan="${col_count}">${__(
				"No sales found for the selected filters."
			)}</td></tr>`;
		} else if (people.length) {
			body = people
				.map((person) => {
					const cells = months
						.map((row) => {
							const actual = this.map_month_value(person.by_month, row.month);
							const target = this.map_month_value(person.target_by_month, row.month);
							const pct = this.cell_pct(actual, target, this.person_month_pace(person));
							return this.heat_amount_cell(actual, pct, currency);
						})
						.join("");
					return `<tr>
						<td class="spa-mom-sticky">${frappe.utils.escape_html(person.sales_person)}</td>
						${cells}
						${this.heat_amount_cell(person.actual, person.achievement, currency)}
					</tr>`;
				})
				.join("");
			const total_cells = months
				.map((row) =>
					this.heat_amount_cell(
						row.actual,
						this.cell_pct(row.actual, row.target, this.dashboard_month_pace()),
						currency
					)
				)
				.join("");
			foot = `<tfoot><tr>
				<td class="spa-mom-sticky">${__("Total")}</td>
				${total_cells}
				${this.heat_amount_cell(this.summary.actual, this.summary.achievement, currency)}
			</tr></tfoot>`;
		} else {
			const change_total = months.reduce((sum, row) => sum + flt(row.change), 0);
			const previous_total = months.reduce((sum, row) => sum + flt(row.previous_actual), 0);
			const change_percent_total =
				previous_total === 0 ? null : (change_total * 100.0) / previous_total;
			const metric_rows = [
				{
					label: __("Sales"),
					cell: (row) => format_short_html(row.actual, currency),
					total: format_short_html(this.summary.actual, currency),
				},
				{
					label: __("Target"),
					cell: (row) => format_short_html(row.target, currency),
					total: format_short_html(this.summary.target, currency),
				},
				{
					label: __("Achievement"),
					cell: (row) =>
						band_pill(this.cell_pct(row.actual, row.target, this.dashboard_month_pace())),
					total: band_pill(
						this.cell_pct(this.summary.actual, this.summary.target, 0)
					),
				},
				{
					label: __("Change"),
					cell: (row) => {
						const change = flt(row.change);
						const change_class =
							change > 0 ? "spa-change-up" : change < 0 ? "spa-change-down" : "";
						return `<span class="${change_class}">${format_short_html(change, currency)}</span>`;
					},
					total: format_short_html(change_total, currency),
				},
				{
					label: __("Change %"),
					cell: (row) => format_percent(row.change_percent),
					total: format_percent(change_percent_total),
				},
			];
			body = metric_rows
				.map((metric) => {
					const cells = months
						.map((row) => `<td class="spa-col-amount">${metric.cell(row)}</td>`)
						.join("");
					return `<tr>
						<td class="spa-mom-sticky">${metric.label}</td>
						${cells}
						<td class="spa-col-amount">${metric.total}</td>
					</tr>`;
				})
				.join("");
		}

		this.$root.find(".spa-mom-section").html(`
			${this.achievement_legend()}
			<div class="spa-dash-block spa-mom-card">
				<div class="spa-dash-heading">${frappe.utils.escape_html(title)}</div>
				<div class="spa-table-wrap">
					<table class="spa-table table spa-mom-table">
						<thead>
							<tr>${header_html}</tr>
						</thead>
						<tbody>${body}</tbody>
						${foot}
					</table>
				</div>
			</div>
		`);
	}

	same_customers(left, right) {
		const a = (left || []).map(String);
		const b = (right || []).map(String);
		if (a.length !== b.length) return false;
		return a.every((value, index) => value === b[index]);
	}

	customer_matches_selection(row) {
		const selected = this.state.customers || [];
		if (!selected.length || !row) return true;
		if (!row.customer && !row.customer_name) return true;
		const ids = new Set(selected.map(String));
		const labels = new Set(
			selected.map((id) => String((this.state.customer_labels || {})[id] || id))
		);
		const id = String(row.customer || "");
		const name = String(row.customer_name || "");
		return ids.has(id) || ids.has(name) || labels.has(id) || labels.has(name);
	}

	rows_for_selected_customer(rows) {
		const selected = this.state.customers || [];
		if (!selected.length) return { rows: rows || [], dropped: false };
		let saw_customer = false;
		const kept = (rows || []).filter((row) => {
			if (row.customer || row.customer_name) saw_customer = true;
			return this.customer_matches_selection(row);
		});
		return { rows: kept, dropped: saw_customer && kept.length !== (rows || []).length };
	}

	dashboard_for_selected_customer(dashboard) {
		if (!dashboard || !(this.state.customers || []).length) return dashboard;
		const next = { ...dashboard };
		["customers", "detail"].forEach((key) => {
			if (Array.isArray(next[key])) {
				next[key] = next[key].filter((row) => this.customer_matches_selection(row));
			}
		});
		if (next.focus && typeof next.focus === "object") {
			const focus = { ...next.focus };
			["protect", "win_back", "dropping", "cross_sell"].forEach((key) => {
				if (Array.isArray(focus[key])) {
					focus[key] = focus[key].filter((row) => this.customer_matches_selection(row));
				}
			});
			if (focus.concentration && !this.customer_matches_selection(focus.concentration)) {
				focus.concentration = null;
			}
			next.focus = focus;
		}
		return next;
	}

	render_table() {
		const currency = this.data.currency || this.options.currency || "";
		const view = this.rows_for_selected_customer(this.data.rows || []);
		const rows = view.rows;
		let count = cint(this.data.customer_count);
		if (view.dropped) {
			count = rows.length;
			const amount = rows.reduce((sum, row) => sum + flt(row.amount), 0);
			this.data = { ...this.data, grand_total: amount, customer_count: count };
			this.summary = { ...this.summary, actual: amount };
		}
		this.$root.find(".spa-analysis-title").text(this.group_title());
		this.$root.find(".spa-count").text(this.group_count_text(count));
		this.render_customer_filter();
		this.render_totals(currency);
		const start = (cint(this.data.page) - 1) * cint(this.data.page_size || this.page_size);
		const money = this.money_columns(currency);
		const headers = this.table_identity_headers().concat(money.map((column) => column.label));
		const header_html = headers
			.map((label, idx) => {
				const amount_class = idx >= headers.length - money.length ? ' class="spa-col-amount"' : "";
				return `<th${amount_class}>${label}</th>`;
			})
			.join("");

		const body = rows.length
			? rows
			.map((row, idx) => {
				const cells = this.table_identity_cells(row)
					.map((cell) => `<td>${cell}</td>`)
					.join("");
				const amounts = money
					.map((column) => {
						const value = flt(row[column.key]);
						const html =
							column.key === "payment_pending" || column.key === "delivery_pending"
								? format_pending_amount(value, currency)
								: format_signed_amount(value, currency);
						return `<td class="spa-col-amount">${html}</td>`;
					})
					.join("");
				const customer_id = row.customer || "";
				const document_id = row.invoice || row.name || "";
				const clickable_customer = this.state.group_by === "Customer" && customer_id;
				const clickable_document =
					this.state.group_by === "Invoice" &&
					(this.state.customers || []).length > 0 &&
					document_id;
				const item_group_id = row.item_group || "";
				const clickable_item_group =
					this.state.group_by === "Item Group" &&
					(this.state.documents || []).length > 0 &&
					item_group_id;
				const order_title =
					this.state.doctype === "Sales Order"
						? __("Show item groups for this order")
						: __("Show item groups for this invoice");
				const attrs = clickable_customer
					? ` class="spa-row-clickable" tabindex="0" data-customer="${frappe.utils.escape_html(
							customer_id
					  )}" data-customer-name="${frappe.utils.escape_html(
							row.customer_name || customer_id
					  )}" title="${__("Show invoices for this customer")}"`
					: clickable_document
						? ` class="spa-row-clickable" tabindex="0" data-document="${frappe.utils.escape_html(
								document_id
						  )}" title="${order_title}"`
						: clickable_item_group
							? ` class="spa-row-clickable" tabindex="0" data-item-group-row="${frappe.utils.escape_html(
									item_group_id
							  )}" title="${__("Show items in this item group")}"`
							: "";
				return `<tr${attrs}>
					<td class="spa-col-num">${start + idx + 1}</td>
					${cells}
					${amounts}
				</tr>`;
			})
			.join("")
			: `<tr><td class="spa-empty" colspan="${headers.length + 1}">${__(
					"No sales found for the selected filters."
				)}</td></tr>`;

		this.$root.find(".spa-table-body").html(`
			<div class="spa-table-wrap">
				<table class="spa-table table">
					<thead>
						<tr>
							<th class="spa-col-num">#</th>
							${header_html}
						</tr>
					</thead>
					<tbody>${body}</tbody>
				</table>
			</div>
		`);
		this.render_pagination();
	}

	render_pagination() {
		const total_pages = Math.max(1, cint(this.data.total_pages) || 1);
		const current = cint(this.data.page) || 1;
		if (total_pages <= 1) {
			this.$root.find(".spa-pagination").html("");
			return;
		}

		let html = `<button type="button" class="spa-page-btn" data-page="${
			current - 1
		}" ${current <= 1 ? "disabled" : ""}>&lsaquo;</button>`;
		for (let p = 1; p <= total_pages; p++) {
			if (total_pages > 7 && Math.abs(p - current) > 2 && p !== 1 && p !== total_pages) {
				if (p === 2 || p === total_pages - 1) {
					html += `<span>…</span>`;
				}
				continue;
			}
			html += `<button type="button" class="spa-page-btn ${
				p === current ? "is-active" : ""
			}" data-page="${p}">${p}</button>`;
		}
		html += `<button type="button" class="spa-page-btn" data-page="${
			current + 1
		}" ${current >= total_pages ? "disabled" : ""}>&rsaquo;</button>`;
		this.$root.find(".spa-pagination").html(html);
	}

	async clear_filters() {
		this.filter_generation = (this.filter_generation || 0) + 1;
		this.state = {
			...this.state,
			doctype: "Sales Invoice",
			status: "All",
			delivery_status: "All",
			group_by: "Customer",
			sales_persons: [],
			year: String(new Date().getFullYear()),
			half: "All",
			quarter: "All",
			months: [],
			weeks: [],
			item_groups: [],
			customers: [],
			customer_labels: {},
			documents: [],
			page: 1,
			expand_sales_persons: false,
			expand_weeks: false,
			expand_item_groups: false,
			item_group_search: "",
			dashboard_month: new Date().getMonth() + 1,
		};
		this._restore_group_by = null;
		this._drilled_item_group = null;
		this._restore_item_groups = null;
		this.save_head_filters();
		const loaded = await this.load_filter_options();
		if (loaded !== false) this.refresh();
	}

	export_csv() {
		// Server Excel download. downloadify(data, roles, title) names the file
		// "{title}.csv"; passing the result rows as title made Excel refuse to
		// open a path built from every customer and amount.
		open_url_post("/api/method/sales_person_analysis.api.analysis.export_customer_wise_sales", {
			filters: JSON.stringify(this.get_filters({ export: 1, page: 1 })),
		});
	}
}

function server_message(err, fallback) {
	if (!err) return fallback;
	if (typeof err === "string" && err.trim()) return err;
	if (err.message && String(err.message).trim()) return String(err.message);
	return fallback;
}

const BAND_FILL = {
	"spa-band-green": "#1f8a5b",
	"spa-band-amber": "#c98a12",
	"spa-band-red": "#c4413a",
};

const BAND_BG = {
	"spa-band-green": "#e3f4ec",
	"spa-band-amber": "#fbf1dc",
	"spa-band-red": "#f9e4e2",
};

const BAND_TEXT = {
	"spa-band-green": "#1f8a5b",
	"spa-band-amber": "#9a6a0a",
	"spa-band-red": "#c4413a",
};

function format_percent(value) {
	if (value == null || value === "") return "—";
	return `${flt(value, 2)}%`;
}

function format_short_amount(value, currency) {
	const n = flt(value);
	const abs = Math.abs(n);
	if (abs < 1_000_000) return format_currency(n, currency);
	const scaled = abs / 1_000_000;
	const compact = (n < 0 ? -1 : 1) * Number(scaled.toFixed(2));
	return `${format_currency(compact, currency)}M`;
}

function format_short_html(value, currency) {
	const full = format_currency(flt(value), currency);
	const short = format_short_amount(value, currency);
	const safe_full = frappe.utils.escape_html(full);
	const safe_short = frappe.utils.escape_html(short);
	if (short === full) return safe_short;
	return `<span title="${safe_full}">${safe_short}</span>`;
}

function band_class(value) {
	if (value == null || value === "") return "";
	const pct = flt(value);
	if (pct >= 100) return "spa-band-green";
	if (pct >= 70) return "spa-band-amber";
	return "spa-band-red";
}

function achievement_pct(actual, target, pace) {
	if (flt(target) > 0) return (flt(actual) / flt(target)) * 100;
	if (flt(pace) > 0) return (flt(actual) / flt(pace)) * 100;
	return null;
}

function band_style(tone) {
	if (!tone || !BAND_BG[tone]) return "";
	return ` style="background: ${BAND_BG[tone]}; color: ${BAND_TEXT[tone]}"`;
}

function band_fill(tone, width) {
	const cls = tone ? ` ${tone}` : "";
	const w = Math.min(100, Math.max(0, flt(width)));
	const fill = BAND_FILL[tone] || "#d0d0d0";
	return `<span class="spa-target-bar${cls}" style="width: ${w}%; background: ${fill}"></span>`;
}

function band_pill(value) {
	if (value == null || value === "") return `<span class="spa-pill">—</span>`;
	const tone = band_class(value);
	return `<span class="spa-pill ${tone}"${band_style(tone)}>${format_percent(value)}</span>`;
}

function format_signed_amount(value, currency) {
	const amount = flt(value);
	const html = format_currency(amount, currency);
	if (amount < 0) return `<span class="spa-amount-neg">${html}</span>`;
	return html;
}

function format_pending_amount(value, currency) {
	const amount = flt(value);
	const html = format_currency(amount, currency);
	if (amount > 0) return `<span class="spa-amount-pending">${html}</span>`;
	return html;
}

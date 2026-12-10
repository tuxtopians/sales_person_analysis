// Copyright (c) 2026, Savad Ibrahim and Contributors
// License: MIT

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
			page: 1,
			expand_sales_persons: false,
			expand_weeks: false,
			expand_item_groups: false,
			item_group_search: "",
			tab: "dashboard",
		};

		this.restriction = { restricted: false, read_only: false, scope: "see_all" };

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
						this.schedule_refresh();
					});
				return;
			} else if ($el.hasClass("spa-half-select")) {
				this.state.half = $el.val();
				this.state.quarter = "All";
				this.state.months = [];
				this.refresh_period_options().then(() => {
					this.state.page = 1;
					this.render_filters();
					this.schedule_refresh();
				});
				return;
			} else {
				this.state.quarter = $el.val();
				this.state.months = [];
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
			if (name === "__all__") {
				this.state.item_groups = [];
			} else {
				this.toggle_list(this.state.item_groups, name);
			}
			this.state.page = 1;
			this.render_item_groups();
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

		this.$root.on("click", "[data-summary-all]", () => {
			if (this.restriction && this.restriction.read_only) return;
			this.state.sales_persons = [];
			this.state.page = 1;
			this.render_sales_persons();
			this.schedule_refresh();
		});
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
		this.render_loading();

		try {
			const filters = this.get_filters();
			const [message, summary] = await Promise.all([
				frappe.xcall("sales_person_analysis.api.analysis.get_customer_wise_sales", {
					filters,
				}),
				frappe.xcall("sales_person_analysis.api.summary.get_sales_person_summary", {
					filters,
				}),
			]);
			if (request_id !== this.request_id) return;
			this.data = message;
			this.summary = summary;
			this.options.currency = message.currency || summary.currency || this.options.currency;
			this.render_table();
			this.render_summary();
			this.render_month_on_month();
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
				const invoice_cell = invoice_id
					? `<a href="/app/${route}/${encodeURIComponent(invoice_id)}">${invoice}</a>`
					: invoice;
				const customer_cell = row.customer
					? `<a href="/app/customer/${encodeURIComponent(row.customer)}">${customer_name}</a>`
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
				return [
					group_id
						? `<a href="/app/item-group/${encodeURIComponent(group_id)}">${name}</a>`
						: name,
				];
			}
			default: {
				const customer_name = frappe.utils.escape_html(row.customer_name || row.customer || "");
				return [
					row.customer
						? `<a href="/app/customer/${encodeURIComponent(row.customer)}">${customer_name}</a>`
						: customer_name,
				];
			}
		}
	}

	render_totals(currency) {
		this.$root
			.find(".spa-grand-total")
			.first()
			.find(".spa-amount")
			.text(format_currency(flt(this.data.grand_total), currency));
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
				$total.find(".spa-amount").text(format_currency(flt(value), currency));
			}
		}
	}

	kpi_cards(currency) {
		const actual = format_currency(flt(this.summary.actual), currency);
		const target = format_currency(flt(this.summary.target), currency);
		const achievement = format_percent(this.summary.achievement);
		const documents = cint(this.summary.document_count);
		return `
			<div class="spa-kpi-grid">
				<div class="spa-kpi">
					<div class="spa-kpi-label">${__("Sales incl. VAT")}</div>
					<div class="spa-kpi-value">${actual}</div>
				</div>
				<div class="spa-kpi">
					<div class="spa-kpi-label">${__("Target")}</div>
					<div class="spa-kpi-value">${target}</div>
				</div>
				<div class="spa-kpi">
					<div class="spa-kpi-label">${__("Achievement")}</div>
					<div class="spa-kpi-value">${achievement}</div>
				</div>
				<div class="spa-kpi">
					<div class="spa-kpi-label">${__("Documents")}</div>
					<div class="spa-kpi-value">${documents}</div>
				</div>
			</div>
		`;
	}

	render_summary() {
		const currency = this.summary.currency || this.options.currency || "";
		const selected = this.summary.sales_person;
		const title = selected
			? selected
			: this.state.sales_persons.length
				? __("Selected Sales Persons")
				: __("All Sales Persons");
		const show_all =
			selected && !(this.restriction && this.restriction.read_only)
				? `<button type="button" class="btn btn-default btn-sm" data-summary-all>${__(
						"All Sales Persons"
					)}</button>`
				: "";
		const people = this.summary.people || [];
		const max_actual = Math.max(0, ...people.map((row) => flt(row.actual)));
		const ranking = people
			.map((row) => {
				const width = max_actual ? Math.max(2, (flt(row.actual) / max_actual) * 100) : 0;
				const name = frappe.utils.escape_html(row.sales_person);
				return `<button type="button" class="spa-rank-row" data-summary-person="${name}">
					<span class="spa-rank-name">${name}</span>
					<span class="spa-rank-bar-wrap">
						<span class="spa-rank-bar" style="width: ${width}%"></span>
					</span>
					<span class="spa-rank-amount">${format_currency(flt(row.actual), currency)}</span>
					<span class="spa-rank-target">${format_percent(row.achievement)}</span>
				</button>`;
			})
			.join("");
		const achievement = flt(this.summary.achievement);
		const bar_width = achievement ? Math.min(100, Math.max(0, achievement)) : 0;
		const target_bar = `
			<div class="spa-target-bar-block">
				<div class="spa-target-bar-label">
					<span>${__("Target")}</span>
					<span>${format_currency(flt(this.summary.target), currency)} · ${format_percent(
						this.summary.achievement
					)}</span>
				</div>
				<div class="spa-target-bar-wrap">
					<span class="spa-target-bar" style="width: ${bar_width}%"></span>
				</div>
			</div>
		`;
		const body = selected
			? target_bar
			: ranking
				? `<div class="spa-rank-list">${ranking}</div>`
				: `<div class="spa-empty">${__("No sales found for the selected filters.")}</div>`;

		this.$root.find(".spa-summary-section").html(`
			<div class="spa-summary-header">
				<div class="spa-table-title">
					<span class="spa-summary-title">${frappe.utils.escape_html(title)}</span>
				</div>
				${show_all}
			</div>
			${this.kpi_cards(currency)}
			${body}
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
					const by_month = person.by_month || {};
					const cells = months
						.map((row) => {
							const value = by_month[row.month] ?? by_month[String(row.month)] ?? 0;
							return `<td class="spa-col-amount">${format_currency(flt(value), currency)}</td>`;
						})
						.join("");
					return `<tr>
						<td class="spa-mom-sticky">${frappe.utils.escape_html(person.sales_person)}</td>
						${cells}
						<td class="spa-col-amount">${format_currency(flt(person.actual), currency)}</td>
					</tr>`;
				})
				.join("");
			const total_cells = months
				.map(
					(row) =>
						`<td class="spa-col-amount">${format_currency(flt(row.actual), currency)}</td>`
				)
				.join("");
			foot = `<tfoot><tr>
				<td class="spa-mom-sticky">${__("Total")}</td>
				${total_cells}
				<td class="spa-col-amount">${format_currency(flt(this.summary.actual), currency)}</td>
			</tr></tfoot>`;
		} else {
			const change_total = months.reduce((sum, row) => sum + flt(row.change), 0);
			const previous_total = months.reduce((sum, row) => sum + flt(row.previous_actual), 0);
			const change_percent_total =
				previous_total === 0 ? null : (change_total * 100.0) / previous_total;
			const metric_rows = [
				{
					label: __("Sales"),
					cell: (row) => format_currency(flt(row.actual), currency),
					total: format_currency(flt(this.summary.actual), currency),
				},
				{
					label: __("Target"),
					cell: (row) => format_currency(flt(row.target), currency),
					total: format_currency(flt(this.summary.target), currency),
				},
				{
					label: __("Achievement"),
					cell: (row) => format_percent(row.achievement),
					total: format_percent(this.summary.achievement),
				},
				{
					label: __("Change"),
					cell: (row) => {
						const change = flt(row.change);
						const change_class =
							change > 0 ? "spa-change-up" : change < 0 ? "spa-change-down" : "";
						return `<span class="${change_class}">${format_currency(change, currency)}</span>`;
					},
					total: format_currency(change_total, currency),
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
			<div class="spa-summary-header">
				<div class="spa-table-title">
					<span class="spa-summary-title">${frappe.utils.escape_html(title)}</span>
				</div>
			</div>
			<div class="spa-table-wrap">
				<table class="spa-table table spa-mom-table">
					<thead>
						<tr>${header_html}</tr>
					</thead>
					<tbody>${body}</tbody>
					${foot}
				</table>
			</div>
		`);
	}

	render_table() {
		const currency = this.data.currency || this.options.currency || "";
		const count = cint(this.data.customer_count);
		this.$root.find(".spa-analysis-title").text(this.group_title());
		this.$root.find(".spa-count").text(this.group_count_text(count));
		this.render_totals(currency);

		const rows = this.data.rows || [];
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
					.map(
						(column) =>
							`<td class="spa-col-amount">${format_currency(flt(row[column.key]), currency)}</td>`
					)
					.join("");
				return `<tr>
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
			page: 1,
			expand_sales_persons: false,
			expand_weeks: false,
			expand_item_groups: false,
			item_group_search: "",
		};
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

function format_percent(value) {
	if (value == null || value === "") return "—";
	return `${flt(value, 2)}%`;
}

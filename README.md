# Sales Person Analysis

Desk page **Sales Person Wise Analysis** for interactive Sales Invoice / Sales Order customer-wise sales analysis.

## Setup

```bash
bench --site dev.local install-app sales_person_analysis
bench --site dev.local migrate
bench --site dev.local clear-cache
bench build --app sales_person_analysis
```

Open from the Awesome Bar: `Sales Person Wise Analysis`, or via Selling / Sales workspace.

After pulling this app, run `bench migrate` once. Migrate creates **Sales Person Analysis Settings** and fills it only when it has never been saved (`defaults_applied`). Later edits are left as they are.

## Role access

Who can see sales is the user's role, configured in **Sales Person Analysis Settings** (System Manager). It is not the user's place in the Sales Person tree. The tree is used only to expand a Team role.

| Scope | Default role | What they see |
| --- | --- | --- |
| Own Only | Sales User | The Sales Person linked to their active Employee, and nobody under that node |
| Team | Sales Manager | That Sales Person plus every descendant |
| See All | System Manager | Every Sales Person |

If a user has more than one of these roles, the broadest scope wins: See All, then Team, then Own Only. **Administrator** always sees everything, even when See All is empty. A role that is not in any list can open the page only to be denied. Accounts User and Accounts Manager are on the page and are not in the default lists, so add them (usually to See All) if they should use it.

Link the user on an active Employee (`user_id`) and that Employee on an enabled Sales Person. Own Only and Team with no such link are denied. A user cannot request a Sales Person outside their scope, including by export or by editing the request.

## Returns

Sales Invoice mode includes submitted credit notes (`is_return` = 1, docstatus Submitted). A credit note already stores a negative VAT-inclusive total, so it reduces the customer row, the grand total, item-group amounts, and the Excel export. The stored amounts stay negative so net sales are not subtracted twice. The page, KPI cards, Dashboard, Month on Month, and the Excel sheet show a non-zero return or other negative amount in accounting brackets, matching the other currency columns: `(1,234.56)` or `(AED 1,234.56)`. A zero amount stays `0.00`, without brackets. The week and month are the credit note's own posting date. A customer whose only document in that period is a credit note still appears, with a negative amount. Cancelled credit notes are left out.

**Payment** and **Delivery** sit on the same row as Sales Invoice and Sales Order. Each filter is All, then the settled value, then Pending. All is the default for both.

Sales Order also has an **Invoiced** checkbox, unchecked by default. Unchecked is orders still to bill (Not Billed or Partly Billed). Check it to see invoiced orders: Fully Billed, Closed, or `per_billed` at least 99.999999. Sales Invoice does not show this flag. The year list follows it with the payment and delivery filters.

Payment filters submitted documents by what the customer still owes. Pending is unpaid or only partly paid. Paid is fully settled. A Sales Invoice is pending while `outstanding_amount` is greater than zero. A Sales Order is pending while its total is not covered by payments on linked submitted invoices plus the part of `advance_paid` that has not already been allocated to those invoices. An advance later allocated to an invoice is counted once, with the invoice. Closed orders are Paid, not Pending. A credit note against a linked invoice is ignored when measuring what the order still owes, so a settled invoice plus return does not keep the order Pending. A credit note itself has nothing left to collect, so it is Paid. Drafts and cancelled documents stay out of every mode. The year list follows the selected payment and delivery filters.

Delivery filters the same submitted documents by what is still to ship. Pending means stock is still to deliver. Delivered means nothing is left to deliver.

Clicking **Pending** under Payment adds a **Payment Pending** column: the company-currency amount still to collect. Clicking **Pending** under Delivery adds a **Delivery Pending** column: the VAT-inclusive value of the lines that are still not delivered, added together. A Sales Order line counts while `delivered_qty` is below `qty`, including bundles and non-stock rows. A Sales Invoice line counts when that invoice row is still company stock to ship. A line that is only partly delivered contributes the undelivered share of its own value. If a pending Sales Order's lines already show `delivered_qty` covering `qty`, the column uses the order total times `(100 - per_delivered) / 100` so a pending order does not show zero. The sales amount stays the full document total. All, Paid, and Delivered leave the matching pending column off. Both columns show when both chips are Pending. The footer and the Excel export use the same totals.

A Sales Order is delivered when `status` is Closed, Completed, or To Bill (delivery already finished; Closed stops the remaining quantity), when `delivery_status` is Fully Delivered, Not Applicable, or Closed, when `per_delivered` is at least 99.999999, or when `skip_delivery_note` is set. Partly Delivered and Not Delivered stay Pending unless the order itself is Closed.

A Sales Invoice has no `per_delivered`, `per_billed`, `advance_paid`, `delivery_status`, or `skip_delivery_note` column. Those fields are read only on Sales Order. An invoice is pending when `update_stock` is off, it is not a credit note, and a stock row still has `qty` above `delivered_qty`. ERPNext writes that `delivered_qty` from the Delivery Note item link `si_detail`, so delivery is decided per row rather than by a parent `against_sales_invoice` match. A row from a Delivery Note (`dn_detail` or `delivery_note`) is already delivered, as is a row a submitted Delivery Note item points at (`si_detail`). A row billed from a Sales Order is Delivered once that order or order item has nothing left to ship, even when the invoice row has no `dn_detail` (the usual Sales Order → Delivery Note → Sales Invoice flow). Drop-ship rows are not company delivery work. A service-only invoice is Delivered. An `update_stock` invoice is Delivered, because the stock move happens on submit. A credit note is Delivered.

The sales person is the one on the credit note's Sales Team, and role scope applies to that person. ERPNext's Return button does not copy Sales Team, so the sales person has to be on the credit note or it will not reduce that person's figures.

Sales Order has no credit note. A return does not change the submitted order total, so Sales Order mode stays the order amounts only.

## Team and person summary

The page has three tabs, in order: **Dashboard**, **Analysis**, and **Month on Month**. Dashboard opens first and is the team and person tracker. **Analysis** is the customer / invoice / item table. **Month on Month** is people as rows and calendar months as columns, with a Total column. Sales Person, Year, and Period sit in the page head and apply on every tab. January compares with December of the previous year.

Dashboard, Analysis, and Month on Month use the same achievement colours: green is 100% or more of target, amber is 70–99%, red is below 70%. When a period has no Sales Person target, the same bands use an even monthly pace (year sales ÷ 12) so the colours still show. Analysis shows Target / Achieved / Achievement % cards. Negative totals stay in the normal text colour and use accounting brackets. Month on Month colours each person-month cell by actual vs that month’s target, or vs pace when the target is missing.

Dashboard and Month on Month amounts of 1,000,000 or more show in millions (M) with two decimal places. Hover a value to see the full amount. The Analysis table keeps full currency values. A person tracker adds a customer → brand → item group qty table. Click a leaderboard or heatmap row to open that person’s tracker. The page-head Sales Person filter returns to the team view.

Targets are **Sales Person → Target Detail** for fiscal years that overlap the selected calendar months. A Monthly Distribution on the target row splits the annual amount across those months; otherwise each in-range month is one twelfth. An item-group chip uses matching target rows, or the overall (blank item group) target when none match.

Team actuals still count each document once. A person row is the same amount as clicking that person’s chip.

## Weeks

Week filters are Sunday-Saturday calendar weeks inside the month (not fixed blocks of days 1-7, 8-14, ...). Week 1 contains the 1st and ends on Saturday. A month can span six weeks, so weeks 1-6 are available. With one month selected, a chip shows that week's dates, for example `Week 1 (1-3 Oct)` in October 2026. The week start is `WEEK_START_DAYOFWEEK` in `sales_person_analysis/constants.py` (MariaDB `DAYOFWEEK`: 1 = Sunday). Set it to 2 for Monday-start weeks.

## License

MIT

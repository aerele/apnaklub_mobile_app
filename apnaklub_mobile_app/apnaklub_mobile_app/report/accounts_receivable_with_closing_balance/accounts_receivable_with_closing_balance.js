// Copyright (c) 2026, Nirali Satapara and contributors
// For license information, please see license.txt

{% include "erpnext/accounts/report/accounts_receivable/accounts_receivable.js" %}

// Same filters, formatter and buttons as the core report, except the Accounts Receivable Summary button.
// Each filter is copied one level deep, so the dimension filters that core adds later to its own list do not
// leak in and are added again below for this report. Arrays inside a filter (the Party Type options, which
// core fills after loading) must stay the same reference, so they are not deep copied.
frappe.query_reports["Accounts Receivable with Closing Balance"] = Object.assign(
	{},
	frappe.query_reports["Accounts Receivable"],
	{
		filters: frappe.query_reports["Accounts Receivable"].filters.map((filter) => Object.assign({}, filter)),
		onload: function () {},
	}
);

// which closings the report may start from: Monthly uses the nearest closing, Yearly only fiscal year ends
frappe.query_reports["Accounts Receivable with Closing Balance"].filters.splice(1, 0, {
	fieldname: "closing_balance",
	label: __("Closing Balance"),
	fieldtype: "Select",
	options: ["Monthly", "Yearly"],
	default: "Monthly",
});

erpnext.utils.add_dimensions("Accounts Receivable with Closing Balance", 10);

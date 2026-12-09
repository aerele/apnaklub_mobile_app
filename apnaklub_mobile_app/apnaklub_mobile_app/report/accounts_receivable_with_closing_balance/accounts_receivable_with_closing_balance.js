// Copyright (c) 2026, Nirali Satapara and contributors
// For license information, please see license.txt

{% include "erpnext/accounts/report/accounts_receivable/accounts_receivable.js" %}

// Same filters, formatter and buttons as the core report. The filters are deep copied so the dimension
// filters added later to the core report do not leak in, and added again below for this report.
frappe.query_reports["Accounts Receivable with Closing Balance"] = Object.assign(
	{},
	frappe.query_reports["Accounts Receivable"],
	{ filters: $.extend(true, [], frappe.query_reports["Accounts Receivable"].filters) }
);

erpnext.utils.add_dimensions("Accounts Receivable with Closing Balance", 9);

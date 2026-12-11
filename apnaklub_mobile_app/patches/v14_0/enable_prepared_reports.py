"""Run the slow reports in the background as prepared reports.

A migrate keeps the site's own value of a report's Prepared Report, so the report JSON alone only sets it on a
new site.
"""

import frappe

REPORTS = ("Accounts Receivable with Closing Balance", "Sales Order Reservation Status")


def execute():
	for report in REPORTS:
		if frappe.db.exists("Report", report):
			frappe.db.set_value("Report", report, "prepared_report", 1)

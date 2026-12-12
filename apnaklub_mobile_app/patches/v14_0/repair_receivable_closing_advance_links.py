"""Repair the closings that hold a payment as open after it was linked to an invoice of a later month.

The repair is queued, not run here: it rebuilds vouchers of every closing for the customers it concerns.
"""

import frappe

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	VOUCHER,
	enqueue_advance_link_repair,
)


def execute():
	if frappe.db.exists(VOUCHER, {"docstatus": 1, "status": "Completed"}):
		enqueue_advance_link_repair()

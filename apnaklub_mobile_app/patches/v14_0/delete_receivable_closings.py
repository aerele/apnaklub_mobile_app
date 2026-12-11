"""Delete every Receivable Closing Voucher with its customers and balances, so each year is closed again.

Closings made under an older rule must not be used. Create the closings again from Receivable Closing Voucher.
"""

import frappe

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	VOUCHER,
)


def execute():
	delete_old_closings()


def delete_old_closings():
	"""Remove every closing and its rows. Nothing links to them, so they are deleted directly."""
	for doctype in ("Receivable Closing Balance", "Receivable Closing Customer", VOUCHER):
		frappe.db.delete(doctype)
	print(f"deleted the old {VOUCHER} records")

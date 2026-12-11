"""Replace the per-customer closings with voucher level ones.

The old closings are deleted with their rows and child table, and the old indexes are dropped, including the
unique key that allowed one row per customer and account. No closing is made here: they are made in the background once
Use Receivable Closing in AR Report is ticked in Apnaklub Settings.
"""

import frappe

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	VOUCHER,
)

BALANCE = "Receivable Closing Balance"
OLD_CHILD = "Receivable Closing Customer"
OLD_INDEXES = ("unique_receivable_closing_voucher_party_type_party_account", "company_closing_date_index")


def execute():
	# each index slows every row written; the rows are read by closing and customer only
	for index in OLD_INDEXES:
		if frappe.db.has_index(f"tab{BALANCE}", index):
			frappe.db.sql_ddl(f"alter table `tab{BALANCE}` drop index `{index}`")
	for doctype in (BALANCE, "Receivable Closing Batch", VOUCHER):
		frappe.db.delete(doctype)
	if frappe.db.table_exists(OLD_CHILD):
		frappe.db.delete(OLD_CHILD)
	frappe.delete_doc("DocType", OLD_CHILD, force=True, ignore_missing=True)


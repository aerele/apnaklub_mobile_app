"""Close the receivables of every fiscal year that already has a submitted Period Closing Voucher.

The closings made before this patch are deleted first, so every year is closed again by the same rules.

Each closing runs here, one after the other and with no background job, because the ledger can be huge and a
queue would start them all at once.
"""

import frappe
from frappe.utils import getdate, nowdate, strip_html

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	VOUCHER,
	ClosingJob,
)

SAVEPOINT = "receivable_closing_patch"
FAILED_TITLE = "Receivable Closing Not Created"


def execute():
	delete_old_closings()
	for period_closing in get_period_closings():
		result = close_year(period_closing)
		print(f"{period_closing.name} ({period_closing.fiscal_year}): {result}")


def delete_old_closings():
	"""Remove every closing and its rows. Nothing links to them, so they are deleted directly."""
	for doctype in ("Receivable Closing Balance", "Receivable Closing Customer", VOUCHER):
		frappe.db.delete(doctype)
	print(f"deleted the old {VOUCHER} records")


def get_period_closings():
	return frappe.get_all(
		"Period Closing Voucher",
		filters={"docstatus": 1},
		fields=["name", "company", "fiscal_year"],
		order_by="posting_date asc, creation asc",
	)


def close_year(period_closing):
	"""Create and run the closing of the year, and say what happened."""
	if frappe.db.exists(
		VOUCHER,
		{"company": period_closing.company, "fiscal_year": period_closing.fiscal_year, "docstatus": ("<", 2)},
	):
		return "skipped, the year already has a Receivable Closing Voucher"
	year_end = frappe.db.get_value("Fiscal Year", period_closing.fiscal_year, "year_end_date")
	if not year_end or getdate(year_end) >= getdate(nowdate()):
		return "skipped, the fiscal year has not ended"
	try:
		name = submit_closing(period_closing)
	except Exception as error:
		return fail_creation(period_closing, error)
	ClosingJob(name).run()
	return f"{name} {frappe.db.get_value(VOUCHER, name, 'status')}"


def submit_closing(period_closing):
	frappe.db.savepoint(SAVEPOINT)
	try:
		closing = frappe.get_doc(
			{
				"doctype": VOUCHER,
				"company": period_closing.company,
				"fiscal_year": period_closing.fiscal_year,
				# no payments_up_to: the job sets it when it starts, so payments made up to then are in the closing
			}
		)
		closing.flags.ignore_permissions = True
		closing.flags.skip_enqueue = True
		closing.insert()
		closing.submit()
	except Exception:
		frappe.db.rollback(save_point=SAVEPOINT)
		raise
	return closing.name


def fail_creation(period_closing, error):
	"""Log the failure and move on, so one year cannot stop the others."""
	frappe.log_error(
		title=FAILED_TITLE,
		message=f"Period Closing Voucher: {period_closing.name}\n\n{frappe.get_traceback()}",
		reference_doctype="Period Closing Voucher",
		reference_name=period_closing.name,
	)
	frappe.clear_messages()
	return f"not created, {strip_html(str(error))} Create the Receivable Closing Voucher manually."

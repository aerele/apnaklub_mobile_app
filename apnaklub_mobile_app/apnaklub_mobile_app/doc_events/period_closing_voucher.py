import frappe
from frappe import _

VOUCHER = "Receivable Closing Voucher"
SAVEPOINT = "receivable_closing_on_period_closing"
FAILED_TITLE = "Receivable Closing Not Created"


def on_submit(doc, method=None):
	"""Close the year's receivables with the Period Closing Voucher. A failure never blocks the submit."""
	if frappe.db.exists(
		VOUCHER, {"company": doc.company, "fiscal_year": doc.fiscal_year, "docstatus": ("<", 2)}
	):
		return
	# marks how far to undo on a failure: the closing's own error and job must not outlive it
	messages = len(frappe.local.message_log)
	queued_jobs = len(frappe.flags.enqueue_after_commit or [])
	frappe.db.savepoint(SAVEPOINT)
	try:
		create_and_submit_closing(doc)
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
		# the database already undid the whole transaction, the voucher too: the submit must fail and be retried
		raise
	except Exception as error:
		# a half-made closing (saved but not submitted) must not stay behind
		frappe.db.rollback(save_point=SAVEPOINT)
		del frappe.local.message_log[messages:]
		if frappe.flags.enqueue_after_commit:
			del frappe.flags.enqueue_after_commit[queued_jobs:]
		report_failure(doc, error)


def create_and_submit_closing(doc):
	closing = frappe.get_doc({"doctype": VOUCHER, "company": doc.company, "fiscal_year": doc.fiscal_year})
	# the closing follows the submit of the voucher, whatever the user may do with closings
	closing.flags.ignore_permissions = True
	closing.insert()
	closing.submit()


def report_failure(doc, error):
	frappe.log_error(
		title=FAILED_TITLE,
		message=f"Period Closing Voucher: {doc.name}\n\n{frappe.get_traceback()}",
		reference_doctype=doc.doctype,
		reference_name=doc.name,
	)
	reason = (
		str(error)
		if isinstance(error, frappe.ValidationError)
		else _("An unexpected error occurred, see the Error Log.")
	)
	frappe.msgprint(
		_(
			"{0} was submitted, but the Receivable Closing Voucher for fiscal year {1} was not created. {2} Create the Receivable Closing Voucher manually."
		).format(frappe.bold(doc.name), frappe.bold(doc.fiscal_year), reason),
		title=_(FAILED_TITLE),
		indicator="orange",
	)

# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

from contextlib import suppress

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.dynamic_links import invalidate_distinct_link_doctypes
from frappe.utils import create_batch, getdate, nowdate
from frappe.utils.background_jobs import is_job_enqueued
from rq.timeouts import JobTimeoutException

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_balance.receivable_closing_balance import (
	PARTY_TYPE,
	get_closing_entries,
	get_err_journals,
	get_receivable_accounts,
	get_return_map,
	make_closing_entries,
)

VOUCHER = "Receivable Closing Voucher"
CUSTOMER = "Receivable Closing Customer"
RUNNING_STATUSES = ("Queued", "In Progress")
SAVEPOINT = "receivable_closing_customer"
COMMIT_EVERY = 50  # customers saved together, a crash loses at most this many
RETURNS_BATCH = 500  # customers whose returns are read in one query
CUSTOMER_FAILED_TITLE = "Receivable Closing Customer Failed"
JOB_FAILED_TITLE = "Receivable Closing Job Failed"
JOB = "apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher.process_closing"


class ReceivableClosingVoucher(Document):
	def validate(self):
		self.validate_fiscal_year()
		self.validate_one_closing_per_year()
		if self.docstatus == 0:
			self.reset_progress()

	def before_submit(self):
		self.reset_progress()
		self.validate_no_unfinished_closing()

	def reset_progress(self):
		"""The job owns the status and the customer list, whatever the client sent."""
		self.status = "Draft"
		self.customers = []

	def on_submit(self):
		self.db_set("status", "Queued")
		enqueue_closing(self.name)

	def before_cancel(self):
		self.validate_job_is_not_running()

	def on_cancel(self):
		frappe.db.delete("Receivable Closing Balance", {"receivable_closing_voucher": self.name})
		self.db_set("status", "Canceled")

	def validate_fiscal_year(self):
		if not self.fiscal_year:
			return  # the mandatory check reports it
		year_end, companies = get_fiscal_year_details(self.fiscal_year)
		if not year_end:
			frappe.throw(
				_(
					"Fiscal Year {0} was not found. Choose an existing fiscal year, or create it first."
				).format(frappe.bold(self.fiscal_year)),
				title=_("Fiscal Year Not Found"),
			)
		if companies and self.company not in companies:
			frappe.throw(
				_(
					"Fiscal Year {0} does not belong to company {1}. Choose a fiscal year of this company."
				).format(frappe.bold(self.fiscal_year), frappe.bold(self.company)),
				title=_("Invalid Fiscal Year"),
			)
		if getdate(year_end) >= getdate(nowdate()):
			frappe.throw(
				_(
					"Fiscal Year {0} has not ended yet. It ends on {1}. Close it after that date or choose an earlier fiscal year."
				).format(frappe.bold(self.fiscal_year), frappe.bold(frappe.format(year_end, "Date"))),
				title=_("Fiscal Year Not Ended"),
			)
		self.closing_date = year_end

	def validate_one_closing_per_year(self):
		existing = frappe.db.exists(
			VOUCHER,
			{
				"company": self.company,
				"fiscal_year": self.fiscal_year,
				"docstatus": ("<", 2),
				"name": ("!=", self.name),
			},
		)
		if existing:
			frappe.throw(
				_("{0} already closes fiscal year {1} for {2}. Cancel it before making another.").format(
					frappe.get_desk_link(VOUCHER, existing),
					frappe.bold(self.fiscal_year),
					frappe.bold(self.company),
				),
				title=_("Duplicate Closing"),
			)

	def validate_no_unfinished_closing(self):
		"""Only one closing per company may be unfinished at a time."""
		unfinished = [row for row in lock_submitted_closings(self.company) if row.name != self.name]
		unfinished = [row for row in unfinished if row.status in ("Queued", "In Progress", "Failed")]
		if not unfinished:
			return
		blocking = frappe.bold(unfinished[0].name)
		if unfinished[0].status == "Failed":
			message = _("Closing {0} has Failed. Retry it or cancel it first.").format(blocking)
		else:
			message = _("Closing {0} is still {1}. Wait for it to finish or cancel it first.").format(
				blocking, frappe.bold(unfinished[0].status)
			)
		frappe.throw(message, title=_("Closing Not Finished"))

	def validate_job_is_not_running(self):
		if is_job_running(self.name):
			frappe.throw(
				_("The closing job of {0} is still running. Wait for it to finish, then cancel.").format(
					frappe.bold(self.name)
				),
				title=_("Cannot Cancel Closing"),
			)


def lock_submitted_closings(company):
	"""Read the company's submitted closings with a lock, so two submits at once cannot both pass.

	The scan has no index to narrow it, so it also locks the gaps: a second submit waits here until the
	first commits, then sees its closing.
	"""
	voucher = frappe.qb.DocType(VOUCHER)
	return (
		frappe.qb.from_(voucher)
		.select(voucher.name, voucher.status)
		.where((voucher.company == company) & (voucher.docstatus == 1))
		.for_update()
		.run(as_dict=True)
	)


@frappe.whitelist(methods=["GET", "POST"])
def is_job_running(name: str) -> bool:
	"""Whether the closing is marked as running and its background job is still queued or started."""
	validate_name(name)
	frappe.has_permission(VOUCHER, "read", name, throw=True)
	status = frappe.db.get_value(VOUCHER, name, "status")
	return status in RUNNING_STATUSES and bool(is_job_enqueued(name))


@frappe.whitelist(methods=["POST"])
def retry(name: str) -> str:
	"""Queue the closing again when it failed or is stuck with no job running. Returns the new status."""
	validate_name(name)
	voucher = frappe.get_doc(VOUCHER, name)
	voucher.check_permission("submit")
	# the locking read sees the latest committed row, a plain read or reload may not
	current = frappe.db.get_value(VOUCHER, name, ["status", "docstatus"], for_update=True, as_dict=True)
	stuck = current.status in RUNNING_STATUSES and not is_job_enqueued(name)
	if not (current.docstatus == 1 and (current.status == "Failed" or stuck)):
		frappe.throw(
			_(
				"{0} cannot be retried because it is {1}. Only a failed closing or one stuck with no job running can be retried."
			).format(frappe.bold(name), frappe.bold(current.status)),
			title=_("Cannot Retry Closing"),
		)
	frappe.db.set_value(VOUCHER, name, "status", "Queued")
	voucher.add_comment(
		"Comment", _("Retry queued by {0}. The closing was {1}.").format(frappe.session.user, current.status)
	)
	enqueue_closing(name)
	return "Queued"


def validate_name(name):
	if not isinstance(name, str):
		frappe.throw(
			_("The voucher name must be text. Pass the name of a Receivable Closing Voucher."),
			title=_("Invalid Voucher Name"),
		)


def enqueue_closing(name):
	frappe.enqueue(JOB, queue="long", timeout=14400, job_id=name, enqueue_after_commit=True, name=name)


def get_fiscal_year_details(fiscal_year):
	year_end = frappe.db.get_value("Fiscal Year", fiscal_year, "year_end_date")
	companies = frappe.get_all("Fiscal Year Company", filters={"parent": fiscal_year}, pluck="company")
	return year_end, companies


def process_closing(name):
	"""Background job: close every customer of the voucher, one at a time."""
	ClosingJob(name).run()


class ClosingJob:
	def __init__(self, name):
		self.name = name
		self.started = False
		self.doc = None
		self.accounts = []
		self.err_journals = set()
		self.completed = []
		self.failed = []

	def run(self):
		try:
			if not self.start():
				return
			self.add_customers()
			self.close_customers()
			self.finish()
		except Exception:
			self.handle_job_failure()

	def handle_job_failure(self):
		with suppress(Exception):  # the connection may be gone, the error must still be logged
			frappe.db.rollback()
		self.log_error(JOB_FAILED_TITLE)
		self.fail_if_running()

	def fail_if_running(self):
		"""Mark the voucher Failed, but only if this job started it and it is still In Progress.

		A job that refused or broke before starting (for example a duplicate) must not fail a live job
		that owns the status.
		"""
		if (
			self.started
			and frappe.db.get_value(VOUCHER, self.name, "status", for_update=True) == "In Progress"
		):
			self.set_status("Failed")
		# the Failed status must survive the rollback of the failed job
		frappe.db.commit()  # nosemgrep

	def start(self):
		"""Lock the voucher and mark it In Progress. Returns False when there is nothing to run.

		Only a Queued voucher starts: one already In Progress belongs to a live job, or is stuck and must
		be queued again by Retry first.
		"""
		current = frappe.db.get_value(
			VOUCHER, self.name, ["status", "docstatus"], for_update=True, as_dict=True
		)
		if not current or current.docstatus != 1 or current.status != "Queued":
			frappe.db.rollback()
			return False
		self.doc = frappe.get_doc(VOUCHER, self.name)
		self.accounts = get_receivable_accounts(self.doc.company)
		self.doc.db_set("status", "In Progress")
		# other workers must see the In Progress lock before customers are closed
		frappe.db.commit()  # nosemgrep
		self.started = True
		return True

	def add_customers(self):
		"""On the first run, list the customers to close: those with any ledger entry up to the closing date."""
		if frappe.db.exists(CUSTOMER, {"parent": self.name}):
			return
		parties = sorted(self.get_parties())
		for idx, party in enumerate(parties, start=1):
			frappe.get_doc(
				{
					"doctype": CUSTOMER,
					"name": frappe.generate_hash(length=10),
					"parent": self.name,
					"parenttype": VOUCHER,
					"parentfield": "customers",
					"idx": idx,
					"party_type": PARTY_TYPE,
					"party": party,
					"status": "Pending",
				}
			).db_insert()
		# db_insert skips the link check that tells the framework a new party type is in use
		invalidate_distinct_link_doctypes(CUSTOMER, "party_type", PARTY_TYPE)
		# the customer rows must be saved before each customer is closed and committed
		frappe.db.commit()  # nosemgrep

	def get_parties(self):
		ple = frappe.qb.DocType("Payment Ledger Entry")
		query = (
			frappe.qb.from_(ple)
			.select(ple.party)
			.distinct()
			.where(ple.delinked == 0)
			.where(ple.company == self.doc.company)
			.where(ple.party_type == PARTY_TYPE)
			.where(ple.account_type == "Receivable")
			.where(ple.posting_date <= self.doc.closing_date)
		)
		return set(query.run(pluck=True))

	def get_open_customers(self):
		return frappe.get_all(
			CUSTOMER,
			filters={"parent": self.name, "status": ("in", ("Pending", "Failed"))},
			fields=["name", "party"],
			order_by="idx",
		)

	def close_customers(self):
		"""Close the open customers, saving every COMMIT_EVERY of them together."""
		self.err_journals = get_err_journals(self.doc.company, self.doc.closing_date)
		for batch in create_batch(self.get_open_customers(), RETURNS_BATCH):
			returns = get_return_map(self.doc.company, [row.party for row in batch])
			for row in batch:
				self.close_customer(row, returns.get(row.party, {}))
				if len(self.completed) + len(self.failed) >= COMMIT_EVERY:
					self.save_group()
		self.save_group()

	def close_customer(self, row, return_entries):
		"""Write one customer's balances, all or nothing. Its status is saved with its group."""
		frappe.db.savepoint(SAVEPOINT)
		try:
			entries = get_closing_entries(
				self.doc.company,
				row.party,
				self.doc.closing_date,
				self.accounts,
				return_entries,
				self.err_journals,
			)
			make_closing_entries(entries, self.name, self.doc.company, self.doc.closing_date)
			self.completed.append(row.name)
		except JobTimeoutException:
			raise  # the worker is stopping this job, so the whole job fails instead of one customer
		except Exception:
			self.undo_customer()
			self.failed.append(row.name)
			self.log_error(CUSTOMER_FAILED_TITLE, row.party)

	def undo_customer(self):
		"""Undo the failed customer's writes. If the savepoint is gone, roll the whole transaction back.

		That also undoes the unsaved customers before it, which stay Pending for a retry.
		"""
		try:
			frappe.db.rollback(save_point=SAVEPOINT)
		except Exception:
			frappe.db.rollback()
			self.completed = []
			self.failed = []

	def save_group(self):
		"""Save the group's rows and statuses together, so a customer is Completed only once its rows are."""
		if self.completed:
			# the rows skip link checks, which would tell the framework this party type is in use: clear its
			# cache right before they are saved, so a read in between cannot keep it stale
			invalidate_distinct_link_doctypes("Receivable Closing Balance", "party_type", PARTY_TYPE)
		for status, names in (("Completed", self.completed), ("Failed", self.failed)):
			self.set_customer_statuses(names, status)
		self.completed = []
		self.failed = []
		# the group is saved on its own, so one failing customer does not undo the others
		frappe.db.commit()  # nosemgrep

	@staticmethod
	def set_customer_statuses(row_names, status):
		if row_names:
			customer = frappe.qb.DocType(CUSTOMER)
			frappe.qb.update(customer).set(customer.status, status).where(customer.name.isin(row_names)).run()

	def finish(self):
		"""Mark the voucher Completed when every customer is, else Failed."""
		if frappe.db.get_value(VOUCHER, self.name, "status", for_update=True) != "In Progress":
			frappe.db.rollback()
			return
		not_done = frappe.db.exists(CUSTOMER, {"parent": self.name, "status": ("!=", "Completed")})
		self.set_status("Failed" if not_done else "Completed")
		# the final status is the job's last write and must be saved
		frappe.db.commit()  # nosemgrep

	def set_status(self, status):
		frappe.db.set_value(VOUCHER, self.name, "status", status)

	def log_error(self, title, party=None):
		context = f"{VOUCHER}: {self.name}\n"
		if party:
			context += f"Customer: {party}\n"
		frappe.log_error(
			title=title,
			message=f"{context}\n{frappe.get_traceback()}",
			reference_doctype=VOUCHER,
			reference_name=self.name,
		)

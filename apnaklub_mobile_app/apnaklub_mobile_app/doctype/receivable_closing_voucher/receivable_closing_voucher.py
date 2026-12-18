# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Store every receivable voucher open on a date, so Accounts Receivable reads only the ledger after it.

A closing is Monthly (a month end) or Yearly (a fiscal year end). Either is built from the latest completed
closing before it plus the ledger after that one (or from the whole ledger when there is none), in background
jobs of BATCH_SIZE customers each, so no single job runs long and a failed batch is retried on its own.

The closings a company needs are made one at a time, oldest first, of the types ticked in Apnaklub Settings: a
Yearly closing for every fiscal year that has ended, with or without a Period Closing Voucher, and a Monthly
closing for every month end (after the last ended fiscal year when Yearly is ticked too, else from the first
month with entries). Each automatic closing makes the next one when it completes. Ticking a type starts them,
then the daily job and each Period Closing Voucher do. Nothing is made while both are unticked.
"""

from contextlib import contextmanager, suppress

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import (
	add_days,
	add_months,
	add_to_date,
	create_batch,
	date_diff,
	get_last_day,
	getdate,
	now_datetime,
	nowdate,
)
from frappe.utils.background_jobs import is_job_enqueued
from rq.timeouts import JobTimeoutException

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_balance.receivable_closing_balance import (
	BALANCE,
	copy_balances,
	insert_balances,
)
from apnaklub_mobile_app.apnaklub_mobile_app.report.accounts_receivable_with_closing_balance.closing_balances import (
	PARTY_TYPE,
	ClosingReceivablePayableReport,
	get_enabled_closing_types,
	get_latest_closing,
)

VOUCHER = "Receivable Closing Voucher"
BATCH = "Receivable Closing Batch"
RUNNING_STATUSES = ("Queued", "In Progress")
BATCH_SIZE = 2000
COPY_CHUNK = 5000
DEADLOCK_RETRIES = 3
# an entry saved just before the read may still be uncommitted: it counts as changed after it
LEDGER_MARGIN_MINUTES = 10
JOB_TIMEOUT = 3600
# days after a month end before it is closed
CLOSING_DELAY_DAYS = 3
MODULE = (
	"apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher"
)
BATCH_FAILED_TITLE = "Receivable Closing Batch Failed"
JOB_FAILED_TITLE = "Receivable Closing Job Failed"


class ReceivableClosingVoucher(Document):
	def validate(self):
		self.validate_type_and_date()
		self.validate_closing_date()
		self.validate_one_closing_per_date()
		if self.docstatus == 0:
			self.reset_progress()

	def before_submit(self):
		self.reset_progress()
		self.validate_no_unfinished_closing()

	def reset_progress(self):
		"""The job owns the status, the batches and what the closing was built from, whatever the client sent."""
		self.status = "Draft"
		self.batches = []
		self.previous_closing = None
		self.ledger_as_of = None
		self.auto_created = 1 if self.flags.auto_created else 0

	def on_submit(self):
		self.db_set("status", "Queued")
		if not self.flags.skip_enqueue:
			enqueue_planning(self.name)

	def before_cancel(self):
		building = frappe.db.get_value(
			VOUCHER, {"previous_closing": self.name, "docstatus": 1, "status": ("in", RUNNING_STATUSES)}
		)
		if building:
			frappe.throw(
				_("{0} is being built from {1}. Wait for it to finish, then cancel.").format(
					frappe.bold(building), frappe.bold(self.name)
				),
				title=_("Cannot Cancel Closing"),
			)
		if is_job_running(self.name):
			frappe.throw(
				_("The closing job of {0} is still running. Wait for it to finish, then cancel.").format(
					frappe.bold(self.name)
				),
				title=_("Cannot Cancel Closing"),
			)

	def on_cancel(self):
		frappe.db.delete(BALANCE, {"receivable_closing_voucher": self.name})
		self.db_set("status", "Canceled")

	def validate_type_and_date(self):
		"""A Yearly closing is on its fiscal year end. A Monthly closing is on a month end."""
		if self.closing_type == "Yearly":
			if not self.fiscal_year:
				frappe.throw(
					_("Select the Fiscal Year of the Yearly closing."), title=_("Missing Fiscal Year")
				)
			companies = get_fiscal_year_companies(self.fiscal_year)
			if companies and self.company not in companies:
				frappe.throw(
					_(
						"Fiscal Year {0} does not belong to company {1}. Choose a fiscal year of this company."
					).format(frappe.bold(self.fiscal_year), frappe.bold(self.company)),
					title=_("Invalid Fiscal Year"),
				)
			self.closing_date = frappe.db.get_value("Fiscal Year", self.fiscal_year, "year_end_date")
			return
		self.fiscal_year = None
		if self.closing_date and getdate(self.closing_date) != get_last_day(self.closing_date):
			frappe.throw(
				_("A Monthly closing must be on a month end. Use {0} instead of {1}.").format(
					frappe.bold(frappe.format(get_last_day(self.closing_date), "Date")),
					frappe.bold(frappe.format(self.closing_date, "Date")),
				),
				title=_("Invalid Closing Date"),
			)

	def validate_closing_date(self):
		if self.closing_date and getdate(self.closing_date) >= getdate(nowdate()):
			frappe.throw(
				_(
					"Closing Date {0} must be before today: the ledger of a day can change until it ends."
				).format(frappe.bold(frappe.format(self.closing_date, "Date"))),
				title=_("Invalid Closing Date"),
			)

	def validate_one_closing_per_date(self):
		existing = frappe.db.exists(
			VOUCHER,
			{
				"company": self.company,
				"closing_date": self.closing_date,
				"closing_type": self.closing_type,
				"docstatus": ("<", 2),
				"name": ("!=", self.name),
			},
		)
		if existing:
			frappe.throw(
				_("{0} is already a {1} closing of {2} on {3}. Cancel it before making another.").format(
					frappe.get_desk_link(VOUCHER, existing),
					_(self.closing_type),
					frappe.bold(self.company),
					frappe.bold(frappe.format(self.closing_date, "Date")),
				),
				title=_("Duplicate Closing"),
			)

	def validate_no_unfinished_closing(self):
		"""One closing per company runs at a time, so each can be built from the one before it."""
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


def lock_submitted_closings(company):
	"""Read the company's submitted closings with a lock, so two submits at once cannot both pass."""
	voucher = frappe.qb.DocType(VOUCHER)
	return (
		frappe.qb.from_(voucher)
		.select(voucher.name, voucher.status)
		.where((voucher.company == company) & (voucher.docstatus == 1))
		.for_update()
		.run(as_dict=True)
	)


def get_job_ids(name):
	return [name, *(batch_job_id(name, batch) for batch in get_batches(name))]


def batch_job_id(name, batch):
	return f"{name}::{batch}"


@frappe.whitelist(methods=["GET", "POST"])
def is_job_running(name: str) -> bool:
	"""Whether the closing is marked as running and one of its jobs is still queued or started."""
	validate_name(name)
	frappe.has_permission(VOUCHER, "read", name, throw=True)
	status = frappe.db.get_value(VOUCHER, name, "status")
	return status in RUNNING_STATUSES and any(is_job_enqueued(job_id) for job_id in get_job_ids(name))


@frappe.whitelist(methods=["POST"])
def retry(name: str) -> str:
	"""Queue the unfinished batches again when the closing failed or is stuck with no job. Returns the status."""
	validate_name(name)
	voucher = frappe.get_doc(VOUCHER, name)
	voucher.check_permission("submit")
	# the locking read sees the latest committed row, a plain read or reload may not
	current = frappe.db.get_value(VOUCHER, name, ["status", "docstatus"], for_update=True, as_dict=True)
	stuck = current.status in RUNNING_STATUSES and not any(
		is_job_enqueued(job_id) for job_id in get_job_ids(name)
	)
	if not (current.docstatus == 1 and (current.status == "Failed" or stuck)):
		frappe.throw(
			_(
				"{0} cannot be retried because it is {1}. Only a failed closing or one stuck with no job running can be retried."
			).format(frappe.bold(name), frappe.bold(current.status)),
			title=_("Cannot Retry Closing"),
		)
	voucher.add_comment(
		"Comment", _("Retry queued by {0}. The closing was {1}.").format(frappe.session.user, current.status)
	)
	if not get_batches(name):
		frappe.db.set_value(VOUCHER, name, "status", "Queued")
		enqueue_planning(name)
		return "Queued"
	pending = get_batches(name, statuses=("Pending", "Failed"))
	for batch in pending:
		set_batch(batch, status="Pending")
	frappe.db.set_value(VOUCHER, name, "status", "In Progress")
	for batch in pending:
		enqueue_batch(name, batch)
	if not pending:
		# every batch finished but the closing was not marked: let the last step run again
		frappe.enqueue(f"{MODULE}.finish", queue="long", enqueue_after_commit=True, name=name)
	return "In Progress"


def validate_name(name):
	if not isinstance(name, str):
		frappe.throw(
			_("The voucher name must be text. Pass the name of a Receivable Closing Voucher."),
			title=_("Invalid Voucher Name"),
		)


def enqueue_planning(name):
	frappe.enqueue(
		f"{MODULE}.plan", queue="long", timeout=JOB_TIMEOUT, job_id=name, enqueue_after_commit=True, name=name
	)


def enqueue_batch(name, batch):
	frappe.enqueue(
		f"{MODULE}.run_batch",
		queue="long",
		timeout=JOB_TIMEOUT,
		job_id=batch_job_id(name, batch),
		enqueue_after_commit=True,
		name=name,
		batch=batch,
	)


def get_batches(name, statuses=None):
	filters = {"parent": name, "parenttype": VOUCHER}
	if statuses:
		filters["status"] = ("in", statuses)
	return frappe.get_all(BATCH, filters=filters, pluck="name", order_by="idx")


def set_batch(batch, **values):
	frappe.db.set_value(BATCH, batch, values, update_modified=False)


def plan(name, enqueue=True):
	"""Background job: fix what the closing is built from and split its customers into batches."""
	try:
		current = frappe.db.get_value(VOUCHER, name, ["status", "docstatus"], for_update=True, as_dict=True)
		if not current or current.docstatus != 1 or current.status != "Queued":
			frappe.db.rollback()
			return []
		doc = frappe.get_doc(VOUCHER, name)
		previous = get_latest_closing(doc.company, add_to_date(doc.closing_date, days=-1))
		doc.db_set("previous_closing", previous.name if previous else None)
		doc.db_set("ledger_as_of", add_to_date(now_datetime(), minutes=-LEDGER_MARGIN_MINUTES))
		active, unchanged = get_parties(doc, previous)
		batches = make_batches(doc, sorted(active | unchanged))
		doc.db_set("status", "In Progress")
		if enqueue:
			for batch in batches:
				enqueue_batch(name, batch)
		# the batches and the In Progress status must be saved before any batch runs
		frappe.db.commit()  # nosemgrep
		if not batches:
			finish(name)
		return batches
	except Exception:
		with suppress(Exception):
			frappe.db.rollback()
		log_error(JOB_FAILED_TITLE, name)
		if frappe.db.get_value(VOUCHER, name, "status", for_update=True) == "Queued":
			frappe.db.set_value(VOUCHER, name, "status", "Failed")
		# the Failed status must survive the rollback of the failed job
		frappe.db.commit()  # nosemgrep
		return []


def make_batches(doc, parties):
	"""Cut the sorted customers into contiguous ranges. The first starts from nothing, the last runs to the end."""
	batches = []
	ends = [parties[i - 1] for i in range(BATCH_SIZE, len(parties), BATCH_SIZE)]
	if parties:
		ends.append(None)
	start = None
	for idx, end in enumerate(ends, start=1):
		batch = frappe.get_doc(
			{
				"doctype": BATCH,
				"name": frappe.generate_hash(length=10),
				"parent": doc.name,
				"parenttype": VOUCHER,
				"parentfield": "batches",
				"idx": idx,
				"from_party": start,
				"to_party": end,
				"status": "Pending",
			}
		)
		batch.db_insert()
		batches.append(batch.name)
		start = end
	return batches


def get_parties(doc, previous, after=None, up_to=None):
	"""The customers of the closing within (after, up_to], as (active, unchanged).

	Active customers are computed. Unchanged ones hold vouchers in the previous closing and have no entry dated
	after it and none changed since it was read, so their vouchers are the same and are copied.
	"""
	ple = frappe.qb.DocType("Payment Ledger Entry")

	def in_range(field, query):
		if after is not None:
			query = query.where(field > after)
		if up_to is not None:
			query = query.where(field <= up_to)
		return query

	ledger = (
		frappe.qb.from_(ple)
		.select(ple.party)
		.distinct()
		.where(ple.company == doc.company)
		.where(ple.party_type == PARTY_TYPE)
		.where(ple.account_type == "Receivable")
	)
	if not previous:
		query = ledger.where(ple.delinked == 0).where(ple.posting_date <= doc.closing_date)
		return set(in_range(ple.party, query).run(pluck=True)), set()

	balance = frappe.qb.DocType(BALANCE)
	stored = (
		frappe.qb.from_(balance)
		.select(balance.party)
		.distinct()
		.where(balance.receivable_closing_voucher == previous.name)
	)
	after_previous = (
		ledger.where(ple.delinked == 0)
		.where(ple.posting_date > previous.closing_date)
		.where(ple.posting_date <= doc.closing_date)
	)
	changed = ledger.where(ple.modified > previous.ledger_as_of).where(
		ple.posting_date <= previous.closing_date
	)
	active = set()
	for query in (after_previous, changed):
		active.update(in_range(ple.party, query).run(pluck=True))
	unchanged = set(in_range(balance.party, stored).run(pluck=True)) - active
	return active, unchanged


def run_batch(name, batch):
	"""Background job: store the open vouchers of one batch of customers, then finish the closing if it was last."""
	for attempt in range(DEADLOCK_RETRIES + 1):
		try:
			build_batch(name, batch)
			break
		except frappe.QueryDeadlockError:
			# the batch is all or nothing, so it is run again from the start
			frappe.db.rollback()
			if attempt == DEADLOCK_RETRIES:
				fail_batch(name, batch)
		except JobTimeoutException:
			fail_batch(name, batch)
			finish(name)
			raise
		except Exception:
			fail_batch(name, batch)
			break
	finish(name)


def build_batch(name, batch):
	"""Store the open vouchers of the batch's customers: copied when unchanged, computed otherwise."""
	row = frappe.db.get_value(BATCH, batch, ["status", "from_party", "to_party"], as_dict=True)
	status = frappe.db.get_value(VOUCHER, name, "status")
	if not row or row.status != "Pending" or status != "In Progress":
		return
	doc = frappe.get_doc(VOUCHER, name)
	previous = get_previous_closing(doc)
	active, unchanged = get_parties(doc, previous, after=row.from_party, up_to=row.to_party)
	parties = sorted(active)
	delete_batch_balances(name, row.from_party, row.to_party)
	vouchers = 0
	for chunk in create_batch(sorted(unchanged), COPY_CHUNK):
		vouchers += copy_balances(doc, previous.name, chunk)
	if parties:
		with without_user_restrictions():
			report = ClosingReceivablePayableReport(
				{
					"company": doc.company,
					"report_date": doc.closing_date,
					"party_type": PARTY_TYPE,
					"party": parties,
				},
				previous,
			)
			open_vouchers = report.get_open_vouchers()
		vouchers += insert_balances(doc, open_vouchers)
	set_batch(batch, status="Completed", parties=len(active | unchanged), vouchers=vouchers)
	# each batch is saved on its own, so a failing batch does not undo the others
	frappe.db.commit()  # nosemgrep


@contextmanager
def without_user_restrictions():
	"""Read the ledger as Administrator: the job runs as whoever queued it, and a closing is shared by every
	user, so it must hold all vouchers. Each reader's own permissions are applied when the report is run."""
	user = frappe.session.user
	# nosemgrep: frappe-semgrep-rules.rules.security.frappe-setuser -- closing build reads the ledger only, restored in finally
	frappe.set_user("Administrator")
	try:
		yield
	finally:
		# nosemgrep: frappe-semgrep-rules.rules.security.frappe-setuser -- restores the user who queued the job
		frappe.set_user(user)


def get_previous_closing(doc):
	if not doc.previous_closing:
		return None
	previous = frappe.db.get_value(
		VOUCHER, doc.previous_closing, ["name", "closing_date", "ledger_as_of", "status"], as_dict=True
	)
	if not previous or previous.status != "Completed":
		frappe.throw(
			_("{0} was built from {1}, which is no longer completed. Cancel {0} and make it again.").format(
				frappe.bold(doc.name), frappe.bold(doc.previous_closing)
			),
			title=_("Previous Closing Changed"),
		)
	return previous


def fail_batch(name, batch):
	with suppress(Exception):  # the connection may be gone, the error must still be logged
		frappe.db.rollback()
	log_error(BATCH_FAILED_TITLE, name)
	set_batch(batch, status="Failed")
	frappe.db.commit()  # nosemgrep


def delete_batch_balances(name, after, up_to):
	"""Delete what an earlier run of the batch stored. A first run has none: it skips the delete, whose range
	locks would make batches running at once deadlock."""
	balance = frappe.qb.DocType(BALANCE)
	condition = balance.receivable_closing_voucher == name
	if after is not None:
		condition &= balance.party > after
	if up_to is not None:
		condition &= balance.party <= up_to
	if frappe.qb.from_(balance).select(balance.name).where(condition).limit(1).run():
		frappe.qb.from_(balance).delete().where(condition).run()


def finish(name):
	"""Mark the closing Completed once every batch is, or Failed when none is left to run and one failed."""
	if frappe.db.get_value(VOUCHER, name, "status", for_update=True) != "In Progress":
		frappe.db.rollback()
		return
	statuses = set(
		frappe.get_all(
			BATCH,
			filters={"parent": name, "parenttype": VOUCHER},
			pluck="status",
			distinct=True,
			order_by="status",
		)
	)
	if "Pending" in statuses:
		frappe.db.rollback()
		return
	frappe.db.set_value(VOUCHER, name, "status", "Failed" if "Failed" in statuses else "Completed")
	# the final status must be saved before the next closing reads it
	frappe.db.commit()  # nosemgrep
	company, auto_created = frappe.db.get_value(VOUCHER, name, ["company", "auto_created"])
	if auto_created and "Failed" not in statuses:
		create_next_closing(company)


def run_closing(name):
	"""Build a submitted closing in this process, batch by batch. For a patch, a test or a console."""
	for batch in plan(name, enqueue=False):
		run_batch(name, batch)
	return frappe.db.get_value(VOUCHER, name, "status")


def log_error(title, name):
	frappe.log_error(
		title=title,
		message=f"{VOUCHER}: {name}\n\n{frappe.get_traceback()}",
		reference_doctype=VOUCHER,
		reference_name=name,
	)


def get_month_end_to_close(today=None):
	"""The last month end whose closing is due: a few days late, so back-dated entries of the month are in."""
	today = getdate(today or nowdate())
	month_end = get_last_day(add_months(today, -1))
	if date_diff(today, month_end) <= CLOSING_DELAY_DAYS:
		month_end = get_last_day(add_months(today, -2))
	return month_end


def create_monthly_closings():
	"""Daily job: make the next closing due of every company."""
	if not get_enabled_closing_types():
		return
	for company in frappe.get_all("Company", pluck="name", order_by="name"):
		create_next_closing(company)


def on_period_closing_submit(doc, method=None):
	"""Make the Yearly closing in the background: the Period Closing Voucher is never held up by it."""
	if "Yearly" not in get_enabled_closing_types():
		return
	frappe.enqueue(f"{MODULE}.create_next_closing", enqueue_after_commit=True, company=doc.company)


def create_next_closing(company):
	"""Make the oldest closing the company is missing, unless one of its closings is unfinished.

	An automatic closing calls this again when it completes, so the missing closings are made one after another.
	"""
	if not get_enabled_closing_types():
		return None
	unfinished = frappe.db.exists(
		VOUCHER, {"company": company, "docstatus": 1, "status": ("in", (*RUNNING_STATUSES, "Failed"))}
	)
	if unfinished:
		return None
	due = get_due_closings(company)
	if not due:
		return None
	closing_date, closing_type, fiscal_year = due[0]
	try:
		closing = make_closing(company, closing_date, closing_type, fiscal_year)
		frappe.db.commit()  # nosemgrep
		return closing
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=JOB_FAILED_TITLE, message=f"Company: {company}\n\n{frappe.get_traceback()}")
		return None


def get_due_closings(company):
	"""The closings the company is missing, oldest first, as (closing date, closing type, fiscal year).

	Of the types ticked in the settings. Yearly: each fiscal year of the company that has ended. Monthly: each
	month end up to the last one due, after the last ended fiscal year when Yearly is ticked too, else from the
	first month with entries. On one date the Yearly closing is first.
	"""
	closing_types = get_enabled_closing_types()
	first_posting = get_first_posting_date(company)
	if not closing_types or not first_posting:
		return []
	today = getdate(nowdate())
	existing = {
		(getdate(row.closing_date), row.closing_type)
		for row in frappe.get_all(
			VOUCHER,
			filters={"company": company, "docstatus": ("<", 2)},
			fields=["closing_date", "closing_type"],
		)
	}
	due = []
	ended_years = []
	if "Yearly" in closing_types:
		ended_years = [
			year for year in get_company_fiscal_years(company, first_posting) if year.year_end_date < today
		]
		due = [
			(year.year_end_date, "Yearly", year.name)
			for year in ended_years
			if (year.year_end_date, "Yearly") not in existing
		]
	if "Monthly" in closing_types:
		last_month_end = get_month_end_to_close(today)
		if ended_years:
			month_end = get_last_day(add_days(max(year.year_end_date for year in ended_years), 1))
		else:
			month_end = get_last_day(first_posting)
		while month_end <= last_month_end:
			if (month_end, "Monthly") not in existing:
				due.append((month_end, "Monthly", None))
			month_end = get_last_day(add_days(month_end, 1))
	return sorted(due, key=lambda row: (row[0], row[1] != "Yearly"))


def get_first_posting_date(company):
	"""The date of the company's first customer ledger entry, or None when it has none."""
	first_entry = frappe.get_all(
		"Payment Ledger Entry",
		filters={"company": company, "party_type": PARTY_TYPE, "delinked": 0},
		fields=["posting_date"],
		order_by="posting_date asc",
		limit=1,
	)
	return first_entry[0].posting_date if first_entry else None


def get_company_fiscal_years(company, from_date):
	"""Enabled fiscal years of the company, or of every company, that end on or after the date."""
	years = frappe.get_all(
		"Fiscal Year",
		filters={"disabled": 0, "year_end_date": (">=", from_date)},
		fields=["name", "year_end_date"],
	)
	companies = {}
	for row in frappe.get_all(
		"Fiscal Year Company",
		filters={"parent": ("in", [year.name for year in years])},
		fields=["parent", "company"],
	):
		companies.setdefault(row.parent, set()).add(row.company)
	return [
		frappe._dict(name=year.name, year_end_date=getdate(year.year_end_date))
		for year in years
		if not companies.get(year.name) or company in companies[year.name]
	]


def get_fiscal_year_companies(fiscal_year):
	return frappe.get_all("Fiscal Year Company", filters={"parent": fiscal_year}, pluck="company")


def make_closing(company, closing_date, closing_type="Monthly", fiscal_year=None, enqueue=True):
	closing = frappe.get_doc(
		{
			"doctype": VOUCHER,
			"company": company,
			"closing_type": closing_type,
			"fiscal_year": fiscal_year,
			"closing_date": closing_date,
		}
	)
	# the closing is made by the system, whatever the user may do with closings
	closing.flags.ignore_permissions = True
	closing.flags.auto_created = True
	closing.flags.skip_enqueue = not enqueue
	closing.insert()
	closing.submit()
	return closing


def repair_advance_links(company=None):
	"""Rebuild the stored vouchers of the customers whose payments link to invoices of a later month.

	A closing built before the report moved such a link onto the invoice holds the payment as open and later
	closings carry it on. Per company, the closings are rebuilt oldest first, so each starts from one that is
	repaired already. Safe to run again: a customer's vouchers are replaced by what the closing would store.
	"""
	companies = [company] if company else frappe.get_all("Company", pluck="name", order_by="name")
	for name in companies:
		parties = get_parties_with_late_links(name)
		if not parties:
			continue
		closings = frappe.get_all(
			VOUCHER,
			filters={"company": name, "docstatus": 1, "status": "Completed"},
			pluck="name",
			order_by="closing_date asc, creation asc",
		)
		for closing in closings:
			repair_closing(closing, parties)


def get_parties_with_late_links(company):
	"""Customers with a payment or journal entry against a voucher posted in a later month than the entry."""
	return sorted(
		frappe.db.sql_list(
			"""
			select distinct link.party
			from `tabPayment Ledger Entry` link
			inner join `tabPayment Ledger Entry` invoice
				on invoice.voucher_type = link.against_voucher_type
				and invoice.voucher_no = link.against_voucher_no
				and invoice.against_voucher_no = invoice.voucher_no
			where link.company = %(company)s
				and link.party_type = %(party_type)s
				and link.account_type = 'Receivable'
				and link.delinked = 0
				and link.voucher_type in ('Payment Entry', 'Journal Entry')
				and link.voucher_no != link.against_voucher_no
				and invoice.delinked = 0
				and invoice.posting_date > last_day(link.posting_date)
			""",
			{"company": company, "party_type": PARTY_TYPE},
		)
	)


def repair_closing(name, parties):
	"""Store again the vouchers of the customers in one closing, from the closing before it."""
	doc = frappe.get_doc(VOUCHER, name)
	previous = get_previous_closing(doc)
	try:
		for chunk in create_batch(parties, BATCH_SIZE):
			balance = frappe.qb.DocType(BALANCE)
			frappe.qb.from_(balance).delete().where(
				(balance.receivable_closing_voucher == name) & balance.party.isin(chunk)
			).run()
			report = ClosingReceivablePayableReport(
				{
					"company": doc.company,
					"report_date": doc.closing_date,
					"party_type": PARTY_TYPE,
					"party": chunk,
				},
				previous,
			)
			insert_balances(doc, report.get_open_vouchers())
		frappe.db.commit()  # nosemgrep
	except Exception:
		frappe.db.rollback()
		log_error(JOB_FAILED_TITLE, name)
		raise

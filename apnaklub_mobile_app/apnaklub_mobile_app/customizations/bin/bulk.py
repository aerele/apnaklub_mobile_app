# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Recalculate every Bin that has reserved qty, in background parts of at most 25 minutes (long queue).

Run it during downtime. Follow it on the RQ Job page; failed Bins are listed in Error Log.
"""

import time

import frappe
from frappe import _
from frappe.utils.background_jobs import get_jobs
from rq.timeouts import BaseTimeoutException

from apnaklub_mobile_app.apnaklub_mobile_app.customizations.bin.bin import recalculate_bin

# always enqueue and compare this string: Frappe stores the method as passed, so the "already running" check
# only matches the same text
BIN_RECALC_JOB = "apnaklub_mobile_app.apnaklub_mobile_app.customizations.bin.bulk.run_bin_recalculation"
JOB_QUEUE = "long"
JOB_TIMEOUT = 1500
PART_TIME_BUDGET = 23 * 60  # seconds; the last two minutes of the job timeout are for the hand-over
MAX_FAILS_IN_ROW = 20
TIME_LIMIT_ERROR = "Time limit reached"


def get_eligible_bins(after=""):
	"""Names of the Bins with reserved qty > 0 that sort after `after`, in name order."""
	return frappe.db.sql_list(
		"select name from `tabBin` where reserved_qty > 0 and name > %s order by name", (after,)
	)


@frappe.whitelist(methods=["POST"])
def start_bin_recalculation():
	"""Queue the first part of the recalculation of all Bins with reserved qty."""
	frappe.only_for("System Manager")
	if BIN_RECALC_JOB in get_jobs(site=frappe.local.site, queue=JOB_QUEUE).get(frappe.local.site, []):
		frappe.throw(_("A Bin recalculation is already running."))
	if frappe.db.exists(
		"Repost Item Valuation", {"docstatus": 1, "status": ("in", ("Queued", "In Progress"))}
	):
		frappe.throw(_("Stock reposting is still running; try again after it finishes."))
	enqueue_part(part=1, after="", fails_in_row=0)


@frappe.whitelist(methods=["POST"])
def get_bin_recalculation_info():
	"""Return the numbers shown in the confirmation dialog."""
	frappe.only_for("System Manager")
	return {
		"eligible": frappe.db.count("Bin", {"reserved_qty": (">", 0)}),
		"failed_reposts": frappe.db.count("Repost Item Valuation", {"docstatus": 1, "status": "Failed"}),
	}


def enqueue_part(part, after, fails_in_row):
	"""Queue one part of the run, starting after the Bin `after`."""
	frappe.enqueue(
		BIN_RECALC_JOB,
		queue=JOB_QUEUE,
		timeout=JOB_TIMEOUT,
		job_id=f"apnaklub_bin_recalculation-part{part}",
		part=part,
		after=after,
		fails_in_row=fails_in_row,
	)


def run_bin_recalculation(part=1, after="", fails_in_row=0):
	"""Recalculate the Bins after `after` until the list ends, the time budget is used or the run stops.

	No error may escape: the job would be rerun up to 5 times.
	"""
	started = time.monotonic()
	names = get_eligible_bins(after)
	frappe.db.commit()  # end the read view of the list query

	failures, last_done = {}, after
	for name in names:
		if time.monotonic() - started >= PART_TIME_BUDGET:
			return hand_over(part, last_done, fails_in_row, failures)
		frappe.db.commit()  # fresh read view, so every posting committed so far is seen
		try:
			recalculate_bin(name)  # None: the Bin was deleted meanwhile
			frappe.db.commit()
			fails_in_row = 0
		except BaseTimeoutException:  # the job time limit; before Exception, as it is a subclass of it
			frappe.db.rollback()
			add_failure(failures, name, TIME_LIMIT_ERROR)
			# nothing done in this part: skip this Bin, or the next part hangs on it too
			if last_done == after:
				last_done, fails_in_row = name, fails_in_row + 1
				if fails_in_row >= MAX_FAILS_IN_ROW:
					return stop(failures, name)
			return hand_over(part, last_done, fails_in_row, failures)
		except Exception as error:
			frappe.db.rollback()
			add_failure(failures, name, type(error).__name__)
			fails_in_row += 1
			if fails_in_row >= MAX_FAILS_IN_ROW:
				return stop(failures, name)
		last_done = name

	write_error_logs(failures)
	frappe.db.commit()


def add_failure(failures, name, error_type):
	"""Record a failed Bin under its error type."""
	if error_type not in failures:  # one example traceback per type
		failures[error_type] = {"bins": [], "traceback": frappe.get_traceback()}
	failures[error_type]["bins"].append(name)


def hand_over(part, last_done, fails_in_row, failures):
	"""Log the failures, commit, and queue the next part.

	The next part is queued last: if logging or the commit fails, no part was queued, so a rerun of this
	part cannot queue a second one.
	"""
	write_error_logs(failures)
	frappe.db.commit()
	enqueue_part(part + 1, last_done, fails_in_row)


def stop(failures, last_name):
	"""End the run after too many failures in a row."""
	write_error_logs(failures)
	frappe.log_error(
		f"Bin Recalculation stopped: {MAX_FAILS_IN_ROW} Bins failed in a row",
		f"The run stopped after Bin {last_name}. Fix the cause, then run it again.",
	)
	frappe.db.commit()


def write_error_logs(failures):
	"""One Error Log per error type, listing the Bins and one example traceback."""
	details = get_bin_details([name for failure in failures.values() for name in failure["bins"]])
	for error_type, failure in failures.items():
		bins = "\n".join(f"{name} {details.get(name, '')}".strip() for name in failure["bins"])
		frappe.log_error(
			f"Bin Recalculation: {len(failure['bins'])} Bins failed - {error_type}",
			f"{bins}\n\nExample error:\n{failure['traceback']}",
		)


def get_bin_details(names):
	"""Item code and warehouse of the given Bins, by Bin name."""
	if not names:
		return {}
	rows = frappe.get_all("Bin", filters={"name": ("in", names)}, fields=["name", "item_code", "warehouse"])
	return {row.name: f"({row.item_code}, {row.warehouse})" for row in rows}

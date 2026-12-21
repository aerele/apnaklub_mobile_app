# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Tests for the bulk Bin recalculation job and its start / info endpoints.

The job is called directly and frappe.enqueue is patched, so no worker runs a part on the test site.
The job commits, so each test removes its Error Logs afterwards.
"""

import threading
import time
from unittest import mock

import frappe
from erpnext.stock.utils import get_or_make_bin
from frappe.tests import IntegrationTestCase
from frappe.utils.background_jobs import create_job_id, get_jobs, get_redis_conn
from frappe.utils.background_jobs import enqueue as real_enqueue
from rq.job import Job
from rq.timeouts import JobTimeoutException

from apnaklub_mobile_app.apnaklub_mobile_app.customizations.bin import bulk
from apnaklub_mobile_app.apnaklub_mobile_app.customizations.bin.bulk import (
	BIN_RECALC_JOB,
	get_bin_recalculation_info,
	get_eligible_bins,
	run_bin_recalculation,
	start_bin_recalculation,
)
from apnaklub_mobile_app.tests.test_bin_recalculate import make_user, queued_repost
from apnaklub_mobile_app.tests.test_sales_order_reservation_status import make_item

STOCK_USER = "zz-bin-bulk-stock-user@example.com"
MANAGER_USER = "zz-bin-bulk-manager@example.com"
NO_BIN_SORTS_AFTER = "z" * 12  # Bin names are 10 characters; this sorts after all of them
TITLE_PREFIX = "Bin Recalculation"
WAREHOUSE = "Stores - AT"


def make_bin(item_code):
	"""A Bin of a new stock item in the test warehouse."""
	make_item(item_code)
	return get_or_make_bin(item_code, WAREHOUSE)


class FakeClock:
	"""Replaces the `time` module in bulk.py: every recalculated Bin takes `step` seconds."""

	def __init__(self, step):
		self.now, self.step = 0, step

	def monotonic(self):
		return self.now

	def recalculate(self, name):
		self.now += self.step


class BulkTestCase(IntegrationTestCase):
	def setUp(self):
		self.old_logs = set(frappe.get_all("Error Log", pluck="name"))
		self.addCleanup(self.remove_error_logs)
		self.names = [f"zz-bin-{number:02d}" for number in range(1, 9)]

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def remove_error_logs(self):
		frappe.db.rollback()
		for name in set(frappe.get_all("Error Log", pluck="name")) - self.old_logs:
			frappe.delete_doc("Error Log", name, force=True, ignore_permissions=True)
		frappe.db.commit()

	def error_logs(self):
		logs = frappe.get_all(
			"Error Log",
			filters={"name": ("not in", list(self.old_logs) or [""])},
			fields=["method", "error"],
			order_by="creation",
		)
		return [log for log in logs if log.method.startswith(TITLE_PREFIX)]

	def run_part(self, recalculate, names=None, **kwargs):
		"""Run one part with recalculate_bin replaced; return the enqueue mock."""
		names = self.names if names is None else names
		with (
			mock.patch.object(bulk, "get_eligible_bins", lambda after="": [n for n in names if n > after]),
			mock.patch.object(bulk, "recalculate_bin", recalculate),
			mock.patch.object(frappe, "enqueue") as enqueue,
		):
			run_bin_recalculation(**kwargs)
		return enqueue


class TestEligibleBins(IntegrationTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_only_bins_with_reserved_qty_in_name_order_after_the_given_name(self):
		# its own Bins, so it runs on any site: three with reserved qty and one without
		own = [make_bin(f"ZZ-BIN-ELIGIBLE-{number}") for number in range(1, 5)]
		for name in own[:3]:
			frappe.db.set_value("Bin", name, "reserved_qty", 5)
		unreserved = own[3]
		frappe.db.set_value("Bin", unreserved, "reserved_qty", 0)
		reserved = frappe.db.sql_list("select name from tabBin where reserved_qty > 0 order by name")
		frappe.db.set_value("Bin", reserved[0], "reserved_qty", 0)
		frappe.db.set_value("Bin", unreserved, "reserved_qty", 5)
		expected = frappe.db.sql_list("select name from tabBin where reserved_qty > 0 order by name")

		self.assertIn(unreserved, expected)
		self.assertNotIn(reserved[0], expected)
		self.assertEqual(get_eligible_bins(), expected)
		self.assertEqual(get_eligible_bins(after=expected[1]), expected[2:])
		self.assertEqual(get_eligible_bins(after=NO_BIN_SORTS_AFTER), [])


class TestStartAndInfo(BulkTestCase):
	def start(self):
		with mock.patch.object(frappe, "enqueue") as enqueue:
			start_bin_recalculation()
		return enqueue

	def test_starts_part_one_with_the_job_text_and_numbered_job_id(self):
		with mock.patch.object(bulk, "get_jobs", return_value={}) as get_jobs:
			enqueue = self.start()
		get_jobs.assert_called_once_with(site=frappe.local.site, queue="long")
		enqueue.assert_called_once_with(
			BIN_RECALC_JOB,
			queue="long",
			timeout=1500,
			job_id="apnaklub_bin_recalculation-part1",
			part=1,
			after="",
			fails_in_row=0,
		)

	def test_refused_while_any_part_is_queued_or_running(self):
		"""get_jobs lists queued and running jobs alike, so each shape stands for those states."""
		site = frappe.local.site
		shapes = {
			"part 1 queued": {site: [BIN_RECALC_JOB]},
			"part 1 running, other jobs around it": {site: ["frappe.x", BIN_RECALC_JOB, "frappe.y"]},
			"part 2 queued while part 1 still runs": {site: [BIN_RECALC_JOB, BIN_RECALC_JOB]},
			"part 2 running, another site's jobs listed too": {
				"other.site": ["frappe.z"],
				site: [BIN_RECALC_JOB],
			},
		}
		for state, jobs in shapes.items():
			with self.subTest(state), mock.patch.object(bulk, "get_jobs", return_value=jobs):
				with mock.patch.object(frappe, "enqueue") as enqueue:
					with self.assertRaisesRegex(frappe.ValidationError, "already running"):
						start_bin_recalculation()
				enqueue.assert_not_called()

	def test_allowed_when_nothing_of_ours_is_queued(self):
		for jobs in (
			{},
			{frappe.local.site: []},
			{frappe.local.site: ["frappe.x"]},
			{"other.site": [BIN_RECALC_JOB]},
		):
			with self.subTest(jobs), mock.patch.object(bulk, "get_jobs", return_value=jobs):
				self.start().assert_called_once()

	def test_a_real_enqueue_stores_the_method_text_the_guard_compares(self):
		job_id = "apnaklub_bin_recalculation-guard-test"
		site = frappe.local.site
		self.assertEqual(get_eligible_bins(NO_BIN_SORTS_AFTER), [])  # so the real job does nothing
		real_enqueue(
			BIN_RECALC_JOB,
			queue="long",
			timeout=1500,
			job_id=job_id,
			part=99,
			after=NO_BIN_SORTS_AFTER,
			fails_in_row=0,
		)
		job = Job.fetch(create_job_id(job_id), connection=get_redis_conn())
		try:
			self.assertEqual(job.kwargs["method"], BIN_RECALC_JOB)  # the key get_jobs reads
			self.assertEqual(job.kwargs["site"], site)
			# a running worker may finish the no-op job between two reads, so poll
			for _ in range(100):
				seen = BIN_RECALC_JOB in get_jobs(site=site, queue="long").get(site, [])
				if seen or job.get_status() in ("finished", "failed"):
					break
				time.sleep(0.01)
			self.assertTrue(seen or job.get_status() in ("finished", "failed"))
		finally:
			for _ in range(15):  # a worker finishes the no-op in milliseconds; without one, give up
				if job.get_status() in ("finished", "failed"):
					break
				time.sleep(0.1)
			job.delete()

	def test_the_part_budget_leaves_room_in_the_job_timeout(self):
		self.assertEqual(bulk.PART_TIME_BUDGET, 23 * 60)
		self.assertLess(bulk.PART_TIME_BUDGET, bulk.JOB_TIMEOUT)

	def test_refused_while_stock_reposting_is_queued_or_in_progress(self):
		item, warehouse = frappe.db.get_value("Bin", {}, ["item_code", "warehouse"])
		for status in ("Queued", "In Progress"):
			with self.subTest(status), mock.patch.object(bulk, "get_jobs", return_value={}):
				queued_repost(item, warehouse, status=status)
				with mock.patch.object(frappe, "enqueue") as enqueue:
					with self.assertRaisesRegex(frappe.ValidationError, "Stock reposting is still running"):
						start_bin_recalculation()
				enqueue.assert_not_called()
				frappe.db.rollback()

	def test_failed_or_unsubmitted_reposts_do_not_block(self):
		item, warehouse = frappe.db.get_value("Bin", {}, ["item_code", "warehouse"])
		queued_repost(item, warehouse, status="Failed")
		queued_repost(item, warehouse, status="Queued", docstatus=0)
		with mock.patch.object(bulk, "get_jobs", return_value={}):
			self.start().assert_called_once()

	def test_info_counts_only_the_eligible_bins(self):
		item, warehouse = frappe.db.get_value("Bin", {}, ["item_code", "warehouse"])
		queued_repost(
			item, warehouse, status="Failed"
		)  # failed reposts are no longer counted or warned about
		info = get_bin_recalculation_info()

		self.assertEqual(
			info, {"eligible": frappe.db.sql("select count(*) from tabBin where reserved_qty > 0")[0][0]}
		)

	def test_only_system_manager_may_start_or_ask(self):
		"""frappe.only_for does nothing while frappe.flags.in_test is set, so clear the flag."""
		make_user(STOCK_USER, "Stock User")
		make_user(MANAGER_USER, "System Manager")
		with (
			mock.patch.dict(frappe.local.flags, {"in_test": False}),
			mock.patch.object(frappe, "enqueue") as enqueue,
		):
			frappe.set_user(STOCK_USER)
			for endpoint in (start_bin_recalculation, get_bin_recalculation_info):
				with self.assertRaises(frappe.PermissionError, msg=endpoint.__name__):
					endpoint()
			enqueue.assert_not_called()

			frappe.set_user(MANAGER_USER)
			self.assertIn("eligible", get_bin_recalculation_info())

	def test_only_post_requests_are_allowed(self):
		for endpoint in (start_bin_recalculation, get_bin_recalculation_info):
			# list(): v16 stores the methods as a tuple
			self.assertEqual(list(frappe.allowed_http_methods_for_whitelisted_func[endpoint]), ["POST"])


class TestRunBinRecalculation(BulkTestCase):
	def test_every_bin_is_recalculated_in_order_and_no_next_part_is_queued(self):
		done = []
		enqueue = self.run_part(done.append)
		self.assertEqual(done, self.names)
		enqueue.assert_not_called()
		self.assertEqual(self.error_logs(), [])

	def test_a_bin_that_times_out_on_its_lock_is_logged_and_the_run_goes_on(self):
		real_bins = frappe.get_all("Bin", fields=["name", "item_code", "warehouse"], limit=3, order_by="name")
		names = [row.name for row in real_bins]
		done = []

		def recalculate(name):
			if name == names[1]:
				raise frappe.QueryTimeoutError("lock wait")
			done.append(name)

		enqueue = self.run_part(recalculate, names=names)

		self.assertEqual(done, [names[0], names[2]])
		enqueue.assert_not_called()
		(log,) = self.error_logs()
		self.assertEqual(log.method, "Bin Recalculation: 1 Bins failed - QueryTimeoutError")
		self.assertIn(names[1], log.error)
		self.assertIn(real_bins[1].item_code, log.error)
		self.assertIn(real_bins[1].warehouse, log.error)
		self.assertNotIn(names[0], log.error.split("Example error")[0])
		self.assertIn("QueryTimeoutError", log.error)

	def test_two_error_types_make_two_error_logs_each_listing_its_bins(self):
		def recalculate(name):
			if name in self.names[:2]:
				raise ValueError("boom")
			if name == self.names[2]:
				raise frappe.QueryDeadlockError("deadlock")

		self.run_part(recalculate)

		logs = {log.method: log.error for log in self.error_logs()}
		self.assertEqual(
			set(logs),
			{
				"Bin Recalculation: 2 Bins failed - ValueError",
				"Bin Recalculation: 1 Bins failed - QueryDeadlockError",
			},
		)
		self.assertTrue(
			all(name in logs["Bin Recalculation: 2 Bins failed - ValueError"] for name in self.names[:2])
		)
		self.assertIn(self.names[2], logs["Bin Recalculation: 1 Bins failed - QueryDeadlockError"])

	def test_a_failed_bin_is_rolled_back(self):
		bin_name = frappe.db.get_value("Bin", {"reserved_qty": (">", 0)})
		original = frappe.db.get_value("Bin", bin_name, "actual_qty")

		def recalculate(name):
			frappe.db.set_value("Bin", name, "actual_qty", 123456)
			raise ValueError("boom")

		try:
			self.run_part(recalculate, names=[bin_name])
			self.assertEqual(frappe.db.get_value("Bin", bin_name, "actual_qty"), original)
		finally:
			frappe.db.rollback()
			frappe.db.set_value("Bin", bin_name, "actual_qty", original, update_modified=False)
			frappe.db.commit()

	def test_a_deleted_bin_is_skipped_and_not_logged(self):
		done = []
		enqueue = self.run_part(lambda name: None if name == self.names[1] else done.append(name))
		self.assertEqual(done, [n for n in self.names if n != self.names[1]])
		enqueue.assert_not_called()
		self.assertEqual(self.error_logs(), [])

	def test_twenty_failures_in_a_row_stop_the_run_without_a_next_part(self):
		names = [f"zz-bin-{number:02d}" for number in range(1, 26)]
		tried = []

		def recalculate(name):
			tried.append(name)
			raise ValueError("boom")

		enqueue = self.run_part(recalculate, names=names)

		self.assertEqual(tried, names[:20])
		enqueue.assert_not_called()
		titles = [log.method for log in self.error_logs()]
		self.assertIn("Bin Recalculation: 20 Bins failed - ValueError", titles)
		self.assertIn("Bin Recalculation stopped: 20 Bins failed in a row", titles)

	def test_a_success_resets_the_failures_in_a_row(self):
		def recalculate(name):
			if int(name[-2:]) % 20:
				raise ValueError("boom")

		names = [f"zz-bin-{number:02d}" for number in range(1, 41)]
		tried = []
		self.run_part(lambda name: (tried.append(name), recalculate(name)), names=names)
		self.assertEqual(tried, names)  # 19 failures, a success, 19 failures, a success: never 20 in a row

	def test_the_bin_sees_postings_committed_by_another_connection_after_the_list_was_read(self):
		"""A second connection commits after the list query ran, like a stock posting."""
		bin_name = frappe.db.get_value("Bin", {"reserved_qty": (">", 0)})
		original = frappe.db.get_value("Bin", bin_name, "actual_qty")
		seen = []

		def list_then_posting(after=""):
			get_eligible_bins(after)  # opens this connection's read view
			commit_in_second_connection(bin_name, 424242)
			return [bin_name]

		def recalculate(name):
			seen.append(frappe.db.get_value("Bin", name, "actual_qty"))

		try:
			with (
				mock.patch.object(bulk, "get_eligible_bins", list_then_posting),
				mock.patch.object(bulk, "recalculate_bin", recalculate),
			):
				run_bin_recalculation()
			self.assertEqual(seen, [424242])
		finally:
			commit_in_second_connection(bin_name, original)

	def test_every_bin_is_preceded_by_a_commit_and_the_list_read_is_followed_by_one(self):
		events = []

		def list_bins(after=""):
			events.append("list")
			return self.names[:3]

		def recalculate(name):
			events.append(name)

		with (
			mock.patch.object(bulk, "get_eligible_bins", list_bins),
			mock.patch.object(bulk, "recalculate_bin", recalculate),
			mock.patch.object(frappe.db, "commit", side_effect=lambda: events.append("commit")),
		):
			run_bin_recalculation()

		self.assertEqual(
			events,
			[
				"list",
				"commit",
				"commit",
				self.names[0],
				"commit",
				"commit",
				self.names[1],
				"commit",
				"commit",
				self.names[2],
				"commit",
				"commit",
			],
		)


class TestHandOver(BulkTestCase):
	def test_time_budget_hands_over_from_the_last_finished_bin(self):
		clock = FakeClock(step=10)

		def recalculate(name):
			clock.recalculate(name)
			raise ValueError("boom")

		with mock.patch.object(bulk, "time", clock), mock.patch.object(bulk, "PART_TIME_BUDGET", 25):
			enqueue = self.run_part(recalculate, fails_in_row=2)
		enqueue.assert_called_once_with(
			BIN_RECALC_JOB,
			queue="long",
			timeout=1500,
			job_id="apnaklub_bin_recalculation-part2",
			part=2,
			after=self.names[2],
			fails_in_row=5,
		)  # the failed Bins are done: not tried again

	def test_parts_continue_from_the_right_bin_with_distinct_job_ids(self):
		clock, done, handed_over = FakeClock(step=10), [], []

		def recalculate(name):
			done.append(name)
			clock.recalculate(name)

		with mock.patch.object(bulk, "time", clock), mock.patch.object(bulk, "PART_TIME_BUDGET", 25):
			enqueue = self.run_part(recalculate)
			pending = list(enqueue.call_args_list)
			while pending:
				kwargs = pending.pop(0).kwargs
				handed_over.append(kwargs)
				enqueue = self.run_part(
					recalculate,
					part=kwargs["part"],
					after=kwargs["after"],
					fails_in_row=kwargs["fails_in_row"],
				)
				pending += enqueue.call_args_list

		self.assertEqual(done, self.names)  # every Bin once, in order
		self.assertEqual(
			[k["job_id"] for k in handed_over],
			["apnaklub_bin_recalculation-part2", "apnaklub_bin_recalculation-part3"],
		)
		self.assertEqual([k["after"] for k in handed_over], [self.names[2], self.names[5]])
		self.assertEqual(self.error_logs(), [])  # a hand-over without failures writes nothing

	def test_the_breaker_counts_across_parts(self):
		names = [f"zz-bin-{number:02d}" for number in range(1, 25)]
		clock, tried = FakeClock(step=10), []

		def recalculate(name):
			tried.append(name)
			clock.recalculate(name)
			raise ValueError("boom")

		with mock.patch.object(bulk, "time", clock), mock.patch.object(bulk, "PART_TIME_BUDGET", 190):
			part_one = self.run_part(recalculate, names=names)
			self.assertEqual(tried, names[:19])  # 19 failures, then the budget is used
			kwargs = part_one.call_args.kwargs
			self.assertEqual((kwargs["part"], kwargs["after"], kwargs["fails_in_row"]), (2, names[18], 19))

			part_two = self.run_part(
				recalculate,
				names=names,
				part=kwargs["part"],
				after=kwargs["after"],
				fails_in_row=kwargs["fails_in_row"],
			)

		self.assertEqual(tried, names[:20])  # the 20th, in part 2, stops the run
		part_two.assert_not_called()
		self.assertIn(
			"Bin Recalculation stopped: 20 Bins failed in a row", [log.method for log in self.error_logs()]
		)

	def test_the_job_time_limit_rolls_back_the_slow_bin_and_hands_over(self):
		bin_name = frappe.db.get_value("Bin", {"reserved_qty": (">", 0)})
		original = frappe.db.get_value("Bin", bin_name, "actual_qty")
		names = [self.names[0], bin_name, self.names[2]]

		def recalculate(name):
			if name == self.names[0]:
				raise ValueError("boom")
			if name == bin_name:
				frappe.db.set_value("Bin", name, "actual_qty", 123456)
				raise JobTimeoutException("time's up")

		try:
			enqueue = self.run_part(recalculate, names=names, part=3, fails_in_row=5)
			self.assertEqual(frappe.db.get_value("Bin", bin_name, "actual_qty"), original)
		finally:
			frappe.db.rollback()
			frappe.db.set_value("Bin", bin_name, "actual_qty", original, update_modified=False)
			frappe.db.commit()

		enqueue.assert_called_once_with(
			BIN_RECALC_JOB,
			queue="long",
			timeout=1500,
			job_id="apnaklub_bin_recalculation-part4",
			part=4,
			after=names[0],
			fails_in_row=6,
		)  # the slow Bin is not done and not counted
		logs = {log.method: log.error for log in self.error_logs()}
		self.assertEqual(
			set(logs),
			{
				"Bin Recalculation: 1 Bins failed - ValueError",
				"Bin Recalculation: 1 Bins failed - Time limit reached",
			},
		)
		self.assertIn(bin_name, logs["Bin Recalculation: 1 Bins failed - Time limit reached"])

	def test_a_first_bin_that_hits_the_time_limit_is_skipped_by_the_next_part(self):
		"""Nothing finished in this part: resuming from the same point would hit the slow Bin again."""

		def recalculate(name):
			raise JobTimeoutException("time's up")

		enqueue = self.run_part(recalculate, part=2, after=self.names[0], fails_in_row=5)

		enqueue.assert_called_once_with(
			BIN_RECALC_JOB,
			queue="long",
			timeout=1500,
			job_id="apnaklub_bin_recalculation-part3",
			part=3,
			after=self.names[1],
			fails_in_row=6,
		)
		(log,) = self.error_logs()
		self.assertEqual(log.method, "Bin Recalculation: 1 Bins failed - Time limit reached")
		self.assertIn(self.names[1], log.error)

	def test_repeated_time_limits_on_the_first_bin_trip_the_breaker(self):
		def recalculate(name):
			raise JobTimeoutException("time's up")

		enqueue = self.run_part(recalculate, fails_in_row=19)

		enqueue.assert_not_called()
		self.assertIn(
			"Bin Recalculation stopped: 20 Bins failed in a row", [log.method for log in self.error_logs()]
		)

	def test_no_next_part_when_writing_the_error_logs_fails(self):
		self.assert_no_next_part_after(RuntimeError("log failed"), "log_error")

	def test_no_next_part_when_the_commit_before_the_hand_over_fails(self):
		self.assert_no_next_part_after(RuntimeError("commit failed"), "commit")

	def assert_no_next_part_after(self, error, failing_call):
		"""Run a part that hands over, with the Error Log write or the commit before it failing."""
		clock, logged = FakeClock(step=10), []
		real_log_error = frappe.log_error

		def recalculate(name):
			clock.recalculate(name)
			if name == self.names[0]:
				raise ValueError("boom")

		def log_error(*args):
			if failing_call == "log_error":
				raise error
			logged.append(args)
			return real_log_error(*args)

		def commit():
			if logged and failing_call == "commit":  # the commit right after the Error Logs were written
				raise error

		with (
			mock.patch.object(bulk, "time", clock),
			mock.patch.object(bulk, "PART_TIME_BUDGET", 25),
			mock.patch.object(frappe, "log_error", log_error),
			mock.patch.object(frappe.db, "commit", commit),
			mock.patch.object(bulk, "get_eligible_bins", lambda after="": self.names),
			mock.patch.object(bulk, "recalculate_bin", recalculate),
			mock.patch.object(frappe, "enqueue") as enqueue,
		):
			with self.assertRaises(RuntimeError):
				run_bin_recalculation()

		enqueue.assert_not_called()


def commit_in_second_connection(bin_name, actual_qty):
	"""Set a Bin's actual qty and commit in another database connection, like a stock posting."""
	site, sites_path = frappe.local.site, frappe.local.sites_path

	def post():
		frappe.init(site=site, sites_path=sites_path)
		frappe.connect()
		try:
			frappe.db.set_value("Bin", bin_name, "actual_qty", actual_qty, update_modified=False)
			frappe.db.commit()
		finally:
			frappe.destroy()

	thread = threading.Thread(target=post)
	thread.start()
	thread.join(30)

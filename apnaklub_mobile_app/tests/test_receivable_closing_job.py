"""Receivable Closing job and whitelisted methods: refused starts, enqueued jobs, input checks, retry comment."""

import frappe
from frappe.database import get_db
from frappe.utils import add_to_date, now_datetime
from frappe.utils.background_jobs import create_job_id, enqueue, get_redis_conn
from rq.job import Job

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	JOB,
	is_job_running,
	process_closing,
	retry,
)
from apnaklub_mobile_app.tests.receivable_closing_utils import (
	COMPANY,
	FY1,
	FY2,
	RCB,
	RCV,
	ReceivableClosingTestCase,
	clear_queued_jobs,
	make_closing,
	make_invoice,
)

CHILD = "Receivable Closing Customer"


class TestReceivableClosingJob(ReceivableClosingTestCase):
	def tearDown(self):
		for job_id in getattr(self, "queued_jobs", []):
			Job.fetch(create_job_id(job_id), connection=get_redis_conn()).delete()
		self.queued_jobs = []
		super().tearDown()

	def test_customers_and_status_sent_with_the_document_are_ignored(self):
		customer, other = self.make_customers(2)
		make_invoice(customer, 100, "2015-06-01")
		doc = frappe.get_doc(
			{
				"doctype": RCV,
				"company": COMPANY,
				"fiscal_year": FY1,
				"status": "Completed",
				"customers": [{"party_type": "Customer", "party": other, "status": "Completed"}],
			}
		)
		doc.insert()
		self.assertEqual(doc.status, "Draft")
		self.assertEqual(doc.customers, [])
		doc.submit()
		clear_queued_jobs()
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Queued")
		process_closing(doc.name)
		rows = frappe.get_all(CHILD, filters={"parent": doc.name}, pluck="party")
		self.assertEqual(rows, [customer])
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Completed")

	def test_job_leaves_a_completed_or_canceled_closing_alone(self):
		customer = self.make_customers(1)[0]
		make_invoice(customer, 100, "2015-06-01")
		doc = make_closing(FY1)
		for status in ("Completed", "Canceled", "Failed", "Draft"):
			frappe.db.set_value(RCV, doc.name, "status", status)
			frappe.db.commit()
			process_closing(doc.name)
			self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), status)
		self.assertFalse(frappe.db.exists(CHILD, {"parent": doc.name}))
		self.assertFalse(frappe.db.exists(RCB, {"receivable_closing_voucher": doc.name}))

	def test_job_that_cannot_start_logs_one_error_and_leaves_the_closing_queued(self):
		doc = make_closing(FY1)
		frappe.db.commit()
		# another connection holds the voucher row, so the job's locking read times out for real
		main, other = frappe.local.db, get_db(user=frappe.conf.db_name)
		frappe.local.db = other
		other.get_value(RCV, doc.name, "status", for_update=True)
		frappe.local.db = main
		frappe.db.sql("set session innodb_lock_wait_timeout=1")
		try:
			process_closing(doc.name)
		finally:
			frappe.db.sql("set session innodb_lock_wait_timeout=50")
			other.rollback()
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Queued")
		logs = frappe.get_all(
			"Error Log",
			filters={"reference_doctype": RCV, "reference_name": doc.name},
			fields=["method", "error"],
		)
		self.assertEqual([log.method for log in logs], ["Receivable Closing Job Failed"])
		self.assertIn(doc.name, logs[0].error)

	def test_cancel_and_retry_are_refused_while_the_job_is_enqueued(self):
		doc = make_closing(FY1)
		frappe.db.set_value(RCV, doc.name, "status", "In Progress")
		self.enqueue_for_real(doc.name)
		self.assertTrue(is_job_running(doc.name))
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc(RCV, doc.name).cancel()
		with self.assertRaises(frappe.ValidationError):
			retry(doc.name)
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "In Progress")

	def test_name_must_be_text_and_retry_leaves_a_timeline_comment(self):
		for method in (retry, is_job_running):
			with self.assertRaises(frappe.ValidationError):
				method(["not", "a", "name"])
		doc = make_closing(FY1)
		frappe.db.set_value(RCV, doc.name, "status", "Failed")
		retry(doc.name)
		clear_queued_jobs()
		comments = frappe.get_all(
			"Comment",
			filters={"reference_doctype": RCV, "reference_name": doc.name, "comment_type": "Comment"},
			pluck="content",
		)
		self.assertEqual(len(comments), 1)
		self.assertIn("Retry", comments[0])

	def test_cutoff_is_set_when_the_job_starts_and_retry_keeps_it(self):
		customer = self.make_customers(1)[0]
		make_invoice(customer, 100, "2015-06-01")
		doc = make_closing(FY1)
		self.assertIsNone(frappe.db.get_value(RCV, doc.name, "payments_up_to"))
		earliest = add_to_date(now_datetime(), minutes=-10)
		process_closing(doc.name)
		cutoff = frappe.db.get_value(RCV, doc.name, "payments_up_to")
		self.assertTrue(earliest <= cutoff <= add_to_date(now_datetime(), minutes=-10))

		frappe.db.set_value(RCV, doc.name, "status", "Failed")
		retry(doc.name)
		clear_queued_jobs()
		process_closing(doc.name)
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Completed")
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "payments_up_to"), cutoff)

	def test_cutoff_field_is_read_only_and_not_copied_to_an_amendment(self):
		field = frappe.get_meta(RCV).get_field("payments_up_to")
		self.assertEqual((field.fieldtype, field.read_only, field.no_copy), ("Datetime", 1, 1))
		self.assertFalse(field.description)

	def enqueue_for_real(self, name):
		"""Put the job on the real queue with no worker, so it stays queued until the test removes it."""
		enqueue(JOB, queue="long", job_id=name, name=name)
		self.queued_jobs = [name]

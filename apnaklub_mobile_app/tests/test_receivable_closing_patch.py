"""The patch that closes the years of Period Closing Vouchers made before the closing existed."""

import contextlib
import io
from unittest.mock import patch

import frappe
from frappe.utils.background_jobs import create_job_id, get_redis_conn, is_job_enqueued
from rq.job import Job

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher import (
	receivable_closing_voucher,
)
from apnaklub_mobile_app.patches.v14_0.create_receivable_closing_for_period_closings import (
	FAILED_TITLE,
	execute,
)
from apnaklub_mobile_app.tests.receivable_closing_utils import (
	COMPANY,
	FUTURE_FY,
	FUTURE_FY_END,
	FUTURE_FY_START,
	FY1,
	FY1_END,
	FY2,
	FY2_END,
	RCB,
	RCV,
	ReceivableClosingTestCase,
	clear_queued_jobs,
	make_closing,
	make_closing_account,
	make_fiscal_year,
	make_invoice,
	make_period_closing,
)

PCV = "Period Closing Voucher"


class TestReceivableClosingPatch(ReceivableClosingTestCase):
	def tearDown(self):
		for name in frappe.get_all(RCV, filters={"company": COMPANY}, pluck="name"):
			with contextlib.suppress(Exception):  # a job only exists when the patch queued one
				Job.fetch(create_job_id(name), connection=get_redis_conn()).delete()
		frappe.db.delete("Error Log", {"method": FAILED_TITLE})
		super().tearDown()

	def make_old_period_closing(self, fiscal_year, posting_date):
		"""A submitted Period Closing Voucher with no closing, as it was before the hook existed."""
		period_closing = make_period_closing(fiscal_year, posting_date)
		clear_queued_jobs()
		frappe.db.delete(RCV, {"company": COMPANY, "fiscal_year": fiscal_year})
		return frappe.get_doc(PCV, period_closing.name)

	def run_patch(self):
		output = io.StringIO()
		with contextlib.redirect_stdout(output):
			execute()
		return output.getvalue()

	def get_closings(self, **filters):
		return frappe.get_all(
			RCV,
			filters={"company": COMPANY, **filters},
			fields=["name", "fiscal_year", "docstatus", "status", "payments_up_to"],
			order_by="name",
		)

	def test_each_year_is_closed_in_order_with_the_period_closing_as_cutoff(self):
		customer = self.make_customers(1)[0]
		make_invoice(customer, 100, "2015-06-01")
		first = self.make_old_period_closing(FY1, FY1_END)
		make_invoice(customer, 50, "2016-06-01")
		second = self.make_old_period_closing(FY2, FY2_END)
		output = self.run_patch()
		closings = self.get_closings()
		self.assertEqual([row.fiscal_year for row in closings], [FY1, FY2])
		self.assertEqual([row.status for row in closings], ["Completed", "Completed"])
		self.assertEqual([row.docstatus for row in closings], [1, 1])
		self.assertEqual([row.payments_up_to for row in closings], [first.creation, second.creation])
		for row in closings:
			self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": row.name}), 1)
		for pcv in (first, second):
			self.assertIn(pcv.name, output)
		self.assertIn("Completed", output)

	def test_no_job_is_queued(self):
		self.make_customers(1)
		self.make_old_period_closing(FY1, FY1_END)
		self.run_patch()
		self.assertEqual(clear_queued_jobs(), [])
		(closing,) = self.get_closings()
		self.assertFalse(is_job_enqueued(closing.name))

	def test_running_it_again_creates_nothing(self):
		self.make_customers(1)
		self.make_old_period_closing(FY1, FY1_END)
		self.run_patch()
		before = self.get_closings()
		output = self.run_patch()
		self.assertEqual(self.get_closings(), before)
		self.assertIn("skipped", output)
		self.assertEqual(clear_queued_jobs(), [])

	def test_a_year_with_a_submitted_or_draft_closing_is_skipped(self):
		self.make_old_period_closing(FY1, FY1_END)
		submitted = make_closing(FY1)
		self.run_patch()
		self.assertEqual([row.name for row in self.get_closings()], [submitted.name])
		self.assertEqual(frappe.db.get_value(RCV, submitted.name, "status"), "Queued")

		frappe.db.delete(RCV, {"company": COMPANY})
		draft = frappe.get_doc({"doctype": RCV, "company": COMPANY, "fiscal_year": FY1}).insert()
		self.run_patch()
		self.assertEqual([(row.name, row.docstatus) for row in self.get_closings()], [(draft.name, 0)])

	def test_a_canceled_closing_does_not_count(self):
		self.make_old_period_closing(FY1, FY1_END)
		canceled = make_closing(FY1)
		canceled.cancel()
		self.run_patch()
		self.assertEqual(
			sorted((row.docstatus, row.status) for row in self.get_closings()),
			[(1, "Completed"), (2, "Canceled")],
		)

	def test_a_year_that_has_not_ended_and_an_unsubmitted_period_closing_are_skipped(self):
		make_fiscal_year(FUTURE_FY, FUTURE_FY_START, FUTURE_FY_END)
		self.make_old_period_closing(FUTURE_FY, FUTURE_FY_START)
		frappe.get_doc(
			{
				"doctype": PCV,
				"transaction_date": FY1_END,
				"posting_date": FY1_END,
				"company": COMPANY,
				"fiscal_year": FY1,
				"closing_account_head": make_closing_account(),
				"remarks": "RCV test",
			}
		).insert()
		output = self.run_patch()
		self.assertEqual(self.get_closings(), [])
		self.assertIn("has not ended", output)

	def test_a_failed_closing_does_not_stop_the_patch(self):
		customer = self.make_customers(1)[0]
		make_invoice(customer, 100, "2015-06-01")
		first = self.make_old_period_closing(FY1, FY1_END)
		second = self.make_old_period_closing(FY2, FY2_END)
		with patch.object(receivable_closing_voucher, "make_closing_entries", side_effect=ValueError("boom")):
			output = self.run_patch()
		failed, *others = self.get_closings()
		self.assertEqual((failed.fiscal_year, failed.status), (FY1, "Failed"))
		self.assertEqual(others, [])
		# the next year of the company waits for the failed closing, and the patch says so
		self.assertIn(first.name, output)
		self.assertIn(second.name, output)
		self.assertIn("Failed", output)
		self.assertTrue(frappe.db.exists("Error Log", {"method": FAILED_TITLE, "reference_name": second.name}))

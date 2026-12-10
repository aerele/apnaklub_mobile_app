"""The patch that closes the years of Period Closing Vouchers made before the closing existed."""

import contextlib
import io
from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime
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
	DEBTORS,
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
	make_payment,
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

	def backdate(self, payment, minutes=60):
		"""Make the ledger entries of the payment older than the cutoff the patch's job sets (now - 10 minutes)."""
		frappe.db.sql(
			"update `tabPayment Ledger Entry` set creation=%s where voucher_no=%s",
			(add_to_date(now_datetime(), minutes=-minutes), payment.name),
		)

	def get_closing_rows(self, closing):
		return {
			(row.party, row.account): row
			for row in frappe.get_all(
				RCB,
				filters={"receivable_closing_voucher": closing},
				fields=["party", "account", "invoiced", "paid", "outstanding"],
			)
		}

	def test_old_closings_are_deleted_and_every_year_is_rebuilt_in_order(self):
		customer = self.make_customers(1)[0]
		make_invoice(customer, 100, "2015-06-01")
		first = self.make_old_period_closing(FY1, FY1_END)
		make_invoice(customer, 50, "2016-06-01")
		second = self.make_old_period_closing(FY2, FY2_END)
		old = make_closing(FY1)
		receivable_closing_voucher.ClosingJob(old.name).run()
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": old.name}), 1)

		output = self.run_patch()
		closings = self.get_closings()
		self.assertFalse(frappe.db.exists(RCV, old.name))
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": old.name}), 0)
		self.assertEqual([row.fiscal_year for row in closings], [FY1, FY2])
		self.assertEqual([row.status for row in closings], ["Completed", "Completed"])
		self.assertEqual([row.docstatus for row in closings], [1, 1])
		for row in closings:
			self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": row.name}), 1)
		for pcv in (first, second):
			self.assertIn(pcv.name, output)
		self.assertIn("deleted the old", output)
		self.assertIn("Completed", output)

	def test_payments_up_to_is_set_by_the_job_near_now_not_by_the_period_closing(self):
		self.make_customers(1)
		period_closing = self.make_old_period_closing(FY1, FY1_END)
		before = now_datetime()
		self.run_patch()
		after = now_datetime()
		(closing,) = self.get_closings()
		# the job's cutoff is its start minus 10 minutes, which is before the period closing was created
		self.assertGreaterEqual(closing.payments_up_to, add_to_date(before, minutes=-10, seconds=-1))
		self.assertLessEqual(closing.payments_up_to, add_to_date(after, minutes=-10))
		self.assertLess(closing.payments_up_to, period_closing.creation)

	def test_a_payment_made_after_the_year_end_before_the_patch_is_in_the_closing(self):
		old, recent = self.make_customers(2)
		old_payment = make_payment(make_invoice(old, 100, "2015-06-01"), "2016-05-01", 40)
		self.backdate(old_payment)
		# a payment made after the job's cutoff is not in the closing: the report reads it from the ledger
		make_payment(make_invoice(recent, 100, "2015-06-01"), "2016-05-01", 40)
		self.make_old_period_closing(FY1, FY1_END)
		self.run_patch()

		(closing,) = self.get_closings()
		rows = self.get_closing_rows(closing.name)
		self.assertEqual((rows[(old, DEBTORS)].paid, rows[(old, DEBTORS)].outstanding), (40, 60))
		self.assertEqual((rows[(recent, DEBTORS)].paid, rows[(recent, DEBTORS)].outstanding), (0, 100))

	def test_no_job_is_queued(self):
		self.make_customers(1)
		self.make_old_period_closing(FY1, FY1_END)
		self.run_patch()
		self.assertEqual(clear_queued_jobs(), [])
		(closing,) = self.get_closings()
		self.assertFalse(is_job_enqueued(closing.name))

	def test_running_it_again_rebuilds_ending_with_one_completed_closing_per_year(self):
		customer = self.make_customers(1)[0]
		make_invoice(customer, 100, "2015-06-01")
		self.make_old_period_closing(FY1, FY1_END)
		self.make_old_period_closing(FY2, FY2_END)
		self.run_patch()
		first_run = {row.name for row in self.get_closings()}
		output = self.run_patch()

		closings = self.get_closings()
		self.assertEqual([row.fiscal_year for row in closings], [FY1, FY2])
		self.assertEqual([(row.docstatus, row.status) for row in closings], [(1, "Completed")] * 2)
		self.assertFalse(first_run & {row.name for row in closings})
		self.assertEqual(frappe.db.count(RCB, {"company": COMPANY}), 2)
		self.assertNotIn("skipped", output)
		self.assertEqual(clear_queued_jobs(), [])

	def test_a_submitted_or_draft_closing_of_a_year_is_replaced(self):
		self.make_customers(1)
		self.make_old_period_closing(FY1, FY1_END)
		submitted = make_closing(FY1)
		self.run_patch()
		(closing,) = self.get_closings()
		self.assertNotEqual(closing.name, submitted.name)
		self.assertEqual((closing.docstatus, closing.status), (1, "Completed"))

		frappe.db.delete(RCV, {"company": COMPANY})
		draft = frappe.get_doc({"doctype": RCV, "company": COMPANY, "fiscal_year": FY1}).insert()
		self.run_patch()
		(closing,) = self.get_closings()
		self.assertNotEqual(closing.name, draft.name)
		self.assertEqual((closing.docstatus, closing.status), (1, "Completed"))

	def test_a_canceled_closing_is_deleted_too(self):
		self.make_customers(1)
		self.make_old_period_closing(FY1, FY1_END)
		canceled = make_closing(FY1)
		canceled.cancel()
		self.run_patch()
		self.assertFalse(frappe.db.exists(RCV, canceled.name))
		self.assertEqual([(row.docstatus, row.status) for row in self.get_closings()], [(1, "Completed")])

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
		self.assertTrue(
			frappe.db.exists("Error Log", {"method": FAILED_TITLE, "reference_name": second.name})
		)

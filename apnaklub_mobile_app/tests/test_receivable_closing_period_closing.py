"""Submitting a Period Closing Voucher closes the year's receivables too, and never blocks the submit."""

from unittest.mock import patch

import frappe

from apnaklub_mobile_app.apnaklub_mobile_app.doc_events.period_closing_voucher import FAILED_TITLE
from apnaklub_mobile_app.tests.receivable_closing_utils import (
	COMPANY,
	FUTURE_FY,
	FUTURE_FY_END,
	FUTURE_FY_START,
	FY1,
	FY1_END,
	FY2,
	FY2_END,
	RCV,
	ReceivableClosingTestCase,
	clear_queued_jobs,
	make_closing,
	make_fiscal_year,
	make_period_closing,
)

PCV = "Period Closing Voucher"


class TestReceivableClosingOnPeriodClosing(ReceivableClosingTestCase):
	def tearDown(self):
		frappe.db.delete("Error Log", {"method": FAILED_TITLE})
		super().tearDown()

	def get_closings(self, fiscal_year, docstatus=None):
		filters = {"company": COMPANY, "fiscal_year": fiscal_year}
		if docstatus is not None:
			filters["docstatus"] = docstatus
		return frappe.get_all(RCV, filters=filters, fields=["name", "docstatus", "status"])

	def test_submit_creates_and_submits_a_closing_and_queues_its_job(self):
		pcv = make_period_closing(FY1, FY1_END)
		closings = self.get_closings(FY1)
		self.assertEqual([(row.docstatus, row.status) for row in closings], [(1, "Queued")])
		self.assertEqual(clear_queued_jobs(), [closings[0].name])
		self.assertEqual(frappe.db.get_value(PCV, pcv.name, "docstatus"), 1)

	def test_an_existing_closing_of_the_year_is_left_alone(self):
		existing = make_closing(FY1)
		make_period_closing(FY1, FY1_END)
		self.assertEqual([row.name for row in self.get_closings(FY1)], [existing.name])
		self.assertEqual(clear_queued_jobs(), [])
		self.assertEqual(frappe.get_all("Error Log", filters={"method": FAILED_TITLE}), [])

	def test_a_draft_closing_of_the_year_is_left_alone(self):
		draft = frappe.get_doc({"doctype": RCV, "company": COMPANY, "fiscal_year": FY1}).insert()
		make_period_closing(FY1, FY1_END)
		self.assertEqual([(row.name, row.docstatus) for row in self.get_closings(FY1)], [(draft.name, 0)])
		self.assertEqual(clear_queued_jobs(), [])

	def test_a_canceled_closing_does_not_count(self):
		old = make_closing(FY1)
		old.cancel()
		make_period_closing(FY1, FY1_END)
		self.assertEqual(len(self.get_closings(FY1, docstatus=1)), 1)
		self.assertEqual(len(self.get_closings(FY1, docstatus=2)), 1)
		clear_queued_jobs()

	def test_year_not_ended_fails_open_with_a_log_and_a_message(self):
		make_fiscal_year(FUTURE_FY, FUTURE_FY_START, FUTURE_FY_END)
		frappe.clear_messages()
		pcv = make_period_closing(FUTURE_FY, FUTURE_FY_START)
		self.assertEqual(frappe.db.get_value(PCV, pcv.name, "docstatus"), 1)
		self.assertEqual(self.get_closings(FUTURE_FY), [])
		self.assertEqual(clear_queued_jobs(), [])
		logs = frappe.get_all(
			"Error Log",
			filters={"method": FAILED_TITLE},
			fields=["reference_doctype", "reference_name", "error"],
		)
		self.assertEqual([(log.reference_doctype, log.reference_name) for log in logs], [(PCV, pcv.name)])
		self.assertIn("has not ended yet", logs[0].error)
		text = " ".join(message["message"] for message in frappe.get_message_log())
		self.assertIn(pcv.name, text)
		self.assertIn("has not ended yet", text)
		self.assertIn("manually", text)

	def test_a_failure_after_the_draft_was_saved_leaves_no_draft_behind(self):
		# the first closing is unfinished, so the second one saves as a draft and then refuses to submit
		first = make_closing(FY1)
		pcv = make_period_closing(FY2, FY2_END)
		self.assertEqual(frappe.db.get_value(PCV, pcv.name, "docstatus"), 1)
		self.assertEqual(self.get_closings(FY2), [])
		self.assertEqual(frappe.db.get_value(RCV, first.name, "status"), "Queued")
		self.assertEqual(clear_queued_jobs(), [])
		self.assertTrue(frappe.db.exists("Error Log", {"method": FAILED_TITLE, "reference_name": pcv.name}))

	def test_a_deadlock_fails_the_submit_because_the_voucher_was_undone_too(self):
		hook = "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.period_closing_voucher.create_and_submit_closing"
		with patch(hook, side_effect=frappe.QueryDeadlockError("deadlock")):
			self.assertRaises(frappe.QueryDeadlockError, make_period_closing, FY1, FY1_END)
		self.assertFalse(frappe.db.exists("Error Log", {"method": FAILED_TITLE}))

	def test_cancelling_the_period_closing_leaves_the_closing_alone(self):
		pcv = make_period_closing(FY1, FY1_END)
		clear_queued_jobs()
		closing = self.get_closings(FY1)[0]
		frappe.get_doc(PCV, pcv.name).cancel()
		self.assertEqual(
			[(row.name, row.docstatus, row.status) for row in self.get_closings(FY1)],
			[(closing.name, 1, "Queued")],
		)

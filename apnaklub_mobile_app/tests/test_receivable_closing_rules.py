"""Receivable Closing Voucher rules: dates per closing type, one closing at a time, cancel and retry."""

from unittest.mock import patch

import frappe
from frappe.utils import get_last_day, nowdate

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	is_job_running,
	plan,
	retry,
	run_batch,
)
from apnaklub_mobile_app.tests.receivable_closing_utils import (
	COMPANY,
	FY1,
	FY1_END,
	RCB,
	RCV,
	ReceivableClosingTestCase,
	make_closing,
	make_invoice,
)

MODULE = (
	"apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher"
)


def new_closing(**values):
	return frappe.get_doc({"doctype": RCV, "company": COMPANY, "closing_date": FY1_END, **values})


class TestReceivableClosingRules(ReceivableClosingTestCase):
	def test_a_monthly_closing_must_be_on_a_month_end(self):
		with self.assertRaisesRegex(frappe.ValidationError, "month end"):
			new_closing(closing_date="2015-06-15").insert()
		self.assertEqual(new_closing(closing_date="2015-06-30").insert().closing_date, "2015-06-30")

	def test_a_yearly_closing_is_on_its_fiscal_year_end(self):
		doc = new_closing(closing_type="Yearly", fiscal_year=FY1, closing_date="2015-06-30").insert()
		self.assertEqual(str(doc.closing_date), FY1_END)
		with self.assertRaisesRegex(frappe.ValidationError, "Fiscal Year"):
			new_closing(closing_type="Yearly", closing_date="2015-06-30").insert()

	def test_today_or_a_later_date_is_refused(self):
		month_end = get_last_day(nowdate())
		with self.assertRaisesRegex(frappe.ValidationError, "before today"):
			new_closing(closing_date=month_end).insert()

	def test_one_closing_of_each_type_per_date(self):
		make_closing(run=False)
		with self.assertRaisesRegex(frappe.ValidationError, "already a Monthly closing"):
			new_closing().insert()
		# a Yearly closing on the same date is another record
		yearly = new_closing(closing_type="Yearly", fiscal_year=FY1).insert()
		self.assertEqual(str(yearly.closing_date), FY1_END)

	def test_a_second_closing_waits_for_the_unfinished_one(self):
		first = make_closing("2015-05-31", run=False)
		with self.assertRaisesRegex(frappe.ValidationError, "is still"):
			new_closing(closing_date="2015-06-30").insert().submit()
		frappe.db.set_value(RCV, first.name, "status", "Failed")
		with self.assertRaisesRegex(frappe.ValidationError, "has Failed"):
			new_closing(closing_date="2015-07-31").insert().submit()

	def test_status_batches_and_build_fields_sent_by_the_client_are_ignored(self):
		doc = new_closing(
			status="Completed",
			ledger_as_of="2015-01-01 00:00:00",
			auto_created=1,
			batches=[{"from_party": "A", "to_party": "B", "status": "Completed"}],
		).insert()
		self.assertEqual(
			(doc.status, doc.ledger_as_of, doc.auto_created, doc.batches), ("Draft", None, 0, [])
		)

	def test_cancel_deletes_the_stored_vouchers(self):
		(customer,) = self.make_customers(1)
		make_invoice(customer, 100, "2015-06-01")
		closing = make_closing()
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": closing.name}), 1)
		closing.cancel()
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": closing.name}), 0)
		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "Canceled")

	def test_a_closing_cannot_be_cancelled_while_another_is_built_from_it(self):
		(customer,) = self.make_customers(1)
		make_invoice(customer, 100, "2015-06-01")
		first = make_closing("2015-06-30")
		second = make_closing("2015-07-31", run=False)
		plan(second.name, enqueue=False)
		self.assertEqual(frappe.db.get_value(RCV, second.name, "previous_closing"), first.name)
		with self.assertRaisesRegex(frappe.ValidationError, "being built from"):
			first.cancel()

	def test_a_batch_fails_when_its_previous_closing_was_cancelled(self):
		(customer,) = self.make_customers(1)
		make_invoice(customer, 100, "2015-06-01")
		first = make_closing("2015-06-30")
		second = make_closing("2015-07-31", run=False)
		(batch,) = plan(second.name, enqueue=False)
		# cancelled behind the check, as by a direct database change
		frappe.db.set_value(RCV, first.name, {"docstatus": 2, "status": "Canceled"})
		frappe.db.commit()  # nosemgrep
		run_batch(second.name, batch)
		self.assertEqual(frappe.db.get_value(RCV, second.name, "status"), "Failed")
		self.assertTrue(
			frappe.db.exists(
				"Error Log", {"reference_name": second.name, "error": ("like", "%no longer completed%")}
			)
		)

	def test_retry_requeues_only_unfinished_batches_and_refuses_a_running_closing(self):
		customers = self.make_customers(3)
		for customer in customers:
			make_invoice(customer, 100, "2015-06-01")
		closing = make_closing(run=False)
		with patch(f"{MODULE}.BATCH_SIZE", 1):
			batches = plan(closing.name, enqueue=False)
		with (
			patch(f"{MODULE}.enqueue_batch") as enqueue,
			patch(f"{MODULE}.is_job_enqueued", return_value=True),
		):
			self.assertTrue(is_job_running(closing.name))
			with self.assertRaisesRegex(frappe.ValidationError, "cannot be retried"):
				retry(closing.name)
		run_batch(closing.name, batches[0])
		frappe.db.set_value("Receivable Closing Batch", batches[1], "status", "Failed")
		frappe.db.commit()  # nosemgrep
		with (
			patch(f"{MODULE}.enqueue_batch") as enqueue,
			patch(f"{MODULE}.is_job_enqueued", return_value=False),
		):
			self.assertEqual(retry(closing.name), "In Progress")
		self.assertEqual([call.args[1] for call in enqueue.call_args_list], batches[1:])
		for batch in batches[1:]:
			run_batch(closing.name, batch)
		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "Completed")
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": closing.name}), 3)

	def test_retry_of_a_closing_stuck_before_planning_plans_it_again(self):
		closing = make_closing(run=False)
		with (
			patch(f"{MODULE}.enqueue_planning") as enqueue,
			patch(f"{MODULE}.is_job_enqueued", return_value=False),
		):
			self.assertEqual(retry(closing.name), "Queued")
		enqueue.assert_called_once_with(closing.name)

	def test_a_job_leaves_a_closing_that_is_not_queued_alone(self):
		closing = make_closing(run=False)
		frappe.db.set_value(RCV, closing.name, "status", "In Progress")
		frappe.db.commit()  # nosemgrep
		self.assertEqual(plan(closing.name, enqueue=False), [])
		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "In Progress")

"""Which closings are made and when: Yearly ones from Period Closing Vouchers, Monthly ones after the last year."""

from unittest.mock import patch

import frappe
from frappe.utils import getdate

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	create_monthly_closings,
	get_due_closings,
	get_month_end_to_close,
	on_period_closing_submit,
	retry,
	run_batch,
	run_closing,
)
from apnaklub_mobile_app.tests.receivable_closing_utils import (
	COMPANY,
	FY1,
	RCB,
	RCV,
	ReceivableClosingTestCase,
	make_closing,
	make_invoice,
	make_payment,
	make_period_closing,
)

SETTINGS = ("use_monthly_receivable_closing", "use_yearly_receivable_closing")
MODULE = (
	"apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher"
)
TODAY = "2016-08-10"


def closings():
	rows = frappe.get_all(
		RCV,
		filters={"company": COMPANY, "docstatus": 1},
		fields=["name", "closing_date", "closing_type", "status", "previous_closing"],
		order_by="closing_date, closing_type desc",
	)
	dates = {row.name: str(row.closing_date) for row in rows}
	return [
		(str(row.closing_date), row.closing_type, row.status, dates.get(row.previous_closing)) for row in rows
	]


def restore_setting(values):
	for field, value in zip(SETTINGS, values, strict=True):
		frappe.db.set_single_value("Apnaklub Settings", field, value)
	# tearDown commits what a test changed, so the old value is committed too
	frappe.db.commit()  # nosemgrep


class TestReceivableClosingSchedule(ReceivableClosingTestCase):
	def setUp(self):
		patcher = patch(f"{MODULE}.nowdate", return_value=TODAY)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.set_enabled(1)

	def set_enabled(self, monthly, yearly=None):
		saved = [frappe.db.get_single_value("Apnaklub Settings", field) for field in SETTINGS]
		for field, value in zip(SETTINGS, (monthly, monthly if yearly is None else yearly), strict=True):
			frappe.db.set_single_value("Apnaklub Settings", field, value)
		self.addCleanup(restore_setting, saved)

	def run_chain(self, start):
		"""Run every closing the chain makes, as the background jobs would, oldest first."""
		queued = []
		with patch(f"{MODULE}.enqueue_planning", side_effect=queued.append):
			start()
			while queued:
				run_closing(queued.pop(0))

	def test_a_month_end_is_due_a_few_days_after_it(self):
		self.assertEqual(get_month_end_to_close("2016-08-03"), getdate("2016-06-30"))
		self.assertEqual(get_month_end_to_close("2016-08-04"), getdate("2016-07-31"))
		self.assertEqual(get_month_end_to_close("2016-08-31"), getdate("2016-07-31"))

	def test_due_closings_are_each_ended_year_then_each_month_after_the_last(self):
		(customer,) = self.make_customers(1)
		make_invoice(customer, 100, "2015-06-01")
		self.assertEqual(
			get_due_closings(COMPANY),
			[
				(getdate("2016-03-31"), "Yearly", FY1),
				(getdate("2016-04-30"), "Monthly", None),
				(getdate("2016-05-31"), "Monthly", None),
				(getdate("2016-06-30"), "Monthly", None),
				(getdate("2016-07-31"), "Monthly", None),
			],
		)
		make_closing("2016-05-31")
		self.assertNotIn((getdate("2016-05-31"), "Monthly", None), get_due_closings(COMPANY))

	def test_a_company_with_no_customer_entries_gets_no_closing(self):
		self.assertEqual(get_due_closings(COMPANY), [])
		self.run_chain(create_monthly_closings)
		self.assertEqual(closings(), [])

	def test_a_period_closing_makes_the_year_and_the_months_after_it_one_by_one(self):
		(customer,) = self.make_customers(1)
		invoice = make_invoice(customer, 1000, "2015-06-01")
		pcv = make_period_closing(FY1, "2016-03-31")
		make_payment(invoice, "2016-05-10", 300)
		make_payment(invoice, "2016-07-10", 200)

		def start():
			# run the job the Period Closing Voucher queues here
			with patch(
				f"{MODULE}.frappe.enqueue",
				side_effect=lambda method, **kw: frappe.get_attr(method)(kw["company"]),
			):
				on_period_closing_submit(pcv)

		self.run_chain(start)

		self.assertEqual(
			closings(),
			[
				("2016-03-31", "Yearly", "Completed", None),
				("2016-04-30", "Monthly", "Completed", "2016-03-31"),
				("2016-05-31", "Monthly", "Completed", "2016-04-30"),
				("2016-06-30", "Monthly", "Completed", "2016-05-31"),
				("2016-07-31", "Monthly", "Completed", "2016-06-30"),
			],
		)
		outstanding = frappe.get_all(
			RCB, filters={"company": COMPANY}, fields=["closing_date", "outstanding"], order_by="closing_date"
		)
		self.assertEqual([row.outstanding for row in outstanding], [1000, 1000, 700, 700, 500])
		self.assertTrue(all(frappe.get_all(RCV, filters={"company": COMPANY}, pluck="auto_created")))
		# nothing more is due until the next month end is
		self.assertEqual(get_due_closings(COMPANY), [])

	def test_the_daily_job_waits_for_an_unfinished_closing_then_carries_on(self):
		(customer,) = self.make_customers(1)
		make_invoice(customer, 100, "2015-06-01")
		stuck = make_closing("2016-04-30", run=False)
		self.run_chain(create_monthly_closings)
		self.assertEqual([row[0] for row in closings()], ["2016-04-30"])

		run_closing(stuck.name)
		self.run_chain(create_monthly_closings)
		# the manual closing does not chain: the daily job makes the oldest missing one, which then chains
		self.assertEqual(
			[row[:2] for row in closings()],
			[
				("2016-03-31", "Yearly"),
				("2016-04-30", "Monthly"),
				("2016-05-31", "Monthly"),
				("2016-06-30", "Monthly"),
				("2016-07-31", "Monthly"),
			],
		)

	def test_a_failed_closing_stops_the_chain_until_it_is_retried(self):
		(customer,) = self.make_customers(1)
		make_invoice(customer, 100, "2016-01-10")
		with patch(f"{MODULE}.insert_balances", side_effect=frappe.ValidationError("boom")):
			self.run_chain(create_monthly_closings)
		self.assertEqual(closings(), [("2016-03-31", "Yearly", "Failed", None)])
		self.run_chain(create_monthly_closings)
		self.assertEqual(len(closings()), 1)

		batches = []
		with patch(f"{MODULE}.enqueue_batch", side_effect=lambda name, batch: batches.append((name, batch))):
			retry(frappe.get_all(RCV, filters={"company": COMPANY}, pluck="name")[0])
		self.run_chain(lambda: [run_batch(name, batch) for name, batch in batches])
		self.assertEqual(len(closings()), 5)
		self.assertEqual({row[2] for row in closings()}, {"Completed"})

	def test_nothing_is_made_until_the_setting_is_ticked_and_ticking_it_starts_the_closings(self):
		(customer,) = self.make_customers(1)
		make_invoice(customer, 100, "2015-06-01")
		self.set_enabled(0)
		pcv = make_period_closing(FY1, "2016-03-31")
		with patch(f"{MODULE}.frappe.enqueue") as enqueue:
			on_period_closing_submit(pcv)
		enqueue.assert_not_called()
		self.run_chain(create_monthly_closings)
		self.assertEqual(closings(), [])

		settings = frappe.get_single("Apnaklub Settings")
		settings.use_monthly_receivable_closing = 1
		settings.use_yearly_receivable_closing = 1
		with patch("frappe.enqueue") as enqueue:
			settings.save()
		enqueue.assert_called_once()
		self.assertTrue(enqueue.call_args.args[0].endswith(".create_monthly_closings"))
		self.run_chain(create_monthly_closings)
		self.assertEqual(
			[row[:2] for row in closings()][:2], [("2016-03-31", "Yearly"), ("2016-04-30", "Monthly")]
		)

	def test_monthly_only_closes_every_month_from_the_first_entry_and_no_year(self):
		(customer,) = self.make_customers(1)
		make_invoice(customer, 100, "2016-01-10")
		self.set_enabled(1, 0)
		due = get_due_closings(COMPANY)
		self.assertEqual({row[1] for row in due}, {"Monthly"})
		self.assertEqual((due[0][0], due[-1][0]), (getdate("2016-01-31"), getdate("2016-07-31")))
		self.assertEqual(len(due), 7)

	def test_yearly_only_closes_each_ended_year_and_no_month(self):
		(customer,) = self.make_customers(1)
		make_invoice(customer, 100, "2016-01-10")
		self.set_enabled(0, 1)
		self.assertEqual(get_due_closings(COMPANY), [(getdate("2016-03-31"), "Yearly", FY1)])
		pcv = make_period_closing(FY1, "2016-03-31")
		with patch(f"{MODULE}.frappe.enqueue") as enqueue:
			on_period_closing_submit(pcv)
		enqueue.assert_called_once()

		self.set_enabled(1, 0)
		with patch(f"{MODULE}.frappe.enqueue") as enqueue:
			on_period_closing_submit(pcv)
		enqueue.assert_not_called()

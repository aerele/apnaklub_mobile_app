"""Receivable Closing jobs: batches, and closings built from the one before equal the whole ledger."""

from unittest.mock import patch

import frappe
from frappe.utils import flt

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	plan,
	repair_advance_links,
	run_batch,
)
from apnaklub_mobile_app.apnaklub_mobile_app.report.accounts_receivable_with_closing_balance.closing_balances import (
	ClosingReceivablePayableReport,
)
from apnaklub_mobile_app.tests.receivable_closing_utils import (
	COMPANY,
	DEBTORS_2,
	RCB,
	RCV,
	ReceivableClosingTestCase,
	make_advance,
	make_closing,
	make_credit_note,
	make_invoice,
	make_payment,
	make_pos_invoice,
	make_return,
	make_split_payment,
	reconcile,
)

MODULE = (
	"apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher"
)
BATCH = "Receivable Closing Batch"
AMOUNTS = ("invoiced", "paid", "credit_note", "outstanding")


def stored(closing):
	"""The stored vouchers of a closing, with their amounts to the cent."""
	return {
		(row.party, row.account, row.voucher_type, row.voucher_no): tuple(
			flt(row[field], 2) for field in AMOUNTS
		)
		for row in frappe.get_all(RCB, filters={"receivable_closing_voucher": closing.name}, fields=["*"])
	}


def from_whole_ledger(closing_date):
	"""What a closing on the date stores when it reads the whole ledger, with no closing before it."""
	report = ClosingReceivablePayableReport({"company": COMPANY, "report_date": closing_date})
	return {
		(row.party, row.party_account, row.voucher_type, row.voucher_no): tuple(
			flt(row[field], 2) for field in AMOUNTS
		)
		for row in report.get_open_vouchers()
	}


class TestReceivableClosingJob(ReceivableClosingTestCase):
	def test_customers_are_split_into_contiguous_batches_that_together_store_everything(self):
		customers = self.make_customers(5)
		for customer in customers:
			make_invoice(customer, 100, "2015-06-01")
		closing = make_closing(run=False)
		with patch(f"{MODULE}.BATCH_SIZE", 2):
			batches = plan(closing.name, enqueue=False)
		rows = frappe.get_all(
			BATCH, filters={"parent": closing.name}, fields=["from_party", "to_party"], order_by="idx"
		)
		self.assertEqual(
			[(row.from_party, row.to_party) for row in rows],
			[(None, customers[1]), (customers[1], customers[3]), (customers[3], None)],
		)
		for batch in reversed(batches):
			self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "In Progress")
			run_batch(closing.name, batch)
		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "Completed")
		self.assertEqual(
			frappe.get_all(BATCH, filters={"parent": closing.name}, pluck="parties", order_by="idx"),
			[2, 2, 1],
		)
		self.assertEqual(stored(closing), from_whole_ledger(closing.closing_date))

	def test_a_batch_run_twice_stores_its_vouchers_once(self):
		(customer,) = self.make_customers(1)
		make_invoice(customer, 100, "2015-06-01")
		closing = make_closing(run=False)
		(batch,) = plan(closing.name, enqueue=False)
		run_batch(closing.name, batch)
		frappe.db.set_value(BATCH, batch, "status", "Pending")
		frappe.db.set_value(RCV, closing.name, "status", "In Progress")
		frappe.db.commit()  # nosemgrep
		run_batch(closing.name, batch)
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": closing.name}), 1)

	def test_a_failing_batch_fails_the_closing_and_leaves_the_others_stored(self):
		customers = self.make_customers(2)
		for customer in customers:
			make_invoice(customer, 100, "2015-06-01")
		closing = make_closing(run=False)
		with patch(f"{MODULE}.BATCH_SIZE", 1):
			first, second = plan(closing.name, enqueue=False)
		run_batch(closing.name, first)
		with patch(f"{MODULE}.insert_balances", side_effect=frappe.ValidationError("boom")):
			run_batch(closing.name, second)
		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "Failed")
		self.assertEqual(frappe.db.get_value(BATCH, second, "status"), "Failed")
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": closing.name}), 1)
		self.assertTrue(frappe.db.exists("Error Log", {"reference_name": closing.name}))

	def test_a_closing_with_no_customers_completes_empty(self):
		closing = make_closing()
		self.assertEqual((closing.status, len(closing.batches)), ("Completed", 0))

	def test_a_chain_of_monthly_closings_equals_the_whole_ledger_on_every_month_end(self):
		a, b, c, d, e = self.make_customers(5)
		invoice_a = make_invoice(a, 1000, "2015-04-05")
		make_payment(invoice_a, "2015-04-20", 300)
		invoice_b = make_invoice(b, 500, "2015-04-10", account=DEBTORS_2)
		invoice_c = make_invoice(c, 800, "2015-04-12")
		make_credit_note(d, 60, "2015-04-15")
		make_pos_invoice(e, 400, 250, "2015-04-18")
		april = make_closing("2015-04-30")
		self.assertEqual(stored(april), from_whole_ledger("2015-04-30"))

		# May: payments and returns of April invoices, a split payment, an advance and a new invoice
		make_payment(invoice_b, "2015-05-03")
		make_return(invoice_c, 100, "2015-05-04")
		invoice_e = make_invoice(e, 150, "2015-05-06")
		make_split_payment([(invoice_a, 200), (make_invoice(a, 90, "2015-05-06"), 50)], "2015-05-07")
		make_advance(d, 90, "2015-05-08")
		# changed after April was read: a back-dated April invoice, and an April payment cancelled
		make_invoice(b, 70, "2015-04-28")
		late_payment = make_payment(invoice_c, "2015-04-29", 100)
		may = make_closing("2015-05-31")
		self.assertEqual(may.previous_closing, april.name)
		self.assertEqual(stored(may), from_whole_ledger("2015-05-31"))

		# June: changes to April and May entries after May was read
		late_payment.cancel()
		make_return(invoice_e, 20, "2015-05-30")
		june = make_closing("2015-06-30")
		self.assertEqual(june.previous_closing, may.name)
		self.assertEqual(stored(june), from_whole_ledger("2015-06-30"))
		# the earlier closings still hold their own dates' vouchers as read then
		self.assertNotEqual(stored(may), stored(june))

	def test_a_yearly_closing_is_built_from_the_monthly_one_before_it(self):
		(customer,) = self.make_customers(1)
		invoice = make_invoice(customer, 1000, "2015-06-01")
		monthly = make_closing("2016-02-29")
		make_payment(invoice, "2016-03-10", 400)
		yearly = make_closing("2016-03-31", closing_type="Yearly", fiscal_year="_RCV FY1")
		self.assertEqual(yearly.previous_closing, monthly.name)
		self.assertEqual(stored(yearly), from_whole_ledger("2016-03-31"))

	def test_a_closing_from_one_before_a_late_link_equals_the_whole_ledger(self):
		(customer,) = self.make_customers(1)
		advance = make_advance(customer, 300, "2015-06-10")
		reconcile(advance, make_invoice(customer, 300, "2015-07-05"))
		june = make_closing("2015-06-30")
		july = make_closing("2015-07-31")

		self.assertEqual(stored(june), from_whole_ledger("2015-06-30"))
		self.assertEqual(stored(july), from_whole_ledger("2015-07-31"))
		self.assertEqual(stored(july), {})

	def test_repair_corrects_closings_built_with_a_late_link_left_on_the_payment(self):
		a, b = self.make_customers(2)
		advance = make_advance(a, 300, "2015-06-10")
		reconcile(advance, make_invoice(a, 300, "2015-07-05"))
		make_invoice(b, 100, "2015-06-05")
		with patch.object(ClosingReceivablePayableReport, "move_advance_links"):
			june = make_closing("2015-06-30")
			july = make_closing("2015-07-31")
			august = make_closing("2015-08-31")
		self.assertNotEqual(stored(july), from_whole_ledger("2015-07-31"))

		repair_advance_links(COMPANY)

		for closing, date in ((june, "2015-06-30"), (july, "2015-07-31"), (august, "2015-08-31")):
			self.assertEqual(stored(closing), from_whole_ledger(date))
		repaired = [stored(closing) for closing in (june, july, august)]
		repair_advance_links(COMPANY)
		self.assertEqual([stored(closing) for closing in (june, july, august)], repaired)

	def test_repair_leaves_customers_without_a_late_link_alone(self):
		(customer,) = self.make_customers(1)
		make_invoice(customer, 100, "2015-06-05")
		closing = make_closing("2015-06-30")
		names = frappe.get_all(RCB, {"receivable_closing_voucher": closing.name}, pluck="name")

		repair_advance_links(COMPANY)

		self.assertEqual(
			frappe.get_all(RCB, {"receivable_closing_voucher": closing.name}, pluck="name"), names
		)

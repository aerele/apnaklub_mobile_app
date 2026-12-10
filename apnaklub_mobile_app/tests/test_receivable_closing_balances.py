"""Receivable Closing Balance figures: equal to the core Accounts Receivable report, in any closing order."""

from contextlib import nullcontext
from unittest.mock import patch

import frappe
from erpnext.accounts.report.accounts_receivable.accounts_receivable import execute as core_receivable
from frappe.utils import flt, getdate, now_datetime, nowdate

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_balance.receivable_closing_balance import (
	get_open_vouchers,
)
from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	ClosingJob,
	process_closing,
)
from apnaklub_mobile_app.apnaklub_mobile_app.report.accounts_receivable_with_closing_balance.accounts_receivable_with_closing_balance import (
	execute,
)
from apnaklub_mobile_app.tests.receivable_closing_utils import (
	COMPANY,
	DEBTORS,
	DEBTORS_2,
	DEBTORS_USD,
	FY1,
	FY1_END,
	FY2,
	FY2_END,
	FY2_START,
	FY3,
	FY3_END,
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
)

SETTING = "use_receivable_closing_in_ar_report"
FIELDS = (
	"invoiced",
	"paid",
	"credit_note",
	"outstanding",
	"invoiced_in_account_currency",
	"paid_in_account_currency",
	"credit_note_in_account_currency",
	"outstanding_in_account_currency",
)
MAIN_FIELDS = ("invoiced", "paid", "credit_note", "outstanding")


class TestReceivableClosingBalances(ReceivableClosingTestCase):
	def test_closing_matches_the_core_accounts_receivable_report(self):
		customers = self.make_customers(10)
		self.make_year_one_documents(customers)
		closing = self.close(FY1)

		closed = closing_totals(closing.name)
		core = core_totals(FY1_END)
		# every column agrees per party and account, and so do the totals
		self.assertEqual(closed, core)
		for field in FIELDS:
			self.assertEqual(
				flt(sum(values[field] for values in closed.values()), 2),
				flt(sum(values[field] for values in core.values()), 2),
				field,
			)

	def test_every_voucher_the_closing_used_equals_the_core_row(self):
		customers = self.make_customers(10)
		self.make_year_one_documents(customers)
		core_rows = {
			(row["party"], row["party_account"], row["voucher_type"], row["voucher_no"]): row
			for row in core_receivable(core_filters(FY1_END))[1]
		}
		used = {}
		for customer in customers:
			for row in get_open_vouchers(COMPANY, customer, getdate(FY1_END)):
				used[(row.party, row.account, row.voucher_type, row.voucher_no)] = row
		# the same vouchers, and on all four amount columns and both currencies the same figures
		self.assertEqual(set(used), set(core_rows))
		for key, row in used.items():
			for field in FIELDS:
				self.assertEqual(flt(row[field], 2), flt(core_rows[key][field], 2), f"{key} {field}")
		# summed per party and account they are what the closing stores
		closed = closing_totals(self.close(FY1).name)
		for (party, account), values in closed.items():
			for field in FIELDS:
				total = sum(row[field] for key, row in used.items() if key[:2] == (party, account))
				self.assertEqual(flt(total, 2), values[field], f"{party} {account} {field}")

	def test_renaming_a_customer_after_a_closing_renames_its_rows(self):
		customer, other = self.make_customers(2)
		make_invoice(customer, 100, "2015-06-01")
		make_invoice(other, 70, "2015-06-01")
		# a running site cached the distinct party types of the closing tables while they were empty
		for doctype in (RCB, "Receivable Closing Customer"):
			frappe.cache().set_value(f"dynamic_link_map::{doctype}::party_type", [])
		closing = self.close(FY1)

		new_name = "_RCV Customer Renamed"
		frappe.local.dynamic_link_map = None  # a new request builds it again
		frappe.rename_doc("Customer", customer, new_name, force=True)
		try:
			for doctype, filters in (
				(RCB, {"receivable_closing_voucher": closing.name}),
				("Receivable Closing Customer", {"parent": closing.name}),
			):
				parties = frappe.get_all(doctype, filters=filters, pluck="party")
				self.assertCountEqual(parties, [new_name, other], doctype)
			self.assertEqual(frappe.db.get_value(RCB, {"party": new_name}, "outstanding"), 100)

			rows = with_closing_report(FY1_END)
			self.assertEqual(
				[row.get("closing_voucher") for row in rows if row.get("party") == new_name], [closing.name]
			)
			self.assertFalse([row for row in rows if row.get("party") == customer])
		finally:
			# the customer is shared by the class's other tests
			frappe.rename_doc("Customer", new_name, customer, force=True)

	def test_report_still_equals_core_after_the_earlier_closing_is_cancelled(self):
		customers = self.make_customers(6)
		self.make_year_one_documents_for_order_test(customers)
		self.make_year_two_documents(customers)
		first, second = self.close(FY1), self.close(FY2)
		make_invoice(customers[0], 33, "2017-05-01")

		frappe.get_doc(RCV, first.name).cancel()
		self.assertEqual(frappe.db.get_value(RCV, second.name, "status"), "Completed")
		for date in (FY2_END, "2017-06-30"):
			rows = with_closing_report(date)
			core = core_receivable(core_filters(date))[1]
			self.assertEqual(
				flt(
					sum(
						row.get("outstanding", 0)
						for row in rows
						if row.get("closing_voucher") or row.get("voucher_type")
					),
					2,
				),
				flt(sum(row.get("outstanding", 0) for row in core), 2),
				date,
			)
		self.assertTrue(any(row.get("closing_voucher") for row in with_closing_report(FY2_END)))

	def test_settled_invoices_are_left_out_of_every_column(self):
		paid_in_year, paid_later, partly_open = self.make_customers(3)
		settled = make_invoice(paid_in_year, 500, "2015-06-01")
		make_payment(settled, "2015-06-10")
		make_invoice(paid_in_year, 200, "2015-07-01")
		paid_next_year = make_invoice(paid_later, 300, "2015-06-01")
		make_payment(paid_next_year, "2016-06-10")
		half_paid = make_invoice(partly_open, 400, "2015-06-01")
		make_payment(half_paid, "2015-06-10", 100)

		first = closing_totals(self.close(FY1).name)
		self.assertEqual(first[(paid_in_year, DEBTORS)]["invoiced"], 200)
		self.assertEqual(first[(paid_in_year, DEBTORS)]["paid"], 0)
		self.assertEqual(first[(paid_later, DEBTORS)]["invoiced"], 300)
		self.assertEqual(first[(partly_open, DEBTORS)]["paid"], 100)
		second = closing_totals(self.close(FY2).name)
		# paid in year two, so nothing of it remains open
		self.assertNotIn((paid_later, DEBTORS), second)
		self.assertEqual(second[(partly_open, DEBTORS)]["invoiced"], 400)
		self.assertEqual(second, core_totals(FY2_END))

	def test_closing_years_in_any_order_give_the_same_balances(self):
		customers = self.make_customers(6)
		self.make_year_one_documents_for_order_test(customers)
		self.make_year_two_documents(customers)

		# the second year closed alone, then cancelled
		alone = self.close(FY2)
		alone_totals = closing_totals(alone.name)
		frappe.get_doc(RCV, alone.name).cancel()

		first = self.close(FY1)
		first_totals = closing_totals(first.name)
		self.assertEqual(first_totals, core_totals(FY1_END))
		on_top = self.close(FY2)
		self.assertTrue(alone_totals)
		# a closing does not depend on an earlier one, so every column agrees
		self.assertEqual(closing_totals(on_top.name), alone_totals)
		# the invoice of the last day is in year one only, the one of the first day in year two only
		boundary = (customers[5], DEBTORS)
		self.assertEqual(first_totals[boundary]["outstanding"], 120)
		self.assertEqual(closing_totals(on_top.name)[boundary]["outstanding"], 200)
		self.assertEqual(alone_totals, core_totals(FY2_END))

	def test_three_closings_in_a_row_each_match_the_core_report(self):
		first_customer, second_customer = self.make_customers(2)
		invoice = make_invoice(first_customer, 100, "2015-06-01")
		make_invoice(second_customer, 70, "2015-06-01")
		make_payment(invoice, "2016-06-01", 40)
		make_invoice(first_customer, 10, "2017-06-01")
		make_invoice(second_customer, 5, "2017-06-02")

		closings = [self.close(year) for year in (FY1, FY2, FY3)]
		for closing, end in zip(closings, (FY1_END, FY2_END, FY3_END), strict=True):
			self.assertEqual(closing_totals(closing.name), core_totals(end), end)
		self.assertEqual(closing_totals(closings[2].name)[(first_customer, DEBTORS)]["outstanding"], 70)

	def close(self, fiscal_year, payments_up_to=None):
		"""Run a closing. Without payments_up_to it runs with no cutoff, as one made before the field existed."""
		closing = make_closing(fiscal_year)
		if payments_up_to:
			frappe.db.set_value(RCV, closing.name, "payments_up_to", payments_up_to)
			frappe.db.commit()
		with nullcontext() if payments_up_to else patch.object(ClosingJob, "set_cutoff", lambda job: None):
			process_closing(closing.name)
		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "Completed")
		return closing

	def test_payments_made_before_the_closing_run_are_inside_the_closing(self):
		customer, new_customer = self.make_customers(2)
		first = make_invoice(customer, 10000, "2015-06-01")
		second = make_invoice(customer, 5000, "2015-06-02")
		make_payment(first, "2016-04-05")
		make_payment(second, "2016-04-08", 2000)
		# a new year invoice and its payment are not part of the closed year
		new_invoice = make_invoice(new_customer, 3000, "2016-04-02")
		make_payment(new_invoice, "2016-04-09", 1000)
		cutoff = now_datetime()
		closing = self.close(FY1, cutoff)

		totals = closing_totals(closing.name)
		self.assertEqual(list(totals), [(customer, DEBTORS)])
		self.assertEqual(
			main_figures(totals[(customer, DEBTORS)]),
			{"invoiced": 5000, "paid": 2000, "credit_note": 0, "outstanding": 3000},
		)
		vouchers = get_open_vouchers(COMPANY, customer, getdate(FY1_END), cutoff=cutoff)
		self.assertEqual([row.voucher_no for row in vouchers], [second.name])
		self.assertEqual(report_by_party(), core_by_party())

	def test_payment_made_after_the_cutoff_is_read_by_the_report(self):
		(customer,) = self.make_customers(1)
		invoice = make_invoice(customer, 10000, "2015-06-01")
		make_payment(invoice, "2016-04-05", 1000)
		cutoff = now_datetime()
		late = make_payment(invoice, "2016-04-06", 4000)
		self.assertGreater(frappe.db.get_value("Payment Entry", late.name, "creation"), cutoff)
		closing = self.close(FY1, cutoff)

		self.assertEqual(
			main_figures(closing_totals(closing.name)[(customer, DEBTORS)]),
			{"invoiced": 10000, "paid": 1000, "credit_note": 0, "outstanding": 9000},
		)
		report = report_by_party()
		self.assertEqual(report, core_by_party())
		self.assertEqual(report[customer]["paid"], 5000)

	def test_payment_cancelled_after_the_cutoff_is_taken_out_of_the_report(self):
		partly, fully = self.make_customers(2)
		part_invoice = make_invoice(partly, 10000, "2015-06-01")
		part_payment = make_payment(part_invoice, "2016-04-05", 4000)
		full_invoice = make_invoice(fully, 6000, "2015-06-01")
		make_invoice(fully, 100, "2015-06-02")
		full_payment = make_payment(full_invoice, "2016-04-06")
		closing = self.close(FY1, now_datetime())
		totals = closing_totals(closing.name)
		self.assertEqual(totals[(partly, DEBTORS)]["paid"], 4000)
		self.assertEqual(totals[(fully, DEBTORS)]["invoiced"], 100)
		self.assertEqual(report_by_party(), core_by_party())

		part_payment.cancel()
		full_payment.cancel()
		report, core = report_by_party(), core_by_party()
		self.assertEqual(report[partly], core[partly])
		# the settled invoice is not in the closing to come back as a row, but the balance is right
		self.assertEqual(report[fully]["outstanding"], core[fully]["outstanding"])
		self.assertEqual(core[fully]["outstanding"], 6100)

	def test_credit_note_in_the_window_lands_in_the_credit_note_column(self):
		(customer,) = self.make_customers(1)
		invoice = make_invoice(customer, 10000, "2015-06-01")
		make_return(invoice, 200, "2016-04-10")
		closing = self.close(FY1, now_datetime())

		self.assertEqual(
			main_figures(closing_totals(closing.name)[(customer, DEBTORS)]),
			{"invoiced": 10000, "paid": 0, "credit_note": 200, "outstanding": 9800},
		)
		self.assertEqual(report_by_party(), core_by_party())

	def test_payment_split_between_an_old_and_a_new_invoice_closes_only_the_old_part(self):
		(customer,) = self.make_customers(1)
		old_invoice = make_invoice(customer, 10000, "2015-06-01")
		new_invoice = make_invoice(customer, 4000, "2016-04-02")
		make_split_payment([(old_invoice, 3000), (new_invoice, 2000)], "2016-04-07")
		closing = self.close(FY1, now_datetime())

		self.assertEqual(
			main_figures(closing_totals(closing.name)[(customer, DEBTORS)]),
			{"invoiced": 10000, "paid": 3000, "credit_note": 0, "outstanding": 7000},
		)
		report = report_by_party()
		self.assertEqual(report, core_by_party())
		self.assertEqual(report[customer]["paid"], 5000)

	def test_payment_on_another_receivable_account_is_not_lost_between_closing_and_report(self):
		(customer,) = self.make_customers(1)
		invoice = make_invoice(customer, 10000, "2015-06-01")
		payment = make_payment(invoice, "2016-04-05", 4000)
		# ERPNext refuses a payment on another account, so the ledger entry is moved to build the case
		frappe.db.set_value(
			"Payment Ledger Entry", {"voucher_no": payment.name}, "account", DEBTORS_2, update_modified=False
		)
		closing = self.close(FY1, now_datetime())

		# core keeps the payment apart from an invoice on another account, so the closing leaves it out too
		self.assertEqual(
			main_figures(closing_totals(closing.name)[(customer, DEBTORS)]),
			{"invoiced": 10000, "paid": 0, "credit_note": 0, "outstanding": 10000},
		)
		report = report_by_party()
		self.assertEqual(report, core_by_party())
		self.assertEqual(report[customer]["outstanding"], 6000)

	def test_closing_without_a_cutoff_reads_the_payments_after_the_year_end_as_before(self):
		(customer,) = self.make_customers(1)
		invoice = make_invoice(customer, 10000, "2015-06-01")
		make_payment(invoice, "2016-04-05", 4000)
		closing = self.close(FY1)

		self.assertIsNone(frappe.db.get_value(RCV, closing.name, "payments_up_to"))
		self.assertEqual(
			main_figures(closing_totals(closing.name)[(customer, DEBTORS)]),
			{"invoiced": 10000, "paid": 0, "credit_note": 0, "outstanding": 10000},
		)
		self.assertEqual(report_by_party(), core_by_party())

	def make_year_one_documents(self, customers):
		"""One customer per case. Returns the customers whose settled invoices core no longer shows."""
		(
			invoice_paid,
			settled,
			refund,
			standalone,
			advance,
			pos,
			write_off,
			returned,
			accounts,
			foreign,
		) = customers
		invoice = make_invoice(invoice_paid, 1000, "2015-06-01")
		make_payment(invoice, "2015-06-15", 400)

		paid_off = make_invoice(settled, 500, "2015-06-01")
		make_payment(paid_off, "2015-06-10")
		make_invoice(settled, 200, "2015-07-01")

		sold = make_invoice(refund, 1000, "2015-06-01")
		credit_note = make_return(sold, 300, "2015-06-05", own_outstanding=True)
		# only a part of the credit note is paid back, so the credit note stays open
		make_payment(credit_note, "2015-06-10", -100)

		make_credit_note(standalone, 150, "2015-06-01")
		make_advance(advance, 700, "2015-06-01")
		make_pos_invoice(pos, 1000, 300, "2015-06-01")
		make_pos_invoice(write_off, 1000, 900, "2015-06-01", write_off=50)

		sold = make_invoice(returned, 800, "2015-06-01")
		make_return(sold, 200, "2015-06-05")

		make_invoice(accounts, 400, "2015-06-01", account=DEBTORS_2)
		# posted on the closing date itself
		make_invoice(accounts, 100, FY1_END, account=DEBTORS)

		# a customer billed in USD at an exchange rate other than 1: both currency columns must agree
		dollar_invoice = make_invoice(
			foreign, 1000, "2015-06-01", account=DEBTORS_USD, currency="USD", conversion_rate=83.5
		)
		payment = make_payment(dollar_invoice, "2015-06-15", 400)
		# the payment takes the invoice's rate, so no exchange gain or loss muddies the comparison
		self.assertEqual(payment.source_exchange_rate, 83.5)
		self.assertEqual(payment.target_exchange_rate, 1)
		self.assertEqual(payment.received_amount, 400 * 83.5)

	def make_year_one_documents_for_order_test(self, customers):
		(paid_later, settled_in_year, open_only, _unused, returned_later, boundary) = customers
		# one invoice on the last day of year one and one on the first day of year two
		make_invoice(boundary, 120, FY1_END)
		invoice = make_invoice(paid_later, 1000, "2015-06-01")
		self.invoice_paid_later = invoice
		paid_off = make_invoice(settled_in_year, 300, "2015-06-01")
		make_payment(paid_off, "2015-06-10")
		make_invoice(open_only, 500, "2015-06-01")
		self.invoice_returned_later = make_invoice(returned_later, 200, "2015-06-01")

	def make_year_two_documents(self, customers):
		settled_in_year, new_customer = customers[1], customers[3]
		make_payment(self.invoice_paid_later, "2016-06-15", 400)
		make_invoice(settled_in_year, 100, "2016-06-01")
		make_invoice(customers[5], 80, FY2_START)
		make_invoice(new_customer, 250, "2016-06-01")
		make_return(self.invoice_returned_later, 200, "2016-06-05")


def closing_totals(voucher_name):
	rows = frappe.get_all(
		RCB, filters={"receivable_closing_voucher": voucher_name}, fields=["party", "account", *FIELDS]
	)
	return {(row.party, row.account): {field: flt(row[field], 2) for field in FIELDS} for row in rows}


def main_figures(values):
	return {field: values[field] for field in MAIN_FIELDS}


def sum_by_party(rows):
	"""The four main columns of the voucher rows, summed per party."""
	totals = {}
	for row in rows:
		if not row.get("party") or row.get("bold"):
			continue
		values = totals.setdefault(row["party"], dict.fromkeys(MAIN_FIELDS, 0.0))
		for field in MAIN_FIELDS:
			values[field] = flt(values[field] + flt(row.get(field)), 2)
	return totals


def report_by_party(report_date=None):
	return sum_by_party(with_closing_report(report_date or nowdate()))


def core_by_party(report_date=None):
	return sum_by_party(core_receivable(core_filters(report_date or nowdate()))[1])


def with_closing_report(report_date):
	"""Rows of the closing report on the date, with the setting switched on for the call."""
	was_on = frappe.db.get_single_value("Apnaklub Settings", SETTING)
	frappe.db.set_single_value("Apnaklub Settings", SETTING, 1)
	try:
		return execute(core_filters(report_date))[1]
	finally:
		frappe.db.set_single_value("Apnaklub Settings", SETTING, was_on)


def core_filters(report_date):
	return {
		"company": COMPANY,
		"report_date": report_date,
		"ageing_based_on": "Due Date",
		"range1": 30,
		"range2": 60,
		"range3": 90,
		"range4": 120,
	}


def core_totals(report_date):
	"""Sum the core report's voucher rows per party and account."""
	totals = {}
	for row in core_receivable(core_filters(report_date))[1]:
		values = totals.setdefault((row["party"], row["party_account"]), dict.fromkeys(FIELDS, 0.0))
		for field in FIELDS:
			values[field] = flt(values[field] + flt(row.get(field)), 2)
	return totals

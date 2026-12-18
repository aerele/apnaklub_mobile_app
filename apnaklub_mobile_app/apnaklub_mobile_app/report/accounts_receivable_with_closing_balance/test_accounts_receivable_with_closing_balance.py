# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Accounts Receivable with Closing Balance against the core Accounts Receivable report, row for row.

Real documents on a fresh company. The closing job commits, so a test cannot be rolled back: tearDown purges the
transactions and the class purges the masters.
"""

from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.report.accounts_receivable.accounts_receivable import execute as core_execute
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, now_datetime

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	run_closing,
)
from apnaklub_mobile_app.apnaklub_mobile_app.report.accounts_receivable_with_closing_balance.accounts_receivable_with_closing_balance import (
	execute,
)
from apnaklub_mobile_app.apnaklub_mobile_app.report.accounts_receivable_with_closing_balance.closing_balances import (
	REPORT_ARGS,
	ClosingReceivablePayableReport,
	get_applicable_closing,
	use_closing,
)

COMPANY = "_ARC Test Co"
ABBR = "ARC"
DEBTORS = f"Debtors - {ABBR}"
DEBTORS_EUR = f"Debtors EUR - {ABBR}"
DEBTORS_2 = f"Debtors 2 - {ABBR}"
CASH = f"Cash - {ABBR}"
ITEM = "_ARC Service"
SALES_PERSON = "_ARC Sales Person"
FY1, FY2, FY3, FY4 = "_ARC FY1", "_ARC FY2", "_ARC FY3", "_ARC FY4"
GROUP, CHILD_GROUP = "_ARC Group", "_ARC Group Child"
TERRITORY, CHILD_TERRITORY = "_ARC Territory", "_ARC Territory Child"
TERMS = "_ARC Terms"
PARTNER = "_ARC Partner"
LIMITED_USER = "arc-limited@example.com"
SETTINGS = ("use_monthly_receivable_closing", "use_yearly_receivable_closing")
RECONCILIATION = "erpnext.accounts.doctype.payment_reconciliation.payment_reconciliation"
RCV, RCB = "Receivable Closing Voucher", "Receivable Closing Balance"
TRANSACTIONS = {
	"Payment Ledger Entry": [],
	"GL Entry": [],
	"Sales Invoice": ["Sales Invoice Item", "Sales Taxes and Charges", "Sales Team", "Payment Schedule"],
	"Payment Entry": ["Payment Entry Reference", "Payment Entry Deduction"],
	"Journal Entry": ["Journal Entry Account"],
}
# report dates around the closings of 2015-06-30 and 2015-09-30
DATES = (
	"2015-05-31",
	"2015-06-30",
	"2015-07-15",
	"2015-09-30",
	"2015-10-20",
	"2016-01-31",
)


class TestAccountsReceivableWithClosingBalance(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		# cleanups run last-in-first-out: registered before the base class's rollback, this runs after it
		cls.addClassCleanup(purge_everything)
		super().setUpClass()
		purge_everything()
		make_masters()
		# the closing job runs in its own transaction, so the masters must be committed
		frappe.db.commit()  # nosemgrep

	def setUp(self):
		self.saved_setting = [frappe.db.get_single_value("Apnaklub Settings", field) for field in SETTINGS]
		self.set_setting(1)

	def tearDown(self):
		frappe.set_user("Administrator")
		self.set_setting(self.saved_setting)
		purge_transactions()
		# the closing job commits, so the test data is cleaned up with a commit too
		frappe.db.commit()  # nosemgrep

	def test_checkbox_off_gives_the_core_report(self):
		self.make_documents()
		self.close("2015-06-30")
		self.set_setting(0)

		self.assertEqual(execute(self.filters()), core_execute(self.filters()))

	def test_without_a_completed_closing_the_whole_ledger_equals_core(self):
		self.make_documents()
		# a closing that is submitted but not built does not count
		self.close("2015-06-30", run=False)

		self.assertIsNone(get_applicable_closing(frappe._dict(self.filters())))
		self.assert_equal_to_core()

	def test_every_date_around_two_closings_equals_core(self):
		self.make_documents()
		first = self.close("2015-06-30")
		second = self.close("2015-09-30")

		self.assertEqual(second.previous_closing, first.name)
		for report_date, closing in zip(DATES, (None, first, first, second, second, second), strict=True):
			with self.subTest(report_date):
				applicable = get_applicable_closing(frappe._dict(self.filters(report_date)))
				self.assertEqual(applicable.name if applicable else None, closing.name if closing else None)
				report = self.assert_equal_to_core(report_date=report_date)
				# nothing changed after the closings were read, so no customer is read again
				self.assertEqual(report.reread_parties, set())

	def test_the_stored_vouchers_are_the_open_core_rows_of_the_closing_date(self):
		self.make_documents()
		closing = self.close("2015-06-30")

		core = core_execute(self.filters("2015-06-30"))
		expected = {
			(row.party, row.party_account, row.voucher_type, row.voucher_no): (
				row.invoiced,
				row.paid,
				row.credit_note,
				row.outstanding,
			)
			for row in as_rows(core)
		}
		stored = {
			(row.party, row.account, row.voucher_type, row.voucher_no): (
				row.invoiced,
				row.paid,
				row.credit_note,
				row.outstanding,
			)
			for row in frappe.get_all(RCB, filters={"receivable_closing_voucher": closing.name}, fields=["*"])
		}
		self.assertEqual(stored, expected)

	def test_a_back_dated_invoice_and_a_cancelled_payment_are_read_again(self):
		documents = self.make_documents()
		self.close("2015-06-30")
		late = make_invoice(documents["new_customer"], 70, "2015-06-20")
		documents["payment"].cancel()

		report = self.assert_equal_to_core(report_date="2015-07-15")
		self.assertEqual(report.reread_parties, {documents["new_customer"], documents["invoice_customer"]})
		self.assertEqual(
			{row.voucher_no for row in party_rows_of(report, documents["new_customer"])}, {late.name}
		)

	def test_an_advance_reconciled_after_the_closing_is_read_again(self):
		documents = self.make_documents()
		customer = documents["new_customer"]
		advance = make_advance(customer, 300, "2015-06-10")
		invoice = make_invoice(customer, 300, "2015-06-12")
		self.close("2015-06-30")
		reconcile(advance, invoice)

		report = self.assert_equal_to_core(report_date="2015-07-15")
		self.assertIn(customer, report.reread_parties)
		self.assertEqual(party_rows_of(report, customer), [])

	def test_a_return_after_the_closing_against_a_settled_invoice_keeps_its_own_row_as_in_core(self):
		(customer,) = make_customers(1, start=20)
		invoice = make_invoice(customer, 500, "2015-06-01")
		make_payment(invoice, "2015-06-05")
		self.close("2015-06-30")
		credit = make_return(invoice, 120, "2015-07-05")

		report = self.assert_equal_to_core(report_date="2015-07-15")
		self.assertEqual(report.reread_parties, set())
		self.assertEqual([row.voucher_no for row in party_rows_of(report, customer)], [credit.name])

	def test_an_entry_against_a_voucher_the_closing_does_not_hold_rereads_its_customer(self):
		report = ClosingReceivablePayableReport(frappe._dict(self.filters("2015-07-15")))
		report.voucher_balance = {(DEBTORS, "Sales Invoice", "SINV-OPEN", "C1"): frappe._dict()}
		report.return_entries = frappe._dict({"SINV-RET": "SINV-OPEN"})

		def entry(party, voucher, against_type, against):
			return frappe._dict(
				account=DEBTORS,
				party=party,
				voucher_type="Payment Entry",
				voucher_no=voucher,
				against_voucher_type=against_type,
				against_voucher_no=against,
			)

		entries = [
			entry("C1", "PAY-1", "Sales Invoice", "SINV-OPEN"),  # against a held invoice
			entry("C1", "PAY-2", "Sales Invoice", "SINV-RET"),  # against a return of a held invoice
			entry("C2", "PAY-3", "Payment Entry", "PAY-3"),  # its own advance
			entry("C3", "PAY-4", "Sales Invoice", "SINV-SETTLED"),  # against a voucher not held
		]
		self.assertEqual(report.get_parties_with_missing_vouchers(entries), {"C3"})

	def test_payments_and_returns_after_the_closing_land_on_the_stored_invoice(self):
		documents = self.make_documents()
		self.close("2015-06-30")
		make_payment(documents["invoice"], "2015-07-02", 100)
		make_return(documents["open_invoice"], 50, "2015-07-03")
		make_payment(documents["open_invoice"], "2015-07-04")

		report = self.assert_equal_to_core(report_date="2015-07-15")
		self.assertEqual(report.reread_parties, set())

	def test_an_advance_linked_to_a_later_invoice_equals_core(self):
		(customer,) = make_customers(1, start=30)
		advance = make_advance(customer, 300, "2015-06-10")
		invoice = make_invoice(customer, 300, "2015-07-05")
		reconcile(advance, invoice)
		closing = self.close("2015-06-30")

		# on the closing date the invoice does not exist yet, so the advance is open
		self.assertEqual(
			{
				row.voucher_no
				for row in frappe.get_all(RCB, {"receivable_closing_voucher": closing.name}, ["*"])
			},
			{advance.name},
		)
		for report_date in ("2015-07-15", "2015-09-30", "2015-12-31"):
			with self.subTest(report_date):
				report = self.assert_equal_to_core(report_date=report_date)
				self.assertEqual(party_rows_of(report, customer), [])

	def test_an_advance_partly_used_by_a_later_invoice_equals_core(self):
		(customer,) = make_customers(1, start=31)
		advance = make_advance(customer, 500, "2015-06-10")
		invoice = make_invoice(customer, 300, "2015-07-05")
		reconcile(advance, invoice)
		self.close("2015-06-30")

		report = self.assert_equal_to_core(report_date="2015-07-15")
		self.assertEqual([row.voucher_no for row in party_rows_of(report, customer)], [advance.name])

	def test_an_advance_split_across_invoices_of_different_months_equals_core(self):
		(customer,) = make_customers(1, start=32)
		advance = make_advance(customer, 500, "2015-06-10")
		july = make_invoice(customer, 200, "2015-07-05")
		august = make_invoice(customer, 400, "2015-08-05")
		reconcile(advance, july)
		reconcile(advance, august)
		self.close("2015-06-30")
		self.close("2015-07-31")

		for report_date in ("2015-07-15", "2015-07-31", "2015-08-15", "2015-12-31"):
			with self.subTest(report_date):
				report = self.assert_equal_to_core(report_date=report_date)
		self.assertEqual([row.voucher_no for row in party_rows_of(report, customer)], [august.name])

	def test_a_closing_built_from_a_closing_before_a_late_link_equals_core(self):
		(customer,) = make_customers(1, start=33)
		advance = make_advance(customer, 300, "2015-06-10")
		invoice = make_invoice(customer, 300, "2015-07-05")
		reconcile(advance, invoice)
		self.close("2015-06-30")
		closing = self.close("2015-07-31")

		self.assertEqual(
			{
				row.voucher_no
				for row in frappe.get_all(
					RCB, {"receivable_closing_voucher": closing.name, "party": customer}
				)
			},
			set(),
		)
		self.assert_equal_to_core(report_date="2015-08-15")

	def test_an_advance_unlinked_after_the_closing_equals_core(self):
		(customer,) = make_customers(1, start=34)
		advance = make_advance(customer, 300, "2015-06-10")
		invoice = make_invoice(customer, 300, "2015-07-05")
		reconcile(advance, invoice)
		self.close("2015-06-30")
		unreconcile(advance, invoice)

		report = self.assert_equal_to_core(report_date="2015-07-15")
		self.assertEqual(
			{row.voucher_no for row in party_rows_of(report, customer)}, {advance.name, invoice.name}
		)

	def assert_dates_equal_core(self, dates, **extra):
		"""The report equals core on each date. Returns the report of the last one."""
		report = None
		for report_date in dates:
			with self.subTest(report_date=report_date, **extra):
				report = self.assert_equal_to_core(report_date=report_date, **extra)
		return report

	def test_a_journal_advance_reconciled_to_a_later_month_invoice_equals_core(self):
		(customer,) = make_customers(1, start=60)
		journal = make_journal_advance(customer, 300, "2015-06-10")
		reconcile(journal, make_invoice(customer, 300, "2015-07-05"))
		self.close("2015-06-30")
		self.close("2015-07-31")

		report = self.assert_dates_equal_core(
			("2015-06-30", "2015-07-01", "2015-07-15", "2015-07-31", "2015-08-01", "2015-12-31")
		)
		self.assertEqual(party_rows_of(report, customer), [])

	def test_an_advance_linked_to_an_invoice_two_months_later_equals_core(self):
		(customer,) = make_customers(1, start=61)
		advance = make_advance(customer, 300, "2015-06-10")
		reconcile(advance, make_invoice(customer, 300, "2015-08-05"))
		self.close("2015-06-30")
		self.close("2015-07-31")

		self.assert_dates_equal_core(
			("2015-06-30", "2015-07-01", "2015-07-31", "2015-08-01", "2015-08-15", "2015-12-31")
		)
		self.close("2015-08-31")
		report = self.assert_dates_equal_core(("2015-08-31", "2015-09-01", "2015-10-15"))
		self.assertEqual(party_rows_of(report, customer), [])

	def test_a_standalone_credit_note_used_against_a_later_month_invoice_equals_core(self):
		(customer,) = make_customers(1, start=62)
		credit_note = make_credit_note(customer, 120, "2015-06-10")
		invoice = make_invoice(customer, 300, "2015-07-05")
		# core books the allocation of a credit note as a Journal Entry dated today
		with patch(f"{RECONCILIATION}.today", return_value="2015-07-06"):
			reconcile(credit_note, invoice)
		self.close("2015-06-30")
		self.close("2015-07-31")

		self.assert_dates_equal_core(("2015-06-30", "2015-07-01", "2015-07-15", "2015-07-31", "2015-12-31"))

	def test_an_advance_allocated_to_an_invoice_back_dated_into_the_closed_month_equals_core(self):
		(customer,) = make_customers(1, start=63)
		advance = make_advance(customer, 300, "2015-05-10")
		self.close("2015-06-30")
		invoice = make_invoice(customer, 300, "2015-06-20")
		reconcile(advance, invoice)

		self.assert_dates_equal_core(("2015-06-30", "2015-07-01", "2015-07-15"))

	def test_a_late_linked_invoice_cancelled_after_the_next_closing_equals_core(self):
		(customer,) = make_customers(1, start=64)
		advance = make_advance(customer, 300, "2015-06-10")
		invoice = make_invoice(customer, 300, "2015-07-05")
		reconcile(advance, invoice)
		self.close("2015-06-30")
		self.close("2015-07-31")
		invoice.reload().cancel()

		report = self.assert_dates_equal_core(("2015-07-31", "2015-08-01", "2015-08-15"))
		self.assertEqual([row.voucher_no for row in party_rows_of(report, customer)], [advance.name])

	def test_a_late_linked_advance_cancelled_after_the_next_closing_equals_core(self):
		(customer,) = make_customers(1, start=65)
		advance = make_advance(customer, 300, "2015-06-10")
		invoice = make_invoice(customer, 300, "2015-07-05")
		reconcile(advance, invoice)
		self.close("2015-06-30")
		self.close("2015-07-31")
		advance.reload().cancel()

		report = self.assert_dates_equal_core(("2015-07-31", "2015-08-01", "2015-08-15"))
		self.assertEqual([row.voucher_no for row in party_rows_of(report, customer)], [invoice.name])

	def test_a_return_of_an_invoice_paid_by_an_earlier_month_advance_equals_core(self):
		(customer,) = make_customers(1, start=66)
		advance = make_advance(customer, 300, "2015-04-10")
		invoice = make_invoice(customer, 300, "2015-05-05")
		reconcile(advance, invoice)
		self.close("2015-04-30")
		self.close("2015-05-31")
		make_return(invoice, 100, "2015-06-10")
		self.close("2015-06-30")

		self.assert_dates_equal_core(
			("2015-04-30", "2015-05-01", "2015-05-31", "2015-06-01", "2015-06-15", "2015-06-30", "2015-07-01")
		)

	def test_filters_equal_core_with_a_late_linked_advance(self):
		first, second = make_customers(2, start=67)
		frappe.db.set_value("Customer", first, "customer_group", GROUP)
		advance = make_advance(first, 300, "2015-06-10")
		reconcile(advance, make_invoice(first, 300, "2015-07-05"))
		make_invoice(first, 50, "2015-06-12")
		part = make_advance(second, 500, "2015-06-11", account=DEBTORS_2)
		reconcile(part, make_invoice(second, 200, "2015-07-06", account=DEBTORS_2))
		frappe.db.commit()  # nosemgrep
		self.close("2015-06-30")
		self.close("2015-07-31")

		for extra in (
			{"party": [first]},
			{"party": [second]},
			{"customer_group": GROUP},
			{"party_account": DEBTORS},
			{"party_account": DEBTORS_2},
			{"in_party_currency": 1, "party": [first]},
			{"group_by_party": 1},
		):
			self.assert_dates_equal_core(("2015-06-30", "2015-07-01", "2015-07-15", "2015-08-15"), **extra)

	def test_a_payment_with_a_deduction_against_a_later_month_invoice_equals_core(self):
		(customer,) = make_customers(1, start=69)
		invoice = make_invoice(customer, 300, "2015-07-05")
		make_payment_with_deduction(invoice, "2015-06-10", 290, 10)
		self.close("2015-06-30")
		self.close("2015-07-31")

		self.assert_dates_equal_core(("2015-06-30", "2015-07-01", "2015-07-15", "2015-07-31", "2015-12-31"))

	def test_the_report_on_the_closing_date_and_the_day_after_equals_core(self):
		documents = self.make_documents()
		advance = make_advance(documents["new_customer"], 70, "2015-06-10")
		reconcile(advance, make_invoice(documents["new_customer"], 70, "2015-07-02"))
		self.close("2015-06-30")

		self.assert_dates_equal_core(("2015-06-30", "2015-07-01", "2015-07-02"))

	def test_report_modes_and_views_equal_core(self):
		self.make_documents()
		# a customer with entries in one currency cannot get another, so the EUR account has its own
		(eur_customer,) = make_customers(1, start=30)
		eur = make_invoice(
			eur_customer, 100, "2015-06-03", account=DEBTORS_EUR, currency="EUR", conversion_rate=1.1
		)
		make_payment(eur, "2015-07-03", 40)
		self.close("2015-06-30")
		modes = (
			{"group_by_party": 1},
			{"in_party_currency": 1, "party": [eur_customer]},
			{"party_account": DEBTORS_EUR},
			{"ignore_accounts": 1},
			{"show_remarks": 1},
			{"show_sales_person": 1},
			{"show_delivery_notes": 1},
			{"show_future_payments": 1},
			{"based_on_payment_terms": 1},
			{"for_revaluation_journals": 1},
			{"ageing_based_on": "Posting Date", "range1": 10, "range2": 20, "range3": 40, "range4": 80},
		)
		for extra in modes:
			for report_date in ("2015-06-30", "2015-07-15", "2015-12-31"):
				with self.subTest(extra=extra, report_date=report_date):
					self.assert_equal_to_core(report_date=report_date, **extra)

	def test_customer_filters_equal_core(self):
		first, second, third = self.make_filter_documents()
		self.close("2015-06-30")
		make_payment(self.invoices[first], "2015-07-02", 100)
		make_invoice(second, 80, "2015-07-03")
		filters = (
			{"party": [first]},
			{"party": [second, third]},
			{"customer_group": GROUP},
			{"customer_group": CHILD_GROUP},
			{"territory": TERRITORY},
			{"payment_terms_template": TERMS},
			{"sales_partner": PARTNER},
			{"party_account": DEBTORS_2},
			{"party_type": "Customer"},
		)
		for extra in filters:
			with self.subTest(extra):
				self.assert_equal_to_core(report_date="2015-07-15", **extra)

	def test_invoice_terms_partner_and_many_territories_equal_core(self):
		first, second, third = self.make_filter_documents()
		self.close("2015-06-30")
		make_invoice(third, 70, "2015-07-04", sales_partner=PARTNER, payment_terms_template=TERMS)
		# v16 follows the partner of the invoice, which an invoice takes from its customer's default
		partner_parties = set(
			frappe.get_all("Sales Invoice", {"sales_partner": PARTNER, "docstatus": 1}, pluck="customer")
		)
		self.assertIn(third, partner_parties)
		self.assertNotIn(second, partner_parties)
		cases = (
			({"sales_partner": PARTNER}, partner_parties),
			({"payment_terms_template": TERMS}, {first, third}),
			({"payment_terms_template": TERMS, "party": [third]}, {third}),
			({"territory": [CHILD_TERRITORY, TERRITORY]}, {first, second}),
			({"territory": f"{CHILD_TERRITORY}, {TERRITORY}"}, {first, second}),
		)
		for extra, parties in cases:
			with self.subTest(extra):
				report = self.assert_equal_to_core(report_date="2015-07-15", **extra)
				self.assertEqual({row.party for row in as_rows((None, report.data))}, parties)

	def test_a_user_limited_to_a_customer_sees_only_its_rows_as_core(self):
		first, second, _third = self.make_filter_documents()
		self.close("2015-06-30")
		make_payment(self.invoices[second], "2015-07-02", 100)
		make_invoice(first, 90, "2015-07-03")
		make_limited_user(first)
		self.addCleanup(delete_limited_user)

		frappe.set_user(LIMITED_USER)
		report = self.assert_equal_to_core(report_date="2015-07-15")
		self.assertEqual({row.party for row in as_rows((None, report.data))}, {first})

		frappe.set_user("Administrator")
		make_limited_user(second)
		frappe.set_user(LIMITED_USER)
		for extra, parties in (({}, {first, second}), ({"party": [second]}, {second})):
			with self.subTest(extra):
				report = self.assert_equal_to_core(report_date="2015-07-15", **extra)
				self.assertEqual({row.party for row in as_rows((None, report.data))}, parties)

	def test_a_closing_run_by_a_limited_user_still_holds_every_customer(self):
		# the job runs as whoever queued it, and every user reads the same closing
		first, second, third = self.make_filter_documents()
		closing = self.close("2015-06-30", run=False)
		make_limited_user(first)
		self.addCleanup(delete_limited_user)

		frappe.set_user(LIMITED_USER)
		run_closing(closing.name)
		frappe.set_user("Administrator")

		stored = set(frappe.get_all(RCB, {"receivable_closing_voucher": closing.name}, pluck="party"))
		self.assertEqual(stored, {first, second, third})

	def test_a_user_limited_on_what_a_closing_cannot_hold_gets_the_core_report(self):
		# a closing keeps no sales person, project or finance book, and sums every cost center of a voucher,
		# while core limits the ledger entries by each of them
		self.make_filter_documents()
		self.close("2015-06-30")
		if not frappe.db.exists("Finance Book", "_ARC Book"):
			frappe.get_doc({"doctype": "Finance Book", "finance_book_name": "_ARC Book"}).insert()
		self.addCleanup(delete_limited_user)
		for allow, value in (
			("Sales Person", SALES_PERSON),
			("Finance Book", "_ARC Book"),
			("Cost Center", f"Main - {ABBR}"),
		):
			with self.subTest(allow):
				make_limited_user(value, allow)
				frappe.set_user(LIMITED_USER)
				filters = self.filters("2015-07-15")
				self.assertFalse(use_closing(frappe._dict(filters)))
				self.assertEqual(execute(filters), core_execute(filters))
				delete_limited_user()

	def test_filters_a_closing_cannot_answer_give_the_core_report(self):
		self.make_documents()
		self.close("2015-06-30")
		for extra in (
			{"cost_center": f"Main - {ABBR}"},
			{"finance_book": "_ARC Book"},
			{"sales_person": SALES_PERSON},
		):
			with self.subTest(extra):
				filters = self.filters("2015-07-15", **extra)
				self.assertEqual(execute(filters), core_execute(filters))

	def test_a_cancelled_closing_is_not_used(self):
		self.make_documents()
		first = self.close("2015-06-30")
		second = self.close("2015-09-30")
		second.cancel()

		closing = get_applicable_closing(frappe._dict(self.filters("2015-10-20")))
		self.assertEqual(closing.name, first.name)
		self.assertFalse(frappe.db.exists(RCB, {"receivable_closing_voucher": second.name}))
		self.assert_equal_to_core(report_date="2015-10-20")

	def test_the_ticked_closing_types_pick_the_closing_and_none_gives_core(self):
		self.make_documents()
		yearly = self.close("2016-03-31", closing_type="Yearly", fiscal_year=FY1)
		monthly = self.close("2016-04-30")
		make_payment(make_invoice(make_customers(1, start=40)[0], 80, "2016-05-02"), "2016-05-05", 30)

		for (ticked_monthly, ticked_yearly), expected in (
			((1, 1), monthly),
			((1, 0), monthly),
			((0, 1), yearly),
			((0, 0), None),
		):
			with self.subTest(monthly=ticked_monthly, yearly=ticked_yearly):
				self.set_setting(ticked_monthly, ticked_yearly)
				filters = frappe._dict(self.filters("2016-05-10"))
				self.assertEqual(use_closing(filters), expected is not None)
				closing = get_applicable_closing(filters)
				self.assertEqual(closing and closing.name, expected and expected.name)
				self.assertEqual(
					sorted_rows(execute(self.filters("2016-05-10"))),
					sorted_rows(core_execute(self.filters("2016-05-10"))),
				)
		# with both ticked, a date before the months start uses the fiscal year end
		self.set_setting(1)
		self.assertEqual(get_applicable_closing(frappe._dict(self.filters("2016-04-20"))).name, yearly.name)

	def make_documents(self):
		"""Open, partly paid, settled, returned and credit-note customers, before and after 2015-06-30."""
		invoice_customer, settled_customer, new_customer, credit_customer = make_customers(4)
		invoice = make_invoice(invoice_customer, 1000, "2015-06-01", sales_team=[sales_person_row()])
		payment = make_payment(invoice, "2015-06-15", 400)
		settled = make_invoice(settled_customer, 500, "2015-06-01")
		make_payment(settled, "2015-06-10")
		open_invoice = make_invoice(settled_customer, 200, "2015-06-20", account=DEBTORS_2)
		make_credit_note(credit_customer, 50, "2015-06-25")
		make_return(invoice, 30, "2015-06-26")
		make_invoice(new_customer, 90, "2015-08-10")
		make_payment(make_invoice(invoice_customer, 300, "2015-08-12"), "2015-10-01", 100)
		make_advance(credit_customer, 75, "2015-09-15")
		frappe.db.commit()  # nosemgrep
		return {
			"invoice": invoice,
			"payment": payment,
			"settled": settled,
			"open_invoice": open_invoice,
			"invoice_customer": invoice_customer,
			"settled_customer": settled_customer,
			"new_customer": new_customer,
			"credit_customer": credit_customer,
		}

	def make_filter_documents(self):
		"""Three customers of different groups, territories, terms and partner.

		The first has a child group and territory, the terms and the partner, and two accounts. The second has the
		parent group and territory. The third has none of these.
		"""
		first, second, third = make_customers(3, start=50)
		self.invoices = {
			first: make_invoice(first, 1000, "2015-06-01"),
			second: make_invoice(second, 500, "2015-06-02", account=DEBTORS_2),
			third: make_invoice(third, 300, "2015-06-03"),
		}
		make_invoice(first, 200, "2015-06-05", account=DEBTORS_2)
		for customer, values in (
			(
				first,
				{
					"customer_group": CHILD_GROUP,
					"territory": CHILD_TERRITORY,
					"payment_terms": TERMS,
					"default_sales_partner": PARTNER,
				},
			),
			(second, {"customer_group": GROUP, "territory": TERRITORY}),
		):
			frappe.db.set_value("Customer", customer, values)
		frappe.db.commit()  # nosemgrep
		return first, second, third

	def close(self, closing_date, run=True, closing_type="Monthly", fiscal_year=None):
		"""Build a closing, and set its ledger read time after the documents made so far."""
		doc = frappe.get_doc(
			{
				"doctype": RCV,
				"company": COMPANY,
				"closing_type": closing_type,
				"fiscal_year": fiscal_year,
				"closing_date": closing_date,
			}
		).insert()
		doc.submit()
		frappe.flags.enqueue_after_commit = []
		frappe.db.commit()  # nosemgrep
		if run:
			run_closing(doc.name)
			self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Completed")
			# the job allows a margin for uncommitted entries; here every document is committed already
			frappe.db.set_value(RCV, doc.name, "ledger_as_of", now_datetime())
			frappe.db.commit()  # nosemgrep
		return doc.reload()

	def assert_equal_to_core(self, report_date="2015-12-31", **extra):
		"""The report gives core's rows, columns and totals. Returns the report object to inspect."""
		filters = self.filters(report_date, **extra)
		closing = get_applicable_closing(frappe._dict(filters))
		report = ClosingReceivablePayableReport(frappe._dict(filters), closing)
		result = report.run(dict(REPORT_ARGS))
		expected = core_execute(self.filters(report_date, **extra))
		self.assertEqual(result[0], expected[0])
		self.assertEqual(sorted_rows(result), sorted_rows(expected))
		self.assertEqual(result[4:], expected[4:])
		self.assertEqual(execute(self.filters(report_date, **extra))[1], result[1])
		return report

	def filters(self, report_date="2015-12-31", **extra):
		return {
			"company": COMPANY,
			"report_date": report_date,
			"ageing_based_on": "Due Date",
			"range1": 30,
			"range2": 60,
			"range3": 90,
			"range4": 120,
			**extra,
		}

	def set_setting(self, monthly, yearly=None):
		"""Tick or untick the closing types; one value sets both."""
		if isinstance(monthly, list):
			monthly, yearly = monthly
		for field, value in zip(SETTINGS, (monthly, monthly if yearly is None else yearly), strict=True):
			frappe.db.set_single_value("Apnaklub Settings", field, value)
		# the report reads the setting in a fresh transaction
		frappe.db.commit()  # nosemgrep


def sorted_rows(result):
	"""The data rows in a stable order: core orders vouchers of one date and party by database order.

	A cost center of None is left out: core has no key for a payment row whose own entry is unlinked.
	"""
	rows = [{key: value for key, value in row.items() if key != "cost_center" or value} for row in result[1]]
	return sorted(rows, key=lambda row: repr(sorted(row.items(), key=str)))


def party_rows_of(report, party):
	return [frappe._dict(row) for row in report.data if row.get("party") == party and not row.get("bold")]


# Result helpers. The report returns (columns, data, message, chart, report_summary, skip_total_row).


def as_rows(result):
	return [frappe._dict(row) for row in result[1] if row.get("party") and not row.get("bold")]


# Document helpers.


def make_masters():
	make_company()
	for name, start, end in (
		(FY1, "2015-04-01", "2016-03-31"),
		(FY2, "2016-04-01", "2017-03-31"),
		(FY3, "2017-04-01", "2018-03-31"),
		(FY4, "2018-04-01", "2019-03-31"),
	):
		frappe.get_doc(
			{
				"doctype": "Fiscal Year",
				"year": name,
				"year_start_date": start,
				"year_end_date": end,
				"companies": [{"company": COMPANY}],
			}
		).insert()
	frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": "Debtors 2",
			"parent_account": f"Accounts Receivable - {ABBR}",
			"company": COMPANY,
			"account_type": "Receivable",
		}
	).insert()
	frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": "Debtors EUR",
			"parent_account": f"Accounts Receivable - {ABBR}",
			"company": COMPANY,
			"account_type": "Receivable",
			"account_currency": "EUR",
		}
	).insert()
	frappe.get_doc(
		{
			"doctype": "Item",
			"item_code": ITEM,
			"item_group": "Services",
			"stock_uom": "Nos",
			"is_stock_item": 0,
			"gst_hsn_code": "21069099",  # India Compliance requires one
		}
	).insert()
	frappe.get_doc(
		{"doctype": "Sales Person", "sales_person_name": SALES_PERSON, "parent_sales_person": "Sales Team"}
	).insert()
	make_customer_tree_masters()
	if not frappe.db.exists(
		"Currency Exchange", {"from_currency": "EUR", "to_currency": "USD", "date": "2015-01-01"}
	):
		frappe.get_doc(
			{
				"doctype": "Currency Exchange",
				"date": "2015-01-01",
				"from_currency": "EUR",
				"to_currency": "USD",
				"exchange_rate": 1.1,
				"for_selling": 1,
				"for_buying": 1,
			}
		).insert()
		frappe.flags.arc_exchange_created = True


def make_company():
	frappe.get_doc(
		{
			"doctype": "Company",
			"company_name": COMPANY,
			"abbr": ABBR,
			"default_currency": "USD",
			"country": "Singapore",
			"create_chart_of_accounts_based_on": "Standard Template",
			"chart_of_accounts": "Standard",
		}
	).insert()


def make_customer_tree_masters():
	"""A parent and a child customer group and territory, a payment terms template and a sales partner."""
	for doctype, field, parent, root, names in (
		(
			"Customer Group",
			"customer_group_name",
			"parent_customer_group",
			"All Customer Groups",
			(GROUP, CHILD_GROUP),
		),
		("Territory", "territory_name", "parent_territory", "All Territories", (TERRITORY, CHILD_TERRITORY)),
	):
		for name, parent_name in zip(names, (root, names[0]), strict=True):
			frappe.get_doc({"doctype": doctype, field: name, parent: parent_name, "is_group": 1}).insert()
	frappe.get_doc(
		{
			"doctype": "Payment Terms Template",
			"template_name": TERMS,
			"terms": [
				{
					"invoice_portion": 100,
					"due_date_based_on": "Day(s) after invoice date",
					"credit_days": 30,
				}
			],
		}
	).insert()
	frappe.get_doc(
		{
			"doctype": "Sales Partner",
			"partner_name": PARTNER,
			"territory": "All Territories",
			"commission_rate": 1,
		}
	).insert()


def make_limited_user(value, allow="Customer"):
	"""An Accounts User limited by a user permission, to one customer unless told otherwise."""
	if not frappe.db.exists("User", LIMITED_USER):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": LIMITED_USER,
				"first_name": "ARC Limited",
				"send_welcome_email": 0,
				"roles": [{"role": "Accounts User"}],
			}
		).insert(ignore_permissions=True)
	frappe.get_doc(
		{"doctype": "User Permission", "user": LIMITED_USER, "allow": allow, "for_value": value}
	).insert(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep


def delete_limited_user():
	frappe.set_user("Administrator")
	frappe.db.delete("User Permission", {"user": LIMITED_USER})
	frappe.delete_doc("User", LIMITED_USER, force=True, ignore_missing=True)
	frappe.db.commit()  # nosemgrep


def make_customers(count, start=1):
	names = []
	for i in range(start, start + count):
		name = f"_ARC Customer {i:02d}"
		if not frappe.db.exists("Customer", name):
			frappe.get_doc(
				{
					"doctype": "Customer",
					"customer_name": name,
					"customer_group": "Commercial",
					"customer_identification_number": name,  # mandatory custom field
					"territory": "All Territories",
				}
			).insert()
		names.append(name)
	return names


def sales_person_row():
	return {"sales_person": SALES_PERSON, "allocated_percentage": 100}


def make_invoice(customer, amount, date, account=DEBTORS, qty=1, **extra):
	"""Submit a Sales Invoice of one non-stock service line."""
	doc = frappe.get_doc(
		{
			"doctype": "Sales Invoice",
			"company": COMPANY,
			"customer": customer,
			"debit_to": account,
			"parent_warehouse": f"All Warehouses - {ABBR}",  # mandatory custom field
			"currency": "USD",
			"conversion_rate": 1,
			"set_posting_time": 1,
			"posting_date": date,
			"due_date": add_days(date, 30),
			"items": [{"item_code": ITEM, "qty": qty, "rate": amount, "income_account": f"Sales - {ABBR}"}],
			**extra,
		}
	)
	doc.insert()
	doc.submit()
	return doc


def make_return(invoice, amount, date, own_outstanding=False):
	"""Submit a credit note that lowers the invoice's outstanding, or keeps its own to be refunded."""
	doc = make_return_doc("Sales Invoice", invoice.name)
	doc.update_outstanding_for_self = int(own_outstanding)
	doc.set_posting_time = 1
	doc.posting_date = doc.due_date = date
	doc.items[0].qty = -1
	doc.items[0].rate = amount
	# core compares the stale total copied from the invoice with its outstanding and may switch to own outstanding
	doc.grand_total = doc.rounded_total = -amount
	doc.insert()
	doc.submit()
	return doc


def make_credit_note(customer, amount, date):
	"""Submit a credit note that is not against any invoice."""
	return make_invoice(customer, amount, date, is_return=1, qty=-1)


def make_advance(customer, amount, date, account=DEBTORS):
	"""Submit a Payment Entry received from the customer and not allocated to any invoice."""
	doc = frappe.get_doc(
		{
			"doctype": "Payment Entry",
			"payment_type": "Receive",
			"company": COMPANY,
			"posting_date": date,
			"party_type": "Customer",
			"party": customer,
			"paid_from": account,
			"paid_to": CASH,
			"paid_amount": amount,
			"received_amount": amount,
			"reference_no": "ARC",
			"reference_date": date,
		}
	)
	doc.insert()
	doc.submit()
	return doc


def make_journal_advance(customer, amount, date, account=DEBTORS):
	"""Submit a Journal Entry crediting the customer, with no reference."""
	doc = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"company": COMPANY,
			"posting_date": date,
			"voucher_type": "Journal Entry",
			"accounts": [
				{
					"account": account,
					"party_type": "Customer",
					"party": customer,
					"credit_in_account_currency": amount,
				},
				{"account": CASH, "debit_in_account_currency": amount},
			],
		}
	)
	doc.insert()
	doc.submit()
	return doc


def make_payment_with_deduction(invoice, date, paid, deduction):
	"""Submit a Payment Entry against the invoice for the amount paid plus a write-off deduction."""
	doc = get_payment_entry("Sales Invoice", invoice.name, party_amount=paid + deduction)
	doc.posting_date = date
	doc.reference_no, doc.reference_date = "ARC", date
	doc.paid_amount = doc.received_amount = paid
	doc.append(
		"deductions",
		{"account": f"Write Off - {ABBR}", "cost_center": f"Main - {ABBR}", "amount": deduction},
	)
	doc.insert()
	doc.submit()
	return doc


def reconcile(payment, invoice):
	"""Allocate an unallocated payment to an invoice with the Payment Reconciliation tool."""
	tool = frappe.get_doc(
		{
			"doctype": "Payment Reconciliation",
			"company": COMPANY,
			"party_type": "Customer",
			"party": invoice.customer,
			"receivable_payable_account": invoice.debit_to,
		}
	)
	tool.get_unreconciled_entries()
	payments = [row.as_dict() for row in tool.payments if row.reference_name == payment.name]
	invoices = [row.as_dict() for row in tool.invoices if row.invoice_number == invoice.name]
	tool.allocate_entries(frappe._dict(payments=payments, invoices=invoices))
	tool.reconcile()


def unreconcile(payment, invoice):
	"""Unlink a payment from an invoice with the Unreconcile Payment tool."""
	frappe.get_doc(
		{
			"doctype": "Unreconcile Payment",
			"company": COMPANY,
			"voucher_type": "Payment Entry",
			"voucher_no": payment.name,
			"allocations": [
				row
				for row in frappe.get_doc(
					{
						"doctype": "Unreconcile Payment",
						# v16 lists the allocations only for a given company
						"company": COMPANY,
						"voucher_type": "Payment Entry",
						"voucher_no": payment.name,
					}
				).get_allocations_from_payment()
				if row.reference_name == invoice.name
			],
		}
	).submit()
	frappe.db.commit()  # nosemgrep


def make_payment(invoice, date, amount=None):
	"""Submit a Payment Entry against the invoice."""
	doc = get_payment_entry("Sales Invoice", invoice.name, party_amount=amount)
	doc.posting_date = date
	doc.reference_no, doc.reference_date = "ARC", date
	doc.insert()
	doc.submit()
	return doc


def purge_transactions():
	"""Delete the test company's transactions, closings and closing balances."""
	frappe.db.rollback()
	closings = frappe.get_all(RCV, filters={"company": COMPANY}, pluck="name")
	if closings:
		# by closing, which is indexed: by company would lock every closing's rows
		frappe.db.delete(RCB, {"receivable_closing_voucher": ("in", closings)})
		frappe.db.delete("Receivable Closing Batch", {"parent": ("in", closings)})
		frappe.db.delete("Error Log", {"reference_doctype": RCV, "reference_name": ("in", closings)})
	frappe.db.delete(RCV, {"company": COMPANY})
	for doctype, children in TRANSACTIONS.items():
		if doctype in ("Payment Ledger Entry", "GL Entry"):
			frappe.db.delete(doctype, {"company": COMPANY})
			continue
		names = frappe.get_all(doctype, filters={"company": COMPANY}, pluck="name")
		for child in children:
			frappe.db.delete(child, {"parent": ("in", names)})
		frappe.db.delete(doctype, {"company": COMPANY})


def purge_everything():
	"""Delete the transactions, then the masters the class built."""
	frappe.set_user("Administrator")
	purge_transactions()
	for doctype in ("Customer", "Item", "Sales Person"):
		for name in frappe.get_all(doctype, filters={"name": ("like", "_ARC %")}, pluck="name"):
			frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
	for doctype, name in (
		("Payment Terms Template", TERMS),
		("Sales Partner", PARTNER),
		("Customer Group", CHILD_GROUP),
		("Customer Group", GROUP),
		("Territory", CHILD_TERRITORY),
		("Territory", TERRITORY),
	):
		frappe.delete_doc(doctype, name, force=True, ignore_missing=True)
	for fiscal_year in (FY1, FY2, FY3, FY4):
		frappe.delete_doc("Fiscal Year", fiscal_year, force=True, ignore_missing=True)
	frappe.delete_doc("Company", COMPANY, force=True, ignore_missing=True)
	if frappe.flags.arc_exchange_created:
		frappe.db.delete(
			"Currency Exchange", {"from_currency": "EUR", "to_currency": "USD", "date": "2015-01-01"}
		)
		frappe.flags.arc_exchange_created = False
	# the closing job runs in its own transaction, so the masters must be committed
	frappe.db.commit()  # nosemgrep

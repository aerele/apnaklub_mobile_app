# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Accounts Receivable with Closing Balance against the core Accounts Receivable report.

Real documents on a fresh company. The closing job commits, so a test cannot be rolled back: tearDown purges the
transactions and the class purges the masters.
"""

import hashlib
import inspect
import unittest
from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.report.accounts_receivable.accounts_receivable import (
	ReceivablePayableReport,
)
from erpnext.accounts.report.accounts_receivable.accounts_receivable import execute as core_execute
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	process_closing,
)
from apnaklub_mobile_app.apnaklub_mobile_app.report.accounts_receivable_with_closing_balance.accounts_receivable_with_closing_balance import (
	ClosingReceivablePayableReport,
	execute,
)
from apnaklub_mobile_app.apnaklub_mobile_app.report.accounts_receivable_with_closing_balance.closing_balances import (
	CLOSING_VOUCHER,
	get_applicable_closing,
)

FY1_END = "2016-03-31"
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
RANGES = ("range1", "range2", "range3", "range4")
SETTING = "use_receivable_closing_in_ar_report"
RCV, RCB = "Receivable Closing Voucher", "Receivable Closing Balance"
TRANSACTIONS = {
	"Payment Ledger Entry": [],
	"GL Entry": [],
	"Sales Invoice": ["Sales Invoice Item", "Sales Taxes and Charges", "Sales Team"],
	"Payment Entry": ["Payment Entry Reference", "Payment Entry Deduction"],
	"Journal Entry": ["Journal Entry Account"],
}


# Hashes of the ERPNext 14.92.14 methods the report overrides or relies on. When one changes after an
# upgrade, read the new core method, adjust the report class, then update the hash here.
CORE_METHOD_HASHES = {
	"get_data": "17fc9b9fbb642f46",
	"prepare_ple_query": "5cdf4a84b4151d2d",
	"prepare_conditions": "904a5a3fb726033a",
	"fetch_ple_in_buffered_cursor": "fe84993c128d7c41",
	"get_voucher_balance": "e41f2e57a2942e75",
	"update_voucher_balance": "66dd18271f46dc12",
	"init_voucher_balance": "39e26f586cf818ac",
	"build_voucher_dict": "d7f9f3ef91f28428",
	"build_data": "e06946f70655cee1",
	"set_ageing": "f0b8d52a3c49e934",
	"append_row": "54a4703571784101",
	"get_invoice_details": "3fee3feb6fc17e98",
	"get_future_payments": "5134a4934155c428",
	"get_return_entries": "adc61a98457a20e3",
	"get_party_details": "d8029251c86efae9",
	"set_party_details": "40fa21ad062d2f37",
	"set_invoice_details": "b243be16b7e8fde4",
}


class TestCoreReportDrift(unittest.TestCase):
	def test_the_core_methods_the_report_mirrors_are_unchanged(self):
		changed = [
			name
			for name, expected in CORE_METHOD_HASHES.items()
			if hashlib.sha256(inspect.getsource(getattr(ReceivablePayableReport, name)).encode()).hexdigest()[
				:16
			]
			!= expected
		]
		self.assertEqual(changed, [], "core ReceivablePayableReport changed: re-check the closing report")


class TestAccountsReceivableWithClosingBalance(FrappeTestCase):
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
		self.saved_setting = frappe.db.get_single_value("Apnaklub Settings", SETTING)
		self.set_setting(1)

	def tearDown(self):
		frappe.set_user("Administrator")
		self.set_setting(self.saved_setting)
		purge_transactions()
		# the closing job commits, so the test data is cleaned up with a commit too
		frappe.db.commit()  # nosemgrep

	def test_checkbox_off_gives_the_core_report(self):
		self.make_year_one_documents()
		self.close(FY1)
		self.set_setting(0)

		self.assertEqual(execute(self.filters()), core_execute(self.filters()))

	def test_checkbox_on_without_a_closing_gives_the_core_report(self):
		self.make_year_one_documents()
		# a closing that is submitted but not Completed does not count either
		frappe.get_doc({"doctype": RCV, "company": COMPANY, "fiscal_year": FY1}).insert().submit()
		frappe.flags.enqueue_after_commit = []

		self.assertIsNone(get_applicable_closing(frappe._dict(self.filters())))
		self.assertEqual(execute(self.filters()), core_execute(self.filters()))

	def test_outstanding_after_a_closing_equals_the_core_report(self):
		documents = self.make_year_one_documents()
		self.close(FY1)
		make_payment(documents["invoice"], "2016-06-15", 300)
		make_return(documents["settled"], 100, "2016-06-20")
		make_invoice(documents["new_customer"], 250, "2016-06-01")
		make_invoice(documents["invoice_customer"], 80, "2016-07-01")

		filters = self.filters("2016-09-30")
		result = execute(filters)
		self.assertEqual(outstanding_by_key(result), outstanding_by_key(core_execute(filters)))
		# the payment and the return after the closing sit in the closing rows, not in rows of their own
		for party in (documents["invoice_customer"], documents["settled_customer"]):
			closing_rows = [row for row in party_rows(result, party) if row.get("closing_voucher")]
			self.assertEqual(len(closing_rows), 1, party)
		self.assertEqual(len(party_rows(result, documents["new_customer"])), 1)

	def test_a_closing_row_shows_no_voucher_but_an_invoice_row_does(self):
		(customer,) = make_customers(1)
		make_invoice(customer, 1000, "2015-06-01")
		closing = self.close(FY1)
		new_invoice = make_invoice(customer, 50, "2016-04-02")

		closing_row, invoice_row = sorted(
			party_rows(execute(self.filters("2016-04-20")), customer), key=lambda row: row.posting_date
		)
		self.assertIsNone(closing_row.voucher_type)
		self.assertIsNone(closing_row.voucher_no)
		self.assertEqual(closing_row.closing_voucher, closing.name)
		self.assertEqual(
			(invoice_row.voucher_type, invoice_row.voucher_no), ("Sales Invoice", new_invoice.name)
		)
		self.assertFalse(invoice_row.get("closing_voucher"))

	def test_a_payment_and_a_credit_note_reduce_the_closing_row(self):
		(customer,) = make_customers(1)
		invoice = make_invoice(customer, 1000, "2015-06-01")
		self.close(FY1)
		make_payment(invoice, "2016-06-15", 400)
		make_return(invoice, 100, "2016-06-20")

		rows = party_rows(execute(self.filters("2016-09-30")), customer)
		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertTrue(row.closing_voucher)
		self.assertEqual((row.invoiced, row.paid, row.credit_note, row.outstanding), (1000, 400, 100, 500))

	def test_a_return_after_a_settled_group_makes_a_negative_zero_row(self):
		(customer,) = make_customers(1)
		invoice = make_invoice(customer, 500, "2015-06-01")
		make_credit_note(customer, 500, "2015-06-10")
		closing = self.close(FY1)
		# the group nets to zero in the closing, so it has no row to carry the return
		self.assertFalse(frappe.db.exists(RCB, {"receivable_closing_voucher": closing.name}))
		make_return(invoice, 100, "2016-06-20")

		filters = self.filters("2016-09-30")
		rows = party_rows(execute(filters), customer)
		self.assertEqual(len(rows), 1)
		self.assertTrue(rows[0].closing_voucher)
		self.assertEqual((rows[0].invoiced, rows[0].credit_note, rows[0].outstanding), (0, 100, -100))
		self.assertEqual(total_outstanding(execute(filters)), total_outstanding(core_execute(filters)))

	def test_a_closing_row_goes_to_the_last_ageing_bucket(self):
		(customer,) = make_customers(1)
		make_invoice(customer, 1000, "2015-06-01")
		self.close(FY1)
		make_invoice(customer, 50, "2016-04-02")

		# 20 days after the closing, where core would age the closing row into an early bucket
		for ranges in ((30, 60, 90, 120), (15, 30, 45, 60)):
			filters = {
				**self.filters("2016-04-20"),
				"ageing_based_on": "Posting Date",
				**dict(zip(("range1", "range2", "range3", "range4"), ranges, strict=True)),
			}
			closing_row, new_row = sorted(
				party_rows(execute(filters), customer), key=lambda row: row.posting_date
			)
			self.assertTrue(closing_row.closing_voucher)
			self.assertEqual(
				[closing_row[f"range{i}"] for i in range(1, 6)], [0, 0, 0, 0, 1000], f"closing row {ranges}"
			)
			self.assertEqual(closing_row.total_due, 1000)
			# the invoice after the closing is aged the way core ages it: 18 days
			early_bucket = [new_row[f"range{i}"] for i in range(1, 6)].index(50) + 1
			self.assertEqual(early_bucket, 1 if ranges[0] == 30 else 2, ranges)

	def test_the_closing_date_shows_only_the_closing_rows(self):
		customers = self.make_year_one_documents()
		closing = self.close(FY1)
		# entered after the closing but dated inside the closed year
		(late,) = make_customers(1, start=20)
		make_invoice(late, 777, "2015-08-01")
		make_payment(customers["invoice"], "2015-12-01", 100)

		data = as_rows(execute(self.filters(FY1_END)))
		self.assertTrue(data)
		self.assertTrue(all(row.closing_voucher == closing.name for row in data))
		self.assertNotIn(late, {row.party for row in data})
		closed = {
			(row.party, row.account): row.outstanding
			for row in frappe.get_all(
				RCB, {"receivable_closing_voucher": closing.name}, ["party", "account", "outstanding"]
			)
		}
		self.assertEqual({(row.party, row.party_account): row.outstanding for row in data}, closed)

	def test_a_date_inside_a_closed_year_shows_exactly_the_stored_closing_rows(self):
		customers = self.make_year_one_documents()
		closing = self.close(FY1)
		stored = stored_balances(closing)
		# entered after the closing but dated inside the closed year: the closing does not hold them
		(late,) = make_customers(1, start=20)
		make_invoice(late, 777, "2015-08-01")
		make_payment(customers["invoice"], "2015-12-01", 100)

		spy = patch.object(
			ClosingReceivablePayableReport,
			"prepare_ple_query",
			autospec=True,
			side_effect=ClosingReceivablePayableReport.prepare_ple_query,
		)
		with spy as ledger_reads:
			# 2015-06-20 is before the invoices of July and August 2015 the closing holds, and they show
			for report_date in ("2015-04-01", "2015-06-20", "2015-09-30"):
				filters = self.filters(report_date)
				self.assertEqual(
					get_applicable_closing(frappe._dict(filters)).name, closing.name, report_date
				)
				data = as_rows(execute(filters))
				self.assertTrue(all(row.closing_voucher == closing.name for row in data), report_date)
				self.assertEqual({(row.party, row.party_account): row.outstanding for row in data}, stored)
				self.assertNotIn(late, {row.party for row in data})
			# the ledger is not read inside the closed year, and is read after the closing date
			self.assertEqual(ledger_reads.call_count, 0)
			execute(self.filters("2016-09-30"))
			self.assertEqual(ledger_reads.call_count, 1)

	def test_three_closings_each_date_uses_the_closing_of_the_fiscal_year_it_falls_in(self):
		first, second, third = make_customers(3)
		old_invoice = make_invoice(first, 1000, "2015-06-01")
		other_invoice = make_invoice(second, 500, "2015-06-01")
		fy1 = self.close(FY1)
		make_payment(old_invoice, "2016-06-15", 400)
		make_invoice(third, 300, "2016-07-01")
		fy2 = self.close(FY2)
		make_payment(other_invoice, "2017-06-15", 200)
		make_invoice(first, 100, "2017-07-01")
		fy3 = self.close(FY3)
		make_invoice(second, 70, "2018-05-01")

		# (report date, closing it starts from, whether only the closing rows show, whether core gives the same)
		cases = (
			("2015-03-31", None, False, True),
			("2015-04-01", fy1, True, False),
			("2015-09-30", fy1, True, False),
			("2016-03-31", fy1, True, True),
			("2016-04-01", fy2, True, False),
			("2016-09-30", fy2, True, False),
			("2017-03-31", fy2, True, True),
			("2017-04-01", fy3, True, False),
			("2017-09-30", fy3, True, False),
			("2018-03-31", fy3, True, True),
			("2018-06-30", fy3, False, True),
		)
		for report_date, closing, only_closing_rows, equals_core in cases:
			with self.subTest(report_date):
				filters = self.filters(report_date)
				result = execute(filters)
				closing_names = {row.closing_voucher for row in as_rows(result) if row.closing_voucher}
				self.assertEqual(closing_names, {closing.name} if closing else set())
				if closing:
					self.assertEqual(all(row.closing_voucher for row in as_rows(result)), only_closing_rows)
				if only_closing_rows:
					shown = {(row.party, row.party_account): row.outstanding for row in as_rows(result)}
					self.assertEqual(shown, stored_balances(closing))
				if equals_core:
					self.assertEqual(outstanding_by_key(result), outstanding_by_key(core_execute(filters)))

	def test_party_currency_and_party_account_modes_equal_the_core_report(self):
		usd, eur = make_customers(2)
		make_invoice(usd, 500, "2015-06-01")
		invoice = make_invoice(
			eur, 1000, "2015-06-01", account=DEBTORS_EUR, currency="EUR", conversion_rate=1.1
		)
		self.close(FY1)
		make_payment(invoice, "2016-06-15", 400)
		make_invoice(eur, 200, "2016-07-01", account=DEBTORS_EUR, currency="EUR", conversion_rate=1.1)

		for extra in ({}, {"in_party_currency": 1}, {"party_account": DEBTORS_EUR}):
			filters = {**self.filters("2016-09-30"), **extra}
			result, core = execute(filters), core_execute(filters)
			self.assertEqual(outstanding_by_key(result), outstanding_by_key(core), extra)
			self.assertEqual(
				outstanding_by_key(result, "outstanding_in_account_currency"),
				outstanding_by_key(core, "outstanding_in_account_currency"),
				extra,
			)
			eur_row = party_rows(result, eur)[0]
			self.assertTrue(eur_row.closing_voucher)
			self.assertEqual(eur_row.currency, "EUR" if extra else "USD", extra)

	def test_group_by_party_subtotals_and_total_equal_the_core_report(self):
		first, second, third = make_customers(3)
		make_invoice(first, 100, "2015-06-01")
		make_invoice(second, 200, "2015-06-01")
		self.close(FY1)
		# the first party has rows both from the closing and after it, with other parties in between
		make_invoice(first, 40, "2016-06-01")
		make_invoice(third, 300, "2016-06-02")

		filters = {**self.filters("2016-09-30"), "group_by_party": 1}
		result, core = execute(filters), core_execute(filters)
		self.assertEqual(totals_by_party(result), totals_by_party(core))
		self.assertEqual(
			[row["party"] for row in as_dicts(result) if row.get("bold")],
			[row["party"] for row in as_dicts(core) if row.get("bold")],
			"each party has exactly one subtotal, in the same order",
		)

	def test_filters_the_closings_cannot_answer_give_the_core_report(self):
		first, *_ = self.make_filter_documents()
		self.close(FY1)
		make_invoice(first, 40, "2016-06-01", sales_team=[sales_person_row()])

		# (filter, whether core can run it with the value: a made-up dimension has no ledger column)
		cases = (
			({"cost_center": f"Main - {ABBR}"}, True),
			({"finance_book": "_ARC Book"}, True),
			({"sales_person": SALES_PERSON}, True),
			({"for_revaluation_journals": 1}, True),
			({"party_type": "Shareholder"}, True),
			({"project": "_ARC Project"}, False),
		)
		saved = frappe.flags.accounting_dimensions
		# a dimension the site does not have: the filter is only looked at, never run on the ledger
		frappe.flags.accounting_dimensions = [frappe._dict(fieldname="project")]
		try:
			for extra, core_can_run in cases:
				for report_date in ("2015-12-31", "2016-09-30"):
					with self.subTest(extra=extra, report_date=report_date):
						filters = {**self.filters(report_date), **extra}
						self.assertIsNone(get_applicable_closing(frappe._dict(filters)))
						if core_can_run:
							self.assertEqual(execute(filters), core_execute(filters))
		finally:
			frappe.flags.accounting_dimensions = saved

	def test_each_supported_filter_narrows_the_stored_rows_inside_a_closed_year(self):
		first, second, third = self.make_filter_documents()
		closing = self.close(FY1)
		stored = stored_balances(closing)
		self.assertEqual(len(stored), 4)

		# (name, filter, parties kept, account kept)
		cases = (
			("company", {"company": COMPANY}, {first, second, third}, None),
			("party type", {"party_type": "Customer"}, {first, second, third}, None),
			("party", {"party": [second, third]}, {second, third}, None),
			("party account", {"party_account": DEBTORS_2}, {first, second}, DEBTORS_2),
			("customer group with child group", {"customer_group": GROUP}, {first, second}, None),
			("child customer group", {"customer_group": CHILD_GROUP}, {first}, None),
			("territory with child territory", {"territory": TERRITORY}, {first, second}, None),
			("child territory", {"territory": CHILD_TERRITORY}, {first}, None),
			("payment terms template", {"payment_terms_template": TERMS}, {first}, None),
			("sales partner", {"sales_partner": PARTNER}, {first}, None),
			(
				"customer group and territory",
				{"customer_group": GROUP, "territory": CHILD_TERRITORY},
				{first},
				None,
			),
		)
		for name, extra, parties, account in cases:
			with self.subTest(name):
				filters = {**self.filters("2015-12-31"), **extra}
				self.assertEqual(get_applicable_closing(frappe._dict(filters)).name, closing.name)
				data = as_rows(execute(filters))
				self.assertTrue(all(row.closing_voucher == closing.name for row in data))
				expected = {
					key: value
					for key, value in stored.items()
					if key[0] in parties and account in (None, key[1])
				}
				self.assertEqual({(row.party, row.party_account): row.outstanding for row in data}, expected)

		# a company with no closing gives the core report
		filters = {**self.filters("2015-12-31"), "company": "_ARC Other Co"}
		self.assertIsNone(get_applicable_closing(frappe._dict(filters)))

	def test_the_views_and_ageing_fields_work_on_the_stored_rows_inside_a_closed_year(self):
		first, second, third = self.make_filter_documents()
		self.close(FY1)
		per_party = {first: 1200, second: 500, third: 300}

		# one row per party whatever its accounts
		result = execute({**self.filters("2015-12-31"), "ignore_accounts": 1})
		self.assertEqual({row.party: row.outstanding for row in as_rows(result)}, per_party)
		self.assertEqual(len(as_rows(result)), 3)

		# a subtotal row per party
		result = execute({**self.filters("2015-12-31"), "group_by_party": 1})
		subtotals = totals_by_party(result)
		self.assertEqual({party: subtotals[party] for party in per_party}, per_party)

		# a stored row is in the last bucket whatever the ranges and the ageing basis
		for ageing_based_on in ("Due Date", "Posting Date"):
			for ranges in ((30, 60, 90, 120), (15, 30, 45, 60)):
				with self.subTest(ageing_based_on=ageing_based_on, ranges=ranges):
					filters = {
						**self.filters("2015-12-31"),
						"ageing_based_on": ageing_based_on,
						**dict(zip(RANGES, ranges, strict=True)),
					}
					for row in as_rows(execute(filters)):
						self.assertEqual([row[name] for name in RANGES], [0, 0, 0, 0], row.party)
						self.assertEqual(row.range5, row.outstanding, row.party)

	def test_the_supported_filters_after_the_closing_date_equal_the_core_report(self):
		first, second, third = self.make_filter_documents()
		self.close(FY1)
		make_payment(self.invoices[first], "2016-06-15", 300)
		make_invoice(first, 40, "2016-06-01")
		make_invoice(second, 60, "2016-06-02", account=DEBTORS_2)
		make_invoice(third, 80, "2016-06-03")

		cases = (
			{},
			{"party_type": "Customer"},
			{"party": [second, third]},
			{"party_account": DEBTORS_2},
			{"customer_group": GROUP},
			{"customer_group": CHILD_GROUP},
			{"territory": TERRITORY},
			{"territory": CHILD_TERRITORY},
			{"payment_terms_template": TERMS},
			{"sales_partner": PARTNER},
			{"ignore_accounts": 1},
			{"group_by_party": 1},
		)
		for extra in cases:
			with self.subTest(extra):
				filters = {**self.filters("2016-09-30"), **extra}
				self.assertTrue(get_applicable_closing(frappe._dict(filters)))
				result = execute(filters)
				self.assertEqual(outstanding_by_party(result), outstanding_by_party(core_execute(filters)))
				self.assertTrue(any(row.closing_voucher for row in as_rows(result)))

	def test_the_ledger_after_the_closing_is_limited_to_customers(self):
		self.make_year_one_documents()
		self.close(FY1)
		make_invoice(make_customers(1, start=30)[0], 60, "2016-06-01")

		report = ClosingReceivablePayableReport(
			frappe._dict(self.filters("2016-09-30")), get_applicable_closing(frappe._dict(self.filters()))
		)
		report.run({"account_type": "Receivable", "naming_by": ["Selling Settings", "cust_master_name"]})
		self.assertIn("`party_type`='Customer'", report.ple_query.get_sql().replace('"', "`"))

	def test_group_by_voucher_equals_the_core_report_per_party(self):
		first, second = make_customers(2)
		make_invoice(first, 100, "2015-06-01")
		other = make_invoice(first, 300, "2015-06-02", account=DEBTORS_2)
		eur = make_invoice(
			second, 200, "2015-06-01", account=DEBTORS_EUR, currency="EUR", conversion_rate=1.1
		)
		self.close(FY1)
		make_payment(other, "2016-06-15", 100)
		make_payment(eur, "2016-06-16", 50)
		make_invoice(first, 25, "2016-06-20")

		filters = {**self.filters("2016-09-30"), "ignore_accounts": 1}
		result = execute(filters)
		self.assertEqual(outstanding_by_party(result), outstanding_by_party(core_execute(filters)))
		for party in (first, second):
			closing_rows = [row for row in party_rows(result, party) if row.get("closing_voucher")]
			self.assertEqual(len(closing_rows), 1, party)

	def test_a_payment_against_a_closed_credit_note_lands_on_the_closing_row(self):
		(customer,) = make_customers(1)
		invoice = make_invoice(customer, 1000, "2015-06-01")
		credit_note = make_return(invoice, 300, "2015-06-05", own_outstanding=True)
		self.close(FY1)
		# a refund of the credit note after the closing
		make_payment(credit_note, "2016-06-15")

		filters = self.filters("2016-09-30")
		result = execute(filters)
		self.assertEqual(outstanding_by_key(result), outstanding_by_key(core_execute(filters)))
		rows = party_rows(result, customer)
		self.assertEqual(len(rows), 1)
		self.assertTrue(rows[0].closing_voucher)

	def test_the_documents_read_for_details_are_only_the_ones_after_the_closing(self):
		old, new = make_customers(2)
		old_invoice = make_invoice(old, 1000, "2015-06-01", sales_team=[sales_person_row()])
		new_invoice = make_invoice(new, 400, "2016-06-01", sales_team=[sales_person_row()])
		closed_return = make_return(make_invoice(old, 20, "2015-06-02"), 10, "2015-06-05")
		self.close(FY1)
		old_return = make_return(old_invoice, 100, "2016-06-05")
		new_return = make_return(new_invoice, 50, "2016-06-06")
		make_payment(new_invoice, "2016-10-15", 100)

		filters = {**self.filters("2016-09-30"), "show_sales_person": 1, "show_future_payments": 1}
		report = ClosingReceivablePayableReport(
			frappe._dict(filters), get_applicable_closing(frappe._dict(filters))
		)
		_columns, data, *_ = report.run(
			{"account_type": "Receivable", "naming_by": ["Selling Settings", "cust_master_name"]}
		)

		self.assertNotIn(old_invoice.name, report.invoice_details)
		self.assertIn(new_invoice.name, report.invoice_details)
		self.assertEqual(report.invoice_details[new_invoice.name].sales_team, [SALES_PERSON])
		self.assertEqual(set(report.return_entries), {old_return.name, new_return.name})
		self.assertNotIn(closed_return.name, report.return_entries)
		new_row = next(row for row in data if row.get("voucher_no") == new_invoice.name)
		self.assertEqual((new_row.sales_person, new_row.future_amount), (SALES_PERSON, 100))
		self.assertTrue(all("sales_person" not in row for row in data if row.get("closing_voucher")))

		# on the closing date nothing after it is read at all
		filters["report_date"] = FY1_END
		report = ClosingReceivablePayableReport(
			frappe._dict(filters), get_applicable_closing(frappe._dict(filters))
		)
		report.run({"account_type": "Receivable", "naming_by": ["Selling Settings", "cust_master_name"]})
		self.assertEqual(
			(dict(report.invoice_details), dict(report.return_entries), dict(report.future_payments)),
			({}, {}, {}),
		)

	def make_filter_documents(self):
		"""Three customers of different groups, territories, terms and partner, with one closed year of invoices.

		The first has a child group and territory, the terms and the partner, and two accounts. The second has the
		parent group and territory. The third has none of these. Their attributes are set after the invoices, so
		the invoices keep the dates and amounts given here.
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

	def make_year_one_documents(self):
		"""Open, partly paid, settled and credit-note parties for the first year."""
		invoice_name, settled_name, new = make_customers(3)
		invoice = make_invoice(invoice_name, 1000, "2015-06-01")
		make_payment(invoice, "2015-06-15", 400)
		settled = make_invoice(settled_name, 500, "2015-06-01")
		make_payment(settled, "2015-06-10")
		make_invoice(settled_name, 200, "2015-07-01")
		make_credit_note(invoice_name, 50, "2015-08-01")
		return {
			"invoice": invoice,
			"settled": settled,
			"invoice_customer": invoice_name,
			"settled_customer": settled_name,
			"new_customer": new,
		}

	def close(self, fiscal_year):
		doc = frappe.get_doc({"doctype": RCV, "company": COMPANY, "fiscal_year": fiscal_year}).insert()
		doc.submit()
		frappe.flags.enqueue_after_commit = []
		process_closing(doc.name)
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Completed")
		return doc

	def test_a_date_inside_a_closed_year_shows_the_stored_figures_whatever_happens_after(self):
		(customer,) = make_customers(1)
		invoice = make_invoice(customer, 1000, "2015-06-01")
		payment = make_payment(invoice, "2016-04-05", 400)
		closing = self.close(FY1)
		stored = stored_balances(closing)
		# the payment is dated after the year end, so the closing holds the year-end outstanding
		self.assertEqual(stored, {(customer, DEBTORS): 1000})
		payment.cancel()

		inside = execute(self.filters("2015-12-31"))
		self.assertEqual({(row.party, row.party_account): row.outstanding for row in as_rows(inside)}, stored)
		filters = self.filters("2016-09-30")
		after = execute(filters)
		self.assertEqual(outstanding_by_key(after), {(customer, DEBTORS): 1000})
		self.assertEqual(outstanding_by_key(after), outstanding_by_key(core_execute(filters)))

	def test_a_date_after_the_closing_date_uses_the_closing_of_its_fiscal_year(self):
		documents = self.make_year_one_documents()
		fy1 = self.close(FY1)
		make_payment(documents["invoice"], "2016-04-02", 100)

		# (report date, closing it starts from)
		cases = (
			("2015-03-31", None),
			("2015-04-01", fy1),
			("2016-03-31", fy1),
			("2016-04-01", fy1),
			("2016-04-09", fy1),
			("2016-04-10", fy1),
			("2016-09-30", fy1),
		)
		for report_date, expected in cases:
			with self.subTest(report_date):
				filters = self.filters(report_date)
				closing = get_applicable_closing(frappe._dict(filters))
				self.assertEqual(closing.name if closing else None, expected.name if expected else None)
		# after the closing date the closing plus the ledger equal the core report
		for report_date in ("2016-04-01", "2016-04-09", "2016-04-10"):
			with self.subTest(report_date):
				filters = self.filters(report_date)
				result = execute(filters)
				self.assertEqual(outstanding_by_key(result), outstanding_by_key(core_execute(filters)))
				self.assertTrue(any(row.closing_voucher for row in as_rows(result)))
		self.assertEqual(execute(self.filters("2015-03-31")), core_execute(self.filters("2015-03-31")))

	def test_invoice_details_are_read_only_for_the_rows_shown(self):
		first, second = make_customers(2)
		make_invoice(first, 1000, "2015-06-01")
		self.close(FY1)
		shown = make_invoice(first, 50, "2016-04-02", po_no="LPO-SHOWN")
		other = make_invoice(second, 70, "2016-04-03", po_no="LPO-OTHER")
		filters = {**self.filters("2016-09-30"), "party": [first]}

		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			result = execute(filters)
		queried = [
			value
			for call in sql.call_args_list
			if "`tabSales Invoice`" in str(call.args[0]) and "po_no" in str(call.args[0])
			for value in call.args[1][0]
		]
		self.assertEqual(queried, [shown.name])
		self.assertNotIn(other.name, str(sql.call_args_list))
		row = next(row for row in as_rows(result) if row.get("voucher_no") == shown.name)
		self.assertEqual((row.po_no, str(row.due_date)), ("LPO-SHOWN", str(add_days("2016-04-02", 30))))

		# in chunks of one the rows come out the same
		with patch(f"{ClosingReceivablePayableReport.__module__}.DETAILS_CHUNK", 1):
			self.assertEqual(execute(filters), result)

	def test_party_details_are_read_in_batches_and_equal_the_core_values(self):
		customers = make_customers(5)
		for customer in customers:
			make_invoice(customer, 100, "2015-06-01")
		self.close(FY1)
		for customer in customers:
			make_invoice(customer, 50, "2016-06-01")
		filters = self.filters("2016-09-30")

		with patch(f"{ClosingReceivablePayableReport.__module__}.PARTY_CHUNK", 2):
			report, result = self.run_report(filters, count="customer_primary_contact")
		# five parties in batches of two, not one query per party
		self.assertEqual(len(report.queries), 3)
		self.assertEqual(set(report.party_details), set(customers))
		for party, details in report.party_details.items():
			self.assertEqual(list(details.items()), list(self.core_party_details(filters, party).items()))
		self.assertEqual(outstanding_by_key(result), outstanding_by_key(core_execute(filters)))

	def test_party_details_with_a_sales_partner_filter_equal_the_core_values(self):
		first, *_ = self.make_filter_documents()
		self.close(FY1)
		filters = {**self.filters("2016-09-30"), "sales_partner": PARTNER}
		report, _result = self.run_report(filters, count="customer_primary_contact")
		self.assertEqual(len(report.queries), 1)
		self.assertEqual(
			list(report.party_details[first].items()), list(self.core_party_details(filters, first).items())
		)
		self.assertEqual(report.party_details[first].default_sales_partner, PARTNER)

	def test_a_single_party_run_does_not_read_the_returns_of_other_customers(self):
		first, second = make_customers(2)
		first_old = make_invoice(first, 1000, "2015-06-01")
		second_old = make_invoice(second, 500, "2015-06-02")
		self.close(FY1)
		first_new = make_invoice(first, 400, "2016-06-01")
		closed_return = make_return(first_old, 100, "2016-06-05")
		new_return = make_return(first_new, 50, "2016-06-06")
		other_return = make_return(second_old, 30, "2016-06-07")
		filters = {**self.filters("2016-09-30"), "party": [first]}

		report, result = self.run_report(filters)
		self.assertEqual(set(report.return_entries), {closed_return.name, new_return.name})
		self.assertNotIn(other_return.name, report.return_entries)
		# a return of a closed invoice still lands on the closing row, and the figures equal core
		self.assertEqual(outstanding_by_key(result), {(first, DEBTORS): 1250})
		self.assertEqual(outstanding_by_key(result), outstanding_by_key(core_execute(filters)))

		report, _result = self.run_report(self.filters("2016-09-30"))
		self.assertEqual(set(report.return_entries), {closed_return.name, new_return.name, other_return.name})

	def test_details_are_not_looked_up_for_payments_and_settled_rows(self):
		(customer,) = make_customers(1)
		make_invoice(customer, 1000, "2015-06-01")
		self.close(FY1)
		shown = make_invoice(customer, 50, "2016-04-02", po_no="LPO-SHOWN")
		settled = make_invoice(customer, 70, "2016-04-03", po_no="LPO-SETTLED")
		make_payment(settled, "2016-04-04")
		advance = make_advance(customer, 40, "2016-04-05")
		journal = make_journal_invoice(customer, 90, "2016-04-06", "BILL-SHOWN")
		filters = {**self.filters("2016-09-30"), "party": [customer]}

		report, result = self.run_report(filters)
		queried = {"Sales Invoice": [], "Journal Entry": []}
		for query, names in report.detail_queries:
			for doctype in queried:
				if f"`tab{doctype}`" in query:
					queried[doctype] += list(names)
		# the payment row and the settled invoice are shown nowhere, so nothing reads them
		self.assertEqual(queried, {"Sales Invoice": [shown.name], "Journal Entry": [journal.name]})
		rows = {row.voucher_no: row for row in as_rows(result) if row.get("voucher_no")}
		self.assertIn(advance.name, rows)
		self.assertNotIn(settled.name, rows)
		self.assertEqual(
			(rows[shown.name].po_no, str(rows[shown.name].due_date)),
			("LPO-SHOWN", str(add_days("2016-04-02", 30))),
		)
		self.assertEqual(
			(rows[journal.name].bill_no, str(rows[journal.name].due_date)),
			("BILL-SHOWN", str(add_days("2016-04-06", 30))),
		)

		# in chunks of one the rows come out the same
		with patch(f"{ClosingReceivablePayableReport.__module__}.DETAILS_CHUNK", 1):
			self.assertEqual(execute(filters), result)

	def run_report(self, filters, count=None):
		"""The report after a run, with the queries it sent: those with `count` in them and those of the details."""
		filters = frappe._dict(filters)
		report = ClosingReceivablePayableReport(filters, get_applicable_closing(filters))
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			result = report.run(
				{"account_type": "Receivable", "naming_by": ["Selling Settings", "cust_master_name"]}
			)
		calls = [(str(call.args[0]), call.args[1:]) for call in sql.call_args_list]
		report.queries = [query for query, _args in calls if count and count in query]
		report.detail_queries = [
			(query, args[0][0]) for query, args in calls if ("po_no" in query or "bill_no" in query) and args
		]
		return report, result

	def core_party_details(self, filters, party):
		core = ReceivablePayableReport(frappe._dict(filters))
		core.filters.update({"account_type": "Receivable"})
		core.set_defaults()
		return core.get_party_details(party)

	def filters(self, report_date="2016-09-30"):
		return {
			"company": COMPANY,
			"report_date": report_date,
			"ageing_based_on": "Due Date",
			"range1": 30,
			"range2": 60,
			"range3": 90,
			"range4": 120,
		}

	def set_setting(self, value):
		frappe.db.set_single_value("Apnaklub Settings", SETTING, value)
		# the report reads the setting in a fresh transaction
		frappe.db.commit()  # nosemgrep


# Result helpers. The report returns (columns, data, message, chart, report_summary, skip_total_row).


def as_dicts(result):
	return result[1]


def as_rows(result):
	return [frappe._dict(row) for row in result[1] if row.get("party") and not row.get("bold")]


def party_rows(result, party):
	return [row for row in as_rows(result) if row.party == party]


def outstanding_by_key(result, field="outstanding"):
	"""Outstanding per party and account, leaving out the keys that net to zero."""
	totals = {}
	for row in as_rows(result):
		key = (row.party, row.party_account)
		totals[key] = flt(totals.get(key, 0) + flt(row.get(field)), 2)
	return {key: value for key, value in totals.items() if value}


def stored_balances(closing):
	"""The outstanding of each party and account the closing holds."""
	return {
		(row.party, row.account): row.outstanding
		for row in frappe.get_all(
			RCB, {"receivable_closing_voucher": closing.name}, ["party", "account", "outstanding"]
		)
	}


def outstanding_by_party(result):
	totals = {}
	for row in as_rows(result):
		totals[row.party] = flt(totals.get(row.party, 0) + flt(row.outstanding), 2)
	return {party: value for party, value in totals.items() if value}


def total_outstanding(result):
	return flt(sum(flt(row.outstanding) for row in as_rows(result)), 2)


def totals_by_party(result):
	return {row["party"]: flt(row["outstanding"], 2) for row in as_dicts(result) if row.get("bold")}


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


def make_advance(customer, amount, date):
	"""Submit a Payment Entry of the customer that is against no invoice."""
	doc = frappe.new_doc("Payment Entry")
	doc.update(
		{
			"company": COMPANY,
			"payment_type": "Receive",
			"party_type": "Customer",
			"party": customer,
			"posting_date": date,
			"paid_from": DEBTORS,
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


def make_journal_invoice(customer, amount, date, bill_no):
	"""Submit a Journal Entry that books an invoice of the customer."""
	doc = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"company": COMPANY,
			"posting_date": date,
			"bill_no": bill_no,
			"bill_date": date,
			"due_date": add_days(date, 30),
			"accounts": [
				{
					"account": DEBTORS,
					"party_type": "Customer",
					"party": customer,
					"debit_in_account_currency": amount,
				},
				{"account": CASH, "credit_in_account_currency": amount},
			],
		}
	)
	doc.insert()
	doc.submit()
	return doc


def make_credit_note(customer, amount, date):
	"""Submit a credit note that is not against any invoice."""
	return make_invoice(customer, amount, date, is_return=1, qty=-1)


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
	frappe.db.delete(RCB, {"company": COMPANY})
	closings = frappe.get_all(RCV, filters={"company": COMPANY}, pluck="name")
	if closings:
		frappe.db.delete("Receivable Closing Customer", {"parent": ("in", closings)})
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

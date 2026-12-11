# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Accounts Receivable that starts from a Receivable Closing Voucher instead of the whole ledger.

Each party and account of the closing becomes one row. The closing is the latest Completed one whose fiscal
year has started on the report date. A report date inside that fiscal year (up to the closing date) shows only
the closing rows as stored, with nothing recalculated and no ledger read, so they can include invoices dated
after the report date and payments made after the year end. A report date after the closing date reads the
ledger from the day after the closing date. A report date before the first closed year runs the core report.

The closing holds the balance exactly as at its closing date, so every entry dated after it is read from the
ledger, including a payment of a closed invoice, which is added to that customer's closing row. Outstanding
then equals core, but once such an invoice is fully paid core no longer lists it, while the closing row still
counts it in Invoiced and Paid, so those two columns can be higher than core's.

The details of an invoice (due date, Customer LPO, sales team) are read only for the vouchers shown, after
the ledger is read: Sales Invoice details for Sales Invoice rows and Journal Entry details for Journal Entry
rows, only when the row has an outstanding. The closing rows need none. The Customer details of the parties
shown are read in batches, and a report on given parties reads only their returns.

Mirrors ERPNext 14.92.14 ReceivablePayableReport (accounts_receivable.py). These core methods are overridden
or copied here, or relied on by the closing rows, and test_accounts_receivable_with_closing_balance pins a
hash of each so an upgrade fails there: get_data, prepare_ple_query, fetch_ple_in_buffered_cursor,
get_voucher_balance, set_ageing, append_row, get_invoice_details, get_future_payments, get_return_entries
(overridden or copied), get_party_details (its fields are copied), and update_voucher_balance,
init_voucher_balance, build_voucher_dict, build_data, prepare_conditions, set_party_details,
set_invoice_details (relied on). append_row blanks Voucher Type and Voucher No of the closing rows after
core has built them.
"""

from collections import OrderedDict

import frappe
from erpnext.accounts.report.accounts_receivable.accounts_receivable import ReceivablePayableReport
from frappe.utils import create_batch, flt, getdate

from apnaklub_mobile_app.apnaklub_mobile_app.report.accounts_receivable_with_closing_balance.closing_balances import (
	CLOSING_VOUCHER,
	fetch_closing_rows,
	find_pre_closing_vouchers,
	get_applicable_closing,
)

AMOUNT_FIELDS = ("invoiced", "paid", "credit_note")
DETAILS_CHUNK = 1000
PARTY_CHUNK = 500


def execute(filters=None):
	filters = frappe._dict(filters or {})
	args = {"account_type": "Receivable", "naming_by": ["Selling Settings", "cust_master_name"]}
	closing = get_applicable_closing(filters)
	if not closing:
		return ReceivablePayableReport(filters).run(args)
	return ClosingReceivablePayableReport(filters, closing).run(args)


class ClosingReceivablePayableReport(ReceivablePayableReport):
	def __init__(self, filters, closing):
		super().__init__(filters)
		self.closing = closing
		self.closing_date = getdate(closing.closing_date)
		# the report date is in the closed year: only the closing rows are shown
		self.inside_closed_year = self.filters.report_date <= self.closing_date
		self.closed_vouchers = set()

	def get_data(self):
		self.get_sales_invoices_or_customers_based_on_sales_person()
		self.get_future_payments()
		self.get_return_entries()
		self.get_exchange_rate_revaluations()

		self.data = []
		self.voucher_balance = OrderedDict()
		self.add_closing_rows()
		if not self.inside_closed_year:
			self.prepare_ple_query()
			# the Raw SQL and Unbuffered methods cannot send an entry to a closing row
			self.fetch_ple_in_buffered_cursor()
		self.keep_parties_together()

		# after the ledger, so only the vouchers and parties shown are looked up
		self.shown_rows = [row for row in self.voucher_balance.values() if self.has_outstanding(row)]
		self.get_invoice_details()
		self.get_party_details_in_batches()
		self.build_delivery_note_map()
		self.build_data()

	def prepare_ple_query(self):
		super().prepare_ple_query()
		# only Customers are closed, so no other party type has a closing row to continue from
		self.ple_query = self.ple_query.where(
			(self.ple.posting_date > self.closing_date) & (self.ple.party_type == "Customer")
		)

	def fetch_ple_in_buffered_cursor(self):
		self.ple_entries = self.ple_query.run(as_dict=True)
		self.closed_vouchers = find_pre_closing_vouchers(
			self.filters.company,
			self.closing_date,
			{
				self.get_against_voucher(ple)
				for ple in self.ple_entries
				if ple.voucher_no != ple.against_voucher_no
			},
		)
		for ple in self.ple_entries:
			self.init_voucher_balance(ple)
		for ple in self.ple_entries:
			self.update_voucher_balance(ple)
		delattr(self, "ple_entries")

	def get_voucher_balance(self, ple):
		"""With show_future_payments, future payments against pre-closing invoices do not match closing rows.

		The outstanding stays right.
		"""
		row = super().get_voucher_balance(ple)
		if row is None or self.get_against_voucher(ple) not in self.closed_vouchers:
			return row
		# the invoice is inside the closing, so the entry lands on the closing row of its party and account
		return self.get_closing_row(ple)

	def get_against_voucher(self, ple):
		"""The (account, type, name) the entry settles, following a return to its invoice like core does."""
		against = (ple.against_voucher_type, ple.against_voucher_no)
		if ple.against_voucher_type in ("Sales Invoice", "Purchase Invoice"):
			against = (
				ple.against_voucher_type,
				self.return_entries.get(ple.against_voucher_no) or against[1],
			)
		# the account is part of the key, as in core and in the closing: another account is another row
		return (ple.account, *against)

	def set_ageing(self, row):
		if row.voucher_type != CLOSING_VOUCHER:
			return super().set_ageing(row)
		# a closing row has no due date to age from, so all of it goes to the last bucket
		row.range1 = row.range2 = row.range3 = row.range4 = 0.0
		row.range5 = row.total_due = row.outstanding

	def append_row(self, row):
		super().append_row(row)
		if row.voucher_type == CLOSING_VOUCHER:
			# the summed row is not one voucher: show no voucher, keep the closing name apart from the columns
			row.closing_voucher = row.voucher_no
			row.voucher_type = row.voucher_no = None

	def add_closing_rows(self):
		for data in fetch_closing_rows(self.closing, self.filters):
			row = self.get_closing_row(data)
			use_account_currency = self.filters.get("in_party_currency") or self.filters.get("party_account")
			for field in AMOUNT_FIELDS:
				row[field] = data[f"{field}_in_account_currency"] if use_account_currency else data[field]
				row[f"{field}_in_account_currency"] = data[f"{field}_in_account_currency"]

	def get_closing_row(self, entry):
		"""The row of the party and account, with zero amounts when the closing had none for them."""
		key = self.get_closing_key(entry)
		if key not in self.voucher_balance:
			closing_entry = frappe._dict(
				voucher_type=CLOSING_VOUCHER,
				voucher_no=self.closing.name,
				against_voucher_type=CLOSING_VOUCHER,
				against_voucher_no=self.closing.name,
				party_type=entry.party_type,
				party=entry.party,
				account=entry.account,
				account_currency=entry.account_currency,
				posting_date=self.closing_date,
			)
			self.init_voucher_balance(closing_entry)
			self.voucher_balance[key].party_type = entry.party_type
		return self.voucher_balance[key]

	def get_closing_key(self, entry):
		if self.filters.get("ignore_accounts"):
			return (CLOSING_VOUCHER, self.closing.name, entry.party)
		return (entry.account, CLOSING_VOUCHER, self.closing.name, entry.party)

	def keep_parties_together(self):
		# core adds a subtotal whenever the party changes, so a party must not be split in two
		if self.filters.get("group_by_party"):
			ordered = sorted(self.voucher_balance.items(), key=lambda item: item[1].party.casefold())
			self.voucher_balance = OrderedDict(ordered)

	# These read less than core reads: only the rows shown, and only after the closing date.
	# They mirror core v14 (see the module docstring): the drift test fails when core changes.

	def has_outstanding(self, row):
		"""Whether build_data can show the row: an outstanding that does not round to zero."""
		minimum = 1.0 / 10**self.currency_precision
		return (
			abs(flt(row.invoiced - row.paid - row.credit_note, self.currency_precision)) >= minimum
			or abs(
				flt(
					row.invoiced_in_account_currency
					- row.paid_in_account_currency
					- row.credit_note_in_account_currency,
					self.currency_precision,
				)
			)
			>= minimum
		)

	def get_invoice_details(self):
		"""Details of the invoices on the rows shown, read by name. A closing row has none."""
		self.invoice_details = frappe._dict()
		dates = (self.closing_date, self.filters.report_date)
		invoices = [row.voucher_no for row in self.shown_rows if row.voucher_type == "Sales Invoice"]
		for chunk in create_batch(invoices, DETAILS_CHUNK):
			found = self.get_sales_invoices(chunk, dates)
			if self.filters.show_sales_person:
				self.get_sales_team([invoice.name for invoice in found])
		journals = [row.voucher_no for row in self.shown_rows if row.voucher_type == "Journal Entry"]
		for chunk in create_batch(journals, DETAILS_CHUNK):
			self.get_journal_entries(chunk, dates)

	def get_party_details_in_batches(self):
		"""The names, groups and territories of the parties shown, so core finds them without a query each."""
		if self.account_type != "Receivable":
			return
		fields = ["customer_name", "territory", "customer_group", "customer_primary_contact"]
		if self.filters.get("sales_partner"):
			fields.append("default_sales_partner")
		parties = sorted({row.party for row in self.shown_rows})
		for chunk in create_batch(parties, PARTY_CHUNK):
			found = {
				customer.pop("name"): customer
				for customer in frappe.get_all(
					"Customer", filters={"name": ("in", chunk)}, fields=["name", *fields]
				)
			}
			# a party not found here is left to core, which looks it up on its own
			for party, details in found.items():
				self.party_details[party] = details

	def get_sales_invoices(self, names, dates):
		invoices = frappe.db.sql(
			"""
			select name, due_date, po_no from `tabSales Invoice`
			where name in %s and posting_date > %s and posting_date <= %s
			""",
			(tuple(names), *dates),
			as_dict=1,
		)
		for invoice in invoices:
			self.invoice_details.setdefault(invoice.name, invoice)
		return invoices

	def get_sales_team(self, invoice_names):
		if not invoice_names:
			return
		sales_team = frappe.db.sql(
			"""
			select parent, sales_person from `tabSales Team`
			where parenttype = 'Sales Invoice' and parent in %s
			""",
			(tuple(invoice_names),),
			as_dict=1,
		)
		for team in sales_team:
			self.invoice_details.setdefault(team.parent, {}).setdefault("sales_team", []).append(
				team.sales_person
			)

	def get_journal_entries(self, names, dates):
		"""Invoices booked via Journal Entries."""
		journals = frappe.db.sql(
			"""
			select name, due_date, bill_no, bill_date from `tabJournal Entry`
			where name in %s and posting_date > %s and posting_date <= %s
			""",
			(tuple(names), *dates),
			as_dict=1,
		)
		for journal in journals:
			if journal.bill_no:
				self.invoice_details.setdefault(journal.name, journal)

	def get_future_payments(self):
		if self.inside_closed_year:
			# in the closed year nothing is read from the ledger
			self.future_payments = frappe._dict()
			return
		super().get_future_payments()

	def get_return_entries(self):
		self.return_entries = frappe._dict()
		if self.inside_closed_year:
			return

		filters = {
			"is_return": 1,
			"docstatus": 1,
			"company": self.filters.company,
			"update_outstanding_for_self": 0,
			"posting_date": (">", self.closing_date),
		}
		if self.filters.get("party"):
			# a return has the customer of its invoice, so the others are never read
			filters["customer"] = ("in", self.filters.party)
		or_filters = {}
		for party_type in self.party_type:
			party_field = frappe.scrub(party_type)
			if self.filters.get(party_field):
				or_filters[party_field] = self.filters.get(party_field)
		self.return_entries = frappe._dict(
			frappe.get_all(
				"Sales Invoice",
				filters=filters,
				or_filters=or_filters,
				fields=["name", "return_against"],
				as_list=1,
			)
		)

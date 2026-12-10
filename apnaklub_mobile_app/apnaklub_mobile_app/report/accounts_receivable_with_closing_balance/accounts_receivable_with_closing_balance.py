# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Accounts Receivable that starts from a Receivable Closing Voucher instead of the whole ledger.

Each party and account of the closing becomes one row. The closing is the latest Completed one whose fiscal
year has started on the report date. A report date inside that fiscal year (up to the closing date) shows only
the closing rows as stored, with nothing recalculated and no ledger read, so they can include invoices dated
after the report date and payments made after the year end. A report date after the closing date reads the
ledger after the closing date too, from the day after the closing date and whatever its cutoff (Payments Up To).
A report date before the first closed year runs the core report.

A closing with a cutoff already holds the entries dated after the closing date that settle a voucher of the
closed year and were created by the cutoff, so the report skips those, and takes out of the closing rows the
ones cancelled after the cutoff. Everything created later is read as usual. A closing without a cutoff is
read as before.

Mirrors ERPNext 14.92.14 ReceivablePayableReport (accounts_receivable.py). These core methods are overridden
or copied here, or relied on by the closing rows, and test_accounts_receivable_with_closing_balance pins a hash
of each so an upgrade fails there: get_data, prepare_ple_query, fetch_ple_in_buffered_cursor,
get_voucher_balance, set_ageing, append_row, get_invoice_details, get_future_payments, get_return_entries
(overridden or copied), and update_voucher_balance, init_voucher_balance, build_voucher_dict, build_data,
prepare_conditions (relied on: its filters also limit the entries cancelled after the cutoff). append_row blanks Voucher Type and Voucher No of the closing rows after core has built them.
"""

from collections import OrderedDict

import frappe
from erpnext.accounts.report.accounts_receivable.accounts_receivable import ReceivablePayableReport
from erpnext.accounts.utils import build_qb_match_conditions
from frappe import qb
from frappe.query_builder import Criterion
from frappe.utils import getdate

from apnaklub_mobile_app.apnaklub_mobile_app.report.accounts_receivable_with_closing_balance.closing_balances import (
	CLOSING_VOUCHER,
	fetch_closing_rows,
	find_pre_closing_vouchers,
	get_applicable_closing,
)

AMOUNT_FIELDS = ("invoiced", "paid", "credit_note")
BUCKETS = [name + suffix for name in AMOUNT_FIELDS for suffix in ("", "_in_account_currency")]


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
		# None for a closing made without one: nothing after the closing date is inside it
		self.cutoff = closing.get("payments_up_to")
		self.effect_row = None

	def get_data(self):
		self.get_sales_invoices_or_customers_based_on_sales_person()
		self.get_invoice_details()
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

		self.build_delivery_note_map()
		self.build_data()

	def prepare_ple_query(self):
		super().prepare_ple_query()
		# only Customers are closed, so no other party type has a closing row to continue from
		self.ple_query = self.ple_query.select(self.ple.creation).where(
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
		entries = [ple for ple in self.ple_entries if not self.is_in_closing(ple)]
		for ple in entries:
			self.init_voucher_balance(ple)
		for ple in entries:
			self.update_voucher_balance(ple)
		self.undo_cancelled_entries()
		delattr(self, "ple_entries")

	def is_in_closing(self, ple):
		"""Whether the closing took the entry in: it settles a voucher of the closed year and was there at the cutoff."""
		return bool(
			self.cutoff
			and ple.creation <= self.cutoff
			and ple.posting_date <= getdate(self.cutoff)
			and self.get_against_voucher(ple) in self.closed_vouchers
		)

	def undo_cancelled_entries(self):
		"""Take out of the closing rows what the closing took in from entries cancelled after the cutoff."""
		if not self.cutoff:
			return
		entries = self.get_cancelled_entries()
		closed = find_pre_closing_vouchers(
			self.filters.company, self.closing_date, {self.get_against_voucher(ple) for ple in entries}
		)
		for ple in entries:
			if self.get_against_voucher(ple) in closed:
				self.undo_entry(ple)

	def get_cancelled_entries(self):
		"""The entries cancelled after the cutoff that the closing took in, under the filters of the report."""
		ple = self.ple
		query = (
			qb.from_(ple)
			.select(
				ple.account,
				ple.voucher_type,
				ple.voucher_no,
				ple.against_voucher_type,
				ple.against_voucher_no,
				ple.party_type,
				ple.party,
				ple.posting_date,
				ple.account_currency,
				ple.amount,
				ple.amount_in_account_currency,
			)
			.where(ple.delinked == 1)
			.where(Criterion.all(self.qb_selection_filter))
			.where(Criterion.any(self.or_filters))
			.where(ple.party_type == "Customer")
			.where(ple.posting_date > self.closing_date)
			.where(ple.posting_date <= getdate(self.cutoff))
			.where(ple.creation <= self.cutoff)
			.where(ple.modified > self.cutoff)
		)
		if match_conditions := build_qb_match_conditions("Payment Ledger Entry"):
			query = query.where(Criterion.all(match_conditions))
		return query.run(as_dict=True)

	def undo_entry(self, ple):
		"""Subtract exactly what the entry added to the closing row, in whatever column it landed."""
		# core allocates the entry on a scratch row, as it would on the closing row
		self.effect_row = frappe._dict(voucher_no=self.closing.name, **dict.fromkeys(BUCKETS, 0.0))
		try:
			self.update_voucher_balance(ple)
		finally:
			effect, self.effect_row = self.effect_row, None
		row = self.get_closing_row(ple)
		for field in BUCKETS:
			row[field] -= effect[field]

	def get_voucher_balance(self, ple):
		"""With show_future_payments, future payments against pre-closing invoices do not match closing rows.

		The outstanding stays right.
		"""
		if self.effect_row is not None:
			return self.effect_row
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

	# The next four read the documents core reads, but only the ones after the closing date.
	# They mirror core v14 (see the module docstring): the drift test fails when core changes.

	def get_invoice_details(self):
		self.invoice_details = frappe._dict()
		if self.inside_closed_year:
			return

		dates = (self.closing_date, self.filters.report_date)
		for invoice in frappe.db.sql(
			"select name, due_date, po_no from `tabSales Invoice` where posting_date > %s and posting_date <= %s",
			dates,
			as_dict=1,
		):
			self.invoice_details.setdefault(invoice.name, invoice)

		if self.filters.show_sales_person:
			self.get_sales_team(dates)

		# invoices booked via Journal Entries
		for journal in frappe.db.sql(
			"""
			select name, due_date, bill_no, bill_date from `tabJournal Entry`
			where posting_date > %s and posting_date <= %s
			""",
			dates,
			as_dict=1,
		):
			if journal.bill_no:
				self.invoice_details.setdefault(journal.name, journal)

	def get_sales_team(self, dates):
		sales_team = frappe.db.sql(
			"""
			select team.parent, team.sales_person
			from `tabSales Team` team
			join `tabSales Invoice` si on si.name = team.parent
			where team.parenttype = 'Sales Invoice' and si.posting_date > %s and si.posting_date <= %s
			""",
			dates,
			as_dict=1,
		)
		for team in sales_team:
			self.invoice_details.setdefault(team.parent, {}).setdefault("sales_team", []).append(
				team.sales_person
			)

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

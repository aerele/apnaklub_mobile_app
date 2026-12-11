# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Closing balance of one customer and receivable account, as of a Receivable Closing Voucher.

A closing row is the sum, per customer and account, of the vouchers that ERPNext's Accounts Receivable
report lists when run on the closing date: only vouchers still open, with their invoiced, paid and credit
note amounts. A closing does not depend on an earlier one.

The closing holds the balance exactly as at its closing date: only ledger entries dated up to the closing
date are read, whenever the closing runs. An entry dated after it, such as a payment of a closed invoice, is
read by the report from the ledger and added to the customer's closing row. An entry dated up to the closing
date but posted, cancelled or reconciled after the closing ran is not in it: close the year only once its
books are closed, and cancel and close it again after such a change.

Copied core logic (ERPNext 14.92.14, erpnext/accounts/report/accounts_receivable/accounts_receivable.py,
class ReceivablePayableReport, default filters, cursor fetch). Every rule core applies on the ledger path:

Mirrored, and pinned by a source hash in tests/test_receivable_closing_core_pins.py:
- prepare_ple_query and add_common_filters: company, delinked = 0, posting_date <= report date, and the
  company's accounts of type Receivable (no account filter when it has none).
- get_return_entries: a return with update_outstanding_for_self = 0 is moved onto its return_against.
- get_exchange_rate_revaluations: Exchange Rate Revaluation and Exchange Gain Or Loss journals.
- init_voucher_balance: one voucher per (account, voucher type, voucher no, party).
- get_voucher_balance: the entry goes to the voucher it is against (after the return move), else to its own.
- update_voucher_balance (with is_invoice): the invoiced, paid and credit note buckets.
- build_data: outstanding rounded to the currency precision, and a voucher is kept when its outstanding
  is not zero and so is its outstanding in account currency (or it is one of the journals above).

Not applied, and why:
- Party types other than Customer: a closing is for customers only (owner decision).
- User permission match conditions (build_qb_match_conditions): a closing is company wide.
- Filters (party, group, territory, sales person, cost center, finance book, dimensions): a closing has
  none, and the report falls back to the ledger when one is set.
- show_future_payments (off by default), in_party_currency (both currencies are stored),
  based_on_payment_terms (splits a voucher into rows with the same sum), ageing and display columns.
- The Employee Advance branch of get_voucher_balance (handle_employee_advances is set by no
  Accounts Receivable filter) and the "Raw SQL" fetch method (same rules in stored procedures).
"""

import frappe
from erpnext.accounts.utils import get_currency_precision
from frappe import qb
from frappe.model.document import Document
from frappe.model.naming import make_autoname
from frappe.query_builder import Order
from frappe.utils import flt, now

PARTY_TYPE = "Customer"
AMOUNTS = ("invoiced", "paid", "credit_note")
RECEIVABLE_VOUCHER_TYPES = ("Journal Entry", "Payment Entry")
INVOICE_TYPES = ("Sales Invoice", "Purchase Invoice")
REVALUATION_VOUCHER_TYPES = ("Exchange Rate Revaluation", "Exchange Gain Or Loss")
STANDARD_FIELDS = ("name", "creation", "modified", "modified_by", "owner", "docstatus", "idx")
CLOSING_FIELDS = ("receivable_closing_voucher", "closing_date", "company")
PARTY_FIELDS = ("party_type", "party", "account", "account_currency")


class ReceivableClosingBalance(Document):
	pass


def on_doctype_update():
	frappe.db.add_index("Receivable Closing Balance", ["company", "closing_date"])
	frappe.db.add_unique(
		"Receivable Closing Balance", ["receivable_closing_voucher", "party_type", "party", "account"]
	)


def get_latest_closing(company, on_or_before):
	"""Return the latest completed closing whose fiscal year has started on the date, or None.

	It may be dated before the date, or after it when the date is inside its fiscal year.
	"""
	closing = qb.DocType("Receivable Closing Voucher")
	year = qb.DocType("Fiscal Year")
	rows = (
		qb.from_(closing)
		.join(year)
		.on(year.name == closing.fiscal_year)
		.select(closing.name, closing.closing_date)
		.where(
			(closing.company == company)
			& (closing.docstatus == 1)
			& (closing.status == "Completed")
			& (year.year_start_date <= on_or_before)
		)
		.orderby(closing.closing_date, order=Order.desc)
		.limit(1)
		.run(as_dict=True)
	)
	return rows[0] if rows else None


def get_receivable_accounts(company):
	"""The company's accounts of type Receivable. A job reads them once for all its customers."""
	return frappe.get_all("Account", filters={"account_type": "Receivable", "company": company}, pluck="name")


def get_return_map(company, parties):
	"""Credit notes that do not hold their own outstanding, mapped per party to the invoice they return."""
	invoice = qb.DocType("Sales Invoice")
	rows = (
		qb.from_(invoice)
		.select(invoice.customer, invoice.name, invoice.return_against)
		.where(
			(invoice.is_return == 1)
			& (invoice.docstatus == 1)
			& (invoice.company == company)
			& (invoice.update_outstanding_for_self == 0)
			& (invoice.customer.isin(list(parties)))
		)
		.run()
	)
	returns = {}
	for customer, name, return_against in rows:
		returns.setdefault(customer, {})[name] = return_against
	return returns


def get_err_journals(company, to_date):
	"""The company's exchange rate revaluation and exchange gain or loss journals dated up to to_date."""
	journal = qb.DocType("Journal Entry")
	return set(
		qb.from_(journal)
		.select(journal.name)
		.where(
			(journal.company == company)
			& (journal.posting_date <= to_date)
			& (journal.voucher_type.isin(REVALUATION_VOUCHER_TYPES))
		)
		.run(pluck=True)
	)


def get_open_vouchers(company, party, to_date, accounts=None, return_entries=None, err_journals=None):
	"""Return the party's vouchers that the core report lists on to_date, with their amounts.

	A job reads the returns and journals for all its customers at once and passes them in.
	"""
	if accounts is None:
		accounts = get_receivable_accounts(company)
	if return_entries is None:
		return_entries = get_return_map(company, [party]).get(party, {})
	if err_journals is None:
		err_journals = get_err_journals(company, to_date)
	return OpenVouchers(company, party, to_date, accounts, return_entries, err_journals).get_rows()


def get_closing_entries(company, party, to_date, accounts=None, return_entries=None, err_journals=None):
	"""Sum the party's open vouchers per account, one entry per account and currency."""
	merged = {}
	for voucher in get_open_vouchers(company, party, to_date, accounts, return_entries, err_journals):
		entry = merged.setdefault(
			(voucher.account, voucher.account_currency),
			{
				"party_type": PARTY_TYPE,
				"party": party,
				"account": voucher.account,
				"account_currency": voucher.account_currency,
				**dict.fromkeys(balance_fields(), 0.0),
			},
		)
		for field in balance_fields():
			entry[field] += voucher[field]
	return [merged[key] for key in sorted(merged)]


def make_closing_entries(closing_entries, voucher_name, company, closing_date):
	"""Insert the closing rows in one statement, without document hooks. An account that nets to nothing gets none."""
	precision = get_currency_precision() or 2
	timestamp = now()
	user = frappe.session.user
	rows = []
	for values in closing_entries:
		set_outstanding(values, precision)
		if not any(values[field] for field in outstanding_fields()):
			continue
		values = {
			**values,
			"name": make_autoname("hash"),
			"creation": timestamp,
			"modified": timestamp,
			"modified_by": user,
			"owner": user,
			"docstatus": 0,
			"idx": 0,
			"receivable_closing_voucher": voucher_name,
			"closing_date": closing_date,
			"company": company,
		}
		rows.append([values[field] for field in row_fields()])
	if rows:
		frappe.db.bulk_insert("Receivable Closing Balance", row_fields(), rows)


def row_fields():
	return [*STANDARD_FIELDS, *CLOSING_FIELDS, *PARTY_FIELDS, *balance_fields(), *outstanding_fields()]


def balance_fields():
	return [name + suffix for name in AMOUNTS for suffix in ("", "_in_account_currency")]


def outstanding_fields():
	return ["outstanding", "outstanding_in_account_currency"]


def set_outstanding(values, precision):
	for field in balance_fields():
		values[field] = flt(values[field], precision)
	for suffix in ("", "_in_account_currency"):
		values["outstanding" + suffix] = flt(
			values["invoiced" + suffix] - values["paid" + suffix] - values["credit_note" + suffix], precision
		)


class OpenVouchers:
	"""One party's vouchers on a date, built from its ledger the way core Accounts Receivable builds them."""

	def __init__(self, company, party, to_date, accounts, return_entries, err_journals):
		self.company = company
		self.party = party
		self.to_date = to_date
		self.accounts = accounts
		self.return_entries = return_entries
		self.err_journals = err_journals
		self.precision = get_currency_precision() or 2
		self.vouchers = {}

	def get_rows(self):
		entries = self.get_entries()
		for ple in entries:
			self.init_voucher_balance(ple)
		# initialisation and allocation cannot happen in one loop, as in core
		for ple in entries:
			self.update_voucher_balance(ple)
		return [row for row in self.vouchers.values() if self.is_open(row)]

	def get_entries(self):
		ple = frappe.qb.DocType("Payment Ledger Entry")
		query = self.get_entries_query(ple).where(ple.delinked == 0).where(ple.posting_date <= self.to_date)
		return query.run(as_dict=True)

	def get_entries_query(self, ple):
		query = (
			frappe.qb.from_(ple)
			.select(
				ple.account,
				ple.account_currency,
				ple.voucher_type,
				ple.voucher_no,
				ple.against_voucher_type,
				ple.against_voucher_no,
				ple.amount,
				ple.amount_in_account_currency,
			)
			.where(ple.company == self.company)
			.where(ple.party_type == PARTY_TYPE)
			.where(ple.party == self.party)
			.orderby(ple.posting_date)
		)
		if self.accounts:
			query = query.where(ple.account.isin(self.accounts))
		return query

	def init_voucher_balance(self, ple):
		key = (ple.account, ple.voucher_type, ple.voucher_no, self.party)
		if key not in self.vouchers:
			self.vouchers[key] = frappe._dict(
				voucher_type=ple.voucher_type,
				voucher_no=ple.voucher_no,
				party=self.party,
				account=ple.account,
				account_currency=ple.account_currency,
				**dict.fromkeys(balance_fields(), 0.0),
			)

	def get_voucher_balance(self, ple):
		# no invoice, this is an invoice, a stand-alone payment or a credit note
		return self.get_against_row(ple) or self.vouchers.get(
			(ple.account, ple.voucher_type, ple.voucher_no, self.party)
		)

	def get_against_row(self, ple):
		against_no = ple.against_voucher_no
		# a payment against a credit note counts against the invoice the credit note returns
		if ple.against_voucher_type in INVOICE_TYPES and self.return_entries.get(against_no):
			against_no = self.return_entries.get(against_no)
		return self.vouchers.get((ple.account, ple.against_voucher_type, against_no, self.party))

	def update_voucher_balance(self, ple):
		row = self.get_voucher_balance(ple)
		amount = ple.amount
		amount_in_account_currency = ple.amount_in_account_currency

		if ple.amount > 0:
			if ple.voucher_type in RECEIVABLE_VOUCHER_TYPES and ple.voucher_no != ple.against_voucher_no:
				row.paid -= amount
				row.paid_in_account_currency -= amount_in_account_currency
			else:
				row.invoiced += amount
				row.invoiced_in_account_currency += amount_in_account_currency
		elif ple.voucher_type in INVOICE_TYPES:
			if row.voucher_no == ple.voucher_no == ple.against_voucher_no:
				row.paid -= amount
				row.paid_in_account_currency -= amount_in_account_currency
			else:
				row.credit_note -= amount
				row.credit_note_in_account_currency -= amount_in_account_currency
		else:
			row.paid -= amount
			row.paid_in_account_currency -= amount_in_account_currency

	def is_open(self, row):
		"""Core hides a voucher whose outstanding is nil, to the currency precision."""
		row.outstanding = flt(row.invoiced - row.paid - row.credit_note, self.precision)
		row.outstanding_in_account_currency = flt(
			row.invoiced_in_account_currency
			- row.paid_in_account_currency
			- row.credit_note_in_account_currency,
			self.precision,
		)
		smallest = 1.0 / 10**self.precision
		return abs(row.outstanding) >= smallest and (
			abs(row.outstanding_in_account_currency) >= smallest or row.voucher_no in self.err_journals
		)

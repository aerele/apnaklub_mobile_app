# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Closing balance of one customer and receivable account, as of a Receivable Closing Voucher.

A closing row is the sum, per customer and account, of the vouchers that ERPNext's Accounts Receivable
report lists when run on the closing date: only vouchers still open, with their invoiced, paid and credit
note amounts. A closing does not depend on an earlier one.

With a cutoff (Payments Up To of the closing voucher) it also takes in the entries dated after the closing date
that settle a voucher of the closed year, as they stood at the cutoff: created by then, dated up to the cutoff
date, and not cancelled by then. An invoice settled that way is not open and drops out. The report skips the
same entries after the closing, and undoes the ones cancelled after the cutoff. Without a cutoff the closing
reads the ledger up to the closing date only.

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
from frappe.model.dynamic_links import invalidate_distinct_link_doctypes
from frappe.query_builder import Order
from frappe.utils import create_batch, flt, getdate

PARTY_TYPE = "Customer"
AMOUNTS = ("invoiced", "paid", "credit_note")
RECEIVABLE_VOUCHER_TYPES = ("Journal Entry", "Payment Entry")
INVOICE_TYPES = ("Sales Invoice", "Purchase Invoice")
REVALUATION_VOUCHER_TYPES = ("Exchange Rate Revaluation", "Exchange Gain Or Loss")
LOOKUP_CHUNK = 5000


class ReceivableClosingBalance(Document):
	pass


def on_doctype_update():
	frappe.db.add_index("Receivable Closing Balance", ["company", "closing_date"])
	frappe.db.add_unique(
		"Receivable Closing Balance", ["receivable_closing_voucher", "party_type", "party", "account"]
	)


def get_latest_closing(company, on_or_before):
	"""Return the latest completed closing whose fiscal year has started on the date, or None.

	It may be dated before the date, or after it when the date is inside its fiscal year. Its cutoff
	(Payments Up To) does not matter here.
	"""
	closing = qb.DocType("Receivable Closing Voucher")
	year = qb.DocType("Fiscal Year")
	rows = (
		qb.from_(closing)
		.join(year)
		.on(year.name == closing.fiscal_year)
		.select(closing.name, closing.closing_date, closing.payments_up_to)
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


def get_open_vouchers(company, party, to_date, accounts=None, cutoff=None):
	"""Return the party's vouchers that the core report lists on to_date, with their amounts."""
	if accounts is None:
		accounts = get_receivable_accounts(company)
	return OpenVouchers(company, party, to_date, accounts, cutoff).get_rows()


def get_closing_entries(company, party, to_date, accounts=None, cutoff=None):
	"""Sum the party's open vouchers per account, one entry per account and currency."""
	merged = {}
	for voucher in get_open_vouchers(company, party, to_date, accounts, cutoff):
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
	"""Insert the closing rows. An account whose open vouchers net to nothing gets none."""
	precision = get_currency_precision() or 2
	for values in closing_entries:
		set_outstanding(values, precision)
		if not any(values[field] for field in outstanding_fields()):
			continue
		# the rows are inserted without link checks, which would tell the framework this party type is in use
		invalidate_distinct_link_doctypes("Receivable Closing Balance", "party_type", PARTY_TYPE)
		row = frappe.new_doc("Receivable Closing Balance")
		row.update(values)
		row.update(
			{"receivable_closing_voucher": voucher_name, "closing_date": closing_date, "company": company}
		)
		row.flags.ignore_permissions = True
		row.flags.ignore_links = True
		row.insert()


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

	def __init__(self, company, party, to_date, accounts, cutoff=None):
		self.company = company
		self.party = party
		self.to_date = to_date
		self.accounts = accounts
		self.cutoff = cutoff
		self.precision = get_currency_precision() or 2
		self.vouchers = {}
		self.return_entries = {}

	def get_rows(self):
		entries = self.get_entries()
		self.return_entries = self.get_return_entries()
		for ple in entries:
			self.init_voucher_balance(ple)
		# only vouchers of the closed year exist by now, and the entries after the year end only settle them
		entries += self.get_window_entries()
		# initialisation and allocation cannot happen in one loop, as in core
		for ple in entries:
			self.update_voucher_balance(ple)
		err_journals = self.get_err_journals()
		return [row for row in self.vouchers.values() if self.is_open(row, err_journals)]

	def get_entries(self):
		ple = frappe.qb.DocType("Payment Ledger Entry")
		query = self.get_entries_query(ple).where(ple.delinked == 0).where(ple.posting_date <= self.to_date)
		return query.run(as_dict=True)

	def get_window_entries(self):
		"""The entries after the year end, as they stood at the cutoff, that settle a voucher of the year."""
		if not self.cutoff:
			return []
		ple = frappe.qb.DocType("Payment Ledger Entry")
		query = (
			self.get_entries_query(ple)
			.where(ple.posting_date > self.to_date)
			.where(ple.posting_date <= getdate(self.cutoff))
			.where(ple.creation <= self.cutoff)
			# a cancel sets delinked and modified, so an entry cancelled after the cutoff was still there at it
			.where((ple.delinked == 0) | (ple.modified > self.cutoff))
		)
		return [entry for entry in query.run(as_dict=True) if self.get_against_row(entry)]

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

	def get_return_entries(self):
		"""Credit notes that do not hold their own outstanding, mapped to the invoice they return."""
		return frappe._dict(
			frappe.get_all(
				"Sales Invoice",
				filters={
					"is_return": 1,
					"docstatus": 1,
					"company": self.company,
					"update_outstanding_for_self": 0,
					"customer": self.party,
				},
				fields=["name", "return_against"],
				as_list=1,
			)
		)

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

	def get_err_journals(self):
		"""Those of the party's journals that are exchange rate revaluations or exchange gains and losses."""
		journals = {row.voucher_no for row in self.vouchers.values() if row.voucher_type == "Journal Entry"}
		found = set()
		for names in create_batch(sorted(journals), LOOKUP_CHUNK):
			found.update(
				frappe.get_all(
					"Journal Entry",
					filters={
						"name": ("in", names),
						"company": self.company,
						"posting_date": ("<=", self.to_date),
						"voucher_type": ("in", REVALUATION_VOUCHER_TYPES),
					},
					pluck="name",
				)
			)
		return found

	def is_open(self, row, err_journals):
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
			abs(row.outstanding_in_account_currency) >= smallest or row.voucher_no in err_journals
		)

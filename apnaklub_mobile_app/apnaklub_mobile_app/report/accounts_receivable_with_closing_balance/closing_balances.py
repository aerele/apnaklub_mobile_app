# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Core Accounts Receivable, started from the open vouchers a Receivable Closing Voucher stored.

A closing stores every voucher core lists on the closing date, with its invoiced, paid and credit note amounts.
From it, the vouchers on a later date are the stored ones plus the ledger entries dated after the closing date,
allocated by core's own methods. Two cases need the full ledger of a customer, read again for that customer only:

- an entry up to the closing date that changed after the ledger was read (back-dated, cancelled, reconciled),
  found through the indexed modified column;
- an entry after the closing date against a voucher the closing does not hold (a return against an invoice
  that was already settled on the closing date).

The closing job builds each closing the same way, from the closing before it, so the result is core's.
"""

from collections import OrderedDict

import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
from erpnext.accounts.report.accounts_receivable.accounts_receivable import (
	ReceivablePayableReport,
	get_nested_set_children,
	get_party_group_with_children,
)
from erpnext.accounts.utils import build_qb_match_conditions
from frappe import qb
from frappe.core.doctype.user_permission.user_permission import get_user_permissions
from frappe.query_builder import Criterion, Order
from frappe.query_builder.functions import Substring
from frappe.utils import cint, create_batch, flt, getdate, nowdate

CLOSING_VOUCHER = "Receivable Closing Voucher"
CLOSING_BALANCE = "Receivable Closing Balance"
LEDGER = "Payment Ledger Entry"
# core limits a receivable report by the sales persons a user is permitted, besides the ledger links
SALES_PERSON = "Sales Person"
# a closing row sums a voucher's entries of every cost center, so it cannot drop the entries of one, as core does
COST_CENTER = "Cost Center"
PARTY_TYPE = "Customer"
REPORT_ARGS = {"account_type": "Receivable", "naming_by": ["Selling Settings", "cust_master_name"]}
AMOUNTS = ("invoiced", "paid", "credit_note")
LOOKUP_CHUNK = 5000
# filters that select ledger entries by something a closing does not store
LEDGER_FILTERS = ("cost_center", "finance_book", "sales_person", "project")


def get_enabled_closing_types():
	"""The closing types ticked in Apnaklub Settings: Monthly, Yearly, both or none."""
	settings = frappe.db.get_singles_dict("Apnaklub Settings")
	return [
		closing_type
		for closing_type, field in (
			("Monthly", "use_monthly_receivable_closing"),
			("Yearly", "use_yearly_receivable_closing"),
		)
		if cint(settings.get(field))
	]


def get_applicable_closing(filters):
	"""The latest Completed closing on or before the report date of a type ticked in the settings, or None.

	With both ticked, the nearest of either type: a month end usually, a fiscal year end before the months start.
	"""
	company = filters.get("company") or frappe.db.get_single_value("Global Defaults", "default_company")
	closing_types = get_enabled_closing_types()
	if not closing_types:
		return None
	return get_latest_closing(company, getdate(filters.get("report_date") or nowdate()), closing_types)


def use_closing(filters):
	"""Whether the report may start from a closing: a closing type is on and no filter needs the whole ledger."""
	if not get_enabled_closing_types():
		return False
	if any(filters.get(name) for name in LEDGER_FILTERS):
		return False
	if filters.get("party_type") not in (None, "", PARTY_TYPE):
		return False
	if has_permissions_a_closing_cannot_apply():
		return False
	return not any(filters.get(dimension) for dimension in get_accounting_dimensions())


def has_permissions_a_closing_cannot_apply():
	"""Whether the user is limited on something a stored closing cannot answer.

	Core limits the ledger by the user's permissions on every doctype a ledger entry links to, and on Sales
	Person. A closing row keeps fewer links, so a user limited on one it lacks gets core's own report.
	"""
	user_permissions = get_user_permissions()
	if not user_permissions:
		return False
	ledger_links = {df.options for df in frappe.get_meta(LEDGER).get_link_fields()}
	closing_links = {df.options for df in frappe.get_meta(CLOSING_BALANCE).get_link_fields()}
	return any(
		doctype in user_permissions
		for doctype in (ledger_links - closing_links) | {SALES_PERSON, COST_CENTER}
	)


def get_latest_closing(company, on_or_before, closing_types=None):
	closing = qb.DocType(CLOSING_VOUCHER)
	query = (
		qb.from_(closing)
		.select(closing.name, closing.company, closing.closing_date, closing.ledger_as_of)
		.where(
			(closing.company == company)
			& (closing.docstatus == 1)
			& (closing.status == "Completed")
			& (closing.closing_date <= on_or_before)
		)
		.orderby(closing.closing_date, order=Order.desc)
		.limit(1)
	)
	if closing_types:
		query = query.where(closing.closing_type.isin(closing_types))
	rows = query.run(as_dict=True)
	return rows[0] if rows else None


class ClosingReceivablePayableReport(ReceivablePayableReport):
	"""Core's report with its voucher balances started from a closing. Without one, it reads the whole ledger."""

	def __init__(self, filters=None, closing=None):
		super().__init__(filters)
		self.closing = closing
		# the customers whose closing rows were set aside for their whole ledger
		self.reread_parties = set()
		# set up here too, so a core path that reads invoice details before build_voucher_balance finds them
		self.invoice_details = frappe._dict()
		self.invoice_details_read = set()

	def get_data(self):
		self.get_sales_invoices_or_customers_based_on_sales_person()
		self.get_invoices_based_on_sales_partner()
		self.get_future_payments()
		self.get_return_entries()
		self.get_exchange_rate_revaluations()

		self.data = []
		self.build_voucher_balance()

		# the details allocation did not need, such as those of the stored vouchers
		self.get_invoice_details()
		self.build_delivery_note_map()
		self.build_data()

	def build_voucher_balance(self):
		self.voucher_balance = OrderedDict()
		self.invoice_details = frappe._dict()
		# every voucher asked about, so one that has no details is not read again
		self.invoice_details_read = set()
		self.prepare_ple_query()
		ledger_query = self.ple_query
		if not self.closing:
			self.allocate(ledger_query.run(as_dict=True))
			return

		closing_date = getdate(self.closing.closing_date)
		self.add_closing_rows()
		entries = ledger_query.where(self.ple.posting_date > closing_date).run(as_dict=True)
		for ple in entries:
			self.init_voucher_balance(ple)

		stale = self.get_changed_parties(closing_date) | self.get_parties_with_missing_vouchers(entries)
		self.reread_parties = stale
		if stale:
			# their closing rows are not to be trusted: read their whole ledger instead
			self.voucher_balance = OrderedDict(
				(key, row) for key, row in self.voucher_balance.items() if row.party not in stale
			)
			entries = [ple for ple in entries if ple.party not in stale]
		self.get_invoice_details(entries)
		for ple in entries:
			self.update_voucher_balance(ple)
		self.move_advance_links(closing_date, stale)
		for parties in create_batch(sorted(stale), LOOKUP_CHUNK):
			self.allocate(ledger_query.where(self.ple.party.isin(parties)).run(as_dict=True))
		self.sort_voucher_balance()

	def move_advance_links(self, closing_date, stale):
		"""Put a payment's link to an invoice dated after the closing date on the invoice, as core does.

		The closing was read before the invoice existed, so core counted the link on the payment's own row. The
		ledger after the closing date never holds the link, so the report would leave it there and also count the
		invoice open. Moving it gives the result of reading the whole ledger.
		"""
		for ple in self.get_advance_links(closing_date):
			if ple.party in stale:
				continue
			key = self.get_link_key(ple)
			own_key = self.get_key(ple.account, ple.voucher_type, ple.voucher_no, ple.party)
			row = self.voucher_balance.get(key)
			if not row or own_key not in self.voucher_balance or getdate(row.posting_date) <= closing_date:
				continue
			self.remove_from_own_row(ple, key)
			self.update_voucher_balance(ple)

	def get_advance_links(self, closing_date):
		"""The ledger entries of a payment or journal up to the closing date against a voucher dated after it.

		Driven from the vouchers dated after the closing date, a range of the posting date index, to their
		entries through the against voucher index. Entries outside the report's other filters are harmless:
		only those with both rows in the report are moved.
		"""
		link, invoice = qb.DocType(LEDGER).as_("link"), qb.DocType(LEDGER)
		query = (
			qb.from_(invoice)
			.inner_join(link)
			.on(
				(link.against_voucher_type == invoice.voucher_type)
				& (link.against_voucher_no == invoice.voucher_no)
			)
			.select(
				link.name,
				link.account,
				link.voucher_type,
				link.voucher_no,
				link.against_voucher_type,
				link.against_voucher_no,
				link.party_type,
				link.cost_center,
				link.party,
				link.posting_date,
				link.due_date,
				link.account_currency,
				link.amount,
				link.amount_in_account_currency,
			)
			.where(
				(invoice.company == self.filters.company)
				& (invoice.party_type == PARTY_TYPE)
				& (invoice.account_type == self.account_type)
				& (invoice.delinked == 0)
				& (invoice.voucher_no == invoice.against_voucher_no)
				& (invoice.posting_date > closing_date)
				& (invoice.posting_date <= self.filters.report_date)
				& (link.company == self.filters.company)
				& (link.party_type == PARTY_TYPE)
				& (link.account_type == self.account_type)
				& (link.delinked == 0)
				& (link.posting_date <= closing_date)
				& link.voucher_type.isin(("Payment Entry", "Journal Entry"))
				& (link.voucher_no != link.against_voucher_no)
			)
		)
		if self.filters.get("party"):
			query = query.where(link.party.isin(self.filters.party))
		return query.run(as_dict=True)

	def get_link_key(self, ple):
		"""The key of the voucher core allocates the entry to."""
		against_no = ple.against_voucher_no
		if ple.against_voucher_type in ("Sales Invoice", "Purchase Invoice"):
			against_no = self.return_entries.get(against_no) or against_no
		return self.get_key(ple.account, ple.against_voucher_type, against_no, ple.party)

	def remove_from_own_row(self, ple, key):
		"""Undo the entry on the payment's own row, where core put it while the invoice was missing.

		With the invoice row set aside, core's allocation of the opposite entry falls back to that row and
		reverses the branch it took.
		"""
		reverse = frappe._dict(
			ple, amount=-ple.amount, amount_in_account_currency=-ple.amount_in_account_currency
		)
		held = self.voucher_balance.pop(key)
		try:
			self.update_voucher_balance(reverse)
		finally:
			self.voucher_balance[key] = held

	def allocate(self, entries):
		# initialisation and allocation cannot happen in one loop, as in core
		for ple in entries:
			self.init_voucher_balance(ple)
		# core asks whether an invoice is a return while it allocates
		self.get_invoice_details(entries)
		for ple in entries:
			self.update_voucher_balance(ple)

	def add_closing_rows(self):
		use_account_currency = self.filters.get("in_party_currency") or self.filters.get("party_account")
		rows = self.fetch_closing_rows()
		if self.filters.get("sales_partner"):
			# core keeps only the entries against an invoice of the sales partner
			rows = [data for data in rows if data.voucher_no in self.sales_partner_invoices]
		names = sorted({data.voucher_no for data in rows})
		remarks = self.get_closing_remarks(names) if self.filters.get("show_remarks") else {}
		projects = self.get_closing_projects(names)
		for data in rows:
			key = self.get_key(data.account, data.voucher_type, data.voucher_no, data.party)
			data.remarks = remarks.get((data.account, data.voucher_type, data.voucher_no, data.party))
			# the voucher as its own entry, so core sets the cost center and the group-by-party rows
			self.init_voucher_balance(
				frappe._dict(data, against_voucher_type=data.voucher_type, against_voucher_no=data.voucher_no)
			)
			row = self.voucher_balance[key]
			# core sets the project only from an entry of the voucher itself, which the closing does not store
			if key in projects:
				row.project = projects[key]
			else:
				row.pop("project", None)
			row.party_type = data.party_type
			for field in AMOUNTS:
				row[field] += data[f"{field}_in_account_currency"] if use_account_currency else data[field]
				row[f"{field}_in_account_currency"] += data[f"{field}_in_account_currency"]

	def fetch_closing_rows(self):
		balance = qb.DocType(CLOSING_BALANCE)
		query = (
			qb.from_(balance)
			.select(
				balance.party_type,
				balance.party,
				balance.account,
				balance.account_currency,
				balance.voucher_type,
				balance.voucher_no,
				balance.posting_date,
				balance.cost_center,
				*[balance[field] for field in AMOUNTS],
				*[balance[f"{field}_in_account_currency"] for field in AMOUNTS],
			)
			.where(balance.receivable_closing_voucher == self.closing.name)
		)
		for condition in self.get_closing_conditions(balance):
			query = query.where(condition)
		order = [balance.posting_date, balance.party]
		if self.filters.get("group_by_party"):
			order.reverse()
		return query.orderby(*order).run(as_dict=True)

	def get_closing_conditions(self, balance):
		"""The report filters that apply to a stored voucher, as core applies them to the ledger."""
		conditions = []
		if self.filters.get("party"):
			conditions.append(balance.party.isin(self.filters.party))
		if self.filters.get("party_account"):
			conditions.append(balance.account == self.filters.party_account)
		if customers := get_customer_filter(self.filters):
			conditions.append(balance.party.isin(customers))
		if self.filters.get("payment_terms_template"):
			conditions.append(self.get_payment_terms_condition(balance))
		if allowed := self.get_allowed_parties():
			conditions.append(balance.party.isin(allowed))
		conditions += build_qb_match_conditions(CLOSING_BALANCE)
		return conditions

	def get_payment_terms_condition(self, balance):
		"""As core: the customer's default terms, or the terms of the invoice the voucher is."""
		customer = qb.DocType("Customer")
		customers = (
			qb.from_(customer)
			.select(customer.name)
			.where(customer.payment_terms == self.filters.payment_terms_template)
		)
		invoices = self.add_payment_term_template_filters("Sales Invoice")
		return balance.party.isin(customers) | balance.voucher_no.isin(invoices)

	def get_allowed_parties(self):
		"""The customers a user permission limits the user to, as core applies them to the ledger.

		The party is a dynamic link, so match conditions do not apply these permissions.
		"""
		from frappe.permissions import get_allowed_docs_for_doctype

		user_permissions = get_user_permissions()
		if PARTY_TYPE not in user_permissions:
			return None
		return get_allowed_docs_for_doctype(user_permissions[PARTY_TYPE], PARTY_TYPE) or [""]

	def get_closing_remarks(self, names):
		"""The remarks core shows for a voucher: those of its first ledger entry."""
		length = frappe.db.get_single_value("Accounts Settings", "receivable_payable_remarks_length")
		ple = self.ple
		remarks = {}
		for chunk in create_batch(names, LOOKUP_CHUNK):
			rows = (
				qb.from_(ple)
				.select(
					ple.account,
					ple.voucher_type,
					ple.voucher_no,
					ple.party,
					(Substring(ple.remarks, 1, length) if length else ple.remarks).as_("remarks"),
				)
				.where((ple.delinked == 0) & (ple.voucher_no.isin(chunk)))
				.orderby(ple.posting_date)
				.run(as_dict=True)
			)
			for row in rows:
				remarks.setdefault((row.account, row.voucher_type, row.voucher_no, row.party), row.remarks)
		return remarks

	def get_closing_projects(self, names):
		"""The project core shows for each stored voucher: that of its own entries, as core sets it.

		Core takes it from an entry of the voucher against itself, or of a payment or journal against an
		advance document such as a Sales Order; the last such entry in its reading order wins.
		"""
		ple = self.ple
		own_entry = (ple.voucher_type == ple.against_voucher_type) & (
			ple.voucher_no == ple.against_voucher_no
		)
		if self.advance_payment_doctypes:
			own_entry |= ple.voucher_type.isin(
				("Payment Entry", "Journal Entry")
			) & ple.against_voucher_type.isin(self.advance_payment_doctypes)
		order = (
			[ple.party, ple.posting_date]
			if self.filters.get("group_by_party")
			else [ple.posting_date, ple.party]
		)
		projects = {}
		for chunk in create_batch(names, LOOKUP_CHUNK):
			rows = (
				qb.from_(ple)
				.select(ple.account, ple.voucher_type, ple.voucher_no, ple.party, ple.project)
				.where((ple.delinked == 0) & ple.voucher_no.isin(chunk) & own_entry)
				.where(ple.company == self.filters.company)
				.where(ple.posting_date <= self.closing.closing_date)
				.orderby(*order)
				.run(as_dict=True)
			)
			for row in rows:
				projects[self.get_key(row.account, row.voucher_type, row.voucher_no, row.party)] = row.project
		return projects

	def get_changed_parties(self, closing_date):
		"""Customers with a ledger entry up to the closing date created, cancelled or moved since it was read."""
		ple = self.ple
		query = (
			qb.from_(ple)
			.select(ple.party)
			.distinct()
			.where(ple.modified > self.closing.ledger_as_of)
			.where(ple.posting_date <= closing_date)
			.where(ple.company == self.filters.company)
			.where(ple.party_type == PARTY_TYPE)
			.where(ple.account_type == self.account_type)
		)
		if self.filters.get("party"):
			query = query.where(ple.party.isin(self.filters.party))
		return set(query.run(pluck=True))

	def get_parties_with_missing_vouchers(self, entries):
		"""Customers with an entry after the closing date against a voucher the balances do not hold."""
		parties = set()
		for ple in entries:
			if (ple.voucher_type, ple.voucher_no) == (ple.against_voucher_type, ple.against_voucher_no):
				continue
			if (
				self.filters.get("sales_partner")
				and ple.against_voucher_no not in self.sales_partner_invoices
			):
				# core drops this entry, so it needs no voucher
				continue
			against_no = ple.against_voucher_no
			if ple.against_voucher_type in ("Sales Invoice", "Purchase Invoice"):
				against_no = self.return_entries.get(against_no) or against_no
			key = self.get_key(ple.account, ple.against_voucher_type, against_no, ple.party)
			if key not in self.voucher_balance:
				parties.add(ple.party)
		return parties

	def get_key(self, account, voucher_type, voucher_no, party):
		if self.filters.get("ignore_accounts"):
			return (voucher_type, voucher_no, party)
		return (account, voucher_type, voucher_no, party)

	def sort_voucher_balance(self):
		"""Core's order: by posting date then party, or by party then posting date when grouping by party."""
		if self.filters.get("group_by_party"):
			order = lambda item: (item[1].party, item[1].posting_date)  # noqa: E731
		else:
			order = lambda item: (item[1].posting_date, item[1].party)  # noqa: E731
		self.voucher_balance = OrderedDict(sorted(self.voucher_balance.items(), key=order))

	def get_return_entries(self):
		"""Core's returns, limited to the customers of the party filter: an entry is against its own customer's."""
		if not self.filters.get("party"):
			return super().get_return_entries()
		self.return_entries = frappe._dict(
			frappe.get_all(
				"Sales Invoice",
				filters={
					"posting_date": ("<=", self.filters.report_date),
					"is_return": 1,
					"docstatus": 1,
					"company": self.filters.company,
					"update_outstanding_for_self": 0,
					"customer": ("in", self.filters.party),
				},
				fields=["name", "return_against"],
				as_list=1,
			)
		)

	def get_invoice_details(self, rows=None):
		"""Core's invoice details, read only for the given vouchers, by default those the report holds.

		Core reads every invoice up to the report date first; here each voucher is read once, when it is needed.
		"""
		if rows is None:
			rows = self.voucher_balance.values()
		vouchers = {}
		for row in rows:
			if row.voucher_no not in self.invoice_details_read:
				vouchers.setdefault(row.voucher_type, set()).add(row.voucher_no)
				self.invoice_details_read.add(row.voucher_no)
		report_date = self.filters.report_date

		for names in create_batch(sorted(vouchers.get("Sales Invoice", ())), LOOKUP_CHUNK):
			for invoice in frappe.get_all(
				"Sales Invoice",
				filters={"name": ("in", names), "posting_date": ("<=", report_date)},
				fields=["name", "due_date", "po_no", "sales_partner", "is_return"],
			):
				self.invoice_details.setdefault(invoice.name, invoice)
			if self.filters.show_sales_person:
				team = qb.DocType("Sales Team")
				# no ordering, as in core, so several sales persons are joined in the same order
				for member in (
					qb.from_(team)
					.select(team.parent, team.sales_person)
					.where((team.parenttype == "Sales Invoice") & team.parent.isin(names))
					.run(as_dict=True)
				):
					self.invoice_details.setdefault(member.parent, {}).setdefault("sales_team", []).append(
						member.sales_person
					)

		# invoices booked via Journal Entries
		for names in create_batch(sorted(vouchers.get("Journal Entry", ())), LOOKUP_CHUNK):
			for journal in frappe.get_all(
				"Journal Entry",
				filters={"name": ("in", names), "posting_date": ("<=", report_date)},
				fields=["name", "due_date", "bill_no", "bill_date"],
			):
				if journal.bill_no:
					self.invoice_details.setdefault(journal.name, journal)

	def build_data(self):
		self.load_party_details()
		super().build_data()

	def load_party_details(self):
		"""Read the details of every party in one query each chunk, instead of core's query per party."""
		fields = ["name", "customer_name", "territory", "customer_group", "customer_primary_contact"]
		parties = sorted({row.party for row in self.voucher_balance.values()})
		for names in create_batch(parties, LOOKUP_CHUNK):
			for customer in frappe.get_all("Customer", filters={"name": ("in", names)}, fields=fields):
				self.party_details[customer.pop("name")] = customer
		for party in parties:
			self.party_details.setdefault(party, None)

	def get_open_vouchers(self):
		"""The vouchers core lists on the report date with either outstanding not zero, for a closing to store."""
		self.filters.update(REPORT_ARGS)
		self.set_defaults()
		self.get_return_entries()
		self.get_exchange_rate_revaluations()
		self.build_voucher_balance()
		smallest = 1.0 / 10**self.currency_precision
		rows = []
		for row in self.voucher_balance.values():
			outstanding = flt(row.invoiced - row.paid - row.credit_note, self.currency_precision)
			outstanding_in_account_currency = flt(
				row.invoiced_in_account_currency
				- row.paid_in_account_currency
				- row.credit_note_in_account_currency,
				self.currency_precision,
			)
			# the report decides on its date what to show, so both kinds of nonzero row are kept
			if abs(outstanding) >= smallest or abs(outstanding_in_account_currency) >= smallest:
				row.outstanding = outstanding
				row.outstanding_in_account_currency = outstanding_in_account_currency
				rows.append(row)
		return rows


def get_customer_filter(filters):
	"""A sub-query of the customers matching the customer level filters, or None when there are none."""
	customer = qb.DocType("Customer")
	conditions = []
	if filters.get("customer_group"):
		groups = get_party_group_with_children("Customer", filters.customer_group)
		conditions.append(customer.customer_group.isin(groups))
	if filters.get("territory"):
		conditions.append(customer.territory.isin(get_nested_set_children("Territory", filters.territory)))
	if not conditions:
		return None
	return qb.from_(customer).select(customer.name).where(Criterion.all(conditions))

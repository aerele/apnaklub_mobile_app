# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""What the Accounts Receivable with Closing Balance report reads from the closings.

A closing holds the balance as at its closing date and nothing dated after it, so the report reads the
ledger after the closing date itself.
"""

import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
from erpnext.accounts.report.accounts_receivable.accounts_receivable import get_customer_group_with_children
from erpnext.accounts.utils import build_qb_match_conditions
from frappe import qb
from frappe.query_builder import Criterion
from frappe.query_builder.functions import Min, Sum
from frappe.utils import cint, getdate, nowdate

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_balance.receivable_closing_balance import (
	get_latest_closing,
)

CLOSING_VOUCHER = "Receivable Closing Voucher"
CLOSING_BALANCE = "Receivable Closing Balance"
LOOKUP_CHUNK = 5000
AMOUNTS = (
	"invoiced",
	"paid",
	"credit_note",
	"invoiced_in_account_currency",
	"paid_in_account_currency",
	"credit_note_in_account_currency",
)


def get_applicable_closing(filters):
	"""The Completed closing the report starts from, or None when the core report must run.

	It is the latest Completed closing whose fiscal year has started on the report date. A report date inside
	its fiscal year shows the closing as stored. A later closing is never used for a date before its year starts.
	"""
	if not use_closing(filters):
		return None

	company = filters.get("company") or frappe.db.get_single_value("Global Defaults", "default_company")
	report_date = getdate(filters.get("report_date") or nowdate())
	return get_latest_closing(company, report_date)


def use_closing(filters):
	"""The closings hold no cost center, finance book, dimension, sales team or revaluation view.

	A filter on them needs the ledger. So does a party type other than Customer, the only one closed.
	Without a party type, the entries after the closing are limited to Customers.
	"""
	if not cint(frappe.db.get_single_value("Apnaklub Settings", "use_receivable_closing_in_ar_report")):
		return False
	ledger_filters = ("cost_center", "finance_book", "sales_person", "for_revaluation_journals")
	if any(filters.get(name) for name in ledger_filters):
		return False
	if filters.get("party_type") not in (None, "", "Customer"):
		return False
	return not any(filters.get(dimension) for dimension in get_accounting_dimensions())


def fetch_closing_rows(closing, filters):
	"""The closing balances summed per party and account (per party when grouping by voucher)."""
	balance = qb.DocType(CLOSING_BALANCE)
	by_account = not filters.get("ignore_accounts")
	query = (
		qb.from_(balance)
		.select(
			balance.party_type,
			balance.party,
			balance.account if by_account else Min(balance.account).as_("account"),
			(balance.account_currency if by_account else Min(balance.account_currency)).as_(
				"account_currency"
			),
			*[Sum(balance[field]).as_(field) for field in AMOUNTS],
		)
		.where(balance.receivable_closing_voucher == closing.name)
		.groupby(balance.party_type, balance.party, *([balance.account] if by_account else []))
		.orderby(balance.party)
	)
	for condition in get_conditions(balance, filters):
		query = query.where(condition)
	return query.run(as_dict=True)


def get_conditions(balance, filters):
	"""The report filters that apply to a closing row, as core applies them to the ledger."""
	conditions = []
	if filters.get("party_type"):
		conditions.append(balance.party_type == filters.party_type)
	if filters.get("party"):
		conditions.append(balance.party.isin(filters.party))
	if filters.get("party_account"):
		conditions.append(balance.account == filters.party_account)
	if customers := get_customer_filter(filters):
		conditions.append(balance.party.isin(customers))
	conditions += build_qb_match_conditions(CLOSING_BALANCE)
	return conditions


def get_customer_filter(filters):
	"""A sub-query of the customers matching the customer level filters, or None when there are none."""
	customer = qb.DocType("Customer")
	conditions = []
	if filters.get("customer_group"):
		groups = get_customer_group_with_children(filters.customer_group)
		conditions.append(customer.customer_group.isin(groups))
	if filters.get("territory"):
		conditions.append(customer.territory.isin(get_tree_names("Territory", filters.territory)))
	if filters.get("payment_terms_template"):
		conditions.append(customer.payment_terms == filters.payment_terms_template)
	if filters.get("sales_partner"):
		conditions.append(customer.default_sales_partner == filters.sales_partner)
	if not conditions:
		return None
	return qb.from_(customer).select(customer.name).where(Criterion.all(conditions))


def get_tree_names(doctype, name):
	lft, rgt = frappe.db.get_value(doctype, name, ["lft", "rgt"])
	return frappe.get_all(doctype, filters={"lft": (">=", lft), "rgt": ("<=", rgt)}, pluck="name")


def find_pre_closing_vouchers(company, closing_date, vouchers):
	"""Of the (account, type, name) vouchers, those with entries on that account dated on or before the closing date."""
	names = list({name for _account, _voucher_type, name in vouchers})
	ple = qb.DocType("Payment Ledger Entry")
	found = set()
	for start in range(0, len(names), LOOKUP_CHUNK):
		rows = (
			qb.from_(ple)
			.select(ple.account, ple.voucher_type, ple.voucher_no)
			.distinct()
			.where(
				(ple.company == company)
				& (ple.delinked == 0)
				& (ple.posting_date <= closing_date)
				& ple.voucher_no.isin(names[start : start + LOOKUP_CHUNK])
			)
			.run()
		)
		found.update(rows)
	return found & set(vouchers)

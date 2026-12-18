# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""General Ledger with Cost Center.

Runs the core General Ledger pipeline (filters, conditions, grouping, totals, columns) and only replaces the
GL Entry query, so the cost center of Stock Reconciliation Item can be shown. Everything else is imported
from core so that new core behaviour is picked up without copying code.
"""

import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
from erpnext.accounts.report.general_ledger.general_ledger import (
	get_columns,
	get_conditions,
	get_data_with_opening_closing,
	get_party_name_map,
	get_result_as_list,
	set_account_currency,
	validate_filters,
	validate_party,
)
from erpnext.accounts.report.utils import convert_to_presentation_currency, get_currency
from frappe import _


def execute(filters=None):
	if not filters:
		return [], []

	account_details = {}

	if filters and filters.get("print_in_account_currency") and not filters.get("account"):
		frappe.throw(_("Select an account to print in account currency"))

	for acc in frappe.db.sql("""select name, is_group from tabAccount""", as_dict=1):
		account_details.setdefault(acc.name, acc)

	if filters.get("party"):
		filters.party = frappe.parse_json(filters.get("party"))

	validate_filters(filters, account_details)

	validate_party(filters)

	filters = set_account_currency(filters)

	columns = get_columns(filters)

	res = get_result(filters, account_details)

	return columns, res


def get_result(filters, account_details):
	accounting_dimensions = []
	if filters.get("include_dimensions"):
		accounting_dimensions = get_accounting_dimensions()

	gl_entries = get_gl_entries(filters, accounting_dimensions)

	data = get_data_with_opening_closing(filters, account_details, accounting_dimensions, gl_entries)

	return get_result_as_list(data, filters)


def get_gl_entries(filters, accounting_dimensions):
	currency_map = get_currency(filters)
	select_fields = """, debit, credit, debit_in_account_currency,
		credit_in_account_currency """

	if filters.get("show_remarks"):
		if remarks_length := frappe.get_single_value("Accounts Settings", "general_ledger_remarks_length"):
			select_fields += f",substr(remarks, 1, {remarks_length}) as 'remarks'"
		else:
			select_fields += """,remarks"""

	order_by_statement = "order by posting_date, account, creation"

	if filters.get("include_dimensions"):
		order_by_statement = "order by posting_date, creation"

	if filters.get("categorize_by") == "Categorize by Voucher":
		order_by_statement = "order by posting_date, voucher_type, voucher_no"
	if filters.get("categorize_by") == "Categorize by Account":
		order_by_statement = "order by account, posting_date, creation"

	if filters.get("include_default_book_entries"):
		filters["company_fb"] = frappe.get_cached_value(
			"Company", filters.get("company"), "default_finance_book"
		)

	dimension_fields = ""
	if accounting_dimensions:
		dimension_fields = ", ".join(accounting_dimensions) + ","

	transaction_currency_fields = ""
	if filters.get("add_values_in_transaction_currency"):
		transaction_currency_fields = (
			"debit_in_transaction_currency, credit_in_transaction_currency, transaction_currency,"
		)

	# No alias for GL Entry: user permission match conditions refer to the full `tabGL Entry` name.
	# The cost center comes from the Stock Reconciliation Item, so the columns shared by both tables are
	# qualified. The conditions come from core and use the unqualified names of GL Entry only.
	# nosemgrep: frappe-semgrep-rules.rules.security.frappe-sql-format-injection -- filters use placeholders; fields come from config
	gl_entries = frappe.db.sql(
		f"""
		select
			`tabGL Entry`.name as gl_entry, posting_date, account, party_type, party,
			voucher_type, voucher_subtype, voucher_no, {dimension_fields}
			sri.custom_cost_center AS cost_center, project, {transaction_currency_fields}
			against_voucher_type, against_voucher, account_currency,
			against, is_opening, `tabGL Entry`.creation {select_fields}
		from `tabGL Entry`
		LEFT JOIN `tabStock Reconciliation Item` sri on sri.parent = `tabGL Entry`.voucher_no
		where company=%(company)s {get_conditions(filters)}
		{order_by_statement}
	""",
		filters,
		as_dict=1,
	)

	party_name_map = get_party_name_map()

	for gl_entry in gl_entries:
		if gl_entry.party_type and gl_entry.party:
			gl_entry.party_name = party_name_map.get(gl_entry.party_type, {}).get(gl_entry.party)

	return convert_gl_entries_currency(gl_entries, currency_map, filters)


def convert_gl_entries_currency(gl_entries, currency_map, filters):
	if not filters.get("presentation_currency"):
		return gl_entries

	# Account currency amounts are kept when every row is in the presentation currency, as in v14. Core
	# turns this off for "Convert at Reporting Date Exchange Rate", which this report does not offer.
	# Passing the filters keeps core's exchange gain or loss and "company currency" special cases.
	return convert_to_presentation_currency(gl_entries, currency_map, filters, use_account_currency=True)

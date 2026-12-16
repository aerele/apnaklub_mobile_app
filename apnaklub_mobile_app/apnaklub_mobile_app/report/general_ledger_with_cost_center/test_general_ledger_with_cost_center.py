# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""General Ledger with Cost Center: user permission match conditions and account currency amounts."""

import frappe
import frappe.share
from frappe.custom.doctype.custom_field.custom_field import create_custom_field
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from apnaklub_mobile_app.apnaklub_mobile_app.report.general_ledger_with_cost_center.general_ledger_with_cost_center import (
	execute,
)

VOUCHER_PREFIX = "GLCC-TEST"
USER_ONE = "glcc.restricted.one@example.com"
USER_TWO = "glcc.restricted.two@example.com"
SECOND_COMPANY = "GLCC Test Company Two"
SECOND_ABBR = "GLCCT"
USD_AMOUNT = 100
# Far from any real USD rate so a re-conversion of the company amount cannot equal the USD amount
COMPANY_AMOUNT_FOR_USD = 12345


class TestGeneralLedgerWithCostCenter(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# The report joins Stock Reconciliation Item.custom_cost_center, which no app custom field defines
		# (production has it), so a fresh site needs it before the query can run.
		cls.created_cost_center_field = not frappe.get_meta("Stock Reconciliation Item").has_field(
			"custom_cost_center"
		)
		if cls.created_cost_center_field:
			create_custom_field(
				"Stock Reconciliation Item",
				dict(fieldname="custom_cost_center", label="Custom Cost Center", fieldtype="Data"),
			)

		cls.company = frappe.db.get_value("Company", {"name": ["!=", SECOND_COMPANY]}, "name")
		cls.company_currency = frappe.get_cached_value("Company", cls.company, "default_currency")
		cls.other_company = make_company(SECOND_COMPANY, SECOND_ABBR, cls.company_currency)

		cls.cash = frappe.db.get_value(
			"Account", {"company": cls.company, "account_type": "Cash", "is_group": 0}, "name"
		)
		cls.other_cash = frappe.db.get_value(
			"Account", {"company": cls.other_company, "account_type": "Cash", "is_group": 0}, "name"
		)
		cls.usd_account = make_usd_account(cls.company)

		cls.own_entry = make_gl_entry(cls.company, cls.cash, f"{VOUCHER_PREFIX}-OWN", debit=500)
		cls.other_entry = make_gl_entry(
			cls.other_company, cls.other_cash, f"{VOUCHER_PREFIX}-OTHER", debit=700
		)
		cls.usd_entry = make_gl_entry(
			cls.company,
			cls.usd_account,
			f"{VOUCHER_PREFIX}-USD",
			debit=COMPANY_AMOUNT_FOR_USD,
			debit_in_account_currency=USD_AMOUNT,
			account_currency="USD",
		)
		cls.restricted_one = make_user(USER_ONE, cls.company)
		cls.restricted_two = make_user(USER_TWO, cls.company)

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.delete("DocShare", {"share_doctype": "GL Entry", "user": ["in", [USER_ONE, USER_TWO]]})
		frappe.db.delete("User Permission", {"user": ["in", [USER_ONE, USER_TWO]]})
		for user in (USER_ONE, USER_TWO):
			frappe.delete_doc("User", user, force=True, ignore_permissions=True)
		frappe.db.delete("GL Entry", {"voucher_no": ["like", f"{VOUCHER_PREFIX}%"]})
		frappe.delete_doc("Account", cls.usd_account, force=True, ignore_permissions=True)
		frappe.delete_doc("Company", cls.other_company, force=True, ignore_permissions=True)
		if cls.created_cost_center_field:
			frappe.delete_doc(
				"Custom Field",
				"Stock Reconciliation Item-custom_cost_center",
				force=True,
				ignore_permissions=True,
			)
		super().tearDownClass()

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def test_restricted_user_runs_report_and_sees_only_permitted_company(self):
		frappe.set_user(self.restricted_one)

		self.assertEqual(
			self.report_vouchers(self.company), {self.own_entry.voucher_no, self.usd_entry.voucher_no}
		)
		# The permitted company is the only one the user may see, so the other company is empty
		self.assertEqual(self.report_vouchers(self.other_company), set())

	def test_or_condition_from_share_does_not_leak_other_company_rows(self):
		# A share adds an OR branch to the match conditions. Unwrapped, it would bypass the company filter.
		frappe.share.add(
			"GL Entry",
			self.other_entry.name,
			self.restricted_two,
			read=1,
			flags=dict(ignore_share_permission=True),
		)
		frappe.set_user(self.restricted_two)

		vouchers = self.report_vouchers(self.company)

		self.assertNotIn(self.other_entry.voucher_no, vouchers)
		self.assertEqual(vouchers, {self.own_entry.voucher_no, self.usd_entry.voucher_no})

	def test_presentation_currency_keeps_account_currency_amounts(self):
		filters = dict(account=[self.usd_account], presentation_currency="USD")

		rows = self.report_rows(self.company, **filters)

		entry = next(row for row in rows if row.get("voucher_no") == self.usd_entry.voucher_no)
		self.assertEqual(flt(entry.debit), USD_AMOUNT)
		self.assertEqual(flt(entry.credit), 0)

	def report_rows(self, company, **extra_filters):
		filters = frappe._dict(
			company=company,
			from_date=frappe.utils.add_days(frappe.utils.nowdate(), -30),
			to_date=frappe.utils.nowdate(),
			**extra_filters,
		)
		_columns, rows = execute(filters)
		return [row for row in rows if (row.get("voucher_no") or "").startswith(VOUCHER_PREFIX)]

	def report_vouchers(self, company, **extra_filters):
		return {row.voucher_no for row in self.report_rows(company, **extra_filters)}


def make_company(name, abbr, currency):
	if frappe.db.exists("Company", name):
		return name
	company = frappe.get_doc(
		dict(
			doctype="Company",
			company_name=name,
			abbr=abbr,
			default_currency=currency,
			country=frappe.db.get_value("Company", {}, "country"),
			create_chart_of_accounts_based_on="Standard Template",
			chart_of_accounts=frappe.db.get_value("Company", {}, "chart_of_accounts") or "Standard",
		)
	).insert(ignore_permissions=True)
	return company.name


def make_usd_account(company):
	abbr = frappe.get_cached_value("Company", company, "abbr")
	name = f"GLCC USD Bank - {abbr}"
	if frappe.db.exists("Account", name):
		return name
	return (
		frappe.get_doc(
			dict(
				doctype="Account",
				account_name="GLCC USD Bank",
				company=company,
				parent_account=frappe.db.get_value(
					"Account", {"company": company, "account_type": "Bank", "is_group": 1}, "name"
				),
				account_type="Bank",
				account_currency="USD",
			)
		)
		.insert(ignore_permissions=True)
		.name
	)


def make_gl_entry(company, account, voucher_no, debit, debit_in_account_currency=None, account_currency=None):
	account_currency = account_currency or frappe.get_cached_value("Company", company, "default_currency")
	return frappe.get_doc(
		dict(
			doctype="GL Entry",
			company=company,
			account=account,
			account_currency=account_currency,
			posting_date=frappe.utils.nowdate(),
			voucher_type="Journal Entry",
			voucher_no=voucher_no,
			debit=debit,
			debit_in_account_currency=debit_in_account_currency or debit,
			credit=0,
			credit_in_account_currency=0,
			is_cancelled=0,
		)
	).insert(ignore_permissions=True, ignore_links=True, ignore_mandatory=True)


def make_user(email, company):
	if frappe.db.exists("User", email):
		frappe.delete_doc("User", email, force=True, ignore_permissions=True)
	user = frappe.get_doc(
		dict(
			doctype="User",
			email=email,
			first_name="GLCC",
			send_welcome_email=0,
			roles=[dict(role="Accounts User")],
		)
	).insert(ignore_permissions=True)
	frappe.get_doc(
		dict(doctype="User Permission", user=user.name, allow="Company", for_value=company)
	).insert(ignore_permissions=True)
	return user.name

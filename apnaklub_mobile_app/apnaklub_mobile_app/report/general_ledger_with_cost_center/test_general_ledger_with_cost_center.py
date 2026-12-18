# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""General Ledger with Cost Center: user permission match conditions, account currency amounts and parity
with the core General Ledger (the report only adds the cost center column)."""

from copy import deepcopy

import frappe
import frappe.share
from erpnext.accounts.report.general_ledger.general_ledger import execute as core_execute
from frappe.custom.doctype.custom_field.custom_field import create_custom_field
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, nowdate

from apnaklub_mobile_app.apnaklub_mobile_app.report.general_ledger_with_cost_center.general_ledger_with_cost_center import (
	execute,
)

VOUCHER_PREFIX = "GLCC-TEST"
# Vouchers of the core parity tests. A separate prefix keeps them out of the permission tests above
CORE_PREFIX = "GLCC-CORE"
STOCK_RECONCILIATION_COST_CENTER = "GLCC Stock Reconciliation Cost Center"
OPENING_DEBIT = 300
OPENING_FLAGGED_DEBIT = 200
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
			# Adding the column commits, so the class rollback cannot undo it. A class cleanup still runs
			# when a later step of this setup fails, where tearDownClass would not.
			cls.addClassCleanup(remove_cost_center_field)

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
		cls.make_core_parity_data()

	@classmethod
	def make_core_parity_data(cls):
		today = nowdate()
		cls.gain_loss_account = frappe.get_cached_value("Company", cls.company, "exchange_gain_loss_account")

		# Before From Date, so it only counts towards the opening balance
		make_gl_entry(
			cls.company,
			cls.cash,
			f"{CORE_PREFIX}-OPENING",
			debit=OPENING_DEBIT,
			posting_date=add_days(today, -60),
		)
		# Flagged as an opening entry: handled by the Is Opening check, which Accounts Settings can ignore
		make_gl_entry(
			cls.company,
			cls.cash,
			f"{CORE_PREFIX}-FLAGGED",
			debit=OPENING_FLAGGED_DEBIT,
			posting_date=add_days(today, -90),
			is_opening="Yes",
		)
		make_gl_entry(
			cls.company,
			cls.cash,
			f"{CORE_PREFIX}-PERIOD",
			debit=50,
			credit=20,
			posting_date=add_days(today, -10),
			voucher_subtype="Glcc Subtype",
		)
		make_gl_entry(
			cls.company,
			cls.cash,
			f"{CORE_PREFIX}-AGAINST",
			debit=70,
			against_voucher_type="Journal Entry",
			against_voucher=f"{CORE_PREFIX}-PERIOD",
		)
		cls.system_note = make_journal_entry_record(
			f"{CORE_PREFIX}-SYSTEM-NOTE", cls.company, "Credit Note", 1
		)
		cls.user_note = make_journal_entry_record(f"{CORE_PREFIX}-USER-NOTE", cls.company, "Credit Note", 0)
		for note in (cls.system_note, cls.user_note):
			make_gl_entry(cls.company, cls.cash, note, debit=30)

		make_gl_entry(
			cls.company,
			cls.gain_loss_account,
			f"{CORE_PREFIX}-EXCHANGE",
			debit=COMPANY_AMOUNT_FOR_USD,
			# Differs from the company amount only so the two ways of reading the entry can be told apart
			debit_in_account_currency=USD_AMOUNT,
			# A profit and loss account needs a cost center
			cost_center=frappe.get_cached_value("Company", cls.company, "cost_center"),
		)

		cls.stock_reconciliation = f"{CORE_PREFIX}-SR"
		make_gl_entry(
			cls.company,
			cls.cash,
			cls.stock_reconciliation,
			debit=10,
			voucher_type="Stock Reconciliation",
		)
		frappe.get_doc(
			doctype="Stock Reconciliation Item",
			name=f"{CORE_PREFIX}-SRI",
			parent=cls.stock_reconciliation,
			parenttype="Stock Reconciliation",
			parentfield="items",
			custom_cost_center=STOCK_RECONCILIATION_COST_CENTER,
		).db_insert()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.delete("DocShare", {"share_doctype": "GL Entry", "user": ["in", [USER_ONE, USER_TWO]]})
		frappe.db.delete("User Permission", {"user": ["in", [USER_ONE, USER_TWO]]})
		for user in (USER_ONE, USER_TWO):
			frappe.delete_doc("User", user, force=True, ignore_permissions=True)
		frappe.db.delete("GL Entry", {"voucher_no": ["like", f"{VOUCHER_PREFIX}%"]})
		frappe.db.delete("GL Entry", {"voucher_no": ["like", f"{CORE_PREFIX}%"]})
		frappe.db.delete("Journal Entry", {"name": ["like", f"{CORE_PREFIX}%"]})
		frappe.db.delete("Stock Reconciliation Item", {"name": ["like", f"{CORE_PREFIX}%"]})
		frappe.delete_doc("Account", cls.usd_account, force=True, ignore_permissions=True)
		frappe.delete_doc("Company", cls.other_company, force=True, ignore_permissions=True)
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
		return self.report_result(company, **extra_filters)[1]

	def report_vouchers(self, company, **extra_filters):
		return {row.voucher_no for row in self.report_rows(company, **extra_filters)}

	def test_default_settings_rows_and_columns_match_core_general_ledger(self):
		date_range = self.date_range()
		scenarios = {
			"no categorize": dict(),
			"voucher": dict(categorize_by="Categorize by Voucher"),
			"consolidated": dict(categorize_by="Categorize by Voucher (Consolidated)"),
			"account": dict(account=[self.cash], from_date=date_range["from_date"]),
			"party": dict(categorize_by="Categorize by Party"),
			"without dimensions": dict(include_dimensions=0),
			"remarks": dict(show_remarks=1),
			"net party values": dict(show_net_values_in_party_account=1),
			"opening entries": dict(show_opening_entries=1),
			"cancelled entries": dict(show_cancelled_entries=1),
			"single voucher": dict(voucher_no=f"{CORE_PREFIX}-PERIOD"),
			"legacy group by": dict(group_by="Group by Account", account=[self.parent_of(self.cash)]),
		}

		for name, scenario in scenarios.items():
			with self.subTest(name):
				core, app = self.run_both(**scenario)

				self.assertEqual(core.columns, app.columns)
				self.assertEqual(core.rows, app.rows)
				self.assertTrue(core.rows)

	def test_ignore_cr_dr_notes_skips_only_system_generated_notes(self):
		everything = self.report_vouchers(self.company, prefix=CORE_PREFIX)
		self.assertTrue({self.system_note, self.user_note} <= everything)

		core, app = self.run_both(ignore_cr_dr_notes=1)

		self.assertEqual(core.rows, app.rows)
		vouchers = {row.get("voucher_no") for row in app.rows}
		self.assertNotIn(self.system_note, vouchers)
		self.assertIn(self.user_note, vouchers)

	def test_against_voucher_no_filter_matches_core(self):
		core, app = self.run_both(against_voucher_no=f"{CORE_PREFIX}-PERIOD")

		self.assertEqual(core.rows, app.rows)
		self.assertEqual(
			{row.get("voucher_no") for row in app.rows if row.get("voucher_no")}, {f"{CORE_PREFIX}-AGAINST"}
		)

	def test_disable_opening_balance_calculation_matches_core(self):
		filters = dict(account=[self.cash])

		with_opening = self.run_both(**filters)[1]
		core, app = self.run_both(disable_opening_balance_calculation=1, **filters)

		self.assertEqual(core.rows, app.rows)
		self.assertGreaterEqual(
			self.total_row(with_opening.rows, "Opening").debit, OPENING_DEBIT + OPENING_FLAGGED_DEBIT
		)
		# Entries before From Date are no longer fetched, so only the one flagged as opening is left
		self.assertEqual(self.total_row(app.rows, "Opening").debit, OPENING_FLAGGED_DEBIT)

	def test_accounts_settings_can_ignore_is_opening_check(self):
		default_core, default_app = self.run_both()
		self.assertEqual(default_core.rows, default_app.rows)

		with self.change_settings("Accounts Settings", ignore_is_opening_check_for_reporting=1):
			core, app = self.run_both()
			disabled_core, disabled_app = self.run_both(disable_opening_balance_calculation=1)

		self.assertEqual(core.rows, app.rows)
		self.assertEqual(disabled_core.rows, disabled_app.rows)
		# The flagged entry sits before From Date: it is only part of the opening balance through the check
		opening_with_check = self.total_row(default_app.rows, "Opening").debit
		opening_ignoring_check = self.total_row(app.rows, "Opening").debit
		self.assertEqual(opening_with_check - opening_ignoring_check, OPENING_FLAGGED_DEBIT)

	def test_voucher_subtype_is_a_column_and_is_selected(self):
		columns, rows = self.report_result(self.company, prefix=CORE_PREFIX)

		self.assertIn("voucher_subtype", {column["fieldname"] for column in columns})
		subtype_rows = [row for row in rows if row.voucher_no == f"{CORE_PREFIX}-PERIOD"]
		self.assertEqual([row.voucher_subtype for row in subtype_rows], ["Glcc Subtype"])

	def test_show_amount_in_company_currency_matches_core(self):
		filters = dict(account=[self.usd_account])

		core, app = self.run_both(show_amount_in_company_currency=1, **filters)

		self.assertEqual(core.rows, app.rows)
		entry = next(row for row in app.rows if row.get("voucher_no") == self.usd_entry.voucher_no)
		self.assertEqual(flt(entry.debit), COMPANY_AMOUNT_FOR_USD)
		# Presentation currency stays the company currency, which is what core reports as well
		self.assertEqual(entry.presentation_currency, self.company_currency)

		without = self.run_both(**filters)[1]
		entry = next(row for row in without.rows if row.get("voucher_no") == self.usd_entry.voucher_no)
		self.assertEqual(flt(entry.debit), USD_AMOUNT)

	def test_show_amount_in_company_currency_rejects_other_presentation_currency(self):
		with self.assertRaises(frappe.ValidationError):
			self.run_both(show_amount_in_company_currency=1, presentation_currency="USD")

	def test_exchange_gain_loss_account_keeps_company_amounts(self):
		# The account is in the presentation currency, so any other account would report the account
		# currency amount (100). For the exchange gain or loss account core reports the company amount.
		core, app = self.run_both(account=[self.gain_loss_account])

		self.assertEqual(core.rows, app.rows)
		entry = next(row for row in app.rows if row.get("voucher_no") == f"{CORE_PREFIX}-EXCHANGE")
		self.assertEqual(flt(entry.debit), COMPANY_AMOUNT_FOR_USD)

	def test_cost_center_comes_from_stock_reconciliation_item(self):
		columns, rows = self.report_result(self.company, prefix=CORE_PREFIX, include_dimensions=1)

		cost_center_column = next(column for column in columns if column["fieldname"] == "cost_center")
		self.assertEqual(cost_center_column["options"], "Cost Center")
		by_voucher = {row.voucher_no: row for row in rows}
		self.assertEqual(by_voucher[self.stock_reconciliation].cost_center, STOCK_RECONCILIATION_COST_CENTER)
		self.assertFalse(by_voucher[f"{CORE_PREFIX}-PERIOD"].cost_center)

	def test_legacy_group_by_filter_is_still_accepted(self):
		legacy = self.report_result(self.company, prefix=CORE_PREFIX, group_by="Group by Voucher")
		current = self.report_result(self.company, prefix=CORE_PREFIX, categorize_by="Categorize by Voucher")

		self.assertEqual(legacy, current)

	def date_range(self):
		return dict(from_date=add_days(nowdate(), -30), to_date=nowdate())

	def parent_of(self, account):
		return frappe.db.get_value("Account", account, "parent_account")

	def run_both(self, **extra_filters):
		filters = frappe._dict(company=self.company, **self.date_range())
		filters.update(extra_filters)
		results = []
		for execute_report in (core_execute, execute):
			columns, rows = execute_report(deepcopy(filters))
			# The cost center is the one thing the app report changes: its value comes from another table
			rows = [{key: value for key, value in row.items() if key != "cost_center"} for row in rows]
			results.append(frappe._dict(columns=columns, rows=[frappe._dict(row) for row in rows]))
		return results

	def total_row(self, rows, label):
		return next(row for row in rows if row.get("account") == f"'{label}'")

	def report_result(self, company, prefix=VOUCHER_PREFIX, **extra_filters):
		filters = frappe._dict(company=company, **self.date_range(), **extra_filters)
		columns, rows = execute(filters)
		return columns, [row for row in rows if (row.get("voucher_no") or "").startswith(prefix)]


def make_company(name, abbr, currency):
	if frappe.db.exists("Company", name):
		return name
	company = frappe.get_doc(
		doctype="Company",
		company_name=name,
		abbr=abbr,
		default_currency=currency,
		country=frappe.db.get_value("Company", {}, "country"),
		create_chart_of_accounts_based_on="Standard Template",
		chart_of_accounts=frappe.db.get_value("Company", {}, "chart_of_accounts") or "Standard",
	).insert(ignore_permissions=True)
	return company.name


def make_usd_account(company):
	abbr = frappe.get_cached_value("Company", company, "abbr")
	name = f"GLCC USD Bank - {abbr}"
	if frappe.db.exists("Account", name):
		return name
	return (
		frappe.get_doc(
			doctype="Account",
			account_name="GLCC USD Bank",
			company=company,
			parent_account=frappe.db.get_value(
				"Account", {"company": company, "account_type": "Bank", "is_group": 1}, "name"
			),
			account_type="Bank",
			account_currency="USD",
		)
		.insert(ignore_permissions=True)
		.name
	)


def make_gl_entry(
	company,
	account,
	voucher_no,
	debit,
	debit_in_account_currency=None,
	account_currency=None,
	credit=0,
	**extra_fields,
):
	account_currency = account_currency or frappe.get_cached_value("Company", company, "default_currency")
	values = dict(
		doctype="GL Entry",
		company=company,
		account=account,
		account_currency=account_currency,
		posting_date=nowdate(),
		voucher_type="Journal Entry",
		voucher_no=voucher_no,
		debit=debit,
		debit_in_account_currency=debit_in_account_currency or debit,
		credit=credit,
		credit_in_account_currency=credit,
		is_cancelled=0,
	)
	values.update(extra_fields)
	return frappe.get_doc(values).insert(ignore_permissions=True, ignore_links=True, ignore_mandatory=True)


def make_journal_entry_record(name, company, voucher_type, is_system_generated):
	"""Only the columns the report reads: a full Journal Entry is not needed to flag a voucher."""
	doc = frappe.get_doc(
		doctype="Journal Entry",
		name=name,
		company=company,
		docstatus=1,
		voucher_type=voucher_type,
		is_system_generated=is_system_generated,
	)
	doc.set_user_and_timestamp()
	doc.db_insert()
	return name


def make_user(email, company):
	if frappe.db.exists("User", email):
		frappe.delete_doc("User", email, force=True, ignore_permissions=True)
	user = frappe.get_doc(
		doctype="User",
		email=email,
		first_name="GLCC",
		send_welcome_email=0,
		roles=[dict(role="Accounts User")],
	).insert(ignore_permissions=True)
	frappe.get_doc(doctype="User Permission", user=user.name, allow="Company", for_value=company).insert(
		ignore_permissions=True
	)
	return user.name


def remove_cost_center_field():
	# Dropping the column commits too: roll the test records back first so they are not committed with it
	frappe.db.rollback()
	frappe.delete_doc(
		"Custom Field", "Stock Reconciliation Item-custom_cost_center", force=True, ignore_permissions=True
	)

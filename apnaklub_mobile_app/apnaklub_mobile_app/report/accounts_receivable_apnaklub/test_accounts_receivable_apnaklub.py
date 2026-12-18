# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Accounts Receivable Apnaklub shows a restricted user the same customers as core Accounts Receivable.

The party column is a Dynamic Link, so Frappe's report row filter cannot restrict it. The report has to apply the
user permissions itself (Payment Ledger Entry match conditions, the Customer allow-list and the permitted Sales
Persons), exactly as core does. Everything is rolled back with the class, so nothing is committed.
"""

import frappe
from erpnext.accounts.report.accounts_receivable.accounts_receivable import execute as core_execute
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from apnaklub_mobile_app.apnaklub_mobile_app.report.accounts_receivable_apnaklub.accounts_receivable_apnaklub import (
	execute,
)
from apnaklub_mobile_app.tests.fiscal_year_utils import ensure_fiscal_year, forget_fiscal_years

COMPANY = "Apnaklub Test"
ABBR = "AT"
DEBTORS, CASH = f"Debtors - {ABBR}", f"Cash - {ABBR}"
ITEM = "_ARA Service"
CUSTOMER_ONE, CUSTOMER_TWO, CUSTOMER_THREE = "_ARA Customer 1", "_ARA Customer 2", "_ARA Customer 3"
CUSTOMERS = (CUSTOMER_ONE, CUSTOMER_TWO, CUSTOMER_THREE)
SALES_PERSON_ONE, SALES_PERSON_TWO = "_ARA Sales Person 1", "_ARA Sales Person 2"
LIMITED_USER = "ara-limited@example.com"


class TestAccountsReceivableApnaklub(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		# registered first, so it runs after the class rollback
		cls.addClassCleanup(forget_fiscal_years)
		super().setUpClass()
		frappe.set_user("Administrator")
		ensure_fiscal_year(nowdate())
		make_masters()
		# customer 1 is sold by sales person 1, customer 2 by sales person 2 and customer 3 by none
		cls.invoices = {
			CUSTOMER_ONE: make_invoice(CUSTOMER_ONE, 1000, SALES_PERSON_ONE),
			CUSTOMER_TWO: make_invoice(CUSTOMER_TWO, 2000, SALES_PERSON_TWO),
			CUSTOMER_THREE: make_invoice(CUSTOMER_THREE, 3000),
		}

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_an_unrestricted_user_sees_every_customer(self):
		self.assertEqual(self.parties(execute), set(CUSTOMERS))
		self.assert_equal_to_core()

	def test_a_user_restricted_to_a_customer_sees_only_that_customer_like_core(self):
		self.use_limited_user("Customer", CUSTOMER_ONE)

		self.assertEqual(self.parties(execute), {CUSTOMER_ONE})
		self.assert_equal_to_core()

	def test_a_user_restricted_to_two_customers_sees_both_and_not_the_third(self):
		self.use_limited_user("Customer", CUSTOMER_ONE)
		self.add_user_permission("Customer", CUSTOMER_TWO)

		self.assertEqual(self.parties(execute), {CUSTOMER_ONE, CUSTOMER_TWO})
		self.assert_equal_to_core()

	def test_the_party_filter_cannot_widen_a_customer_restriction(self):
		self.use_limited_user("Customer", CUSTOMER_ONE)

		filters = self.filters(party=[CUSTOMER_TWO])
		self.assertEqual(self.parties(execute, filters), set())
		self.assert_equal_to_core(filters)

	def test_a_user_restricted_to_a_sales_person_sees_only_that_sales_persons_invoices_like_core(self):
		self.use_limited_user("Sales Person", SALES_PERSON_ONE)

		self.assertEqual(self.parties(execute), {CUSTOMER_ONE})
		self.assert_equal_to_core()

	def test_the_sales_person_filter_cannot_widen_a_sales_person_restriction(self):
		self.use_limited_user("Sales Person", SALES_PERSON_ONE)

		filters = self.filters(sales_person=SALES_PERSON_TWO)
		self.assertEqual(self.parties(execute, filters), set())
		self.assert_equal_to_core(filters)

	def test_the_sales_person_filter_still_works_for_an_unrestricted_user(self):
		filters = self.filters(sales_person=SALES_PERSON_TWO)

		self.assertEqual(self.parties(execute, filters), {CUSTOMER_TWO})
		self.assert_equal_to_core(filters)

	def test_a_user_restricted_to_another_account_sees_nothing_like_core(self):
		# the ledger entries sit on the debtors account, so the match conditions of the ledger entry hide them
		self.use_limited_user("Account", CASH)

		self.assertEqual(self.parties(execute), set())
		self.assert_equal_to_core()

	def use_limited_user(self, allow, value):
		"""Run the rest of the test as an Accounts User limited by one user permission."""
		if not frappe.db.exists("User", LIMITED_USER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": LIMITED_USER,
					"first_name": "ARA Limited",
					"send_welcome_email": 0,
					"roles": [{"role": "Accounts User"}],
				}
			).insert(ignore_permissions=True)
			self.addCleanup(delete_limited_user)
		self.add_user_permission(allow, value)
		frappe.set_user(LIMITED_USER)

	@staticmethod
	def add_user_permission(allow, value):
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": LIMITED_USER,
				"allow": allow,
				"for_value": value,
				"apply_to_all_doctypes": 1,
			}
		).insert(ignore_permissions=True)

	@staticmethod
	def filters(**extra):
		return {
			"company": COMPANY,
			"report_date": nowdate(),
			"ageing_based_on": "Due Date",
			"range1": 30,
			"range2": 60,
			"range3": 90,
			"range4": 120,
			**extra,
		}

	def parties(self, run, filters=None):
		"""The test customers a report run shows, whoever else the site holds."""
		_columns, data, *_rest = run(filters or self.filters())
		return {row.get("party") for row in data if isinstance(row, dict)} & set(CUSTOMERS)

	def assert_equal_to_core(self, filters=None):
		filters = filters or self.filters()
		self.assertEqual(self.parties(execute, filters), self.parties(core_execute, filters))


def make_masters():
	if not frappe.db.exists("Item", ITEM):
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": ITEM,
				"item_name": ITEM,
				"item_group": "Services",
				"stock_uom": "Nos",
				"is_stock_item": 0,
				"gst_hsn_code": "21069099",  # India Compliance requires one
			}
		).insert()
	for name in CUSTOMERS:
		frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": name,
				"customer_group": "Commercial",
				"territory": "All Territories",
				"customer_identification_number": name,  # mandatory custom field
			}
		).insert()
	for name in (SALES_PERSON_ONE, SALES_PERSON_TWO):
		frappe.get_doc(
			{
				"doctype": "Sales Person",
				"sales_person_name": name,
				"parent_sales_person": "Sales Team",
				"is_group": 0,
			}
		).insert()


def make_invoice(customer, amount, sales_person=None):
	"""Submit a Sales Invoice of one non-stock service line, sold by the sales person when given."""
	doc = frappe.get_doc(
		{
			"doctype": "Sales Invoice",
			"company": COMPANY,
			"customer": customer,
			"debit_to": DEBTORS,
			"parent_warehouse": f"All Warehouses - {ABBR}",  # mandatory custom field
			"set_posting_time": 1,
			"posting_date": nowdate(),
			"due_date": add_days(nowdate(), 30),
			"items": [{"item_code": ITEM, "qty": 1, "rate": amount, "income_account": f"Sales - {ABBR}"}],
			"sales_team": [{"sales_person": sales_person, "allocated_percentage": 100}]
			if sales_person
			else [],
		}
	)
	doc.insert()
	doc.submit()
	return doc


def delete_limited_user():
	frappe.set_user("Administrator")
	frappe.db.delete("User Permission", {"user": LIMITED_USER})
	frappe.delete_doc("User", LIMITED_USER, force=True, ignore_missing=True)

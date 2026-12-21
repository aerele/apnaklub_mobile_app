# Copyright (c) 2026, Aerele and contributors
# For license information, please see license.txt

"""The "Sales Order Tax Table" server script, as shipped in the app's fixture.

Core calculates the totals in validate, before this Before Save script runs. Core's
set_missing_lead_customer_details also adds the template's tax rows, so the script must calculate
again itself, or a Sales Order saved once (such as one inserted already submitted through the API)
is stored with its tax rows at 0.
"""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, nowdate
from frappe.utils.safe_exec import is_safe_exec_enabled

from apnaklub_mobile_app.tests.test_sales_order_reservation_status import (
	COMPANY,
	ITEM_A,
	RATE,
	WH_A,
	make_customer,
	make_item,
)

SCRIPT = "Sales Order Tax Table"
CUSTOMER = "_SOTT Customer"


class TestSalesOrderTaxTable(IntegrationTestCase):
	def setUp(self):
		if not is_safe_exec_enabled():
			self.skipTest("server scripts are disabled on this bench")
		install_fixture_script(SCRIPT)
		make_item(ITEM_A)
		make_customer(CUSTOMER)
		self.template = make_tax_rule(CUSTOMER)
		self.tax_rate = sum(
			flt(row.rate) for row in frappe.get_doc("Sales Taxes and Charges Template", self.template).taxes
		)

	def test_a_draft_without_tax_rows_is_saved_with_its_tax(self):
		order = make_sales_order().insert()

		self.assert_taxed(order)

	def test_an_order_inserted_already_submitted_is_saved_with_its_tax(self):
		order = make_sales_order()
		order.docstatus = 1
		order.insert()

		self.assert_taxed(order)
		self.assertEqual(frappe.db.get_value("Sales Order", order.name, "grand_total"), order.grand_total)

	def assert_taxed(self, order):
		self.assertEqual(order.taxes_and_charges, self.template)
		self.assertTrue(order.taxes)
		expected_tax = flt(order.net_total * self.tax_rate / 100, order.precision("total_taxes_and_charges"))
		self.assertEqual(order.total_taxes_and_charges, expected_tax)
		self.assertEqual(
			order.grand_total, flt(order.net_total + expected_tax, order.precision("grand_total"))
		)


def install_fixture_script(name):
	"""Put the script exactly as the app's fixture ships it on the site, enabled."""
	path = frappe.get_app_path("apnaklub_mobile_app", "fixtures", "server_script.json")
	with open(path) as fixture_file:
		shipped = next(script for script in json.load(fixture_file) if script["name"] == name)
	doc = (
		frappe.get_doc("Server Script", name)
		if frappe.db.exists("Server Script", name)
		else frappe.new_doc("Server Script")
	)
	doc.update({key: value for key, value in shipped.items() if key not in ("modified", "creation", "owner")})
	doc.disabled = 0
	doc.save()


def make_tax_rule(customer):
	"""A Tax Rule giving the customer a sales tax template of the company that adds tax on top of the rate."""
	template = next(
		template
		for template in (
			frappe.get_doc("Sales Taxes and Charges Template", name)
			for name in frappe.get_all(
				"Sales Taxes and Charges Template", filters={"company": COMPANY, "disabled": 0}, pluck="name"
			)
		)
		# not a reverse charge template, whose rows cancel out
		if sum(flt(row.rate) for row in template.taxes) > 0
	)
	for row in template.taxes:
		row.included_in_print_rate = 0
	template.save()
	if frappe.db.exists("Tax Rule", {"customer": customer, "tax_type": "Sales"}):
		return frappe.db.get_value(
			"Tax Rule", {"customer": customer, "tax_type": "Sales"}, "sales_tax_template"
		)
	frappe.get_doc(
		doctype="Tax Rule",
		tax_type="Sales",
		customer=customer,
		company=COMPANY,
		sales_tax_template=template.name,
		use_for_shopping_cart=0,
	).insert()
	return template.name


def make_sales_order():
	return frappe.get_doc(
		doctype="Sales Order",
		company=COMPANY,
		customer=CUSTOMER,
		transaction_date=nowdate(),
		delivery_date=add_days(nowdate(), 5),
		order_id=frappe.generate_hash(length=10),  # mandatory custom field
		items=[{"item_code": ITEM_A, "qty": 2, "rate": RATE, "warehouse": WH_A}],
	)

# Copyright (c) 2026, Aerele and contributors
# For license information, please see license.txt

"""The internal Purchase Receipt made from a Delivery Note to an internal customer.

ERPNext v16 no longer refuses an inter-company document whose currency differs from the receiving
company's currency. This mapper copies the source exchange rate, so it keeps the v14 refusal.
"""

import frappe
from frappe.tests import IntegrationTestCase

from apnaklub_mobile_app.api.delivery_note import make_inter_company_purchase_receipt
from apnaklub_mobile_app.tests.test_sales_order_reservation_status import (
	COMPANY,
	ITEM_A,
	RATE,
	WH_A,
	WH_B,
	make_item,
)

OTHER_COMPANY = "_ICPR Other Currency Company"
SAME_COMPANY_CUSTOMER = "_ICPR Same Company Customer"
OTHER_COMPANY_CUSTOMER = "_ICPR Other Company Customer"
INTERNAL_SUPPLIER = "_ICPR Internal Supplier"
INTER_COMPANY_PRICE_LIST = "_ICPR Inter Company Price List"
CURRENCY_MISMATCH = "Company currencies of both the companies should match for Inter Company Transactions."


class TestInterCompanyPurchaseReceipt(IntegrationTestCase):
	def setUp(self):
		make_item(ITEM_A)
		make_internal_supplier(INTERNAL_SUPPLIER)

	def test_a_delivery_note_to_a_company_in_another_currency_is_refused(self):
		make_company_in_another_currency(OTHER_COMPANY)
		make_internal_customer(OTHER_COMPANY_CUSTOMER, represents=OTHER_COMPANY)
		delivery_note = make_internal_delivery_note(
			OTHER_COMPANY_CUSTOMER, price_list=make_inter_company_price_list(INTER_COMPANY_PRICE_LIST)
		)

		with self.assertRaisesRegex(frappe.ValidationError, CURRENCY_MISMATCH):
			make_inter_company_purchase_receipt(
				delivery_note.name, dn_item=delivery_note.items[0].name, warehouse=WH_A, qty=1
			)

	def test_a_delivery_note_in_the_receiving_company_currency_makes_the_receipt(self):
		make_internal_customer(SAME_COMPANY_CUSTOMER, represents=COMPANY)
		delivery_note = make_internal_delivery_note(SAME_COMPANY_CUSTOMER, target_warehouse=WH_B)

		receipt = make_inter_company_purchase_receipt(
			delivery_note.name, dn_item=delivery_note.items[0].name, warehouse=WH_A, qty=1
		)

		self.assertEqual(receipt.doctype, "Purchase Receipt")
		self.assertEqual(receipt.inter_company_reference, delivery_note.name)
		self.assertEqual(receipt.currency, delivery_note.currency)


def make_company_in_another_currency(name):
	"""A second company whose default currency differs from the test company's."""
	if frappe.db.exists("Company", name):
		return
	company_currency = frappe.get_cached_value("Company", COMPANY, "default_currency")
	frappe.get_doc(
		doctype="Company",
		company_name=name,
		country=frappe.get_cached_value("Company", COMPANY, "country"),
		default_currency=frappe.db.get_value(
			"Currency", {"enabled": 1, "name": ("!=", company_currency)}, "name"
		),
		create_chart_of_accounts_based_on="Standard Template",
		chart_of_accounts="Standard",
	).insert()


def make_inter_company_price_list(name):
	"""Core needs a price list used for both buying and selling on a transaction between two companies."""
	if not frappe.db.exists("Price List", name):
		frappe.get_doc(
			doctype="Price List",
			price_list_name=name,
			currency=frappe.get_cached_value("Company", COMPANY, "default_currency"),
			buying=1,
			selling=1,
		).insert()
	return name


def make_internal_customer(name, represents):
	if frappe.db.exists("Customer", name):
		return
	customer = frappe.get_doc(
		doctype="Customer",
		customer_name=name,
		customer_group="Commercial",
		territory="All Territories",
		customer_identification_number=name,  # mandatory custom field
		is_internal_customer=1,
		represents_company=represents,
	)
	customer.append("companies", {"company": COMPANY})
	customer.insert()


def make_internal_supplier(name):
	"""A supplier that represents the test company, needed to map its internal Delivery Notes."""
	if frappe.db.exists("Supplier", name):
		return
	supplier = frappe.get_doc(
		doctype="Supplier",
		supplier_name=name,
		supplier_group=frappe.db.get_value("Supplier Group", {"is_group": 0}, "name"),
		is_internal_supplier=1,
		represents_company=COMPANY,
	)
	supplier.append("companies", {"company": COMPANY})
	supplier.insert()


def make_internal_delivery_note(customer, target_warehouse=None, price_list=None):
	"""A draft Delivery Note in the test company's currency: the check runs before any stock moves."""
	item = {"item_code": ITEM_A, "qty": 1, "rate": RATE, "warehouse": WH_A}
	if target_warehouse:
		item["target_warehouse"] = target_warehouse
	delivery_note = frappe.get_doc(doctype="Delivery Note", company=COMPANY, customer=customer, items=[item])
	if price_list:
		delivery_note.selling_price_list = price_list
	return delivery_note.insert()

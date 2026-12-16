# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Aggregate reads of doc_events (Delivery Note, Purchase Receipt) and api/pick_list.

v16 frappe.db.get_value takes aggregates as dict fields ([{"SUM": "qty"}]); the v14 string form
("sum(qty)") no longer works. These tests pin the exact figures those call sites write or return.
Every test runs in a savepoint that is rolled back, so nothing is left behind.
"""

import json
from unittest import mock

import frappe
from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from apnaklub_mobile_app.api.pick_list import get_pick_list_item_details
from apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_receipt import (
	update_received_qty_in_delivery_note,
)
from apnaklub_mobile_app.tests.test_po_budget import make_supplier_group
from apnaklub_mobile_app.tests.test_sales_order_reservation_status import (
	COMPANY,
	CUSTOMER,
	WH_A,
	forget_cached_settings,
	make_customer,
	make_item,
)

ITEM = "ZZ-AGG-1"
ITEM_OTHER = "ZZ-AGG-2"
SUPPLIER = "ZZ AGG Supplier"
SAVEPOINT = "agg_test"


class TestReturnedQtyAggregates(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		cls.addClassCleanup(forget_cached_settings)
		super().setUpClass()
		# the Pick List -> Delivery Note -> Invoice automation must not run during the tests
		for flag in (
			"auto_create_delivery_note_from_pick_list",
			"auto_create_sales_invoice_from_delivery_note",
		):
			frappe.db.set_single_value("Apnaklub Settings", flag, 0)
		make_customer(CUSTOMER)
		make_supplier_record()
		for code in (ITEM, ITEM_OTHER):
			make_item(code)
			make_stock_entry(item_code=code, target=WH_A, qty=500, rate=10, company=COMPANY)

	def setUp(self):
		frappe.db.savepoint(SAVEPOINT)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point=SAVEPOINT)

	# ---- helpers -------------------------------------------------------------------------------------------

	def make_delivery_note(self, qty=10):
		note = frappe.get_doc(
			{
				"doctype": "Delivery Note",
				"customer": CUSTOMER,
				"company": COMPANY,
				"set_warehouse": WH_A,
				"items": [{"item_code": ITEM, "qty": qty, "rate": 100, "warehouse": WH_A}],
			}
		)
		note.insert()
		note.submit()
		return note

	def make_return(self, note, qty):
		"""A submitted return of `qty` units against the Delivery Note."""
		doc = make_sales_return(note.name)
		doc.items[0].qty = -qty
		doc.insert()
		doc.submit()
		return doc

	def make_purchase_order(self, qty=10):
		order = frappe.get_doc(
			{
				"doctype": "Purchase Order",
				"supplier": SUPPLIER,
				"company": COMPANY,
				"schedule_date": add_days(nowdate(), 7),
				"items": [
					{
						"item_code": ITEM,
						"qty": qty,
						"rate": 10,
						"warehouse": WH_A,
						"schedule_date": add_days(nowdate(), 7),
					}
				],
			}
		)
		order.insert()
		order.submit()
		return order

	def make_receipt(self, order, qty, submit=False):
		receipt = make_purchase_receipt(order.name)
		receipt.items[0].qty = qty
		receipt.insert()
		if submit:
			receipt.submit()
		return receipt

	def value(self, doctype, name, field):
		return frappe.db.get_value(doctype, name, field)

	# ---- Delivery Note returns -----------------------------------------------------------------------------

	def test_two_returns_add_up_on_the_original_and_a_cancel_takes_one_off(self):
		note = self.make_delivery_note(qty=10)
		self.assertEqual(self.value("Delivery Note", note.name, "total_returned_qty"), 0)

		first = self.make_return(note, 3)
		self.assertEqual(self.value("Delivery Note", note.name, "total_returned_qty"), 3)

		second = self.make_return(note, 2)
		self.assertEqual(self.value("Delivery Note", note.name, "total_returned_qty"), 5)

		second.cancel()
		self.assertEqual(self.value("Delivery Note", note.name, "total_returned_qty"), 3)

		first.cancel()
		self.assertEqual(self.value("Delivery Note", note.name, "total_returned_qty"), 0)

	# ---- Purchase Receipt against a Purchase Order ---------------------------------------------------------

	def test_receipts_set_the_saved_and_submitted_counts_on_the_purchase_order(self):
		order = self.make_purchase_order(qty=10)
		first = self.make_receipt(order, 4)
		self.make_receipt(order, 3)

		# both receipts are drafts: 4 + 3 saved, nothing submitted
		self.assert_po_counts(order, saved=7, submitted=0)
		self.assertEqual(self.value("Purchase Order Item", order.items[0].name, "received_qty_saved"), 7)

		first.submit()
		# the submitted receipt moves from the saved to the submitted count
		self.assert_po_counts(order, saved=3, submitted=4)

	def assert_po_counts(self, order, saved, submitted):
		self.assertEqual(self.value("Purchase Order", order.name, "total_received_count"), saved)
		self.assertEqual(self.value("Purchase Order", order.name, "pr_submitted_count"), submitted)

	# ---- Purchase Receipt of an internal transfer ----------------------------------------------------------

	def test_internal_transfer_receipts_set_the_counts_on_the_delivery_note(self):
		note = self.make_delivery_note(qty=10)
		order = self.make_purchase_order(qty=10)
		first = self.make_receipt(order, 4)
		second = self.make_receipt(order, 3)
		for receipt in (first, second):
			# points the receipt at the Delivery Note row, as an inter-company transfer does
			frappe.db.set_value(
				"Purchase Receipt Item", receipt.items[0].name, "delivery_note_item", note.items[0].name
			)
		receipt = frappe.get_doc("Purchase Receipt", first.name)
		receipt.is_internal_supplier = 1  # the real flag needs an internal Supplier and Customer pair

		update_received_qty_in_delivery_note(receipt)

		note.reload()
		self.assertEqual(note.total_internal_received_qty, 7)
		self.assertEqual(note.pr_submitted_count, 0)
		self.assertEqual(note.purchase_receipt_status, "Not Received")

	# ---- Pick List item details ----------------------------------------------------------------------------

	def test_pick_list_item_details_return_the_exact_picked_and_total_quantities(self):
		pick_list = make_pick_list(
			[
				{"item_code": ITEM, "warehouse": WH_A, "qty": 5, "picked_qty": 2, "main_item_code": "M1"},
				{"item_code": ITEM, "warehouse": WH_A, "qty": 4, "picked_qty": 1, "main_item_code": "M1"},
				# other main item and other item: must not be summed in
				{"item_code": ITEM, "warehouse": WH_A, "qty": 9, "picked_qty": 9, "main_item_code": "M2"},
				{
					"item_code": ITEM_OTHER,
					"warehouse": WH_A,
					"qty": 7,
					"picked_qty": 7,
					"main_item_code": "M1",
				},
			]
		)
		request = {"name": pick_list.name, "item_code": ITEM, "warehouse": WH_A, "main_item_code": "M1"}

		with mock.patch.object(frappe.local, "request", frappe._dict(data=json.dumps(request)), create=True):
			details = get_pick_list_item_details()

		self.assertEqual((details["picked_qty"], details["qty"]), (3, 9))
		self.assertEqual(details["name"], pick_list.name)
		self.assertEqual(details["status"], "Draft")
		self.assertEqual(details["warehouse"], WH_A)


def make_supplier_record():
	"""The Supplier used by the Purchase Orders of these tests."""
	if not frappe.db.exists("Supplier", SUPPLIER):
		frappe.get_doc(
			{"doctype": "Supplier", "supplier_name": SUPPLIER, "supplier_group": make_supplier_group()}
		).insert()


def make_pick_list(rows):
	"""A draft Pick List written straight to the database.

	Inserting through the document would run the app's Pick List hooks; the code under test only reads rows.
	"""
	pick_list = frappe.get_doc(
		{
			"doctype": "Pick List",
			"name": f"ZZ-AGG-PL-{frappe.generate_hash(length=8)}",
			"company": COMPANY,
			"purpose": "Delivery",
			"locations": [{**row, "stock_qty": row["qty"], "uom": "Nos"} for row in rows],
		}
	)
	pick_list.db_insert()
	for idx, row in enumerate(pick_list.locations, start=1):
		row.parent, row.parenttype, row.parentfield, row.idx = pick_list.name, "Pick List", "locations", idx
		row.name = frappe.generate_hash(length=10)
		row.db_insert()
	return pick_list

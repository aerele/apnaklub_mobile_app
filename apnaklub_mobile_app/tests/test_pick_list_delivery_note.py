# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Delivery Notes made from a Pick List by apnaklub's create_delivery_note (doc_events/pick_list.py).

v14 hid the Pick List's Create button once any Delivery Note of it existed. v16 keeps the button until all
picked stock is delivered, so the code itself must deliver only what is left and refuse while a draft exists.
Every test runs in a savepoint that is rolled back.
"""

from unittest.mock import patch

import frappe
from erpnext.selling.doctype.sales_order.sales_order import create_pick_list
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from apnaklub_mobile_app.apnaklub_mobile_app.doc_events import pick_list as pick_list_events
from apnaklub_mobile_app.tests.test_sales_order_reservation_status import (
	COMPANY,
	CUSTOMER,
	ITEM_A,
	ITEM_B,
	RATE,
	WH_A,
	WH_B,
	forget_cached_settings,
	make_bundle,
	make_customer,
	make_item,
)

OTHER_CUSTOMER = "_PLDN Other Customer"
NOTHING_LEFT = "Nothing picked in this Pick List is left to deliver."
BUNDLE = "_PLDN Bundle"
INTERNAL_CUSTOMER = "_PLDN Internal Customer"
IN_TRANSIT_WAREHOUSE = WH_B  # made by before_tests on every test site


class TestPickListDeliveryNote(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		cls.addClassCleanup(forget_cached_settings)
		super().setUpClass()
		for flag in (
			"auto_create_delivery_note_from_pick_list",
			"auto_create_sales_invoice_from_delivery_note",
		):
			frappe.db.set_single_value("Apnaklub Settings", flag, 0)
		for customer in (CUSTOMER, OTHER_CUSTOMER):
			make_customer(customer)
		for code in (ITEM_A, ITEM_B):
			make_item(code)
			make_stock_entry(item_code=code, target=WH_A, qty=500, rate=10, company=COMPANY)

	def setUp(self):
		frappe.db.savepoint("pldn_test")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="pldn_test")

	@staticmethod
	def make_order(customer=CUSTOMER, item=ITEM_A, qty=10):
		order = frappe.get_doc(
			doctype="Sales Order",
			customer=customer,
			company=COMPANY,
			transaction_date=nowdate(),
			delivery_date=add_days(nowdate(), 30),
			order_id=f"ZZ-PLDN-{frappe.generate_hash(length=8)}",
			items=[{"item_code": item, "qty": qty, "warehouse": WH_A, "rate": RATE}],
		)
		order.insert()
		order.submit()
		return order

	@staticmethod
	def make_pick_list(*orders, picked_qty=None):
		"""A submitted Pick List of the orders, in the given row order."""
		pick_list = None
		for order in orders:
			pick_list = create_pick_list(order.name, pick_list)
		for row in pick_list.locations:
			row.picked_qty = picked_qty or row.stock_qty
		pick_list.insert()
		pick_list.submit()
		return pick_list

	@staticmethod
	def delivery_notes_of(pick_list):
		return frappe.get_all(
			"Delivery Note",
			filters=[["Delivery Note Item", "against_pick_list", "=", pick_list.name]],
			pluck="name",
			distinct=True,
		)

	def test_a_second_create_after_a_submitted_delivery_note_delivers_nothing_more(self):
		pick_list = self.make_pick_list(self.make_order(qty=10), picked_qty=4)
		delivery_note = pick_list_events.create_delivery_note(pick_list.name)
		self.assertEqual(delivery_note.items[0].qty, 4)
		delivery_note.submit()

		with self.assertRaisesRegex(frappe.ValidationError, NOTHING_LEFT):
			pick_list_events.create_delivery_note(pick_list.name)
		self.assertEqual(len(self.delivery_notes_of(pick_list)), 1)

	def test_a_draft_delivery_note_blocks_another_one(self):
		pick_list = self.make_pick_list(self.make_order(qty=10), picked_qty=4)
		draft = pick_list_events.create_delivery_note(pick_list.name)
		self.assertEqual(draft.docstatus, 0)

		with self.assertRaisesRegex(frappe.ValidationError, "Draft Delivery Note"):
			pick_list_events.create_delivery_note(pick_list.name)
		self.assertEqual(self.delivery_notes_of(pick_list), [draft.name])

	def test_only_what_is_left_is_delivered_after_a_part_delivery(self):
		pick_list = self.make_pick_list(self.make_order(qty=10), picked_qty=4)
		first = pick_list_events.create_delivery_note(pick_list.name)
		first.items[0].qty = 3
		first.save()
		first.submit()

		second = pick_list_events.create_delivery_note(pick_list.name)

		self.assertEqual([row.qty for row in second.items], [1])

	def test_orders_of_one_customer_go_on_one_delivery_note_when_their_rows_are_apart(self):
		# rows: customer, other customer, customer again; groupby without sorting would drop the first order
		first, other, last = (
			self.make_order(),
			self.make_order(customer=OTHER_CUSTOMER),
			self.make_order(item=ITEM_B),
		)
		pick_list = self.make_pick_list(first, other, last)

		pick_list_events.create_delivery_note(pick_list.name)

		orders_by_customer = {}
		for name in self.delivery_notes_of(pick_list):
			delivery_note = frappe.get_doc("Delivery Note", name)
			orders_by_customer[delivery_note.customer] = {
				row.against_sales_order for row in delivery_note.items
			}
		self.assertEqual(
			orders_by_customer, {CUSTOMER: {first.name, last.name}, OTHER_CUSTOMER: {other.name}}
		)

	def test_the_status_written_when_the_background_delivery_note_fails_is_an_option_of_the_field(self):
		pick_list = self.make_pick_list(self.make_order(qty=10))
		with (
			patch.object(pick_list_events, "make_and_submit_delivery_note", side_effect=Exception("failed")),
			patch.object(frappe.db, "rollback"),
			patch.object(frappe, "log_error"),
		):
			pick_list_events.enqueue_delivery_note(pick_list.name)

		status = frappe.db.get_value("Pick List", pick_list.name, "delivery_note_status")
		options = frappe.get_meta("Pick List").get_options("delivery_note_status").split("\n")
		self.assertTrue(status)
		self.assertIn(status, options)

	def test_a_batch_row_delivered_in_part_saves_and_takes_the_picked_batch(self):
		item, batch = make_batch_item()
		pick_list = self.make_pick_list(self.make_order(item=item, qty=10))

		delivery_note = pick_list_events.create_delivery_note(pick_list.name)
		self.assertEqual(delivery_note.items[0].use_serial_batch_fields, 1)
		delivery_note.items[0].qty = 6
		delivery_note.save()
		delivery_note.submit()

		self.assertEqual(
			frappe.db.get_value("Pick List Item", pick_list.locations[0].name, "delivered_qty"), 6
		)
		self.assertEqual(delivered_entries(delivery_note), [(batch, None, -6)])

	def test_a_serial_row_delivered_in_part_saves_and_takes_the_chosen_serial_nos(self):
		item = make_serial_item()
		pick_list = self.make_pick_list(self.make_order(item=item, qty=10))

		delivery_note = pick_list_events.create_delivery_note(pick_list.name)
		self.assertEqual(delivery_note.items[0].use_serial_batch_fields, 1)
		chosen = delivery_note.items[0].serial_no.split("\n")[:6]
		delivery_note.items[0].qty = 6
		delivery_note.items[0].serial_no = "\n".join(chosen)
		delivery_note.save()
		delivery_note.submit()

		self.assertEqual(
			frappe.db.get_value("Pick List Item", pick_list.locations[0].name, "delivered_qty"), 6
		)
		self.assertEqual(sorted(entry[1] for entry in delivered_entries(delivery_note)), sorted(chosen))

	def test_a_product_bundle_goes_on_one_row_with_its_packed_items_from_the_pick_list(self):
		make_bundle(BUNDLE, [(ITEM_A, 2), (ITEM_B, 3)])
		pick_list = self.make_pick_list(self.make_order(item=BUNDLE, qty=4))

		delivery_note = pick_list_events.create_delivery_note(pick_list.name)

		self.assertEqual([(row.item_code, row.qty) for row in delivery_note.items], [(BUNDLE, 4)])
		self.assertEqual(
			{row.item_code: (row.qty, row.warehouse) for row in delivery_note.packed_items},
			{
				row.item_code: (row.stock_qty, row.warehouse)
				for row in pick_list.locations
				if row.product_bundle_item
			},
		)
		self.assertEqual(
			{row.item_code: (row.qty, row.warehouse) for row in delivery_note.packed_items},
			{ITEM_A: (8, WH_A), ITEM_B: (12, WH_A)},
		)
		delivery_note.submit()
		self.assertEqual(delivery_note.docstatus, 1)

	def test_rows_without_a_sales_order_are_delivered_for_the_picked_qty_only_once(self):
		pick_list = frappe.get_doc(
			doctype="Pick List",
			company=COMPANY,
			purpose="Delivery",
			customer=CUSTOMER,
			locations=[
				{
					"item_code": item,
					"warehouse": WH_A,
					"qty": 10,
					"stock_qty": 10,
					"picked_qty": picked_qty,
					"uom": "Nos",
					"stock_uom": "Nos",
					"conversion_factor": 1,
				}
				for item, picked_qty in ((ITEM_A, 4), (ITEM_B, 7))
			],
		)
		pick_list.insert()
		pick_list.submit()

		delivery_note = pick_list_events.create_delivery_note(pick_list.name)

		self.assertEqual(delivery_note.customer, CUSTOMER)
		self.assertEqual(
			[(row.item_code, row.qty) for row in delivery_note.items], [(ITEM_A, 4), (ITEM_B, 7)]
		)
		delivery_note.submit()
		with self.assertRaisesRegex(frappe.ValidationError, NOTHING_LEFT):
			pick_list_events.create_delivery_note(pick_list.name)
		self.assertEqual(self.delivery_notes_of(pick_list), [delivery_note.name])

	def test_the_rows_of_an_internal_customer_take_the_in_transit_warehouse_of_the_pick_list_as_target(self):
		make_internal_customer(INTERNAL_CUSTOMER)
		order = self.make_order(customer=INTERNAL_CUSTOMER)
		pick_list = create_pick_list(order.name)
		pick_list.intransit_warehouse = IN_TRANSIT_WAREHOUSE
		for row in pick_list.locations:
			row.picked_qty = row.stock_qty
		pick_list.insert()
		pick_list.submit()

		delivery_note = pick_list_events.create_delivery_note(pick_list.name)

		self.assertEqual(delivery_note.is_internal_customer, 1)
		self.assertEqual(
			[(row.warehouse, row.target_warehouse) for row in delivery_note.items],
			[(WH_A, IN_TRANSIT_WAREHOUSE)],
		)

	def test_the_background_delivery_note_stops_at_a_draft_one_and_marks_the_pick_list_failed(self):
		pick_list = self.make_pick_list(self.make_order(qty=10))
		draft = pick_list_events.create_delivery_note(pick_list.name)
		self.assertEqual(draft.docstatus, 0)

		with patch.object(frappe.db, "rollback"), patch.object(frappe, "log_error"):
			pick_list_events.enqueue_delivery_note(pick_list.name)

		self.assertEqual(self.delivery_notes_of(pick_list), [draft.name])
		self.assertEqual(
			frappe.db.get_value("Pick List", pick_list.name, "delivery_note_status"),
			"Delivery Note Creation Failed",
		)

	def test_a_pick_list_is_not_cancelled_while_its_delivery_note_is_submitted(self):
		pick_list = self.make_pick_list(self.make_order(qty=10))
		delivery_note = pick_list_events.create_delivery_note(pick_list.name)
		delivery_note.submit()

		with self.assertRaisesRegex(frappe.ValidationError, "Cannot cancel this Pick List"):
			pick_list.reload()
			pick_list.cancel()

		# as in v14, cancelling the Delivery Note first frees the Pick List
		delivery_note.cancel()
		pick_list.reload()
		pick_list.cancel()
		self.assertEqual(pick_list.docstatus, 2)

	def test_a_draft_delivery_note_does_not_stop_the_pick_list_cancel(self):
		pick_list = self.make_pick_list(self.make_order(qty=10))
		pick_list_events.create_delivery_note(pick_list.name)

		pick_list.reload()
		pick_list.cancel()
		self.assertEqual(pick_list.docstatus, 2)


def make_internal_customer(name):
	"""A customer that represents a company, so its Sales Orders are internal transfers."""
	if frappe.db.exists("Customer", name):
		return
	customer = frappe.get_doc(
		doctype="Customer",
		customer_name=name,
		customer_group="Commercial",
		territory="All Territories",
		customer_identification_number=name,  # mandatory custom field
		is_internal_customer=1,
		represents_company=COMPANY,
	)
	customer.append("companies", {"company": COMPANY})
	customer.insert()


def make_batch_item():
	"""A batch item with one batch of 50 in stock, as the picked batch of the tests."""
	code = f"_PLDN Batch {frappe.generate_hash(length=6)}"
	frappe.get_doc(
		doctype="Item",
		item_code=code,
		item_name=code,
		item_group="All Item Groups",
		stock_uom="Nos",
		gst_hsn_code="21069099",  # India Compliance requires one
		is_stock_item=1,
		has_batch_no=1,
	).insert()
	batch = frappe.get_doc(doctype="Batch", batch_id=f"{code}-B1", item=code).insert().name
	make_stock_entry(item_code=code, target=WH_A, qty=50, rate=10, company=COMPANY, batch_no=batch)
	return code, batch


def make_serial_item():
	"""A serial item with 20 serial nos in stock."""
	code = f"_PLDN Serial {frappe.generate_hash(length=6)}"
	frappe.get_doc(
		doctype="Item",
		item_code=code,
		item_name=code,
		item_group="All Item Groups",
		stock_uom="Nos",
		gst_hsn_code="21069099",
		is_stock_item=1,
		has_serial_no=1,
		serial_no_series=f"{code}-.####",
	).insert()
	serial_nos = "\n".join(f"{code}-S{index:02d}" for index in range(1, 21))
	make_stock_entry(
		item_code=code,
		target=WH_A,
		qty=20,
		rate=10,
		company=COMPANY,
		serial_no=serial_nos,
		use_serial_batch_fields=1,
	)
	return code


def delivered_entries(delivery_note):
	"""(batch, serial no, qty) of the stock the Delivery Note took out, from its ledger bundle."""
	bundle = frappe.db.get_value(
		"Stock Ledger Entry",
		{"voucher_no": delivery_note.name, "is_cancelled": 0},
		"serial_and_batch_bundle",
	)
	return [
		(entry.batch_no, entry.serial_no, entry.qty)
		for entry in frappe.get_all(
			"Serial and Batch Entry",
			filters={"parent": bundle},
			fields=["batch_no", "serial_no", "qty"],
			order_by="idx",
		)
	]

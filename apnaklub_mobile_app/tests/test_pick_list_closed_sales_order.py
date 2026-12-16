# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Tests for before_submit of Pick List (doc_events/pick_list.py): a Pick List of a Closed Sales Order is not
submitted.

The tests submit for real, through Document.submit, so that the hook is proved to be wired in hooks.py. The
Pick List -> Delivery Note automation is switched off, and every test runs in a savepoint that is rolled back
(the class data is rolled back when the class ends), so nothing is left behind.
"""

from unittest.mock import patch

import frappe
from erpnext.selling.doctype.sales_order.sales_order import create_pick_list, update_status
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_link_to_form, get_url_to_form, nowdate, parse_json

from apnaklub_mobile_app.tests.test_sales_order_reservation_status import (
	COMPANY,
	CUSTOMER,
	ITEM_A,
	ITEM_B,
	RATE,
	WH_A,
	forget_cached_settings,
	make_customer,
	make_item,
)

PICK_LIST_MODULE = "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list"
CLOSED_MESSAGE = "Cannot submit: Sales Order {0} is Closed. Remove its rows from this Pick List or re-open the Sales Order."


class TestPickListClosedSalesOrder(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		cls.addClassCleanup(forget_cached_settings)
		super().setUpClass()
		for flag in (
			"auto_create_delivery_note_from_pick_list",
			"auto_create_sales_invoice_from_delivery_note",
		):
			frappe.db.set_single_value("Apnaklub Settings", flag, 0)
		if not frappe.db.exists("Role", "Internal Control"):
			frappe.get_doc({"doctype": "Role", "role_name": "Internal Control"}).insert()
			frappe.clear_cache()
		make_customer(CUSTOMER)
		for code in (ITEM_A, ITEM_B):
			make_item(code)
			make_stock_entry(item_code=code, target=WH_A, qty=500, rate=10, company=COMPANY)

	def setUp(self):
		frappe.db.savepoint("plc_test")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="plc_test")

	# ---- helpers -------------------------------------------------------------------------------------------

	def make_order(self, item=ITEM_A):
		order = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"customer": CUSTOMER,
				"company": COMPANY,
				"transaction_date": nowdate(),
				"delivery_date": add_days(nowdate(), 30),
				"order_id": f"ZZ-PLC-{frappe.generate_hash(length=8)}",
				"items": [{"item_code": item, "qty": 3, "warehouse": WH_A, "rate": RATE}],
			}
		)
		order.insert()
		order.submit()
		return order

	def make_pick_list(self, *orders):
		"""A draft Pick List with every row picked, covering the given orders."""
		pick_list = None
		for order in orders:
			pick_list = create_pick_list(order.name, pick_list)
		for row in pick_list.locations:
			row.picked_qty = row.stock_qty
		pick_list.insert()
		return pick_list

	def set_status(self, order, status):
		"""Through ERPNext's own update_status, as the Close button of the form does."""
		update_status(status, order.name)

	def submit_blocked(self, pick_list, title="Sales Order Closed"):
		"""Submit, expect the "Sales Order Closed" error, and return its message."""
		with self.assertRaises(frappe.ValidationError) as caught:
			pick_list.submit()
		# v16 keeps each message as a dict, v14 kept it as JSON text
		self.assertEqual(parse_json(frappe.message_log[-1])["title"], title)
		frappe.clear_messages()
		pick_list.reload()
		self.assertEqual(pick_list.docstatus, 0)
		return str(caught.exception)

	# ---- tests ---------------------------------------------------------------------------------------------

	def test_a_pick_list_of_a_closed_order_is_not_submitted_and_the_message_names_the_order(self):
		order = self.make_order()
		pick_list = self.make_pick_list(order)
		self.set_status(order, "Closed")

		message = self.submit_blocked(pick_list)

		self.assertIn(CLOSED_MESSAGE.format(get_link_to_form("Sales Order", order.name)), message)
		self.assertEqual(frappe.db.get_value("Pick List", pick_list.name, "docstatus"), 0)

	def test_the_order_is_a_link_to_the_sales_order(self):
		order = self.make_order()
		pick_list = self.make_pick_list(order)
		self.set_status(order, "Closed")

		self.assertIn(f'href="{get_url_to_form("Sales Order", order.name)}"', self.submit_blocked(pick_list))

	def test_with_an_open_and_a_closed_order_only_the_closed_one_is_named(self):
		open_order, closed_order = self.make_order(), self.make_order(ITEM_B)
		pick_list = self.make_pick_list(open_order, closed_order)
		self.set_status(closed_order, "Closed")

		message = self.submit_blocked(pick_list)

		self.assertIn(closed_order.name, message)
		self.assertNotIn(open_order.name, message)

	def test_every_closed_order_is_named_once_in_row_order(self):
		first, second, open_order = self.make_order(), self.make_order(ITEM_B), self.make_order()
		pick_list = self.make_pick_list(first, open_order, second)
		pick_list.append("locations", {**pick_list.locations[0].as_dict(), "name": None, "idx": None})
		pick_list.save()  # a second row of the first order
		self.set_status(first, "Closed")
		self.set_status(second, "Closed")

		message = self.submit_blocked(pick_list)

		first_link, second_link = (get_link_to_form("Sales Order", order.name) for order in (first, second))
		self.assertEqual(message.count(first_link), 1)
		self.assertEqual(message.count(second_link), 1)
		self.assertLess(message.index(first_link), message.index(second_link))
		self.assertNotIn(open_order.name, message)
		self.assertEqual(message.count("<li>"), 2)

	def test_open_orders_submit_as_before(self):
		order = self.make_order()
		pick_list = self.make_pick_list(order)

		pick_list.submit()

		self.assertEqual(frappe.db.get_value("Pick List", pick_list.name, "docstatus"), 1)

	def test_an_order_that_was_re_opened_submits(self):
		order = self.make_order()
		pick_list = self.make_pick_list(order)
		self.set_status(order, "Closed")
		self.submit_blocked(pick_list)

		self.set_status(order, "Draft")  # ERPNext's re-open
		pick_list.reload()
		pick_list.submit()

		self.assertEqual(frappe.db.get_value("Pick List", pick_list.name, "docstatus"), 1)

	def test_an_order_on_hold_is_not_blocked(self):
		order = self.make_order()
		pick_list = self.make_pick_list(order)
		self.set_status(order, "On Hold")

		pick_list.submit()

		self.assertEqual(frappe.db.get_value("Pick List", pick_list.name, "docstatus"), 1)

	def test_rows_without_a_sales_order_are_ignored(self):
		order = self.make_order()
		pick_list = self.make_pick_list(order)
		pick_list.append(
			"locations",
			{"item_code": ITEM_B, "warehouse": WH_A, "qty": 1, "stock_qty": 1, "picked_qty": 1, "uom": "Nos"},
		)
		pick_list.save()

		pick_list.submit()  # the extra row has no order, the other order is open

		self.assertEqual(frappe.db.get_value("Pick List", pick_list.name, "docstatus"), 1)

	def test_clearing_the_rows_sales_order_does_not_hide_a_closed_order(self):
		# the field is read-only in the form, but the API accepts an empty value
		order = self.make_order()
		pick_list = self.make_pick_list(order)
		self.set_status(order, "Closed")
		for row in pick_list.locations:
			row.sales_order = None  # sales_order_item still points at the order's line
		pick_list.save()
		self.assertFalse(any(row.sales_order for row in pick_list.locations))

		message = self.submit_blocked(pick_list)

		self.assertIn(CLOSED_MESSAGE.format(get_link_to_form("Sales Order", order.name)), message)

	def test_a_row_pointing_at_an_open_order_but_a_closed_orders_line_is_blocked(self):
		closed, open_order = self.make_order(), self.make_order(ITEM_B)
		pick_list = self.make_pick_list(closed)
		self.set_status(closed, "Closed")
		for row in pick_list.locations:
			row.sales_order = open_order.name  # the line (sales_order_item) is still the Closed order's
		pick_list.save()

		message = self.submit_blocked(pick_list)

		self.assertIn(CLOSED_MESSAGE.format(get_link_to_form("Sales Order", closed.name)), message)
		self.assertNotIn(open_order.name, message)

	def test_a_closed_order_is_still_found_when_the_user_may_not_read_it(self):
		order = self.make_order()
		pick_list = self.make_pick_list(order)
		self.set_status(order, "Closed")
		email = "zz-plc-stock@example.com"
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "ZZ PLC", "send_welcome_email": 0}
		).insert()
		user.add_roles("Stock User")
		frappe.clear_cache(user=email)
		frappe.set_user(email)
		pick_list = frappe.get_doc("Pick List", pick_list.name)

		self.assertIn(order.name, self.submit_blocked(pick_list))

	def test_the_title_and_the_message_go_through_the_translation_function(self):
		order = self.make_order()
		pick_list = self.make_pick_list(order)
		self.set_status(order, "Closed")

		with patch(f"{PICK_LIST_MODULE}._", side_effect=lambda text: f"T[{text}]"):
			message = self.submit_blocked(pick_list, title="T[Sales Order Closed]")

		self.assertTrue(message.startswith("T[Cannot submit: Sales Order <a "))
		self.assertTrue(
			message.endswith("is Closed. Remove its rows from this Pick List or re-open the Sales Order.]")
		)

	def test_the_hook_is_registered_for_before_submit_and_the_existing_ones_are_kept(self):
		hooks = frappe.get_hooks("doc_events")["Pick List"]
		self.assertEqual(hooks["before_submit"], [f"{PICK_LIST_MODULE}.before_submit"])
		# other modules hook the same events too (the linked qty check on submit and cancel)
		for event in ("validate", "before_save", "on_cancel", "on_trash", "on_submit"):
			self.assertIn(f"{PICK_LIST_MODULE}.{event}", hooks[event])

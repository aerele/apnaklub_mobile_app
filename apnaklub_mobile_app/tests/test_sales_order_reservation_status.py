# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Tests for the Sales Order Reservation Status report.

Builds its own ZZ-SOR items, customers and stock on the test site; every test runs in a savepoint that is
rolled back, and the class data is rolled back when the class ends.
"""

import copy
import json
import time
from datetime import timedelta
from unittest.mock import patch

import frappe
from erpnext.selling.doctype.sales_order.sales_order import (
	close_or_unclose_sales_orders,
	create_pick_list,
	make_delivery_note,
	make_sales_invoice,
)
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.stock_balance import get_reserved_qty
from frappe.desk.query_report import run as run_report
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, now_datetime, nowdate

from apnaklub_mobile_app.apnaklub_mobile_app.report.sales_order_reservation_status.sales_order_reservation_status import (
	BACKGROUND_CLOSE_ABOVE,
	CLOSE_BATCH_SIZE,
	LONG_QUEUE_ABOVE,
	MAX_ORDERS_PER_CLOSE,
	close_orders_in_background,
	close_sales_orders,
	execute,
	get_close_queue,
	get_order_items,
	get_reason_not_to_close,
	get_summary_html,
)
from apnaklub_mobile_app.tests.test_po_budget import make_supplier_group, record_queries

REPORT = "Sales Order Reservation Status"
COMPANY = "Apnaklub Test"
CUSTOMER = "ZZ SOR Customer"
OTHER_CUSTOMER = "ZZ SOR Other Customer"
SUPPLIER = "ZZ SOR Supplier"
TERRITORY = "ZZ SOR Territory"  # of OTHER_CUSTOMER only
NO_ACCESS_ROLE = "ZZ SOR No Access"  # a desk role with no permission on Sales Order
ITEM_A, ITEM_B, ITEM_NS = "ZZ-SOR-A", "ZZ-SOR-B", "ZZ-SOR-NONSTOCK"
ITEM_BOX = "ZZ-SOR-BOX"  # stock UOM Nos, 12 per Box
BUNDLE, BUNDLE_AB = "ZZ-SOR-BUNDLE", "ZZ-SOR-BUNDLE-AB"  # A x2 + non-stock x1; A x1 + B x1
WH_A = "BLR-S-A1 - AT"  # under "BLR - AT"
WH_B = "BLR2-S-A1 - AT"  # under "BLR2 - AT"
COMMIT_POINT = "sor_test_commit"  # stands in for a commit: the state a rollback returns to
RATE = 100
MODULE = "apnaklub_mobile_app.apnaklub_mobile_app.report.sales_order_reservation_status.sales_order_reservation_status"


class TestSalesOrderReservationStatus(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		# cleanups run last-in-first-out: registered before the base class's rollback, this runs after it,
		# so later test classes do not read the flags cached below
		cls.addClassCleanup(forget_cached_settings)
		super().setUpClass()
		# the Pick List -> Delivery Note -> Invoice automation must not run during the tests
		for flag in (
			"auto_create_delivery_note_from_pick_list",
			"auto_create_sales_invoice_from_delivery_note",
		):
			frappe.db.set_single_value("Apnaklub Settings", flag, 0)
		if not frappe.db.exists("Role", "Internal Control"):
			frappe.get_doc({"doctype": "Role", "role_name": "Internal Control"}).insert()
			frappe.clear_cache()
		if not frappe.db.exists("Territory", TERRITORY):
			frappe.get_doc(
				{"doctype": "Territory", "territory_name": TERRITORY, "parent_territory": "All Territories"}
			).insert()
		make_customer(CUSTOMER)
		make_customer(OTHER_CUSTOMER, territory=TERRITORY)
		make_supplier()
		for code in (ITEM_A, ITEM_B):
			make_item(code)
			for warehouse in (WH_A, WH_B):
				make_stock_entry(item_code=code, target=warehouse, qty=500, rate=10, company=COMPANY)
		make_item(ITEM_NS, is_stock_item=0)
		make_item(ITEM_BOX, uoms=[{"uom": "Box", "conversion_factor": 12}])
		make_stock_entry(item_code=ITEM_BOX, target=WH_A, qty=500, rate=10, company=COMPANY)
		make_bundle(BUNDLE, [(ITEM_A, 2), (ITEM_NS, 1)])
		make_bundle(BUNDLE_AB, [(ITEM_A, 1), (ITEM_B, 1)])

	def setUp(self):
		frappe.db.savepoint("sor_test")
		# a real commit would end the test's transaction and keep its data: it only marks a savepoint here
		patcher = patch("frappe.db.commit", side_effect=lambda: frappe.db.savepoint(COMMIT_POINT))
		self.commit = patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="sor_test")

	# ---- helpers -------------------------------------------------------------------------------------------

	def rows(self, **filters):
		"""Report rows for the test customer unless told otherwise."""
		return execute(self.filters(**filters))[1]

	def filters(self, **filters):
		return frappe._dict({"company": COMPANY, "customer": CUSTOMER, **filters})

	def row_for(self, order, **filters):
		found = [row for row in self.rows(**filters) if row["sales_order"] == order.name]
		self.assertLessEqual(len(found), 1, "an order must be listed once")
		return found[0] if found else None

	def listed(self, order, **filters):
		return self.row_for(order, **filters) is not None

	def make_order(self, items=None, customer=CUSTOMER, days_old=10, submit=True, **fields):
		"""Submit a Sales Order dated `days_old` days ago; `items` are dicts or (code, qty, warehouse)."""
		items = items or [(ITEM_A, 5, WH_A)]
		rows = [
			item
			if isinstance(item, dict)
			else {"item_code": item[0], "qty": item[1], "warehouse": item[2], "rate": RATE}
			for item in items
		]
		order = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"customer": customer,
				# only the desk form sets it
				"territory": frappe.db.get_value("Customer", customer, "territory"),
				"company": COMPANY,
				"transaction_date": add_days(nowdate(), -days_old),
				"delivery_date": add_days(nowdate(), 30),
				"order_id": f"ZZ-SOR-{frappe.generate_hash(length=8)}",
				"items": [{"rate": RATE, **row} for row in rows],
				**fields,
			}
		)
		order.insert()
		if submit:
			order.submit()
		return order

	def make_pick_list(self, *orders, submit=False):
		pick_list = None
		for order in orders:
			pick_list = create_pick_list(order.name, pick_list)
		for row in pick_list.locations:
			row.picked_qty = row.stock_qty  # the app drops rows that were not picked when submitting
		pick_list.insert()
		if submit:
			pick_list.submit()
		return pick_list

	def make_user(self, email, *roles, restrict_to=None):
		"""A user with `roles`, limited by a User Permission given as (doctype, value)."""
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "ZZ SOR", "send_welcome_email": 0}
		).insert()
		user.add_roles(*roles)
		if restrict_to:
			frappe.get_doc(
				{
					"doctype": "User Permission",
					"user": email,
					"allow": restrict_to[0],
					"for_value": restrict_to[1],
					"apply_to_all_doctypes": 1,
				}
			).insert()
		frappe.clear_cache(user=email)
		return email

	def run_as(self, user, **filters):
		frappe.set_user(user)
		# the report is a prepared report: ask for the rows now instead of a background run
		return run_report(
			REPORT, filters=json.dumps(dict(self.filters(**filters))), ignore_prepared_report=True
		)

	# ---- 10.1 which orders are listed ------------------------------------------------------------------------

	def test_a_submitted_untouched_order_is_listed(self):
		order = self.make_order()
		row = self.row_for(order)
		self.assertEqual(row["customer"], CUSTOMER)
		self.assertFalse(row["pick_list"])

	def test_a_draft_order_is_never_listed_whatever_its_status(self):
		order = self.make_order(submit=False)
		frappe.db.set_value("Sales Order", order.name, "status", "To Deliver and Bill")
		self.assertFalse(self.listed(order))

	def test_a_cancelled_order_is_not_listed(self):
		order = self.make_order()
		order.cancel()
		self.assertFalse(self.listed(order))

	def test_a_skip_delivery_note_order_waiting_to_be_billed_is_listed(self):
		order = self.make_order(skip_delivery_note=1)
		self.assertEqual(frappe.db.get_value("Sales Order", order.name, "status"), "To Bill")
		self.assertTrue(self.listed(order))

	def test_on_hold_and_closed_orders_are_not_listed(self):
		held, closed = self.make_order(), self.make_order()
		held.update_status("On Hold")
		close_or_unclose_sales_orders(json.dumps([closed.name]), "Closed")
		self.assertFalse(self.listed(held))
		self.assertFalse(self.listed(closed))

	def test_a_partly_picked_delivered_or_billed_order_is_not_listed(self):
		for field in ("per_picked", "per_delivered", "per_billed"):
			with self.subTest(field):
				order = self.make_order()
				self.assertTrue(self.listed(order))
				frappe.db.set_value("Sales Order", order.name, field, 0.5)
				self.assertFalse(self.listed(order))

	# ---- 10.2 orders leave and come back ---------------------------------------------------------------------

	def test_order_leaves_after_a_submitted_pick_list_and_returns_when_it_is_cancelled(self):
		order = self.make_order()
		pick_list = self.make_pick_list(order, submit=True)
		self.assertFalse(self.listed(order))
		pick_list.cancel()
		self.assertTrue(self.listed(order))

	def test_order_leaves_after_a_submitted_delivery_note(self):
		order = self.make_order()
		make_and_submit(make_delivery_note(order.name))
		self.assertFalse(self.listed(order))

	def test_order_leaves_after_a_submitted_invoice_that_updates_stock(self):
		order = self.make_order()
		invoice = make_sales_invoice(order.name)
		invoice.update_stock = 1
		invoice.parent_warehouse = "BLR - AT"  # mandatory custom field
		make_and_submit(invoice)
		self.assertFalse(self.listed(order))

	def test_order_leaves_when_closed_and_returns_when_reopened(self):
		order = self.make_order()
		close_or_unclose_sales_orders(json.dumps([order.name]), "Closed")
		self.assertFalse(self.listed(order))
		close_or_unclose_sales_orders(json.dumps([order.name]), "Open")
		self.assertTrue(self.listed(order))

	# ---- 10.3 draft Pick Lists ---------------------------------------------------------------------

	def test_pick_list_column_follows_the_draft_pick_list(self):
		order = self.make_order()
		self.assertFalse(self.row_for(order)["pick_list"])

		pick_list = self.make_pick_list(order)
		self.assertEqual(self.row_for(order)["pick_list"], pick_list.name)

		frappe.delete_doc("Pick List", pick_list.name)
		self.assertFalse(self.row_for(order)["pick_list"])

	def test_with_two_drafts_the_latest_modified_is_shown(self):
		order = self.make_order()
		first = self.make_pick_list(order)
		second = self.make_pick_list(order)  # a second draft needs the Internal Control role
		# the first one (lower name) was touched last, so a name order alone would pick the wrong one
		set_modified(first, days_ago=1)
		set_modified(second, days_ago=6)
		self.assertGreater(second.name, first.name)
		self.assertEqual(self.row_for(order)["pick_list"], first.name)

	def test_a_draft_covering_two_orders_is_shown_on_both_rows(self):
		first, second = self.make_order(), self.make_order()
		pick_list = self.make_pick_list(first, second)
		for order in (first, second):
			row = self.row_for(order)
			self.assertEqual(row["pick_list"], pick_list.name)

	def test_a_cancelled_pick_list_is_not_a_draft(self):
		order = self.make_order()
		self.make_pick_list(order, submit=True).cancel()
		self.assertFalse(self.row_for(order)["pick_list"])

	def test_has_pick_list_filter(self):
		fresh, drafted = self.make_order(), self.make_order()
		pick_list = self.make_pick_list(drafted)
		cancelled = self.make_order()
		self.make_pick_list(cancelled, submit=True).cancel()  # a cancelled Pick List is not a draft

		for value in (0, None, "0", "x", ["!=", ""]):  # anything that is not 1 means "all stuck orders"
			with self.subTest(value):
				names = [row["sales_order"] for row in self.rows(has_pick_list=value)]
				self.assertCountEqual(names, [fresh.name, drafted.name, cancelled.name])
		for value in (1, "1", True):
			with self.subTest(value):
				rows = self.rows(has_pick_list=value)
				self.assertEqual(
					[(row["sales_order"], row["pick_list"]) for row in rows], [(drafted.name, pick_list.name)]
				)

	# ---- 10.4 / 5a reserved quantity and value -----------------------------------------------------------------

	def test_reserved_qty_equals_the_stock_balance_reservation_for_a_lone_order(self):
		order = self.make_order([(ITEM_A, 7, WH_A)])
		row = self.row_for(order)
		self.assertEqual(row["reserved_qty"], 7)
		self.assertEqual(row["reserved_qty"], get_reserved_qty(ITEM_A, WH_A))
		self.assertEqual(row["warehouse"], WH_A)
		self.assertEqual(row["items"], 1)

	def test_reserved_qty_summed_over_listed_orders_never_exceeds_the_stock_balance_reservation(self):
		orders = [self.make_order([(ITEM_A, 3, WH_A)]), self.make_order([(ITEM_A, 4, WH_A)])]
		closed = self.make_order([(ITEM_A, 100, WH_A)])
		close_or_unclose_sales_orders(json.dumps([closed.name]), "Closed")
		listed = sum(self.row_for(order)["reserved_qty"] for order in orders)
		self.assertEqual(listed, 7)
		self.assertEqual(get_reserved_qty(ITEM_A, WH_A), 7)

	def test_stock_qty_is_shown_for_a_row_in_a_bigger_uom(self):
		order = self.make_order(
			[{"item_code": ITEM_BOX, "qty": 2, "uom": "Box", "conversion_factor": 12, "warehouse": WH_A}]
		)
		row = self.row_for(order)
		self.assertEqual(row["reserved_qty"], 24)
		self.assertEqual(row["reserved_qty"], get_reserved_qty(ITEM_BOX, WH_A))

	def test_rows_that_reserve_nothing_add_zero(self):
		order = self.make_order(
			[
				(ITEM_NS, 3, WH_A),
				{
					"item_code": ITEM_A,
					"qty": 4,
					"warehouse": WH_A,
					"delivered_by_supplier": 1,
					"supplier": SUPPLIER,
				},
			]
		)
		row = self.row_for(order)
		self.assertEqual(row["reserved_qty"], 0)
		self.assertEqual(row["items"], 2)
		self.assertEqual(get_reserved_qty(ITEM_A, WH_A), 0)

	def test_a_row_without_a_warehouse_adds_zero(self):
		order = self.make_order([(ITEM_NS, 3, WH_A), (ITEM_A, 2, WH_A)])
		frappe.db.set_value("Sales Order Item", order.items[1].name, "warehouse", None)
		row = self.row_for(order)
		self.assertEqual(row["reserved_qty"], 0)
		self.assertEqual(row["warehouse"] or "", "")

	def test_a_bundle_reserves_its_stock_components_and_ignores_a_non_stock_one(self):
		order = self.make_order([(BUNDLE, 3, WH_A)])
		row = self.row_for(order)
		self.assertEqual(row["reserved_qty"], 6)  # 3 bundles x 2 of A; the non-stock part adds nothing
		self.assertEqual(row["reserved_qty"], get_reserved_qty(ITEM_A, WH_A))

	def test_a_bundle_reserves_in_the_warehouse_of_its_packed_row(self):
		order = self.make_order([(BUNDLE, 3, WH_A)])
		packed = frappe.db.get_value("Packed Item", {"parent": order.name, "item_code": ITEM_A})
		frappe.db.set_value("Packed Item", packed, "warehouse", WH_B)
		row = self.row_for(order)
		self.assertEqual(row["warehouse"], WH_B)
		self.assertEqual(row["reserved_qty"], get_reserved_qty(ITEM_A, WH_B))
		self.assertEqual(self.row_for(order, warehouse="BLR2 - AT")["reserved_qty"], 6)
		self.assertEqual(
			self.row_for(order, warehouse="BLR - AT")["reserved_qty"], 0
		)  # only the bundle row is there

	def test_a_bundle_splits_across_warehouses_under_a_filter(self):
		order = self.make_order([(BUNDLE_AB, 2, WH_A)])
		packed = frappe.db.get_value("Packed Item", {"parent": order.name, "item_code": ITEM_B})
		frappe.db.set_value("Packed Item", packed, "warehouse", WH_B)
		for warehouse in ("BLR - AT", "BLR2 - AT"):
			with self.subTest(warehouse):
				row = self.row_for(order, warehouse=warehouse)
				self.assertEqual(row["reserved_qty"], 2)
		self.assertEqual(self.row_for(order)["reserved_qty"], 4)
		self.assertEqual(self.row_for(order)["warehouse"], "Multiple")

	def test_a_bundle_with_two_packed_rows_in_the_filtered_warehouse_reserves_both(self):
		order = self.make_order([(BUNDLE_AB, 2, WH_A)])
		for warehouse in (WH_A, "BLR - AT"):
			with self.subTest(warehouse):
				self.assertEqual(self.row_for(order, warehouse=warehouse)["reserved_qty"], 4)

	def test_a_bundle_whose_packed_rows_are_all_elsewhere_reserves_nothing_under_the_filter(self):
		order = self.make_order([(BUNDLE_AB, 2, WH_A)])  # the bundle row itself is in WH_A
		frappe.db.set_value("Packed Item", {"parent": order.name}, "warehouse", WH_B)
		row = self.row_for(order, warehouse="BLR - AT")
		self.assertEqual((row["reserved_qty"], row["warehouse"]), (0, ""))
		self.assertEqual(self.row_for(order, warehouse="BLR2 - AT")["reserved_qty"], 4)

	def test_a_drop_shipped_bundle_reserves_nothing_for_its_packed_rows(self):
		order = self.make_order([(BUNDLE, 3, WH_A)])
		frappe.db.set_value(
			"Sales Order Item", order.items[0].name, {"delivered_by_supplier": 1, "supplier": SUPPLIER}
		)
		row = self.row_for(order)
		self.assertEqual((row["reserved_qty"], row["warehouse"]), (0, ""))
		self.assertEqual(get_reserved_qty(ITEM_A, WH_A), 0)

	def test_company_is_required(self):
		for company in (None, ""):
			with (
				self.subTest(company),
				self.assertRaisesRegex(frappe.ValidationError, "Company is mandatory"),
			):
				execute(self.filters(company=company))
		with self.assertRaisesRegex(frappe.ValidationError, "Company is mandatory"):
			execute({"customer": CUSTOMER})

	def test_equally_recent_drafts_are_told_apart_by_name(self):
		order = self.make_order()
		first, second = self.make_pick_list(order), self.make_pick_list(order)
		same_time = now_datetime()
		for pick_list in (first, second):
			frappe.db.set_value("Pick List", pick_list.name, "modified", same_time, update_modified=False)
		self.assertEqual(self.row_for(order)["pick_list"], max(first.name, second.name))

	def test_filters_that_are_not_plain_values_are_refused(self):
		for key in ("warehouse", "customer", "order_id", "company"):
			with self.subTest(key), self.assertRaisesRegex(frappe.ValidationError, "Invalid filter"):
				execute(self.filters(**{key: ["!=", ""]}))
		with self.assertRaisesRegex(frappe.ValidationError, "Invalid filter"):
			execute(self.filters(from_date={"a": 1}))

	def test_warehouse_filter_counts_only_rows_in_it(self):
		order = self.make_order([(ITEM_A, 3, WH_A), (ITEM_B, 5, WH_B)])
		self.assertEqual(self.row_for(order)["reserved_qty"], 8)
		self.assertEqual(self.row_for(order)["warehouse"], "Multiple")

		row = self.row_for(order, warehouse="BLR - AT")  # a group warehouse includes its shelves
		self.assertEqual((row["reserved_qty"], row["warehouse"]), (3, WH_A))
		row = self.row_for(order, warehouse=WH_B)
		self.assertEqual((row["reserved_qty"], row["warehouse"]), (5, WH_B))
		self.assertFalse(self.listed(order, warehouse="CHN - AT"))

	def test_orders_are_listed_oldest_first_then_by_name(self):
		newest = self.make_order([(ITEM_A, 9, WH_A)], days_old=2)
		oldest = self.make_order([(ITEM_NS, 1, WH_A)], days_old=30)  # reserves nothing, still listed
		same_day_1 = self.make_order(days_old=10)
		same_day_2 = self.make_order(days_old=10)
		names = [row["sales_order"] for row in self.rows()]
		self.assertEqual(names, [oldest.name, same_day_1.name, same_day_2.name, newest.name])

	def test_status_column_shows_the_order_status(self):
		order = self.make_order()
		self.assertEqual(self.row_for(order)["status"], "To Deliver and Bill")
		skipping = self.make_order(skip_delivery_note=1)
		self.assertEqual(self.row_for(skipping)["status"], "To Bill")

	# ---- other filters and columns ---------------------------------------------------------------------------------

	def test_date_filters(self):
		old, recent = self.make_order(days_old=20), self.make_order(days_old=2)
		self.assertTrue(self.listed(old) and self.listed(recent))
		self.assertTrue(self.listed(old, from_date=add_days(nowdate(), -25)))
		self.assertFalse(self.listed(old, from_date=add_days(nowdate(), -10)))
		self.assertFalse(self.listed(recent, to_date=add_days(nowdate(), -5)))
		self.assertTrue(self.listed(old, to_date=add_days(nowdate(), -5)))

	def test_customer_order_id_and_company_filters(self):
		mine = self.make_order()
		other = self.make_order(customer=OTHER_CUSTOMER)
		self.assertTrue(self.listed(other, customer=OTHER_CUSTOMER))
		self.assertFalse(self.listed(mine, customer=OTHER_CUSTOMER))
		self.assertTrue(self.listed(mine, order_id=mine.order_id))
		self.assertFalse(self.listed(other, customer=None, order_id=mine.order_id))
		self.assertFalse(self.listed(mine, company="No Such Company"))

	def test_row_carries_the_order_figures(self):
		order = self.make_order([(ITEM_A, 2, WH_A)])
		row = self.row_for(order)
		self.assertEqual(row["order_id"], order.order_id)
		self.assertEqual(str(row["transaction_date"]), str(order.transaction_date))

	def test_columns_follow_the_plan(self):
		result = execute(self.filters())
		self.assertEqual(len(result), 2)  # columns and data, no help message
		columns = result[0]
		self.assertEqual(len(columns), 9)  # no Stage, Reserved Value or Grand Total
		self.assertEqual(
			[(c["fieldname"], c["fieldtype"]) for c in columns],
			[
				("sales_order", "Link"),
				("pick_list", "Data"),  # not a Link: see the report's JS formatter
				("order_id", "Data"),
				("transaction_date", "Date"),
				("customer", "Link"),
				("reserved_qty", "Float"),
				("warehouse", "Data"),
				("status", "Data"),
				("items", "Int"),  # last: the Show Items button
			],
		)
		by_name = {c["fieldname"]: c for c in columns}
		self.assertEqual(by_name["sales_order"]["options"], "Sales Order")
		self.assertEqual(by_name["customer"]["options"], "Customer")
		self.assertEqual(by_name["reserved_qty"]["label"], "Reserved Qty (stock UOM)")
		# the datatable right-aligns a text column whose first row is empty
		for fieldname in ("pick_list", "warehouse", "order_id", "status"):
			self.assertEqual(by_name[fieldname]["align"], "left", fieldname)
		self.assertNotIn("reserved_value", by_name)
		self.assertNotIn("grand_total", by_name)

	# ---- close_sales_orders ----------------------------------------------------------------------------------------

	def bin_reserved(self, item, warehouse):
		return flt(frappe.db.get_value("Bin", {"item_code": item, "warehouse": warehouse}, "reserved_qty"))

	def status_of(self, order):
		return frappe.db.get_value("Sales Order", order.name, "status")

	def test_eligible_orders_are_closed_and_their_stock_is_released(self):
		first, second = (
			self.make_order([(ITEM_A, 3, WH_A)]),
			self.make_order([(ITEM_A, 4, WH_A), (ITEM_B, 2, WH_B)]),
		)
		reserved_a, reserved_b = self.bin_reserved(ITEM_A, WH_A), self.bin_reserved(ITEM_B, WH_B)

		result = close_sales_orders([first.name, second.name])

		self.assertCountEqual(result["closed"], [first.name, second.name])
		self.assertEqual(
			result, {"closed": result["closed"], "skipped": [], "message": "2 Sales Orders closed."}
		)
		self.assertEqual((self.status_of(first), self.status_of(second)), ("Closed", "Closed"))
		self.assertEqual(self.bin_reserved(ITEM_A, WH_A), reserved_a - 7)
		self.assertEqual(self.bin_reserved(ITEM_B, WH_B), reserved_b - 2)
		self.assertEqual(get_reserved_qty(ITEM_A, WH_A), self.bin_reserved(ITEM_A, WH_A))

	def test_closed_orders_leave_the_report(self):
		closing, staying = self.make_order(), self.make_order()
		close_sales_orders([closing.name])
		self.assertFalse(self.listed(closing))
		self.assertTrue(self.listed(staying))

	def test_an_order_with_a_draft_pick_list_is_closed_and_the_draft_is_left_alone(self):
		plain, drafted = self.make_order([(ITEM_A, 3, WH_A)]), self.make_order([(ITEM_A, 4, WH_A)])
		pick_list = self.make_pick_list(drafted)
		set_modified(pick_list, days_ago=2)
		before = frappe.db.get_value("Pick List", pick_list.name, ["docstatus", "modified", "status"])
		reserved = self.bin_reserved(ITEM_A, WH_A)

		result = close_sales_orders([plain.name, drafted.name])

		self.assertCountEqual(result["closed"], [plain.name, drafted.name])
		# nothing about the draft is reported or asked of the user
		self.assertEqual(
			result, {"closed": result["closed"], "skipped": [], "message": "2 Sales Orders closed."}
		)
		self.assertEqual((self.status_of(plain), self.status_of(drafted)), ("Closed", "Closed"))
		self.assertEqual(self.bin_reserved(ITEM_A, WH_A), reserved - 7)
		self.assertFalse(self.listed(drafted))
		# the Pick List is not touched: still a draft, not even re-saved
		self.assertEqual(
			frappe.db.get_value("Pick List", pick_list.name, ["docstatus", "modified", "status"]), before
		)
		self.assertEqual(before[0], 0)

	def test_an_order_with_only_a_draft_is_closed_without_error(self):
		order = self.make_order()
		self.make_pick_list(order)
		self.assertEqual(
			close_sales_orders([order.name]),
			{"closed": [order.name], "skipped": [], "message": "1 Sales Order closed."},
		)

	def test_a_json_string_and_repeated_names_are_accepted(self):
		order = self.make_order()
		result = close_sales_orders(json.dumps([order.name, order.name]))
		self.assertEqual(result["closed"], [order.name])

	def test_names_are_matched_case_insensitively_and_answered_with_the_stored_name(self):
		plain, drafted = self.make_order(), self.make_order()
		self.make_pick_list(drafted)

		result = close_sales_orders([plain.name.lower(), drafted.name.lower(), drafted.name])

		self.assertEqual(result["closed"], [plain.name, drafted.name])
		self.assertEqual((self.status_of(plain), self.status_of(drafted)), ("Closed", "Closed"))

	def test_more_than_the_limit_is_refused_before_anything_is_closed(self):
		order = self.make_order()
		self.assertEqual(MAX_ORDERS_PER_CLOSE, 200)
		too_many = [order.name] + [f"ZZ-NO-SUCH-ORDER-{index}" for index in range(MAX_ORDERS_PER_CLOSE)]
		with self.assertRaisesRegex(frappe.ValidationError, "at most 200 Sales Orders at a time"):
			close_sales_orders(too_many)
		self.assertEqual(self.status_of(order), "To Deliver and Bill")
		# exactly the limit is fine: repeats do not count twice
		self.assertEqual(
			close_sales_orders([order.name] * (MAX_ORDERS_PER_CLOSE + 1))["closed"], [order.name]
		)

	def test_an_unknown_name_is_refused_and_nothing_is_closed(self):
		order = self.make_order()
		with self.assertRaises((frappe.DoesNotExistError, frappe.ValidationError)):
			close_sales_orders([order.name, "ZZ-NO-SUCH-ORDER"])
		self.assertEqual(self.status_of(order), "To Deliver and Bill")

	def test_already_closed_and_completed_orders_are_harmless(self):
		closed, completed, open_order = self.make_order(), self.make_order(), self.make_order()
		close_sales_orders([closed.name])
		frappe.db.set_value(
			"Sales Order", completed.name, {"status": "Completed", "per_delivered": 100, "per_billed": 100}
		)
		result = close_sales_orders([closed.name, completed.name, open_order.name])
		self.assertEqual(result["closed"], [open_order.name])
		self.assertEqual(
			result["skipped"],
			[(closed.name, "Already closed"), (completed.name, "Already delivered (partly or fully)")],
		)
		self.assertEqual(self.status_of(completed), "Completed")
		self.assertEqual(self.status_of(closed), "Closed")

	def make_orders_no_longer_eligible(self):
		"""One order per way it can stop matching the report after the report was loaded."""
		orders = {}
		orders["Not submitted"] = self.make_order(submit=False)
		cancelled = self.make_order()
		cancelled.cancel()
		orders["Cancelled"] = cancelled
		held = self.make_order()
		held.update_status("On Hold")
		orders["On Hold"] = held
		for field, reason in (
			("per_delivered", "Already delivered (partly or fully)"),
			("per_billed", "Already billed (partly or fully)"),
			("per_picked", "Already picked"),
		):
			order = self.make_order()
			frappe.db.set_value("Sales Order", order.name, field, 40)
			orders[reason] = order
		return orders

	def test_orders_no_longer_eligible_are_skipped_with_the_reason(self):
		orders = self.make_orders_no_longer_eligible()
		eligible = self.make_order()
		before = {reason: self.status_of(order) for reason, order in orders.items()}

		with patch("frappe.enqueue") as enqueue:  # 7 orders would be queued: test the in-request path
			with patch(f"{MODULE}.BACKGROUND_CLOSE_ABOVE", 10):
				result = close_sales_orders([*(order.name for order in orders.values()), eligible.name])
		enqueue.assert_not_called()

		self.assertEqual(result["closed"], [eligible.name])
		self.assertEqual(result["skipped"], [(order.name, reason) for reason, order in orders.items()])
		self.assertEqual({reason: self.status_of(order) for reason, order in orders.items()}, before)
		self.assertIn("Skipped:", result["message"])
		self.assertIn(f"{orders['Already picked'].name}: Already picked", result["message"])

	def test_the_job_skips_orders_no_longer_eligible_with_the_reason(self):
		orders = self.make_orders_no_longer_eligible()
		eligible = self.make_order()
		before = {reason: self.status_of(order) for reason, order in orders.items()}

		calls = self.run_job([*(order.name for order in orders.values()), eligible.name])

		self.assertEqual(self.status_of(eligible), "Closed")
		self.assertEqual({reason: self.status_of(order) for reason, order in orders.items()}, before)
		summary = calls["msgprint"].args[1]
		self.assertEqual(summary["indicator"], "orange")
		self.assertIn("1 Sales Order closed.", summary["message"])
		for reason, order in orders.items():
			self.assertIn(f"{order.name}: {reason}", summary["message"])

	def test_an_order_erpnext_leaves_open_is_not_counted_as_closed(self):
		order = self.make_order()
		with patch(f"{MODULE}.close_or_unclose_sales_orders"):  # ERPNext skips it silently
			result = close_sales_orders([order.name])
		self.assertEqual(result["closed"], [])
		self.assertEqual(result["skipped"], [(order.name, "ERPNext did not close it")])
		with patch(f"{MODULE}.close_or_unclose_sales_orders"):
			message = self.run_job([order.name])["msgprint"].args[1]["message"]
		self.assertIn("0 Sales Orders closed.", message)
		self.assertIn(f"{order.name}: ERPNext did not close it", message)

	def test_bad_input_is_refused(self):
		order = self.make_order()
		for bad in (
			None,
			"",
			"not json",
			"{}",
			order.name,
			5,
			[],
			"[]",
			[1],
			[order.name, None],
			[[order.name]],
			{"a": 1},
		):
			with self.subTest(bad), self.assertRaises(frappe.ValidationError):
				close_sales_orders(bad)
		self.assertEqual(self.status_of(order), "To Deliver and Bill")

	def test_a_user_cannot_close_an_order_outside_their_user_permissions(self):
		mine, other = self.make_order(), self.make_order(customer=OTHER_CUSTOMER)
		for doctype, value in (("Customer", OTHER_CUSTOMER), ("Territory", TERRITORY)):
			with self.subTest(doctype):
				user = self.make_user(
					f"zz-sor-closer-{doctype.lower()}@example.com", "Sales User", restrict_to=(doctype, value)
				)
				frappe.set_user(user)
				# the allowed order is in the same call: nothing may be closed when one is refused
				with self.assertRaises(frappe.PermissionError):
					close_sales_orders([other.name, mine.name])
				frappe.set_user("Administrator")
				self.assertEqual((self.status_of(mine), self.status_of(other)), ("To Deliver and Bill",) * 2)

	def test_a_user_can_close_the_orders_their_permissions_allow(self):
		other = self.make_order(customer=OTHER_CUSTOMER)
		user = self.make_user(
			"zz-sor-closer-ok@example.com", "Sales User", restrict_to=("Customer", OTHER_CUSTOMER)
		)
		frappe.set_user(user)
		self.assertEqual(close_sales_orders([other.name])["closed"], [other.name])

	def test_a_stock_user_cannot_close(self):
		order = self.make_order()
		user = self.make_user("zz-sor-closer-stock@example.com", "Stock User")
		frappe.set_user(user)
		with self.assertRaises(frappe.PermissionError):
			close_sales_orders([order.name])
		frappe.set_user("Administrator")
		self.assertEqual(self.status_of(order), "To Deliver and Bill")

	# ---- closing many orders: a background job above BACKGROUND_CLOSE_ABOVE ----------------------------------

	def make_orders(self, count, **fields):
		return [self.make_order(**fields) for _ in range(count)]

	def run_job(self, names, user="Administrator", as_user=None):
		"""Run the job function itself (the worker would do the same as `user`); returns the realtime calls."""
		frappe.set_user(as_user or user)
		try:
			with patch("frappe.publish_realtime") as publish:
				close_orders_in_background(names, user)
		finally:
			frappe.set_user("Administrator")
		return {call.args[0]: call for call in publish.call_args_list}

	def test_up_to_the_limit_is_closed_in_the_request(self):
		orders = self.make_orders(BACKGROUND_CLOSE_ABOVE)
		names = [order.name for order in orders]
		with patch("frappe.enqueue") as enqueue:
			result = close_sales_orders(names)
		enqueue.assert_not_called()
		self.assertCountEqual(result["closed"], names)
		self.assertTrue(all(self.status_of(order) == "Closed" for order in orders))

	def test_more_than_the_limit_is_queued_and_nothing_is_closed_in_the_request(self):
		self.assertEqual(BACKGROUND_CLOSE_ABOVE, 5)
		orders = self.make_orders(BACKGROUND_CLOSE_ABOVE + 1)
		names = [order.name for order in orders]
		with patch("frappe.enqueue") as enqueue:
			result = close_sales_orders(names)
		self.assertEqual(result, {"queued": 6})
		enqueue.assert_called_once_with(
			f"{MODULE}.close_orders_in_background",
			queue="default",  # a small batch: not the long queue
			timeout=300,
			names=names,
			user=frappe.session.user,
			enqueue_after_commit=True,
		)
		self.assertIs(frappe.get_attr(enqueue.call_args.args[0]), close_orders_in_background)
		self.assertTrue(all(self.status_of(order) != "Closed" for order in orders))

	def test_the_queue_follows_the_number_of_orders(self):
		self.assertEqual(LONG_QUEUE_ABOVE, 50)
		self.assertEqual(get_close_queue(BACKGROUND_CLOSE_ABOVE + 1), "default")
		self.assertEqual(get_close_queue(LONG_QUEUE_ABOVE), "default")
		self.assertEqual(get_close_queue(LONG_QUEUE_ABOVE + 1), "long")
		self.assertEqual(get_close_queue(MAX_ORDERS_PER_CLOSE), "long")

	def test_a_large_batch_is_queued_on_the_long_queue(self):
		orders = self.make_orders(BACKGROUND_CLOSE_ABOVE + 2)
		names = [order.name for order in orders]
		# lower the cut-off instead of making 51 orders: 7 orders are then a "large" batch
		with (
			patch(f"{MODULE}.LONG_QUEUE_ABOVE", BACKGROUND_CLOSE_ABOVE + 1),
			patch("frappe.enqueue") as enqueue,
		):
			result = close_sales_orders(names)
		self.assertEqual(result, {"queued": 7})
		self.assertEqual(enqueue.call_args.kwargs["queue"], "long")
		self.assertEqual(enqueue.call_args.kwargs["timeout"], 3600)  # an hour, not the queue's 25 minutes
		self.assertEqual(enqueue.call_args.kwargs["names"], names)
		self.assertTrue(all(self.status_of(order) != "Closed" for order in orders))

	def test_orders_with_a_draft_pick_list_count_towards_the_limit(self):
		orders = self.make_orders(BACKGROUND_CLOSE_ABOVE)
		drafted = self.make_order()
		self.make_pick_list(drafted)
		names = [order.name for order in orders]

		with patch("frappe.enqueue") as enqueue:  # five plain orders and one with a draft: six, so queued
			result = close_sales_orders([*names, drafted.name])
		self.assertEqual(result, {"queued": 6})
		self.assertEqual(enqueue.call_args.kwargs["names"], [*names, drafted.name])
		self.assertTrue(self.status_of(drafted) != "Closed")

		with patch("frappe.enqueue") as enqueue:  # four plain ones and the draft one: five, in the request
			result = close_sales_orders([*names[:4], drafted.name])
		enqueue.assert_not_called()
		self.assertCountEqual(result["closed"], [*names[:4], drafted.name])

	def test_the_job_closes_the_orders_and_tells_the_user_who_asked(self):
		orders = self.make_orders(3)
		names = [order.name for order in orders]
		other_user = self.make_user("zz-sor-job-sales@example.com", "Sales User")
		calls = self.run_job(names, user=other_user)

		self.assertTrue(all(self.status_of(order) == "Closed" for order in orders))
		message = calls["msgprint"]
		self.assertEqual(message.kwargs, {"user": other_user, "after_commit": True})
		self.assertIn("3 Sales Orders closed", message.args[1]["message"])
		self.assertEqual(message.args[1]["indicator"], "green")
		done = calls["so_reservation_close_done"]
		self.assertEqual(done.kwargs, {"user": other_user, "after_commit": True})
		self.assertEqual(done.args[1], {"closed": 3, "skipped": 0, "failed": 0})

	def test_the_job_runs_with_the_permissions_of_the_user_who_asked(self):
		order = self.make_order()
		user = self.make_user("zz-sor-job-nowrite@example.com", "Stock User")  # may read, not write
		calls = self.run_job([order.name], user=user)
		self.assertNotEqual(self.status_of(order), "Closed")
		self.assertIn(order.name, calls["msgprint"].args[1]["message"])
		self.assertEqual(calls["so_reservation_close_done"].args[1], {"closed": 0, "skipped": 1, "failed": 0})

	def test_the_job_closes_an_order_that_got_a_draft_pick_list_after_it_was_queued_and_leaves_the_draft(
		self,
	):
		queued, drafted = self.make_order(), self.make_order()
		pick_list = self.make_pick_list(drafted)  # made after the request had looked
		before = frappe.db.get_value("Pick List", pick_list.name, ["docstatus", "modified"])
		calls = self.run_job([queued.name, drafted.name])
		self.assertEqual((self.status_of(queued), self.status_of(drafted)), ("Closed", "Closed"))
		self.assertEqual(frappe.db.get_value("Pick List", pick_list.name, ["docstatus", "modified"]), before)
		message = calls["msgprint"].args[1]
		self.assertIn("2 Sales Orders closed", message["message"])
		self.assertNotIn("Pick List", message["message"])  # the summary says nothing about the draft
		self.assertNotIn(pick_list.name, message["message"])
		self.assertEqual(message["indicator"], "green")
		self.assertEqual(calls["so_reservation_close_done"].args[1], {"closed": 2, "skipped": 0, "failed": 0})

	def test_the_job_summary_escapes_and_uses_the_singular_and_the_plural(self):
		self.assertEqual(
			get_summary_html(["SO-1"], [("<b>SO</b>", "<i>why</i>")], [("A&B", "<u>x</u>")]),
			"1 Sales Order closed.<br><br>Skipped:<ul><li>&lt;b&gt;SO&lt;/b&gt;: &lt;i&gt;why&lt;/i&gt;</li></ul>"
			"<br><br>Failed (see the Error Log):<ul><li>A&amp;B: &lt;u&gt;x&lt;/u&gt;</li></ul>",
		)
		self.assertEqual(get_summary_html(["SO-1", "SO-2"], [], []), "2 Sales Orders closed.")

	def test_the_job_refuses_an_order_the_user_lost_permission_to(self):
		mine, other = self.make_order(), self.make_order(customer=OTHER_CUSTOMER)
		user = self.make_user(
			"zz-sor-job-restricted@example.com", "Sales User", restrict_to=("Customer", OTHER_CUSTOMER)
		)
		calls = self.run_job([mine.name, other.name], user=user)
		self.assertNotEqual(self.status_of(mine), "Closed")
		self.assertEqual(self.status_of(other), "Closed")
		self.assertIn(mine.name, calls["msgprint"].args[1]["message"])
		self.assertEqual(calls["so_reservation_close_done"].args[1], {"closed": 1, "skipped": 1, "failed": 0})

	def test_the_job_uses_the_given_user_even_if_the_worker_session_is_someone_else(self):
		# a retried execute_job does not pass `user` on, so the session may be Administrator when the job starts
		mine, other = self.make_order(), self.make_order(customer=OTHER_CUSTOMER)
		user = self.make_user(
			"zz-sor-job-retry@example.com", "Sales User", restrict_to=("Customer", OTHER_CUSTOMER)
		)
		self.assertEqual(frappe.session.user, "Administrator")
		with patch("frappe.publish_realtime"):
			close_orders_in_background([mine.name, other.name], user)
		self.assertEqual(frappe.session.user, user)
		self.assertNotEqual(self.status_of(mine), "Closed")  # Administrator could have closed it
		self.assertEqual(self.status_of(other), "Closed")

	def test_a_failure_outside_the_per_order_handling_is_sent_to_the_user_and_raised(self):
		order = self.make_order()
		user = self.make_user("zz-sor-job-failed@example.com", "Sales User")
		with (
			patch(f"{MODULE}.get_summary_html", side_effect=RuntimeError("boom <b>x</b> & more")),
			patch("frappe.publish_realtime") as publish,
			self.assertRaisesRegex(RuntimeError, "boom"),
		):
			close_orders_in_background([order.name], user)

		# one red message, sent at once (a message held back until commit would be dropped by the rollback)
		sent = {call.args[0]: call for call in publish.call_args_list}
		self.assertNotIn("so_reservation_close_done", sent)  # (the order's own doc_update messages are noise)
		message = sent["msgprint"].args[1]
		self.assertEqual(message["indicator"], "red")
		self.assertEqual(sent["msgprint"].kwargs, {"user": user})
		self.assertEqual(
			message["message"],
			"Closing Sales Orders hit an error: boom x &amp; more. Orders already saved stay closed and anything "
			"after the last save was undone. If no summary message follows, run it again. Orders already "
			"closed are skipped.",
		)

	def run_job_failing_in_the_second_batch(self, orders, user="Administrator"):
		"""Run the job with batches of two, failing as the second batch starts; returns the realtime calls.

		The failure is outside the per-order handling. The rollback that execute_job makes after an exception
		is done by hand: it goes back to the last commit, so it would also undo a first batch that was not saved.
		"""
		real = get_reason_not_to_close
		second_batch_first = orders[2].name

		def reason_or_fail(name):
			if name == second_batch_first:
				frappe.throw("timeout <b>x</b>")  # as the job being killed
			return real(name)

		frappe.db.savepoint(COMMIT_POINT)  # the saved state before the job starts
		frappe.set_user(user)
		try:
			with (
				patch(f"{MODULE}.CLOSE_BATCH_SIZE", 2),
				patch(f"{MODULE}.get_reason_not_to_close", reason_or_fail),
				patch("frappe.publish_realtime") as publish,
				self.assertRaises(frappe.ValidationError),
			):
				close_orders_in_background([order.name for order in orders], user)
		finally:
			frappe.set_user("Administrator")
		frappe.db.rollback(save_point=COMMIT_POINT)
		return {call.args[0]: call for call in publish.call_args_list}

	def test_a_failure_in_the_second_batch_keeps_the_first_batch_closed(self):
		orders = self.make_orders(4)
		user = self.make_user("zz-sor-job-batches@example.com", "Sales User")
		calls = self.run_job_failing_in_the_second_batch(orders, user)

		self.assertEqual([self.status_of(order) for order in orders[:2]], ["Closed", "Closed"])
		self.assertEqual([self.status_of(order) for order in orders[2:]], ["To Deliver and Bill"] * 2)
		# the user is told as before: one red message, sent at once, and no summary
		self.assertNotIn("so_reservation_close_done", calls)
		message = calls["msgprint"].args[1]
		self.assertEqual(message["indicator"], "red")
		self.assertEqual(calls["msgprint"].kwargs, {"user": user})
		self.assertIn("hit an error: timeout x", message["message"])
		self.assertIn("Orders already saved stay closed", message["message"])

	def test_a_rerun_after_a_failed_batch_skips_the_orders_already_closed(self):
		orders = self.make_orders(4)
		self.run_job_failing_in_the_second_batch(orders)

		calls = self.run_job([order.name for order in orders])

		self.assertTrue(all(self.status_of(order) == "Closed" for order in orders))
		self.assertEqual(calls["so_reservation_close_done"].args[1], {"closed": 2, "skipped": 2, "failed": 0})
		message = calls["msgprint"].args[1]
		self.assertEqual(message["indicator"], "orange")  # skipped, not failed
		self.assertIn("2 Sales Orders closed.", message["message"])
		for order in orders[:2]:
			self.assertIn(f"{order.name}: Already closed", message["message"])

	def test_the_job_saves_after_every_batch_and_the_request_does_not_save_on_its_own(self):
		self.assertEqual(CLOSE_BATCH_SIZE, 100)  # two batches at the most: MAX_ORDERS_PER_CLOSE is 200
		orders = self.make_orders(5)
		names = [order.name for order in orders]

		with patch(f"{MODULE}.CLOSE_BATCH_SIZE", 2):
			self.run_job(names)
		self.assertEqual(self.commit.call_count, 3)  # 2 + 2 + 1

		self.commit.reset_mock()
		self.run_job(names)  # nothing left to close: one batch of five, still saved
		self.assertEqual(self.commit.call_count, 1)

		self.commit.reset_mock()
		close_sales_orders([self.make_order().name])  # in the request: the request's own commit saves it
		self.commit.assert_not_called()

	def test_the_job_skips_orders_that_are_gone_or_already_closed(self):
		closed, open_order = self.make_order(), self.make_order()
		close_or_unclose_sales_orders(json.dumps([closed.name]), "Closed")
		calls = self.run_job(["ZZ-NO-SUCH-ORDER", closed.name, open_order.name])
		self.assertEqual(self.status_of(open_order), "Closed")
		self.assertEqual(calls["so_reservation_close_done"].args[1], {"closed": 1, "skipped": 2, "failed": 0})

	def test_one_failing_order_does_not_undo_or_stop_the_others(self):
		first, failing, last = self.make_orders(3)
		real = close_or_unclose_sales_orders

		def close_unless_failing(names, status):
			if failing.name in names:
				# half-done work that must not survive: the order is marked closed, then something breaks
				frappe.db.set_value("Sales Order", failing.name, "status", "Closed")
				frappe.throw("<script>alert(1)</script> broke: a & b > c")
			return real(names, status)

		# Error Log is a MyISAM table (error_log.json "engine"), so a real row would survive the test's rollback
		with (
			patch(f"{MODULE}.close_or_unclose_sales_orders", close_unless_failing),
			patch("frappe.log_error") as log_error,
		):
			calls = self.run_job([first.name, failing.name, last.name])

		self.assertEqual((self.status_of(first), self.status_of(last)), ("Closed", "Closed"))
		self.assertEqual(self.status_of(failing), "To Deliver and Bill")  # its own half-done write was undone
		self.assertEqual(calls["so_reservation_close_done"].args[1], {"closed": 2, "skipped": 0, "failed": 1})
		message = calls["msgprint"].args[1]
		self.assertEqual(message["indicator"], "red")
		self.assertIn(failing.name, message["message"])
		self.assertNotIn("<script>", message["message"])  # tags are dropped, the rest is escaped
		self.assertIn("broke: a &amp; b &gt; c", message["message"])
		log_error.assert_called_once()
		self.assertIn(failing.name, log_error.call_args.kwargs["title"])

	def test_the_summary_escapes_names_and_reasons(self):
		calls = self.run_job(["<img src=x onerror=alert(1)>"])
		text = calls["msgprint"].args[1]["message"]
		self.assertNotIn("<img", text)
		self.assertIn("&lt;img", text)

	def test_close_orders_in_background_is_not_a_web_method(self):
		self.assertNotIn(close_orders_in_background, frappe.whitelisted)

	def test_close_sales_orders_is_a_post_only_whitelisted_method(self):
		self.assertIn(close_sales_orders, frappe.whitelisted)
		# list(): v16 stores the methods as a tuple
		self.assertEqual(list(frappe.allowed_http_methods_for_whitelisted_func[close_sales_orders]), ["POST"])

	# ---- Show Items: the lines behind an order's reserved qty ----------------------------------------------------

	def lines_of(self, order):
		return get_order_items(order.name)["items"]

	def reserving_lines(self, order):
		return [(line["item_code"], line["warehouse"], line["reserved_qty"]) for line in self.lines_of(order)]

	def test_show_items_adds_up_to_the_report_for_every_kind_of_line(self):
		drop_shipped = {
			"item_code": ITEM_B,
			"qty": 4,
			"warehouse": WH_A,
			"delivered_by_supplier": 1,
			"supplier": SUPPLIER,
		}
		box = {"item_code": ITEM_BOX, "qty": 2, "uom": "Box", "conversion_factor": 12, "warehouse": WH_A}
		scenarios = {
			"normal": [(ITEM_A, 7, WH_A)],
			"two warehouses": [(ITEM_A, 3, WH_A), (ITEM_B, 5, WH_B)],
			"bundle": [(BUNDLE, 3, WH_A)],
			"bundle and a plain line": [(BUNDLE_AB, 2, WH_A), (ITEM_B, 1, WH_B)],
			"drop-ship": [(ITEM_A, 2, WH_A), drop_shipped],
			"non-stock": [(ITEM_NS, 3, WH_A), (ITEM_A, 1, WH_A)],
			"bigger uom": [box],
		}
		for name, items in scenarios.items():
			with self.subTest(name):
				order = self.make_order(items)
				result = get_order_items(order.name)
				reported = self.row_for(order)["reserved_qty"]
				self.assertEqual(sum(line["reserved_qty"] for line in result["items"]), reported)
				self.assertEqual(result["total_reserved"], reported)

		order = self.make_order([(ITEM_NS, 3, WH_A), (ITEM_A, 2, WH_A)])
		frappe.db.set_value("Sales Order Item", order.items[1].name, "warehouse", None)
		self.assertEqual(sum(line["reserved_qty"] for line in self.lines_of(order)), 0)
		self.assertEqual(self.row_for(order)["reserved_qty"], 0)

		order = self.make_order([(BUNDLE, 3, WH_A)])
		frappe.db.set_value(
			"Sales Order Item", order.items[0].name, {"delivered_by_supplier": 1, "supplier": SUPPLIER}
		)
		self.assertEqual(sum(line["reserved_qty"] for line in self.lines_of(order)), 0)
		self.assertEqual(self.row_for(order)["reserved_qty"], 0)

	def test_show_items_lists_each_line_with_its_figures_and_reason(self):
		frappe.db.set_value("Item", ITEM_B, "item_group", "Raw Material")
		order = self.make_order(
			[
				(ITEM_A, 7, WH_A),
				(ITEM_NS, 3, WH_A),
				{
					"item_code": ITEM_B,
					"qty": 4,
					"warehouse": WH_B,
					"delivered_by_supplier": 1,
					"supplier": SUPPLIER,
				},
				(ITEM_A, 2, WH_A),
			]
		)
		frappe.db.set_value("Sales Order Item", order.items[3].name, "warehouse", None)
		result = get_order_items(order.name)
		self.assertEqual(result["sales_order"], order.name)
		self.assertEqual(
			[
				(l["item_code"], l["item_name"], l["item_group"], l["warehouse"], l["reserved_qty"])
				for l in result["items"]
			],
			[
				(ITEM_A, ITEM_A, "All Item Groups", WH_A, 7),
				(ITEM_NS, ITEM_NS, "All Item Groups", WH_A, 0),
				(ITEM_B, ITEM_B, "Raw Material", WH_B, 0),
				(ITEM_A, ITEM_A, "All Item Groups", None, 0),
			],
		)
		self.assertEqual(
			[(l["stock_uom"], l["note"]) for l in result["items"]],
			[("Nos", None), ("Nos", "Not a stock item"), ("Nos", "Drop-shipped"), ("Nos", "No warehouse")],
		)
		self.assertEqual(
			set(result["items"][0]),
			{"item_code", "item_name", "item_group", "warehouse", "reserved_qty", "stock_uom", "note"},
		)
		self.assertEqual(result["total_reserved"], 7)

	def test_show_items_lists_a_bundle_line_followed_by_its_stock_components(self):
		frappe.db.set_value("Item", ITEM_B, "item_group", "Raw Material")
		order = self.make_order([(ITEM_A, 1, WH_A), (BUNDLE_AB, 2, WH_A), (ITEM_NS, 1, WH_A)])
		packed = frappe.db.get_value("Packed Item", {"parent": order.name, "item_code": ITEM_B})
		frappe.db.set_value("Packed Item", packed, "warehouse", WH_B)
		lines = self.lines_of(order)
		self.assertEqual(
			[(l["item_code"], l["item_group"], l["warehouse"], l["reserved_qty"], l["note"]) for l in lines],
			[
				(ITEM_A, "All Item Groups", WH_A, 1, None),
				(BUNDLE_AB, lines[1]["item_group"], WH_A, 0, "Product bundle"),
				(ITEM_A, "All Item Groups", WH_A, 2, f"In bundle {BUNDLE_AB}"),
				(ITEM_B, "Raw Material", WH_B, 2, f"In bundle {BUNDLE_AB}"),
				(ITEM_NS, "All Item Groups", WH_A, 0, "Not a stock item"),
			],
		)

		# only the stock components are listed; a drop-shipped bundle reserves nothing
		order = self.make_order([(BUNDLE, 3, WH_A)])
		self.assertEqual(
			[(l["item_code"], l["reserved_qty"], l["note"]) for l in self.lines_of(order)],
			[(BUNDLE, 0, "Product bundle"), (ITEM_A, 6, f"In bundle {BUNDLE}")],
		)
		frappe.db.set_value(
			"Sales Order Item", order.items[0].name, {"delivered_by_supplier": 1, "supplier": SUPPLIER}
		)
		self.assertEqual(
			[(l["item_code"], l["reserved_qty"], l["note"]) for l in self.lines_of(order)],
			[(BUNDLE, 0, "Product bundle"), (ITEM_A, 0, "Drop-shipped")],
		)
		# a component without a warehouse says so
		frappe.db.set_value("Sales Order Item", order.items[0].name, "delivered_by_supplier", 0)
		frappe.db.set_value("Packed Item", {"parent": order.name, "item_code": ITEM_A}, "warehouse", None)
		self.assertEqual(
			[(l["item_code"], l["reserved_qty"], l["note"]) for l in self.lines_of(order)],
			[(BUNDLE, 0, "Product bundle"), (ITEM_A, 0, "No warehouse")],
		)

	def test_show_items_shows_the_quantity_in_the_stock_uom(self):
		order = self.make_order(
			[{"item_code": ITEM_BOX, "qty": 2, "uom": "Box", "conversion_factor": 12, "warehouse": WH_A}]
		)
		line = self.lines_of(order)[0]
		self.assertEqual((line["reserved_qty"], line["stock_uom"]), (24, "Nos"))

	def test_show_items_answers_with_the_stored_name_of_the_order(self):
		order = self.make_order()
		result = get_order_items(order.name.lower())
		self.assertEqual(result["sales_order"], order.name)
		self.assertEqual(len(result["items"]), 1)

	def test_show_items_refuses_an_unknown_name_and_bad_input(self):
		with self.assertRaises(frappe.DoesNotExistError):
			get_order_items("ZZ-NO-SUCH-ORDER")
		for bad in (None, "", 5, ["SAL-ORD-1"], {"a": 1}, True):
			with self.subTest(bad), self.assertRaises(frappe.ValidationError):
				get_order_items(bad)

	def test_show_items_checks_read_permission_per_order(self):
		mine, other = self.make_order(), self.make_order(customer=OTHER_CUSTOMER)
		for doctype, value in (("Customer", OTHER_CUSTOMER), ("Territory", TERRITORY)):
			with self.subTest(doctype):
				user = self.make_user(
					f"zz-sor-items-{doctype.lower()}@example.com", "Sales User", restrict_to=(doctype, value)
				)
				frappe.set_user(user)
				with self.assertRaises(frappe.PermissionError):
					get_order_items(mine.name)
				self.assertEqual(get_order_items(other.name)["sales_order"], other.name)
				frappe.set_user("Administrator")

	def test_show_items_is_open_to_those_who_can_read_the_order_and_not_to_others(self):
		order = self.make_order()
		for role in ("Sales User", "Sales Manager", "Stock User"):
			with self.subTest(role):
				frappe.set_user(
					self.make_user(f"zz-sor-items-{role.lower().replace(' ', '-')}@example.com", role)
				)
				self.assertEqual(get_order_items(order.name)["sales_order"], order.name)
				frappe.set_user("Administrator")
		frappe.set_user(self.make_user("zz-sor-items-nobody@example.com", make_role(NO_ACCESS_ROLE)))
		with self.assertRaises(frappe.PermissionError):
			get_order_items(order.name)

	def test_show_items_is_a_read_only_whitelisted_method(self):
		self.assertIn(get_order_items, frappe.whitelisted)
		self.assertIn("GET", frappe.allowed_http_methods_for_whitelisted_func[get_order_items])
		order = self.make_order([(BUNDLE_AB, 1, WH_A)])
		before = frappe.db.get_value("Sales Order", order.name, "modified")
		with record_queries() as queries:
			get_order_items(order.name)
		self.assertFalse(
			[q for q in queries if q.lstrip().lower().startswith(("insert", "update", "delete"))]
		)
		self.assertEqual(frappe.db.get_value("Sales Order", order.name, "modified"), before)

	def test_show_items_query_count_does_not_grow_with_the_number_of_lines(self):
		def query_count(order):
			with record_queries() as queries:
				get_order_items(order.name)
			return len(queries)

		small = self.make_order([(ITEM_A, 1, WH_A)])
		big = self.make_order(
			[
				(ITEM_A, 1, WH_A),
				(ITEM_B, 2, WH_B),
				(BUNDLE_AB, 1, WH_A),
				(BUNDLE, 1, WH_B),
				(ITEM_NS, 1, WH_A),
			]
		)
		query_count(small)  # warm the caches
		self.assertEqual(query_count(small), query_count(big))

	# ---- 10.6 permissions ------------------------------------------------------------------------------------------

	def test_sales_and_stock_roles_can_run_the_report_with_a_draft_pick_list_present(self):
		order = self.make_order()
		pick_list = self.make_pick_list(order)
		roles = ("Sales User", "Sales Manager", "Stock User")
		users = {
			role: self.make_user(f"zz-sor-{role.lower().replace(' ', '-')}@example.com", role)
			for role in roles
		}
		for role, user in users.items():
			with self.subTest(role):
				result = self.run_as(user)
				rows = [row for row in result["result"] if isinstance(row, dict)]
				self.assertEqual([row["pick_list"] for row in rows], [pick_list.name])
				self.assertTrue(all(isinstance(row, dict) for row in result["result"]))  # no total row
				frappe.set_user("Administrator")

	def test_a_user_without_the_report_roles_is_refused(self):
		self.make_order()
		user = self.make_user("zz-sor-maintenance@example.com", "Maintenance User")
		self.assertTrue(
			frappe.has_permission("Sales Order", "report", user=user)
		)  # only the report's roles stop it
		with self.assertRaises(frappe.PermissionError):
			self.run_as(user)

	def test_a_restricted_user_sees_only_the_orders_the_permissions_allow(self):
		"""A Customer permission is also applied by the report framework, a Territory one only by get_list."""
		mine, other = self.make_order(), self.make_order(customer=OTHER_CUSTOMER)
		for doctype, value in (("Customer", OTHER_CUSTOMER), ("Territory", TERRITORY)):
			with self.subTest(doctype):
				user = self.make_user(
					f"zz-sor-restricted-{doctype.lower()}@example.com",
					"Sales User",
					restrict_to=(doctype, value),
				)
				result = self.run_as(user, customer=None)
				rows = [row for row in result["result"] if isinstance(row, dict)]
				names = {row["sales_order"] for row in rows}
				self.assertIn(other.name, names)
				self.assertNotIn(mine.name, names)
				self.assertEqual({row["customer"] for row in rows}, {OTHER_CUSTOMER})
				frappe.set_user("Administrator")

	# ---- 10.7 performance ------------------------------------------------------------------------------------------

	def test_query_count_does_not_grow_with_the_number_of_rows(self):
		def make_orders(count):
			for position in range(count):
				order = self.make_order([(ITEM_A, 1, WH_A), (BUNDLE_AB, 1, WH_B)])
				if position % 2:
					self.make_pick_list(order)

		def query_count():
			with record_queries() as queries:
				rows = self.rows()
			return len(queries), len(rows)

		make_orders(2)
		query_count()  # warm the caches
		few_queries, few_rows = query_count()
		make_orders(6)
		many_queries, many_rows = query_count()

		self.assertEqual((few_rows, many_rows), (2, 8))
		self.assertEqual(many_queries, few_queries)

	def test_about_1100_stuck_orders_load_in_under_three_seconds(self):
		order = self.make_order([(ITEM_A, 2, WH_A), (ITEM_B, 3, WH_B)])
		bundle_order = self.make_order([(BUNDLE_AB, 1, WH_A)])
		draft = self.make_pick_list(order)
		orders = [order.name]
		for index in range(1099):
			template = bundle_order if index % 10 == 0 else order
			orders.append(clone_submitted_order(template, f"ZZ-SOR-PERF-{index:05d}"))
		for index, name in enumerate(orders[1::5]):  # a draft Pick List on every fifth order
			clone_draft_pick_list(draft, f"ZZ-SOR-PERF-PL-{index:05d}", name)

		started = time.monotonic()
		rows = self.rows()
		elapsed = time.monotonic() - started

		self.assertEqual(len(rows), 1101)  # the two templates and 1,099 clones
		self.assertEqual(sum(bool(row["pick_list"]) for row in rows), 1 + 220)
		self.assertLess(elapsed, 3, f"{elapsed:.2f}s")

	# ---- 10.10 deployment ---------------------------------------------------------------------------------------------

	def test_report_ships_with_the_app(self):
		report = frappe.get_doc("Report", REPORT)
		self.assertEqual(
			(report.report_type, report.ref_doctype, report.module, report.is_standard, report.add_total_row),
			("Script Report", "Sales Order", "Apnaklub Mobile App", "Yes", 0),
		)
		self.assertEqual(
			{row.role for row in report.roles},
			{"Sales Manager", "Sales User", "Stock User", "System Manager"},
		)


def forget_cached_settings():
	frappe.db.value_cache.pop("Apnaklub Settings", None)
	frappe.local.document_cache = {}


def clone_submitted_order(template, name):
	"""A submitted copy of `template`, written straight to the tables (fast).

	Only the tables the report reads are copied: the order, its items and its packed items.
	"""
	data = copy.deepcopy(template.as_dict())
	data.update(name=name, order_id=name, docstatus=1)
	item_names = {row.name: frappe.generate_hash(length=10) for row in data["items"]}
	for row in data["items"]:
		row.update(name=item_names[row.name], parent=name)
	for row in data["packed_items"]:
		row.update(
			name=frappe.generate_hash(length=10),
			parent=name,
			parent_detail_docname=item_names[row.parent_detail_docname],
		)
	insert_rows(data, ("items", "packed_items"))
	return name


def clone_draft_pick_list(template, name, sales_order):
	data = copy.deepcopy(template.as_dict())
	data.update(name=name, docstatus=0)
	for row in data["locations"]:
		row.update(name=frappe.generate_hash(length=10), parent=name, sales_order=sales_order)
	insert_rows(data, ("locations",))


def insert_rows(data, tables):
	keep = {key: value for key, value in data.items() if not isinstance(value, list)}  # drops every table
	doc = frappe.get_doc({**keep, **{table: data[table] for table in tables}})
	doc.db_insert()
	for child in doc.get_all_children():
		child.db_insert()


def make_and_submit(doc):
	doc.insert()
	doc.submit()
	return doc


def set_modified(doc, days_ago):
	frappe.db.set_value(
		doc.doctype, doc.name, "modified", now_datetime() - timedelta(days=days_ago), update_modified=False
	)


def make_role(name):
	if not frappe.db.exists("Role", name):
		frappe.get_doc({"doctype": "Role", "role_name": name, "desk_access": 1}).insert()
	return name


def make_customer(name, territory="All Territories"):
	if not frappe.db.exists("Customer", name):
		frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": name,
				"customer_group": "Commercial",
				"territory": territory,
				"customer_identification_number": name,  # mandatory custom field
			}
		).insert()


def make_supplier():
	if not frappe.db.exists("Supplier", SUPPLIER):
		frappe.get_doc(
			{"doctype": "Supplier", "supplier_name": SUPPLIER, "supplier_group": make_supplier_group()}
		).insert()


def make_item(code, is_stock_item=1, uoms=None):
	if frappe.db.exists("Item", code):
		return
	frappe.get_doc(
		{
			"doctype": "Item",
			"item_code": code,
			"item_name": code,
			"item_group": "All Item Groups",
			"stock_uom": "Nos",
			"gst_hsn_code": "21069099",  # India Compliance requires one
			"is_stock_item": is_stock_item,
			"uoms": [{"uom": "Nos", "conversion_factor": 1}, *(uoms or [])] if uoms else [],
		}
	).insert()


def make_bundle(code, components):
	make_item(code, is_stock_item=0)
	frappe.get_doc(
		{
			"doctype": "Product Bundle",
			"new_item_code": code,
			"items": [{"item_code": item, "qty": qty} for item, qty in components],
		}
	).insert()

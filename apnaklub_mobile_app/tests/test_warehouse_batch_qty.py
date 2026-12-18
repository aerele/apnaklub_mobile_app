# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""get_batch_qty on v16: a batch and its qty live on the Serial and Batch Bundle, not on the stock ledger entry."""

import frappe
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from apnaklub_mobile_app.api.warehouse import get_batch_qty

COMPANY = "Apnaklub Test"
STORES, FINISHED = "Stores - AT", "Finished Goods - AT"
ITEM = "_WBQ Batch Item"
BATCH_A, BATCH_B, EXPIRED_BATCH = "_WBQ-A", "_WBQ-B", "_WBQ-EXPIRED"


class TestWarehouseBatchQty(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		frappe.get_doc(
			doctype="Item",
			item_code=ITEM,
			item_name=ITEM,
			item_group="All Item Groups",
			stock_uom="Nos",
			is_stock_item=1,
			has_batch_no=1,
			has_expiry_date=1,
			shelf_life_in_days=30,
			gst_hsn_code=frappe.db.get_value("Item", {"gst_hsn_code": ("is", "set")}, "gst_hsn_code"),
		).insert()
		for batch_no, expiry_date in (
			(BATCH_A, add_days(nowdate(), 30)),
			(BATCH_B, add_days(nowdate(), 30)),
			(EXPIRED_BATCH, add_days(nowdate(), 1)),
		):
			frappe.get_doc(doctype="Batch", batch_id=batch_no, item=ITEM, expiry_date=expiry_date).insert()

		cls.stock_entry(BATCH_A, 30, to_warehouse=STORES)
		cls.stock_entry(BATCH_A, 8, from_warehouse=STORES, to_warehouse=FINISHED)
		cls.stock_entry(BATCH_B, 10, to_warehouse=STORES)
		cls.stock_entry(EXPIRED_BATCH, 5, to_warehouse=STORES)
		# expires after its receipt: the stock stays, the batch is no longer offered
		frappe.db.set_value("Batch", EXPIRED_BATCH, "expiry_date", add_days(nowdate(), -1))

	@staticmethod
	def stock_entry(batch_no, qty, from_warehouse=None, to_warehouse=None):
		return make_stock_entry(
			item_code=ITEM,
			qty=qty,
			company=COMPANY,
			from_warehouse=from_warehouse,
			to_warehouse=to_warehouse,
			rate=100,
			batch_no=batch_no,
		)

	@staticmethod
	def batch_qty(**filters):
		return sorted(
			(row.name, row.warehouse, row.batch_qty) for row in get_batch_qty(item_code=ITEM, **filters)
		)

	def test_the_ledger_keeps_the_batch_only_on_the_bundle(self):
		# the reason get_batch_qty reads the bundle: on v16 the entry's own batch_no is empty
		batch_no, bundle = frappe.db.get_value(
			"Stock Ledger Entry",
			{"item_code": ITEM, "is_cancelled": 0},
			["batch_no", "serial_and_batch_bundle"],
		)
		self.assertFalse(batch_no)
		self.assertTrue(bundle)

	def test_qty_of_each_batch_in_a_warehouse(self):
		self.assertEqual(self.batch_qty(warehouse=STORES), [(BATCH_A, STORES, 22), (BATCH_B, STORES, 10)])

	def test_qty_of_each_batch_in_every_warehouse(self):
		self.assertEqual(
			self.batch_qty(), [(BATCH_A, FINISHED, 8), (BATCH_A, STORES, 22), (BATCH_B, STORES, 10)]
		)

	def test_a_parent_warehouse_covers_its_children(self):
		parent_warehouse = frappe.db.get_value("Warehouse", STORES, "parent_warehouse")
		self.assertEqual(
			self.batch_qty(parent_warehouse=parent_warehouse),
			[(BATCH_A, FINISHED, 8), (BATCH_A, STORES, 22), (BATCH_B, STORES, 10)],
		)

	def test_a_batch_fully_moved_out_is_not_listed(self):
		frappe.db.savepoint("move_out")
		try:
			self.stock_entry(BATCH_B, 10, from_warehouse=STORES, to_warehouse=FINISHED)
			self.assertEqual(self.batch_qty(warehouse=STORES), [(BATCH_A, STORES, 22)])
		finally:
			# the other tests read the stock as set up
			frappe.db.rollback(save_point="move_out")

	def test_a_batch_expiring_today_is_still_listed(self):
		# a batch can be used on its last day, as core's batch picking allows
		frappe.db.savepoint("expiry")
		try:
			frappe.db.set_value("Batch", BATCH_B, "expiry_date", nowdate())
			self.assertIn((BATCH_B, STORES, 10), self.batch_qty(warehouse=STORES))
		finally:
			frappe.db.rollback(save_point="expiry")

	def test_expiry_follows_the_site_date_not_the_database_date(self):
		# between midnight and 05:30 IST the site (IST) is a day ahead of a database server on UTC;
		# freezing the time moves the site date only, as that gap does
		frappe.db.savepoint("expiry")
		try:
			frappe.db.set_value("Batch", BATCH_B, "expiry_date", nowdate())
			with self.freeze_time(add_days(nowdate(), 1)):
				self.assertNotIn(BATCH_B, {row[0] for row in self.batch_qty(warehouse=STORES)})
		finally:
			frappe.db.rollback(save_point="expiry")

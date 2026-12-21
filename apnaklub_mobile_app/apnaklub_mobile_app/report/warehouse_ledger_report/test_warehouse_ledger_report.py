# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Warehouse Ledger Report on v16: a batch and its qty live on the Serial and Batch Bundle, not on the ledger entry."""

import frappe
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from apnaklub_mobile_app.apnaklub_mobile_app.report.warehouse_ledger_report.warehouse_ledger_report import (
	execute,
)
from apnaklub_mobile_app.tests.fiscal_year_utils import ensure_fiscal_year, forget_fiscal_years
from apnaklub_mobile_app.tests.test_bin_recalculate import make_user

COMPANY = "Apnaklub Test"
STORES, FINISHED = "Stores - AT", "Finished Goods - AT"
ITEM = "_WLR Batch Item"
PLAIN_ITEM = "_WLR Plain Item"
BATCH_A, BATCH_B = "_WLR-A", "_WLR-B"
STORES_ONLY_USER = "zz-wlr-stores-only@example.com"
TWO_WAREHOUSES_USER = "zz-wlr-two-warehouses@example.com"

RECEIPT_DATE = add_days(nowdate(), -10)
TRANSFER_DATE = add_days(nowdate(), -6)
# one bundle holding both batches
MIXED_RECEIPT_DATE = add_days(nowdate(), -3)
B_ISSUE_DATE = add_days(nowdate(), -2)
# after the transfer and before the mixed receipt, so the opening of a batch is not its whole history
FROM_DATE = add_days(nowdate(), -4)
HISTORY_FROM_DATE = add_days(RECEIPT_DATE, -1)


class TestWarehouseLedgerReportBatch(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		# registered first, so it runs after the class rollback
		cls.addClassCleanup(forget_fiscal_years)
		super().setUpClass()
		frappe.set_user("Administrator")
		for posting_date in (HISTORY_FROM_DATE, RECEIPT_DATE, TRANSFER_DATE, MIXED_RECEIPT_DATE):
			ensure_fiscal_year(posting_date)
		frappe.get_doc(
			doctype="Item",
			item_code=ITEM,
			item_name=ITEM,
			item_group="All Item Groups",
			stock_uom="Nos",
			is_stock_item=1,
			has_batch_no=1,
			gst_hsn_code=frappe.db.get_value("Item", {"gst_hsn_code": ("is", "set")}, "gst_hsn_code"),
		).insert()
		for batch_no in (BATCH_A, BATCH_B):
			frappe.get_doc(doctype="Batch", batch_id=batch_no, item=ITEM).insert()

		cls.stock_entry(RECEIPT_DATE, "10:00:00", {BATCH_A: 30}, to_warehouse=STORES)
		cls.stock_entry(RECEIPT_DATE, "11:00:00", {BATCH_B: 10}, to_warehouse=STORES)
		cls.stock_entry(TRANSFER_DATE, "10:00:00", {BATCH_A: 4}, from_warehouse=STORES, to_warehouse=FINISHED)
		cls.stock_entry(MIXED_RECEIPT_DATE, "10:00:00", {BATCH_A: 3, BATCH_B: 2}, to_warehouse=STORES)
		cls.stock_entry(B_ISSUE_DATE, "10:00:00", {BATCH_B: 1}, from_warehouse=STORES, to_warehouse=FINISHED)

	@staticmethod
	def stock_entry(posting_date, posting_time, batches, from_warehouse=None, to_warehouse=None):
		return make_stock_entry(
			item_code=ITEM,
			qty=sum(batches.values()),
			company=COMPANY,
			from_warehouse=from_warehouse,
			to_warehouse=to_warehouse,
			rate=100,
			batches=batches,
			posting_date=posting_date,
			posting_time=posting_time,
		)

	@staticmethod
	def report(**filters):
		"""The opening row and the ledger rows of the report."""
		filters = frappe._dict(
			{
				"company": COMPANY,
				"warehouse": STORES,
				"item_code": ITEM,
				"from_date": FROM_DATE,
				"to_date": nowdate(),
				**filters,
			}
		)
		_columns, data = execute(filters)
		opening = [row for row in data if row.get("item_code") == "'Opening'"]
		rows = [row for row in data if row.get("item_code") != "'Opening'"]
		return (opening[0] if opening else None), rows

	def test_an_unknown_warehouse_stops_with_a_clear_message(self):
		with self.assertRaisesRegex(frappe.DoesNotExistError, "_WLR No Such Warehouse.*not found"):
			self.report(warehouse="_WLR No Such Warehouse")

	def test_a_user_restricted_to_a_warehouse_sees_only_it_as_in_core_stock_ledger(self):
		parent = frappe.db.get_value("Warehouse", STORES, "parent_warehouse")
		stores_opening, _rows = self.report()
		all_opening, all_rows = self.report(warehouse=parent)
		self.assertIn(FINISHED, {row.warehouse for row in all_rows})
		make_user(STORES_ONLY_USER, "Stock User", warehouse=STORES)

		frappe.set_user(STORES_ONLY_USER)
		try:
			opening, rows = self.report(warehouse=parent)
			finished_opening, finished_rows = self.report(warehouse=FINISHED)
		finally:
			frappe.set_user("Administrator")

		self.assertEqual({row.warehouse for row in rows}, {STORES})
		# the opening is that of the permitted warehouse alone, not of every warehouse under the parent
		self.assertEqual(opening["warehouse_qty"], stores_opening["warehouse_qty"])
		self.assertNotEqual(opening["warehouse_qty"], all_opening["warehouse_qty"])
		self.assertIsNone(finished_opening)
		self.assertEqual(finished_rows, [])

	def test_the_opening_adds_up_every_permitted_warehouse(self):
		parent = frappe.db.get_value("Warehouse", STORES, "parent_warehouse")
		all_opening, all_rows = self.report(warehouse=parent)
		make_user(TWO_WAREHOUSES_USER, "Stock User", warehouse=STORES)
		frappe.get_doc(
			doctype="User Permission",
			user=TWO_WAREHOUSES_USER,
			allow="Warehouse",
			for_value=FINISHED,
			apply_to_all_doctypes=1,
		).insert()
		frappe.clear_cache(user=TWO_WAREHOUSES_USER)

		frappe.set_user(TWO_WAREHOUSES_USER)
		try:
			opening, rows = self.report(warehouse=parent)
		finally:
			frappe.set_user("Administrator")

		# this item is only in the two permitted warehouses, so they give the whole parent's ledger
		self.assertEqual(opening["warehouse_qty"], all_opening["warehouse_qty"])
		self.assertEqual({row.warehouse for row in rows}, {STORES, FINISHED})
		self.assertEqual(len(rows), len(all_rows))

	def test_the_ledger_keeps_the_batch_only_on_the_bundle(self):
		# the reason the report reads the bundle: on v16 the entry's own batch_no is empty
		batch_no, bundle = frappe.db.get_value(
			"Stock Ledger Entry",
			{"item_code": ITEM, "is_cancelled": 0},
			["batch_no", "serial_and_batch_bundle"],
		)
		self.assertFalse(batch_no)
		self.assertTrue(bundle)

	def test_a_batch_filter_lists_only_the_movements_of_that_batch(self):
		_opening, rows = self.report(batch_no=BATCH_A)
		# the mixed receipt holds 3 of the batch and 2 of the other, only the 3 is the batch's
		self.assertEqual([(row.batch_no, row.actual_qty) for row in rows], [(BATCH_A, 3)])

		_opening, rows = self.report(batch_no=BATCH_B)
		self.assertEqual([(row.batch_no, row.actual_qty) for row in rows], [(BATCH_B, 2), (BATCH_B, -1)])

	def test_a_batch_filter_lists_the_movements_before_the_mixed_receipt(self):
		opening, rows = self.report(batch_no=BATCH_A, from_date=HISTORY_FROM_DATE)
		self.assertEqual(opening["warehouse_qty"], 0)
		self.assertEqual(
			[(row.batch_no, row.actual_qty, row.warehouse_qty) for row in rows],
			[(BATCH_A, 30, 30), (BATCH_A, -4, 26), (BATCH_A, 3, 29)],
		)

	def test_the_opening_of_a_batch_filter_is_the_opening_of_that_batch(self):
		# in Stores before FROM_DATE: batch A received 30 and transferred 4, batch B received 10
		opening_a, _rows = self.report(batch_no=BATCH_A)
		opening_b, _rows = self.report(batch_no=BATCH_B)
		self.assertEqual(opening_a["warehouse_qty"], 26)
		self.assertEqual(opening_b["warehouse_qty"], 10)

	def test_the_balance_of_a_batch_filter_runs_on_from_the_batch_opening(self):
		_opening, rows = self.report(batch_no=BATCH_B)
		self.assertEqual([row.warehouse_qty for row in rows], [12, 11])
		self.assertEqual([row.qty_after_transaction for row in rows], [12, 11])

	def test_without_a_batch_filter_every_batch_of_the_stock_is_listed(self):
		opening, rows = self.report()
		self.assertEqual(opening["warehouse_qty"], 36)
		self.assertEqual(
			[(row.batch_no, row.actual_qty, row.warehouse_qty) for row in rows],
			[(BATCH_A, 3, 39), (BATCH_B, 2, 41), (BATCH_B, -1, 40)],
		)

	def test_the_batch_column_shows_the_batch_of_the_bundle(self):
		_opening, rows = self.report(from_date=HISTORY_FROM_DATE)
		self.assertTrue(rows)
		self.assertTrue(all(row.batch_no in (BATCH_A, BATCH_B) for row in rows))

	def test_a_batch_without_movements_in_the_period_lists_no_rows(self):
		opening, rows = self.report(
			batch_no=BATCH_A, from_date=add_days(nowdate(), 1), to_date=add_days(nowdate(), 1)
		)
		self.assertEqual(rows, [])
		self.assertEqual(opening["warehouse_qty"], 29)

	def test_an_entry_at_midnight_on_the_from_date_is_counted_once(self):
		"""The opening is the stock before the From Date; an entry at 00:00:00 on it is a row of the period."""
		frappe.get_doc(
			doctype="Item",
			item_code=PLAIN_ITEM,
			item_name=PLAIN_ITEM,
			item_group="All Item Groups",
			stock_uom="Nos",
			is_stock_item=1,
			gst_hsn_code=frappe.db.get_value("Item", {"gst_hsn_code": ("is", "set")}, "gst_hsn_code"),
		).insert()
		for posting_date, posting_time, qty in (
			(add_days(FROM_DATE, -1), "10:00:00", 5),
			(FROM_DATE, "00:00:00", 7),
		):
			make_stock_entry(
				item_code=PLAIN_ITEM,
				qty=qty,
				company=COMPANY,
				to_warehouse=STORES,
				rate=100,
				posting_date=posting_date,
				posting_time=posting_time,
			)

		opening, rows = self.report(item_code=PLAIN_ITEM)

		self.assertEqual(opening["warehouse_qty"], 5)
		self.assertEqual([(row.actual_qty, row.warehouse_qty) for row in rows], [(7, 12)])

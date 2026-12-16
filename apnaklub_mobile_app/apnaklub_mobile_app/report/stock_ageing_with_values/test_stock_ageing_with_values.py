# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Stock Ageing With Values on v16, where a serial or batch entry keeps its serial and batch nos on its
Serial and Batch Bundle instead of on the stock ledger entry."""

import frappe
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from frappe.tests import IntegrationTestCase

from apnaklub_mobile_app.apnaklub_mobile_app.report.stock_ageing_with_values.stock_ageing_with_values import (
	FIFOSlots,
	execute,
)

COMPANY = "Apnaklub Test"
STORES, FINISHED = "Stores - AT", "Finished Goods - AT"
SERIAL_ITEM, BATCH_ITEM = "_SAV Serial Item", "_SAV Batch Item"
FIRST_DATE, SECOND_DATE, ISSUE_DATE, TO_DATE = "2026-09-01", "2026-11-01", "2026-11-20", "2026-12-16"
# stock moved out of Stores is out of the report, as a sale would be
FILTERS = {
	"company": COMPANY,
	"warehouse": STORES,
	"to_date": TO_DATE,
	"range1": 30,
	"range2": 60,
	"range3": 90,
}


class TestStockAgeingWithValues(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		hsn_code = frappe.db.get_value("Item", {"gst_hsn_code": ("is", "set")}, "gst_hsn_code")
		frappe.get_doc(
			doctype="Item",
			item_code=SERIAL_ITEM,
			item_name=SERIAL_ITEM,
			item_group="All Item Groups",
			stock_uom="Nos",
			is_stock_item=1,
			has_serial_no=1,
			gst_hsn_code=hsn_code,
		).insert()
		frappe.get_doc(
			doctype="Item",
			item_code=BATCH_ITEM,
			item_name=BATCH_ITEM,
			item_group="All Item Groups",
			stock_uom="Nos",
			is_stock_item=1,
			has_batch_no=1,
			gst_hsn_code=hsn_code,
		).insert()
		for serial_no in ("_SAV-S1", "_SAV-S2", "_SAV-S3", "_SAV-S4", "_SAV-S5"):
			frappe.get_doc(doctype="Serial No", serial_no=serial_no, item_code=SERIAL_ITEM).insert()
		for batch_no in ("_SAV-B1", "_SAV-B2"):
			frappe.get_doc(doctype="Batch", batch_id=batch_no, item=BATCH_ITEM).insert()

		cls.stock_entry(
			SERIAL_ITEM, 3, FIRST_DATE, serial_no=["_SAV-S1", "_SAV-S2", "_SAV-S3"], to_warehouse=STORES
		)
		cls.stock_entry(SERIAL_ITEM, 2, SECOND_DATE, serial_no=["_SAV-S4", "_SAV-S5"], to_warehouse=STORES)
		cls.stock_entry(
			SERIAL_ITEM, 1, ISSUE_DATE, serial_no=["_SAV-S2"], from_warehouse=STORES, to_warehouse=FINISHED
		)

		cls.stock_entry(BATCH_ITEM, 10, FIRST_DATE, batch_no="_SAV-B1", to_warehouse=STORES)
		cls.stock_entry(BATCH_ITEM, 5, SECOND_DATE, batch_no="_SAV-B2", to_warehouse=STORES)
		cls.stock_entry(
			BATCH_ITEM, 4, ISSUE_DATE, batch_no="_SAV-B1", from_warehouse=STORES, to_warehouse=FINISHED
		)

	@staticmethod
	def stock_entry(item_code, qty, posting_date, from_warehouse=None, to_warehouse=None, **serial_or_batch):
		return make_stock_entry(
			item_code=item_code,
			qty=qty,
			company=COMPANY,
			from_warehouse=from_warehouse,
			to_warehouse=to_warehouse,
			rate=100,
			posting_date=posting_date,
			posting_time="10:00:00",
			set_posting_time=1,
			**serial_or_batch,
		)

	def test_the_ledger_keeps_serial_nos_only_on_the_bundle(self):
		# the reason the report reads the bundle: on v16 the entry's own serial_no is empty
		serial_nos, bundle = frappe.db.get_value(
			"Stock Ledger Entry",
			{"item_code": SERIAL_ITEM, "posting_date": FIRST_DATE, "is_cancelled": 0},
			["serial_no", "serial_and_batch_bundle"],
		)
		self.assertFalse(serial_nos)
		self.assertTrue(bundle)

	def test_serial_item_ages_each_serial_from_its_own_receipt(self):
		fifo_queue = FIFOSlots(frappe._dict(FILTERS)).generate()[SERIAL_ITEM]["fifo_queue"]

		# the issued serial leaves the queue, the others keep the date they came in
		self.assertEqual(
			sorted((serial_no, str(posting_date)) for serial_no, posting_date in fifo_queue),
			[
				("_SAV-S1", FIRST_DATE),
				("_SAV-S3", FIRST_DATE),
				("_SAV-S4", SECOND_DATE),
				("_SAV-S5", SECOND_DATE),
			],
		)

	def test_serial_and_batch_items_are_in_the_report_with_their_ageing(self):
		rows = {
			row[0]: row for row in execute(frappe._dict(FILTERS))[1] if row[0] in (SERIAL_ITEM, BATCH_ITEM)
		}

		# qty, range1 (<= 30 days), range2, range3, above range3: columns 5, 8, 10, 12 and 14
		serial_row = rows[SERIAL_ITEM]
		self.assertEqual(serial_row[5], 4)
		self.assertEqual((serial_row[8], serial_row[10], serial_row[12], serial_row[14]), (0, 2, 0, 2))

		# batch items stay first in, first out by qty: 4 of the first 10 went out
		batch_row = rows[BATCH_ITEM]
		self.assertEqual(batch_row[5], 11)
		self.assertEqual((batch_row[8], batch_row[10], batch_row[12], batch_row[14]), (0, 5, 0, 6))

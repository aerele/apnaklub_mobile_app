# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Stock Ageing With Values on v16, where a serial or batch entry keeps its serial and batch nos on its
Serial and Batch Bundle instead of on the stock ledger entry, and against core Stock Ageing."""

import hashlib
import inspect

import frappe
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.report.stock_ageing import stock_ageing as core_module
from erpnext.stock.report.stock_ageing.stock_ageing import execute as core_execute
from erpnext.stock.valuation_adjustment import make_adjustment_entry
from frappe.tests import IntegrationTestCase
from frappe.utils import date_diff

from apnaklub_mobile_app.apnaklub_mobile_app.report.stock_ageing_with_values import (
	stock_ageing_with_values as report_module,
)
from apnaklub_mobile_app.apnaklub_mobile_app.report.stock_ageing_with_values.stock_ageing_with_values import (
	FIFOSlots,
	execute,
)
from apnaklub_mobile_app.tests.fiscal_year_utils import ensure_fiscal_year, forget_fiscal_years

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
		# registered first, so it runs after the class rollback
		cls.addClassCleanup(forget_fiscal_years)
		super().setUpClass()
		frappe.set_user("Administrator")
		for posting_date in (FIRST_DATE, TO_DATE):
			ensure_fiscal_year(posting_date)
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

		# the issued serial leaves the queue, the others keep the date they came in (a slot also holds its value)
		self.assertEqual(
			sorted((serial_no, str(posting_date)) for serial_no, posting_date, _value in fifo_queue),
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


class TestStockAgeingWithValuesAgainstCore(IntegrationTestCase):
	"""The ages and quantities are core Stock Ageing's, whatever the item. The values are the report's own:
	the stock at the current valuation rate, and a Total Value column."""

	FIRST_DATE, SECOND_DATE, ISSUE_DATE, ADJUSTMENT_DATE = (
		"2026-10-05",
		"2026-10-20",
		"2026-10-25",
		"2026-11-10",
	)
	LAST_ISSUE_DATE = "2026-11-20"
	# fields the two reports share, which have nothing to do with the value of the stock
	AGES_AND_QTY = (
		"item_code",
		"qty",
		"average_age",
		"range1",
		"range2",
		"range3",
		"range4",
		"earliest",
		"latest",
		"uom",
	)

	@classmethod
	def setUpClass(cls):
		cls.addClassCleanup(forget_fiscal_years)
		super().setUpClass()
		frappe.set_user("Administrator")

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("sav_core_test")

	def tearDown(self):
		frappe.db.rollback(save_point="sav_core_test")
		super().tearDown()

	@staticmethod
	def make_item(has_serial_no=0, **fields):
		code = f"_SAV {'Serial' if has_serial_no else 'Plain'} {frappe.generate_hash(length=6)}"
		item = frappe.get_doc(
			doctype="Item",
			item_code=code,
			item_name=code,
			item_group="All Item Groups",
			stock_uom="Nos",
			gst_hsn_code="21069099",  # India Compliance requires one
			is_stock_item=1,
			has_serial_no=has_serial_no,
			**fields,
		)
		if has_serial_no:
			item.serial_no_series = f"{code}-.####"
		return item.insert().name

	@staticmethod
	def move_stock(
		item_code, qty, posting_date, from_warehouse=None, to_warehouse=None, rate=10, **serial_or_batch
	):
		ensure_fiscal_year(posting_date)
		return make_stock_entry(
			item_code=item_code,
			qty=qty,
			# a transfer carries the rate of the stock it moves
			rate=None if from_warehouse else rate,
			company=COMPANY,
			from_warehouse=from_warehouse,
			to_warehouse=to_warehouse,
			posting_date=posting_date,
			posting_time="10:00:00",
			set_posting_time=1,
			use_serial_batch_fields=1,
			**serial_or_batch,
		)

	def make_ledger(self, item_code, has_serial_no, adjust=False):
		"""Two lots in at 10 and 15, one unit out, and later one more. With `adjust`, an issue booked at the wrong
		value is set right by an Adjustment Entry between the two issues."""
		serial_nos = [f"{item_code}-S{number}" for number in range(1, 5)]
		lots = (
			{"serial_no": serial_nos[:2]} if has_serial_no else {},
			{"serial_no": serial_nos[2:]} if has_serial_no else {},
		)
		self.move_stock(
			item_code, 2 if has_serial_no else 10, self.FIRST_DATE, to_warehouse=STORES, **lots[0]
		)
		self.move_stock(
			item_code, 2 if has_serial_no else 10, self.SECOND_DATE, to_warehouse=STORES, rate=15, **lots[1]
		)
		issue = self.move_stock(
			item_code,
			1 if has_serial_no else 4,
			self.ISSUE_DATE,
			from_warehouse=STORES,
			to_warehouse=FINISHED,
			**({"serial_no": serial_nos[:1]} if has_serial_no else {}),
		)
		if adjust:
			self.corrupt_issue(issue.name, has_serial_no)
			adjustment, _plans = make_adjustment_entry(
				COMPANY, [(item_code, STORES)], self.ADJUSTMENT_DATE, "10:00:00"
			)
			self.assertTrue(adjustment.items, "the ledger should have been wrong")
			adjustment.submit()
		self.move_stock(
			item_code,
			1,
			self.LAST_ISSUE_DATE,
			from_warehouse=STORES,
			to_warehouse=FINISHED,
			**({"serial_no": serial_nos[3:]} if has_serial_no else {}),
		)

	@staticmethod
	def corrupt_issue(voucher_no, has_serial_no):
		"""The issue took more value out of the stock than it held: 15 for a unit at 10, 45 for four at 10."""
		sle = frappe.db.get_value(
			"Stock Ledger Entry",
			{"voucher_no": voucher_no, "warehouse": STORES, "is_cancelled": 0},
			["name", "serial_and_batch_bundle"],
			as_dict=True,
		)
		value, balance = (-15, 35) if has_serial_no else (-45, 205)
		frappe.db.set_value(
			"Stock Ledger Entry",
			sle.name,
			{"stock_value_difference": value, "stock_value": balance},
			update_modified=False,
		)
		if has_serial_no:
			entry = frappe.db.get_value(
				"Serial and Batch Entry", {"parent": sle.serial_and_batch_bundle}, "name"
			)
			frappe.db.set_value(
				"Serial and Batch Entry",
				entry,
				{"stock_value_difference": value, "incoming_rate": abs(value)},
				update_modified=False,
			)

	@staticmethod
	def as_rows(report_columns, data):
		fieldnames = [column["fieldname"] for column in report_columns]
		return [dict(zip(fieldnames, row, strict=True)) for row in data]

	def run_reports(self, item_code, **extra):
		filters = {"company": COMPANY, "to_date": "2026-12-16", "warehouse": STORES, "item_code": item_code}
		columns, data, _message, chart = execute(
			frappe._dict(filters, range1=30, range2=60, range3=90, **extra)
		)
		core_columns, core_data, _message, core_chart = core_execute(
			frappe._dict(filters, range="30, 60, 90", **extra)
		)
		return (self.as_rows(columns, data), chart), (self.as_rows(core_columns, core_data), core_chart)

	def assert_same_as_core(self, item_code, **extra):
		(rows, chart), (core_rows, core_chart) = self.run_reports(item_code, **extra)
		self.assertEqual(len(rows), 1, rows)
		self.assertEqual(len(core_rows), 1, core_rows)

		for fieldname in self.AGES_AND_QTY:
			self.assertEqual(rows[0][fieldname], core_rows[0][fieldname], fieldname)

		# the chart is of the average age, which sits one column further on with the Total Value before it
		if not extra.get("show_warehouse_wise_stock"):
			self.assertEqual(chart["data"]["labels"], core_chart["data"]["labels"])
			self.assertEqual(chart["data"]["datasets"], core_chart["data"]["datasets"])
		return rows[0]

	def test_a_plain_item_is_aged_like_core(self):
		item_code = self.make_item()
		self.make_ledger(item_code, has_serial_no=0)

		for show_warehouse_wise_stock in (0, 1):
			with self.subTest(show_warehouse_wise_stock=show_warehouse_wise_stock):
				row = self.assert_same_as_core(item_code, show_warehouse_wise_stock=show_warehouse_wise_stock)
				self.assertEqual(row["qty"], 15)

	def test_a_serial_item_is_aged_like_core(self):
		item_code = self.make_item(has_serial_no=1)
		self.make_ledger(item_code, has_serial_no=1)

		for show_warehouse_wise_stock in (0, 1):
			with self.subTest(show_warehouse_wise_stock=show_warehouse_wise_stock):
				row = self.assert_same_as_core(item_code, show_warehouse_wise_stock=show_warehouse_wise_stock)
				self.assertEqual(row["qty"], 2)

	def test_a_lifo_item_is_aged_from_the_latest_stock_like_core(self):
		item_code = self.make_item(valuation_method="LIFO")
		self.make_ledger(item_code, has_serial_no=0)

		row = self.assert_same_as_core(item_code)

		# the units that left came off the stock received last, so the first receipt is all still there
		self.assertEqual(row["earliest"], date_diff("2026-12-16", self.FIRST_DATE))
		self.assertEqual((row["range3"], row["range2"]), (10, 5))

	def test_an_adjustment_entry_does_not_restart_the_age_like_core(self):
		for has_serial_no in (0, 1):
			with self.subTest(has_serial_no=has_serial_no):
				item_code = self.make_item(has_serial_no)
				self.make_ledger(item_code, has_serial_no, adjust=True)

				row = self.assert_same_as_core(item_code)

				# the stock received on 5 Oct is still that old after the reset
				self.assertEqual(row["earliest"], date_diff("2026-12-16", self.FIRST_DATE))

	def test_the_values_are_the_stock_at_the_valuation_rate(self):
		item_code = self.make_item()
		self.make_ledger(item_code, has_serial_no=0)
		rate = frappe.db.get_value(
			"Stock Ledger Entry",
			{"item_code": item_code, "warehouse": STORES, "is_cancelled": 0},
			"valuation_rate",
			order_by="posting_datetime desc, creation desc",
		)

		for show_warehouse_wise_stock in (0, 1):
			with self.subTest(show_warehouse_wise_stock=show_warehouse_wise_stock):
				(rows, _chart), _core = self.run_reports(
					item_code, show_warehouse_wise_stock=show_warehouse_wise_stock
				)
				row = rows[0]
				self.assertAlmostEqual(row["total_value"], row["qty"] * rate, places=3)
				for fieldname in ("range1", "range2", "range3", "range4"):
					self.assertAlmostEqual(
						row[f"{fieldname}value"], row[fieldname] * rate, places=3, msg=fieldname
					)

	def test_batch_items_are_aged_by_qty_and_not_batch_by_batch(self):
		item_code = "_SAV Batch Item Core"
		frappe.get_doc(
			doctype="Item",
			item_code=item_code,
			item_name=item_code,
			item_group="All Item Groups",
			stock_uom="Nos",
			gst_hsn_code="21069099",
			is_stock_item=1,
			has_batch_no=1,
		).insert()
		for batch_id in ("_SAV-CB1", "_SAV-CB2"):
			frappe.get_doc(doctype="Batch", batch_id=batch_id, item=item_code).insert()
		self.move_stock(item_code, 10, self.FIRST_DATE, to_warehouse=STORES, batch_no="_SAV-CB1")
		self.move_stock(item_code, 5, self.SECOND_DATE, to_warehouse=STORES, batch_no="_SAV-CB2")
		# the 4 leave from the second batch, but the first in is the first out
		self.move_stock(
			item_code, 4, self.ISSUE_DATE, from_warehouse=STORES, to_warehouse=FINISHED, batch_no="_SAV-CB2"
		)

		(rows, _chart), _core = self.run_reports(item_code)

		# FIFO by qty leaves 6 of the 5 Oct stock (72 days) and 5 of the 20 Oct stock (57 days)
		self.assertEqual((rows[0]["qty"], rows[0]["earliest"], rows[0]["latest"]), (11, 72, 57))
		self.assertEqual((rows[0]["range2"], rows[0]["range3"]), (5, 6))


# sha256 of the source of each core function or method in ERPNext 16.63
PINNED = {
	(core_module, "get_report_row"): "dd95aeee77d935a4e8a2febd942aee7b0962a4cf08dc84b99dafd27b5c33fd55",
	(core_module, "get_chart_data"): "a3cdc4151ecd6c594efa03b5baeffef566ce44eaf481e5f8c6112e3daf6b23bb",
	(
		core_module.FIFOSlots,
		"_get_serial_and_batch_nos",
	): "ff95bd7b52bd7cebf3aadb6754c9d40652216272c25f7e6f8891ef598dfd0fab",
	(
		core_module.FIFOSlots,
		"_aggregate_details_by_item",
	): "a1cb30fb41c84d3e13a4da7747bf13c638027737cd32c0cb7244a628e2d26b7d",
}


class TestStockAgeingWithValuesCorePins(IntegrationTestCase):
	"""Pin the core code the report mirrors (its row and chart, which core builds inline) or extends (the two
	FIFO slot methods it adds to). A change of one of them has to be reviewed against the report."""

	def test_mirrored_and_extended_core_code_is_unchanged(self):
		for (owner, name), expected in PINNED.items():
			digest = hashlib.sha256(inspect.getsource(getattr(owner, name)).encode()).hexdigest()
			self.assertEqual(
				digest,
				expected,
				f"{owner.__name__}.{name} changed in ERPNext. Re-review stock_ageing_with_values.py, "
				"then update this hash.",
			)

	def test_the_report_extends_core_s_fifo_slots(self):
		self.assertTrue(issubclass(FIFOSlots, core_module.FIFOSlots))
		# the age ranges are core's own
		self.assertIs(report_module.get_range_age, core_module.get_range_age)

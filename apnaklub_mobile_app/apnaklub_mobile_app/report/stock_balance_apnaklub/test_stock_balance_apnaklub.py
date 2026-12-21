# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Stock Balance Apnaklub reads its opening from a Completed Stock Closing Entry.

Whatever the closing path returns must equal the same report run over the full ledger (ignore_closing_balance).
Stock Closing Entry is processed in this process by running the queued job inline, so everything is rolled back
with the class. The ageing columns follow core Stock Balance, which ages stock from the whole ledger even when the
opening comes from a closing.
"""

import hashlib
import inspect
from unittest.mock import patch

import frappe
from erpnext.stock.doctype.stock_closing_entry import stock_closing_entry as closing_module
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.report.stock_balance.stock_balance import StockBalanceReport as CoreStockBalanceReport
from erpnext.stock.report.stock_balance.stock_balance import execute as core_execute
from erpnext.stock.valuation_adjustment import make_adjustment_entry
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, date_diff, flt, getdate, nowdate

from apnaklub_mobile_app.apnaklub_mobile_app.report.stock_ageing_with_values.stock_ageing_with_values import (
	execute as ageing_with_values_execute,
)
from apnaklub_mobile_app.apnaklub_mobile_app.report.stock_balance_apnaklub.stock_balance_apnaklub import (
	StockBalanceReport,
	execute,
)
from apnaklub_mobile_app.tests.fiscal_year_utils import ensure_fiscal_year, forget_fiscal_years

COMPANY = "Apnaklub Test"
STORES, FINISHED, WIP = "Stores - AT", "Finished Goods - AT", "Work In Progress - AT"
GROUP = "_SBA Group"
ITEM_A, ITEM_B = "_SBA Item A", "_SBA Item B"
CLOSING_DATE = "2026-10-31"
FROM_DATE, TO_DATE = "2026-11-01", "2026-12-16"
AMOUNTS = ("opening_qty", "opening_val", "in_qty", "in_val", "out_qty", "out_val", "bal_qty", "bal_val")


class TestStockBalanceApnaklub(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		# registered first, so it runs after the class rollback
		cls.addClassCleanup(forget_fiscal_years)
		super().setUpClass()
		frappe.set_user("Administrator")
		for posting_date in (CLOSING_DATE, FROM_DATE, TO_DATE):
			ensure_fiscal_year(posting_date)
		cls.hsn_code = frappe.db.get_value("Item", {"gst_hsn_code": ("is", "set")}, "gst_hsn_code")
		cls.make_items()
		cls.make_ledger()

	@classmethod
	def make_items(cls):
		frappe.get_doc(
			doctype="Item Group", item_group_name=GROUP, parent_item_group="All Item Groups"
		).insert()
		for item_code in (ITEM_A, ITEM_B):
			frappe.get_doc(
				doctype="Item",
				item_code=item_code,
				item_name=item_code,
				item_group=GROUP,
				stock_uom="Nos",
				is_stock_item=1,
				gst_hsn_code=cls.hsn_code,
			).insert()

	@classmethod
	def make_ledger(cls):
		# Ascending dates per item, so no repost is needed. The first three weeks fall inside the closing.
		cls.stock_entry(ITEM_A, 100, "2026-10-05", rate=10, to_warehouse=STORES)
		cls.stock_entry(ITEM_B, 50, "2026-10-05", rate=20, to_warehouse=STORES)
		cls.stock_entry(ITEM_A, 30, "2026-10-10", from_warehouse=STORES, to_warehouse=FINISHED)
		cls.stock_entry(ITEM_B, 10, "2026-10-10", from_warehouse=STORES, to_warehouse=WIP)
		cls.stock_entry(ITEM_A, 20, "2026-10-20", rate=12, to_warehouse=STORES)
		cls.stock_entry(ITEM_A, 10, "2026-11-12", from_warehouse=STORES, to_warehouse=WIP)
		cls.stock_entry(ITEM_B, 5, "2026-11-15", rate=22, to_warehouse=STORES)

	@staticmethod
	def stock_entry(item_code, qty, posting_date, rate=None, from_warehouse=None, to_warehouse=None):
		return make_stock_entry(
			item_code=item_code,
			qty=qty,
			company=COMPANY,
			from_warehouse=from_warehouse,
			to_warehouse=to_warehouse,
			rate=rate,
			posting_date=posting_date,
			posting_time="10:00:00",
		)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("sba_test")

	def tearDown(self):
		frappe.db.rollback(save_point="sba_test")
		super().tearDown()

	def close_stock(self, to_date=CLOSING_DATE):
		closing = frappe.get_doc(doctype="Stock Closing Entry", company=COMPANY, to_date=to_date).insert()
		# Build the balances here instead of in a background worker.
		with patch.object(closing_module, "enqueue", lambda method, name, **kwargs: method(name)):
			closing.submit()
		closing.reload()
		return closing

	def report_filters(self, ignore_closing_balance, **extra):
		return frappe._dict(
			company=COMPANY,
			from_date=FROM_DATE,
			to_date=TO_DATE,
			item_group=GROUP,
			ignore_closing_balance=ignore_closing_balance,
			**extra,
		)

	def run_report(self, ignore_closing_balance, **extra):
		_columns, data = execute(self.report_filters(ignore_closing_balance, **extra))
		return {(row["item_code"], row["warehouse"]): row for row in data}

	def assert_same_amounts(self, actual, expected):
		self.assertEqual(set(actual), set(expected))
		self.assertTrue(actual)
		for key, expected_row in expected.items():
			for fieldname in AMOUNTS:
				self.assertAlmostEqual(
					flt(actual[key].get(fieldname)),
					flt(expected_row.get(fieldname)),
					places=3,
					msg=f"{key} {fieldname}",
				)

	def test_without_closing_matches_ignore_closing_and_core_report(self):
		rows = self.run_report(0)
		self.assert_same_amounts(rows, self.run_report(1))

		_columns, core_data = core_execute(
			frappe._dict(company=COMPANY, from_date=FROM_DATE, to_date=TO_DATE, item_group=GROUP)
		)
		core_rows = {(row["item_code"], row["warehouse"]): row for row in core_data}
		self.assert_same_amounts(rows, core_rows)

	def test_completed_closing_gives_the_same_balances_as_the_full_ledger(self):
		closing = self.close_stock()
		self.assertEqual(closing.status, "Completed")

		rows = self.run_report(0)
		self.assert_same_amounts(rows, self.run_report(1))

		# The closing, not the ledger, supplied the opening: item A at Stores is 100 - 30 + 20 on 31 Oct.
		stores_a = rows[(ITEM_A, STORES)]
		self.assertEqual(flt(stores_a.opening_qty), 90)
		self.assertEqual(flt(stores_a.out_qty), 10)
		self.assertEqual(flt(stores_a.bal_qty), 80)
		self.assertEqual(flt(rows[(ITEM_A, FINISHED)].bal_qty), 30)
		self.assertEqual(flt(rows[(ITEM_B, STORES)].bal_qty), 45)

	def test_report_starts_its_ledger_after_the_closing(self):
		self.close_stock()
		report = StockBalanceReport(self.report_filters(0))
		report.run()
		self.assertEqual(report.start_from, getdate(add_days(CLOSING_DATE, 1)))

		report = StockBalanceReport(self.report_filters(1))
		report.run()
		self.assertIsNone(report.start_from)

	def test_backdated_entry_outdates_the_closing_and_totals_stay_right(self):
		closing = self.close_stock()
		self.stock_entry(ITEM_A, 5, "2026-10-25", rate=11, to_warehouse=STORES)
		closing.reload()
		self.assertEqual(closing.status, "Outdated")

		rows = self.run_report(0)
		self.assert_same_amounts(rows, self.run_report(1))
		self.assertEqual(flt(rows[(ITEM_A, STORES)].bal_qty), 85)

	def test_fifo_queue_from_the_snapshot_does_not_break_the_report(self):
		self.close_stock()
		rows = self.run_report(0, show_stock_ageing_data=1)
		reference = self.run_report(1, show_stock_ageing_data=1)
		# Ageing columns can differ with a closing, so only the balances are compared.
		self.assert_same_amounts(rows, reference)
		self.assertTrue(rows[(ITEM_A, STORES)].get("fifo_queue"))

	def test_item_filter_applies_to_the_closing_opening(self):
		self.close_stock()
		rows = self.run_report(0, item_code=ITEM_B)
		self.assertEqual({key[0] for key in rows}, {ITEM_B})
		self.assert_same_amounts(rows, self.run_report(1, item_code=ITEM_B))

	def test_several_items_can_be_chosen_as_in_core(self):
		self.assertEqual({key[0] for key in self.run_report(1, item_code=[ITEM_A])}, {ITEM_A})
		rows = self.run_report(1, item_code=[ITEM_A, ITEM_B])
		self.assertEqual({key[0] for key in rows}, {ITEM_A, ITEM_B})
		self.assert_same_amounts(rows, self.run_report(1))

	def test_an_empty_item_filter_lists_every_item(self):
		rows = self.run_report(1, item_code="")
		self.assertEqual({key[0] for key in rows}, {ITEM_A, ITEM_B})
		self.assert_same_amounts(rows, self.run_report(1))


class TestStockBalanceApnaklubSerialAgeing(IntegrationTestCase):
	"""Ageing of a serial item follows its serial nos, which v16 keeps on the Serial and Batch Bundle."""

	@classmethod
	def setUpClass(cls):
		cls.addClassCleanup(forget_fiscal_years)
		super().setUpClass()

	def test_a_serial_item_is_aged_by_the_serial_nos_left_in_stock(self):
		code = f"_SBA Serial {frappe.generate_hash(length=6)}"
		frappe.get_doc(
			doctype="Item",
			item_code=code,
			item_name=code,
			item_group="All Item Groups",
			stock_uom="Nos",
			gst_hsn_code="21069099",  # India Compliance requires one
			is_stock_item=1,
			has_serial_no=1,
			serial_no_series=f"{code}-.####",
		).insert()
		for days_ago, serial_no in ((90, "S1"), (60, "S2"), (30, "S3")):
			receive_serial(code, f"{code}-{serial_no}", add_days(nowdate(), -days_ago))
		# the newest serial leaves, so the oldest two stay: 90 and 60 days old
		make_stock_entry(
			item_code=code,
			qty=1,
			company=COMPANY,
			from_warehouse=STORES,
			to_warehouse=FINISHED,
			serial_no=f"{code}-S3",
			use_serial_batch_fields=1,
			posting_date=nowdate(),
			posting_time="10:00:00",
			set_posting_time=1,
		)

		_columns, data = execute(
			frappe._dict(
				company=COMPANY,
				from_date=add_days(nowdate(), -120),
				to_date=nowdate(),
				warehouse=STORES,
				item_code=code,
				show_stock_ageing_data=1,
			)
		)

		row = next(row for row in data if row.get("item_code") == code)
		self.assertEqual((row["earliest_age"], row["latest_age"], row["average_age"]), (90, 60, 75))


def receive_serial(item_code, serial_no, posting_date):
	ensure_fiscal_year(posting_date)
	make_stock_entry(
		item_code=item_code,
		qty=1,
		rate=10,
		company=COMPANY,
		to_warehouse=STORES,
		serial_no=serial_no,
		use_serial_batch_fields=1,
		posting_date=posting_date,
		posting_time="10:00:00",
		set_posting_time=1,
	)


class TestStockBalanceApnaklubAgainstCore(IntegrationTestCase):
	"""Stock Balance Apnaklub shows what core Stock Balance shows for the same item, apart from the columns it
	leaves out. Its item filter is one item where core's is a list."""

	CLOSING_DATE = "2026-10-31"
	FROM_DATE, TO_DATE = "2026-11-01", "2026-12-16"
	COMPARED = (*AMOUNTS, "reserved_stock", "average_age", "earliest_age", "latest_age")

	@classmethod
	def setUpClass(cls):
		cls.addClassCleanup(forget_fiscal_years)
		super().setUpClass()
		frappe.set_user("Administrator")
		for posting_date in (cls.CLOSING_DATE, cls.FROM_DATE, cls.TO_DATE):
			ensure_fiscal_year(posting_date)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("sba_core_test")

	def tearDown(self):
		frappe.db.rollback(save_point="sba_core_test")
		super().tearDown()

	@staticmethod
	def make_item(has_serial_no=0):
		code = f"_SBA {'Serial' if has_serial_no else 'Plain'} {frappe.generate_hash(length=6)}"
		item = frappe.get_doc(
			doctype="Item",
			item_code=code,
			item_name=code,
			item_group="All Item Groups",
			stock_uom="Nos",
			gst_hsn_code="21069099",  # India Compliance requires one
			is_stock_item=1,
			has_serial_no=has_serial_no,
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

	def close_stock(self):
		closing = frappe.get_doc(doctype="Stock Closing Entry", company=COMPANY, to_date=self.CLOSING_DATE)
		closing.insert()
		# Build the balances here instead of in a background worker.
		with patch.object(closing_module, "enqueue", lambda method, name, **kwargs: method(name)):
			closing.submit()
		closing.reload()
		self.assertEqual(closing.status, "Completed")

	def get_row(self, report, item_code, item_filter, **extra):
		"""The item's row at Stores, from the report's execute with the item filter as the report takes it."""
		_columns, data = report(
			frappe._dict(
				company=COMPANY,
				from_date=self.FROM_DATE,
				to_date=self.TO_DATE,
				warehouse=STORES,
				item_code=item_filter,
				show_stock_ageing_data=1,
				**extra,
			)
		)
		rows = [row for row in data if row.item_code == item_code]
		self.assertEqual(len(rows), 1, rows)
		return rows[0]

	def assert_same_as_core(self, item_code, **extra):
		row = self.get_row(execute, item_code, item_code, **extra)
		core_row = self.get_row(core_execute, item_code, [item_code], **extra)

		for fieldname in self.COMPARED:
			self.assertAlmostEqual(
				flt(row.get(fieldname)), flt(core_row.get(fieldname)), places=3, msg=fieldname
			)
		return row

	def test_a_serial_item_keeps_its_age_when_the_opening_is_a_closing(self):
		item_code = self.make_item(has_serial_no=1)
		serial_no = lambda number: f"{item_code}-S{number}"  # noqa: E731
		self.move_stock(item_code, 1, "2026-10-05", to_warehouse=STORES, serial_no=serial_no(1))
		self.move_stock(item_code, 1, "2026-10-20", to_warehouse=STORES, serial_no=serial_no(2))
		self.close_stock()
		# the latest movements come after the closing, which keeps no FIFO queue for a serial item
		self.move_stock(item_code, 1, "2026-11-12", to_warehouse=STORES, serial_no=serial_no(3))
		self.move_stock(
			item_code,
			1,
			"2026-11-20",
			from_warehouse=STORES,
			to_warehouse=FINISHED,
			serial_no=serial_no(2),
		)

		row = self.assert_same_as_core(item_code)

		# the report starts from the closing, and ages the serial nos left (1 and 3) from their receipts
		self.assertEqual(flt(row.opening_qty), 2)
		self.assertEqual(
			(row.earliest_age, row.latest_age, row.average_age),
			(date_diff(self.TO_DATE, "2026-10-05"), date_diff(self.TO_DATE, "2026-11-12"), 53),
		)
		# and the same as without the closing
		self.assert_same_as_core(item_code, ignore_closing_balance=1)

	def test_a_batch_item_is_aged_by_qty_like_stock_ageing_with_values_and_not_per_batch(self):
		item_code = self.make_item()
		frappe.db.set_value("Item", item_code, "has_batch_no", 1)
		batches = [f"{item_code}-B{number}" for number in (1, 2)]
		for batch_id in batches:
			frappe.get_doc(doctype="Batch", batch_id=batch_id, item=item_code).insert()
		self.move_stock(item_code, 10, "2026-09-01", to_warehouse=STORES, batch_no=batches[0])
		self.move_stock(item_code, 5, "2026-11-01", to_warehouse=STORES, batch_no=batches[1])
		# the 4 leave from the newer batch, but the stock that came in first is the stock that goes out first
		self.move_stock(
			item_code, 4, "2026-11-20", from_warehouse=STORES, to_warehouse=FINISHED, batch_no=batches[1]
		)

		row = self.get_row(execute, item_code, item_code)
		core_row = self.get_row(core_execute, item_code, [item_code])
		columns, data, _message, _chart = ageing_with_values_execute(
			frappe._dict(
				company=COMPANY,
				to_date=self.TO_DATE,
				warehouse=STORES,
				item_code=item_code,
				range1=30,
				range2=60,
				range3=90,
				show_warehouse_wise_stock=1,
			)
		)
		(ageing_row,) = [
			dict(zip([column["fieldname"] for column in columns], values, strict=True)) for values in data
		]

		# 6 of the 10 received on 1 Sep (106 days) and the 5 received on 1 Nov (45 days) are left
		self.assertEqual(
			(row.earliest_age, row.latest_age),
			(date_diff(self.TO_DATE, "2026-09-01"), date_diff(self.TO_DATE, "2026-11-01")),
		)
		for fieldname, ageing_fieldname in (
			("average_age", "average_age"),
			("earliest_age", "earliest"),
			("latest_age", "latest"),
		):
			self.assertAlmostEqual(
				flt(row[fieldname]), flt(ageing_row[ageing_fieldname]), places=3, msg=fieldname
			)
		# core ages the batches one by one, so the 1 left of the newer batch weighs as little as its qty
		self.assertNotAlmostEqual(flt(row.average_age), flt(core_row.average_age), places=3)
		self.assertEqual(flt(row.bal_qty), flt(core_row.bal_qty))

	@staticmethod
	def corrupt_entry(voucher_no, bundle_value=None, **values):
		"""Leave wrong values on the voucher's ledger entry at Stores, and on its bundle when given, the way a
		valuation bug would, so an Adjustment Entry has a difference to settle."""
		sle = frappe.db.get_value(
			"Stock Ledger Entry",
			{"voucher_no": voucher_no, "warehouse": STORES, "is_cancelled": 0},
			["name", "serial_and_batch_bundle"],
			as_dict=True,
		)
		frappe.db.set_value("Stock Ledger Entry", sle.name, values, update_modified=False)

		if bundle_value is not None:
			entry = frappe.db.get_value(
				"Serial and Batch Entry",
				{"parent": sle.serial_and_batch_bundle},
				["name", "qty"],
				as_dict=True,
			)
			frappe.db.set_value(
				"Serial and Batch Entry",
				entry.name,
				{"stock_value_difference": bundle_value, "incoming_rate": abs(bundle_value / entry.qty)},
				update_modified=False,
			)

	def make_wrongly_valued_ledger(self, item_code, has_serial_no):
		"""Stock received on 5 and 20 Oct, and an issue on 25 Oct that took too much value out of it, which an
		Adjustment Entry sets right. The plain item has 10 at 10 and 10 at 15 and 4 issued at 45 instead of 40.
		The serial item has serial nos 1 and 2 at 10 and 3 and 4 at 15, and serial no 1 issued at 15."""
		if has_serial_no:
			serial_nos = [f"{item_code}-S{number}" for number in range(1, 5)]
			self.move_stock(item_code, 2, "2026-10-05", to_warehouse=STORES, serial_no=serial_nos[:2])
			self.move_stock(
				item_code, 2, "2026-10-20", to_warehouse=STORES, rate=15, serial_no=serial_nos[2:]
			)
			issue = self.move_stock(
				item_code,
				1,
				"2026-10-25",
				from_warehouse=STORES,
				to_warehouse=FINISHED,
				serial_no=serial_nos[:1],
			)
			self.corrupt_entry(issue.name, bundle_value=-15, stock_value_difference=-15, stock_value=35)
			return

		self.move_stock(item_code, 10, "2026-10-05", to_warehouse=STORES)
		self.move_stock(item_code, 10, "2026-10-20", to_warehouse=STORES, rate=15)
		issue = self.move_stock(item_code, 4, "2026-10-25", from_warehouse=STORES, to_warehouse=FINISHED)
		self.corrupt_entry(issue.name, stock_value_difference=-45, stock_value=205)

	def test_an_adjustment_entry_is_a_net_change_and_keeps_the_age_like_core(self):
		for has_serial_no in (0, 1):
			with self.subTest(has_serial_no=has_serial_no):
				item_code = self.make_item(has_serial_no)
				self.make_wrongly_valued_ledger(item_code, has_serial_no)
				adjustment, _plans = make_adjustment_entry(
					COMPANY, [(item_code, STORES)], "2026-11-10", "10:00:00"
				)
				self.assertTrue(adjustment.items, "the ledger should have been wrong")
				adjustment.submit()
				# one unit leaves after the adjustment
				self.move_stock(
					item_code,
					1,
					"2026-11-20",
					from_warehouse=STORES,
					to_warehouse=FINISHED,
					**({"serial_no": [f"{item_code}-S4"]} if has_serial_no else {}),
				)

				row = self.assert_same_as_core(item_code)

				# the reset counts the stock out and in again, which moves nothing: only the one issue does
				self.assertEqual(flt(row.in_qty), 0)
				self.assertEqual(flt(row.out_qty), 1)
				self.assertEqual(row.earliest_age, date_diff(self.TO_DATE, "2026-10-05"))


class TestStockBalanceApnaklubColumns(IntegrationTestCase):
	"""The columns are core's, without the value ones. A change of core's list has to be reviewed here."""

	# sha256 of CoreStockBalanceReport.get_columns in ERPNext 16.63
	CORE_GET_COLUMNS_HASH = "212bcde8f408db573bf1d54f826c4e073c03827bd1c52813c0719ba9109f9212"
	LEFT_OUT = frozenset(("bal_val", "opening_val", "in_val", "out_val", "val_rate"))

	@staticmethod
	def get_fieldnames(report_class, **filters):
		report = report_class(frappe._dict(company=COMPANY, from_date=FROM_DATE, to_date=TO_DATE, **filters))
		return [column["fieldname"] for column in report.get_columns()]

	def test_get_columns_follows_the_pinned_core_columns(self):
		digest = hashlib.sha256(inspect.getsource(CoreStockBalanceReport.get_columns).encode()).hexdigest()
		self.assertEqual(
			digest,
			self.CORE_GET_COLUMNS_HASH,
			"CoreStockBalanceReport.get_columns changed in ERPNext. Re-review get_columns in "
			"stock_balance_apnaklub.py, then update this hash.",
		)

	def test_the_columns_are_core_s_without_the_value_ones(self):
		for filters in ({}, {"show_stock_ageing_data": 1, "show_dimension_wise_stock": 1}):
			with self.subTest(filters=filters):
				core_fieldnames = self.get_fieldnames(CoreStockBalanceReport, **filters)
				self.assertEqual(
					self.get_fieldnames(StockBalanceReport, **filters),
					[fieldname for fieldname in core_fieldnames if fieldname not in self.LEFT_OUT],
				)

	def test_reserved_stock_is_shown(self):
		self.assertIn("reserved_stock", self.get_fieldnames(StockBalanceReport))

	def test_the_report_is_core_s_with_a_single_item_filter(self):
		self.assertTrue(issubclass(StockBalanceReport, CoreStockBalanceReport))
		report = StockBalanceReport(
			frappe._dict(company=COMPANY, from_date=FROM_DATE, to_date=TO_DATE, item_code="A")
		)
		self.assertEqual(report.filters.item_code, ["A"])
		# the Items filter of the report sends a list, which goes to core as it is
		report = StockBalanceReport(
			frappe._dict(company=COMPANY, from_date=FROM_DATE, to_date=TO_DATE, item_code=["A", "B"])
		)
		self.assertEqual(report.filters.item_code, ["A", "B"])


# sha256 of the source of each core method in ERPNext 16.63
AGEING_PINNED = {
	"prepare_new_data": "8823ad43ac6fa0cddf5922efbb687b3134324612456eddc37da43f67558793da",
	"get_row_stock_ageing_data": "b13f1ed581e1a61b745a1c545c40c0c3c61f7e3d18a24e26ff6279c123dc9a48",
}


class TestStockBalanceApnaklubAgeingCorePins(IntegrationTestCase):
	"""prepare_new_data is core's with its ageing set aside, so a change of core's has to be reviewed."""

	def test_the_overridden_and_borrowed_ageing_methods_are_unchanged(self):
		for name, expected in AGEING_PINNED.items():
			source = inspect.getsource(getattr(CoreStockBalanceReport, name))
			digest = hashlib.sha256(source.encode()).hexdigest()
			self.assertEqual(
				digest,
				expected,
				f"CoreStockBalanceReport.{name} changed in ERPNext. Re-review prepare_new_data in "
				"stock_balance_apnaklub.py, then update this hash.",
			)

	def test_the_ageing_comes_from_the_report_s_fifo_slots(self):
		self.assertIsNot(StockBalanceReport.prepare_new_data, CoreStockBalanceReport.prepare_new_data)
		self.assertIs(
			StockBalanceReport.get_row_stock_ageing_data, CoreStockBalanceReport.get_row_stock_ageing_data
		)

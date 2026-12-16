# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Stock Balance Apnaklub reads its opening from a Completed Stock Closing Entry.

Whatever the closing path returns must equal the same report run over the full ledger (ignore_closing_balance).
Stock Closing Entry is processed in this process by running the queued job inline, so everything is rolled back
with the class. Stock ageing columns are left out of the comparisons: they may differ when a closing is used.
"""

from unittest.mock import patch

import frappe
from erpnext.stock.doctype.stock_closing_entry import stock_closing_entry as closing_module
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.report.stock_balance.stock_balance import execute as core_execute
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, getdate

from apnaklub_mobile_app.apnaklub_mobile_app.report.stock_balance_apnaklub.stock_balance_apnaklub import (
	StockBalanceReport,
	execute,
)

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
		super().setUpClass()
		frappe.set_user("Administrator")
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

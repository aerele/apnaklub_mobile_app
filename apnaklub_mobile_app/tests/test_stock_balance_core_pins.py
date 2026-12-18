# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Pin the ERPNext Stock Balance methods that Stock Balance Apnaklub borrows as class attributes.

When one of these hashes changes, re-review report/stock_balance_apnaklub/stock_balance_apnaklub.py (the opening
from Stock Closing Balance and its filters), then update the hash.
"""

import hashlib
import inspect

from erpnext.stock.report.stock_balance.stock_balance import StockBalanceReport
from frappe.tests import IntegrationTestCase

from apnaklub_mobile_app.apnaklub_mobile_app.report.stock_balance_apnaklub.stock_balance_apnaklub import (
	StockBalanceReport as ApnaklubStockBalanceReport,
)

# sha256 of each method's source in ERPNext 16.63
BORROWED_METHODS = {
	"get_entries_from_stock_closing_balance": "cc5feb058209b64ae35ea2101aeae60424fc309ca93e8730d59b4b2cb01b7728",
	"get_closing_balance_query": "73c31e4d55360005d66a0fcc418cd9c0df6e869eadc60a1900d92eb0c0d943f3",
	"apply_closing_dimension_filters": "f84ea5fab414287657f7fcff7a2336c609d1d169a1d50835983682a6383d63d8",
}


class TestStockBalanceCorePins(IntegrationTestCase):
	def test_borrowed_core_methods_are_unchanged(self):
		for name, expected in BORROWED_METHODS.items():
			source = inspect.getsource(getattr(StockBalanceReport, name))
			digest = hashlib.sha256(source.encode()).hexdigest()
			self.assertEqual(
				digest,
				expected,
				f"StockBalanceReport.{name} changed in ERPNext. Re-review stock_balance_apnaklub.py, "
				"then update this hash.",
			)

	def test_report_borrows_the_pinned_methods(self):
		for name in BORROWED_METHODS:
			self.assertIs(
				getattr(ApnaklubStockBalanceReport, name),
				getattr(StockBalanceReport, name),
				f"stock_balance_apnaklub no longer borrows {name} from core",
			)

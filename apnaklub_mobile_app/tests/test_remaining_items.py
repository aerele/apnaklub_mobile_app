"""Remaining-items lists for the handheld: barcodes are fetched once, not once per line."""

import json
from types import SimpleNamespace

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from apnaklub_mobile_app.api.purchase_order import get_remaining_purchase_order_items
from apnaklub_mobile_app.tests.test_po_budget import make_supplier_group, record_queries, set_po_budgeting

SUPPLIER = "Remaining Items Test Supplier"
ITEM_PREFIX = "REMAINING-TEST-"


class TestRemainingItems(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = frappe.db.get_value("Company", {}, "name")
		cls.warehouse = frappe.db.get_value("Warehouse", {"company": cls.company, "is_group": 0}, "name")
		if not frappe.db.exists("Supplier", SUPPLIER):
			frappe.get_doc(
				{"doctype": "Supplier", "supplier_name": SUPPLIER, "supplier_group": make_supplier_group()}
			).insert()
		for i in range(15):
			make_item(f"{ITEM_PREFIX}{i:02d}", [f"9900000000{i:03d}", f"9900000000{i:03d}X"])

	def setUp(self):
		frappe.db.savepoint("remaining_items_test")
		set_po_budgeting(False)

	def tearDown(self):
		frappe.db.rollback(save_point="remaining_items_test")

	def test_barcodes_fetched_once_whatever_the_number_of_lines(self):
		small, large = self.make_po(3), self.make_po(15)
		self.remaining_items(small)  # warm-up

		with record_queries() as small_queries:
			small_rows = self.remaining_items(small)  # noqa: F841
		with record_queries() as large_queries:
			large_rows = self.remaining_items(large)

		self.assertEqual(barcode_queries(small_queries), 1)
		self.assertEqual(barcode_queries(large_queries), 1)
		self.assertEqual(len(large_rows), 15)
		for row in large_rows:
			expected = frappe.get_all("Item Barcode", {"parent": row.item_code}, pluck="barcode")
			self.assertCountEqual(row.barcodes, expected)

	def make_po(self, lines):
		po = frappe.new_doc("Purchase Order")
		po.update(
			dict(
				company=self.company,
				supplier=SUPPLIER,
				transaction_date=nowdate(),
				schedule_date=add_days(nowdate(), 5),
			)
		)
		for i in range(lines):
			po.append(
				"items",
				{"item_code": f"{ITEM_PREFIX}{i:02d}", "qty": 1, "rate": 1, "warehouse": self.warehouse},
			)
		return po.insert().name

	def remaining_items(self, purchase_order):
		frappe.local.request = SimpleNamespace(
			data=json.dumps({"purchase_order": purchase_order}).encode(), headers={}
		)
		return get_remaining_purchase_order_items()


def barcode_queries(queries):
	return len([q for q in queries if "tabItem Barcode" in q])


def make_item(code, barcodes):
	if frappe.db.exists("Item", code):
		return
	item = frappe.get_doc(
		{
			"doctype": "Item",
			"item_code": code,
			"item_name": code,
			"item_group": "All Item Groups",
			"stock_uom": "Nos",
			"is_stock_item": 1,
			"is_sales_item": 0,  # purchase-only test item: india_compliance requires an HSN code only on sales items
		}
	)
	for barcode in barcodes:
		item.append("barcodes", {"barcode": barcode})
	item.insert()

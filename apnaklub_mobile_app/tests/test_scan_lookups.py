"""Barcode scan: matched items' Item fields are read in one query, whatever the number of matches."""

import json
from types import SimpleNamespace

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.tests import IntegrationTestCase

from apnaklub_mobile_app.api.item import get_item_detail
from apnaklub_mobile_app.tests.test_po_budget import record_queries

PREFIX = "4400000000123"


class TestScanLookups(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_production_only_fields()
		cls.parent_warehouse = frappe.db.get_value("Warehouse", {"is_group": 1}, "name")
		for i in range(6):
			make_item(f"SCAN-TEST-{i}", f"{PREFIX}{chr(65 + i)}", mrp=10 + i, pack=f"{i + 1} pc")

	def test_item_fields_read_once_for_any_number_of_matches(self):
		self.scan(f"{PREFIX}A")  # warm-up

		with record_queries() as one:
			one_match = self.scan(f"{PREFIX}A")
		with record_queries() as six:
			six_matches = self.scan(PREFIX)

		self.assertEqual(len(one_match["data"]), 1)
		self.assertEqual(len(six_matches["data"]), 6)
		self.assertEqual(item_queries(one), 1)
		self.assertEqual(item_queries(six), 1)
		self.assertCountEqual(six_matches["data"][0]["variants"]["mrp"], [10, 11, 12, 13, 14, 15])

	def scan(self, barcode):
		frappe.local.request = SimpleNamespace(
			data=json.dumps({"barcode": barcode, "parent_warehouse": self.parent_warehouse}).encode(),
			headers={},
		)
		return get_item_detail()


def item_queries(queries):
	"""Queries reading the Item table itself (not Item Barcode or other tables)."""
	return len([q for q in queries if "from `tabitem`" in " ".join(q.lower().split())])


def ensure_production_only_fields():
	"""Fields the scan endpoint reads that exist only on the production site, not in this repo."""
	fields = {
		"Item": [
			dict(fieldname="mrp", label="MRP", fieldtype="Currency"),
			dict(fieldname="freebie_article", label="Freebie Article", fieldtype="Data"),
			dict(fieldname="parent_name", label="Parent Name", fieldtype="Data"),
			dict(fieldname="has_mfg_code", label="Has Mfg Code", fieldtype="Check"),
		],
		"Batch": [
			dict(fieldname="mfg_code", label="Mfg Code", fieldtype="Data"),
			dict(
				fieldname="created_through_mobile_app", label="Created Through Mobile App", fieldtype="Check"
			),
		],
	}
	missing = {
		dt: [f for f in fs if not frappe.get_meta(dt).has_field(f["fieldname"])] for dt, fs in fields.items()
	}
	if any(missing.values()):
		create_custom_fields(missing)


def make_item(code, barcode, mrp, pack):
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
			"mrp": mrp,
			"freebie_article": pack,
			"is_sales_item": 0,  # purchase-only test item: india_compliance requires an HSN code only on sales items
		}
	)
	item.append("barcodes", {"barcode": barcode})
	item.insert()

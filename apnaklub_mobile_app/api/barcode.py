import frappe
from frappe.query_builder import Criterion


def get_variant_item_codes(barcodes):
	"""Items with a barcode starting with the first 13 characters of any of these barcodes."""
	prefixes = [barcode[0:13] for barcode in barcodes if barcode]
	if not prefixes:
		return []

	item_barcode = frappe.qb.DocType("Item Barcode")
	return (
		frappe.qb.from_(item_barcode)
		.select(item_barcode.parent)
		.where(Criterion.any([item_barcode.barcode.like(f"{prefix}%") for prefix in prefixes]))
		.run(pluck=True)
	)


def get_variants(barcodes):
	"""Pack sizes and MRPs of the items whose barcode shares a 13-character prefix with these barcodes."""
	item_codes = get_variant_item_codes(barcodes)
	values = get_item_values(item_codes, ["freebie_article", "mrp"])
	return {
		"pack": {values.get(code, {}).get("freebie_article") for code in item_codes},
		"mrp": {values.get(code, {}).get("mrp") for code in item_codes},
	}


def get_item_values(item_codes, fields):
	"""Item fields for many items in one query, keyed by item code.

	No permission check, like the frappe.db.get_value calls this replaces.
	"""
	item_codes = list(set(item_codes))
	if not item_codes:
		return {}
	return {
		row.name: row
		for row in frappe.get_all("Item", filters={"name": ["in", item_codes]}, fields=["name", *fields])
	}

import json

import frappe
from frappe import _

from apnaklub_mobile_app.api.barcode import get_item_values
from apnaklub_mobile_app.api.warehouse import get_barcode_map, get_batch_qty


@frappe.whitelist()
def get_item_detail():
	frappe.has_permission("Item", "read", throw=True)
	request_data = json.loads(frappe.request.data)
	if not request_data.get("barcode"):
		frappe.throw(_("Please select barcode to get data."))
	if not request_data.get("parent_warehouse"):
		frappe.throw(_("Please define parent warehouse."))

	parent_warehouse = request_data.get("parent_warehouse")
	barcode = request_data.get("barcode")

	item_barcode = frappe.qb.DocType("Item Barcode")
	items = (
		frappe.qb.from_(item_barcode)
		.select(item_barcode.parent)
		.where(item_barcode.barcode.like(f"{barcode}%"))
		.run(as_dict=True)
	)
	if not items:
		frappe.throw(_("Item not found."))
	items = [item["parent"] for item in items]
	data = []
	# All matched items' fields and barcodes in one query each, instead of several per item.
	details = get_item_values(
		items, ["item_name", "item_code", "has_mfg_code", "parent_name", "mrp", "freebie_article"]
	)
	barcode_map = get_barcode_map(items)
	variants = {
		"pack": {details[item].freebie_article for item in items},
		"mrp": {details[item].mrp for item in items},
	}
	for item in items:
		d = details[item]
		name, item_name, item_code, has_mfg_code, parent_name, item_mrp, freebie_article = (
			d.name,
			d.item_name,
			d.item_code,
			d.has_mfg_code,
			d.parent_name,
			d.mrp,
			d.freebie_article,
		)
		# bin_data = get_bin_qty(item_code=item_doc.name)
		# warehouses = {}
		# for d in bin_data:
		# 	warehouses.update({
		# 		'warehouse': d.warehouse,
		# 		'warehouse_name': frappe.db.get_value("Warehouse",d.warehouse,'warehouse_name'),
		# 		'actual_qty': d.actual_qty
		# 	})
		data.append(
			{
				"item_name": item_name,
				"item_code": item_code,
				"has_mfg_code": has_mfg_code,
				"parent_name": parent_name,
				"barcodes": barcode_map.get(item_code, []),
				"mrp": item_mrp,
				"freebie_article": freebie_article,
				"variants": variants,
				"batches": [get_batch_qty(item_code=name, parent_warehouse=parent_warehouse)],
			}
		)
	return {"items": items, "data": data}

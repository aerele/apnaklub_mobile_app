import json

import frappe
from frappe import _
from frappe.query_builder import Order

from apnaklub_mobile_app.api.barcode import get_variants
from apnaklub_mobile_app.api.warehouse import get_barcode_map, get_batch_qty


@frappe.whitelist()
def get_purchase_orders():
	frappe.has_permission("Purchase Order", "read", throw=True)
	po = frappe.qb.DocType("Purchase Order")
	query = (
		frappe.qb.from_(po)
		.select(
			po.name,
			po.transaction_date,
			po.supplier,
			po.total_qty_count,
			po.total_received_count,
			po.pr_submitted_count,
			po.submitted_mobile,
		)
		.where((po.docstatus == 1) & (po.status != "Closed") & (po.status != "To Bill"))
		.orderby(po.name, order=Order.desc)
	)
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		if "parent_warehouse" in request_data:
			lft, rgt = frappe.db.get_value("Warehouse", request_data.get("parent_warehouse"), ["lft", "rgt"])
			warehouses = frappe.get_list(
				"Warehouse", filters={"lft": [">=", lft], "rgt": ["<=", rgt], "is_group": 0}, pluck="name"
			)
			# No leaf warehouse under the parent means no PO can match.
			if not warehouses:
				return {"count": 0, "data": []}
			query = query.where(po.set_warehouse.isin(warehouses))
		if "supplier" in request_data:
			query = query.where(po.supplier.like(f"%{request_data.get('supplier')}%"))
		if "purchase_order" in request_data:
			query = query.where(po.name.like(f"%{request_data.get('purchase_order')}%"))

	data = query.run(as_dict=True)
	return {"count": len(data), "data": data}


@frappe.whitelist()
def get_remaining_purchase_order_items():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_purchase_order(request_data)
		poi = frappe.qb.DocType("Purchase Order Item")
		data = (
			frappe.qb.from_(poi)
			.select(
				poi.name,
				poi.item_code,
				poi.item_name,
				poi.qty,
				poi.received_qty_saved,
				poi.received_qty,
				poi.mrp,
				poi.skipped,
				poi.freebie_article,
				poi.has_mfg_code,
			)
			.where(
				((poi.received_qty_saved + poi.received_qty) < poi.qty)
				& (poi.skipped == 0)
				& (poi.docstatus != 2)
				& (poi.parent == request_data.get("purchase_order"))
			)
			.orderby(poi.idx)
			.run(as_dict=True)
		)
		barcode_map = get_barcode_map([row.item_code for row in data])  # all lines' barcodes in one query
		for row in data:
			row.update({"barcodes": barcode_map.get(row.item_code, [])})
		return data


@frappe.whitelist()
def get_skipped_purchase_order_items():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_purchase_order(request_data)
		data = frappe.get_list(
			"Purchase Order Item",
			filters={"skipped": 1, "docstatus": ["!=", 2], "parent": request_data.get("purchase_order")},
			fields=["name", "item_code", "item_name", "qty", "received_qty", "mrp", "skipped"],
			order_by="idx",
			parent_doctype="Purchase Order",
		)
		return data


@frappe.whitelist()
def get_po_item_detail():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_purchase_order(request_data)
		validate_purchase_order_item(request_data)

		po = request_data.get("purchase_order")
		po_item = request_data.get("purchase_order_item")

		if not request_data.get("parent_warehouse"):
			frappe.throw(_("Please define parent warehouse."))
		parent_warehouse = request_data.get("parent_warehouse")

		po_detail = get_po_detail(po, po_item)

		item_code = frappe.db.get_value("Purchase Order Item", po_item, "item_code")

		item_barcodes = frappe.get_list(
			"Item Barcode", {"parent": item_code}, pluck="barcode", parent_doctype="Item"
		)
		variants = get_variants(item_barcodes)

		uoms = frappe.get_list(
			"UOM Conversion Detail",
			{"parent": item_code},
			["idx", "uom", "weight", "conversion_factor"],
			order_by="idx",
			parent_doctype="Item",
		)
		data = []
		if po_detail:
			data = po_detail[0].update(
				{
					"barcodes": item_barcodes,
					"variants": variants,
					"uoms": uoms,
					"batches": [get_batch_qty(item_code=item_code, parent_warehouse=parent_warehouse)],
					#'warehouses': [frappe.db.get_value("Purchase Order Item",po_item,'warehouse')]
				}
			)
		return data


@frappe.whitelist()
def update_po_item():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_purchase_order_item(request_data)
		validate_parent_purchase_order(request_data)
		if "skipped" not in request_data:
			frappe.throw(_("Please define skipped value."))
		frappe.db.set_value(
			"Purchase Order Item",
			request_data.get("purchase_order_item"),
			"skipped",
			request_data.get("skipped"),
		)
		return {
			"msg": "Purchase Order Item updated",
			"name": request_data.get("purchase_order_item"),
			"skipped": request_data.get("skipped"),
		}


def get_po_detail(po, po_item):
	purchase_order = frappe.qb.DocType("Purchase Order")
	poi = frappe.qb.DocType("Purchase Order Item")
	item = frappe.qb.DocType("Item")
	# Both mrp columns are selected, as before; as_dict keeps the last one (Item.mrp).
	return (
		frappe.qb.from_(purchase_order)
		.left_join(poi)
		.on(poi.parent == purchase_order.name)
		.left_join(item)
		.on(item.name == poi.item_code)
		.select(
			purchase_order.name,
			purchase_order.supplier,
			item.has_mfg_code,
			purchase_order.total_qty_count,
			purchase_order.total_received_count,
			purchase_order.pr_submitted_count,
			poi.name.as_("purchase_order_item"),
			poi.item_code,
			poi.item_name,
			poi.qty,
			poi.mrp,
			poi.received_qty_saved,
			poi.received_qty,
			item.mrp,
			item.freebie_article,
			item.shelf_life_in_days,
		)
		.where((purchase_order.name == po) & (poi.name == po_item))
		.run(as_dict=True)
	)


def validate_purchase_order(request_data):
	if not request_data.get("purchase_order"):
		frappe.throw(_("Select Purchase Order to get items."))
	if not frappe.db.exists("Purchase Order", request_data.get("purchase_order")):
		frappe.throw(_("Purchase Order {} not exists.").format(request_data.get("purchase_order")))
	if not frappe.has_permission(
		"Purchase Order", "read", request_data.get("purchase_order")
	) or not frappe.has_permission("Purchase Order", "write", request_data.get("purchase_order")):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if frappe.db.get_value("Purchase Order", request_data.get("purchase_order"), "docstatus") == 2:
		frappe.throw(_("Purchase Order {} is Cancelled.").format(request_data.get("purchase_order")))


def validate_parent_purchase_order(request_data):
	"""Access check on the Purchase Order that owns the requested line."""
	purchase_order = frappe.db.get_value(
		"Purchase Order Item", request_data.get("purchase_order_item"), "parent"
	)
	validate_purchase_order({"purchase_order": purchase_order})


def validate_purchase_order_item(request_data):
	if not request_data.get("purchase_order_item"):
		frappe.throw(_("Select Purchase Order Item to get details."))
	if not frappe.db.exists("Purchase Order Item", request_data.get("purchase_order_item")):
		frappe.throw(_("Purchase Order Item {} not exists.").format(request_data.get("purchase_order_item")))

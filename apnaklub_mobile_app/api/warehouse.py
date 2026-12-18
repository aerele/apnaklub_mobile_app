import json

import frappe
from frappe import _
from frappe.query_builder import Criterion
from frappe.query_builder.functions import Sum
from frappe.utils import today


@frappe.whitelist()
def get_child_warehouse():
	frappe.has_permission("Warehouse", "read", throw=True)
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_warehouse(request_data)
		warehouse = request_data.get("warehouse")
		lft, rgt = frappe.db.get_value("Warehouse", warehouse, ["lft", "rgt"])
		wh = frappe.qb.DocType("Warehouse")
		child_warehouse_list = (
			frappe.qb.from_(wh)
			.select(wh.name, wh.warehouse_name)
			.where((wh.lft >= lft) & (wh.rgt <= rgt) & (wh.is_group == 0) & (wh.disabled == 0))
			.run(as_dict=True)
		)
		data = {
			"name": warehouse,
			"warehouse_name": frappe.db.get_value("Warehouse", warehouse, "warehouse_name"),
			"child_warehouses": child_warehouse_list,
		}
		return data


@frappe.whitelist()
def get_warehouse_detail():
	frappe.has_permission("Warehouse", "read", throw=True)
	request_data = json.loads(frappe.request.data)
	validate_warehouse(request_data)
	warehouse = request_data.get("warehouse")
	if not request_data.get("parent_warehouse"):
		frappe.throw(_("Please define parent warehouse."))

	parent_warehouse = request_data.get("parent_warehouse")

	bin_data = get_bin_qty(warehouse=warehouse)
	if not bin_data:
		return []

	# Fetch item data for all items up front. Batches stay per item: batches in the same
	# warehouse have no defined order, and one query per item keeps it as it was.
	item_codes = list({d.item_code for d in bin_data})
	barcode_map = get_barcode_map(item_codes)
	variant_map = get_variant_map(barcode_map)
	item_map = get_item_map(item_codes)

	data = []
	for d in bin_data:
		item = item_map[d.item_code]
		data.append(
			{
				"warehouse": warehouse,
				"warehouse_name": d.warehouse_name,
				"actual_qty": d.actual_qty,
				"item_name": item.item_name,
				"item_code": item.item_code,
				"parent_name": item.parent_name,
				"mrp": item.mrp,
				"freebie_article": item.freebie_article,
				"barcodes": barcode_map.get(item.item_code, []),
				"variants": variant_map.get(item.item_code),
				"batches": [get_batch_qty(item_code=item.name, parent_warehouse=parent_warehouse)],
				"warehouse_batches": [get_batch_qty(item_code=item.name, warehouse=warehouse)],
			}
		)
	return data


def validate_warehouse(request_data):
	warehouse = request_data.get("warehouse")
	if not warehouse:
		frappe.throw(_("Please define warehouse."))
	if not frappe.db.exists("Warehouse", warehouse):
		frappe.throw(_("Warehouse {0} not exists.").format(warehouse))


def get_bin_qty(item_code=None, warehouse=None, parent_warehouse=None):
	bin_table = frappe.qb.DocType("Bin")
	wh = frappe.qb.DocType("Warehouse")
	return (
		frappe.qb.from_(bin_table)
		.left_join(wh)
		.on(wh.name == bin_table.warehouse)
		.select(bin_table.item_code, bin_table.warehouse, wh.warehouse_name, bin_table.actual_qty)
		.where(
			Criterion.all(
				[
					bin_table.actual_qty > 0,
					*get_stock_filters(bin_table, wh, item_code, warehouse, parent_warehouse),
				]
			)
		)
		.run(as_dict=True)
	)


def get_batch_qty(item_code=None, warehouse=None, parent_warehouse=None):
	"""Returns batch actual qty if warehouse is passed,
	        or returns dict of qty by warehouse if warehouse is None
	The user must pass either batch_no or batch_no + warehouse or item_code + warehouse
	:param batch_no: Optional - give qty for this batch no
	:param warehouse: Optional - give qty for this warehouse
	:param item_code: Optional - give qty for this item"""

	# sle = frappe.qb.DocType("Stock Ledger Entry")
	# batch = frappe.qb.DocType("Batch")

	# out = 0
	# if batch_no and warehouse:
	# 	query = (
	# 		frappe.qb.from_(sle)
	# 		.select(Sum(sle.actual_qty))
	# 		.where((sle.is_cancelled == 0) & (sle.warehouse == warehouse) & (sle.batch_no == batch_no))
	# 	)

	# 	if posting_date:
	# 		if posting_time is None:
	# 			posting_time = nowtime()

	# 		query = query.where(
	# 			CombineDatetime(sle.posting_date, sle.posting_time)
	# 			<= CombineDatetime(posting_date, posting_time)
	# 		)

	# 	out = query.run(as_list=True)[0][0] or 0

	# if batch_no and not warehouse:
	# 	out = (
	# 		frappe.qb.from_(sle)
	# 		.select(sle.warehouse, Sum(sle.actual_qty).as_("qty"))
	# 		.where((sle.is_cancelled == 0) & (sle.batch_no == batch_no))
	# 		.groupby(sle.warehouse)
	# 	).run(as_dict=True)

	# if not batch_no and item_code and warehouse:
	# 	out = (
	# 		frappe.qb.from_(sle)
	# 		.left_join(batch)
	# 		.on(sle.batch_no == batch.name)
	# 		.select(batch.item, sle.batch_no, Sum(sle.actual_qty).as_("qty"),)
	# 		.where((sle.is_cancelled == 0) & (sle.item_code == item_code) & (sle.warehouse == warehouse))
	# 		.groupby(sle.batch_no)
	# 	).run(as_dict=True)

	sle = frappe.qb.DocType("Stock Ledger Entry")
	# v16 keeps the batch and its qty on the Serial and Batch Bundle rows, not on the ledger entry
	batch_entry = frappe.qb.DocType("Serial and Batch Entry")
	batch = frappe.qb.DocType("Batch")
	wh = frappe.qb.DocType("Warehouse")
	# the site's date, as core's batch picking uses: the database server's date can be a day apart
	conditions = [sle.is_cancelled == 0, batch.expiry_date >= today(), wh.disabled == 0]
	return (
		frappe.qb.from_(sle)
		.inner_join(batch_entry)
		.on(batch_entry.parent == sle.serial_and_batch_bundle)
		.left_join(batch)
		.on(batch.name == batch_entry.batch_no)
		.left_join(wh)
		.on(wh.name == sle.warehouse)
		.select(
			sle.item_code,
			batch.name,
			sle.warehouse,
			wh.warehouse_name,
			Sum(batch_entry.qty).as_("batch_qty"),
			batch.manufacturing_date,
			batch.expiry_date,
			batch.mfg_code,
			batch.created_through_mobile_app,
		)
		.where(
			Criterion.all([*conditions, *get_stock_filters(sle, wh, item_code, warehouse, parent_warehouse)])
		)
		.groupby(batch_entry.batch_no, sle.warehouse)
		.having(Sum(batch_entry.qty) > 0)
		.orderby(wh.name)
		.run(as_dict=True)
	)


def get_stock_filters(table, wh, item_code=None, warehouse=None, parent_warehouse=None):
	"""Query Builder conditions shared by the Bin and batch queries."""
	conditions = []
	if item_code:
		conditions.append(table.item_code == item_code)
	if warehouse:
		conditions.append(table.warehouse == warehouse)
	if parent_warehouse:
		lft, rgt = frappe.db.get_value("Warehouse", parent_warehouse, ["lft", "rgt"])
		conditions.extend([wh.lft >= lft, wh.rgt <= rgt, wh.is_group == 0])
	return conditions


def get_barcode_map(item_codes):
	"""Barcodes per item, in the same order a per-item get_all returns them."""
	if not item_codes:
		return {}
	barcode_map = {}
	for row in frappe.get_list(
		"Item Barcode",
		filters={"parent": ["in", item_codes]},
		fields=["parent", "barcode"],
		parent_doctype="Item",
	):
		barcode_map.setdefault(row.parent, []).append(row.barcode)
	return barcode_map


def get_variant_map(barcode_map):
	"""For each item, pack sizes and MRPs of items sharing a 13-digit barcode prefix."""
	prefixes_by_item = {
		item_code: {barcode[0:13] for barcode in barcodes if barcode}
		for item_code, barcodes in barcode_map.items()
	}
	all_prefixes = sorted(set().union(*prefixes_by_item.values()))
	if not all_prefixes:
		return {}

	# Let the database do the LIKE match, so matching rules stay exactly as before.
	prefix_table = " union all ".join(["select %s as prefix"] * len(all_prefixes))
	parents_by_prefix = {}
	for prefix, parent in frappe.db.sql(
		f"""select p.prefix, ib.parent
			from ({prefix_table}) as p
			join `tabItem Barcode` as ib on ib.barcode like concat(p.prefix, '%%')""",
		all_prefixes,
	):
		parents_by_prefix.setdefault(prefix, set()).add(parent)

	variant_parents = set().union(*parents_by_prefix.values())
	variant_items = get_item_map(list(variant_parents), fields=["name", "freebie_article", "mrp"])

	variant_map = {}
	for item_code, prefixes in prefixes_by_item.items():
		if not prefixes:
			continue
		parents = set().union(*(parents_by_prefix.get(prefix, set()) for prefix in prefixes))
		variant_map[item_code] = {
			"pack": {variant_items.get(parent, {}).get("freebie_article") for parent in parents},
			"mrp": {variant_items.get(parent, {}).get("mrp") for parent in parents},
		}
	return variant_map


def get_item_map(item_codes, fields=None):
	if not item_codes:
		return {}
	fields = fields or ["name", "item_name", "item_code", "parent_name", "mrp", "freebie_article"]
	return {
		item.name: item
		for item in frappe.get_list("Item", filters={"name": ["in", item_codes]}, fields=fields)
	}

import json

import frappe
from frappe import _
from frappe.query_builder.functions import Sum

from apnaklub_mobile_app.api.barcode import get_variants


@frappe.whitelist()
def get_pick_list():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		if not request_data.get("parent_warehouse"):
			frappe.throw(_("Please define parent warehouse."))
		filters = [["docstatus", "=", 0]]
		lft, rgt = frappe.db.get_value("Warehouse", request_data.get("parent_warehouse"), ["lft", "rgt"])
		warehouses = frappe.get_all(
			"Warehouse", filters={"lft": [">=", lft], "rgt": ["<=", rgt], "is_group": 1}, pluck="name"
		)
		filters.append(["parent_warehouse", "in", warehouses])
		pick_list_data = frappe.get_list(
			"Pick List",
			filters=filters,
			fields=["name", "total_item_count", "total_picked_item_count", "order_id"],
			order_by="name asc",
		)
		data = {"count": len(pick_list_data)}
		data.update({"data": pick_list_data})
		return data


@frappe.whitelist()
def get_pick_list_items():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		check_pick_list_validation(request_data)

		pli = frappe.qb.DocType("Pick List Item")
		warehouse = frappe.qb.DocType("Warehouse")
		batch = frappe.qb.DocType("Batch")
		data = (
			frappe.qb.from_(pli)
			.left_join(warehouse)
			.on(warehouse.name == pli.warehouse)
			.left_join(batch)
			.on(batch.name == pli.batch_no)
			.select(
				pli.idx,
				pli.item_code,
				pli.item_name,
				pli.warehouse,
				warehouse.warehouse_name,
				Sum(pli.qty).as_("qty"),
				Sum(pli.picked_qty).as_("picked_qty"),
				pli.skipped,
				pli.batch_no,
				pli.batch_expiry_date,
				batch.mfg_code,
				batch.created_through_mobile_app,
				pli.main_item_code,
			)
			.where(pli.parent == request_data.get("name"))
			.groupby(pli.item_code, pli.main_item_code, pli.warehouse)
			.orderby(pli.warehouse)
			.orderby(pli.item_code)
			.run(as_dict=True)
		)

		return data


@frappe.whitelist()
def get_pick_list_item_details():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		check_pick_list_validation(request_data)
		check_pick_list_item_warehouse_validation(request_data)

		pick_list_name, docstatus, order_id = frappe.db.get_value(
			"Pick List", request_data.get("name"), ["name", "docstatus", "order_id"]
		)

		name, item_name, item_code, item_mrp, freebie_article = frappe.db.get_value(
			"Item",
			request_data.get("item_code"),
			["name", "item_name", "item_code", "mrp", "freebie_article"],
		)

		status_dict = {0: "Draft", 1: "Submitted", 2: "Cancelled"}

		picked_qty, qty = frappe.db.get_value(
			"Pick List Item",
			{
				"parent": pick_list_name,
				"item_code": name,
				"warehouse": request_data.get("warehouse"),
				"main_item_code": request_data.get("main_item_code"),
			},
			[{"SUM": "picked_qty"}, {"SUM": "qty"}],
		)

		batches = get_pick_list_batches(
			pick_list_name, name, request_data.get("warehouse"), request_data.get("main_item_code")
		)

		item_barcodes = frappe.get_list(
			"Item Barcode", {"parent": name}, pluck="barcode", parent_doctype="Item"
		)
		variants = get_variants(item_barcodes)
		data = {
			"name": pick_list_name,
			"order_id": order_id,
			"status": status_dict[docstatus],
			"item_code": item_code,
			"item_name": item_name,
			"pack": freebie_article,
			"mrp": item_mrp,
			"warehouse": request_data.get("warehouse"),
			"warehouse_name": frappe.db.get_value(
				"Warehouse", request_data.get("warehouse"), "warehouse_name"
			),
			"picked_qty": picked_qty,
			"qty": qty,
			"barcodes": item_barcodes,
			"batches": batches,
			"variants": variants,
		}
		return data


@frappe.whitelist()
def update_pick_list_item():
	if frappe.request.data:
		response = dict()  # noqa: F841
		request_data = json.loads(frappe.request.data)
		check_pick_list_validation(request_data)
		check_pick_list_item_warehouse_validation(request_data)

		if frappe.db.get_value("Pick List", request_data.get("name"), "docstatus") == 1:
			frappe.throw(_("Pick List {} is submitted.").format(request_data.get("name")))

		item_filters = {
			"parent": request_data.get("name"),
			"item_code": request_data.get("item_code"),
			"warehouse": request_data.get("warehouse"),
		}
		main_item_code = request_data.get("main_item_code")

		if main_item_code:
			item_filters["main_item_code"] = main_item_code

		pick_list_rows = frappe.get_list(
			"Pick List Item",
			filters=item_filters,
			fields=["name", "qty"],
			order_by="idx",
			parent_doctype="Pick List",
		)
		pick_list_item = [row.name for row in pick_list_rows]
		if not pick_list_item:
			return {"status": "Error", "message": "Pick List Item not found."}

		if "skipped" in request_data:
			frappe.db.set_value(
				"Pick List Item",
				{"name": ["in", pick_list_item]},
				"skipped",
				request_data.get("skipped"),
			)

		doc = frappe.get_doc(
			"Pick List", request_data.get("name")
		)  # Getting parent doc bcz we want to calculate total count which function is written on validate

		update_logs = []
		if "picked_qty" in request_data:
			update_logs = distribute_picked_qty(pick_list_rows, request_data.get("picked_qty"))

			doc.reload()
			doc.api_call_count += 1
			update_logs.append(f"updated api_call_count {doc.api_call_count}")
			doc.save()
			return {
				"status": "Success",
				"message": "Pick List Updated",
				"update_logs": json.dumps(update_logs),
			}


@frappe.whitelist()
def update_bulk_pick_list_item():
	if frappe.request.data:
		response = dict()  # noqa: F841
		request_data = json.loads(frappe.request.data)

		# Validate that items array is provided
		if not request_data.get("items") or not isinstance(request_data.get("items"), list):
			frappe.throw(_("Please provide 'items' array with pick list items to update."))

		items = request_data.get("items")
		if not items:
			return {"status": "Error", "message": "No items provided for bulk update."}

		# Validate all items have required fields
		for item in items:
			if not item.get("name"):
				frappe.throw(_("Pick list name is required for all items."))
			if not item.get("item_code"):
				frappe.throw(_("Item code is required for all items."))
			if not item.get("warehouse"):
				frappe.throw(_("Warehouse is required for all items."))

		# Group items by pick list name for efficient processing
		pick_lists = {}
		for item in items:
			pick_list_name = item.get("name")
			if pick_list_name not in pick_lists:
				pick_lists[pick_list_name] = []
			pick_lists[pick_list_name].append(item)

		update_results = []

		# Check every Item and Warehouse in the request with one query each.
		existing_items = get_existing("Item", [item.get("item_code") for item in items])
		existing_warehouses = get_existing("Warehouse", [item.get("warehouse") for item in items])

		# Process each pick list
		for pick_list_name, pick_list_items in pick_lists.items():
			try:
				# Validate pick list
				check_pick_list_validation({"name": pick_list_name})

				# Check if pick list is submitted
				if frappe.db.get_value("Pick List", pick_list_name, "docstatus") == 1:
					update_results.append(
						{
							"pick_list": pick_list_name,
							"status": "Error",
							"message": f"Pick List {pick_list_name} is submitted.",
						}
					)
					continue

				# Get pick list document for updating
				doc = frappe.get_doc("Pick List", pick_list_name)

				# Rows for every item of this Pick List in one query.
				rows_by_item = get_rows_for_items(pick_list_name, pick_list_items)

				# Process each item in the pick list
				for item_index, item_data in enumerate(pick_list_items):
					try:
						# Validate item and warehouse
						check_item_and_warehouse(item_data, existing_items, existing_warehouses)

						pick_list_rows = rows_by_item.get(item_index, [])
						pick_list_item_names = [row.name for row in pick_list_rows]

						if not pick_list_item_names:
							update_results.append(
								{
									"pick_list": pick_list_name,
									"item_code": item_data.get("item_code"),
									"warehouse": item_data.get("warehouse"),
									"status": "Error",
									"message": "Pick List Item not found.",
								}
							)
							continue

						# Update skipped status if provided
						if "skipped" in item_data:
							frappe.db.set_value(
								"Pick List Item",
								{"name": ["in", pick_list_item_names]},
								"skipped",
								item_data.get("skipped"),
							)

						# Update picked quantity if provided
						if "picked_qty" in item_data:
							distribute_picked_qty(pick_list_rows, item_data.get("picked_qty"))

						update_results.append(
							{
								"pick_list": pick_list_name,
								"item_code": item_data.get("item_code"),
								"warehouse": item_data.get("warehouse"),
								"status": "Success",
								"message": "Item updated successfully",
							}
						)

					except Exception as e:
						update_results.append(
							{
								"pick_list": pick_list_name,
								"item_code": item_data.get("item_code"),
								"warehouse": item_data.get("warehouse"),
								"status": "Error",
								"message": str(e),
							}
						)

				# Update pick list document
				doc.reload()
				doc.api_call_count += 1
				doc.save()

			except Exception as e:
				update_results.append({"pick_list": pick_list_name, "status": "Error", "message": str(e)})

		# Count successes and failures
		success_count = len([r for r in update_results if r.get("status") == "Success"])
		error_count = len([r for r in update_results if r.get("status") == "Error"])

		return {
			"status": "Success" if error_count == 0 else "Partial Success",
			"message": f"Bulk update completed. {success_count} successful, {error_count} failed.",
			"results": update_results,
			"summary": {"total_items": len(items), "successful": success_count, "failed": error_count},
		}


def get_pick_list_batches(pick_list_name, item_code, warehouse, main_item_code):
	pli = frappe.qb.DocType("Pick List Item")
	batch = frappe.qb.DocType("Batch")
	query = (
		frappe.qb.from_(pli)
		.left_join(batch)
		.on(batch.name == pli.batch_no)
		.select(pli.batch_no, pli.qty, batch.expiry_date, batch.created_through_mobile_app)
		.where((pli.parent == pick_list_name) & (pli.item_code == item_code) & (pli.warehouse == warehouse))
	)
	# A missing main_item_code means "any", as before.
	if main_item_code is not None:
		query = query.where(pli.main_item_code == main_item_code)
	return query.run(as_dict=True)


def check_pick_list_validation(request_data):
	if not request_data.get("name"):
		frappe.throw(_("Please define pick list name."))
	if not frappe.db.exists("Pick List", request_data.get("name")):
		frappe.throw(_("Pick List {} not exists.").format(request_data.get("name")))
	if frappe.db.get_value("Pick List", request_data.get("name"), "docstatus") == 2:
		frappe.throw(_("Pick List {} is Cancelled.").format(request_data.get("name")))
	if not frappe.has_permission("Pick List", "read", request_data.get("name")) or not frappe.has_permission(
		"Pick List", "write", request_data.get("name")
	):
		frappe.throw(_("Not permitted"), frappe.PermissionError)


def check_pick_list_item_warehouse_validation(request_data):
	if not request_data.get("item_code"):
		frappe.throw(_("Define item code to get details"))
	if not frappe.db.exists("Item", request_data.get("item_code")):
		frappe.throw(_("Item {} not exists.").format(request_data.get("item_code")))

	if not request_data.get("warehouse"):
		frappe.throw(_("Define warehouse to get details"))
	if not frappe.db.exists("Warehouse", request_data.get("warehouse")):
		frappe.throw(_("Warehouse {} not exists.").format(request_data.get("warehouse")))


def distribute_picked_qty(rows, picked_qty):
	"""Fill picked_qty into rows (dicts with name and qty, in idx order); returns log lines.

	Qty comes with the rows, so this needs no read per row, and only rows that get
	a non-zero value are written after the reset.
	"""
	frappe.db.set_value("Pick List Item", {"name": ["in", [row.name for row in rows]]}, "picked_qty", 0)

	logs = []
	for row in rows:
		logs.append(f"updating {row.name}. child_qty: {row.qty}. picked_qty: {picked_qty}")
		row_picked_qty = row.qty if row.qty <= picked_qty else picked_qty
		if row_picked_qty:
			frappe.db.set_value("Pick List Item", row.name, "picked_qty", row_picked_qty)
		picked_qty -= row_picked_qty

		if picked_qty <= 0:
			logs.append(f"breaking at {row.name}")
			break

	return logs


def get_existing(doctype, names):
	"""The requested names that exist, compared the way the database compares them (as frappe.db.exists does)."""
	names = list({name for name in names if name})
	if not names:
		return set()
	requested = " union all ".join(["select %s as v"] * len(names))
	return {
		row[0]
		for row in frappe.db.sql(
			f"select r.v from ({requested}) as r where exists (select 1 from `tab{doctype}` t where t.name = r.v)",
			names,
		)
	}


def check_item_and_warehouse(item_data, existing_items, existing_warehouses):
	"""Same checks and messages as check_pick_list_item_warehouse_validation, using pre-fetched names."""
	if not item_data.get("item_code"):
		frappe.throw(_("Define item code to get details"))
	if item_data.get("item_code") not in existing_items:
		frappe.throw(_("Item {} not exists.").format(item_data.get("item_code")))

	if not item_data.get("warehouse"):
		frappe.throw(_("Define warehouse to get details"))
	if item_data.get("warehouse") not in existing_warehouses:
		frappe.throw(_("Warehouse {} not exists.").format(item_data.get("warehouse")))


def get_rows_for_items(pick_list_name, items):
	"""Rows (name, qty) for each requested item, keyed by its position in items.

	Same filter as the old per-item query (item code, warehouse, and bundle code if sent),
	run by the database for all items at once, so text is matched exactly as before.
	"""
	if not items:
		return {}
	requested = " union all ".join(["select %s as k, %s as code, %s as wh, %s as main"] * len(items))
	values = []
	for k, item in enumerate(items):
		values += [k, item.get("item_code"), item.get("warehouse"), item.get("main_item_code") or ""]
	values.append(pick_list_name)

	rows_by_item = {}
	for row in frappe.db.sql(
		f"""select r.k, t.name, t.qty
			from ({requested}) as r
			join `tabPick List Item` as t
				on t.parent = %s and t.item_code = r.code and t.warehouse = r.wh
				and (r.main = '' or t.main_item_code = r.main)
			order by r.k, t.idx""",
		values,
		as_dict=True,
	):
		rows_by_item.setdefault(row.k, []).append(frappe._dict(name=row.name, qty=row.qty))
	return rows_by_item

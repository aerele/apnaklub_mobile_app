import frappe
import json
from frappe import _


@frappe.whitelist()
def get_pick_list():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		if not request_data.get("parent_warehouse"):
			frappe.throw("Please define parent warehouse.")
		filters = [["docstatus", "=", 0]]
		lft, rgt = frappe.db.get_value(
			"Warehouse", request_data.get("parent_warehouse"), ["lft", "rgt"]
		)
		warehouses = frappe.db.sql_list(
			"""
			select name from `tabWarehouse`
			where lft >=%s and rgt<=%s and is_group = 1
		""",
			(lft, rgt),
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

		data = frappe.db.sql(
			f"""
			select
				pli.idx, pli.item_code, pli.item_name, pli.warehouse, w.warehouse_name, sum(pli.qty) as qty, sum(pli.picked_qty) as picked_qty,
			pli.skipped, pli.batch_no, pli.batch_expiry_date, b.mfg_code, b.created_through_mobile_app, pli.main_item_code
			from
				`tabPick List Item` as pli
			left join
				`tabWarehouse` as w on w.name = pli.warehouse
		  left join
				`tabBatch` as b on b.name = pli.batch_no
			where
				pli.parent = '{request_data.get("name")}'
			group by
				pli.item_code, pli.main_item_code, pli.warehouse
			order by
				pli.warehouse, pli.item_code
		""",
			as_dict=True,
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
			["sum(picked_qty)", "sum(qty)"],
		)

		main_item_code = request_data.get("main_item_code")
		main_item_code_batch_sql_clause = (
			f"""and main_item_code = '{request_data.get("main_item_code")}'"""
			if main_item_code is not None
			else ""
		)

		batches = frappe.db.sql(
			f"""select pli.batch_no, pli.qty, b.expiry_date, b.created_through_mobile_app from `tabPick List Item` as pli left join `tabBatch` as b on b.name = pli.batch_no where pli.parent = '{pick_list_name}' and pli.item_code = '{name}' and warehouse = '{request_data.get("warehouse")}' {main_item_code_batch_sql_clause}""",
			as_dict=True,
		)

		item_barcodes = frappe.get_all(
			"Item Barcode", {"parent": name}, pluck="barcode"
		)
		pack, mrp = [], []
		barcode_condition = " or ".join(
			"barcode like " + "'" + barcode[0:13] + "%'"
			for barcode in item_barcodes
			if barcode
		)
		if barcode_condition:
			items = frappe.db.sql(
				f"select parent from `tabItem Barcode` where {barcode_condition}",
				as_dict=True,
			)
			items = [item["parent"] for item in items]
			for item in items:
				pack.append(
					frappe.db.get_value("Item", {"name": item}, "freebie_article")
				)
				mrp.append(frappe.db.get_value("Item", {"name": item}, "mrp"))
		variants = {"pack": set(pack), "mrp": set(mrp)}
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
		response = dict()
		request_data = json.loads(frappe.request.data)
		check_pick_list_validation(request_data)
		check_pick_list_item_warehouse_validation(request_data)

		if frappe.db.get_value("Pick List", request_data.get("name"), "docstatus") == 1:
			frappe.throw("Pick List {} is submitted.".format(request_data.get("name")))

		item_filters = {
			'parent': request_data.get('name'),
			'item_code': request_data.get('item_code'),
			'warehouse': request_data.get('warehouse')
		}
		main_item_code = request_data.get('main_item_code')

		if main_item_code:
			item_filters['main_item_code'] = main_item_code

		pick_list_item = frappe.get_all(
			"Pick List Item",
			item_filters,
			pluck="name",
			order_by="idx",
		)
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
			picked_qty = request_data.get("picked_qty")
			frappe.db.set_value(
				"Pick List Item", {"name": ["in", pick_list_item]}, "picked_qty", 0
			)

			for row in pick_list_item:
				child_qty = frappe.db.get_value("Pick List Item", row, "qty")
				if child_qty <= picked_qty:
					update_logs.append(f'updating {row}. child_qty: {child_qty}. picked_qty: {picked_qty}')
					frappe.db.set_value("Pick List Item", row, "picked_qty", child_qty)
					picked_qty -= child_qty
				elif child_qty > picked_qty:
					update_logs.append(f'updating {row}. child_qty: {child_qty}. picked_qty: {picked_qty}')
					frappe.db.set_value("Pick List Item", row, "picked_qty", picked_qty)
					picked_qty -= picked_qty

				if picked_qty <= 0:
					update_logs.append(f'breaking at {row}')
					break

			doc.reload()
			doc.api_call_count += 1
			update_logs.append(f'updated api_call_count {doc.api_call_count}')
			doc.save()
			return {"status": "Success", "message": "Pick List Updated", "update_logs": json.dumps(update_logs)}


@frappe.whitelist()
def update_bulk_pick_list_item():
	if frappe.request.data:
		response = dict()
		request_data = json.loads(frappe.request.data)
		
		# Validate that items array is provided
		if not request_data.get("items") or not isinstance(request_data.get("items"), list):
			frappe.throw("Please provide 'items' array with pick list items to update.")
		
		items = request_data.get("items")
		if not items:
			return {"status": "Error", "message": "No items provided for bulk update."}
		
		# Validate all items have required fields
		for item in items:
			if not item.get("name"):
				frappe.throw("Pick list name is required for all items.")
			if not item.get("item_code"):
				frappe.throw("Item code is required for all items.")
			if not item.get("warehouse"):
				frappe.throw("Warehouse is required for all items.")
		
		# Group items by pick list name for efficient processing
		pick_lists = {}
		for item in items:
			pick_list_name = item.get("name")
			if pick_list_name not in pick_lists:
				pick_lists[pick_list_name] = []
			pick_lists[pick_list_name].append(item)
		
		update_results = []
		
		# Process each pick list
		for pick_list_name, pick_list_items in pick_lists.items():
			try:
				# Validate pick list
				check_pick_list_validation({"name": pick_list_name})
				
				# Check if pick list is submitted
				if frappe.db.get_value("Pick List", pick_list_name, "docstatus") == 1:
					update_results.append({
						"pick_list": pick_list_name,
						"status": "Error",
						"message": f"Pick List {pick_list_name} is submitted."
					})
					continue
				
				# Get pick list document for updating
				doc = frappe.get_doc("Pick List", pick_list_name)
				
				# Process each item in the pick list
				for item_data in pick_list_items:
					try:
						# Validate item and warehouse
						check_pick_list_item_warehouse_validation(item_data)
						
						# Build filters for pick list items
						item_filters = {
							'parent': pick_list_name,
							'item_code': item_data.get('item_code'),
							'warehouse': item_data.get('warehouse')
						}
						main_item_code = item_data.get('main_item_code')
						if main_item_code:
							item_filters['main_item_code'] = main_item_code
						
						# Get pick list items
						pick_list_item_names = frappe.get_all(
							"Pick List Item",
							item_filters,
							pluck="name",
							order_by="idx",
						)
						
						if not pick_list_item_names:
							update_results.append({
								"pick_list": pick_list_name,
								"item_code": item_data.get('item_code'),
								"warehouse": item_data.get('warehouse'),
								"status": "Error",
								"message": "Pick List Item not found."
							})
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
							picked_qty = item_data.get("picked_qty")
							frappe.db.set_value(
								"Pick List Item", 
								{"name": ["in", pick_list_item_names]}, 
								"picked_qty", 
								0
							)
							
							for row in pick_list_item_names:
								child_qty = frappe.db.get_value("Pick List Item", row, "qty")
								if child_qty <= picked_qty:
									frappe.db.set_value("Pick List Item", row, "picked_qty", child_qty)
									picked_qty -= child_qty
								elif child_qty > picked_qty:
									frappe.db.set_value("Pick List Item", row, "picked_qty", picked_qty)
									picked_qty -= picked_qty
								
								if picked_qty <= 0:
									break
						
						update_results.append({
							"pick_list": pick_list_name,
							"item_code": item_data.get('item_code'),
							"warehouse": item_data.get('warehouse'),
							"status": "Success",
							"message": "Item updated successfully"
						})
						
					except Exception as e:
						update_results.append({
							"pick_list": pick_list_name,
							"item_code": item_data.get('item_code'),
							"warehouse": item_data.get('warehouse'),
							"status": "Error",
							"message": str(e)
						})
				
				# Update pick list document
				doc.reload()
				doc.api_call_count += 1
				doc.save()
				
			except Exception as e:
				update_results.append({
					"pick_list": pick_list_name,
					"status": "Error",
					"message": str(e)
				})
		
		# Count successes and failures
		success_count = len([r for r in update_results if r.get("status") == "Success"])
		error_count = len([r for r in update_results if r.get("status") == "Error"])
		
		return {
			"status": "Success" if error_count == 0 else "Partial Success",
			"message": f"Bulk update completed. {success_count} successful, {error_count} failed.",
			"results": update_results,
			"summary": {
				"total_items": len(items),
				"successful": success_count,
				"failed": error_count
			}
		}


def check_pick_list_validation(request_data):
	if not request_data.get("name"):
		frappe.throw("Please define pick list name.")
	if not frappe.db.exists("Pick List", request_data.get("name")):
		frappe.throw("Pick List {} not exists.".format(request_data.get("name")))
	if frappe.db.get_value("Pick List", request_data.get("name"), "docstatus") == 2:
		frappe.throw("Pick List {} is Cancelled.".format(request_data.get("name")))
	if not frappe.has_permission(
		"Pick List", "read", request_data.get("name")
	) or not frappe.has_permission("Pick List", "write", request_data.get("name")):
		frappe.throw(_("Not permitted"), frappe.PermissionError)


def check_pick_list_item_warehouse_validation(request_data):
	if not request_data.get("item_code"):
		frappe.throw("Define item code to get details")
	if not frappe.db.exists("Item", request_data.get("item_code")):
		frappe.throw("Item {} not exists.".format(request_data.get("item_code")))

	if not request_data.get("warehouse"):
		frappe.throw("Define warehouse to get details")
	if not frappe.db.exists("Warehouse", request_data.get("warehouse")):
		frappe.throw("Warehouse {} not exists.".format(request_data.get("warehouse")))

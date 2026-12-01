import frappe
from frappe import _
import json
from apnaklub_mobile_app.api.warehouse import get_batch_qty

@frappe.whitelist()
def get_purchase_orders():
	condition = ''
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		if "parent_warehouse" in request_data:
			lft, rgt = frappe.db.get_value("Warehouse", request_data.get('parent_warehouse'), ["lft", "rgt"])
			warehouses = frappe.db.sql_list(
				"""
				select name from `tabWarehouse`
				where lft >=%s and rgt<=%s and is_group = 0
			""",
				(lft, rgt),
			)
			condition += f'and set_warehouse in {tuple(warehouses)}'
		if "supplier" in request_data:
			condition += f"and supplier like '%{request_data.get('supplier')}%'"
		
		if "purchase_order" in request_data:
			condition += f"and name like '%{request_data.get('purchase_order')}%'"

	data = frappe.db.sql(f"""
			select name, transaction_date, supplier, total_qty_count, total_received_count, pr_submitted_count, submitted_mobile 
			from `tabPurchase Order` 
			where  docstatus = 1 and (status != 'Closed' and status != 'To Bill') {condition}
			order by name desc""",
			as_dict=True)
	return {'count': len(data),'data': data}

@frappe.whitelist()
def get_remaining_purchase_order_items():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_purchase_order(request_data)
		data = frappe.db.sql(f"""
			select name, item_code, item_name, qty, received_qty_saved, received_qty, mrp, skipped, freebie_article, has_mfg_code
			from `tabPurchase Order Item` 
			where (received_qty_saved + received_qty) < qty and skipped = 0 and docstatus != 2 and parent = '{request_data.get('purchase_order')}'
			order by idx""",
			as_dict=True)
		for row in data:
			item_barcodes = frappe.get_all("Item Barcode",{'parent': row.item_code},pluck='barcode')
			row.update({'barcodes': item_barcodes})
		return data

@frappe.whitelist()
def get_skipped_purchase_order_items():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_purchase_order(request_data)
		data = frappe.db.sql(f"""
			select name, item_code, item_name, qty, received_qty, mrp, skipped
			from `tabPurchase Order Item` 
			where skipped = 1 and docstatus != 2 and parent = '{request_data.get('purchase_order')}'
			order by idx""",
			as_dict=True)
		return data

@frappe.whitelist()
def get_po_item_detail():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_purchase_order(request_data)
		validate_purchase_order_item(request_data)
		
		po = request_data.get('purchase_order')
		po_item = request_data.get('purchase_order_item')

		if not request_data.get('parent_warehouse'):
			frappe.throw("Please define parent warehouse.")
		parent_warehouse = request_data.get('parent_warehouse')

		po_detail = frappe.db.sql(f"""
				select po.name, po.supplier, i.has_mfg_code, po.total_qty_count, po.total_received_count, po.pr_submitted_count,
				poi.name as purchase_order_item, poi.item_code, poi.item_name, poi.qty, poi.mrp, poi.received_qty_saved, poi.received_qty,
				i.mrp, i.freebie_article, i.shelf_life_in_days
				from `tabPurchase Order` as po
				left join `tabPurchase Order Item` as poi on poi.parent = po.name
				left join `tabItem` as i on i.name = poi.item_code
				where po.name = '{po}' and poi.name = '{po_item}'
		""",as_dict=True)

		item_code = frappe.db.get_value("Purchase Order Item", po_item,'item_code')

		item_barcodes = frappe.get_all("Item Barcode",{'parent': item_code},pluck='barcode')
		pack, mrp = [], []
		barcode_condition = " or ".join('barcode like ' + "'" + barcode[0:13] + "%'" for barcode in item_barcodes if barcode)
		if barcode_condition:
			items = frappe.db.sql(f"select parent from `tabItem Barcode` where {barcode_condition}",as_dict=True)
			items = [item['parent'] for item in items]
			for item in items:
				pack.append(frappe.db.get_value("Item",{'name':item},'freebie_article'))
				mrp.append(frappe.db.get_value("Item",{'name':item},'mrp'))
		variants = {'pack': set(pack), 'mrp': set(mrp)}
		
		uoms = frappe.get_all("UOM Conversion Detail",{'parent': item_code},['idx','uom','weight','conversion_factor'], order_by='idx')
		data = []
		if po_detail:
			data = po_detail[0].update({
				'barcodes': item_barcodes,
				'variants': variants,
				'uoms' : uoms,
				'batches': [get_batch_qty(item_code=item_code,parent_warehouse= parent_warehouse)]
				#'warehouses': [frappe.db.get_value("Purchase Order Item",po_item,'warehouse')]

			})
		return data

@frappe.whitelist()
def update_po_item():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_purchase_order_item(request_data)
		if "skipped" not in request_data:
			frappe.throw(_("Please define skipped value."))
		frappe.db.set_value("Purchase Order Item",request_data.get("purchase_order_item"),'skipped',request_data.get("skipped"))
		return {'msg': "Purchase Order Item updated",'name': request_data.get("purchase_order_item"),'skipped': request_data.get("skipped")}

def validate_purchase_order(request_data):
	if not request_data.get('purchase_order'):
		frappe.throw("Select Purchase Order to get items.")
	if not frappe.db.exists("Purchase Order",request_data.get("purchase_order")):
		frappe.throw("Purchase Order {} not exists.".format(request_data.get("purchase_order")))
	if not frappe.has_permission("Purchase Order","read",request_data.get("purchase_order")) or not frappe.has_permission("Purchase Order","write",request_data.get("purchase_order")):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if frappe.db.get_value("Purchase Order",request_data.get('purchase_order'),'docstatus') == 2:
		frappe.throw("Purchase Order {} is Cancelled.".format(request_data.get("purchase_order")))

def validate_purchase_order_item(request_data):
	if not request_data.get('purchase_order_item'):
		frappe.throw("Select Purchase Order Item to get details.")
	if not frappe.db.exists("Purchase Order Item",request_data.get("purchase_order_item")):
		frappe.throw("Purchase Order Item {} not exists.".format(request_data.get("purchase_order_item")))

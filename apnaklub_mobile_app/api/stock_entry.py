import frappe
import json
from frappe.utils import today
from frappe import _
from apnaklub_mobile_app.api.warehouse import get_bin_qty, get_batch_qty
from erpnext.stock.doctype.batch.batch import get_batches
import requests
from frappe.utils.data import get_url

@frappe.whitelist()
def create_stock_entry():
	if frappe.request.headers:
		header = {"Authorization": frappe.request.headers.get('Authorization')}
		response = requests.post(get_url() + "/api/method/frappe.auth.get_logged_user", headers=header)
		user = response.json().get("message") 
		if not user:
			frappe.throw("User not found.")
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		if not request_data.get('source_warehouse'):
			frappe.throw("Please define source warehouse.")
		if not request_data.get('target_warehouse'):
			frappe.throw("Please define target warehouse.")
		if not request_data.get('qty'):
			frappe.throw("Please define qty.")
		
		source_warehouse = request_data.get('source_warehouse')
		target_warehouse = request_data.get('target_warehouse')
		if 'batch_no' in request_data:
			batch_no = request_data.get('batch_no')
			if not frappe.db.exists("Batch",batch_no):
				frappe.throw(f"Batch {batch_no} not exists.")
			stock_entry_validation(target_warehouse, request_data.get('item_code'), batch_no)

		if not frappe.db.exists("Warehouse",source_warehouse):
			frappe.throw(f"Warehouse {source_warehouse} not exists.")
		if not frappe.db.exists("Warehouse",target_warehouse):
			frappe.throw(f"Warehouse {target_warehouse} not exists.")
		
		
		stock_entry = frappe.db.get_value("Stock Entry",{'owner': user,'docstatus':0,'created_through_mobile_app': 1},'name')
		if stock_entry:
			request_data.update({'stock_entry': stock_entry})
		if "stock_entry" in request_data:
			update_stock_entry(request_data)
		else:
			create_se(request_data)

def update_stock_entry(request_data):
	stock_entry = frappe.get_doc("Stock Entry",request_data.get('stock_entry'))
	if "stock_entry_item" in request_data:
		if not frappe.db.exists("Stock Entry Detail",request_data.get('stock_entry_item')):
			frappe.throw(_(f"Stock Entry item {request_data.get('stock_entry_item')} not exists."))
		for row in stock_entry.items:
			if row.name == request_data.get('stock_entry_item'):
				row.s_warehouse = request_data.get('source_warehouse')
				row.t_warehouse = request_data.get('target_warehouse')
				row.qty = request_data.get('qty')
				row.batch_no = request_data.get('batch_no')
				break
	else:
		if not request_data.get('item_code'):
			frappe.throw(_(f"Define item code to add items in stock entry {request_data.get('stock_entry')}."))
		
		stock_entry.append('items',{
			'item_code': request_data.get('item_code'),
			's_warehouse': request_data.get('source_warehouse'),
			't_warehouse': request_data.get('target_warehouse'),
			'qty': request_data.get('qty'),
			'batch_no': request_data.get('batch_no'),
			'uom': frappe.db.get_value("Item",request_data.get('item_code'),'stock_uom'),
			'stock_uom': frappe.db.get_value("Item",request_data.get('item_code'),'stock_uom'),
			'transfer_qty': request_data.get('qty'),
			'conversion_factor': 1
		})
	stock_entry.save(ignore_permissions=True)
	frappe.db.commit()
	frappe.msgprint(_(f"Stock Entry {stock_entry.name} updated."))

def _create_stock_entry(request_data):
	if not request_data.get('item_code'):
		frappe.throw(_(f"Define item code to create stock entry."))
	stock_entry = frappe.new_doc("Stock Entry")
	stock_entry.stock_entry_type = "Material Transfer"
	stock_entry.posting_date = today()
	stock_entry.append('items', {
		'item_code': request_data.get('item_code'),
		's_warehouse': request_data.get('source_warehouse'),
		't_warehouse': request_data.get('target_warehouse'),
		'qty': request_data.get('qty'),
		'batch_no': request_data.get('batch_no')
	})
	stock_entry.save(ignore_permissions=True)
	frappe.msgprint(_(f"Stock Entry {stock_entry.name} created."))
		
def create_se(request_data):
	if not request_data.get('item_code'):
		frappe.throw(_(f"Define item code to create stock entry."))
	stock_entry = frappe.new_doc("Stock Entry")
	stock_entry.stock_entry_type = "Material Transfer"
	stock_entry.posting_date = today()
	stock_entry.from_warehouse = request_data.get('source_warehouse')
	stock_entry.to_warehouse = request_data.get('target_warehouse')
	stock_entry.created_through_mobile_app = 1
	stock_entry.append('items', {
		'item_code': request_data.get('item_code'),
		'qty': request_data.get('qty'),
		'batch_no': request_data.get('batch_no')
	})
	stock_entry.save(ignore_permissions=True)
	frappe.msgprint(_(f"Stock Entry {stock_entry.name} created."))
		
# @frappe.whitelist()
# def get_stock_entry_items():
# 	if frappe.request.data:
# 		request_data = json.loads(frappe.request.data)
# 		validate_stock_entry(request_data)
# 		data = frappe.db.sql(f"""
# 			select parent as stock_entry, name, item_code, item_name, qty, parent_sku, s_warehouse as source_warehouse, t_warehouse as target_warehouse, batch_no, mrp, pack
# 			from `tabStock Entry Detail` 
# 			where docstatus != 2 and parent = '{request_data.get('stock_entry')}'
# 			order by idx""",
# 			as_dict=True)
# 		return data

@frappe.whitelist()
def get_stock_entry_items():
    if frappe.request.data:
        request_data = json.loads(frappe.request.data)
        validate_stock_entry(request_data)
        data = frappe.db.sql(f"""
	    select sed.parent as stock_entry, sed.name, sed.item_code, sed.item_name, sed.qty, sed.parent_sku, 
	           sed.s_warehouse as source_warehouse, sed.t_warehouse as target_warehouse, sed.batch_no, 
	           sed.mrp, sed.pack, se.custom_requires_approval, se.custom_reason, se.custom_description, se.custom_department
	    from `tabStock Entry Detail` sed
	    join `tabStock Entry` se on sed.parent = se.name
	    where se.docstatus != 2 and sed.parent = '{request_data.get('stock_entry')}'
	    order by sed.idx""",
	    as_dict=True)
        return data

def validate_stock_entry(request_data):
	if not request_data.get('stock_entry'):
		frappe.throw("Please define stock entry number.")
	if not frappe.has_permission("Stock Entry","read",request_data.get("stock_entry")) or not frappe.has_permission("Stock Entry","write",request_data.get("stock_entry")):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if frappe.db.get_value("Stock Entry",request_data.get('stock_entry'),'docstatus') == 2:
		frappe.throw("Stock Entry {} is Cancelled.".format(request_data.get("stock_entry")))

def validate_stock_entry_detail(request_data):
	if not frappe.db.exists("Stock Entry Detail",{'parent': request_data.get('stock_entry'),'name': request_data.get('stock_entry_detail'),'docstatus':0}):
		frappe.throw("Stock Entry Detail {} not exists.".format(request_data.get("stock_entry_detail")))

def stock_entry_validation(target_warehouse, item_code, batch_no):
	parent_name = frappe.db.get_value("Item", item_code, 'parent_name')
	if parent_name and '-S ' in frappe.db.get_value("Warehouse", target_warehouse, 'parent_warehouse'): # check for saleable warehouse
		batches = get_batch_qty(warehouse=target_warehouse)
		for d in batches:
			if frappe.db.get_value("Item", d.item_code, 'parent_name') == parent_name and d.item_code != item_code:
				frappe.throw(f"The target warehouse already has an Item with the same parent_name.")
			if d.item_code == item_code and d.warehouse == target_warehouse and d.name != batch_no: # d.name = batch from sle
				frappe.throw(f"{target_warehouse} has multiple batches for this Item.")

@frappe.whitelist()
def remove_stock_entry_detail():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_stock_entry(request_data)
		validate_stock_entry_detail(request_data)
		doc = frappe.get_doc("Stock Entry",request_data.get('stock_entry'))
		if len(doc.items) == 1:
			frappe.delete_doc("Stock Entry", doc.name)
			return f"Stock Entry {doc.name} deleted."
		to_remove = [d for d in doc.get("items") if d.name == request_data.get("stock_entry_detail")]
		
		for d in to_remove:
			doc.remove(d)
		doc.save()

		frappe.msgprint(f"Stock Entry Detail {request_data.get('stock_entry_detail')} removed.")

import frappe
from frappe import _
import json
from apnaklub_mobile_app.api.warehouse import get_bin_qty,get_batch_qty

@frappe.whitelist()
def get_item_detail():
	request_data = json.loads(frappe.request.data)
	if not request_data.get('barcode'):
		frappe.throw("Please select barcode to get data.")
	if not request_data.get('parent_warehouse'):
			frappe.throw("Please define parent warehouse.")

	parent_warehouse = request_data.get('parent_warehouse')
	barcode = request_data.get('barcode')

	items = frappe.db.sql(f"select parent from `tabItem Barcode` where barcode like '{barcode}%'",as_dict=True)
	if not items:
		frappe.throw("Item not found.")
	items = [item['parent'] for item in items]
	data = []
	pack, mrp = [], []
	for item in items:
		pack.append(frappe.db.get_value("Item",{'name':item},'freebie_article'))
		mrp.append(frappe.db.get_value("Item",{'name':item},'mrp'))
	variants = {'pack': set(pack), 'mrp': set(mrp)}
	for item in items:
		name,item_name,item_code,has_mfg_code,parent_name,item_mrp,freebie_article = frappe.db.get_value("Item",item,['name','item_name','item_code','has_mfg_code','parent_name','mrp','freebie_article'])
		# bin_data = get_bin_qty(item_code=item_doc.name)
		# warehouses = {}
		# for d in bin_data:
		# 	warehouses.update({
		# 		'warehouse': d.warehouse,
		# 		'warehouse_name': frappe.db.get_value("Warehouse",d.warehouse,'warehouse_name'),
		# 		'actual_qty': d.actual_qty
		# 	})
		data.append({
			'item_name': item_name,
			'item_code': item_code,
			'has_mfg_code': has_mfg_code,
			'parent_name': parent_name,
			'barcodes': frappe.get_all("Item Barcode",{'parent': item_code},pluck='barcode'),
			'mrp': item_mrp,
			'freebie_article':freebie_article,
			'variants': variants,
			'batches': [get_batch_qty(item_code=name,parent_warehouse= parent_warehouse)]
		})
	return {'items':items, 'data': data}
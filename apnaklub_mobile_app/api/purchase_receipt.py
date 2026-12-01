import frappe
import json
from frappe import _
from frappe.utils import flt
from frappe.model.mapper import get_mapped_doc
from apnaklub_mobile_app.api.purchase_order import validate_purchase_order_item
from apnaklub_mobile_app.api.warehouse import get_batch_qty

@frappe.whitelist()
def get_purchase_receipt_items():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		if not request_data.get('purchase_order'):
			frappe.throw("Select Purchase Order to get items.")
		if not frappe.has_permission("Purchase Order","read",request_data.get("purchase_order")) or not frappe.has_permission("Purchase Order","write",request_data.get("purchase_order")):
			frappe.throw(_("Not permitted"), frappe.PermissionError)
		if frappe.db.get_value("Purchase Order",request_data.get('purchase_order'),'docstatus') == 2:
			frappe.throw("Purchase Order {} is Cancelled.".format(request_data.get("purchase_order")))

		data = frappe.db.sql(f"""
			select pr.name as purchase_receipt, pri.name, pri.item_code, pri.item_name, pri.mrp, pri.qty, pr.workflow_state, pr.docstatus, pri.purchase_order_item,poi.qty as po_item_qty, pri.warehouse, 
		      pri.freebie_article, pri.batch_no as batch_name, pri.batch_manufacturing_date,
					pri.batch_expiry_date, b.created_through_mobile_app as batch_created_through_mobile_app, b.item_shelf_life_during_grn, b.batch_qty
			from `tabPurchase Receipt Item` pri
			join `tabPurchase Receipt` as pr ON pr.name = pri.parent
			join `tabPurchase Order Item` as poi ON poi.name = pri.purchase_order_item
		  join `tabBatch` as b on b.name = pri.batch_no
			where pri.purchase_order = '{request_data.get('purchase_order')}'
			order by pri.idx""",
			as_dict=True)
		return data

@frappe.whitelist()
def get_pr_item_detail():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_purchase_receipt(request_data)
		validate_purchase_receipt_item(request_data)
		pr = request_data.get('purchase_receipt')
		pr_item = request_data.get('purchase_receipt_item')

		if not request_data.get('parent_warehouse'):
			frappe.throw("Please define parent warehouse.")
		parent_warehouse = request_data.get('parent_warehouse')

		po_detail = frappe.db.sql(f"""
				select pr.name, pr.supplier,
				pri.name as purchase_receipt_item, pri.item_code, pri.item_name, pri.qty, pri.mrp,
				i.mrp, i.freebie_article, i.shelf_life_in_days,
				pri.batch_no as batch_name, pri.batch_manufacturing_date,
				pri.batch_expiry_date, b.created_through_mobile_app as batch_created_through_mobile_app, b.item_shelf_life_during_grn, b.batch_qty
				from `tabPurchase Receipt` as pr
				left join `tabPurchase Receipt Item` as pri on pri.parent = pr.name
				left join `tabItem` as i on i.name = pri.item_code
			  left join `tabBatch` as b on b.name = pri.batch_no
				where pr.name = '{pr}' and pri.name = '{pr_item}'
		""",as_dict=True)

		item_code = frappe.db.get_value("Purchase Receipt Item", pr_item,'item_code')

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

		data = po_detail[0].update({
			'barcodes': item_barcodes,
			'variants': variants,
			'uoms' : uoms,
			'batches': [get_batch_qty(item_code=item_code,parent_warehouse= parent_warehouse)]
		})
		 
		return data

@frappe.whitelist()
def create_purchase_receipt():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_purchase_order_item(request_data)
		if not request_data.get('qty'):
			frappe.throw("Please enter quantity for creating purchase receipt.")
		# if not request_data.get('conversion_factor'):
		# 	frappe.throw("Please enter conversion_factor for creating purchase receipt.")
		if not request_data.get('warehouse'):
			frappe.throw("Please enter warehouse for creating purchase receipt.")
		
		
		qty = flt(request_data.get('qty'))
		conversion_factor = flt(request_data.get('conversion_factor'))
		warehouse = request_data.get('warehouse')
		purchase_order_item = frappe.db.get_value("Purchase Order Item",request_data.get('purchase_order_item'),['*'],as_dict=True)
		
		if 'batch_no' in request_data:
			batch_no = request_data.get('batch_no')
			if not frappe.db.exists("Batch",batch_no):
				frappe.throw(f"Batch {batch_no} not exists.")
			purchase_receipt_validation(request_data.get('warehouse'), purchase_order_item.item_code, batch_no)
		else:
			batch_no = None
		
		if conversion_factor:
			create_conversion_factor(purchase_order_item, conversion_factor, flt(request_data.get('weight')))
			
		po_remaining_qty = (flt(purchase_order_item.qty) - flt(purchase_order_item.received_qty))
		if qty > po_remaining_qty:
			frappe.throw(f"Quantity can not be greater than {po_remaining_qty}")
		
		pr_exits = frappe.db.exists("Purchase Receipt Item",{'purchase_order': purchase_order_item.parent,'docstatus': 0})
		if pr_exits:
			update_purchase_receipt(pr_exits, purchase_order_item, warehouse, qty,batch_no=batch_no)
		else:
			doc = make_purchase_receipt(purchase_order_item.parent, None, purchase_order_item.name, warehouse, batch_no, qty)
			doc.custom_created_through_mobile_app = 1
			doc.save(ignore_permissions=True)
			frappe.msgprint(f"Purchase Receipt {doc.name} created against {purchase_order_item.parent}.")

def update_purchase_receipt(pr_exits, purchase_order_item, warehouse, qty, batch_no=None):
		purchase_receipt = frappe.db.get_value("Purchase Receipt Item", pr_exits, 'parent')
		purchase_receipt_doc = frappe.get_doc("Purchase Receipt", purchase_receipt)
		conversion_rate = frappe.db.get_value("Purchase Order",purchase_order_item.parent,'conversion_rate')

		if abs(purchase_order_item.received_qty) < abs(purchase_order_item.qty) and purchase_order_item.delivered_by_supplier != 1:
			pr_item_exists = frappe.db.exists("Purchase Receipt Item",{'purchase_order_item': purchase_order_item.name,'docstatus': 0,'batch_no': batch_no}) # Batch No will be always present.
			if pr_item_exists:
				for item in purchase_receipt_doc.items:
					if item.name == pr_item_exists:
						item.qty =  qty
						item.received_qty =  qty
						item.stock_qty = qty * flt(purchase_order_item.conversion_factor)
						item.warehouse = warehouse
						item.batch_no = batch_no
			else:
				rate = frappe.db.get_value("Purchase Order Item",purchase_order_item.name, "rate" )
				#purchase_receipt_doc.set_warehouse = warehouse
				purchase_receipt_doc.append('items',{
					'purchase_order_item': purchase_order_item.name,
					'purchase_order': purchase_order_item.parent,
					"bom": purchase_order_item.bom,
					"material_request": purchase_order_item.material_request,
					"material_request_item": purchase_order_item.material_request_item,
					'item_code': purchase_order_item.item_code,
					'qty':  qty,
					'stock_qty' : qty * flt(purchase_order_item.conversion_factor),
					'amount': qty * flt(rate),
					'base_amount': (qty * flt(rate) * flt(conversion_rate)),
					'warehouse': warehouse,
					'batch_no': batch_no,
					'rate': flt(rate)
				})	
			purchase_receipt_doc.save(ignore_permissions=True)
			frappe.msgprint(f"Purchase Receipt {purchase_receipt_doc.name} updated against {purchase_order_item.parent}.")

@frappe.whitelist()
def make_purchase_receipt(source_name, target_doc=None, po_item=None, warehouse=None, batch_no=None, qty = 0):
	def update_item(obj, target, source_parent):
		target.qty = qty
		target.stock_qty = (qty) * flt(obj.conversion_factor)
		target.amount = (qty) * flt(obj.rate)
		target.base_amount = (
			(qty) * flt(obj.rate) * flt(source_parent.conversion_rate)
		)
		target.warehouse = warehouse
		target.batch_no = batch_no

	doc = get_mapped_doc(
		"Purchase Order",
		source_name,
		{
			"Purchase Order": {
				"doctype": "Purchase Receipt",
				"field_map": {"supplier_warehouse": "supplier_warehouse"},
				"validation": {
					"docstatus": ["=", 1],
				},
			},
			"Purchase Order Item": {
				"doctype": "Purchase Receipt Item",
				"field_map": {
					"name": "purchase_order_item",
					"parent": "purchase_order",
					"bom": "bom",
					"material_request": "material_request",
					"material_request_item": "material_request_item",
				},
				"postprocess": update_item,
				"condition": lambda doc: abs(doc.received_qty) < abs(doc.qty)
				and doc.delivered_by_supplier != 1 and doc.name == po_item,
			},
			"Purchase Taxes and Charges": {"doctype": "Purchase Taxes and Charges", "add_if_empty": True},
		},
		target_doc,
		set_missing_values,
	)

	doc.set_onload("ignore_price_list", True)

	return doc

def set_missing_values(source, target):
	target.run_method("set_missing_values")
	target.run_method("calculate_taxes_and_totals")

def create_conversion_factor(purchase_order_item, conversion_factor, weight=0):
	item_doc = frappe.get_doc("Item",purchase_order_item.item_code)
	#if not frappe.db.exists("UOM Conversion Detail",{'parent':item_doc.name,'uom':['like','casepack%'],'conversion_factor':conversion_factor}):
	uom_detail = frappe.db.exists("UOM Conversion Detail",{'parent':item_doc.name,'conversion_factor':conversion_factor})
	if uom_detail:
		frappe.db.set_value("UOM Conversion Detail", uom_detail, 'weight', weight)
		return
	last_uom = frappe.db.sql(f"select uom from `tabUOM Conversion Detail` where parent = '{item_doc.name}' and uom like 'casepack%' order by uom desc limit 1")
	if last_uom:
		last_uom = last_uom[0][0]
		
		if '-' in last_uom:
			number = int(last_uom.rsplit('-', 1)[1])
		else:
			number = 0 
		uom = 'casepack-' + str(number + 1)
	else:
		uom = "casepack"
	if not frappe.db.exists("UOM",uom):
		uom_doc = frappe.new_doc("UOM")
		uom_doc.name = uom
		uom_doc.uom_name = uom
		uom_doc.save(ignore_permissions=True)
	item_doc.append("uoms",{
		'uom': uom,
		'conversion_factor': conversion_factor,
		'weight': weight
	})
	item_doc.save(ignore_permissions=True)

@frappe.whitelist()
def update_workflow_state():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_purchase_receipt(request_data)
		if not request_data.get('workflow_state'):
			frappe.throw("Define workflow state.")
		frappe.db.set_value("Purchase Receipt",request_data.get('purchase_receipt'),'workflow_state',request_data.get('workflow_state'))
		return f"Purchase Receipt {request_data.get('purchase_receipt')} updated."

def validate_purchase_receipt(request_data):
	if not request_data.get('purchase_receipt'):
		frappe.throw("Select Purchase Receipt to get items.")
	if not frappe.db.exists("Purchase Receipt",request_data.get("purchase_receipt")):
		frappe.throw("Purchase Receipt {} not exists.".format(request_data.get("purchase_receipt")))
	if not frappe.has_permission("Purchase Receipt","read",request_data.get("purchase_receipt")) or not frappe.has_permission("Purchase Receipt","write",request_data.get("purchase_receipt")):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if frappe.db.get_value("Purchase Receipt",request_data.get('purchase_receipt'),'docstatus') == 2:
		frappe.throw("Purchase Receipt {} is Cancelled.".format(request_data.get("purchase_receipt")))

def validate_purchase_receipt_item(request_data):
	if not request_data.get('purchase_receipt_item'):
		frappe.throw("Select Purchase Receipt Item to get details.")
	if not frappe.db.exists("Purchase Receipt Item",request_data.get("purchase_receipt_item")):
		frappe.throw("Purchase Receipt Item {} not exists.".format(request_data.get("purchase_receipt_item")))


def purchase_receipt_validation(target_warehouse, item_code, batch_no):
	parent_name = frappe.db.get_value("Item", item_code, 'parent_name')
	if parent_name and '-S ' in frappe.db.get_value("Warehouse", target_warehouse, 'parent_warehouse'): # check for saleable warehouse
		batches = get_batch_qty(warehouse=target_warehouse)
		for d in batches:
			if frappe.db.get_value("Item", d.item_code, 'parent_name') == parent_name and d.item_code != item_code:
				frappe.throw(f"The target warehouse already has an Item with the same parent_name.")
			if d.item_code == item_code and d.warehouse == target_warehouse and d.name != batch_no: # d.name = batch from sle
				frappe.throw(f"{target_warehouse} has multiple batches for this Item.")

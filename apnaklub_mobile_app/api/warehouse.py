import frappe
import json
from frappe.query_builder.functions import CombineDatetime, Sum
from frappe.utils import nowtime

@frappe.whitelist()
def get_child_warehouse():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_warehouse(request_data)
		warehouse = request_data.get('warehouse')
		lft, rgt = frappe.db.get_value("Warehouse", warehouse, ["lft", "rgt"])
		child_warehouse_list = frappe.db.sql(
			"""
				select name, warehouse_name from `tabWarehouse`
				where lft >=%s and rgt<=%s and is_group = 0 and disabled = 0
			""",
			(lft, rgt),as_dict=True
		)
		data = {
			'name': warehouse,
			'warehouse_name': frappe.db.get_value("Warehouse",warehouse,'warehouse_name'),
			'child_warehouses': child_warehouse_list
		}
		return data

@frappe.whitelist()
def get_warehouse_detail():
	request_data = json.loads(frappe.request.data)
	validate_warehouse(request_data)
	warehouse = request_data.get('warehouse')
	if not request_data.get('parent_warehouse'):
			frappe.throw("Please define parent warehouse.")

	parent_warehouse = request_data.get('parent_warehouse')

	bin_data = get_bin_qty(warehouse=warehouse)
	data = []
	variant_map = {}
	for d in bin_data:
		item_barcodes = frappe.get_all("Item Barcode",{'parent': d.item_code},pluck='barcode')
		if item_barcodes:
			barcode_condition = " or ".join('barcode like ' + "'" + barcode[0:13] + "%'" for barcode in item_barcodes if barcode)
			if barcode_condition:
				items = frappe.db.sql(f"select parent from `tabItem Barcode` where {barcode_condition}",as_dict=True)
				items = [item['parent'] for item in items]
				pack, mrp = [], []
				for item in items:
					pack.append(frappe.db.get_value("Item",{'name':item},'freebie_article'))
					mrp.append(frappe.db.get_value("Item",{'name':item},'mrp'))
				variants = {'pack': set(pack), 'mrp': set(mrp)}
				variant_map.update({d.item_code:variants})
	for d in bin_data:
		name,item_name,item_code,parent_name,item_mrp,freebie_article = frappe.db.get_value("Item",d.item_code,['name','item_name','item_code','parent_name','mrp','freebie_article'])
		data.append({
			'warehouse': warehouse,
			'warehouse_name':  frappe.db.get_value("Warehouse",d.warehouse,'warehouse_name'),
			'actual_qty': d.actual_qty,
			'item_name': item_name,
			'item_code': item_code,
			'parent_name': parent_name,
			'mrp': item_mrp,
			'freebie_article': freebie_article,
			'barcodes': frappe.get_all("Item Barcode",{'parent': item_code},pluck='barcode'),
			'variants': variant_map.get(item_code),
			'batches': [get_batch_qty(item_code=name, parent_warehouse=parent_warehouse)],
			'warehouse_batches': [get_batch_qty(item_code=name, warehouse=warehouse)]
		})
	return data

def validate_warehouse(request_data):
	warehouse = request_data.get('warehouse')
	if not warehouse:
		frappe.throw("Please define warehouse.")
	if not frappe.db.exists("Warehouse",warehouse):
		frappe.throw(f"Warehouse {warehouse} not exists.")

def get_bin_qty(item_code=None, warehouse=None, parent_warehouse=None):
	filter_condition = ""
	if item_code:
		filter_condition += f" and item_code = '{item_code}'"
	if warehouse:
		filter_condition += f" and warehouse = '{warehouse}'"
	if parent_warehouse:
		lft, rgt = frappe.db.get_value("Warehouse", parent_warehouse, ["lft", "rgt"])
		filter_condition += f" and w.lft >= {lft} and w.rgt<= {rgt} and w.is_group = 0"

	bin_qty = frappe.db.sql(
		f"""select
					b.item_code, b.warehouse, w.warehouse_name, b.actual_qty 
				from 
					`tabBin` as b
				left join 
					`tabWarehouse` as w on w.name = b.warehouse
				where 
					actual_qty > 0 {filter_condition} """,
		as_dict=1,
	)
	return bin_qty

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

	filter_condition = ""
	if item_code:
		filter_condition += f" and sle.item_code = '{item_code}'"
	if warehouse:
		filter_condition += f" and sle.warehouse = '{warehouse}'"
	if parent_warehouse:
		lft, rgt = frappe.db.get_value("Warehouse", parent_warehouse, ["lft", "rgt"])
		filter_condition += f" and w.lft >= {lft} and w.rgt<= {rgt} and w.is_group = 0"

	batch_qty = frappe.db.sql(
		f"""select
					sle.item_code, b.name, sle.warehouse, w.warehouse_name, sum(sle.actual_qty) as batch_qty,
					b.manufacturing_date, b.expiry_date, b.mfg_code, b.created_through_mobile_app
				from 
					`tabStock Ledger Entry` as sle
				left join 
					`tabBatch` as b on b.name = sle.batch_no
				left join 
					`tabWarehouse` as w on w.name = sle.warehouse
				where 
					sle.is_cancelled = 0 and b.expiry_date >= CURDATE() and w.disabled = 0 {filter_condition}
				
				group by sle.batch_no,sle.warehouse
				having sum(sle.actual_qty) > 0 
				order by w.name """,as_dict=1)
	return batch_qty
	 

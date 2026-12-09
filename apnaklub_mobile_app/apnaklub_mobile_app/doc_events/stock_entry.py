import frappe
from frappe import _


def validate(self, method=None):
	validate_role(self)


# 	if self.batch_items:
# 		self.items = []
# 		lst = []
# 		for row in self.batch_items:
# 			batch_no = get_batch_no_list(row.item_code, self.from_warehouse)
# 			item_qty = row.qty
# 			for i in batch_no:
# 				dict= {}
# 				bal = item_qty
# 				item_qty = item_qty - i['qty']
# 				rem = 0
# 				if  item_qty >= 0:
# 					dict['item_code'] = row.item_code
# 					dict['batch_no'] = i['batch_no']
# 					dict['batch_qty'] = i['qty']
# 					dict['quantity'] = i['qty']
# 				else:
# 					rem = rem + 1
# 					dict['item_code'] = row.item_code
# 					dict['batch_no'] = i['batch_no']
# 					dict['batch_qty'] = i['qty']
# 					dict['quantity'] = bal
# 				if rem  == 0:
# 					lst.append(dict)
# 				else:
# 					lst.append(dict)
# 					break
# 		for row in lst:
# 			if row['quantity'] == 0:
# 				lst.remove(row)
# 		for row in lst:
# 			item = frappe.get_doc("Item",row['item_code'])
# 			cf  = 0
# 			for uom in item.uoms:
# 				if uom.uom  == item.stock_uom:
# 					cf  = cf + uom.conversion_factor
# 			self.append("items", {
# 				's_warehouse': self.from_warehouse,
# 				't_warehouse': self.to_warehouse,
# 				'item_code': row["item_code"],
# 				'qty': row["quantity"],
# 				'uom':item.stock_uom,
# 				'stock_uom':item.stock_uom,
# 				'conversion_factor':cf,
# 				'transfer_qty': row["quantity"],
# 				'batch_no':row['batch_no']
# 			})
# 		return lst


# def get_batch_no_list(item_code, warehouse):
# 	batch = frappe.db.sql(f"""select sle.batch_no as "batch_no", b.batch_qty as "qty"
# 								from `tabStock Ledger Entry` sle
# 								left join `tabBatch` b on b.name = sle.batch_no
# 								where sle.item_code = '{item_code}' and sle.warehouse = '{warehouse}' and b.batch_qty != 0
# 								group by sle.batch_no
# 								order by sle.posting_time asc
# 								""", as_dict = 1)
# 	return batch


def validate_role(self):
	roles = frappe.get_roles(frappe.session.user)
	if self.stock_entry_type == "Material Issue" and "Stock Reconciliation Approver" not in roles:
		frappe.throw(
			_("Material Issue is permitted only for users with role - Stock Reconciliation Approver")
		)

import frappe


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def get_landed_cost_voucher_pr_items(landed_cost_voucher):
	landed_cost_voucher = frappe.get_doc("Landed Cost Voucher", landed_cost_voucher)
	landed_cost_voucher.check_permission("read")
	items = []
	for item in landed_cost_voucher.items:
		item_name = frappe.get_value("Item", item.item_code, "item_name")
		item_data = {
			"item_code": item.item_code,
			"item_name": item_name,
			"qty": item.qty,
			"amount": item.amount,
			"discount_applied": item.applicable_charges,
		}
		items.append(item_data)
	grouped = {}
	for item in items:
		item_code = item["item_code"]
		if item_code not in grouped:
			grouped[item_code] = {
				"item_name": item["item_name"],
				"quantity": 0,
				"amount": 0,
				"discount_applied": 0,
			}
		grouped[item_code]["quantity"] += item["qty"]
		grouped[item_code]["amount"] += item["amount"]
		grouped[item_code]["discount_applied"] += item["discount_applied"]
	result = [
		{
			"item_code": key,
			"item_name": values["item_name"],
			"quantity": values["quantity"],
			"amount": values["amount"],
			"discount_applied": values["discount_applied"],
		}
		for key, values in grouped.items()
	]
	return result

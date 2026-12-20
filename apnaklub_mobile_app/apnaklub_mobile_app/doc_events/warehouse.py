import erpnext
import frappe


def before_save(doc, method=None):
	if doc.is_new() and doc.get("custom_cost_center"):
		# every field of a new document counts as changed, so the parent check below would replace the
		# cost center entered for a new warehouse (or imported with it) by the parent's or the company's
		return
	if (doc.parent_warehouse and not doc.get("custom_cost_center")) or (
		doc.has_value_changed("parent_warehouse")
	):
		custom_cost_center = frappe.db.get_value("Warehouse", doc.parent_warehouse, "custom_cost_center")
		doc.custom_cost_center = (
			custom_cost_center if custom_cost_center else erpnext.get_default_cost_center(doc.company)
		)

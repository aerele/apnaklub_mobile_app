import frappe
import erpnext

def before_save(doc, method=None):
    if (doc.parent_warehouse and not doc.get("custom_cost_center")) or (doc.has_value_changed("parent_warehouse")):
        custom_cost_center = frappe.db.get_value("Warehouse", doc.parent_warehouse, "custom_cost_center")
        doc.custom_cost_center = custom_cost_center if custom_cost_center else erpnext.get_default_cost_center(doc.company)
    
    


import frappe
from frappe import _
from frappe.utils import get_link_to_form

def validate(self, method):
	validate_delivery_note(self)

def validate_delivery_note(self):
	exists = frappe.db.sql(f"""
		select DISTINCT s.name from `tabSales Invoice` as s
		join `tabSales Invoice Item` as si on si.parent = s.name
		where s.docstatus = 0 and si.delivery_note = '{self.items[0].delivery_note}' and s.name != '{self.name}'
		""")
	if exists:
		frappe.throw(_("Sales Invoice {0} already exists against delivery note {1}").format(get_link_to_form(self.doctype, exists[0][0]),self.items[0].delivery_note))

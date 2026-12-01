import frappe
from frappe.utils import now
from frappe.utils.data import add_to_date
from apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list import create_delivery_note

def auto_create_delivery_notes():
    if frappe.db.get_single_value("Apnaklub Settings",'auto_create_delivery_note_from_pick_list'):
      pick_lists = frappe.get_all("Pick List", {"docstatus": 1, "modified":['<=',add_to_date(now(), minutes=-5)]})
      for pick_list in pick_lists:
         if not frappe.db.exists("Delivery Note",{'pick_list': pick_list}):
            create_delivery_note(pick_list)
            

# Copyright (c) 2024, Nirali Satapara and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import date_diff

class PurchaseOrderBudgeting(Document):
    def on_update(self,method = None):
        return
        sync_with_po_budgeting(self)
   
# def sync_with_po_budgeting(self):
#     if getattr(frappe.flags, "in_sync_with_po_budgeting", False):
#         return

#     frappe.flags.in_sync_with_po_budgeting = True
#     try:
#         for d in self.po_budget:
#             if not frappe.db.get_value("PO Budgeting", d.department, "name"):
#                 doc = frappe.get_doc(
#                     {
#                         "doctype": "PO Budgeting",
#                         "department": d.department,
#                     }
#                 )
#                 doc.append("po_budget", {
#                     "department": d.department,
#                     "budget": d.budget,
#                     "utilized_amount": d.utilized_amount,
#                     "remaining_budget": d.remaining_budget,
#                     "start_date": d.start_date,
#                     "end_date": d.end_date,
#                 })
#                 doc.insert()
#             else:
#                 doc = frappe.get_doc("PO Budgeting", d.department)
#                 entry_found = False
#                 for row in doc.po_budget:
#                     if row.department == d.department and date_diff(row.start_date, d.start_date) == 0:
#                         if row.budget != d.budget:
#                             row.budget = d.budget
#                             row.utilized_amount = d.utilized_amount
#                             row.remaining_budget = d.remaining_budget
#                         entry_found = True
#                         break

#                 if not entry_found:
#                     doc.append("po_budget", {
#                         "department": d.department,
#                         "budget": d.budget,
#                         "utilized_amount": d.utilized_amount,
#                         "remaining_budget": d.remaining_budget,
#                         "start_date": d.start_date,
#                         "end_date": d.end_date,
#                     })
#                 doc.save()

#             rows_to_remove = []
#             for row in doc.po_budget:
#                 if not any(
#                     row.department == d.department and date_diff(row.start_date, d.start_date) == 0
#                     for d in self.po_budget
#                 ):
#                     rows_to_remove.append(row)
            
#             for row in rows_to_remove:
#                 doc.po_budget.remove(row)

#             doc.save()

#     finally:
#         frappe.flags.in_sync_with_po_budgeting = False

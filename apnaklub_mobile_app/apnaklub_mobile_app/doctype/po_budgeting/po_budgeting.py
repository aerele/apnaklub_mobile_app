# Copyright (c) 2024, Nirali Satapara and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from dateutil.relativedelta import relativedelta
from datetime import timedelta

class POBudgeting(Document):
    def on_update(self, method=None):
        return
        # sync_with_purchase_order_budgeting(self, method)

# def sync_with_purchase_order_budgeting(self, method):
#     frappe.flags.ignore_trigger = True
#     try:
#         single_doc = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")
#         existing_departments = set((d.department, d.start_date) for d in single_doc.po_budget)
#         for d in self.po_budget:
#             key = (d.department, d.start_date)
#             if key in existing_departments:
#                 for d2 in single_doc.po_budget:
#                     if d2.department == d.department and date_diff(d2.start_date, d.start_date) == 0:
#                         if d2.budget != d.budget:
#                             d2.budget = d.budget
#                             d2.utilized_amount = d.utilized_amount
#                             d2.remaining_budget = d.remaining_budget
#                         break
#             else:
#                 single_doc.append("po_budget", {
#                     "department": d.department,
#                     "budget": d.budget,
#                     "utilized_amount": d.utilized_amount,
#                     "remaining_budget": d.remaining_budget,
#                     "start_date": d.start_date,
#                     "end_date": d.end_date,
#                 })
#                 existing_departments.add(key)
#         rows_to_remove = []
#         for row in single_doc.po_budget:
#             if row.department == self.department and not any(
#                 row.department == d.department and date_diff(row.start_date, d.start_date) == 0 and row.budget == d.budget
#                 for d in self.po_budget
#             ):
#                 rows_to_remove.append(row)
#         for row in rows_to_remove:
#             single_doc.po_budget.remove(row)
#         single_doc.save()
#     finally:
#         frappe.flags.ignore_trigger = False


@frappe.whitelist()
def update_po_budget(fiscal_year):
    dates = frappe.db.get_value("Fiscal Year", fiscal_year, ["year_start_date", "year_end_date"])
    if not dates:
        frappe.throw(frappe._("Fiscal Year {0} not found").format(fiscal_year), frappe.DoesNotExistError)
    start_date, end_date = dates
    monthly_dates = []
    current_date = start_date

    while current_date <= end_date:
        month_start_date = current_date
        next_month_start = current_date + relativedelta(months=1)
        month_end_date = next_month_start - timedelta(days=1)       
        monthly_dates.append((month_start_date, month_end_date))        
        current_date = next_month_start

    return monthly_dates
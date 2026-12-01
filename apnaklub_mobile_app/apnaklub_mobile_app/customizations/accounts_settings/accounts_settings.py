from frappe import _
import frappe

def validate(self, event):
    workflow_name = 'PO Approval' if self.custom_po_budgeting else 'PO approval W/O PO Budgeting'
    workflow = frappe.get_all('Workflow', filters={'workflow_name': workflow_name}, fields=['name'])
    if workflow:
        try:
            workflow_doc = frappe.get_doc('Workflow', workflow[0].name)
            
            if workflow_doc.document_type == 'Purchase Order':
                workflow_doc.is_active = 1  
                workflow_doc.save()
                frappe.db.commit()

        except Exception as e:
            frappe.log_error(frappe.get_traceback(), _('Error activating PO Approval workflow'))
            frappe.msgprint(_('Error activating PO Approval workflow.'))

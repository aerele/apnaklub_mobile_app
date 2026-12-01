import frappe
import json
from frappe import _

@frappe.whitelist()
def submit_document():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		if not request_data.get('document_type'):
			frappe.throw("Please define document type.")
		if not request_data.get('document_name'):
			frappe.throw("Please define document name.")
		if not frappe.db.exists(request_data.get('document_type'),request_data.get('document_name')):
			frappe.throw(f"{request_data.get('document_type')} {request_data.get('document_name')} not exists.")
		doc = frappe.get_doc(request_data.get('document_type'),request_data.get('document_name'))
		if doc.docstatus == 1:	
			frappe.throw(f"{request_data.get('document_type')} {request_data.get('document_name')} is already submitted.")
		if doc.docstatus == 2:	
			frappe.throw(f"{request_data.get('document_type')} {request_data.get('document_name')} is cancelled.")
		doc.submit()
		return {f"{request_data.get('document_type')} {request_data.get('document_name')} is submitted successfully."}
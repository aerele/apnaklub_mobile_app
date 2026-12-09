import json

import frappe
from frappe import _


@frappe.whitelist()
def submit_document():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		if not request_data.get("document_type"):
			frappe.throw(_("Please define document type."))
		if not request_data.get("document_name"):
			frappe.throw(_("Please define document name."))
		if not frappe.db.exists(request_data.get("document_type"), request_data.get("document_name")):
			frappe.throw(
				_("{0} {1} not exists.").format(
					request_data.get("document_type"), request_data.get("document_name")
				)
			)
		doc = frappe.get_doc(request_data.get("document_type"), request_data.get("document_name"))
		if doc.docstatus == 1:
			frappe.throw(
				_("{0} {1} is already submitted.").format(
					request_data.get("document_type"), request_data.get("document_name")
				)
			)
		if doc.docstatus == 2:
			frappe.throw(
				_("{0} {1} is cancelled.").format(
					request_data.get("document_type"), request_data.get("document_name")
				)
			)
		doc.submit()
		return {
			f"{request_data.get('document_type')} {request_data.get('document_name')} is submitted successfully."
		}

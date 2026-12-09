import frappe
from frappe import _
from frappe.utils import get_link_to_form


def validate(self, method):
	validate_delivery_note(self)


def validate_delivery_note(self):
	invoice = frappe.qb.DocType("Sales Invoice")
	invoice_item = frappe.qb.DocType("Sales Invoice Item")
	exists = (
		frappe.qb.from_(invoice)
		.join(invoice_item)
		.on(invoice_item.parent == invoice.name)
		.select(invoice.name)
		.distinct()
		.where(
			(invoice.docstatus == 0)
			& (invoice_item.delivery_note == self.items[0].delivery_note)
			& (invoice.name != self.name)
		)
		.run()
	)
	if exists:
		frappe.throw(
			_("Sales Invoice {0} already exists against delivery note {1}").format(
				get_link_to_form(self.doctype, exists[0][0]), self.items[0].delivery_note
			)
		)

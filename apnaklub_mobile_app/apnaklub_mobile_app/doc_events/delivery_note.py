import frappe
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice
from frappe.utils import flt


def before_save(self, method):
	total_item_count = 0
	for row in self.items:
		total_item_count += flt(row.qty)
	self.total_item_count = total_item_count
	self.total_returned_qty = sum(row.returned_qty for row in self.items)
	# set_target_parent_warehouse(self)


def validate(self, method):
	calculate_total(self)
	update_pick_list_status_on_validate(self)
	set_purchase_receipt_status(self)


def on_update(self, method):
	if self.return_against:
		total_returned_qty = frappe.db.get_value(
			"Delivery Note Item", {"docstatus": 1, "parent": self.return_against}, "sum(returned_qty)"
		)
		frappe.db.set_value("Delivery Note", self.return_against, "total_returned_qty", total_returned_qty)


def on_update_after_submit(self, method):
	calculate_total(self)


def on_cancel(self, method):
	update_pick_list_status_on_cancel(self)
	if self.return_against:
		total_returned_qty = frappe.db.get_value(
			"Delivery Note Item", {"docstatus": 1, "parent": self.return_against}, "sum(returned_qty)"
		)
		frappe.db.set_value("Delivery Note", self.return_against, "total_returned_qty", total_returned_qty)


def on_trash(self, method):
	update_pick_list_status_on_trash(self)


def on_submit(self, method):
	set_dn_status(self)
	if frappe.db.get_single_value("Apnaklub Settings", "auto_create_sales_invoice_from_delivery_note"):
		if (
			frappe.db.get_value("Customer", self.customer, "customer_group") == "Individual"
			and not self.is_internal_customer
			and not self.is_return
			and self.parent_warehouse != "BEA-S - AK"
			and self.parent_warehouse != "BCH-S - AK"
		):
			if frappe.db.get_single_value("Apnaklub Settings", "create_dn_and_si_in_background"):
				frappe.enqueue(
					"apnaklub_mobile_app.apnaklub_mobile_app.doc_events.delivery_note.create_sales_invoice_in_background",
					name=self.name,
					queue="long",
					timeout=4000,
					enqueue_after_commit=True,
				)
			else:
				enqueue_sales_invoice(self.name)

	if self.return_against:
		total_returned_qty = frappe.db.get_value(
			"Delivery Note Item", {"docstatus": 1, "parent": self.return_against}, "sum(returned_qty)"
		)
		frappe.db.set_value("Delivery Note", self.return_against, "total_returned_qty", total_returned_qty)


def enqueue_sales_invoice(name):
	si = make_sales_invoice(name)
	si.save(ignore_permissions=True)
	si.submit()


def create_sales_invoice_in_background(name):
	"""Background job: a failure is logged instead of lost in the worker log.

	Not used when running inside the Delivery Note submit, where an error must
	still stop the submit (a rollback there would undo the submit halfway).
	"""
	try:
		enqueue_sales_invoice(name)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(
			title=f"Sales Invoice Creation Failed for Delivery Note {name}", message=frappe.get_traceback()
		)


def update_pick_list_status_on_validate(self):
	pick_list_item = self.items[0].pick_list_item
	if pick_list_item:
		pick_list = frappe.db.get_value("Pick List Item", pick_list_item, "parent")
		frappe.db.set_value("Pick List", pick_list, "delivery_note_status", "Delivery Note Created")
		if self._action == "submit":
			frappe.db.set_value("Pick List", pick_list, "delivery_note_status", "Delivery Note Submitted")


def update_pick_list_status_on_cancel(self):
	pick_list_item = self.items[0].pick_list_item
	if pick_list_item:
		pick_list = frappe.db.get_value("Pick List Item", pick_list_item, "parent")
		frappe.db.set_value("Pick List", pick_list, "delivery_note_status", "Delivery Note Cancelled")


def update_pick_list_status_on_trash(self):
	pick_list_item = self.items[0].pick_list_item
	if pick_list_item:
		pick_list = frappe.db.get_value("Pick List Item", pick_list_item, "parent")
		frappe.db.set_value("Pick List", pick_list, "delivery_note_status", "")


def set_purchase_receipt_status(self):
	if not self.pr_submitted_count:
		self.purchase_receipt_status = "Not Received"
	elif self.total_returned_qty == 0 and (self.pr_submitted_count < self.total_qty):
		self.purchase_receipt_status = "Partially Received"
	elif self.total_returned_qty == 0 and (self.pr_submitted_count == self.total_qty):
		self.purchase_receipt_status = "Completely Received"
	elif self.total_returned_qty > 0 and (
		(self.pr_submitted_count + self.total_returned_qty) == self.total_qty
	):
		self.purchase_receipt_status = "Closed"


def set_dn_status(self):
	if self.is_return:
		total_returned_qty = frappe.db.get_value("Delivery Note", self.return_against, "total_returned_qty")
		pr_submitted_count = frappe.db.get_value("Delivery Note", self.return_against, "pr_submitted_count")
		total_qty = frappe.db.get_value("Delivery Note", self.return_against, "total_qty")
		if flt(total_returned_qty > 0) and (
			(flt(pr_submitted_count) + flt(total_returned_qty)) == flt(total_qty)
		):
			frappe.db.set_value("Delivery Note", self.return_against, "purchase_receipt_status", "Closed")


def calculate_total(self):
	total_internal_received_qty = 0
	pr_submitted_count = 0

	for row in self.items:
		total_internal_received_qty += flt(row.internal_received_qty)
		pr_submitted_count += flt(row.received_qty)

	self.total_internal_received_qty = total_internal_received_qty
	self.pr_submitted_count = pr_submitted_count

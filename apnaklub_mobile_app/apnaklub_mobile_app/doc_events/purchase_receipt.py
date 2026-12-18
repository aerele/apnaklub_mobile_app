import frappe
from frappe.query_builder.functions import IfNull, Sum
from frappe.utils import flt
from pypika.terms import Bracket


def validate(self, method):
	pass
	# update_received_qty_in_po_item(self)
	# set_target_warehouse(self)


def on_update(self, method):
	update_received_qty_in_po_item(self)
	if self.docstatus == 0:
		update_received_qty_in_delivery_note(self)


def after_delete(self, method):
	update_received_qty_in_po_item(self)
	update_received_qty_in_delivery_note(self)


def on_submit(self, method):
	update_received_qty_in_po_item(self)
	update_received_qty_in_delivery_note(self)


def on_cancel(self, method):
	update_received_qty_in_delivery_note(self)


def set_target_warehouse(self):
	if not self.target_warehouse and self.inter_company_reference:
		self.target_warehouse = frappe.db.get_value(
			"Delivery Note", self.inter_company_reference, "set_target_warehouse"
		)


def update_received_qty_in_po_item(self):
	po = self.items[0].purchase_order
	poi = frappe.qb.DocType("Purchase Order Item")
	pri = frappe.qb.DocType("Purchase Receipt Item")
	saved_qty = (
		frappe.qb.from_(pri)
		.select(IfNull(Sum(pri.qty), 0))
		.where((pri.purchase_order_item == poi.name) & (pri.docstatus == 0) & (pri.purchase_order == po))
	)
	# Bracket: QB does not wrap a subquery used as a SET value.
	frappe.qb.update(poi).set(poi.received_qty_saved, Bracket(saved_qty)).where(poi.parent == po).run()
	total_received_count, pr_submitted_count = frappe.db.get_value(
		"Purchase Order Item",
		{"parent": po, "docstatus": ["!=", 2]},
		[{"SUM": "received_qty_saved"}, {"SUM": "received_qty"}],
	)
	frappe.db.set_value(
		"Purchase Order",
		po,
		{"total_received_count": flt(total_received_count), "pr_submitted_count": flt(pr_submitted_count)},
	)


def update_received_qty_in_delivery_note(self):
	if self.is_internal_supplier:
		dn = frappe.db.get_value("Delivery Note Item", self.items[0].delivery_note_item, "parent")
		dni = frappe.qb.DocType("Delivery Note Item")
		pri = frappe.qb.DocType("Purchase Receipt Item")
		received_qty = (
			frappe.qb.from_(pri)
			.select(IfNull(Sum(pri.qty), 0))
			.where((pri.delivery_note_item == dni.name) & (pri.docstatus == 0))
		)
		frappe.qb.update(dni).set(dni.internal_received_qty, Bracket(received_qty)).where(
			dni.parent == dn
		).run()
		total_internal_received_qty, pr_submitted_count = frappe.db.get_value(
			"Delivery Note Item",
			{"parent": dn, "docstatus": ["!=", 2]},
			[{"SUM": "internal_received_qty"}, {"SUM": "received_qty"}],
		)

		dn_detail = frappe.db.get_value(
			"Delivery Note",
			dn,
			["total_qty", "total_returned_qty"],
			as_dict=True,
		)
		if not dn_detail:
			# the Delivery Note the receipt points at is gone, so there is no status to set on it
			return
		purchase_receipt_status = ""
		if not pr_submitted_count:
			purchase_receipt_status = "Not Received"
		elif dn_detail.total_returned_qty == 0 and (pr_submitted_count < dn_detail.total_qty):
			purchase_receipt_status = "Partially Received"
		elif dn_detail.total_returned_qty == 0 and (pr_submitted_count == dn_detail.total_qty):
			purchase_receipt_status = "Completely Received"
		elif flt(dn_detail.total_returned_qty > 0) and (
			(flt(pr_submitted_count) + flt(dn_detail.total_returned_qty)) == flt(dn_detail.total_qty)
		):
			purchase_receipt_status = "Closed"
		frappe.db.set_value(
			"Delivery Note",
			dn,
			{
				"total_internal_received_qty": flt(total_internal_received_qty),
				"pr_submitted_count": flt(pr_submitted_count),
				"purchase_receipt_status": purchase_receipt_status,
			},
		)

# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.query_builder import Criterion, CustomFunction, Order
from frappe.utils import today
from pypika.terms import LiteralValue

Greatest = CustomFunction("GREATEST", ["a", "b"])


def execute(filters=None):
	filters = frappe._dict(filters or {})
	return get_columns(), get_data(filters)


def get_columns():
	return [
		column("purchase_order", _("Purchase Order"), "Link", 150, "Purchase Order"),
		column("transaction_date", _("PO Date"), "Date", 100),
		column("schedule_date", _("Required By"), "Date", 100),
		column("supplier", _("Supplier"), "Link", 160, "Supplier"),
		column("status", _("Status"), "Data", 110),
		column("item_code", _("Item"), "Link", 140, "Item"),
		column("item_name", _("Item Name"), "Data", 180),
		column("warehouse", _("Warehouse"), "Link", 140, "Warehouse"),
		column("uom", _("UOM"), "Link", 70, "UOM"),
		column("ordered_qty", _("Ordered Qty"), "Float", 100),
		column("received_qty", _("Received Qty"), "Float", 100),
		column("pending_qty", _("Pending Qty"), "Float", 100),
		column("purchase_receipts", _("Purchase Receipts"), "Data", 220),
	]


def get_data(filters):
	po = frappe.qb.DocType("Purchase Order")
	poi = frappe.qb.DocType("Purchase Order Item")
	pri = frappe.qb.DocType("Purchase Receipt Item")
	pending_qty = Greatest(poi.qty - poi.received_qty, 0)
	# Names of the submitted receipts for the line; QB has no GROUP_CONCAT DISTINCT ... SEPARATOR.
	receipts = LiteralValue("GROUP_CONCAT(DISTINCT `tabPurchase Receipt Item`.`parent` SEPARATOR ', ')")

	return (
		frappe.qb.from_(po)
		.join(poi)
		.on(poi.parent == po.name)
		.left_join(pri)
		.on((pri.purchase_order_item == poi.name) & (pri.docstatus == 1))
		.select(
			po.name.as_("purchase_order"),
			po.transaction_date,
			poi.schedule_date,
			po.supplier,
			po.status,
			poi.item_code,
			poi.item_name,
			poi.warehouse,
			poi.uom,
			poi.qty.as_("ordered_qty"),
			poi.received_qty,
			pending_qty.as_("pending_qty"),
			receipts.as_("purchase_receipts"),
		)
		.where(Criterion.all(get_conditions(filters, po, poi, pending_qty)))
		.groupby(poi.name)
		.orderby(po.transaction_date, order=Order.desc)
		.orderby(po.name)
		.run(as_dict=True)
	)


def get_conditions(filters, po, poi, pending_qty):
	conditions = [po.docstatus == 1, po.transaction_date[filters.from_date : filters.to_date]]
	# No status chosen means "still open".
	conditions.append(
		po.status == filters.status if filters.status else po.status.notin(["Closed", "Completed"])
	)
	if filters.supplier:
		conditions.append(po.supplier == filters.supplier)
	if filters.warehouse:
		conditions.append(poi.warehouse.isin(get_leaf_warehouses(filters.warehouse)))
	if filters.item_code:
		conditions.append(poi.item_code == filters.item_code)
	if filters.purchase_order:
		conditions.append(po.name == filters.purchase_order)
	if filters.department:
		conditions.append(po.custom_department == filters.department)
	if filters.pending_only or filters.overdue_only:
		conditions.append(pending_qty > 0)
	if filters.overdue_only:
		conditions.append(poi.schedule_date < today())
	return conditions


def get_leaf_warehouses(warehouse):
	"""The warehouse itself, or every shelf under it when a group is chosen."""
	lft, rgt = frappe.db.get_value("Warehouse", warehouse, ["lft", "rgt"])
	return frappe.get_all("Warehouse", filters={"lft": [">=", lft], "rgt": ["<=", rgt]}, pluck="name") or [
		warehouse
	]


def column(fieldname, label, fieldtype, width, options=None):
	return {
		"fieldname": fieldname,
		"label": label,
		"fieldtype": fieldtype,
		"width": width,
		"options": options,
	}

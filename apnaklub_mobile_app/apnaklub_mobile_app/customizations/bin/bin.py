# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Recalculate Bin quantities from the stock ledger and open documents.

Shared by the bulk recalculation in bulk.py. Only the quantity fields are written; ERPNext's own getters and
Bin methods do the calculation. A single Bin is recalculated with ERPNext's own "Recalculate Values" button.
"""

import frappe
from erpnext.stock.stock_balance import (
	get_balance_qty_from_sle,
	get_indented_qty,
	get_ordered_qty,
	get_planned_qty,
	get_reserved_qty,
)
from frappe.utils import flt

QTY_FIELDS = (
	"actual_qty",
	"ordered_qty",
	"indented_qty",
	"planned_qty",
	"reserved_qty",
	"reserved_qty_for_production",
	"reserved_qty_for_sub_contract",
	"reserved_qty_for_production_plan",
	"projected_qty",
)


def recalculate_bin(bin_name):
	"""Recalculate the quantity fields of a Bin; return {"before": {...}, "after": {...}}, or None if it is gone.

	Locks the Bin row (a lock wait timeout raises QueryTimeoutError). Does not commit or check permissions.
	"""
	if not frappe.db.sql("select name from `tabBin` where name = %s for update wait 10", bin_name):
		return None

	bin_doc = frappe.get_doc("Bin", bin_name)
	before = get_quantities(bin_doc)

	item_code, warehouse = bin_doc.item_code, bin_doc.warehouse
	bin_doc.actual_qty = get_balance_qty_from_sle(item_code, warehouse)
	bin_doc.reserved_qty = get_reserved_qty(item_code, warehouse)
	bin_doc.ordered_qty = get_ordered_qty(item_code, warehouse)
	bin_doc.indented_qty = get_indented_qty(item_code, warehouse)
	bin_doc.planned_qty = get_planned_qty(item_code, warehouse)
	bin_doc.update_reserved_qty_for_production()  # includes the production plan qty
	bin_doc.reserved_qty_for_sub_contract = get_reserved_qty_for_sub_contract(bin_doc)
	bin_doc.set_projected_qty()  # always: ERPNext's update_bin_qty skips it when nothing else changed

	after = get_quantities(bin_doc)
	# set_value, not save or db_update: those would also write back valuation rate and stock value
	# (dict() copy, because set_value adds modified and modified_by to its argument)
	frappe.db.set_value("Bin", bin_name, dict(after), update_modified=True)
	return {"before": before, "after": after}


def get_quantities(bin_doc):
	"""Current values of the quantity fields of a Bin."""
	return {field: flt(bin_doc.get(field)) for field in QTY_FIELDS}


def get_reserved_qty_for_sub_contract(bin_doc):
	"""Raw material reserved by Subcontracting Orders plus Purchase Orders (old flow)."""
	total = 0.0
	# ERPNext's method handles one doctype per call and overwrites the field, so add them up
	for subcontract_doctype in ("Subcontracting Order", "Purchase Order"):
		bin_doc.update_reserved_qty_for_sub_contracting(subcontract_doctype=subcontract_doctype)
		total += flt(bin_doc.reserved_qty_for_sub_contract)
	return total

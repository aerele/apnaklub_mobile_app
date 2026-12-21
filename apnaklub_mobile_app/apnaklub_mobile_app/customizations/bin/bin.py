# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Recalculate Bin quantities from the stock ledger and open documents.

Shared by the bulk recalculation in bulk.py. Only the quantity fields are written; the quantities are calculated
as ERPNext's own "Recalculate Values" button of a Bin does, which recalculates a single Bin.
"""

import frappe
from erpnext.stock.doctype.bin.bin import PROJECTED_QTY_ADDITIONS, PROJECTED_QTY_DEDUCTIONS
from erpnext.stock.stock_balance import get_balance_qty_from_sle
from frappe.utils import flt

QTY_FIELDS = (*PROJECTED_QTY_ADDITIONS, *PROJECTED_QTY_DEDUCTIONS, "projected_qty")


def recalculate_bin(bin_name):
	"""Recalculate the quantity fields of a Bin; return {"before": {...}, "after": {...}}, or None if it is gone.

	Locks the Bin row (a lock wait timeout raises QueryTimeoutError). Does not commit or check permissions.
	"""
	if not frappe.db.sql("select name from `tabBin` where name = %s for update wait 10", bin_name):
		return None

	bin_doc = frappe.get_doc("Bin", bin_name)
	before = get_quantities(bin_doc)

	# the stock qty only: core's set_stock_values_from_ledger would also set the valuation fields
	bin_doc.actual_qty = get_balance_qty_from_sle(bin_doc.item_code, bin_doc.warehouse)
	bin_doc.set_pending_and_reserved_qty()  # as core's Recalculate Values, without writing
	bin_doc.set_projected_qty()  # always: ERPNext's update_bin_qty skips it when nothing else changed

	after = get_quantities(bin_doc)
	# set_value, not save or db_update: those would also write back valuation rate and stock value
	# (dict() copy, because set_value adds modified and modified_by to its argument)
	frappe.db.set_value("Bin", bin_name, dict(after), update_modified=True)
	return {"before": before, "after": after}


def get_quantities(bin_doc):
	"""Current values of the quantity fields of a Bin."""
	return {field: flt(bin_doc.get(field)) for field in QTY_FIELDS}

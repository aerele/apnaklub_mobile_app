# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Recalculate Bin quantities from the stock ledger and open documents.

Backport of ERPNext v15's "Recalculate Bin Qty" button. Only the quantity fields are written; ERPNext's own
getters and Bin methods do the calculation.

REMOVE ON UPGRADE TO v15: delete the Bin entry in hooks.py (doctype_js), bin.js and `recalculate_bin_qty`
with its tests. Keep `recalculate_bin`: bulk.py uses it.
"""

import frappe
from erpnext.stock.stock_balance import (
	get_balance_qty_from_sle,
	get_indented_qty,
	get_ordered_qty,
	get_planned_qty,
	get_reserved_qty,
)
from frappe import _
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


@frappe.whitelist(methods=["POST"])
def recalculate_bin_qty(bin_name):
	"""Recalculate one Bin and return its new quantities."""
	if not isinstance(bin_name, str) or not bin_name:
		frappe.throw(_("Bin name must be text."), title=_("Invalid Bin"))
	frappe.has_permission("Repost Item Valuation", "write", throw=True)
	frappe.has_permission("Bin", "read", bin_name, throw=True)

	if frappe.db.transaction_writes:
		# the commit below would also save the caller's unfinished writes
		frappe.throw(_("Recalculate Bin Qty must run in its own request, before any other change."))
	frappe.db.commit()  # nothing is written yet; this only ends the open read view

	bin_row = frappe.db.get_value("Bin", bin_name, ["item_code", "warehouse"], as_dict=True)
	if not bin_row:
		frappe.throw(_("Bin not found"))
	if is_repost_pending(bin_row.item_code, bin_row.warehouse):
		frappe.throw(_("Stock reposting is still running for this item; try again after it finishes."))

	# commit before the lock: a posting committed while we wait for it must be visible to the reads after it
	frappe.db.commit()
	try:
		result = recalculate_bin(bin_name)
	except frappe.QueryTimeoutError:
		frappe.throw(
			_("Bin {0} is being updated by another transaction. Try again in a minute.").format(bin_name),
			title=_("Bin Busy"),
		)
	if result is None:
		frappe.throw(_("Bin not found"))

	frappe.db.commit()
	return result["after"]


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


def is_repost_pending(item_code, warehouse):
	"""Check for a queued Repost Item Valuation of this item and warehouse, by item or by transaction."""
	return bool(
		frappe.db.sql(
			"""select riv.name from `tabRepost Item Valuation` riv
		where riv.docstatus = 1 and riv.status in ('Queued', 'In Progress')
			and (
				(riv.based_on = 'Item and Warehouse' and riv.item_code = %(item)s and riv.warehouse = %(wh)s)
				or exists (
					select 1 from `tabStock Ledger Entry` sle
					where sle.voucher_type = riv.voucher_type and sle.voucher_no = riv.voucher_no
						and sle.item_code = %(item)s and sle.warehouse = %(wh)s
				)
			)
		limit 1""",
			{"item": item_code, "wh": warehouse},
		)
	)

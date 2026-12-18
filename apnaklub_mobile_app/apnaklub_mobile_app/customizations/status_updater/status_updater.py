"""apnaklub's over-limit rules, added to StatusUpdater.validate_qty through extend_doctype_class.

Core runs its own check first and stays the only check wherever it already gives apnaklub's result.
The extension then validates only what core skips but apnaklub limits:

- links core marks as not limited (validate_overflow False, for example Sales Order to Quotation),
- rows core leaves out of a qty limit (for example non-stock items),
- return invoice rows core leaves out of the billing limit,
- negative rates on documents core does not check for them.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, get_link_to_form

SELLING_SETTINGS = "Selling Settings"
BUYING_SETTINGS = "Buying Settings"
NEGATIVE_RATES_FIELD = "allow_negative_rates_for_items"


class ApnaklubStatusUpdater:
	"""Runs wherever core validates linked quantities: submit, cancel, a return invoice's save and
	Update Items, each time right after core has refreshed them."""

	def validate_qty(self):
		super().validate_qty()
		validate_linked_qty(self)


def validate_linked_qty(doc):
	"""Validate the linked rows core skipped."""
	doc.item_allowance = {}
	doc.global_qty_allowance = None
	doc.global_amount_allowance = None

	for args in doc.get("status_updater") or []:
		if "target_ref_field" in args:
			check_rows_core_skips(doc, args)


def check_rows_core_skips(doc, args):
	# the first row of this document pointing at each source row names the item in the error
	source_rows = {}
	for row in doc.get_all_children(args["source_dt"]):
		if row.get(args["join_field"]):
			source_rows.setdefault(row.get(args["join_field"]), row)

	checked_by_core = rows_core_checks(doc, args, source_rows)
	over_limit_rows = get_over_limit_rows(args, list(source_rows))

	for item in sorted(over_limit_rows, key=lambda item: source_rows[item.name].idx):
		# the item is taken from this document's row: target tables name it differently
		item["item_code"] = source_rows[item.name].get("item_code")
		item["idx"] = source_rows[item.name].idx
		item["target_ref_field"] = args["target_ref_field"].replace("_", " ")

		if item.name in checked_by_core:
			remember_allowance(doc, item, args)
		elif args.get("no_allowance"):
			item["reduce_by"] = item[args["target_field"]] - item[args["target_ref_field"]]
			if item["reduce_by"] > 0.01:
				doc.limits_crossed_error(args, item, "qty")
		elif item[args["target_ref_field"]]:
			doc.check_overflow_with_allowance(item, args)


def remember_allowance(doc, item, args):
	"""Cache the allowance for a row core already checked.

	All links of a document are checked in one pass and the first allowance read for an item is kept,
	so a later link of the same item reuses it (a Supplier Quotation row after its Material Request
	row gets the Buying allowance). The row is passed at its limit: core's own allowance lookup runs
	and fills the cache, and the row is not validated a second time.
	"""
	if args.get("no_allowance") or not item[args["target_ref_field"]]:
		return

	at_limit = frappe._dict(item)
	at_limit[args["target_field"]] = item[args["target_ref_field"]]
	doc.check_overflow_with_allowance(at_limit, args)


def get_over_limit_rows(args, target_names):
	"""Source rows already above their limit, whatever the item."""
	if not target_names:
		return []

	target = frappe.qb.DocType(args["target_dt"])
	ref_field, target_field = target[args["target_ref_field"]], target[args["target_field"]]
	return (
		frappe.qb.from_(target)
		.select(target.name, ref_field, target_field, target.parenttype, target.parent)
		.where(target.name.isin(target_names))
		.where(target.docstatus == 1)
		.where(ref_field < target_field)
		.run(as_dict=True)
	)


def rows_core_checks(doc, args, source_rows):
	"""Source rows core's own validate_qty limits for this link, so they are not validated twice."""
	if args.get("validate_overflow") is False or not source_rows:
		return set()

	if "qty" not in args["target_ref_field"]:
		# amount limit: core limits every row, except return rows that do not add to billing
		if not doc.get("is_return") or doc.docstatus == 2:
			return set(source_rows)
		if args.get("billing_flag") and not doc.get(args["billing_flag"]):
			return set()
		return {name for name, row in source_rows.items() if flt(row.get("qty")) * flt(row.get("rate")) > 0}

	if not frappe.get_meta(args["target_dt"]).has_field("item_code"):
		# core checks rows naming their item differently with its own rules
		return set(source_rows)

	# qty limit: ask core which rows it limits (stock items, bundles, subcontracted rows)
	return {item.name for item in doc.fetch_items_with_pending_qty(args, "item_code", list(source_rows))}


def get_selling_negative_rates():
	return frappe.db.get_single_value(SELLING_SETTINGS, NEGATIVE_RATES_FIELD)


def validate_negative_rates(doc, method=None):
	"""Before submit and cancel of documents whose negative rates core does not check (neither selling
	nor buying documents): negative rates need Selling Settings' approval."""
	if not any("target_ref_field" in args for args in doc.get("status_updater") or []):
		return
	if get_selling_negative_rates():
		return

	for row in doc.get_all_children():
		if row.get("item_code") and flt(row.get("rate")) < 0:
			frappe.throw(
				_(
					"For item {0}, rate must be a positive number. To Allow negative rates, enable {1} in {2}"
				).format(
					frappe.bold(row.item_code),
					frappe.bold(_("`Allow Negative rates for Items`")),
					get_link_to_form(SELLING_SETTINGS, SELLING_SETTINGS),
				)
			)


def follow_selling_negative_rates(doc, method=None):
	"""Buying Settings validate: buying documents allow negative rates only when Selling Settings does,
	so core's own check of buying documents follows the Selling Settings value."""
	selling_value = get_selling_negative_rates()
	if cint(doc.get(NEGATIVE_RATES_FIELD)) == cint(selling_value):
		return

	doc.set(NEGATIVE_RATES_FIELD, selling_value)
	frappe.msgprint(
		_("{0} follows {1}. Change it there.").format(
			frappe.bold(doc.meta.get_label(NEGATIVE_RATES_FIELD)),
			get_link_to_form(SELLING_SETTINGS, SELLING_SETTINGS),
		),
		alert=True,
	)


def sync_negative_rates_to_buying(doc, method=None):
	"""Selling Settings on_update: carry the negative rate flag over to Buying Settings."""
	frappe.db.set_single_value(BUYING_SETTINGS, NEGATIVE_RATES_FIELD, doc.get(NEGATIVE_RATES_FIELD))

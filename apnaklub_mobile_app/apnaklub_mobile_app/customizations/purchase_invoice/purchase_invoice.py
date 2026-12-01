import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import comma_or, flt, get_link_to_form, getdate, now, nowdate
from erpnext.controllers.status_updater import OverAllowanceError


@frappe.whitelist()
def get_landed_cost_voucher_pr_items(landed_cost_voucher):
    landed_cost_voucher = frappe.get_doc("Landed Cost Voucher", landed_cost_voucher)
    items = []
    for item in landed_cost_voucher.items:
        item_name= frappe.get_value("Item",item.item_code,'item_name')
        item_data = {
            'item_code': item.item_code,
            'item_name': item_name,
            'qty': item.qty,
            'amount': item.amount,
            'discount_applied': item.applicable_charges
        }
        items.append(item_data)
    grouped = {}
    for item in items:
        item_code = item['item_code']
        if item_code not in grouped:
            grouped[item_code] = { 'item_name': item['item_name'],'quantity': 0, 'amount': 0, 'discount_applied': 0}
        grouped[item_code]['quantity'] += item['qty']
        grouped[item_code]['amount'] += item['amount']
        grouped[item_code]['discount_applied'] += item['discount_applied']
    result = [
        {
            'item_code': key,
            'item_name': values['item_name'],
            'quantity': values['quantity'],
            'amount': values['amount'],
            'discount_applied': values['discount_applied']
        }
        for key, values in grouped.items()
    ]
    return result



def validate_qty(self):
    """Validates qty at row level"""
    self.item_allowance = {}
    self.global_qty_allowance = None
    self.global_amount_allowance = None

    for args in self.status_updater:
        if "target_ref_field" not in args:
            # if target_ref_field is not specified, the programmer does not want to validate qty / amount
            continue

        # get unique transactions to update
        for d in self.get_all_children():
            if not d.doctype == "Item Details":
                if hasattr(d, "qty") and d.qty < 0 and not self.get("is_return"):
                    frappe.throw(_("For an item {0}, quantity must be positive number").format(d.item_code))

                if hasattr(d, "qty") and d.qty > 0 and self.get("is_return"):
                    frappe.throw(_("For an item {0}, quantity must be negative number").format(d.item_code))

                if not frappe.db.get_single_value("Selling Settings", "allow_negative_rates_for_items"):
                    if hasattr(d, "item_code") and hasattr(d, "rate") and flt(d.rate) < 0:
                        frappe.throw(
                            _(
                                "For item {0}, rate must be a positive number. To Allow negative rates, enable {1} in {2}"
                            ).format(
                                frappe.bold(d.item_code),
                                frappe.bold(_("`Allow Negative rates for Items`")),
                                get_link_to_form("Selling Settings", "Selling Settings"),
                            ),
                        )

                if d.doctype == args["source_dt"] and d.get(args["join_field"]):
                    args["name"] = d.get(args["join_field"])

                    # get all qty where qty > target_field
                    item = frappe.db.sql(
                        """select item_code, `{target_ref_field}`,
                        `{target_field}`, parenttype, parent from `tab{target_dt}`
                        where `{target_ref_field}` < `{target_field}`
                        and name=%s and docstatus=1""".format(**args),
                        args["name"],
                        as_dict=1,
                    )
                    if item:
                        item = item[0]
                        item["idx"] = d.idx
                        item["target_ref_field"] = args["target_ref_field"].replace("_", " ")

                        # if not item[args['target_ref_field']]:
                        # 	msgprint(_("Note: System will not check over-delivery and over-booking for Item {0} as quantity or amount is 0").format(item.item_code))
                        if args.get("no_allowance"):
                            item["reduce_by"] = item[args["target_field"]] - item[args["target_ref_field"]]
                            if item["reduce_by"] > 0.01:
                                self.limits_crossed_error(args, item, "qty")

                        elif item[args["target_ref_field"]]:
                            self.check_overflow_with_allowance(item, args)
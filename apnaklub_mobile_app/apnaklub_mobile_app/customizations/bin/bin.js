// Copyright (c) 2026, Nirali Satapara and contributors
// For license information, please see license.txt

// Backport of ERPNext v15's "Recalculate Bin Qty" button.
// REMOVE ON UPGRADE TO v15 (see bin.py).
frappe.ui.form.on("Bin", {
	refresh(frm) {
		if (!frappe.model.can_write("Repost Item Valuation")) {
			return;
		}

		frm.add_custom_button(__("Recalculate Bin Qty"), () => {
			frappe.call({
				method: "apnaklub_mobile_app.apnaklub_mobile_app.customizations.bin.bin.recalculate_bin_qty",
				args: { bin_name: frm.doc.name },
				freeze: true,
				callback() {
					frappe.show_alert(__("Bin Qty Recalculated"), 2);
					frm.reload_doc();
				},
			});
		});
	},
});

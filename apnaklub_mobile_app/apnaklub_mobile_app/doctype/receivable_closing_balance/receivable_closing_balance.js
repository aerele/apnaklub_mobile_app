// Copyright (c) 2026, Nirali Satapara and contributors
// For license information, please see license.txt

// A closing balance is written only by its Receivable Closing Voucher, so nobody saves it from the form.
frappe.ui.form.on("Receivable Closing Balance", {
	refresh(frm) {
		frm.disable_save();
	},
});

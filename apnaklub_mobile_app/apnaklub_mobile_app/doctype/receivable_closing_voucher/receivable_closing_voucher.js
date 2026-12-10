// Copyright (c) 2026, Nirali Satapara and contributors
// For license information, please see license.txt

const RCV =
	"apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher";
const RETRY = __("Retry");

frappe.ui.form.on("Receivable Closing Voucher", {
	onload(frm) {
		if (frm.is_new() && !frm.doc.company) {
			frm.set_value("company", frappe.defaults.get_user_default("Company"));
		}
	},

	refresh(frm) {
		frm.remove_custom_button(RETRY);
		if (frm.doc.docstatus !== 1) return;
		if (frm.doc.status === "Failed") {
			add_retry_button(frm);
		} else if (["Queued", "In Progress"].includes(frm.doc.status)) {
			show_retry_if_stuck(frm);
		}
	},
});

// a closing marked as running with no job behind it is stuck
function show_retry_if_stuck(frm) {
	const name = frm.doc.name;
	frappe.call({
		method: `${RCV}.is_job_running`,
		type: "GET",
		args: { name },
		silent: true,
		callback: (r) => {
			// the form may have moved on to another document while the call ran
			if (frm.doc.name !== name || frm.doc.docstatus !== 1) return;
			if (!r.message) add_retry_button(frm);
		},
		error: () => {},
	});
}

function add_retry_button(frm) {
	frm.remove_custom_button(RETRY);
	frm.add_custom_button(RETRY, () => {
		// a second click while the first call runs must not queue the closing twice
		if (frm.__retrying) return;
		frm.__retrying = true;
		return frappe
			.xcall(`${RCV}.retry`, { name: frm.doc.name })
			.then(() => frm.reload_doc())
			.finally(() => {
				frm.__retrying = false;
			});
	});
}

// Copyright (c) 2023, Nirali Satapara and contributors
// For license information, please see license.txt

// Button to recalculate all Bins with reserved qty in the background (see customizations/bin/bulk.py)
frappe.provide("apnaklub.bin_recalculation");

frappe.ui.form.on("Apnaklub Settings", {
	refresh: function (frm) {
		if (!frappe.user.has_role("System Manager")) {
			return;
		}
		frm.add_custom_button(__("Recalculate Reserved Bins"), () => apnaklub.bin_recalculation.confirm());
	},
});

apnaklub.bin_recalculation.get_method = function (name) {
	return "apnaklub_mobile_app.apnaklub_mobile_app.customizations.bin.bulk." + name;
};

apnaklub.bin_recalculation.confirm = function () {
	frappe.call({
		method: apnaklub.bin_recalculation.get_method("get_bin_recalculation_info"),
		freeze: true,
		callback: (r) => {
			if (!r.message) {
				return;
			}
			frappe.confirm(
				apnaklub.bin_recalculation.get_message(r.message),
				apnaklub.bin_recalculation.start
			);
		},
	});
};

apnaklub.bin_recalculation.get_message = function ({ eligible, failed_reposts }) {
	const lines = [
		__("This will recalculate the stock quantities of {0} Bins that have reserved stock.", [
			format_number(cint(eligible), null, 0),
		]),
		__("It runs in the background and may take a few minutes. Do you want to continue?"),
	];
	if (cint(failed_reposts) > 0) {
		lines.push(
			__("{0} stock repost(s) have failed; fix them first or the actual quantities may be wrong.", [
				format_number(cint(failed_reposts), null, 0),
			])
		);
	}
	return lines.join("<br><br>");
};

apnaklub.bin_recalculation.start = function () {
	// Enter on the focused "Yes" button runs this callback twice (Frappe's key handler and the click).
	if (apnaklub.bin_recalculation.starting) {
		return;
	}
	apnaklub.bin_recalculation.starting = true;
	frappe.call({
		method: apnaklub.bin_recalculation.get_method("start_bin_recalculation"),
		freeze: true,
		callback: () =>
			frappe.show_alert({ message: __("Started in the background"), indicator: "green" }, 5),
		always: () => {
			apnaklub.bin_recalculation.starting = false;
		},
	});
};

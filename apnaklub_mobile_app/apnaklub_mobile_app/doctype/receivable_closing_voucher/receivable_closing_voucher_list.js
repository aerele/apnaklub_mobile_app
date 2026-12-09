// Copyright (c) 2026, Nirali Satapara and contributors
// For license information, please see license.txt

frappe.listview_settings["Receivable Closing Voucher"] = {
	add_fields: ["status"],
	get_indicator: function (doc) {
		const colors = {
			Draft: "gray",
			Queued: "orange",
			"In Progress": "blue",
			Completed: "green",
			Failed: "red",
			Canceled: "darkgrey",
		};
		return [__(doc.status), colors[doc.status] || "gray", "status,=," + doc.status];
	},
};

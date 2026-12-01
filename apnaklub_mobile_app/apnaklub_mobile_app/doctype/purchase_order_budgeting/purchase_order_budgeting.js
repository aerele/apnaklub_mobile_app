// Copyright (c) 2024, Nirali Satapara and contributors
// For license information, please see license.txt

frappe.ui.form.on('Purchase Order Budgeting', {
	// onload: function(frm) {
	// 	frappe.meta.get_docfield('PO Budget', 'remaining_budget',frm.doc.name).read_only = 1;
	// 	frappe.meta.get_docfield('PO Budget', 'utilized_amount',frm.doc.name).read_only = 1;
	// },
});
// frappe.ui.form.on("PO Budget", {
// 	budget: function (frm, cdt, cdn) {
// 		var child = locals[cdt][cdn];
// 		var remaining = child.budget - child.utilized_amount;
// 		frappe.model.set_value(cdt, cdn, "remaining_budget", remaining);
// 	},
// 	utilized_amount: function (frm, cdt, cdn) {
// 		var child = locals[cdt][cdn];
// 		if(child.utilized_amount == 0){
// 			var remaining = child.budget;
// 			frappe.model.set_value(cdt, cdn, "remaining_budget", remaining);
// 		}
// 	},
// 	start_date: function (frm, cdt, cdn) {
//         var child = locals[cdt][cdn];
//         var is_overlapping = false;
    
//         frm.doc.po_budget.forEach(function(row) {
//             if (row.name !== cdn && row.department === child.department) {
//                 if (row.start_date <= child.start_date && child.start_date <= row.end_date) {
//                     is_overlapping = true;
//                 }
//             }
//         });
    
//         if (is_overlapping) {
//             frappe.msgprint(__("The selected date range overlaps with another row for the same department."));
//             frappe.model.set_value(cdt, cdn, "start_date", null);
//         } else {
//             if (child.start_date) {
//                 const selectedDate = new Date(child.start_date);
//                 const lastDay = new Date(selectedDate.getFullYear(), selectedDate.getMonth() + 1, 0);
//                 frappe.model.set_value(cdt, cdn, "end_date", lastDay);
//             }
//         }
//     },
// });
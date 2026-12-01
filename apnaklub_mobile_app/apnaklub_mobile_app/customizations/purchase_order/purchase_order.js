frappe.ui.form.on('Purchase Order', {
    refresh: function (frm) {
        // frappe.db.get_single_value('Accounts Settings', 'custom_po_budgeting').then(value => {
            if (frm.doc.docstatus == 1) {
                frm.set_df_property('custom_po_budgeting_enable', 'hidden', 0);
            }
            else {
                frm.set_df_property('custom_po_budgeting_enable', 'hidden', 1);
            }
        // });

        frm.set_query("custom_approver_1", function () {
            return {
                query: "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.get_approver_1_users"
            };
        });
        frm.set_query("custom_approver_2", function () {
            return {
                query: "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.get_approver_2_users"
            };
        });
    },
    supplier: function (frm) {
        if (frm.doc.supplier) {
            frappe.db.get_value('Supplier', frm.doc.supplier, ['custom_department'])
                .then(r => {
                    if (r.message) {
                        let { custom_department } = r.message;
                        frm.set_value('custom_department', custom_department || '');
                    }
                });
        } else {
            frm.set_value('custom_department', '');
        }
    },
    custom_department: function (frm) {
        if (frm.doc.custom_department) {
            frappe.db.get_value('Department', frm.doc.custom_department, ['custom_approver_1', 'custom_approver_2'])
                .then(r => {
                    if (r.message) {
                        let { custom_approver_1, custom_approver_2 } = r.message;
                        frm.set_value('custom_approver_1', custom_approver_1 || '');
                        frm.set_value('custom_approver_2', custom_approver_2 || '');
                    }
                });
        } else {
            frm.set_value('custom_approver_1', '');
            frm.set_value('custom_approver_2', '');
        }
    }
});

// frappe.ui.form.on('Purchase Order Item', {
//     rate: function (frm, cdt, cdn) {
//         var d = locals[cdt][cdn];
//         var calc_price = 0;
//         frm.doc.items.forEach(function(d) { 
//             calc_price += d.rate * d.qty; 
//         });
//         frappe.call({
//             method: "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.check_amount",
//             args: {
//                 amount: calc_price,
//                 date: frm.doc.transaction_date,
//                 department: frm.doc.custom_department
//             },
//             callback: function (res) {
//                 if(res.message == 1){
//                     frappe.throw(__("PO amount exceeds the remaining budget."));
//                 }
//             },
//         });
//     },
// })
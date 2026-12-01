frappe.ui.form.on('Department', {
    refresh: function (frm){
        frm.set_query("custom_approver_1", function() {
            return {
                query: "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.get_approver_1_users"
            };
        });
        frm.set_query("custom_approver_2", function() {
            return {
                query: "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.get_approver_2_users"
            };
        });
    },
});
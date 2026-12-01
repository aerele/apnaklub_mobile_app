frappe.ui.form.on('Purchase Invoice', {

    custom_landed_cost_voucher: function (frm) {
        if (frm.doc.custom_landed_cost_voucher) {
            frappe.call({
                method: 'apnaklub_mobile_app.apnaklub_mobile_app.customizations.purchase_invoice.purchase_invoice.get_landed_cost_voucher_pr_items',
                args: {
                    landed_cost_voucher: frm.doc.custom_landed_cost_voucher
                },
                callback: function (r) {
                    if (r.message) {
                        const landedCostVoucher = r.message;
                        frm.clear_table('custom_item_details');
                        landedCostVoucher.forEach(function (row) {
                            const newRow = frm.add_child('custom_item_details');
                            newRow.item_name = row.item_name;
                            newRow.quantity = row.quantity;
                            newRow.amount = row.amount;
                            newRow.discount_applied = row.discount_applied;
                        });
                        frm.refresh_field('custom_item_details');
                    }
                }
            });
        }
        else{
            frm.clear_table('custom_item_details');
        }
    }
});
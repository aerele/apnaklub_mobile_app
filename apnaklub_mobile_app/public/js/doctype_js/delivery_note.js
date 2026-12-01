frappe.ui.form.on('Delivery Note', {
    onload_post_render: function (frm) {
        toggle_value_fields(frm);
    },
    refresh: function (frm) {
        toggle_value_fields(frm);
    },
    onload: function (frm) {
        toggle_value_fields(frm);
    },
    customer: function (frm) {
        toggle_value_fields(frm);
    },
})

function toggle_value_fields(frm) {
    const child_table_fields = [
        "incoming_rate",
        "rate",
        "net_rate",
        "base_rate",
        "amount",
        "net_amount",
        "cess_amount",
        "sgst_amount",
        "igst_amount",
        "cgst_amount",
        "base_net_rate",
        "base_amount",
        "base_net_amount"
    ];


    const user_roles = frappe.user_roles;

    if (user_roles.includes("Rate Viewer") && frm.doc.customer) {
        frappe.db.get_value("Customer", frm.doc.customer, "is_internal_customer")
            .then(r => {
                if (r.message.is_internal_customer) {
                    hide_child_table_fields(frm, child_table_fields);
                } else {
                    unhide_child_table_fields(frm, child_table_fields);
                }
                frm.refresh_field("items");
            });
    } else {
        unhide_child_table_fields(frm, child_table_fields);
        frm.refresh_field("items");
    }
}

function hide_child_table_fields(frm, child_table_fields) {
    if (frm.fields_dict["items"] && frm.fields_dict["items"].grid) {
        frm.fields_dict["items"].grid.set_column_disp(child_table_fields, false);
        frm.refresh_field('items');
    }
}

function unhide_child_table_fields(frm, child_table_fields) {
    if (frm.fields_dict["items"] && frm.fields_dict["items"].grid) {
        frm.fields_dict["items"].grid.set_column_disp(child_table_fields, true);
        frm.fields_dict["items"].grid.refresh();
    }
}

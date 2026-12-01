frappe.ui.form.on('Purchase Receipt', {
  onload: function (frm) {
    toggle_value_fields(frm);
    setTimeout(function () {
      if (frm.doc.is_internal_supplier && frm.doc.inter_company_reference) {
        frappe.db.get_value("Delivery Note", frm.doc.inter_company_reference, ['set_target_warehouse', 'pick_list'], function (r) {
          if (r.set_target_warehouse) {
            frm.set_value('set_from_warehouse', r.set_target_warehouse)
          }
          // if(r.pick_list){
          //   frappe.db.get_value("Pick List",r.pick_list,'set_target_warehouse', function(d){
          //     frm.set_value('target_warehouse', d.set_target_warehouse)
          //   })
          // }
        })
      }
    }, 500);
  },
  refresh: function (frm) {
    toggle_value_fields(frm);
  },
  supplier: function (frm) {
    toggle_value_fields(frm);
  },
  onload_post_render: function (frm) {
    toggle_value_fields(frm);
  },
})

function toggle_value_fields(frm) {
  const child_table_fields = [
    "rate",
    "base_rate",
    "net_rate",
    "amount",
    "net_amount",
    "cess_amount",
    "sgst_amount",
    "igst_amount",
    "cgst_amount",
    "taxable_value",
    "base_net_rate",
    "valuation_rate",
    "base_amount",
    "base_net_amount",
  ];

  const user_roles = frappe.user_roles;

  if (user_roles.includes("Rate Viewer") && frm.doc.supplier) {
    frappe.db.get_value("Supplier", frm.doc.supplier, "is_internal_supplier")
      .then(r => {
        if (r.message.is_internal_supplier) {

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

// frappe.ui.form.on('Pick List', {
//   refresh: function(frm){
//     if (frm.doc.purpose === 'Delivery') {
//       frm.remove_custom_button("Delivery Note", 'Create');
//       frm.add_custom_button(__('Delivery Note'), () => frm.trigger('create_delivery_note'), __('Create'));
//     }
//   },
//   create_delivery_note: (frm) => {
// 		frappe.model.open_mapped_doc({
// 			method: 'apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list.create_delivery_note',
// 			frm: frm
// 		});

// 	},
// })

//Mapping Parent Warehouse with Sales Order Set Warehouse
frappe.ui.form.on('Pick List', {
    onload: function (frm) {
        if (frm.doc.customer) {
            if (frm.doc.parent_warehouse == null && frm.doc.docstatus < 1) {
                frm.doc.locations.map(d => {
                    if (d.sales_order) {
                        frappe.db.get_value("Sales Order", d.sales_order, ["set_warehouse"], function (r) {
                            if (r.set_warehouse) {
                                frm.set_value("parent_warehouse", r.set_warehouse)
                                frappe.model.set_value(d.doctype, d.name, 'warehouse',r.set_warehouse)
                            }
                        })
                    }
                });
            }
        }
    },
})
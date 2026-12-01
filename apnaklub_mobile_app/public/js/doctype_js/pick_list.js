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
                set_warehouse_from_sales_orders(frm);
            }
        }
    },
})

// One request for all sales orders instead of one per row.
function set_warehouse_from_sales_orders(frm) {
    const rows = frm.doc.locations.filter(d => d.sales_order);
    const sales_orders = [...new Set(rows.map(d => d.sales_order))];
    if (!sales_orders.length) return;

    frappe.db.get_list("Sales Order", {
        filters: { name: ["in", sales_orders] },
        fields: ["name", "set_warehouse"],
        limit: sales_orders.length,
    }).then(result => {
        const warehouse_by_so = {};
        result.forEach(so => { warehouse_by_so[so.name] = so.set_warehouse; });

        // Parent warehouse comes from the first row whose sales order has one, so it is the same every time.
        const first = rows.find(d => warehouse_by_so[d.sales_order]);
        if (first) {
            frm.set_value("parent_warehouse", warehouse_by_so[first.sales_order]);
        }
        rows.forEach(d => {
            const warehouse = warehouse_by_so[d.sales_order];
            if (warehouse) {
                frappe.model.set_value(d.doctype, d.name, 'warehouse', warehouse);
            }
        });
    });
}
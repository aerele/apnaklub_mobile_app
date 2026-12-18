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
frappe.ui.form.on("Pick List", {
	onload: function (frm) {
		if (frm.doc.customer) {
			if (frm.doc.parent_warehouse == null && frm.doc.docstatus < 1) {
				set_warehouse_from_sales_orders(frm);
			}
		}
	},
	refresh: function (frm) {
		hide_delivery_note_button_while_a_draft_exists(frm);
	},
});

// As in v14, a Pick List with a draft Delivery Note offers no second one: the draft is submitted or deleted first.
// The server refuses it too, for the mobile app and the background job.
function hide_delivery_note_button_while_a_draft_exists(frm) {
	if (frm.doc.docstatus !== 1 || frm.doc.purpose !== "Delivery" || frm.doc.status === "Completed") return;
	// a user who cannot read Delivery Notes cannot make one either, and v14 showed no error here
	if (!frappe.model.can_read("Delivery Note")) return;

	const pick_list = frm.doc.name;
	frappe
		.xcall("erpnext.stock.doctype.pick_list.pick_list.get_existing_drafts", {
			source_name: pick_list,
			target_doctype: "Delivery Note",
		})
		.then((drafts) => {
			// the form may show another Pick List by the time the answer comes
			if (drafts.length && frm.doc.name === pick_list) {
				frm.remove_custom_button("Delivery Note", "Create");
			}
		})
		.catch((error) => {
			// the server still refuses a second Delivery Note; opening the form shows no error, as in v14
			console.error(error);
		});
}

// One request for all sales orders instead of one per row.
function set_warehouse_from_sales_orders(frm) {
	const rows = frm.doc.locations.filter((d) => d.sales_order);
	const sales_orders = [...new Set(rows.map((d) => d.sales_order))];
	if (!sales_orders.length) return;

	frappe.db
		.get_list("Sales Order", {
			filters: { name: ["in", sales_orders] },
			fields: ["name", "set_warehouse"],
			limit: sales_orders.length,
		})
		.then((result) => {
			const warehouse_by_so = {};
			result.forEach((so) => {
				warehouse_by_so[so.name] = so.set_warehouse;
			});

			// Parent warehouse comes from the first row whose sales order has one, so it is the same every time.
			const first = rows.find((d) => warehouse_by_so[d.sales_order]);
			if (first) {
				frm.set_value("parent_warehouse", warehouse_by_so[first.sales_order]);
			}
			rows.forEach((d) => {
				const warehouse = warehouse_by_so[d.sales_order];
				if (warehouse) {
					frappe.model.set_value(d.doctype, d.name, "warehouse", warehouse);
				}
			});
		});
}

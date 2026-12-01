// Copyright (c) 2024, Nirali Satapara and contributors
// For license information, please see license.txt

frappe.ui.form.on('PO Budgeting', {
    refresh: function (frm) {
        sort_table(frm)
    },
    onload: function (frm) {
        // frm.fields_dict.po_budget.grid.cannot_add_rows = true; 
        // frm.fields_dict.po_budget.grid.only_sortable(); 
        // frm.fields_dict.po_budget.grid.allow_bulk_edit = false; 
        // frm.refresh_field('po_budget');

    },
    
    custom_fiscal_year: function (frm) {
        if (frm.doc.custom_fiscal_year) {

            frappe.call(
                {
                    method: 'apnaklub_mobile_app.apnaklub_mobile_app.doctype.po_budgeting.po_budgeting.update_po_budget',
                    args: {
                        docname: frm.doc.name,
                        fiscal_year: frm.doc.custom_fiscal_year
                    },
                    callback: function (r) {
                        if (r.message) {
                            const fiscalYear = r.message;
                            frm.clear_table('po_budget');
                            for (let i = 0; i < 12; i++) {
                                const row = frm.add_child('po_budget');
                                row.department = frm.doc.department;
                                row.start_date = fiscalYear[i][0];
                                row.end_date = fiscalYear[i][1];
                            }
                            frm.refresh_field('po_budget');
                        }
                    }
                }
            )

        }
    },
});

function sort_table(frm) {
    if (frm.doc.budget_utilized && frm.doc.budget_utilized.length > 0) {
        // Sort the child table by date
        frm.doc.budget_utilized.sort((a, b) => {
            const dateA = frappe.datetime.str_to_obj(a.date || frappe.datetime.now_date());
            const dateB = frappe.datetime.str_to_obj(b.date || frappe.datetime.now_date());
            return dateA - dateB; // Ascending order
        });

        // Update the idx values to match the new order
        frm.doc.budget_utilized.forEach((row, index) => {
            row.idx = index + 1; // idx starts from 1
        });

        // Refresh the field to reflect the sorted data
        frm.refresh_field("budget_utilized");
    }
}
frappe.ui.form.on('PO Budget', {
    // form_render: function(frm){
    //    let item = locals[cdt][cdn];
    //    frappe.model.set_value(cdt, cdn, "department", frm.doc.name);
    //    frm.refresh();
    // },
    department: function (frm, cdt, cdn) {
        var child = locals[cdt][cdn];
        frappe.model.set_value(cdt, cdn, "department", frm.doc.department);
    },
    budget: function (frm, cdt, cdn) {
        var child = locals[cdt][cdn];
        var remaining = child.budget - child.utilized_amount;
        frappe.model.set_value(cdt, cdn, "remaining_budget", remaining);
    },
    start_date: function (frm, cdt, cdn) {
        var child = locals[cdt][cdn];
        var is_overlapping = false;

        frm.doc.po_budget.forEach(function (row) {
            if (row.name !== cdn && row.department === child.department) {
                if (row.start_date <= child.start_date && child.start_date <= row.end_date) {
                    is_overlapping = true;
                }
            }
        });

        if (is_overlapping) {
            frappe.msgprint(__("The selected date range overlaps with another row for the same department."));
            frappe.model.set_value(cdt, cdn, "start_date", null);
        } else {
            if (child.start_date) {
                const selectedDate = new Date(child.start_date);
                const lastDay = new Date(selectedDate.getFullYear(), selectedDate.getMonth() + 1, 0);
                frappe.model.set_value(cdt, cdn, "end_date", lastDay);
            }
        }
    },
});

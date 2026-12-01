frappe.ui.form.on('Payment Entry', {
	contact_person: function(frm) {
        if (frm.doc.contact_person){
            frappe.call({
            method: 'apnaklub_mobile_app.apnaklub_mobile_app.customizations.payment_entry.payment_entry.get_contact_person_details',
            args: {
                contact_person: frm.doc.contact_person
            },
            callback: function (r) {
                if (r.message) {
                    const contactPerson = r.message;
                    if (contactPerson.custom_supplier_email_2){
                        frm.set_value('custom_supplier_email_2', contactPerson.custom_supplier_email_2);
                    }
                    if (contactPerson.custom_supplier_email_3){
                        frm.set_value('custom_supplier_email_3', contactPerson.custom_supplier_email_3);
                    } 
                    if (contactPerson.custom_supplier_email_4){  
                        frm.set_value('custom_supplier_email_4', contactPerson.custom_supplier_email_4);    
                    } 
                }
            }
            });
        } else {
            frm.set_value('custom_supplier_email_2', "");
            frm.set_value('custom_supplier_email_3', "");
            frm.set_value('custom_supplier_email_4', "");
	    }
    }
})
    

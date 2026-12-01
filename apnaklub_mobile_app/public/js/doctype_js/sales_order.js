frappe.ui.form.on("Sales Order", {
  // refresh:function(frm){
  //   if (frm.doc.docstatus == 0){ 
  //   frm.remove_custom_button("Close", 'Status');
  //   }
  //   else if (frm.doc.docstatus == 1){
  //           frm.add_custom_button(__('Close'), () => {
  //             frm.cscript.update_status("Close", "Closed")
  //           }, __('Status'));
  //         }
  // }

  // setup: function(frm){
  //   setTimeout(() => {
  //     frm.remove_custom_button("Close", 'Status');
  //     if (frm.doc.docstatus == 1){
  //       frm.add_custom_button(__('Close'), () => {
  //         frm.cscript.update_status("Close", "Closed")
  //       }, __('Status'));
  //     }
  // }, 500);
  
  // }, 

})
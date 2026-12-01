import frappe

def after_insert(self, method):
	update_pick_list(self)

def update_pick_list(self):
	if self.reference_type == "Pick List" and self.reference_name and self.allocated_to:
		frappe.db.set_value(self.reference_type, self.reference_name, 'assigned_user', self.allocated_to)
		frappe.db.set_value(self.reference_type, self.reference_name, 'assigned_time', self.creation)
		

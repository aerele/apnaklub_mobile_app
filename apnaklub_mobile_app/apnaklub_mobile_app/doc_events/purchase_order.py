import frappe
from frappe import _
from erpnext.accounts.utils import get_fiscal_year
from frappe.utils import flt, today, get_datetime, get_url
from datetime import datetime
from frappe.utils.verified_command import get_signed_params
from frappe.model.workflow import (
	apply_workflow,
	get_workflow_name,
	get_workflow_state_field,
	has_approval_access,
	is_transition_condition_satisfied,
	send_email_alert,
)
from erpnext.buying.doctype.purchase_order.purchase_order import (
	update_status
)
def po_budgeting_enabled():
	"""Check if PO Budgeting is enabled in Accounts Settings."""
	return frappe.db.get_single_value("Accounts Settings", "custom_po_budgeting") == 1


def validate(self, method):
	if not po_budgeting_enabled():
		return
	check_amount(self, method)
	calculate_total(self)
	validate_po_date(self, method)

def on_submit(self,method):
	if po_budgeting_enabled():
 		self.db_set("custom_po_budgeting_enable", 1)

@frappe.whitelist()
def my_update_status(status, name):
	po = frappe.get_doc('Purchase Order', name)
	if po.custom_po_budgeting_enable == 1:
			if not po_budgeting_enabled():
				frappe.throw(_("Please enable PO Budgeting in Accounts Settings"))
	update_status(status, name)
	if not po_budgeting_enabled():
		return
	if status == 'Closed':
		po = frappe.get_doc('Purchase Order', name)
		on_close(po)
	if status == 'Submitted':
		po = frappe.get_doc('Purchase Order', name)
		date_obj = datetime.strptime(str(po.transaction_date), '%Y-%m-%d')
		fiscal_year = get_fiscal_year(po.transaction_date, as_dict=True)
		po_budgeting = frappe.get_all("PO Budgeting",filters={
					"department": po.custom_department,
					"custom_fiscal_year":fiscal_year["name"]
				},
				fields=["name"]
			)
		doc = frappe.get_doc("PO Budgeting", po_budgeting[0]['name'])
		# doc2 = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")
		for d in doc.po_budget:
			start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d.start_date, d.end_date])
			if start <= date_obj <= end:
				if flt(d.remaining_budget) < flt(po.grand_total) and po.custom_po_budgeting_enable == 1:
					frappe.throw(_("PO amount exceeds the remaining budget for the selected period. Please contact the Accounts Team."))
				# elif(po.custom_po_budgeting_enable == 0):
				# 	return
				else:
					reopen_po(po)

def on_update_after_submit(self, method):
	if self.custom_po_budgeting_enable == 1:
			if not po_budgeting_enabled():
				frappe.throw(_("Please enable PO Budgeting in Accounts Settings"))
	if self.status == "To Receive and Bill" and self.workflow_state == "Approved":
		if self.custom_po_budgeting_enable == 0 :
			po_budget_amount(self)
			self.reload()
	if not po_budgeting_enabled():
		return
	calculate_total(self)
	if self.status == "To Receive and Bill" and self.workflow_state == "Approved":
		if self.custom_po_budgeting_enable == 0 :
			po_budget_amount(self)
			self.reload()
		else:
			update_items(self)
			self.reload()

def po_budget_amount(self):
	try:
		date_obj = datetime.strptime(str(self.transaction_date), '%Y-%m-%d')
		fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
		po_budgeting = frappe.get_all("PO Budgeting",filters={
					"department": self.custom_department,
					"custom_fiscal_year":fiscal_year["name"]
				},
				fields=["name"]
			)
		doc = frappe.get_doc("PO Budgeting", po_budgeting[0]['name'])
		# doc2 = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")
		
		bill_amount = flt(self.grand_total) * (self.per_billed / 100 if self.per_billed != 0.0 else 1.0)
		
		frappe.db.set_value('Purchase Order', self.name, 'custom_reopen', 1)
		for d in doc.po_budget:
			start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d.start_date, d.end_date])
			if start <= date_obj <= end:
					for k in doc.budget_utilized:
						if k.po_reference_number == self.name:
							adjustment = bill_amount if self.per_billed == 0.0 else (flt(self.grand_total) - bill_amount)
							d.remaining_budget += adjustment
							d.utilized_amount -= adjustment
				
		for row in doc.budget_utilized:
			if row.po_reference_number == self.name:
				doc.remove(row)
		if self.per_billed != 0.0:
			doc.append('budget_utilized', {
				'po_reference_number': self.name,
				'date': self.transaction_date,
				'utilized_amount': bill_amount,
			})
		doc.save(ignore_permissions=True)
		doc.reload()
			
			# for d2 in doc2.po_budget:
			# 	if d2.department == self.custom_department:
			# 		start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d2.start_date, d2.end_date])
			# 		if start <= date_obj <= end:
			# 			adjustment = bill_amount if self.per_billed == 0.0 else (flt(self.grand_total) - bill_amount)
			# 			d2.remaining_budget += adjustment
			# 			d2.utilized_amount -= adjustment
			# doc2.reload()
			# doc2.save(ignore_permissions=True)
	except Exception as e:
		frappe.log_error(f"Error in status_change: {str(e)}", "PO Budgeting")

def calculate_total(self):
	total_qty_count = 0
	total_received_count = 0
	pr_submitted_count = 0
	for row in self.items:
		total_qty_count += flt(row.qty)
		total_received_count += flt(row.received_qty_saved)
		pr_submitted_count += flt(row.received_qty)
		
	self.db_set('total_qty_count' , total_qty_count)
	self.total_received_count = total_received_count
	self.pr_submitted_count = pr_submitted_count

def auto_close_po():
	purchase_orders = frappe.get_list('Purchase Order', filters={'docstatus': 1, 'status': 'To Receive', 'schedule_date': ('<', today())})
	for po in purchase_orders:
		purchase_order = frappe.get_doc('Purchase Order', po.name)
		purchase_order.update_status("Closed")

@frappe.whitelist()
def on_update(self, method):
	if not po_budgeting_enabled():
		return
	if self.workflow_state == "Approval Pending":
		first_budget_approval(self, method)
	if self.workflow_state == "Second Approval":
		second_budget_approval(self, method)

	try:
		date_obj = datetime.strptime(str(self.transaction_date), '%Y-%m-%d')
		fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
		po_budgeting = frappe.get_all("PO Budgeting",filters={
					"department": self.custom_department,
					"custom_fiscal_year":fiscal_year["name"]
				},
				fields=["name"]
			)
		doc = frappe.get_doc("PO Budgeting", po_budgeting[0]['name'])
		# doc2 = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")
		
		if self.status == "To Receive and Bill" and self.workflow_state == "Approved":
			for d in doc.po_budget:
				start_date = datetime.strptime(str(d.start_date), '%Y-%m-%d')
				end_date = datetime.strptime(str(d.end_date), '%Y-%m-%d')
				
				if start_date <= date_obj <= end_date:
					d.remaining_budget = flt(d.remaining_budget) - flt(self.grand_total)
					d.utilized_amount = flt(d.utilized_amount) + flt(self.grand_total)
					doc.append('budget_utilized', {
						'po_reference_number': self.name,
						'date': self.transaction_date,
						'utilized_amount': flt(self.grand_total)
					})
			doc.save(ignore_permissions=True)

			# for d2 in doc2.po_budget:
			# 	if d2.department == self.custom_department:
			# 		start_date = datetime.strptime(str(d2.start_date), '%Y-%m-%d')
			# 		end_date = datetime.strptime(str(d2.end_date), '%Y-%m-%d')

			# 		if start_date <= date_obj <= end_date:
			# 			d2.remaining_budget = flt(d2.remaining_budget) - flt(self.grand_total)
			# 			d2.utilized_amount = flt(d2.utilized_amount) + flt(self.grand_total)
			# doc2.reload()
			# doc2.save(ignore_permissions=True)

	except Exception as e:
		frappe.log_error(f"Error in status_change: {str(e)}", "PO Budgeting")

@frappe.whitelist()
def update_items(self):
	date_obj = datetime.strptime(str(self.transaction_date), '%Y-%m-%d')
	fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
	po_budgeting = frappe.get_all("PO Budgeting",filters={
				"department": self.custom_department,
				"custom_fiscal_year":fiscal_year["name"]
			},
			fields=["name"]
		)
	if not po_budgeting:
		frappe.throw(_("Please create a PO Budgeting with fiscal year for this department."))
	doc = frappe.get_doc("PO Budgeting", po_budgeting[0]['name'])
	# doc2 = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")
	for d in doc.po_budget:
		start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d.start_date, d.end_date])
		if start <= date_obj <= end:
			if flt(d.remaining_budget) < flt(self.grand_total):
				frappe.throw(_("PO amount exceeds the remaining budget for the selected period. Please contact the Accounts Team."))
			else:
				previous_amount = [d.utilized_amount for d in doc.budget_utilized 
									if d.po_reference_number == self.name]
				
				if len(previous_amount):
					previous_amount =previous_amount[0]
				else:
					previous_amount =0		
				updated_amount = self.grand_total
				if updated_amount == previous_amount:
					continue
				elif updated_amount < previous_amount:
					adjustment = previous_amount - updated_amount
					adjust_fn = lambda budget: (budget.remaining_budget + adjustment, budget.utilized_amount - adjustment)
				else:
					adjustment = updated_amount - previous_amount
					adjust_fn = lambda budget: (budget.remaining_budget - adjustment, budget.utilized_amount + adjustment)

				for d in doc.po_budget:
					start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d.start_date, d.end_date])
					if start <= date_obj <= end:
						d.remaining_budget, d.utilized_amount = adjust_fn(d)

				doc.budget_utilized = [d for d in doc.budget_utilized if d.po_reference_number != self.name]
				doc.append('budget_utilized', {
					'po_reference_number': self.name,
					'date': self.transaction_date,
					'utilized_amount': updated_amount,
				})
				doc.save(ignore_permissions=True)
				doc.reload()

				# for d2 in doc2.po_budget:
				# 	if d2.department == self.custom_department:
				# 		start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d2.start_date, d2.end_date])
				# 		if start <= date_obj <= end:
				# 			d2.remaining_budget, d2.utilized_amount = adjust_fn(d2)
				# doc2.reload()
				# doc2.save(ignore_permissions=True)
		
def on_close(self):
	try:
		if self.custom_po_budgeting_enable == 0:
			return
		date_obj = datetime.strptime(str(self.transaction_date), '%Y-%m-%d')
		fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
		po_budgeting = frappe.get_all("PO Budgeting",filters={
					"department": self.custom_department,
					"custom_fiscal_year":fiscal_year["name"]
				},
				fields=["name"]
			)
		doc = frappe.get_doc("PO Budgeting", po_budgeting[0]['name'])
		# doc2 = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")
		
		bill_amount = flt(self.grand_total) * (self.per_billed / 100 if self.per_billed != 0.0 else 1.0)
		
		if self.status == "Closed":
			frappe.db.set_value('Purchase Order', self.name, 'custom_reopen', 1)
			for d in doc.po_budget:
				start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d.start_date, d.end_date])
				if start <= date_obj <= end:
					adjustment = bill_amount if self.per_billed == 0.0 else (flt(self.grand_total) - bill_amount)
					d.remaining_budget += adjustment
					d.utilized_amount -= adjustment
					
			for row in doc.budget_utilized:
				if row.po_reference_number == self.name:
					doc.remove(row)
			if self.per_billed != 0.0:
				doc.append('budget_utilized', {
					'po_reference_number': self.name,
					'date': self.transaction_date,
					'utilized_amount': bill_amount,
				})
			doc.save(ignore_permissions=True)
			
			# for d2 in doc2.po_budget:
			# 	if d2.department == self.custom_department:
			# 		start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d2.start_date, d2.end_date])
			# 		if start <= date_obj <= end:
			# 			adjustment = bill_amount if self.per_billed == 0.0 else (flt(self.grand_total) - bill_amount)
			# 			d2.remaining_budget += adjustment
			# 			d2.utilized_amount -= adjustment
			# doc2.reload()
			# doc2.save(ignore_permissions=True)
	except Exception as e:
		frappe.log_error(f"Error in status_change: {str(e)}", "PO Budgeting")

@frappe.whitelist()
def reopen_po(self):
	try:
		if po_budgeting_enabled():
			frappe.db.set_value("Purchase Order", self.name,"custom_po_budgeting_enable",1)
		date_obj = datetime.strptime(str(self.transaction_date), '%Y-%m-%d')
		fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
		po_budgeting = frappe.get_all("PO Budgeting",filters={
					"department": self.custom_department,
					"custom_fiscal_year":fiscal_year["name"]
				},
				fields=["name"]
			)
		doc = frappe.get_doc("PO Budgeting", po_budgeting[0]['name'])					
		bill_amount = flt(self.grand_total) * (self.per_billed / 100 if self.per_billed != 0.0 else 1.0)	
		if self.status == "To Receive and Bill" and self.custom_reopen == '1':
			frappe.db.set_value('Purchase Order', self.name, 'custom_reopen', 2)
			for d in doc.po_budget:
				start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d.start_date, d.end_date])
				if start <= date_obj <= end:
					adjustment = bill_amount if self.per_billed == 0.0 else (flt(self.grand_total) - bill_amount)
					d.remaining_budget -= adjustment
					d.utilized_amount += adjustment
					
			for row in doc.budget_utilized:
				if row.po_reference_number == self.name:
					doc.remove(row)
			doc.append('budget_utilized', {
				'po_reference_number': self.name,
				'date': self.transaction_date,
				'utilized_amount': flt(self.grand_total),
			})
			doc.save(ignore_permissions=True)
			
			# for d2 in doc2.po_budget:
			# 	if d2.department == self.custom_department:
			# 		start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d2.start_date, d2.end_date])
			# 		if start <= date_obj <= end:
			# 			adjustment = bill_amount if self.per_billed == 0.0 else (flt(self.grand_total) - bill_amount)
			# 			d2.remaining_budget -= adjustment
			# 			d2.utilized_amount += adjustment
			# doc2.reload()
			# doc2.save(ignore_permissions=True)
	except Exception as e:
		frappe.log_error(f"Error in status_change: {str(e)}", "PO Budgeting")
	   
def on_cancel(self, method):
	if self.custom_reopen == '1':
		return 
	if not po_budgeting_enabled():
		return
	try:
			date_obj = datetime.strptime(str(self.transaction_date), '%Y-%m-%d')
			fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
			po_budgeting = frappe.get_all("PO Budgeting",filters={
						"department": self.custom_department,
						"custom_fiscal_year":fiscal_year["name"]
					},
					fields=["name"]
				)
			doc = frappe.get_doc("PO Budgeting", po_budgeting[0]['name'])
			# doc2 = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")
			if self.status == "Cancelled":
				for d in doc.po_budget:
					start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d.start_date, d.end_date])
					if start <= date_obj <= end:
						d.remaining_budget = flt(d.remaining_budget) + flt(self.grand_total)
						d.utilized_amount = flt(d.utilized_amount) - flt(self.grand_total) 
				
				for row in doc.budget_utilized:
					if row.po_reference_number == self.name:
						doc.remove(row)
				doc.save(ignore_permissions=True)
				# for d2 in doc2.po_budget:
				# 	if d2.department == self.custom_department:
				# 		start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d2.start_date, d2.end_date])
				# 		if start <= date_obj <= end:
				# 			d2.remaining_budget = flt(d2.remaining_budget) + flt(self.grand_total)
				# 			d2.utilized_amount = flt(d2.utilized_amount) - flt(self.grand_total)
				# doc2.reload()
				# doc2.save(ignore_permissions=True)

	except Exception as e:
		frappe.log_error(f"Error in status_change: {str(e)}", "PO Budgeting")

def first_budget_approval(self, method):
	if self.custom_approver_1 == '':
		pass
	else:
		if self.workflow_state == "Approval Pending":
			frappe.db.set_value('Purchase Order', self.name, 'custom_reopen', 0)
			date_obj = datetime.strptime(str(self.transaction_date), '%Y-%m-%d')
			fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
			po_budgeting = frappe.get_all("PO Budgeting",filters={
						"department": self.custom_department,
						"custom_fiscal_year":fiscal_year["name"]
					},
					fields=["name"]
				)
			doc = frappe.get_doc("PO Budgeting", po_budgeting[0]['name'])
			for d in doc.po_budget:
				start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d.start_date, d.end_date])
				if start <= date_obj <= end:
					remaining_budget = flt(d.remaining_budget)
					po_amount = flt(self.grand_total)
		
					email_template = frappe.get_doc("Email Template", 'PO Approval')
					my_attachments = [frappe.attach_print(self.doctype, self.name, file_name=self.name)]
					message = frappe.render_template(
								email_template.response, {
									"approve":  get_workflow_action_url("Approve", self, self.custom_approver_1),
									"name":self.name,
									"supplier_name":self.supplier,
									"date": self.transaction_date,
									"total_po": po_amount,
									"remaining_budget": remaining_budget
								})
					subject = email_template.subject
					frappe.sendmail(recipients=self.custom_approver_1,
									subject=subject,
									message=message,
									attachments=my_attachments,
									now=True,
									delayed=False)
 
def second_budget_approval(self, method):
	if self.custom_approver_2 == '':
		pass
	else:
		if self.workflow_state == "Second Approval":
			date_obj = datetime.strptime(str(self.transaction_date), '%Y-%m-%d')
			fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
			po_budgeting = frappe.get_all("PO Budgeting",filters={
						"department": self.custom_department,
						"custom_fiscal_year":fiscal_year["name"]
					},
					fields=["name"]
				)
			doc = frappe.get_doc("PO Budgeting", po_budgeting[0]['name'])
			for d in doc.po_budget:
				start, end = map(lambda date: datetime.strptime(str(date), '%Y-%m-%d'), [d.start_date, d.end_date])
				if start <= date_obj <= end:
					remaining_budget = flt(d.remaining_budget)
					po_amount = flt(self.grand_total)
					dept = frappe.get_doc("Department", self.custom_department) 
					if po_amount > dept.custom_approval_amount:
						email_template2 = frappe.get_doc("Email Template", 'PO Approval')
						my_attachments2 = [frappe.attach_print(self.doctype, self.name, file_name=self.name)]
						message2 = frappe.render_template(
									email_template2.response, {
										"approve":get_workflow_action_url2("Approve", self, self.custom_approver_2),
										"name":self.name,
										"supplier_name":self.supplier,
										"date": self.transaction_date,
										"total_po": po_amount,
										"remaining_budget": remaining_budget
									})
						subject2 = email_template2.subject
						frappe.sendmail(recipients=self.custom_approver_2,
										subject=subject2,
										message=message2,
										attachments=my_attachments2,
										now=True,
										delayed=False)

def get_workflow_action_url(action, self, user):
	apply_action_method = "/api/method/frappe.workflow.doctype.workflow_action.workflow_action.apply_action"
	params = {
		"doctype": self.get("doctype"),
		"docname": self.get("name"),
		"action": action,
		"current_state": get_doc_workflow_state(self),
		"user": user,
		"last_modified": self.get("modified"),
	}
	return get_url(apply_action_method + "?" + get_signed_params(params))

def get_workflow_action_url2(action, self, user):
	apply_action_method = "/api/method/frappe.workflow.doctype.workflow_action.workflow_action.apply_action"

	params = {
		"doctype": self.get("doctype"),
		"docname": self.get("name"),
		"action": action,
		"current_state": get_doc_workflow_state(self),
		"user": user,
		"last_modified": self.get("modified"),
	}
	return get_url(apply_action_method + "?" + get_signed_params(params))

def get_doc_workflow_state(doc):
	workflow_name = get_workflow_name(doc.get("doctype"))
	workflow_state_field = get_workflow_state_field(workflow_name)
	return doc.get(workflow_state_field)

@frappe.whitelist()
def reject_order(name):
	if not po_budgeting_enabled():
		return
	doc = frappe.get_doc("Purchase Order", name)
	doc.workflow_state = "Rejected"
	doc.save(ignore_permissions=True)
	
@frappe.whitelist()
def check_amount(self, method):
	fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
	if not self.custom_department:
		frappe.throw(_("Please Select Department"))
	po_budgeting = frappe.get_all("PO Budgeting",filters={
				"department": self.custom_department,
				"custom_fiscal_year":fiscal_year["name"]
			},
			fields=["name"]
		)
	if not po_budgeting:
		frappe.throw(_("Please create a PO Budgeting with fiscal year for this department."))
	doc = frappe.get_doc("PO Budgeting", po_budgeting[0]['name'])
	po_date = datetime.strptime(str(self.transaction_date), '%Y-%m-%d')
	for d in doc.po_budget:
		start_date = datetime.strptime(str(d.start_date), '%Y-%m-%d')
		end_date = datetime.strptime(str(d.end_date), '%Y-%m-%d')
		if start_date <= po_date <= end_date:
			if flt(d.remaining_budget) < flt(self.grand_total):
				frappe.throw(_("PO amount exceeds the remaining budget for the selected period. Please contact the Accounts Team."))


def validate_po_date(self, method):
	fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
	if not self.custom_department:
		frappe.throw(_("Please Select Department"))
	po_budgeting = frappe.get_all("PO Budgeting",filters={
				"department": self.custom_department,
				"custom_fiscal_year":fiscal_year["name"]
			},
			fields=["name"]
		)
	if not po_budgeting:
		frappe.throw(_("Please create a PO Budgeting with fiscal year for this department."))

	doc = frappe.get_doc("PO Budgeting", po_budgeting[0]['name'])
	po_date = datetime.strptime(str(self.transaction_date), '%Y-%m-%d')
	date_within_range = False
	for d in doc.po_budget:
		start = datetime.strptime(str(d.start_date), '%Y-%m-%d')
		end = datetime.strptime(str(d.end_date), '%Y-%m-%d')
		if start <= po_date <= end:
			date_within_range = True
			break
	
	if not date_within_range:
		frappe.throw(_("Purchase Order date is not within any budget date range for the specified department. Please contact the Accounts Team."))
	
@frappe.whitelist()
def get_approver_1_users(doctype, txt, searchfield, start, page_len, filters):
	return frappe.db.sql("""
		select u.name, concat(u.first_name, ' ', u.last_name)
		from tabUser u, `tabHas Role` r
		where u.name = r.parent and r.role = 'PO Approver_1' 
		and u.enabled = 1 and u.name like %s
	""", ("%" + txt + "%"))
 
@frappe.whitelist()
def get_approver_2_users(doctype, txt, searchfield, start, page_len, filters):
	return frappe.db.sql("""
		select u.name, concat(u.first_name, ' ', u.last_name)
		from tabUser u, `tabHas Role` r
		where u.name = r.parent and r.role = 'PO Approver_2' 
		and u.enabled = 1 and u.name like %s
	""", ("%" + txt + "%"))

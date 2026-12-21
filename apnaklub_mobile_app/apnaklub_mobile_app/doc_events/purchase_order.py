import json

import frappe
from erpnext.accounts.utils import get_fiscal_year
from erpnext.buying.doctype.purchase_order.purchase_order import update_status
from frappe import _
from frappe.model.document import Document
from frappe.model.workflow import (
	get_workflow_name,
	get_workflow_state_field,
)
from frappe.query_builder.functions import Concat
from frappe.utils import flt, get_url, getdate, today
from frappe.utils.verified_command import get_signed_params


def ensure_document(doc):
	"""These hooks are whitelisted, so they can also be called by URL with any value as `self`.

	Only Frappe's own hook call passes a real document; refuse anything else.
	"""
	if not isinstance(doc, Document):
		frappe.throw(_("Not permitted"), frappe.PermissionError)


# a submitted PO whose budget is booked: v16 shows "To Pay" in place of "To Receive and Bill" once a Payment Request is
# made for it, and the budget rules for the two are the same
BOOKED_PO_STATUSES = ("To Receive and Bill", "To Pay")


def po_budgeting_enabled():
	"""Check if PO Budgeting is enabled in Accounts Settings."""
	return frappe.db.get_single_value("Accounts Settings", "custom_po_budgeting") == 1


def validate(self, method):
	if not po_budgeting_enabled():
		return
	check_amount(self, method)
	calculate_total(self)
	validate_po_date(self, method)


def on_submit(self, method):
	if po_budgeting_enabled():
		self.db_set("custom_po_budgeting_enable", 1)


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def my_update_status(status, name):
	po = frappe.get_doc("Purchase Order", name)
	po.check_permission("submit")  # same rule ERPNext uses to show the Close / Re-open buttons
	if po.custom_po_budgeting_enable == 1:
		if not po_budgeting_enabled():
			frappe.throw(_("Please enable PO Budgeting in Accounts Settings"))
	update_status(status, name)
	if not po_budgeting_enabled():
		return
	if status == "Closed":
		po = frappe.get_doc("Purchase Order", name)
		on_close(po)
	if status == "Submitted":
		po = frappe.get_doc("Purchase Order", name)
		budgeting_name = get_po_budgeting_name(po)
		if not budgeting_name:
			return
		doc = frappe.get_doc("PO Budgeting", budgeting_name, for_update=True)
		# doc2 = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")
		d = get_budget_row(doc, po.transaction_date)
		if d:
			if flt(d.remaining_budget) < flt(po.grand_total) and po.custom_po_budgeting_enable == 1:
				frappe.throw(
					_(
						"PO amount exceeds the remaining budget for the selected period. Please contact the Accounts Team."
					)
				)
			# elif(po.custom_po_budgeting_enable == 0):
			# 	return
			else:
				reopen_po(po)


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist(methods=["POST"])
def my_close_or_unclose_purchase_orders(names, status):
	"""List view Close / Re-open with the same budget handling as the form.

	Core's list action calls the document method directly, so it skips the budget release and re-booking
	that `my_update_status` does for the form buttons. The checks and the rules for which orders change
	are core's; each change itself goes through `my_update_status`.
	"""
	frappe.has_permission("Purchase Order", "write", throw=True)

	names = json.loads(names)
	for name in names:
		if not isinstance(name, str):
			frappe.throw(_("Invalid name"), frappe.PermissionError)

		# doctype level permission alone would let a user restricted to one company change another company's orders
		po = frappe.get_lazy_doc("Purchase Order", name, check_permission="submit")
		if po.docstatus == 1:
			if status == "Closed":
				if po.status not in ("Cancelled", "Closed") and (
					po.per_received < 100 or po.per_billed < 100
				):
					my_update_status(status, name)
			else:
				if po.status == "Closed":
					# the form's Re-open button sends "Submitted", the status the budget re-booking listens for
					my_update_status("Submitted", name)
			po.update_blanket_order()

	frappe.local.message_log = []


def on_update_after_submit(self, method):
	if self.custom_po_budgeting_enable == 1:
		if not po_budgeting_enabled():
			frappe.throw(_("Please enable PO Budgeting in Accounts Settings"))
	if not po_budgeting_enabled():
		return
	if self.status in BOOKED_PO_STATUSES and self.workflow_state == "Approved":
		if self.custom_po_budgeting_enable == 0:
			po_budget_amount(self)
			self.reload()
	calculate_total(self)
	if self.status in BOOKED_PO_STATUSES and self.workflow_state == "Approved":
		if self.custom_po_budgeting_enable == 0:
			po_budget_amount(self)
			self.reload()
		else:
			update_items(self)
			self.reload()


def po_budget_amount(self):
	try:
		budgeting_name = get_po_budgeting_name(self)
		if not budgeting_name:
			return
		doc = frappe.get_doc("PO Budgeting", budgeting_name, for_update=True)
		# doc2 = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")

		bill_amount = flt(self.grand_total) * (self.per_billed / 100 if self.per_billed != 0.0 else 1.0)

		frappe.db.set_value("Purchase Order", self.name, "custom_reopen", 1)
		d = get_budget_row(doc, self.transaction_date)
		if d:
			for k in doc.budget_utilized:
				if k.po_reference_number == self.name:
					adjustment = (
						bill_amount if self.per_billed == 0.0 else (flt(self.grand_total) - bill_amount)
					)
					d.remaining_budget += adjustment
					d.utilized_amount -= adjustment

		for row in doc.budget_utilized:
			if row.po_reference_number == self.name:
				doc.remove(row)
		if self.per_billed != 0.0:
			doc.append(
				"budget_utilized",
				{
					"po_reference_number": self.name,
					"date": self.transaction_date,
					"utilized_amount": bill_amount,
				},
			)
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
	except Exception as error:
		raise_budget_error(self, "Budget update", error)


def calculate_total(self):
	total_qty_count = 0
	total_received_count = 0
	pr_submitted_count = 0
	for row in self.items:
		total_qty_count += flt(row.qty)
		total_received_count += flt(row.received_qty_saved)
		pr_submitted_count += flt(row.received_qty)

	self.db_set("total_qty_count", total_qty_count)
	self.total_received_count = total_received_count
	self.pr_submitted_count = pr_submitted_count


def auto_close_po():
	"""Close the fully billed POs not yet fully received, once their schedule date has passed.

	"To Pay" is also such a PO when a Payment Request was made for it. Each PO is closed on its own, so one that
	fails is logged and the others are still closed: the scheduler rolls back the whole run on an error.
	"""
	purchase_orders = frappe.get_list(
		"Purchase Order",
		filters={
			"docstatus": 1,
			"status": ("in", ("To Receive", "To Pay")),
			"per_billed": (">=", 100),
			"per_received": ("<", 100),
			"schedule_date": ("<", today()),
		},
	)
	for po in purchase_orders:
		frappe.db.savepoint("auto_close_po")
		try:
			purchase_order = frappe.get_doc("Purchase Order", po.name)
			purchase_order.update_status("Closed")
		except Exception:
			frappe.db.rollback(save_point="auto_close_po")
			frappe.log_error(
				title=_("Auto close of Purchase Order {0} failed").format(po.name),
				reference_doctype="Purchase Order",
				reference_name=po.name,
			)


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def on_update(self, method):
	ensure_document(self)
	if not po_budgeting_enabled():
		return
	if self.workflow_state == "Approval Pending":
		first_budget_approval(self, method)
	if self.workflow_state == "Second Approval":
		second_budget_approval(self, method)

	try:
		budgeting_name = get_po_budgeting_name(self)
		if not budgeting_name:
			return
		books_budget = self.status == "To Receive and Bill" and self.workflow_state == "Approved"
		# Lock the budget row while booking so two approvals in one department take turns. A plain read keeps
		# the snapshot from validate, whose `modified` is stale as soon as the other approval commits.
		doc = frappe.get_doc("PO Budgeting", budgeting_name, for_update=books_budget)
		# doc2 = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")

		if books_budget:
			d = get_budget_row(doc, self.transaction_date)
			if d:
				# validate checked a snapshot taken before the lock; check again on the locked, latest figure
				if flt(d.remaining_budget) < flt(self.grand_total):
					throw_over_budget()
				d.remaining_budget = flt(d.remaining_budget) - flt(self.grand_total)
				d.utilized_amount = flt(d.utilized_amount) + flt(self.grand_total)
				doc.append(
					"budget_utilized",
					{
						"po_reference_number": self.name,
						"date": self.transaction_date,
						"utilized_amount": flt(self.grand_total),
					},
				)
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

	except Exception as error:
		# a submitted PO that holds no budget would later release money it never booked
		raise_budget_error(self, "Budget booking", error)


@frappe.whitelist()
def update_items(self):
	ensure_document(self)
	fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
	po_budgeting = frappe.get_all(
		"PO Budgeting",
		filters={"department": self.custom_department, "custom_fiscal_year": fiscal_year["name"]},
		fields=["name"],
	)
	if not po_budgeting:
		frappe.throw(_("Please create a PO Budgeting with fiscal year for this department."))
	doc = frappe.get_doc("PO Budgeting", po_budgeting[0]["name"], for_update=True)
	# doc2 = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")
	d = get_budget_row(doc, self.transaction_date)
	if d:
		previous_amount = [
			row.utilized_amount for row in doc.budget_utilized if row.po_reference_number == self.name
		]

		if len(previous_amount):
			previous_amount = previous_amount[0]
		else:
			previous_amount = 0
		updated_amount = self.grand_total
		# the remaining budget already excludes this PO's booking, so only a raise has to fit in it
		if flt(d.remaining_budget) < flt(updated_amount) - flt(previous_amount):
			frappe.throw(
				_(
					"PO amount exceeds the remaining budget for the selected period. Please contact the Accounts Team."
				)
			)
		else:
			if updated_amount != previous_amount:
				if updated_amount < previous_amount:
					adjustment = previous_amount - updated_amount
					d.remaining_budget, d.utilized_amount = (
						d.remaining_budget + adjustment,
						d.utilized_amount - adjustment,
					)
				else:
					adjustment = updated_amount - previous_amount
					d.remaining_budget, d.utilized_amount = (
						d.remaining_budget - adjustment,
						d.utilized_amount + adjustment,
					)

				doc.budget_utilized = [
					row for row in doc.budget_utilized if row.po_reference_number != self.name
				]
				doc.append(
					"budget_utilized",
					{
						"po_reference_number": self.name,
						"date": self.transaction_date,
						"utilized_amount": updated_amount,
					},
				)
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
		budgeting_name = get_po_budgeting_name(self)
		if not budgeting_name:
			return
		doc = frappe.get_doc("PO Budgeting", budgeting_name, for_update=True)
		# doc2 = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")

		bill_amount = flt(self.grand_total) * (self.per_billed / 100 if self.per_billed != 0.0 else 1.0)

		if self.status == "Closed":
			frappe.db.set_value("Purchase Order", self.name, "custom_reopen", 1)
			d = get_budget_row(doc, self.transaction_date)
			if d:
				adjustment = bill_amount if self.per_billed == 0.0 else (flt(self.grand_total) - bill_amount)
				d.remaining_budget += adjustment
				d.utilized_amount -= adjustment

			for row in doc.budget_utilized:
				if row.po_reference_number == self.name:
					doc.remove(row)
			if self.per_billed != 0.0:
				doc.append(
					"budget_utilized",
					{
						"po_reference_number": self.name,
						"date": self.transaction_date,
						"utilized_amount": bill_amount,
					},
				)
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
	except Exception as error:
		raise_budget_error(self, "Close", error)


@frappe.whitelist()
def reopen_po(self):
	ensure_document(self)
	try:
		if po_budgeting_enabled():
			frappe.db.set_value("Purchase Order", self.name, "custom_po_budgeting_enable", 1)
		budgeting_name = get_po_budgeting_name(self)
		if not budgeting_name:
			return
		doc = frappe.get_doc("PO Budgeting", budgeting_name, for_update=True)
		bill_amount = flt(self.grand_total) * (self.per_billed / 100 if self.per_billed != 0.0 else 1.0)
		if self.status in BOOKED_PO_STATUSES and self.custom_reopen == "1":
			frappe.db.set_value("Purchase Order", self.name, "custom_reopen", 2)
			d = get_budget_row(doc, self.transaction_date)
			if d:
				adjustment = bill_amount if self.per_billed == 0.0 else (flt(self.grand_total) - bill_amount)
				d.remaining_budget -= adjustment
				d.utilized_amount += adjustment

			for row in doc.budget_utilized:
				if row.po_reference_number == self.name:
					doc.remove(row)
			doc.append(
				"budget_utilized",
				{
					"po_reference_number": self.name,
					"date": self.transaction_date,
					"utilized_amount": flt(self.grand_total),
				},
			)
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
	except Exception as error:
		raise_budget_error(self, "Re-open", error)


def on_cancel(self, method):
	if self.custom_reopen == "1":
		return
	if not po_budgeting_enabled():
		return
	try:
		budgeting_name = get_po_budgeting_name(self)
		if not budgeting_name:
			return
		doc = frappe.get_doc("PO Budgeting", budgeting_name, for_update=True)
		# doc2 = frappe.get_doc("Purchase Order Budgeting", "Purchase Order Budgeting")
		if self.status == "Cancelled":
			d = get_budget_row(doc, self.transaction_date)
			if d:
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

	except Exception as error:
		raise_budget_error(self, "Cancel", error)


def first_budget_approval(self, method):
	if self.custom_approver_1 == "":
		pass
	else:
		if self.workflow_state == "Approval Pending":
			frappe.db.set_value("Purchase Order", self.name, "custom_reopen", 0)
			doc = get_po_budgeting_for_approval(self)
			d = get_budget_row(doc, self.transaction_date)
			if d:
				remaining_budget = flt(d.remaining_budget)
				po_amount = flt(self.grand_total)

				email_template = frappe.get_cached_doc("Email Template", "PO Approval")
				my_attachments = [frappe.attach_print(self.doctype, self.name, file_name=self.name)]
				# nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
				message = frappe.render_template(
					email_template.response,
					{
						"approve": get_workflow_action_url("Approve", self, self.custom_approver_1),
						"name": self.name,
						"supplier_name": self.supplier,
						"date": self.transaction_date,
						"total_po": po_amount,
						"remaining_budget": remaining_budget,
					},
				)
				subject = email_template.subject
				frappe.sendmail(
					recipients=self.custom_approver_1,
					subject=subject,
					message=message,
					attachments=my_attachments,
					now=True,
					delayed=False,
				)


def second_budget_approval(self, method):
	if self.custom_approver_2 == "":
		pass
	else:
		if self.workflow_state == "Second Approval":
			doc = get_po_budgeting_for_approval(self)
			d = get_budget_row(doc, self.transaction_date)
			if d:
				remaining_budget = flt(d.remaining_budget)
				po_amount = flt(self.grand_total)
				approval_amount = frappe.db.get_value(
					"Department", self.custom_department, "custom_approval_amount"
				)
				if po_amount > approval_amount:
					email_template2 = frappe.get_cached_doc("Email Template", "PO Approval")
					my_attachments2 = [frappe.attach_print(self.doctype, self.name, file_name=self.name)]
					# nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
					message2 = frappe.render_template(
						email_template2.response,
						{
							"approve": get_workflow_action_url2("Approve", self, self.custom_approver_2),
							"name": self.name,
							"supplier_name": self.supplier,
							"date": self.transaction_date,
							"total_po": po_amount,
							"remaining_budget": remaining_budget,
						},
					)
					subject2 = email_template2.subject
					frappe.sendmail(
						recipients=self.custom_approver_2,
						subject=subject2,
						message=message2,
						attachments=my_attachments2,
						now=True,
						delayed=False,
					)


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
	doc.check_permission("write")
	doc.workflow_state = "Rejected"
	doc.save()


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def check_amount(self, method):
	ensure_document(self)
	fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
	if not self.custom_department:
		frappe.throw(_("Please Select Department"))
	po_budgeting = frappe.get_all(
		"PO Budgeting",
		filters={"department": self.custom_department, "custom_fiscal_year": fiscal_year["name"]},
		fields=["name"],
	)
	if not po_budgeting:
		frappe.throw(_("Please create a PO Budgeting with fiscal year for this department."))
	rows = get_month_rows(po_budgeting[0]["name"])
	d = find_budget_row(rows, self.transaction_date)
	if d and flt(d.remaining_budget) < flt(self.grand_total):
		frappe.throw(
			_(
				"PO amount exceeds the remaining budget for the selected period. Please contact the Accounts Team."
			)
		)


def validate_po_date(self, method):
	fiscal_year = get_fiscal_year(self.transaction_date, as_dict=True)
	if not self.custom_department:
		frappe.throw(_("Please Select Department"))
	po_budgeting = frappe.get_all(
		"PO Budgeting",
		filters={"department": self.custom_department, "custom_fiscal_year": fiscal_year["name"]},
		fields=["name"],
	)
	if not po_budgeting:
		frappe.throw(_("Please create a PO Budgeting with fiscal year for this department."))

	rows = get_month_rows(po_budgeting[0]["name"])
	if not find_budget_row(rows, self.transaction_date):
		frappe.throw(
			_(
				"Purchase Order date is not within any budget date range for the specified department. Please contact the Accounts Team."
			)
		)


@frappe.whitelist()
def get_approver_1_users(doctype, txt, searchfield, start, page_len, filters):
	return get_users_with_role("PO Approver_1", txt)


@frappe.whitelist()
def get_approver_2_users(doctype, txt, searchfield, start, page_len, filters):
	return get_users_with_role("PO Approver_2", txt)


def get_users_with_role(role, txt):
	"""Enabled users with this role whose id contains txt: (id, full name) rows for a link search."""
	user = frappe.qb.DocType("User")
	has_role = frappe.qb.DocType("Has Role")
	return (
		frappe.qb.from_(user)
		.join(has_role)
		.on(user.name == has_role.parent)
		.select(user.name, Concat(user.first_name, " ", user.last_name))
		.where((has_role.role == role) & (user.enabled == 1) & user.name.like(f"%{txt}%"))
		.run()
	)


def get_po_budgeting_for_approval(po):
	"""The department's PO Budgeting for the PO's fiscal year, or a clear error."""
	name = get_po_budgeting_name(po)
	if not name:
		fiscal_year = get_fiscal_year(po.transaction_date, as_dict=True)
		frappe.throw(
			_(
				"No PO Budgeting found for department {0} for fiscal year {1}. Please contact the Accounts Team."
			).format(po.custom_department, fiscal_year["name"])
		)
	return frappe.get_doc("PO Budgeting", name)


def get_po_budgeting_name(po):
	"""Name of the PO Budgeting for the PO's department and fiscal year, or None if there is none."""
	fiscal_year = get_fiscal_year(po.transaction_date, as_dict=True)
	return frappe.db.get_value(
		"PO Budgeting", {"department": po.custom_department, "custom_fiscal_year": fiscal_year["name"]}
	)


def throw_over_budget():
	frappe.throw(
		_("PO amount exceeds the remaining budget for the selected period. Please contact the Accounts Team.")
	)


def raise_budget_error(po, action, error):
	"""Fail closed when a change to the PO's budget fails, so the PO action is rolled back with it.

	Logging and carrying on would finish the action with the budget unchanged: a cancelled PO whose money
	never comes back, or a close that marks the PO as refunded without refunding it, so a later re-open
	books it twice. Call it from an except block: it raises the error again.
	"""
	if isinstance(error, frappe.TimestampMismatchError):
		frappe.throw(
			_(
				"The budget for department {0} was updated by another request at the same time. Please try again."
			).format(po.custom_department),
			exc=frappe.TimestampMismatchError,
		)
	if not isinstance(error, frappe.ValidationError):
		# an unexpected error: keep the traceback. An expected refusal such as the over-budget message is shown as is.
		log_budget_error(po, action)
	raise error


def log_budget_error(po, action):
	"""Log an unexpected budget error with the PO and the traceback."""
	frappe.log_error(
		title=f"PO Budgeting: {action} failed for {po.name}",
		reference_doctype="Purchase Order",
		reference_name=po.name,
	)


def get_budget_row(budgeting, date):
	"""First PO Budget row of a loaded PO Budgeting whose period contains date, or None."""
	return find_budget_row(budgeting.po_budget, date)


def find_budget_row(rows, date):
	"""First row whose period contains date, or None.

	Rows are whole months, so at most one should match. Taking the first one means a
	duplicated row can't send two emails or move the budget twice.
	"""
	date = getdate(date)
	for row in rows:
		if row.start_date and row.end_date and getdate(row.start_date) <= date <= getdate(row.end_date):
			return row
	return None


def get_month_rows(po_budgeting):
	"""The month rows of a PO Budgeting, read like get_doc reads them, without the Budget Utilized history.

	Budget Utilized gains a row per PO, so loading the whole document gets slower all year.
	"""
	return frappe.get_all(
		"PO Budget",
		filters={"parent": po_budgeting, "parenttype": "PO Budgeting", "parentfield": "po_budget"},
		fields=["start_date", "end_date", "remaining_budget"],
		order_by="idx asc",
	)

"""PO budget flow: deduction on approval, over-budget block, refund on cancel, switch off, missing budget."""

import json
from contextlib import contextmanager
from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.payment_request.payment_request import make_payment_request
from erpnext.accounts.utils import get_fiscal_year
from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_invoice
from erpnext.controllers.accounts_controller import update_child_qty_rate
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, nowdate
from frappe.utils.nestedset import get_root_of

from apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order import (
	auto_close_po,
	my_update_status,
	on_update_after_submit,
	po_budget_amount,
)
from apnaklub_mobile_app.apnaklub_mobile_app.doctype.po_budgeting.po_budgeting import (
	POBudgeting,
	update_po_budget,
)

DEPARTMENT_NAME = "PO Budget Test Dept"
NO_BUDGET_DEPARTMENT_NAME = "PO Budget Test Dept Without Budget"
SUPPLIER = "PO Budget Test Supplier"
SUPPLIER_GROUP = "_Test Supplier Group"
ITEM = "PO-BUDGET-TEST-ITEM"
MONTHLY_BUDGET = 10000
CORE_CLOSE_OR_UNCLOSE = (
	"erpnext.buying.doctype.purchase_order.purchase_order.close_or_unclose_purchase_orders"
)


class TestPOBudget(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_production_only_fields()
		disable_po_workflows()
		cls.company = frappe.db.get_value("Company", {}, "name")
		cls.warehouse = frappe.db.get_value("Warehouse", {"company": cls.company, "is_group": 0}, "name")
		cls.department = make_department(cls.company)
		cls.department_without_budget = make_department(cls.company, NO_BUDGET_DEPARTMENT_NAME)
		make_supplier()
		make_item()
		make_po_budgeting(cls.department)

	def setUp(self):
		# Each test starts from the full budget; the class data stays.
		frappe.db.savepoint("po_budget_test")
		set_po_budgeting(True)

	def tearDown(self):
		frappe.db.rollback(save_point="po_budget_test")

	def test_po_within_budget_is_deducted_on_approval(self):
		po = self.make_approved_po(rate=4000)

		row = self.budget_row()
		self.assertEqual(flt(row.remaining_budget), MONTHLY_BUDGET - 4000)
		self.assertEqual(flt(row.utilized_amount), 4000)
		self.assertEqual(self.utilized_rows(po.name), [4000])

	def test_po_over_budget_is_blocked(self):
		with self.assertRaisesRegex(frappe.ValidationError, "exceeds the remaining budget"):
			self.make_po(rate=MONTHLY_BUDGET + 2000).insert()

		row = self.budget_row()
		self.assertEqual(flt(row.remaining_budget), MONTHLY_BUDGET)
		self.assertEqual(flt(row.utilized_amount), 0)

	def test_cancelled_po_gives_budget_back(self):
		po = self.make_approved_po(rate=4000)
		po.reload()
		po.cancel()

		row = self.budget_row()
		self.assertEqual(flt(row.remaining_budget), MONTHLY_BUDGET)
		self.assertEqual(flt(row.utilized_amount), 0)
		self.assertEqual(self.utilized_rows(po.name), [])

	def test_budgeting_switched_off_skips_check_and_deduction(self):
		set_po_budgeting(False)
		self.make_approved_po(rate=MONTHLY_BUDGET + 2000)

		row = self.budget_row()
		self.assertEqual(flt(row.remaining_budget), MONTHLY_BUDGET)
		self.assertEqual(flt(row.utilized_amount), 0)

	def test_budget_check_does_not_read_utilized_history(self):
		"""Budget Utilized gains a row per PO; the save-time checks must not load it."""
		budgeting = frappe.get_doc("PO Budgeting", self.department)
		for i in range(300):
			budgeting.append(
				"budget_utilized",
				{"po_reference_number": f"OLD-PO-{i}", "date": nowdate(), "utilized_amount": 1},
			)
		budgeting.flags.ignore_links = True
		budgeting.save()

		from apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order import validate

		with record_queries() as queries:
			validate(self.make_po(rate=4000), None)

		self.assertTrue(any("tabPO Budget`" in q for q in queries), "the month rows were not read at all")
		self.assertFalse([q for q in queries if "tabBudget Utilized" in q])

	def test_update_after_submit_without_po_budgeting(self):
		set_po_budgeting(False)
		po = self.make_approved_po(rate=4000, department=self.department_without_budget)
		existing_error_logs = frappe.db.count("Error Log")

		on_update_after_submit(po, None)
		self.assertEqual(frappe.db.count("Error Log"), existing_error_logs)

	def test_cancel_po_without_po_budgeting(self):
		set_po_budgeting(False)
		po = self.make_approved_po(rate=4000, department=self.department_without_budget)
		set_po_budgeting(True)
		existing_error_logs = frappe.db.count("Error Log")

		po.reload()
		po.cancel()
		self.assertEqual(po.docstatus, 2)
		self.assertEqual(frappe.db.count("Error Log"), existing_error_logs)

	def test_close_po_after_po_budgeting_is_removed(self):
		po = self.make_approved_po(rate=4000)
		frappe.db.set_value("PO Budgeting", self.department, "department", "_Test Other Department")
		existing_error_logs = frappe.db.count("Error Log")

		my_update_status("Closed", po.name)
		self.assertEqual(frappe.db.get_value("Purchase Order", po.name, "status"), "Closed")
		self.assertEqual(frappe.db.count("Error Log"), existing_error_logs)

	def test_form_close_releases_budget_and_reopen_books_it_again(self):
		po = self.make_approved_po(rate=4000)

		my_update_status("Closed", po.name)
		self.assert_budget(remaining=MONTHLY_BUDGET, utilized=0, rows=[])

		my_update_status("Submitted", po.name)
		self.assert_budget(remaining=MONTHLY_BUDGET - 4000, utilized=4000, rows=[4000])

	def test_list_close_releases_budget_and_reopen_books_it_again(self):
		"""The list view action must leave the budget as the form's Close and Re-open buttons do."""
		po = self.make_approved_po(rate=4000)

		self.list_view_action([po.name], "Closed")
		self.assertEqual(frappe.db.get_value("Purchase Order", po.name, "status"), "Closed")
		self.assert_budget(remaining=MONTHLY_BUDGET, utilized=0, rows=[])

		self.list_view_action([po.name], "Draft")
		self.assertEqual(frappe.db.get_value("Purchase Order", po.name, "status"), "To Receive and Bill")
		self.assert_budget(remaining=MONTHLY_BUDGET - 4000, utilized=4000, rows=[4000])

	def test_form_close_then_list_reopen_does_not_leave_the_po_unbooked(self):
		po = self.make_approved_po(rate=4000)

		my_update_status("Closed", po.name)
		self.list_view_action([po.name], "Draft")

		self.assert_budget(remaining=MONTHLY_BUDGET - 4000, utilized=4000, rows=[4000])

	def test_list_close_handles_every_selected_po(self):
		first = self.make_approved_po(rate=4000)
		second = self.make_approved_po(rate=1000)

		self.list_view_action([first.name, second.name], "Closed")

		self.assert_budget(remaining=MONTHLY_BUDGET, utilized=0, rows=[])

	def test_booking_failure_fails_the_submit_and_books_nothing(self):
		"""A budget that cannot be saved must not leave a submitted PO that holds no budget."""
		po = self.make_po(rate=4000).insert()
		frappe.db.savepoint("before_submit")

		with patch.object(POBudgeting, "save", side_effect=frappe.TimestampMismatchError):
			with self.assertRaisesRegex(frappe.ValidationError, "Please try again"):
				po.submit()
		# the request would roll back on the error; do the same here
		frappe.db.rollback(save_point="before_submit")

		self.assertEqual(frappe.db.get_value("Purchase Order", po.name, "docstatus"), 0)
		self.assertEqual(frappe.db.get_value("Purchase Order", po.name, "custom_po_budgeting_enable"), 0)
		self.assert_budget(remaining=MONTHLY_BUDGET, utilized=0, rows=[])

	def test_booking_is_refused_when_the_locked_budget_is_too_low(self):
		"""validate reads a snapshot; the booking itself checks the latest figure under the row lock."""
		po = self.make_po(rate=4000).insert()
		frappe.db.set_value(
			"PO Budget",
			{"parent": self.department, "start_date": ("<=", nowdate()), "end_date": (">=", nowdate())},
			"remaining_budget",
			1000,
		)

		with patch("apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.check_amount"):
			with self.assertRaisesRegex(frappe.ValidationError, "exceeds the remaining budget"):
				po.submit()

	def test_close_failure_fails_the_close_and_keeps_the_budget(self):
		"""A failed release must not leave the PO closed and marked as refunded: a re-open would book it twice."""
		po = self.make_approved_po(rate=4000)
		reopen_mark = frappe.db.get_value("Purchase Order", po.name, "custom_reopen")

		with self.budget_save_fails(), self.assertRaisesRegex(frappe.ValidationError, "Please try again"):
			my_update_status("Closed", po.name)

		self.assertNotEqual(frappe.db.get_value("Purchase Order", po.name, "status"), "Closed")
		self.assertEqual(frappe.db.get_value("Purchase Order", po.name, "custom_reopen"), reopen_mark)
		self.assert_budget(remaining=MONTHLY_BUDGET - 4000, utilized=4000, rows=[4000])

	def test_reopen_failure_fails_the_reopen_and_keeps_the_budget(self):
		po = self.make_approved_po(rate=4000)
		my_update_status("Closed", po.name)

		with self.budget_save_fails(), self.assertRaisesRegex(frappe.ValidationError, "Please try again"):
			my_update_status("Submitted", po.name)

		self.assertEqual(frappe.db.get_value("Purchase Order", po.name, "status"), "Closed")
		self.assert_budget(remaining=MONTHLY_BUDGET, utilized=0, rows=[])

	def test_cancel_failure_fails_the_cancel_and_keeps_the_budget(self):
		"""A cancelled PO whose money never comes back would shrink the department's budget for good."""
		po = self.make_approved_po(rate=4000)
		po.reload()

		with self.budget_save_fails(), self.assertRaisesRegex(frappe.ValidationError, "Please try again"):
			po.cancel()

		self.assertEqual(frappe.db.get_value("Purchase Order", po.name, "docstatus"), 1)
		self.assert_budget(remaining=MONTHLY_BUDGET - 4000, utilized=4000, rows=[4000])

	def test_an_unexpected_budget_error_is_logged_and_raised(self):
		po = self.make_approved_po(rate=4000)
		po.reload()
		existing_error_logs = frappe.db.count("Error Log")

		with self.budget_save_fails(RuntimeError("disk full")), self.assertRaises(RuntimeError):
			po_budget_amount(po)

		self.assertEqual(frappe.db.count("Error Log"), existing_error_logs + 1)

	def test_every_budget_change_reads_the_budget_under_a_row_lock(self):
		"""Two changes to one department's budget at once must take turns, not overwrite each other."""
		po = self.make_po(rate=4000).insert()  # saving a draft books nothing, so it reads without a lock
		with patch("frappe.get_doc", wraps=frappe.get_doc) as get_doc:
			po.submit()
			my_update_status("Closed", po.name)
			my_update_status("Submitted", po.name)
			po.reload()
			po.cancel()

		budget_reads = [call for call in get_doc.call_args_list if call.args[:1] == ("PO Budgeting",)]
		self.assertGreaterEqual(len(budget_reads), 4)  # booking, close, re-open check and re-open, cancel
		self.assertTrue(all(call.kwargs.get("for_update") for call in budget_reads), budget_reads)

	def test_a_raise_that_fits_in_the_remaining_budget_is_booked(self):
		po = self.make_approved_po(rate=7000)

		self.update_items(po, rate=8000)

		self.assert_budget(remaining=MONTHLY_BUDGET - 8000, utilized=8000, rows=[8000])

	def test_a_raise_beyond_the_remaining_budget_is_refused(self):
		po = self.make_approved_po(rate=7000)

		frappe.db.savepoint("before_update_items")
		with self.assertRaisesRegex(frappe.ValidationError, "exceeds the remaining budget"):
			self.update_items(po, rate=MONTHLY_BUDGET + 1000)
		frappe.db.rollback(save_point="before_update_items")

		self.assert_budget(remaining=MONTHLY_BUDGET - 7000, utilized=7000, rows=[7000])

	def test_lowering_the_total_is_allowed_when_the_budget_is_used_up(self):
		po = self.make_approved_po(rate=9000)

		self.update_items(po, rate=8000)

		self.assert_budget(remaining=MONTHLY_BUDGET - 8000, utilized=8000, rows=[8000])

	def test_a_po_with_a_payment_request_is_booked_on_update_items(self):
		po = self.make_approved_po(rate=4000)
		self.make_payment_request(po)

		self.update_items(po, rate=5000)

		self.assertEqual(frappe.db.get_value("Purchase Order", po.name, "status"), "To Pay")
		self.assert_budget(remaining=MONTHLY_BUDGET - 5000, utilized=5000, rows=[5000])

	def test_a_po_with_a_payment_request_is_booked_again_on_reopen(self):
		po = self.make_approved_po(rate=4000)
		self.make_payment_request(po)

		my_update_status("Closed", po.name)
		self.assert_budget(remaining=MONTHLY_BUDGET, utilized=0, rows=[])
		my_update_status("Submitted", po.name)

		self.assertEqual(frappe.db.get_value("Purchase Order", po.name, "status"), "To Pay")
		self.assert_budget(remaining=MONTHLY_BUDGET - 4000, utilized=4000, rows=[4000])

	def test_auto_close_closes_each_due_po_and_logs_one_that_fails(self):
		set_po_budgeting(False)  # closing past due POs does not depend on the budget
		failing, billed = self.make_due_billed_po(), self.make_due_billed_po()
		billed_to_pay = self.make_due_billed_po()
		self.make_payment_request(billed_to_pay)
		unbilled_to_pay = self.make_approved_po(rate=1000)
		self.make_payment_request(unbilled_to_pay)
		frappe.db.set_value("Purchase Order", unbilled_to_pay.name, "schedule_date", add_days(nowdate(), -1))
		statuses = {
			po.name: frappe.db.get_value("Purchase Order", po.name, "status")
			for po in (billed_to_pay, unbilled_to_pay)
		}
		self.assertEqual(set(statuses.values()), {"To Pay"})

		purchase_order_class = type(frappe.get_doc("Purchase Order", failing.name))
		update_status = purchase_order_class.update_status

		def fail_for_one(doc, status):
			if doc.name == failing.name:
				raise frappe.ValidationError("closing this PO fails")
			return update_status(doc, status)

		with patch.object(purchase_order_class, "update_status", fail_for_one):
			auto_close_po()

		status = lambda po: frappe.db.get_value("Purchase Order", po.name, "status")  # noqa: E731
		self.assertEqual(status(failing), "To Receive")
		self.assertEqual(status(billed), "Closed")
		self.assertEqual(status(billed_to_pay), "Closed")
		self.assertEqual(status(unbilled_to_pay), "To Pay")
		self.assertTrue(
			frappe.db.exists(
				"Error Log", {"reference_doctype": "Purchase Order", "reference_name": failing.name}
			)
		)

	def update_items(self, po, rate):
		"""The Update Items button on a submitted PO."""
		item = po.items[0]
		update_child_qty_rate(
			"Purchase Order",
			json.dumps(
				[
					{
						"docname": item.name,
						"item_code": item.item_code,
						"qty": item.qty,
						"rate": rate,
						"conversion_factor": item.conversion_factor,
						"schedule_date": str(item.schedule_date),
					}
				]
			),
			po.name,
		)

	def make_payment_request(self, po):
		"""A submitted Payment Request: v16 then shows the PO as "To Pay"."""
		make_payment_request(dt="Purchase Order", dn=po.name, submit_doc=1, return_doc=1, mute_email=1)
		# the tests below rely on this status, so fail here if a newer ERPNext reaches it differently
		self.assertEqual(frappe.db.get_value("Purchase Order", po.name, "status"), "To Pay")

	def make_due_billed_po(self):
		"""Fully billed, nothing received, its schedule date passed: what auto_close_po closes."""
		po = self.make_approved_po(rate=1000)
		invoice = make_purchase_invoice(po.name)
		invoice.bill_no = frappe.generate_hash(length=10)
		invoice.insert()
		invoice.submit()
		frappe.db.set_value("Purchase Order", po.name, "schedule_date", add_days(nowdate(), -1))
		return po

	@contextmanager
	def budget_save_fails(self, error=None):
		"""Fail every PO Budgeting save, then roll back as the failed request would."""
		frappe.db.savepoint("before_budget_change")
		try:
			with patch.object(POBudgeting, "save", side_effect=error or frappe.TimestampMismatchError):
				yield
		finally:
			frappe.db.rollback(save_point="before_budget_change")

	def list_view_action(self, names, status):
		"""Call what the Purchase Order list view calls, resolved through the hooks as a real request is."""
		overrides = frappe.get_hooks("override_whitelisted_methods")
		method = frappe.get_attr(overrides.get(CORE_CLOSE_OR_UNCLOSE, [CORE_CLOSE_OR_UNCLOSE])[-1])
		method(names=json.dumps(names), status=status)

	def assert_budget(self, remaining, utilized, rows):
		"""The month's figures, and every Budget Utilized amount of the department."""
		row = self.budget_row()
		self.assertEqual(flt(row.remaining_budget), remaining)
		self.assertEqual(flt(row.utilized_amount), utilized)
		booked = frappe.get_all(
			"Budget Utilized", filters={"parent": self.department}, pluck="utilized_amount"
		)
		self.assertEqual(sorted(booked), rows)

	def make_po(self, rate, department=None):
		po = frappe.new_doc("Purchase Order")
		po.update(
			dict(
				company=self.company,
				supplier=SUPPLIER,
				transaction_date=nowdate(),
				schedule_date=nowdate(),
				custom_department=department or self.department,
				workflow_state="Approved",
			)
		)
		po.append(
			"items",
			{
				"item_code": ITEM,
				"qty": 1,
				"rate": rate,
				"warehouse": self.warehouse,
				"schedule_date": nowdate(),
			},
		)
		return po

	def make_approved_po(self, rate, department=None):
		"""Submitted with workflow state Approved: status becomes To Receive and Bill."""
		po = self.make_po(rate, department).insert()
		po.submit()
		return po

	def budget_row(self):
		budgeting = frappe.get_doc("PO Budgeting", self.department)
		date = frappe.utils.getdate(nowdate())
		return next(r for r in budgeting.po_budget if r.start_date <= date <= r.end_date)

	def utilized_rows(self, po_name):
		return frappe.get_all(
			"Budget Utilized",
			filters={"parent": self.department, "po_reference_number": po_name},
			pluck="utilized_amount",
		)


@contextmanager
def record_queries():
	"""Every SQL statement run inside the block."""
	queries, original = [], frappe.db.__class__.sql

	def recording(self, query, *args, **kwargs):
		queries.append(str(query))
		return original(self, query, *args, **kwargs)

	frappe.db.__class__.sql = recording
	try:
		yield queries
	finally:
		frappe.db.__class__.sql = original


def set_po_budgeting(enabled):
	frappe.db.set_single_value("Accounts Settings", "custom_po_budgeting", int(enabled))


def disable_po_workflows():
	"""The tests set workflow_state themselves; an active site workflow would reject that."""
	for name in frappe.get_all("Workflow", {"document_type": "Purchase Order", "is_active": 1}, pluck="name"):
		frappe.db.set_value("Workflow", name, "is_active", 0)
	frappe.clear_cache(doctype="Purchase Order")


def ensure_production_only_fields():
	"""Fields the budget hooks read that exist only on the production site, not in this repo."""
	fields = {
		"Purchase Order": [
			dict(fieldname="total_qty_count", label="Total Qty Count", fieldtype="Float"),
			dict(fieldname="total_received_count", label="Total Received Count", fieldtype="Float"),
			dict(fieldname="pr_submitted_count", label="PR Submitted Count", fieldtype="Float"),
			dict(
				fieldname="workflow_state", label="Workflow State", fieldtype="Link", options="Workflow State"
			),
		],
		"Purchase Order Item": [
			dict(fieldname="received_qty_saved", label="Received Qty Saved", fieldtype="Float")
		],
	}
	missing = {
		dt: [f for f in fs if not frappe.get_meta(dt).has_field(f["fieldname"])] for dt, fs in fields.items()
	}
	if any(missing.values()):
		create_custom_fields(missing)
	if not frappe.db.exists("Workflow State", "Approved"):
		frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": "Approved"}).insert()


def make_department(company, department_name=DEPARTMENT_NAME):
	name = frappe.db.get_value("Department", {"department_name": department_name})
	if name:
		return name
	department = frappe.new_doc("Department")
	department.update(dict(department_name=department_name, company=company))
	return department.insert().name


def make_supplier():
	if not frappe.db.exists("Supplier", SUPPLIER):
		frappe.get_doc(
			{"doctype": "Supplier", "supplier_name": SUPPLIER, "supplier_group": make_supplier_group()}
		).insert()


def make_supplier_group():
	"""A non-group Supplier Group for test Suppliers: a Supplier may not use a group one."""
	if not frappe.db.exists("Supplier Group", SUPPLIER_GROUP):
		frappe.get_doc(
			{
				"doctype": "Supplier Group",
				"supplier_group_name": SUPPLIER_GROUP,
				"parent_supplier_group": get_root_of("Supplier Group"),
			}
		).insert()
	return SUPPLIER_GROUP


def make_item():
	if not frappe.db.exists("Item", ITEM):
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": ITEM,
				"item_name": ITEM,
				"item_group": "All Item Groups",
				"stock_uom": "Nos",
				"is_stock_item": 1,
				"is_sales_item": 0,  # purchase-only test item: india_compliance requires an HSN code only on sales items
			}
		).insert()


def make_po_budgeting(department):
	fiscal_year = get_fiscal_year(nowdate(), as_dict=True).name
	if frappe.db.exists("PO Budgeting", department):
		return
	budgeting = frappe.new_doc("PO Budgeting")
	budgeting.update(dict(department=department, custom_fiscal_year=fiscal_year))
	for start, end in update_po_budget(fiscal_year):
		budgeting.append(
			"po_budget",
			{
				"department": department,
				"start_date": start,
				"end_date": end,
				"budget": MONTHLY_BUDGET,
				"remaining_budget": MONTHLY_BUDGET,
				"utilized_amount": 0,
			},
		)
	budgeting.insert()

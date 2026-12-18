# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Tests for customizations/status_updater/status_updater.py: apnaklub's over-limit rules on top of core's.

Core's StatusUpdater.validate_qty stays in charge of every row it limits. The hooks add only the rows it skips
(links marked validate_overflow False, non-stock rows, return billing rows) and the negative rate rules.

The tests submit through Document.submit, so the hooks are proved to be wired in hooks.py. Each test runs in a
savepoint that is rolled back, the class data is rolled back when the class ends, and nothing is committed.
"""

import json
from unittest.mock import patch

import frappe
from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_invoice
from erpnext.buying.doctype.supplier_quotation.supplier_quotation import (
	make_purchase_order as make_po_from_supplier_quotation,
)
from erpnext.controllers.accounts_controller import update_child_qty_rate
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from erpnext.controllers.status_updater import OverAllowanceError, StatusUpdater
from erpnext.selling.doctype.quotation.quotation import make_sales_order
from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note, make_sales_invoice
from erpnext.stock.doctype.material_request.material_request import (
	create_pick_list as make_pick_list_from_material_request,
)
from erpnext.stock.doctype.material_request.material_request import (
	make_purchase_order as make_po_from_material_request,
)
from erpnext.stock.doctype.material_request.material_request import make_supplier_quotation
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater import status_updater
from apnaklub_mobile_app.patches.v16_0 import sync_buying_negative_rates_with_selling
from apnaklub_mobile_app.tests.test_po_budget import make_supplier_group
from apnaklub_mobile_app.tests.test_sales_order_reservation_status import (
	COMPANY,
	WH_A,
	WH_B,
	make_customer,
	make_item,
)

CUSTOMER = "ZZ SU Customer"
SUPPLIER = "ZZ SU Supplier"
STOCK_ITEM, SERVICE_ITEM = "ZZ-SU-STOCK", "ZZ-SU-SERVICE"
SETTINGS = ("Stock Settings", "Accounts Settings", "Selling Settings", "Buying Settings")
NEGATIVE_RATES = status_updater.NEGATIVE_RATES_FIELD


class TestStatusUpdater(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_customer(CUSTOMER)
		if not frappe.db.exists("Supplier", SUPPLIER):
			frappe.get_doc(
				{"doctype": "Supplier", "supplier_name": SUPPLIER, "supplier_group": make_supplier_group()}
			).insert()
		make_item(STOCK_ITEM)
		make_item(SERVICE_ITEM, is_stock_item=0)
		make_stock_entry(item_code=STOCK_ITEM, target=WH_A, qty=1000, rate=10, company=COMPANY)

	def setUp(self):
		frappe.db.savepoint("su_test")
		self.set_settings(
			{
				"Stock Settings": {
					"over_delivery_receipt_allowance": 0,
					"role_allowed_to_over_deliver_receive": None,
				},
				"Accounts Settings": {"over_billing_allowance": 0, "role_allowed_to_over_bill": None},
				"Selling Settings": {NEGATIVE_RATES: 0},
				"Buying Settings": {"over_order_allowance": 0, NEGATIVE_RATES: 0},
			}
		)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="su_test")
		self.forget_settings()

	# ---- helpers -------------------------------------------------------------------------------------------

	def set_settings(self, values_by_doctype):
		"""Write single values straight to the database (no hooks), as the tests need them."""
		for doctype, values in values_by_doctype.items():
			for field, value in values.items():
				frappe.db.set_single_value(doctype, field, value)
		self.forget_settings()

	def forget_settings(self):
		for doctype in SETTINGS:
			frappe.clear_document_cache(doctype, doctype)

	def sales_order(self, rows, submit=True):
		order = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"company": COMPANY,
				"customer": CUSTOMER,
				"order_id": f"ZZ-SU-{frappe.generate_hash(length=8)}",
				"transaction_date": nowdate(),
				"delivery_date": add_days(nowdate(), 5),
				"items": [
					{"item_code": code, "qty": qty, "rate": 100, "warehouse": WH_A} for code, qty in rows
				],
			}
		).insert()
		if submit:
			order.submit()
		return order

	def delivery_note(self, order, qty_by_item):
		note = make_delivery_note(order.name)
		for row in note.items:
			row.qty = qty_by_item[row.item_code]
		return note.insert()

	def purchase_order(self, rows):
		return frappe.get_doc(
			{
				"doctype": "Purchase Order",
				"company": COMPANY,
				"supplier": SUPPLIER,
				"transaction_date": nowdate(),
				"schedule_date": add_days(nowdate(), 5),
				"items": [
					{
						"item_code": code,
						"qty": qty,
						"rate": rate,
						"warehouse": WH_A,
						"schedule_date": add_days(nowdate(), 5),
					}
					for code, qty, rate in rows
				],
			}
		).insert()

	def material_request(self, item_code, qty, submit=True):
		request = frappe.get_doc(
			{
				"doctype": "Material Request",
				"material_request_type": "Purchase",
				"company": COMPANY,
				"transaction_date": nowdate(),
				"schedule_date": add_days(nowdate(), 5),
				"items": [
					{"item_code": item_code, "qty": qty, "warehouse": WH_A, "schedule_date": nowdate()}
				],
			}
		).insert()
		if submit:
			request.submit()
		return request

	def po_from_material_request(self, qty, item_code=STOCK_ITEM, mr_qty=10):
		order = make_po_from_material_request(self.material_request(item_code, mr_qty).name)
		order.supplier = SUPPLIER
		for row in order.items:
			row.qty, row.rate = qty, 100
		return order.insert()

	def transfer_request(self, qty):
		"""A submitted Material Request of `qty` that moves stock from WH_A to WH_B (it allows a Pick List)."""
		request = frappe.get_doc(
			{
				"doctype": "Material Request",
				"material_request_type": "Material Transfer",
				"company": COMPANY,
				"transaction_date": nowdate(),
				"schedule_date": add_days(nowdate(), 5),
				"items": [
					{
						"item_code": STOCK_ITEM,
						"qty": qty,
						"from_warehouse": WH_A,
						"warehouse": WH_B,
						"schedule_date": nowdate(),
					}
				],
			}
		).insert()
		request.submit()
		return request

	def pick_list_of_material_request(self, picked_qty, request_qty=10):
		"""A draft Pick List made from a Material Request of `request_qty`, picking `picked_qty`."""
		request = self.transfer_request(request_qty)
		pick_list = make_pick_list_from_material_request(request.name)
		self.assertTrue(all(row.material_request_item for row in pick_list.locations))
		for row in pick_list.locations:
			row.picked_qty = picked_qty
		return pick_list.insert()

	def quotation_order(self, qty, quoted_qty=10):
		"""A Sales Order of `qty` made from a submitted Quotation of `quoted_qty`."""
		quotation = frappe.get_doc(
			{
				"doctype": "Quotation",
				"company": COMPANY,
				"quotation_to": "Customer",
				"party_name": CUSTOMER,
				"transaction_date": nowdate(),
				"items": [{"item_code": STOCK_ITEM, "qty": quoted_qty, "rate": 100}],
			}
		).insert()
		quotation.submit()
		order = make_sales_order(quotation.name)
		order.order_id = f"ZZ-SU-{frappe.generate_hash(length=8)}"
		order.delivery_date = add_days(nowdate(), 5)
		for row in order.items:
			row.qty, row.warehouse = qty, WH_A
		return order.insert()

	def supplier_quotation_order(self, qty, quoted_qty=10):
		"""A Purchase Order of `qty` made from a submitted Supplier Quotation of `quoted_qty`."""
		quotation = frappe.get_doc(
			{
				"doctype": "Supplier Quotation",
				"company": COMPANY,
				"supplier": SUPPLIER,
				"transaction_date": nowdate(),
				"items": [{"item_code": STOCK_ITEM, "qty": quoted_qty, "rate": 100, "warehouse": WH_A}],
			}
		).insert()
		quotation.submit()
		order = make_po_from_supplier_quotation(quotation.name)
		order.schedule_date = add_days(nowdate(), 5)
		for row in order.items:
			row.qty, row.schedule_date, row.warehouse = qty, add_days(nowdate(), 5), WH_A
		return order.insert()

	def update_items(self, doctype, order, qty):
		row = order.items[0]
		trans = json.dumps(
			[
				{
					"docname": row.name,
					"item_code": row.item_code,
					"qty": qty,
					"rate": 100,
					"conversion_factor": 1,
				}
			]
		)
		update_child_qty_rate(doctype, trans, order.name)

	def assert_over_limit(self, action, item_code, link_doctype, qty="Qty"):
		"""`action` is stopped with core's over-limit error naming the item and the linked row type."""
		with self.assertRaises(OverAllowanceError) as caught:
			action()
		message = frappe.utils.strip_html(str(caught.exception))
		self.assertIn(f"over limit by {qty}", message)
		self.assertIn(f"for item {item_code}", message)
		self.assertIn(link_doctype, message)
		return message

	# ---- rows core skips -----------------------------------------------------------------------------------

	def test_service_item_over_sales_order_is_blocked_on_delivery_note(self):
		"""Core limits only stock rows of a delivery: the hook must stop a service row over its order."""
		order = self.sales_order([(SERVICE_ITEM, 5)])
		note = self.delivery_note(order, {SERVICE_ITEM: 6})

		message = self.assert_over_limit(note.submit, SERVICE_ITEM, "Sales Order Item")
		self.assertIn("over limit by Qty 1.0", message)

	def test_service_item_at_sales_order_qty_is_delivered(self):
		order = self.sales_order([(SERVICE_ITEM, 5)])
		note = self.delivery_note(order, {SERVICE_ITEM: 5})

		note.submit()

		self.assertEqual(note.docstatus, 1)

	def test_hook_checks_only_the_rows_core_skips(self):
		"""Stock row at its limit and service row over it: core checks the first, only the hook sees the second."""
		order = self.sales_order([(STOCK_ITEM, 10), (SERVICE_ITEM, 5)])
		note = self.delivery_note(order, {STOCK_ITEM: 10, SERVICE_ITEM: 6})
		hook_checks = []
		real_limits_crossed_error = StatusUpdater.limits_crossed_error

		def spy(doc, args, item, qty_or_amount):
			hook_checks.append(item["item_code"])
			return real_limits_crossed_error(doc, args, item, qty_or_amount)

		with patch.object(StatusUpdater, "limits_crossed_error", spy):
			self.assert_over_limit(note.submit, SERVICE_ITEM, "Sales Order Item")

		self.assertEqual(hook_checks, [SERVICE_ITEM])

	def test_stock_item_over_sales_order_is_stopped_by_core_alone(self):
		"""A stock row over its order is core's error; the hook never validates it a second time."""
		order = self.sales_order([(STOCK_ITEM, 10)])
		note = self.delivery_note(order, {STOCK_ITEM: 11})

		with patch.object(status_updater, "check_rows_core_skips") as hook_check:
			self.assert_over_limit(note.submit, STOCK_ITEM, "Sales Order Item")

		hook_check.assert_not_called()

	def test_rows_core_checks_names_only_the_stock_row(self):
		"""Both rows over their order (allowed by role): core limits the stock row, the hook owns the service row."""
		frappe.db.set_single_value("Stock Settings", "role_allowed_to_over_deliver_receive", "Stock Manager")
		self.forget_settings()
		order = self.sales_order([(STOCK_ITEM, 10), (SERVICE_ITEM, 5)])
		note = self.delivery_note(order, {STOCK_ITEM: 11, SERVICE_ITEM: 6})
		note.submit()
		args = next(a for a in note.status_updater if a.get("target_dt") == "Sales Order Item")
		source_rows = {row.so_detail: row for row in note.items}

		checked = status_updater.rows_core_checks(note, args, source_rows)

		stock_row = next(row for row in note.items if row.item_code == STOCK_ITEM)
		self.assertEqual(checked, {stock_row.so_detail})

	def test_delivery_within_the_allowance_passes(self):
		frappe.db.set_single_value("Stock Settings", "over_delivery_receipt_allowance", 10)
		self.forget_settings()
		order = self.sales_order([(STOCK_ITEM, 20)])
		note = self.delivery_note(order, {STOCK_ITEM: 21})  # 5% over

		note.submit()

		self.assertEqual(note.docstatus, 1)

	def test_delivery_beyond_the_allowance_is_blocked(self):
		frappe.db.set_single_value("Stock Settings", "over_delivery_receipt_allowance", 10)
		self.forget_settings()
		order = self.sales_order([(STOCK_ITEM, 20)])
		note = self.delivery_note(order, {STOCK_ITEM: 24})  # 20% over

		self.assert_over_limit(note.submit, STOCK_ITEM, "Sales Order Item")

	def test_role_allowed_to_over_deliver_bypasses_the_hook_check(self):
		frappe.db.set_single_value("Stock Settings", "role_allowed_to_over_deliver_receive", "Stock Manager")
		self.forget_settings()
		order = self.sales_order([(SERVICE_ITEM, 5)])
		note = self.delivery_note(order, {SERVICE_ITEM: 6})

		note.submit()

		self.assertEqual(note.docstatus, 1)

	# ---- links core does not limit -------------------------------------------------------------------------

	def test_sales_order_over_quotation_is_blocked(self):
		order = self.quotation_order(qty=12)

		self.assert_over_limit(order.submit, STOCK_ITEM, "Quotation Item", qty="Stock Qty")

	def test_purchase_order_over_supplier_quotation_is_blocked(self):
		order = self.supplier_quotation_order(qty=12)

		self.assert_over_limit(order.submit, STOCK_ITEM, "Supplier Quotation Item", qty="Stock Qty")

	def test_update_items_rechecks_the_quotation_limit(self):
		order = self.quotation_order(qty=10)
		order.submit()

		self.assert_over_limit(
			lambda: self.update_items("Sales Order", order, 12), STOCK_ITEM, "Quotation Item", qty="Stock Qty"
		)
		self.update_items("Sales Order", order, 8)  # lowering it stays within the quotation

		order.reload()
		self.assertEqual(order.items[0].qty, 8)

	def test_update_items_rechecks_the_supplier_quotation_limit(self):
		order = self.supplier_quotation_order(qty=10)
		order.submit()

		self.assert_over_limit(
			lambda: self.update_items("Purchase Order", order, 12),
			STOCK_ITEM,
			"Supplier Quotation Item",
			qty="Stock Qty",
		)

	def test_update_items_of_an_order_without_quotation_is_free(self):
		order = self.purchase_order([(STOCK_ITEM, 10, 100)])
		order.submit()

		self.update_items("Purchase Order", order, 12)

		order.reload()
		self.assertEqual(order.items[0].qty, 12)

	def test_material_request_over_linked_service_order_is_blocked(self):
		order = self.sales_order([(SERVICE_ITEM, 5)])
		request = self.material_request(SERVICE_ITEM, 6, submit=False)
		request.items[0].sales_order = order.name
		request.items[0].sales_order_item = order.items[0].name
		request.save()

		self.assert_over_limit(request.submit, SERVICE_ITEM, "Sales Order Item", qty="Stock Qty")

	# ---- allowances ----------------------------------------------------------------------------------------

	def test_purchase_order_over_material_request_follows_the_buying_allowance(self):
		self.assert_over_limit(
			self.po_from_material_request(12).submit, STOCK_ITEM, "Material Request Item", qty="Stock Qty"
		)

		frappe.db.set_single_value("Buying Settings", "over_order_allowance", 25)
		self.forget_settings()
		order = self.po_from_material_request(12)
		order.submit()

		self.assertEqual(order.docstatus, 1)

	def test_stock_settings_allowance_does_not_widen_the_order_limit(self):
		frappe.db.set_single_value("Stock Settings", "over_delivery_receipt_allowance", 25)
		self.forget_settings()

		self.assert_over_limit(
			self.po_from_material_request(12).submit, STOCK_ITEM, "Material Request Item", qty="Stock Qty"
		)

	def test_allowance_read_on_one_link_is_reused_on_the_next_link_of_the_item(self):
		"""Material Request row over its limit by a service item then a Supplier Quotation row: both use the
		Buying allowance read first, as only the second link would otherwise fall back to Stock Settings."""
		frappe.db.set_single_value("Buying Settings", "over_order_allowance", 10)
		self.forget_settings()
		order = self.service_order_from_material_request_and_quotation(mr_qty=20, quoted_qty=20, qty=21)

		order.submit()

		self.assertEqual(order.docstatus, 1)

	def test_stock_item_with_room_on_the_material_request_gets_no_cached_allowance(self):
		"""The Material Request row is within its limit, so nothing is cached for the Supplier Quotation link:
		it falls back to Stock Settings (0) and blocks."""
		frappe.db.set_single_value("Buying Settings", "over_order_allowance", 10)
		self.forget_settings()
		order = self.service_order_from_material_request_and_quotation(
			mr_qty=25, quoted_qty=20, qty=21, item_code=STOCK_ITEM
		)

		self.assert_over_limit(order.submit, STOCK_ITEM, "Supplier Quotation Item", qty="Stock Qty")

	def service_order_from_material_request_and_quotation(
		self, mr_qty, quoted_qty, qty, item_code=SERVICE_ITEM
	):
		request = self.material_request(item_code, mr_qty)
		quotation = make_supplier_quotation(request.name)
		quotation.supplier = SUPPLIER
		for row in quotation.items:
			row.rate, row.qty = 100, quoted_qty
		quotation.insert()
		quotation.submit()
		order = make_po_from_supplier_quotation(quotation.name)
		order.schedule_date = add_days(nowdate(), 5)
		for row in order.items:
			row.qty, row.schedule_date, row.warehouse = qty, add_days(nowdate(), 5), WH_A
		order.insert()
		self.assertTrue(all(row.material_request_item and row.supplier_quotation_item for row in order.items))
		return order

	def test_pick_list_over_its_material_request_is_blocked(self):
		"""Core leaves the Pick List to Material Request link unlimited (validate_overflow False): the hook owns it."""
		pick_list = self.pick_list_of_material_request(picked_qty=12)
		args = next(a for a in pick_list.status_updater if a.get("target_dt") == "Material Request Item")
		self.assertIs(args["validate_overflow"], False)

		self.assert_over_limit(pick_list.submit, STOCK_ITEM, "Material Request Item", qty="Stock Qty")

	def test_pick_list_over_its_material_request_within_the_stock_allowance_is_submitted(self):
		frappe.db.set_single_value("Stock Settings", "over_delivery_receipt_allowance", 25)
		self.forget_settings()
		pick_list = self.pick_list_of_material_request(picked_qty=12)  # 20% over

		pick_list.submit()

		self.assertEqual(pick_list.docstatus, 1)

	def test_pick_list_up_to_its_material_request_qty_is_submitted(self):
		pick_list = self.pick_list_of_material_request(picked_qty=10)

		pick_list.submit()

		self.assertEqual(pick_list.docstatus, 1)

	# ---- return invoices and cancel ------------------------------------------------------------------------

	def invoice_of_service_order(self, qty):
		order = self.sales_order([(SERVICE_ITEM, 20)])
		invoice = make_sales_invoice(order.name)
		invoice.parent_warehouse = WH_A
		for row in invoice.items:
			row.qty = qty
		invoice.insert()
		invoice.submit()
		return invoice

	def credit_note(self, invoice, qty):
		note = make_return_doc("Sales Invoice", invoice.name)
		for row in note.items:
			row.qty = qty
		note.parent_warehouse = WH_A
		return note

	def test_credit_note_is_validated_on_save_after_the_billing_allowance_is_lowered(self):
		frappe.db.set_single_value("Accounts Settings", "over_billing_allowance", 10)
		self.forget_settings()
		invoice = self.invoice_of_service_order(qty=21)  # 5% over the order
		frappe.db.set_single_value("Accounts Settings", "over_billing_allowance", 0)
		self.forget_settings()

		self.assert_over_limit(
			self.credit_note(invoice, -1).insert, SERVICE_ITEM, "Sales Order Item", qty="Amount"
		)

	def test_credit_note_against_a_billed_order_is_saved(self):
		invoice = self.invoice_of_service_order(qty=10)

		note = self.credit_note(invoice, -2).insert()

		self.assertEqual(note.docstatus, 0)

	def test_cancelling_a_return_rechecks_the_delivered_qty(self):
		order = self.sales_order([(SERVICE_ITEM, 10)])
		note = self.delivery_note(order, {SERVICE_ITEM: 10})
		note.submit()
		delivery_return = make_return_doc("Delivery Note", note.name)
		for row in delivery_return.items:
			row.qty = -2
		delivery_return.insert()
		delivery_return.submit()
		later_note = make_delivery_note(order.name)
		for row in later_note.items:
			row.qty = 2
		later_note.insert()
		later_note.submit()  # fills the 2 the return freed
		delivery_return.reload()

		self.assert_over_limit(delivery_return.cancel, SERVICE_ITEM, "Sales Order Item")

	# ---- receipts ------------------------------------------------------------------------------------------

	def receipt_of_material_request(self, qty):
		request = self.material_request(STOCK_ITEM, 10)
		return frappe.get_doc(
			{
				"doctype": "Purchase Receipt",
				"company": COMPANY,
				"supplier": SUPPLIER,
				"set_warehouse": WH_A,
				"items": [
					{
						"item_code": STOCK_ITEM,
						"qty": qty,
						"rate": 100,
						"warehouse": WH_A,
						"material_request": request.name,
						"material_request_item": request.items[0].name,
					}
				],
			}
		).insert()

	def test_receipt_over_material_request_follows_the_stock_allowance(self):
		self.assert_over_limit(
			self.receipt_of_material_request(12).submit, STOCK_ITEM, "Material Request Item", qty="Stock Qty"
		)

		frappe.db.set_single_value("Stock Settings", "over_delivery_receipt_allowance", 25)
		self.forget_settings()
		receipt = self.receipt_of_material_request(12)
		receipt.submit()

		self.assertEqual(receipt.docstatus, 1)

	def test_invoice_received_beyond_the_order_is_blocked_by_core(self):
		order = self.purchase_order([(STOCK_ITEM, 10, 100)])
		order.submit()
		invoice = make_purchase_invoice(order.name)
		invoice.bill_no = f"ZZ-SU-{frappe.generate_hash(length=6)}"
		invoice.update_stock, invoice.set_warehouse = 1, WH_A
		for row in invoice.items:
			row.qty, row.warehouse = 12, WH_A
		invoice.insert()

		self.assert_over_limit(invoice.submit, STOCK_ITEM, "Purchase Order Item", qty="Amount")

	def purchase_invoice_of_service_order(self, qty, order_qty=5):
		"""A Purchase Invoice of `qty` made from a submitted Purchase Order of `order_qty` service items."""
		order = self.purchase_order([(SERVICE_ITEM, order_qty, 100)])
		order.submit()
		invoice = make_purchase_invoice(order.name)
		invoice.bill_no = f"ZZ-SU-{frappe.generate_hash(length=6)}"
		for row in invoice.items:
			row.qty = qty
		return invoice.insert()

	def test_service_row_of_purchase_invoice_over_its_order_follows_the_billing_allowance(self):
		"""Core limits the billed amount of every row, service rows too, so it alone stops the invoice."""
		self.assert_over_limit(
			self.purchase_invoice_of_service_order(qty=6).submit,
			SERVICE_ITEM,
			"Purchase Order Item",
			qty="Amount",
		)

		frappe.db.set_single_value("Accounts Settings", "over_billing_allowance", 25)
		self.forget_settings()
		invoice = self.purchase_invoice_of_service_order(qty=6)  # 20% over, within the allowance
		invoice.submit()

		self.assertEqual(invoice.docstatus, 1)
		args = next(
			a
			for a in invoice.status_updater
			if a.get("target_dt") == "Purchase Order Item" and a.get("target_ref_field") == "amount"
		)
		source_rows = {row.po_detail: row for row in invoice.items}
		self.assertEqual(status_updater.rows_core_checks(invoice, args, source_rows), set(source_rows))

	# ---- negative rates ------------------------------------------------------------------------------------

	def negative_rate_order(self):
		return self.purchase_order([(STOCK_ITEM, 10, 100), (SERVICE_ITEM, 1, -50)])

	def save_settings(self, doctype, **values):
		doc = frappe.get_single(doctype)
		doc.update(values)
		doc.save()
		frappe.clear_document_cache(doctype, doctype)

	def test_negative_rate_on_purchase_order_needs_selling_settings_approval(self):
		self.save_settings("Selling Settings", **{NEGATIVE_RATES: 0})
		with self.assertRaisesRegex(frappe.ValidationError, "rate must be a positive number"):
			self.negative_rate_order().submit()

		self.save_settings("Selling Settings", **{NEGATIVE_RATES: 1})
		order = self.negative_rate_order()
		order.submit()

		self.assertEqual(order.docstatus, 1)

	def test_material_request_with_negative_rate_is_blocked_unless_selling_settings_allows(self):
		request = self.material_request(STOCK_ITEM, 5, submit=False)
		request.items[0].rate = -10
		request.save()
		with self.assertRaisesRegex(frappe.ValidationError, "rate must be a positive number"):
			request.submit()

		self.save_settings("Selling Settings", **{NEGATIVE_RATES: 1})
		request.reload()
		request.submit()

		self.assertEqual(request.docstatus, 1)

	def test_material_request_cancel_with_negative_rate_is_blocked_unless_selling_settings_allows(self):
		self.save_settings("Selling Settings", **{NEGATIVE_RATES: 1})
		request = self.material_request(STOCK_ITEM, 5, submit=False)
		request.items[0].rate = -10
		request.save()
		request.submit()  # submitted while negative rates were approved
		self.save_settings("Selling Settings", **{NEGATIVE_RATES: 0})

		with self.assertRaisesRegex(frappe.ValidationError, "rate must be a positive number"):
			request.cancel()

		request.reload()
		self.assertEqual(request.docstatus, 1)

		self.save_settings("Selling Settings", **{NEGATIVE_RATES: 1})
		request.cancel()

		self.assertEqual(request.docstatus, 2)

	def subcontracting_receipt_with_rate(self, rate):
		"""An unsaved Subcontracting Receipt: a full subcontracting flow needs core's test company and fixtures."""
		return frappe.get_doc(
			{
				"doctype": "Subcontracting Receipt",
				"company": COMPANY,
				"items": [{"item_code": STOCK_ITEM, "qty": 1, "rate": rate, "warehouse": WH_A}],
			}
		)

	def test_subcontracting_receipt_negative_rate_hook_is_wired_for_submit_and_cancel(self):
		hooked = frappe.get_hooks("doc_events").get("Subcontracting Receipt", {})
		hook = f"{status_updater.__name__}.validate_negative_rates"

		self.assertIn(hook, hooked["before_submit"])
		self.assertIn(hook, hooked["before_cancel"])

	def test_subcontracting_receipt_with_negative_rate_is_blocked_unless_selling_settings_allows(self):
		"""The hook is called directly on an unsaved receipt (its wiring is proved above): core does not check
		this document's rates, and a real receipt needs the subcontracting order, supplied items and BOM flow."""
		receipt = self.subcontracting_receipt_with_rate(-10)
		self.assertTrue(any("target_ref_field" in args for args in receipt.status_updater))

		self.save_settings("Selling Settings", **{NEGATIVE_RATES: 0})
		with self.assertRaisesRegex(frappe.ValidationError, "rate must be a positive number"):
			status_updater.validate_negative_rates(receipt)

		self.save_settings("Selling Settings", **{NEGATIVE_RATES: 1})
		status_updater.validate_negative_rates(receipt)  # raises nothing

		self.save_settings("Selling Settings", **{NEGATIVE_RATES: 0})
		status_updater.validate_negative_rates(self.subcontracting_receipt_with_rate(10))  # positive rate

	def test_buying_settings_follow_selling_settings_on_selling_save(self):
		self.save_settings("Selling Settings", **{NEGATIVE_RATES: 1})
		self.assertEqual(frappe.db.get_single_value("Buying Settings", NEGATIVE_RATES), 1)

		self.save_settings("Selling Settings", **{NEGATIVE_RATES: 0})
		self.assertEqual(frappe.db.get_single_value("Buying Settings", NEGATIVE_RATES), 0)

	def test_buying_settings_cannot_differ_from_selling_settings(self):
		self.save_settings("Selling Settings", **{NEGATIVE_RATES: 0})

		self.save_settings("Buying Settings", **{NEGATIVE_RATES: 1})

		self.assertEqual(frappe.db.get_single_value("Buying Settings", NEGATIVE_RATES), 0)

	# ---- v16_0 patch ---------------------------------------------------------------------------------------

	def test_patch_copies_selling_settings_to_buying_settings_and_is_idempotent(self):
		for selling_value in (1, 0):
			frappe.db.set_single_value("Selling Settings", NEGATIVE_RATES, selling_value)
			frappe.db.set_single_value("Buying Settings", NEGATIVE_RATES, 1 - selling_value)

			sync_buying_negative_rates_with_selling.execute()
			sync_buying_negative_rates_with_selling.execute()

			self.assertEqual(frappe.db.get_single_value("Buying Settings", NEGATIVE_RATES), selling_value)

	def test_a_purchase_order_with_a_negative_total_is_refused_as_in_v14(self):
		# production allows negative rates, which v16 core would also take as leave for a negative total
		self.set_settings({"Selling Settings": {NEGATIVE_RATES: 1}, "Buying Settings": {NEGATIVE_RATES: 1}})

		with self.assertRaisesRegex(frappe.ValidationError, "Grand Total"):
			self.purchase_order([(SERVICE_ITEM, 1, -100)])

		# a negative line rate is still allowed while the total stays positive
		order = self.purchase_order([(STOCK_ITEM, 1, 200), (SERVICE_ITEM, 1, -100)])
		self.assertEqual(order.base_grand_total, 100)

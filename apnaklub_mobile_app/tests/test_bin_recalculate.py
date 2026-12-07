# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Tests for the Bin "Recalculate Bin Qty" button and the shared recalculate_bin.

Runs on the existing Bins of the test site; changes are rolled back or cleaned up by the tests that commit.
"""

import threading
import time
from unittest import SkipTest, mock

import frappe
from erpnext.stock.doctype.bin.bin import Bin
from erpnext.stock.stock_balance import (
	get_balance_qty_from_sle,
	get_indented_qty,
	get_ordered_qty,
	get_planned_qty,
	get_reserved_qty,
)
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, nowdate

from apnaklub_mobile_app.apnaklub_mobile_app.customizations.bin import bin as bin_module
from apnaklub_mobile_app.apnaklub_mobile_app.customizations.bin.bin import (
	recalculate_bin,
	recalculate_bin_qty,
)

STOCK_USER = "zz-bin-recalc-stock-user@example.com"  # can read a Bin, cannot repost stock
RESTRICTED_USER = "zz-bin-recalc-restricted@example.com"  # can repost stock, cannot see this Bin


class TestRecalculateBin(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.bin = frappe.db.get_value(
			"Bin",
			{
				"actual_qty": (">", 0),
				"ordered_qty": (">", 0),
				"reserved_qty": (">", 0),
				"stock_value": (">", 0),
			},
		)
		if not cls.bin:
			raise SkipTest("test site has no Bin with actual, ordered and reserved qty")
		cls.item_code, cls.warehouse = frappe.db.get_value("Bin", cls.bin, ["item_code", "warehouse"])

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def core_values(self):
		"""Quantities as calculated by ERPNext's own getters."""
		args = (self.item_code, self.warehouse)
		return {
			"actual_qty": get_balance_qty_from_sle(*args),
			"reserved_qty": get_reserved_qty(*args),
			"ordered_qty": get_ordered_qty(*args),
			"indented_qty": get_indented_qty(*args),
			"planned_qty": get_planned_qty(*args),
		}

	def stored(self, *fields):
		return frappe.db.get_value("Bin", self.bin, list(fields), as_dict=True)

	def test_drifted_bin_gets_the_core_getters_values(self):
		expected = self.core_values()
		for field in ("actual_qty", "reserved_qty", "ordered_qty"):
			self.assertTrue(expected[field], f"{field} of the test Bin must be non-zero")
		frappe.db.set_value("Bin", self.bin, {"actual_qty": 999, "reserved_qty": 50, "ordered_qty": 70})

		result = recalculate_bin(self.bin)

		saved = self.stored(*bin_module.QTY_FIELDS)
		for field, value in expected.items():
			self.assertEqual(flt(saved[field]), value, field)
		self.assertEqual(
			flt(saved.projected_qty),
			(
				saved.actual_qty
				+ saved.ordered_qty
				+ saved.indented_qty
				+ saved.planned_qty
				- saved.reserved_qty
				- saved.reserved_qty_for_production
				- saved.reserved_qty_for_sub_contract
				- saved.reserved_qty_for_production_plan
			),
		)
		self.assertEqual(result["before"]["actual_qty"], 999)
		self.assertEqual(result["before"]["reserved_qty"], 50)
		self.assertEqual(result["after"], {field: flt(saved[field]) for field in bin_module.QTY_FIELDS})

	def test_wrong_projected_qty_alone_is_fixed(self):
		"""ERPNext's update_bin_qty skips projected qty when nothing else changed; recalculate_bin must not."""
		# the Bin methods recompute projected qty themselves, so patch them out: only the final
		# set_projected_qty() of recalculate_bin can fix it here
		recalculate_bin(self.bin)
		correct = flt(self.stored("projected_qty").projected_qty)
		frappe.db.set_value("Bin", self.bin, "projected_qty", correct + 1000)

		with (
			mock.patch.object(Bin, "update_reserved_qty_for_production"),
			mock.patch.object(Bin, "update_reserved_qty_for_sub_contracting"),
		):
			result = recalculate_bin(self.bin)

		self.assertEqual(flt(self.stored("projected_qty").projected_qty), correct)
		self.assertEqual(result["before"]["projected_qty"], correct + 1000)
		self.assertEqual(result["after"]["projected_qty"], correct)

	def test_valuation_fields_are_left_alone(self):
		recalculate_bin(self.bin)
		frappe.db.set_value("Bin", self.bin, "actual_qty", 999)
		before = self.stored("stock_value", "valuation_rate", "stock_uom")

		recalculate_bin(self.bin)

		self.assertEqual(self.stored("stock_value", "valuation_rate", "stock_uom"), before)

	def test_stale_document_never_writes_valuation_back(self):
		stale = frappe.get_doc("Bin", self.bin)
		newer = {
			"stock_value": stale.stock_value + 111,
			"valuation_rate": stale.valuation_rate + 7,
			"stock_uom": "Kg",
		}
		frappe.db.set_value("Bin", self.bin, dict(newer))

		with mock.patch.object(frappe, "get_doc", return_value=stale):
			recalculate_bin(self.bin)

		self.assertEqual(self.stored(*newer), newer)

	def test_unknown_bin_returns_none(self):
		self.assertIsNone(recalculate_bin("zz-no-such-bin"))

	def test_sub_contract_reservations_of_both_sources_are_added(self):
		reserved_by = {"Subcontracting Order": 2, "Purchase Order": 5}

		def reservation(bin_doc, subcontract_doctype="Subcontracting Order"):
			bin_doc.db_set("reserved_qty_for_sub_contract", reserved_by[subcontract_doctype])

		with mock.patch.object(Bin, "update_reserved_qty_for_sub_contracting", reservation):
			result = recalculate_bin(self.bin)

		self.assertEqual(result["after"]["reserved_qty_for_sub_contract"], 7)
		saved = self.stored(*bin_module.QTY_FIELDS)
		self.assertEqual(saved.reserved_qty_for_sub_contract, 7)
		self.assertEqual(
			saved.projected_qty,
			(
				saved.actual_qty
				+ saved.ordered_qty
				+ saved.indented_qty
				+ saved.planned_qty
				- saved.reserved_qty
				- saved.reserved_qty_for_production
				- 7
				- saved.reserved_qty_for_production_plan
			),
		)


class TestRecalculateBinQty(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.bin = frappe.db.get_value("Bin", {"actual_qty": (">", 0), "stock_value": (">", 0)})
		if not cls.bin:
			raise SkipTest("test site has no Bin with stock")
		cls.item_code, cls.warehouse = frappe.db.get_value("Bin", cls.bin, ["item_code", "warehouse"])
		cls.other_item = frappe.db.get_value("Item", {"is_stock_item": 1, "name": ("!=", cls.item_code)})
		cls.other_warehouse = frappe.db.get_value("Warehouse", {"is_group": 0, "name": ("!=", cls.warehouse)})

	def setUp(self):
		self.addCleanup(self.remove_reposts)
		self.reposts = []

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def remove_reposts(self):
		for name in self.reposts:
			frappe.db.delete("Repost Item Valuation", name)
		frappe.db.commit()

	def repost(self, *args, **kwargs):
		"""Create a committed Repost Item Valuation (the endpoint refuses to run on uncommitted writes)."""
		name = queued_repost(*args, **kwargs)
		self.reposts.append(name)
		frappe.db.commit()
		return name

	def test_only_post_requests_are_allowed(self):
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[recalculate_bin_qty], ["POST"])

	def test_bin_name_must_be_non_empty_text(self):
		for bad in ({"item_code": self.item_code}, ["!=", ""], "", None, 5):
			with self.assertRaises(frappe.ValidationError, msg=repr(bad)):
				recalculate_bin_qty(bad)

	def test_user_without_repost_item_valuation_write_is_refused(self):
		make_user(STOCK_USER, "Stock User")
		frappe.set_user(STOCK_USER)
		self.assertTrue(frappe.has_permission("Bin", "read", self.bin))
		with mock.patch.object(bin_module, "recalculate_bin") as recalculate:
			with self.assertRaises(frappe.PermissionError):
				recalculate_bin_qty(self.bin)
		recalculate.assert_not_called()

	def test_user_who_cannot_read_the_bin_is_refused(self):
		make_user(RESTRICTED_USER, "Stock Manager", warehouse=self.other_warehouse)
		frappe.set_user(RESTRICTED_USER)
		self.assertTrue(frappe.has_permission("Repost Item Valuation", "write"))
		self.assertFalse(frappe.has_permission("Bin", "read", self.bin))
		with mock.patch.object(bin_module, "recalculate_bin") as recalculate:
			with self.assertRaises(frappe.PermissionError):
				recalculate_bin_qty(self.bin)
		recalculate.assert_not_called()

	def test_pending_repost_of_the_same_item_and_warehouse_is_refused(self):
		self.repost(self.item_code, self.warehouse)
		self.assert_refused_for_running_repost()

	def test_pending_repost_of_a_transaction_touching_the_pair_is_refused(self):
		voucher_type, voucher_no = frappe.db.get_value(
			"Stock Ledger Entry",
			{"item_code": self.item_code, "warehouse": self.warehouse, "is_cancelled": 0},
			["voucher_type", "voucher_no"],
		)
		self.repost(self.item_code, self.warehouse, voucher_type=voucher_type, voucher_no=voucher_no)
		self.assert_refused_for_running_repost()

	def test_in_progress_repost_is_refused(self):
		self.repost(self.item_code, self.warehouse, status="In Progress")
		self.assert_refused_for_running_repost()

	def assert_refused_for_running_repost(self):
		with mock.patch.object(bin_module, "recalculate_bin") as recalculate:
			with self.assertRaisesRegex(frappe.ValidationError, "Stock reposting is still running"):
				recalculate_bin_qty(self.bin)
		recalculate.assert_not_called()

	def test_pending_repost_of_another_item_and_warehouse_is_ignored(self):
		self.repost(self.other_item, self.warehouse)
		self.repost(self.item_code, self.other_warehouse)
		self.assert_not_refused_for_repost()

	def test_finished_or_unsubmitted_reposts_of_the_same_pair_are_ignored(self):
		self.repost(self.item_code, self.warehouse, status="Completed")
		self.repost(self.item_code, self.warehouse, status="Failed")
		self.repost(self.item_code, self.warehouse, docstatus=0)
		self.repost(self.item_code, self.warehouse, docstatus=2)
		self.assert_not_refused_for_repost()

	def assert_not_refused_for_repost(self):
		after = {"actual_qty": 1.0}
		with mock.patch.object(bin_module, "recalculate_bin", return_value={"before": {}, "after": after}):
			self.assertEqual(recalculate_bin_qty(self.bin), after)

	def test_request_with_unsaved_writes_is_refused(self):
		frappe.db.set_value("Bin", self.bin, "actual_qty", 999)
		with self.assertRaisesRegex(frappe.ValidationError, "own request"):
			recalculate_bin_qty(self.bin)

	def test_bin_deleted_meanwhile_is_reported(self):
		with mock.patch.object(bin_module, "recalculate_bin", return_value=None):
			with self.assertRaisesRegex(frappe.ValidationError, "Bin not found"):
				recalculate_bin_qty(self.bin)

	def test_bin_missing_before_the_repost_check_is_reported(self):
		with mock.patch.object(frappe, "has_permission", return_value=True):
			with self.assertRaisesRegex(frappe.ValidationError, "Bin not found"):
				recalculate_bin_qty("zz-no-such-bin")

	def test_success_returns_the_new_quantities_and_stores_no_comment_or_version(self):
		original = frappe.db.get_value("Bin", self.bin, [*bin_module.QTY_FIELDS, "modified"], as_dict=True)
		counts = self.comments_and_versions()
		expected = recalculate_bin(self.bin)["after"]
		frappe.db.set_value("Bin", self.bin, "actual_qty", 999)
		frappe.db.commit()
		try:
			result = recalculate_bin_qty(self.bin)

			self.assertEqual(result, expected)
			self.assertEqual(frappe.db.get_value("Bin", self.bin, list(result), as_dict=True), result)
			self.assertEqual(self.comments_and_versions(), counts)
		finally:
			frappe.db.rollback()
			frappe.db.set_value("Bin", self.bin, dict(original), update_modified=False)
			frappe.db.commit()

	def test_a_posting_committed_while_waiting_for_the_lock_is_not_overwritten(self):
		"""The read view must start after the lock wait, or the posting committed meanwhile is lost."""
		sle, balance = frappe.db.get_value(
			"Stock Ledger Entry",
			{"item_code": self.item_code, "warehouse": self.warehouse, "is_cancelled": 0},
			["name", "qty_after_transaction"],
			order_by="posting_datetime desc, creation desc",
		)
		posted = flt(balance) + 777
		original = frappe.db.get_value("Bin", self.bin, [*bin_module.QTY_FIELDS, "modified"], as_dict=True)
		release = hold_bin_lock(
			self.bin,
			change=lambda: frappe.db.set_value("Stock Ledger Entry", sle, "qty_after_transaction", posted),
		)
		try:
			thread, out = run_in_connection(lambda: recalculate_bin_qty(self.bin))
			time.sleep(2)
			self.assertTrue(thread.is_alive(), "Button 1 must be waiting for the Bin lock")
			release()  # the posting commits, then the lock is released
			thread.join(30)

			self.assertNotIn("error", out, out.get("error"))
			self.assertEqual(out["result"]["actual_qty"], posted)
		finally:
			release()
			frappe.db.rollback()
			frappe.db.set_value("Stock Ledger Entry", sle, "qty_after_transaction", balance)
			frappe.db.set_value("Bin", self.bin, dict(original), update_modified=False)
			frappe.db.commit()

	def comments_and_versions(self):
		return (
			frappe.db.count("Comment", {"reference_doctype": "Bin", "reference_name": self.bin}),
			frappe.db.count("Version", {"ref_doctype": "Bin", "docname": self.bin}),
		)

	def test_busy_bin_raises_bin_busy_after_the_lock_wait_and_writes_nothing(self):
		before = frappe.db.get_value("Bin", self.bin, ["actual_qty", "projected_qty", "modified"])
		release = hold_bin_lock(self.bin)
		started = time.monotonic()
		try:
			frappe.clear_messages()
			with self.assertRaises(frappe.ValidationError) as raised:  # not a server error: one dialog only
				recalculate_bin_qty(self.bin)
		finally:
			release()
		self.assertGreaterEqual(time.monotonic() - started, 9)
		self.assertNotIsInstance(raised.exception, frappe.QueryTimeoutError)
		shown = frappe.parse_json(frappe.local.message_log[-1])
		self.assertEqual(shown["title"], "Bin Busy")
		self.assertIn(
			f"Bin {self.bin} is being updated by another transaction. Try again in a minute.",
			shown["message"],
		)
		self.assertEqual(
			frappe.db.get_value("Bin", self.bin, ["actual_qty", "projected_qty", "modified"]), before
		)


def run_in_connection(fn):
	"""Run fn in a thread with its own database connection, like a second request; return (thread, out)."""
	site, sites_path, out = frappe.local.site, frappe.local.sites_path, {}

	def target():
		frappe.init(site=site, sites_path=sites_path)
		frappe.connect()
		frappe.set_user("Administrator")
		try:
			out["result"] = fn()
		except Exception as error:
			out["error"] = error
		finally:
			frappe.db.rollback()
			frappe.destroy()

	thread = threading.Thread(target=target)
	thread.start()
	return thread, out


def hold_bin_lock(bin_name, change=None):
	"""Lock the Bin row in a second connection; return release(), which first commits `change()` if given."""
	locked, released = threading.Event(), threading.Event()

	def hold():
		frappe.db.sql("select name from `tabBin` where name = %s for update", bin_name)
		locked.set()
		released.wait(60)
		if change:
			change()
			frappe.db.commit()

	thread, _ = run_in_connection(hold)
	assert locked.wait(30), "second connection could not lock the Bin"

	def release():
		released.set()
		thread.join(30)

	return release


def make_user(email, role, warehouse=None):
	"""Create a user, restricted to `warehouse` if given."""
	user = frappe.get_doc(
		{"doctype": "User", "email": email, "first_name": "ZZ Bin Recalc", "send_welcome_email": 0}
	)
	user.insert(ignore_if_duplicate=True)
	user.add_roles(role)
	if warehouse:
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": email,
				"allow": "Warehouse",
				"for_value": warehouse,
				"apply_to_all_doctypes": 1,
			}
		).insert()
	frappe.clear_cache(user=email)


def queued_repost(item_code, warehouse, voucher_type=None, voucher_no=None, status="Queued", docstatus=1):
	"""Create a Repost Item Valuation, by item or by transaction (only its state matters here)."""
	repost = frappe.get_doc(
		{
			"doctype": "Repost Item Valuation",
			"company": frappe.db.get_value("Warehouse", warehouse, "company"),
			"posting_date": nowdate(),
			"posting_time": "00:00:00",
			**(
				{"based_on": "Transaction", "voucher_type": voucher_type, "voucher_no": voucher_no}
				if voucher_no
				else {"based_on": "Item and Warehouse", "item_code": item_code, "warehouse": warehouse}
			),
		}
	)
	repost.insert()
	frappe.db.set_value("Repost Item Valuation", repost.name, {"docstatus": docstatus, "status": status})
	return repost.name

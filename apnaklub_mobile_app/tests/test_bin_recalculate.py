# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Tests for recalculate_bin, which the bulk Bin recalculation uses.

Runs on the existing Bins of the test site; changes are rolled back. make_user and queued_repost are shared
with the bulk recalculation tests.
"""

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
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, nowdate

from apnaklub_mobile_app.apnaklub_mobile_app.customizations.bin import bin as bin_module
from apnaklub_mobile_app.apnaklub_mobile_app.customizations.bin.bin import recalculate_bin


class TestRecalculateBin(IntegrationTestCase):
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

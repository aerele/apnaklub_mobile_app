# Copyright (c) 2026, Aerele and contributors
# For license information, please see license.txt

"""The Warehouse's cost center: kept when entered, else taken from the parent warehouse or the company."""

import erpnext
import frappe
from frappe.tests import IntegrationTestCase

COMPANY = "Apnaklub Test"


class TestWarehouseCostCenter(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.own = make_cost_center("_WCC Own")
		cls.parents = make_cost_center("_WCC Parent")
		cls.moved_to = make_cost_center("_WCC Moved To")
		cls.group = make_warehouse("_WCC Group", is_group=1)
		cls.other_group = make_warehouse("_WCC Other Group", is_group=1)
		# set directly, so each test checks only the warehouse it saves
		frappe.db.set_value("Warehouse", cls.group, "custom_cost_center", cls.parents)
		frappe.db.set_value("Warehouse", cls.other_group, "custom_cost_center", cls.moved_to)

	def test_a_new_child_warehouse_keeps_the_cost_center_entered(self):
		warehouse = make_warehouse("_WCC Child Own", parent=self.group, cost_center=self.own)
		self.assertEqual(saved_cost_center(warehouse), self.own)

	def test_a_new_warehouse_without_parent_keeps_the_cost_center_entered(self):
		warehouse = make_warehouse("_WCC Root Own", is_group=1, parent="", cost_center=self.own)
		self.assertEqual(saved_cost_center(warehouse), self.own)

	def test_a_new_child_warehouse_without_cost_center_takes_the_parents(self):
		warehouse = make_warehouse("_WCC Child Empty", parent=self.group)
		self.assertEqual(saved_cost_center(warehouse), self.parents)

	def test_a_new_warehouse_without_cost_center_or_parent_takes_the_companys(self):
		warehouse = make_warehouse("_WCC Root Empty", is_group=1, parent="")
		self.assertEqual(saved_cost_center(warehouse), erpnext.get_default_cost_center(COMPANY))

	def test_a_warehouse_moved_to_another_parent_takes_the_new_parents(self):
		warehouse = make_warehouse("_WCC Child Moved", parent=self.group, cost_center=self.own)
		doc = frappe.get_doc("Warehouse", warehouse)
		doc.parent_warehouse = self.other_group
		doc.save()
		self.assertEqual(saved_cost_center(warehouse), self.moved_to)

	def test_editing_the_cost_center_of_a_warehouse_keeps_it(self):
		warehouse = make_warehouse("_WCC Child Edited", parent=self.group)
		doc = frappe.get_doc("Warehouse", warehouse)
		doc.custom_cost_center = self.own
		doc.save()
		self.assertEqual(saved_cost_center(warehouse), self.own)


def saved_cost_center(warehouse):
	return frappe.db.get_value("Warehouse", warehouse, "custom_cost_center")


def make_cost_center(name):
	return (
		frappe.get_doc(
			doctype="Cost Center",
			cost_center_name=name,
			company=COMPANY,
			parent_cost_center=frappe.db.get_value("Cost Center", {"company": COMPANY, "is_group": 1}),
		)
		.insert()
		.name
	)


def make_warehouse(name, parent=None, is_group=0, cost_center=None):
	if parent is None:  # under the company's root warehouse; "" for no parent at all
		parent = frappe.db.get_value(
			"Warehouse", {"company": COMPANY, "is_group": 1, "parent_warehouse": ("is", "not set")}
		)
	return (
		frappe.get_doc(
			doctype="Warehouse",
			warehouse_name=name,
			company=COMPANY,
			parent_warehouse=parent,
			is_group=is_group,
			custom_cost_center=cost_center,
			custom_parent_warehouse_abbr="WCC",  # mandatory custom field
			warehouse_type=frappe.db.get_value("Warehouse Type", {}),  # mandatory on this site
		)
		.insert()
		.name
	)

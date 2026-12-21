# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Stock Balance Apnaklub is core's Stock Balance with the value columns left out.

The report is core's StockBalanceReport, so the opening from a Stock Closing Entry, the Adjustment Entry
netting, the Stock Reconciliation counts, the stock ageing and the reserved stock all follow ERPNext.
What it adds is kept in the overrides below: a single item filter, the report's own columns, the ledger
order and batch items aged first in, first out by qty (as Stock Ageing With Values does) and not batch by
batch.
"""

import frappe
from erpnext.accounts.report.utils import validate_date_range
from erpnext.stock.doctype.inventory_dimension.inventory_dimension import get_inventory_dimensions
from erpnext.stock.report.stock_balance.stock_balance import StockBalanceFilter, get_variants_attributes
from erpnext.stock.report.stock_balance.stock_balance import StockBalanceReport as CoreStockBalanceReport
from frappe import _

from apnaklub_mobile_app.apnaklub_mobile_app.report.stock_ageing_with_values.stock_ageing_with_values import (
	FIFOSlots,
)


def execute(filters: StockBalanceFilter | None = None):
	validate_date_range(filters)

	return StockBalanceReport(filters).run()


class StockBalanceReport(CoreStockBalanceReport):
	def __init__(self, filters: StockBalanceFilter | None) -> None:
		super().__init__(self.get_core_filters(filters))

	@staticmethod
	def get_core_filters(filters: StockBalanceFilter | None) -> frappe._dict:
		"""Items is a list, as in core's Stock Balance; a single item (an older saved filter) becomes a list."""
		core_filters = frappe._dict(filters)
		# an empty value is no filter, as before: wrapped, it would look for an item with no code and list nothing
		if isinstance(item_code := core_filters.get("item_code"), str) and item_code:
			core_filters["item_code"] = [item_code]

		return core_filters

	def prepare_sle_query(self):
		super().prepare_sle_query()

		# entries of one voucher posted at the same time are read outward first, as the report always did
		sle = frappe.qb.DocType("Stock Ledger Entry")
		self.sle_query = self.sle_query.orderby(sle.actual_qty)

	def prepare_new_data(self):
		"""Core's rows with the ages of a batch item read first in, first out by qty, as in Stock Ageing With Values.

		Core builds its own FIFOSlots inside this method, which ages every batch on its own. The ages are
		taken here from the report's FIFOSlots, and core builds the rows with its ageing switched off.
		"""
		if not self.filters.get("show_stock_ageing_data"):
			return super().prepare_new_data()

		# core sets this before it reads the slots, and the slots of each warehouse are read from it
		self.filters["show_warehouse_wise_stock"] = True
		item_wise_fifo_queue = FIFOSlots(self.filters).generate()

		self.filters["show_stock_ageing_data"] = False
		try:
			super().prepare_new_data()
		finally:
			self.filters["show_stock_ageing_data"] = True

		for row in self.data:
			row.update(self.get_row_stock_ageing_data(row, item_wise_fifo_queue))

	def get_columns(self):
		# Core's columns without the value and valuation rate ones. Core builds its columns inline, so they
		# are listed here: test_get_columns_follows_the_pinned_core_columns flags a change of core's list.
		columns = [
			{
				"label": _("Item"),
				"fieldname": "item_code",
				"fieldtype": "Link",
				"options": "Item",
				"width": 100,
			},
			{"label": _("Item Name"), "fieldname": "item_name", "width": 150},
			{
				"label": _("Item Group"),
				"fieldname": "item_group",
				"fieldtype": "Link",
				"options": "Item Group",
				"width": 100,
			},
			{
				"label": _("Warehouse"),
				"fieldname": "warehouse",
				"fieldtype": "Link",
				"options": "Warehouse",
				"width": 100,
			},
		]

		# core shows the inventory dimensions only for the dimension-wise balance
		if self.filters.get("show_dimension_wise_stock"):
			for dimension in get_inventory_dimensions():
				columns.append(
					{
						"label": _(dimension.doctype),
						"fieldname": dimension.fieldname,
						"fieldtype": "Link",
						"options": dimension.doctype,
						"width": 110,
					}
				)

		columns.extend(
			[
				{
					"label": _("Stock UOM"),
					"fieldname": "stock_uom",
					"fieldtype": "Link",
					"options": "UOM",
					"width": 110,
				},
				{
					"label": _("Balance Qty"),
					"fieldname": "bal_qty",
					"fieldtype": "Float",
					"width": 150,
					"convertible": "qty",
				},
				# {
				# 	"label": _("Balance Value"),
				# 	"fieldname": "bal_val",
				# 	"fieldtype": "Currency",
				# 	"width": 100,
				# 	"options": "Company:company:default_currency",
				# },
				{
					"label": _("Opening Qty"),
					"fieldname": "opening_qty",
					"fieldtype": "Float",
					"width": 150,
					"convertible": "qty",
				},
				# {
				# 	"label": _("Opening Value"),
				# 	"fieldname": "opening_val",
				# 	"fieldtype": "Currency",
				# 	"width": 110,
				# 	"options": "Company:company:default_currency",
				# },
				{
					"label": _("In Qty"),
					"fieldname": "in_qty",
					"fieldtype": "Float",
					"width": 125,
					"convertible": "qty",
				},
				# {"label": _("In Value"), "fieldname": "in_val", "fieldtype": "Float", "width": 80},
				{
					"label": _("Out Qty"),
					"fieldname": "out_qty",
					"fieldtype": "Float",
					"width": 125,
					"convertible": "qty",
				},
				# {"label": _("Out Value"), "fieldname": "out_val", "fieldtype": "Float", "width": 80},
				# {
				# 	"label": _("Valuation Rate"),
				# 	"fieldname": "val_rate",
				# 	"fieldtype": self.filters.valuation_field_type or "Currency",
				# 	"width": 90,
				# 	"convertible": "rate",
				# 	"options": "Company:company:default_currency"
				# 	if self.filters.valuation_field_type == "Currency"
				# 	else None,
				# },
				{
					"label": _("Reserved Stock"),
					"fieldname": "reserved_stock",
					"fieldtype": "Float",
					"width": 80,
					"convertible": "qty",
				},
				{
					"label": _("Company"),
					"fieldname": "company",
					"fieldtype": "Link",
					"options": "Company",
					"width": 100,
				},
			]
		)

		if self.filters.get("show_stock_ageing_data"):
			columns += [
				{"label": _("Average Age"), "fieldname": "average_age", "width": 100},
				{"label": _("Earliest Age"), "fieldname": "earliest_age", "width": 100},
				{"label": _("Latest Age"), "fieldname": "latest_age", "width": 100},
			]

		if self.filters.get("show_variant_attributes"):
			columns += [
				{"label": att_name, "fieldname": att_name, "width": 100}
				for att_name in get_variants_attributes()
			]

		return columns

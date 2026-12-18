# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Stock Ageing With Values is core's Stock Ageing with the value of the stock at its current valuation rate.

The FIFO slots, the Stock Reconciliation and Adjustment Entry handling and the serial nos of a bundle are
core's. What the report keeps of its own is the Total Value column, the values of the age ranges (their qty
at the valuation rate), three fixed age range filters, and batch items aged first in, first out by qty.
"""

import frappe
from erpnext.stock.report.stock_ageing.stock_ageing import (
	AVERAGE_AGE_COLUMN,
	FIFO_DATE_INDEX,
	MAX_CHART_ITEMS,
	get_average_age,
	get_float_precision,
	get_range_age,
	get_report_fifo_queue,
)
from erpnext.stock.report.stock_ageing.stock_ageing import FIFOSlots as CoreFIFOSlots
from erpnext.stock.report.stock_ageing.stock_ageing import get_columns as get_core_columns
from frappe import _
from frappe.utils import cint, date_diff, flt

Filters = frappe._dict

AGE_RANGE_FILTERS = ("range1", "range2", "range3")
# the Total Value column follows Available Qty, which moves the columns after it by one
TOTAL_VALUE_OFFSET = 1


def execute(filters: Filters = None) -> tuple:
	to_date = filters["to_date"]
	filters.ranges = [str(cint(filters[fieldname])) for fieldname in AGE_RANGE_FILTERS]
	columns = get_columns(filters)

	item_details = FIFOSlots(filters).generate()
	data = format_report_data(filters, item_details, to_date)

	chart_data = get_chart_data(data, filters)

	return columns, data, None, chart_data


def format_report_data(filters: Filters, item_details: dict, to_date: str) -> list[list]:
	"Returns ordered, formatted data with ranges."
	data = []

	precision = get_float_precision()

	for _item, item_dict in item_details.items():
		if not flt(item_dict.get("total_qty"), precision):
			continue

		fifo_queue = get_report_fifo_queue(item_dict["fifo_queue"], item_dict["details"].has_batch_no)
		if not fifo_queue:
			continue

		data.append(get_report_row(filters, item_dict, fifo_queue, to_date, precision))

	return data


def get_report_row(filters: Filters, item_dict: dict, fifo_queue: list, to_date: str, precision: int) -> list:
	"""Core's row with the Total Value after the qty, and the value of each age range at the valuation rate."""
	details = item_dict["details"]
	valuation_rate = (
		flt(item_dict.get("total_value") / item_dict.get("total_qty"))
		if not filters.get("show_warehouse_wise_stock")
		else details.valuation_rate
	)
	range_values = get_range_age(filters, fifo_queue, to_date, item_dict, precision)

	row = [details.name, details.item_name, details.description, details.item_group, details.brand]
	if filters.get("show_warehouse_wise_stock"):
		row.append(details.warehouse)

	row.extend(
		[
			flt(item_dict.get("total_qty"), precision),
			item_dict.get("total_value")
			if not filters.get("show_warehouse_wise_stock")
			else flt(item_dict.get("total_qty"), precision) * valuation_rate,
			get_average_age(fifo_queue, to_date),
		]
	)
	# core gives each age range its qty and its value from the slots, here the value is the qty at the rate
	for range_qty in range_values[::2]:
		row.extend([range_qty, flt(range_qty) * valuation_rate])

	row.extend(
		[
			date_diff(to_date, fifo_queue[0][FIFO_DATE_INDEX]),
			date_diff(to_date, fifo_queue[-1][FIFO_DATE_INDEX]),
			details.stock_uom,
		]
	)

	return row


def get_columns(filters: Filters) -> list[dict]:
	"""Core's columns and the Total Value after Available Qty."""
	columns = get_core_columns(filters)
	qty_index = next(index for index, column in enumerate(columns) if column["fieldname"] == "qty")
	columns.insert(
		qty_index + TOTAL_VALUE_OFFSET,
		{"label": _("Total Value"), "fieldname": "total_value", "fieldtype": "Float", "width": 100},
	)

	return columns


def get_chart_data(data: list, filters: Filters) -> dict:
	"""Core's chart of the items with the highest average age, read from the column the Total Value moved."""
	if not data:
		return []

	if filters.get("show_warehouse_wise_stock"):
		return {}

	average_age_column = AVERAGE_AGE_COLUMN + TOTAL_VALUE_OFFSET
	data.sort(key=lambda row: row[average_age_column], reverse=True)
	data = data[:MAX_CHART_ITEMS]

	return {
		"data": {
			"labels": [row[0] for row in data],
			"datasets": [{"name": _("Average Age"), "values": [row[average_age_column] for row in data]}],
		},
		"type": "bar",
	}


class FIFOSlots(CoreFIFOSlots):
	def _get_serial_and_batch_nos(self, row: dict) -> tuple[list, list]:
		"""Serial nos from the bundle, as core reads them. A batch item has no batch nos, so it is aged first
		in, first out by qty and not batch by batch."""
		serial_nos, _batch_nos = super()._get_serial_and_batch_nos(row)

		return serial_nos, []

	def _aggregate_details_by_item(self, wh_wise_data: dict) -> dict:
		"""Core's item rows with the value of the item's stock in each warehouse at that warehouse's rate."""
		item_aggregated_data = super()._aggregate_details_by_item(wh_wise_data)

		for (item_code, _warehouse), row in wh_wise_data.items():
			item_row = item_aggregated_data[item_code]
			item_row["total_value"] = item_row.get("total_value", 0.0) + flt(
				flt(row["total_qty"]) * flt(row["details"]["valuation_rate"])
			)

		return item_aggregated_data

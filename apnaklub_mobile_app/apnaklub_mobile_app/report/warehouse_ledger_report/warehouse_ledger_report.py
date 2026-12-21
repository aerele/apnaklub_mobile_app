# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from erpnext.stock.doctype.inventory_dimension.inventory_dimension import get_inventory_dimensions
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from erpnext.stock.doctype.stock_reconciliation.stock_reconciliation import get_stock_balance_for
from erpnext.stock.doctype.warehouse.warehouse import apply_warehouse_filter
from erpnext.stock.report.stock_ledger.stock_ledger import (
	apply_permitted_warehouses,
	get_opening_balance_from_batch,
	get_serial_and_batch_bundles,
	get_serial_batch_bundle_details,
)
from erpnext.stock.utils import (
	is_reposting_item_valuation_in_progress,
	update_included_uom_in_report,
)
from frappe import _
from frappe.query_builder.functions import CombineDatetime
from frappe.utils import cint, flt


def execute(filters=None):
	is_reposting_item_valuation_in_progress()
	validate_warehouse(filters)
	include_uom = filters.get("include_uom")
	columns = get_columns(filters)
	# as core Stock Ledger: a user restricted to some warehouses sees only those, as a list of warehouses
	if not apply_permitted_warehouses(filters):
		return columns, []
	items = get_items(filters)
	sl_entries = get_stock_ledger_entries(filters, items)
	item_details = get_item_details(items, sl_entries, include_uom)
	if filters.get("batch_no"):
		opening_row = get_batch_opening_balance(filters, columns, sl_entries)
	else:
		opening_row = get_opening_balance(filters, columns, sl_entries)
	# after the opening, which removes the opening stock reconciliations by the rows as fetched
	sl_entries = split_entries_by_batch(sl_entries, filters)
	precision = cint(frappe.db.get_single_value("System Settings", "float_precision"))

	data = []
	conversion_factors = []
	if opening_row:
		data.append(opening_row)
		conversion_factors.append(0)

	actual_qty = stock_value = 0
	if opening_row:
		actual_qty = opening_row.get("warehouse_qty")
		stock_value = opening_row.get("stock_value")

	available_serial_nos = {}
	inventory_dimension_filters_applied = check_inventory_dimension_filters_applied(filters)
	updated_qty = actual_qty
	for sle in sl_entries:
		item_detail = item_details[sle.item_code]

		sle.update(item_detail)

		if filters.get("batch_no") or inventory_dimension_filters_applied:
			actual_qty += flt(sle.actual_qty, precision)
			stock_value += sle.stock_value_difference

			if sle.voucher_type == "Stock Reconciliation" and not sle.actual_qty:
				actual_qty += sle.qty_after_transaction
				stock_value = sle.stock_value

			sle.update({"qty_after_transaction": actual_qty, "stock_value": stock_value})

		sle.update({"in_qty": max(sle.actual_qty, 0), "out_qty": min(sle.actual_qty, 0)})
		updated_qty += sle.in_qty + sle.out_qty
		sle.update({"warehouse_qty": updated_qty, "qty_change": sle.in_qty + sle.out_qty})
		updated_qty = sle.warehouse_qty
		if sle.serial_no:
			update_available_serial_nos(available_serial_nos, sle)

		if sle.actual_qty:
			sle["in_out_rate"] = flt(sle.stock_value_difference / sle.actual_qty, precision)

		elif sle.voucher_type == "Stock Reconciliation":
			sle["in_out_rate"] = sle.valuation_rate

		data.append(sle)

		if include_uom:
			conversion_factors.append(item_detail.conversion_factor)

	update_included_uom_in_report(columns, data, include_uom, conversion_factors)
	return columns, data


def split_entries_by_batch(sl_entries, filters):
	"""Give each ledger entry the batch and qty of its Serial and Batch Bundle.

	In v16 the Stock Ledger Entry keeps no batch, the bundle does, and one bundle can hold several batches. As in
	core Stock Ledger, an entry with a batch filter keeps only the qty of that batch. Without the filter an entry
	of a multi batch bundle becomes one row per batch, so every row has a single batch and the running balance
	stays the sum of the rows.
	"""
	bundle_details = get_serial_batch_bundle_details(sl_entries, filters)

	split_entries = []
	for sle in sl_entries:
		batch_totals = {}
		for entry in bundle_details.get(sle.serial_and_batch_bundle, []):
			# a serial only bundle has no batch, its entry stays as it is
			if not entry.batch_no:
				continue
			total = batch_totals.setdefault(entry.batch_no, [0, 0])
			total[0] += flt(entry.qty)
			total[1] += flt(entry.stock_value_difference)

		if not batch_totals:
			split_entries.append(sle)
			continue

		qty_after_transaction = flt(sle.qty_after_transaction) - flt(sle.actual_qty)
		stock_value = flt(sle.stock_value) - flt(sle.stock_value_difference)
		for batch_no, (qty, stock_value_difference) in batch_totals.items():
			qty_after_transaction += qty
			stock_value += stock_value_difference
			batch_sle = sle.copy()
			batch_sle.update(
				{
					"batch_no": batch_no,
					"actual_qty": qty,
					"stock_value_difference": stock_value_difference,
					"qty_after_transaction": qty_after_transaction,
					"stock_value": stock_value,
				}
			)
			split_entries.append(batch_sle)

	return split_entries


def update_available_serial_nos(available_serial_nos, sle):
	serial_nos = get_serial_nos(sle.serial_no)
	key = (sle.item_code, sle.warehouse)
	if key not in available_serial_nos:
		stock_balance = get_stock_balance_for(
			sle.item_code, sle.warehouse, sle.posting_date, sle.posting_time
		)
		serials = get_serial_nos(stock_balance["serial_nos"]) if stock_balance["serial_nos"] else []
		available_serial_nos.setdefault(key, serials)

	existing_serial_no = available_serial_nos[key]
	for sn in serial_nos:
		if sle.actual_qty > 0:
			if sn in existing_serial_no:
				existing_serial_no.remove(sn)
			else:
				existing_serial_no.append(sn)
		else:
			if sn in existing_serial_no:
				existing_serial_no.remove(sn)
			else:
				existing_serial_no.append(sn)

	sle.balance_serial_no = "\n".join(existing_serial_no)


def get_columns(filters):
	columns = [
		{"label": _("Date"), "fieldname": "date", "fieldtype": "Datetime", "width": 150},
		{
			"label": _("Item"),
			"fieldname": "item_code",
			"fieldtype": "Link",
			"options": "Item",
			"width": 100,
		},
		{"label": _("Item Name"), "fieldname": "item_name", "width": 100},
		{
			"label": _("Stock UOM"),
			"fieldname": "stock_uom",
			"fieldtype": "Link",
			"options": "UOM",
			"width": 90,
		},
	]

	# for dimension in get_inventory_dimensions():
	# 	columns.append(
	# 		{
	# 			"label": _(dimension.doctype),
	# 			"fieldname": dimension.fieldname,
	# 			"fieldtype": "Link",
	# 			"options": dimension.doctype,
	# 			"width": 110,
	# 		}
	# 	)

	columns.extend(
		[
			{
				"label": _("Warehouse"),
				"fieldname": "warehouse",
				"fieldtype": "Link",
				"options": "Warehouse",
				"width": 150,
			},
			{
				"label": _("In Qty"),
				"fieldname": "in_qty",
				"fieldtype": "Float",
				"width": 80,
				"convertible": "qty",
			},
			{
				"label": _("Out Qty"),
				"fieldname": "out_qty",
				"fieldtype": "Float",
				"width": 80,
				"convertible": "qty",
			},
			{
				"label": _("Qty Change"),
				"fieldname": "qty_change",
				"fieldtype": "Float",
				"width": 80,
				"convertible": "qty",
			},
			{
				"label": _("Balance Qty"),
				"fieldname": "qty_after_transaction",
				"fieldtype": "Float",
				"width": 100,
				"convertible": "qty",
			},
			{
				"label": _("Warehouse Balance Qty"),
				"fieldname": "warehouse_qty",
				"fieldtype": "Float",
				"width": 100,
				"convertible": "qty",
			},
			# {
			# 	"label": _("Item Group"),
			# 	"fieldname": "item_group",
			# 	"fieldtype": "Link",
			# 	"options": "Item Group",
			# 	"width": 100,
			# },
			# {
			# 	"label": _("Brand"),
			# 	"fieldname": "brand",
			# 	"fieldtype": "Link",
			# 	"options": "Brand",
			# 	"width": 100,
			# },
			# {"label": _("Description"), "fieldname": "description", "width": 200},
			# {
			# 	"label": _("Incoming Rate"),
			# 	"fieldname": "incoming_rate",
			# 	"fieldtype": "Currency",
			# 	"width": 110,
			# 	"options": "Company:company:default_currency",
			# 	"convertible": "rate",
			# },
			# {
			# 	"label": _("Avg Rate (Balance Stock)"),
			# 	"fieldname": "valuation_rate",
			# 	"fieldtype": filters.valuation_field_type,
			# 	"width": 180,
			# 	"options": "Company:company:default_currency"
			# 	if filters.valuation_field_type == "Currency"
			# 	else None,
			# 	"convertible": "rate",
			# },
			# {
			# 	"label": _("Valuation Rate"),
			# 	"fieldname": "in_out_rate",
			# 	"fieldtype": filters.valuation_field_type,
			# 	"width": 140,
			# 	"options": "Company:company:default_currency"
			# 	if filters.valuation_field_type == "Currency"
			# 	else None,
			# 	"convertible": "rate",
			# },
			# {
			# 	"label": _("Balance Value"),
			# 	"fieldname": "stock_value",
			# 	"fieldtype": "Currency",
			# 	"width": 110,
			# 	"options": "Company:company:default_currency",
			# },
			# {
			# 	"label": _("Value Change"),
			# 	"fieldname": "stock_value_difference",
			# 	"fieldtype": "Currency",
			# 	"width": 110,
			# 	"options": "Company:company:default_currency",
			# },
			{
				"label": _("Batch"),
				"fieldname": "batch_no",
				"fieldtype": "Link",
				"options": "Batch",
				"width": 100,
			},
			{"label": _("Voucher Type"), "fieldname": "voucher_type", "width": 110},
			{
				"label": _("Voucher #"),
				"fieldname": "voucher_no",
				"fieldtype": "Dynamic Link",
				"options": "voucher_type",
				"width": 100,
			},
			# {
			# 	"label": _("Serial No"),
			# 	"fieldname": "serial_no",
			# 	"fieldtype": "Link",
			# 	"options": "Serial No",
			# 	"width": 100,
			# },
			# {"label": _("Balance Serial No"), "fieldname": "balance_serial_no", "width": 100},
			# {
			# 	"label": _("Project"),
			# 	"fieldname": "project",
			# 	"fieldtype": "Link",
			# 	"options": "Project",
			# 	"width": 100,
			# },
			{
				"label": _("Company"),
				"fieldname": "company",
				"fieldtype": "Link",
				"options": "Company",
				"width": 110,
			},
		]
	)

	return columns


def get_stock_ledger_entries(filters, items):
	sle = frappe.qb.DocType("Stock Ledger Entry")
	query = (
		frappe.qb.from_(sle)
		.select(
			sle.item_code,
			sle.posting_datetime.as_("date"),
			sle.warehouse,
			sle.posting_date,
			sle.posting_time,
			sle.actual_qty,
			sle.incoming_rate,
			sle.valuation_rate,
			sle.company,
			sle.voucher_type,
			sle.qty_after_transaction,
			sle.stock_value_difference,
			sle.voucher_no,
			sle.stock_value,
			sle.batch_no,
			sle.serial_no,
			sle.project,
			sle.serial_and_batch_bundle,
		)
		.where(
			(sle.docstatus < 2)
			& (sle.is_cancelled == 0)
			& (sle.posting_date[filters.from_date : filters.to_date])
		)
		.orderby(CombineDatetime(sle.posting_date, sle.posting_time))
		.orderby(sle.creation)
	)

	inventory_dimension_fields = get_inventory_dimension_fields()
	if inventory_dimension_fields:
		for fieldname in inventory_dimension_fields:
			query = query.select(fieldname)
			if fieldname in filters and filters.get(fieldname):
				query = query.where(sle[fieldname].isin(filters.get(fieldname)))

	if items:
		query = query.where(sle.item_code.isin(items))

	for field in ["voucher_no", "project", "company"]:
		if filters.get(field) and field not in inventory_dimension_fields:
			query = query.where(sle[field] == filters.get(field))

	# the batch of an entry lives on its Serial and Batch Bundle in v16, so the batch filter matches the bundles
	# holding the batch, as core Stock Ledger does, and the entry's own batch_no only for entries without a bundle
	if filters.get("batch_no") and "batch_no" not in inventory_dimension_fields:
		bundles = get_serial_and_batch_bundles(filters)
		if bundles:
			query = query.where(
				(sle.serial_and_batch_bundle.isin(bundles)) | (sle.batch_no == filters.batch_no)
			)
		else:
			query = query.where(sle.batch_no == filters.batch_no)

	query = apply_warehouse_filter(query, sle, filters)

	return query.run(as_dict=True)


def validate_warehouse(filters):
	"""Stop on a warehouse that does not exist, before core's warehouse filter fails on it with an IndexError."""
	warehouses = filters.get("warehouse") or []
	for warehouse in [warehouses] if isinstance(warehouses, str) else warehouses:
		if not frappe.db.exists("Warehouse", warehouse):
			frappe.throw(
				_("Warehouse {0} not found").format(frappe.bold(warehouse)),
				frappe.DoesNotExistError,
				title=_("Warehouse Not Found"),
			)


def get_inventory_dimension_fields():
	return [dimension.fieldname for dimension in get_inventory_dimensions()]


def get_items(filters):
	item = frappe.qb.DocType("Item")
	query = frappe.qb.from_(item).select(item.name)
	conditions = []

	if item_code := filters.get("item_code"):
		conditions.append(item.name == item_code)
	else:
		if brand := filters.get("brand"):
			conditions.append(item.brand == brand)
		if item_group := filters.get("item_group"):
			if condition := get_item_group_condition(item_group, item):
				conditions.append(condition)

	items = []
	if conditions:
		for condition in conditions:
			query = query.where(condition)
		items = [r[0] for r in query.run()]

	return items


def get_item_details(items, sl_entries, include_uom):
	item_details = {}
	if not items:
		items = list(set(d.item_code for d in sl_entries))

	if not items:
		return item_details

	item = frappe.qb.DocType("Item")
	query = (
		frappe.qb.from_(item)
		.select(item.name, item.item_name, item.description, item.item_group, item.brand, item.stock_uom)
		.where(item.name.isin(items))
	)

	if include_uom:
		ucd = frappe.qb.DocType("UOM Conversion Detail")
		query = (
			query.left_join(ucd)
			.on((ucd.parent == item.name) & (ucd.uom == include_uom))
			.select(ucd.conversion_factor)
		)

	res = query.run(as_dict=True)

	for item in res:
		item_details.setdefault(item.name, item)

	return item_details


def get_child_warehouse(warehouse):
	lft, rgt = frappe.db.get_value("Warehouse", warehouse, ["lft", "rgt"])
	child_warehouse_list = frappe.db.sql(
		"""
			select name from `tabWarehouse`
			where lft >=%s and rgt<=%s and is_group = 0 and disabled = 0
		""",
		(lft, rgt),
		as_dict=True,
	)
	child_warehouse_list = [i.name for i in child_warehouse_list]
	return tuple(child_warehouse_list)


def get_batch_opening_balance(filters, columns, sl_entries):
	"""Opening of the filtered batch alone, read from the bundles as core Stock Ledger does."""
	if not (filters.item_code and filters.warehouse and filters.from_date):
		return

	# core takes the items as a list, this report filters one item
	opening = get_opening_balance_from_batch(
		frappe._dict(filters, item_code=[filters.item_code]), columns, sl_entries
	)

	return {
		"item_code": _("'Opening'"),
		"warehouse_qty": opening.get("qty_after_transaction", 0),
		"valuation_rate": opening.get("valuation_rate", 0),
		"stock_value": opening.get("stock_value", 0),
	}


def get_opening_balance(filters, columns, sl_entries):
	if not (filters.item_code and filters.warehouse and filters.from_date):
		return
	from erpnext.stock.stock_ledger import get_stock_ledger_entries

	# one warehouse as chosen, or the list of permitted warehouses that apply_permitted_warehouses sets
	warehouses = [filters.warehouse] if isinstance(filters.warehouse, str) else filters.warehouse
	child = [name for warehouse in warehouses for name in get_child_warehouse(warehouse)]
	opening_qty = 0
	for i in child:
		# strictly before the From Date, like core's Stock Ledger report: get_previous_sle takes `<=`, so an entry
		# posted at 00:00:00 on the From Date was counted in the opening and again as a row of the period
		previous_entries = get_stock_ledger_entries(
			{
				"item_code": filters.item_code,
				# "warehouse_condition": get_warehouse_condition(filters.warehouse),
				"warehouse": i,
				"posting_date": filters.from_date,
				"posting_time": "00:00:00",
			},
			"<",
			"desc",
			"limit 1",
		)
		last_entry = previous_entries[0] if previous_entries else {}
		opening_qty += (
			last_entry.get("qty_after_transaction") if last_entry.get("qty_after_transaction") else 0
		)

	# check if any SLEs are actually Opening Stock Reconciliation
	for sle in list(sl_entries):
		if (
			sle.get("voucher_type") == "Stock Reconciliation"
			and sle.posting_date == filters.from_date
			and frappe.db.get_value("Stock Reconciliation", sle.voucher_no, "purpose") == "Opening Stock"
		):
			last_entry = sle
			opening_qty += last_entry.get("qty_after_transaction")
			sl_entries.remove(sle)

	row = {
		"item_code": _("'Opening'"),
		# "qty_after_transaction": opening_qty,
		"warehouse_qty": opening_qty,
		"valuation_rate": last_entry.get("valuation_rate", 0),
		"stock_value": last_entry.get("stock_value", 0),
	}

	return row


def get_item_group_condition(item_group, item_table=None):
	item_group_details = frappe.db.get_value("Item Group", item_group, ["lft", "rgt"], as_dict=1)
	if item_group_details:
		if item_table:
			ig = frappe.qb.DocType("Item Group")
			return item_table.item_group.isin(
				frappe.qb.from_(ig)
				.select(ig.name)
				.where(
					(ig.lft >= item_group_details.lft)
					& (ig.rgt <= item_group_details.rgt)
					& (item_table.item_group == ig.name)
				)
			)
		else:
			return f"item.item_group in (select ig.name from `tabItem Group` ig \
				where ig.lft >= {item_group_details.lft} and ig.rgt <= {item_group_details.rgt} and item.item_group = ig.name)"


def check_inventory_dimension_filters_applied(filters) -> bool:
	for dimension in get_inventory_dimensions():
		if dimension.fieldname in filters and filters.get(dimension.fieldname):
			return True

	return False

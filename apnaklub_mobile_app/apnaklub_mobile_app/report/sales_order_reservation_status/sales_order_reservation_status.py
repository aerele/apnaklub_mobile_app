# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

import contextlib
import datetime
import json
from collections import defaultdict

import frappe
from erpnext.selling.doctype.sales_order.sales_order import close_or_unclose_sales_orders
from frappe import _
from frappe.query_builder import Order
from frappe.utils import cint, escape_html, flt, strip_html

TEXT_FILTERS = ("company", "customer", "order_id", "warehouse")
DATE_FILTERS = ("from_date", "to_date")
MAX_ORDERS_PER_CLOSE = 200  # keeps one request short; the report JS shows the same limit
BACKGROUND_CLOSE_ABOVE = 5  # more eligible orders than this are closed by a background job
# Background closes up to this many orders use the "default" queue (300 s job timeout, so about 6 s per order);
# larger ones use "long" with an hour (about 18 s per order at the 200 limit). Small batches then do not wait
# behind long jobs such as stock reposts.
LONG_QUEUE_ABOVE = 50
CLOSE_TIMEOUTS = {"default": 300, "long": 3600}
# The background job saves after every this many orders, so a later failure or timeout keeps what was closed.
# (The in-request path takes at most BACKGROUND_CLOSE_ABOVE orders: one batch, saved when the request ends.)
CLOSE_BATCH_SIZE = 100
CLOSE_SAVEPOINT = "so_reservation_close"


def execute(filters=None):
	filters = frappe._dict(filters or {})
	validate_filters(filters)
	return get_columns(), get_data(filters)


def validate_filters(filters):
	"""Company is required (Reserved Value is in company currency). Filters come from the client as JSON:
	a list or dict would otherwise reach the query as an operator."""
	if not filters.get("company"):
		frappe.throw(_("Company is mandatory"))
	for key in TEXT_FILTERS + DATE_FILTERS:
		allowed = str if key in TEXT_FILTERS else (str, datetime.date)
		if filters.get(key) and not isinstance(filters[key], allowed):
			frappe.throw(_("Invalid filter: {0}").format(key))


def get_columns():
	return [
		column("sales_order", _("Sales Order"), "Link", 180, "Sales Order"),
		# Data, not Link: a Link column makes the report check read access to Pick List, which Sales roles lack.
		# The report's JS formatter shows it as a link (the latest draft only).
		column("pick_list", _("Pick List"), "Data", 180, align="left"),
		column("order_id", _("Order Id"), "Data", 140, align="left"),
		column("transaction_date", _("Date"), "Date", 100),
		column("customer", _("Customer"), "Link", 200, "Customer"),
		column("reserved_qty", _("Reserved Qty (stock UOM)"), "Float", 190, disable_total=1),
		column("warehouse", _("Warehouse"), "Data", 150, align="left"),
		column("status", _("Status"), "Data", 140, align="left"),
		column("items", _("Items"), "Int", 140, disable_total=1),  # last column: the "Show Items" button
	]


def get_data(filters):
	orders = get_orders(filters)
	if not orders:
		return []

	names = [order.name for order in orders]
	warehouses = get_warehouse_tree(filters.warehouse) if filters.warehouse else None
	figures = get_item_figures(names, warehouses)
	drafts = get_draft_pick_lists(names)

	data = []
	for order in orders:
		figure = figures[order.name]
		if warehouses and not figure.in_warehouse:
			continue
		draft = drafts.get(order.name)
		if cint(filters.has_pick_list) and not draft:
			continue

		data.append(
			{
				"sales_order": order.name,
				"pick_list": draft[0].name if draft else None,
				"order_id": order.order_id,
				"transaction_date": order.transaction_date,
				"customer": order.customer,
				"status": order.status,
				"warehouse": get_warehouse_label(figure.warehouses),
				"items": figure.item_count,
				"reserved_qty": figure.reserved_qty,
			}
		)

	# oldest order first: those are the ones that have been holding stock the longest
	data.sort(key=lambda row: (row["transaction_date"], row["sales_order"]))
	return data


def get_orders(filters):
	"""Submitted orders that nothing has been picked, delivered or billed against and that still reserve stock."""
	conditions = [
		["docstatus", "=", 1],
		["status", "not in", ["Closed", "On Hold"]],
		["per_picked", "=", 0],
		["per_delivered", "=", 0],
		["per_billed", "=", 0],
		["company", "=", filters.company],
	]
	if filters.customer:
		conditions.append(["customer", "=", filters.customer])
	if filters.order_id:
		conditions.append(["order_id", "=", filters.order_id])
	if filters.from_date:
		conditions.append(["transaction_date", ">=", filters.from_date])
	if filters.to_date:
		conditions.append(["transaction_date", "<=", filters.to_date])

	# get_list, not qb: it applies the user's role and user permissions (company, customer, ...)
	return frappe.get_list(
		"Sales Order",
		filters=conditions,
		fields=["name", "customer", "order_id", "transaction_date", "status"],
		limit_page_length=0,
	)


def get_warehouse_tree(warehouse):
	"""The warehouse itself, or every warehouse under it when a group is chosen."""
	bounds = frappe.db.get_value("Warehouse", warehouse, ["lft", "rgt"])
	if not bounds:
		return {warehouse}
	lft, rgt = bounds
	return set(frappe.get_all("Warehouse", filters={"lft": [">=", lft], "rgt": ["<=", rgt]}, pluck="name"))


def get_item_figures(names, warehouses=None):
	"""Per order: item rows, reserved qty, reserving warehouses.

	Counts the rows ERPNext itself reserves (SalesOrder.update_reserved_qty, stock_balance.get_reserved_qty):
	stock items with a warehouse that are not drop-shipped, and the stock components of a product bundle.
	With `warehouses`, only rows in them count; `in_warehouse` tells whether any row of the order is in them.
	"""
	figures = defaultdict(
		lambda: frappe._dict(item_count=0, reserved_qty=0, warehouses=set(), in_warehouse=False)
	)

	so_rows = get_order_item_rows(names)
	for row in so_rows:
		figure = figures[row.parent]
		figure.item_count += 1
		figure.in_warehouse = figure.in_warehouse or bool(warehouses and row.warehouse in warehouses)
		qty, reason = get_reservation(row, row.stock_qty, row.delivered_by_supplier, warehouses)
		if not reason:
			add_reservation(figure, qty, row.warehouse)

	order_rows = {row.name: row for row in so_rows}
	for row in get_packed_item_rows(names):
		figure = figures[row.parent]
		figure.in_warehouse = figure.in_warehouse or bool(warehouses and row.warehouse in warehouses)
		bundle_row = order_rows.get(row.parent_detail_docname)
		if bundle_row:
			qty, reason = get_reservation(row, row.qty, bundle_row.delivered_by_supplier, warehouses)
			if not reason:
				add_reservation(figure, qty, row.warehouse)

	return figures


def get_reservation(row, qty, drop_shipped, warehouses=None):
	"""The one rule for a single line (an order row, or a packed row with its bundle's drop-ship flag):
	(reserved qty, reason it reserves nothing). The reason is None when it reserves, else one of
	not_stock, drop_shipped, no_warehouse, other_warehouse (outside `warehouses`).
	Used by the report's totals and by the Show Items dialog, so the two always agree."""
	if not row.is_stock_item:
		return 0, "not_stock"
	if drop_shipped:
		return 0, "drop_shipped"
	if not row.warehouse:
		return 0, "no_warehouse"
	if warehouses and row.warehouse not in warehouses:
		return 0, "other_warehouse"
	return flt(qty), None


def add_reservation(figure, qty, warehouse):
	figure.reserved_qty += flt(qty)
	figure.warehouses.add(warehouse)


def get_order_item_rows(names):
	item_row = frappe.qb.DocType("Sales Order Item")
	item = frappe.qb.DocType("Item")
	return (
		frappe.qb.from_(item_row)
		.left_join(item)
		.on(item.name == item_row.item_code)
		.select(
			item_row.parent,
			item_row.name,
			item_row.idx,
			item_row.item_code,
			item_row.item_name,
			item_row.warehouse,
			item_row.stock_qty,
			item_row.stock_uom,
			item_row.delivered_by_supplier,
			item.is_stock_item,
			item.item_group,
		)
		.where(item_row.parent.isin(names))
		.orderby(item_row.parent)
		.orderby(item_row.idx)
		.run(as_dict=True)
	)


def get_packed_item_rows(names):
	packed = frappe.qb.DocType("Packed Item")
	item = frappe.qb.DocType("Item")
	return (
		frappe.qb.from_(packed)
		.left_join(item)
		.on(item.name == packed.item_code)
		.select(
			packed.parent,
			packed.parent_detail_docname,
			packed.parent_item,
			packed.item_code,
			packed.item_name,
			packed.warehouse,
			packed.qty,
			packed.uom,
			item.is_stock_item,
			item.item_group,
		)
		.where(
			packed.parent.isin(names)
			& (packed.parenttype == "Sales Order")
			& (packed.item_code != packed.parent_item)
		)
		.orderby(packed.parent)
		.orderby(packed.idx)
		.run(as_dict=True)
	)


def get_draft_pick_lists(names):
	"""Order -> its draft Pick Lists, latest modified first."""
	pick_list = frappe.qb.DocType("Pick List")
	pick_list_item = frappe.qb.DocType("Pick List Item")
	rows = (
		frappe.qb.from_(pick_list_item)
		.join(pick_list)
		.on(pick_list.name == pick_list_item.parent)
		.select(pick_list_item.sales_order, pick_list.name, pick_list.modified)
		.where(pick_list_item.sales_order.isin(names) & (pick_list.docstatus == 0))
		.distinct()
		.orderby(pick_list.modified, order=Order.desc)
		.orderby(pick_list.name, order=Order.desc)
		.run(as_dict=True)
	)
	drafts = defaultdict(list)
	for row in rows:
		drafts[row.sales_order].append(row)
	return drafts


def get_warehouse_label(warehouses):
	if len(warehouses) > 1:
		return _("Multiple")
	return next(iter(warehouses), "")


@frappe.whitelist()
def get_order_items(sales_order):
	"""The lines behind an order's Reserved Qty, for the report's Show Items dialog (read only).

	One entry per order line in order, each with what it reserves (stock UOM) by the same rule the report
	uses; a product bundle line is followed by its stock components. The total is the report's Reserved Qty.
	"""
	if not isinstance(sales_order, str) or not sales_order:
		frappe.throw(_("Sales Order must be a name"))
	# has_permission lets a missing name through for Administrator, so look the order up as well
	frappe.has_permission("Sales Order", "read", doc=sales_order, throw=True)
	name = frappe.db.get_value("Sales Order", sales_order, "name")
	if not name:
		frappe.throw(
			_("Sales Order {0} not found").format(frappe.bold(sales_order)), frappe.DoesNotExistError
		)

	notes = {
		"not_stock": _("Not a stock item"),
		"drop_shipped": _("Drop-shipped"),
		"no_warehouse": _("No warehouse"),
	}
	components = defaultdict(list)
	for row in get_packed_item_rows([name]):
		if row.is_stock_item:
			components[row.parent_detail_docname].append(row)

	lines = []
	for row in get_order_item_rows([name]):
		qty, reason = get_reservation(row, row.stock_qty, row.delivered_by_supplier)
		note = notes.get(reason)
		if reason == "not_stock" and components.get(row.name):
			note = _("Product bundle")
		lines.append(order_line(row, row.stock_uom, qty, note))
		for component in components.get(row.name, []):
			qty, reason = get_reservation(component, component.qty, row.delivered_by_supplier)
			note = notes.get(reason) or _("In bundle {0}").format(component.parent_item)
			lines.append(order_line(component, component.uom, qty, note))

	return {
		"sales_order": name,
		"items": lines,
		"total_reserved": sum(line["reserved_qty"] for line in lines),
	}


def order_line(row, stock_uom, reserved_qty, note):
	return {
		"item_code": row.item_code,
		"item_name": row.item_name,
		"item_group": row.item_group,
		"warehouse": row.warehouse,
		"reserved_qty": reserved_qty,
		"stock_uom": stock_uom,
		"note": note,
	}


@frappe.whitelist(methods=["POST"])
def close_sales_orders(names):
	"""Close the given Sales Orders; a draft Pick List on an order does not stop it and is not touched.

	Submitting such a draft later is refused by the before_submit hook of Pick List
	(doc_events/pick_list.py). ERPNext's close_or_unclose_sales_orders only checks write permission on the
	doctype, so each order is checked here, which also applies the user's User Permissions.
	"""
	names = parse_names(names)
	for name in names:
		frappe.has_permission("Sales Order", "write", doc=name, throw=True)
	# the database matches names case-insensitively: work with the stored spelling from here on
	stored = {name: frappe.db.get_value("Sales Order", name, "name") for name in names}
	for name, found in stored.items():
		if not found:  # has_permission does not fail for a name that does not exist
			frappe.throw(_("Sales Order {0} not found").format(frappe.bold(name)), frappe.DoesNotExistError)
	names = list(dict.fromkeys(stored.values()))

	if len(names) > BACKGROUND_CLOSE_ABOVE:
		# The job runs as the user who is enqueuing (frappe/utils/background_jobs.py enqueue puts
		# frappe.session.user in the job's queue_args and execute_job calls frappe.set_user(user)).
		# enqueue_after_commit holds the job back until the request's transaction is committed
		# (database.py commit() -> enqueue_jobs_after_commit()), so the worker never starts early and a
		# failed request (rolled back) enqueues nothing.
		queue = get_close_queue(len(names))
		frappe.enqueue(
			f"{__name__}.close_orders_in_background",
			queue=queue,
			timeout=CLOSE_TIMEOUTS[queue],
			names=names,
			user=frappe.session.user,
			enqueue_after_commit=True,
		)
		return {"queued": len(names)}

	# Only orders that are still eligible by the report's rule are closed: the screen may be stale, or the
	# call may not come from the report at all. The others are skipped with their reason.
	closed, skipped = [], []
	for name in names:
		reason = get_reason_not_to_close(name)
		if reason:
			skipped.append((name, reason))
			continue
		close_or_unclose_sales_orders(json.dumps([name]), "Closed")
		add_close_result(name, closed, skipped)

	return {"closed": closed, "skipped": skipped, "message": get_summary_html(closed, skipped, [])}


def close_orders_in_background(names, user):
	"""Background job of close_sales_orders for many orders; runs as `user` and tells them the outcome.

	If anything outside the per-order handling fails, the user gets a red message and the error is
	re-raised for execute_job.
	"""
	# execute_job sets the enqueuing user, but its deadlock / lock-timeout retry (frappe/utils/background_jobs.py,
	# "return execute_job(site, method, event, job_name, kwargs, ...)" ~line 205) does not pass `user` on, so a
	# retried run would start as Administrator: set it here so the permission checks below always use `user`
	frappe.set_user(user)
	try:
		run_background_close(names, user)
	except Exception as error:
		# execute_job rolls the job back on an exception (frappe.db.rollback() then log_error + commit, and
		# re-raises), which undoes only the batch in progress: batches already committed stay closed. A message
		# published "after commit" would be dropped by that rollback (database.py rollback() empties
		# realtime_log). Published at once, it is sent now.
		# (a failure to send must not hide the original error, which is the one to raise)
		with contextlib.suppress(Exception):
			frappe.publish_realtime(
				"msgprint",
				{
					"title": _("Close Sales Orders"),
					"indicator": "red",
					"message": _(
						"Closing Sales Orders hit an error: {0}. Orders already saved stay closed and anything"
						" after the last save was undone. If no summary message follows, run it again. Orders"
						" already closed are skipped."
					).format(escape_html(strip_html(str(error))[:200] or error.__class__.__name__)),
				},
				user=user,
			)
		raise


def get_close_queue(count):
	"""The background queue for closing `count` orders (only used above BACKGROUND_CLOSE_ABOVE)."""
	return "long" if count > LONG_QUEUE_ABOVE else "default"


def run_background_close(names, user):
	"""Close each order for `user`, saving after every CLOSE_BATCH_SIZE orders, and publish the summary to them.

	Each order is re-checked first (get_reason_not_to_close: the report's rule) and closed on its own
	savepoint, so one failing order is rolled back and reported without undoing the others. A failure
	outside that handling (or a timeout) loses only the batch in progress, and a rerun skips the orders that
	are already Closed. The summary is published after the last commit, which execute_job makes.
	"""
	closed, skipped, failed = [], [], []
	for start in range(0, len(names), CLOSE_BATCH_SIZE):
		close_batch(names[start : start + CLOSE_BATCH_SIZE], closed, skipped, failed)
		frappe.db.commit()

	# "msgprint" is handled by frappe.socketio (public/js/frappe/socketio_client.js), on every desk page
	frappe.publish_realtime(
		"msgprint",
		{
			"title": _("Close Sales Orders"),
			"indicator": "red" if failed else "orange" if skipped else "green",
			"message": get_summary_html(closed, skipped, failed),
		},
		user=user,
		after_commit=True,
	)
	frappe.publish_realtime(
		"so_reservation_close_done",
		{"closed": len(closed), "skipped": len(skipped), "failed": len(failed)},
		user=user,
		after_commit=True,
	)


def close_batch(names, closed, skipped, failed):
	"""Close the eligible orders of one batch, adding each outcome to `closed`, `skipped` or `failed`."""
	for name in names:
		reason = get_reason_not_to_close(name)
		if reason:
			skipped.append((name, reason))
			continue
		# savepoint / rollback(save_point=): frappe/database/database.py (SQL SAVEPOINT / ROLLBACK TO SAVEPOINT);
		# only the database is undone, which is all that closing an order touches
		frappe.db.savepoint(CLOSE_SAVEPOINT)
		try:
			close_or_unclose_sales_orders(json.dumps([name]), "Closed")
		except Exception as error:
			frappe.db.rollback(save_point=CLOSE_SAVEPOINT)
			frappe.log_error(title=_("Closing Sales Order {0} failed").format(name))
			failed.append((name, strip_html(str(error)) or error.__class__.__name__))
		else:
			frappe.db.release_savepoint(CLOSE_SAVEPOINT)
			add_close_result(name, closed, skipped)


def get_reason_not_to_close(name):
	"""Why the order must be left alone now, or None if it may be closed.

	The same rule as get_orders (what the report lists): submitted, not Closed or On Hold, and nothing
	picked, delivered or billed against it. Read fresh, so changes made after the report loaded count.
	"""
	order = frappe.db.get_value(
		"Sales Order",
		name,
		["docstatus", "status", "per_picked", "per_delivered", "per_billed"],
		as_dict=True,
	)
	if not order:
		return _("No longer exists")
	if not frappe.has_permission("Sales Order", "write", doc=name):
		return _("No permission")
	if order.docstatus == 0:
		return _("Not submitted")
	if order.docstatus == 2:
		return _("Cancelled")
	if order.status == "Closed":
		return _("Already closed")
	if order.status == "On Hold":
		return _("On Hold")
	if flt(order.per_delivered):
		return _("Already delivered (partly or fully)")
	if flt(order.per_billed):
		return _("Already billed (partly or fully)")
	if flt(order.per_picked):
		return _("Already picked")


def add_close_result(name, closed, skipped):
	"""Count the order as closed only if it really is Closed now (ERPNext skips some orders silently)."""
	if frappe.db.get_value("Sales Order", name, "status") == "Closed":
		closed.append(name)
	else:
		skipped.append((name, _("ERPNext did not close it")))


def get_summary_html(closed, skipped, failed):
	lines = [
		_("{0} Sales Order closed.").format(len(closed))
		if len(closed) == 1
		else _("{0} Sales Orders closed.").format(len(closed))
	]
	for heading, rows in (
		(_("Skipped:"), skipped),
		(_("Failed (see the Error Log):"), failed),
	):
		if rows:
			items = "".join(f"<li>{escape_html(name)}: {escape_html(why)}</li>" for name, why in rows)
			lines.append(f"{escape_html(heading)}<ul>{items}</ul>")
	return "<br><br>".join(lines)


def parse_names(names):
	"""A non-empty list of Sales Order names, as a list or as JSON text, without repeats."""
	if isinstance(names, str):
		try:
			names = json.loads(names)
		except ValueError:
			frappe.throw(_("Sales Orders must be a list of names"))
	if not isinstance(names, list) or not names or not all(isinstance(name, str) and name for name in names):
		frappe.throw(_("Sales Orders must be a list of names"))
	names = list(dict.fromkeys(names))
	if len(names) > MAX_ORDERS_PER_CLOSE:
		frappe.throw(
			_("You can close at most {0} Sales Orders at a time. Select fewer and run it again.").format(
				MAX_ORDERS_PER_CLOSE
			)
		)
	return names


def column(fieldname, label, fieldtype, width, options=None, disable_total=0, align=None):
	# the datatable right-aligns a column whose first row is empty or a number, so text columns say "left"
	definition = {
		"fieldname": fieldname,
		"label": label,
		"fieldtype": fieldtype,
		"width": width,
		"options": options,
		"disable_total": disable_total,
	}
	if align:
		definition["align"] = align
	return definition

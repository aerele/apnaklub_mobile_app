from itertools import groupby

import frappe
from erpnext.selling.doctype.sales_order.sales_order import (
	make_delivery_note as create_delivery_note_from_sales_order,
)
from erpnext.stock.doctype.pick_list.pick_list import (
	add_product_bundles_to_delivery_note,
	create_dn_wo_so,
	get_moved_serial_nos,
	get_pending_serial_nos,
	set_delivery_note_missing_values,
	update_delivery_note_item,
	validate_item_locations,
)
from frappe import _
from frappe.model.mapper import map_child_doc
from frappe.utils import flt, get_datetime, get_link_to_form

DELIVERY_NOTE = "Delivery Note"
DELIVERY_NOTE_ITEM = "Delivery Note Item"


def before_save(self, method):
	item_list = []
	item_pick_list = []
	for row in self.locations:
		# if row.picked_qty > row.qty:
		# 	frappe.throw(f"Row: {row.idx} Picked Qty can not be greater than {row.qty}.")
		if (row.item_code + row.warehouse) not in item_list:
			item_list.append(row.item_code + row.warehouse)
		if row.picked_qty and (row.item_code + row.warehouse) not in item_pick_list:
			item_pick_list.append(row.item_code + row.warehouse)
	self.total_item_count = len(item_list)
	self.total_picked_item_count = len(item_pick_list)


def validate(self, method):
	if not self.get("locations"):
		frappe.throw(_("No items available to pick. Check stock in the selected warehouse."))
	validate_sales_order(self)
	update_sales_order_on_validate(self)
	# set_assign_to(self)
	if not self.save_time:
		self.save_time = get_datetime()
	if self._action == "submit":
		remove_unpick_item_rows(self)
		self.submit_time = get_datetime()


def before_submit(self, method):
	"""Do not submit a Pick List that has rows of a Closed Sales Order: its Delivery Note could not be made.
	On Hold orders are not blocked. Runs for every way of submitting (desk, API, background)."""
	orders = get_sales_orders_of_rows(self.get("locations"))
	if not orders:
		return
	closed = set(frappe.get_all("Sales Order", {"name": ["in", orders], "status": "Closed"}, pluck="name"))
	messages = [
		_(
			"Cannot submit: Sales Order {0} is Closed. Remove its rows from this Pick List or re-open the Sales Order."
		).format(get_link_to_form("Sales Order", name))
		for name in orders
		if name in closed
	]
	if not messages:
		return
	if len(messages) > 1:
		messages = ["<ul>" + "".join(f"<li>{message}</li>" for message in messages) + "</ul>"]
	frappe.throw(messages[0], title=_("Sales Order Closed"))


def get_sales_orders_of_rows(rows):
	"""The Sales Orders the rows belong to, in row order: from sales_order and from the order line
	(sales_order_item), so clearing a row's sales_order through the API does not hide its order."""
	orders = [row.sales_order for row in rows if row.sales_order]
	lines = list(dict.fromkeys(row.sales_order_item for row in rows if row.sales_order_item))
	if lines:
		parents = dict(
			frappe.get_all("Sales Order Item", {"name": ["in", lines]}, ["name", "parent"], as_list=True)
		)
		orders += [parents[line] for line in lines if line in parents]
	return list(dict.fromkeys(orders))


def before_cancel(self, method):
	"""As in v14, a Pick List whose goods went out on a submitted Delivery Note is not cancelled before it.

	v14 Delivery Notes linked their Pick List, so the cancel link check refused it. v16 core lets the cancel ignore
	Delivery Notes, which would leave the Pick List and its Sales Order marked cancelled for delivered goods."""
	submitted = frappe.get_all(
		DELIVERY_NOTE,
		filters=[
			[DELIVERY_NOTE, "docstatus", "=", 1],
			[DELIVERY_NOTE_ITEM, "against_pick_list", "=", self.name],
		],
		pluck="name",
		distinct=True,
	)
	if submitted:
		frappe.throw(
			_(
				"Cannot cancel this Pick List: Delivery Note {0} is submitted against it. Cancel it first."
			).format(", ".join(get_link_to_form(DELIVERY_NOTE, name) for name in submitted)),
			title=_("Delivery Note Submitted"),
		)


def on_cancel(self, method):
	update_sales_order_status_on_cancel(self)


def on_trash(self, method):
	update_sales_order_status_on_trash(self)


def on_submit(self, method):
	if frappe.db.get_single_value("Apnaklub Settings", "auto_create_delivery_note_from_pick_list"):
		if (
			frappe.db.get_value("Customer", self.customer, "customer_group") == "Individual"
			and not self.is_internal_customer
			and self.parent_warehouse != "BEA-S - AK"
			and self.parent_warehouse != "BCH-S - AK"
		):
			if frappe.db.get_single_value("Apnaklub Settings", "create_dn_and_si_in_background"):
				frappe.enqueue(
					"apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list.enqueue_delivery_note",
					name=self.name,
					queue="long",
					timeout=4000,
					enqueue_after_commit=True,
				)
			else:
				make_and_submit_delivery_note(self.name)


def make_and_submit_delivery_note(name):
	dn = create_delivery_note(name)
	dn.submit()


def enqueue_delivery_note(name):
	"""Background job only. Inside the Pick List submit a rollback would undo the
	submit itself, so there the error is left to stop the submit instead."""
	try:
		make_and_submit_delivery_note(name)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(
			title=f"Delivery Note Creation Failed for Pick List {name}",
			message=frappe.get_traceback(),
			reference_doctype="Pick List",
			reference_name=name,
		)
		frappe.db.set_value("Pick List", name, "delivery_note_status", "Delivery Note Creation Failed")


def validate_sales_order(self):
	exists = frappe.db.exists(
		self.doctype,
		{
			"docstatus": ["in", [0, 1]],
			"sales_order": self.locations[0].sales_order,
			"name": ("!=", self.name),
		},
	)
	role_list = frappe.get_roles(frappe.session.user)
	if exists and "Internal Control" not in role_list:
		frappe.throw(
			_("Pick List {0} already exists against sales order {1}").format(
				get_link_to_form(self.doctype, exists), self.locations[0].sales_order
			)
		)


def update_sales_order_on_validate(self):
	if self.locations[0].sales_order:
		frappe.db.set_value(
			"Sales Order", self.locations[0].sales_order, "pick_list_status", "Pick List Created"
		)
		if self._action == "submit":
			frappe.db.set_value(
				"Sales Order", self.locations[0].sales_order, "pick_list_status", "Pick List Submitted"
			)


def update_sales_order_status_on_cancel(self):
	if self.locations[0].sales_order:
		frappe.db.set_value(
			"Sales Order", self.locations[0].sales_order, "pick_list_status", "Pick List Cancelled"
		)


def update_sales_order_status_on_trash(self):
	if self.locations[0].sales_order:
		frappe.db.set_value("Sales Order", self.locations[0].sales_order, "pick_list_status", "")


def remove_unpick_item_rows(self):
	to_remove = [d for d in self.get("locations") if not d.picked_qty]

	for d in to_remove:
		self.remove(d)


@frappe.whitelist()
def create_delivery(source_name: str, target_doc: str | dict | None = None, target: str | None = None):
	"""The Pick List's Create button: Delivery Notes keep apnaklub's mapping, other targets stay core's."""
	from erpnext.stock.doctype.pick_list.pick_list import create_delivery as core_create_delivery

	# the same target core would pick
	target = target or (frappe.flags.args or {}).get("target") or DELIVERY_NOTE
	if target == DELIVERY_NOTE:
		return create_delivery_note(source_name, target_doc)
	return core_create_delivery(source_name, target_doc, target)


@frappe.whitelist()
def create_delivery_note(source_name: str, target_doc: str | dict | None = None):
	frappe.has_permission("Pick List", "read", source_name, throw=True)
	pick_list = frappe.get_doc("Pick List", source_name)
	validate_item_locations(pick_list)
	validate_no_draft_delivery_note(pick_list)
	sales_dict = dict()
	sales_orders = []
	delivery_note = None
	for location in pick_list.locations:
		if location.sales_order:
			sales_orders.append(
				frappe.db.get_value(
					"Sales Order", location.sales_order, ["customer", "name as sales_order"], as_dict=True
				)
			)

	# groupby joins only neighbouring rows, so sort first as core does or a customer's orders are split
	for customer, rows in groupby(
		sorted(sales_orders, key=lambda so: so["customer"]), key=lambda so: so["customer"]
	):
		sales_dict[customer] = {row.sales_order for row in rows}

	if sales_dict:
		delivery_note = create_dn_with_so(sales_dict, pick_list)

	if any(
		not row.sales_order and flt(row.picked_qty) > flt(row.delivered_qty) for row in pick_list.locations
	):
		delivery_note = create_dn_wo_so(pick_list)

	if not delivery_note:
		frappe.throw(_("Nothing picked in this Pick List is left to deliver."))

	frappe.msgprint(_("Delivery Note(s) created for the Pick List"))
	return delivery_note


def validate_no_draft_delivery_note(pick_list):
	"""In v14 the first Delivery Note of a Pick List, even a draft, hid its Create button. v16 only warns on
	the form and the Delivery Note is also made in the background, so a draft blocks another one here."""
	drafts = frappe.get_all(
		DELIVERY_NOTE,
		filters=[
			[DELIVERY_NOTE, "docstatus", "=", 0],
			[DELIVERY_NOTE_ITEM, "against_pick_list", "=", pick_list.name],
		],
		pluck="name",
		distinct=True,
	)
	if not drafts:
		return
	if not frappe.has_permission(DELIVERY_NOTE, "read"):
		# the block applies to every user, but only a user who may read Delivery Notes is shown which one
		frappe.throw(
			_("A draft Delivery Note already exists for this Pick List. Submit or delete it first."),
			title=_("Draft Delivery Note Exists"),
		)
	frappe.throw(
		_("Draft Delivery Note {0} already exists for this Pick List. Submit or delete it first.").format(
			", ".join(get_link_to_form(DELIVERY_NOTE, name) for name in drafts)
		),
		title=_("Draft Delivery Note Exists"),
	)


def create_dn_with_so(sales_dict, pick_list):
	delivery_note = None
	created_delivery_note = None

	item_table_mapper = {
		"doctype": "Delivery Note Item",
		"field_map": {
			"rate": "rate",
			"name": "so_detail",
			"parent": "against_sales_order",
		},
		"condition": lambda doc: abs(doc.delivered_qty) < abs(doc.qty) and doc.delivered_by_supplier != 1,
	}

	for customer in sales_dict:
		for so in sales_dict[customer]:
			delivery_note = None
			delivery_note = create_delivery_note_from_sales_order(
				so, delivery_note, kwargs={"skip_item_mapping": True}
			)
			break
		if delivery_note:
			# map all items of all sales orders of that customer
			for so in sales_dict[customer]:
				map_pl_locations(pick_list, item_table_mapper, delivery_note, so)
			if not delivery_note.get("items"):
				# everything picked for this customer was delivered already
				continue
			delivery_note.flags.ignore_mandatory = True
			# v16 fills each packed item's warehouse, batch and serial no from its Pick List row on save
			delivery_note.insert()
			created_delivery_note = delivery_note

	return created_delivery_note


def map_pl_locations(pick_list, item_mapper, delivery_note, sales_order=None):
	# Same answer for every row of this sales order, so ask once.
	is_internal_customer = frappe.get_value("Sales Order", sales_order, "is_internal_customer")
	moved_serial_nos = get_moved_serial_nos(
		[location for location in pick_list.locations if location.sales_order == sales_order]
	)

	for location in pick_list.locations:
		if location.sales_order != sales_order or location.product_bundle_item:
			continue

		# only what is left to deliver, as core does: an earlier Delivery Note may have taken part of it
		if flt(location.picked_qty) - flt(location.delivered_qty) <= 0:
			continue

		if location.sales_order_item:
			sales_order_item = frappe.get_doc("Sales Order Item", location.sales_order_item)
		else:
			sales_order_item = None

		source_doc = sales_order_item or location

		dn_item = map_child_doc(source_doc, delivery_note, item_mapper)

		if dn_item:
			dn_item.pick_list_item = location.name
			# v16 links each row to its Pick List: status, delivered qty and packed items read it
			dn_item.against_pick_list = pick_list.name
			dn_item.warehouse = location.warehouse
			dn_item.qty = flt(location.picked_qty - location.delivered_qty) / (
				flt(location.conversion_factor) or 1
			)
			dn_item.batch_no = location.batch_no
			dn_item.serial_no = get_pending_serial_nos(location, moved_serial_nos)
			# as core: the row keeps using its batch and serial fields, so a changed qty is not checked against a
			# copy of the Pick List's Serial and Batch Bundle made for the full picked qty
			dn_item.use_serial_batch_fields = location.use_serial_batch_fields
			if is_internal_customer:  # custom change
				# dn_item.warehouse = pick_list.parent_warehouse
				dn_item.target_warehouse = pick_list.intransit_warehouse

			update_delivery_note_item(source_doc, dn_item, delivery_note)

	# only this sales order's bundles, as the rows above, so a bundle is not added once per order
	add_product_bundles_to_delivery_note(pick_list, delivery_note, item_mapper, sales_order)
	set_delivery_note_missing_values(delivery_note)

	delivery_note.set_target_warehouse = pick_list.intransit_warehouse
	# delivery_note.actual_target_warehouse = pick_list.set_target_warehouse
	delivery_note.parent_warehouse = pick_list.parent_warehouse
	delivery_note.customer_order_ids = pick_list.customer_order_ids
	delivery_note.company = pick_list.company
	delivery_note.customer = frappe.get_value("Sales Order", sales_order, "customer")


# def set_assign_to(self):
# 	data = frappe.db.get_value(
#       "ToDo",
#       {
#           "reference_type": "Pick List",
#           "reference_name": "STO-PICK-2023-00067",
#           "status": ("!=", "Cancelled"),
#       },
#       ["allocated_to as owner", "creation"],
#       order_by ="creation desc",
#       as_dict=True
#   )
# 	if data:
# 		self.db_set("assigned_user", data.owner)
# 		self.db_set("assigned_time", data.creation)

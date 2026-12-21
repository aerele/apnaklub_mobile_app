import json

import frappe
from erpnext.controllers.accounts_controller import get_taxes_and_charges
from frappe import _
from frappe.model.mapper import get_mapped_doc
from frappe.query_builder import Order
from frappe.utils import flt

from apnaklub_mobile_app.api.barcode import get_variants
from apnaklub_mobile_app.api.warehouse import get_barcode_map, get_batch_qty, validate_warehouse


@frappe.whitelist()
def get_delivery_notes():
	frappe.has_permission("Delivery Note", "read", throw=True)
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_warehouse(request_data)
		dn = frappe.qb.DocType("Delivery Note")
		warehouse = frappe.qb.DocType("Warehouse")
		data = (
			frappe.qb.from_(dn)
			.join(warehouse)
			.on(warehouse.name == dn.set_target_warehouse)
			.select(
				dn.name,
				dn.set_target_warehouse,
				dn.total_item_count,
				dn.total_internal_received_qty,
				dn.pr_submitted_count,
				dn.total_returned_qty,
				dn.submitted_mobile,
				dn.order_id,
			)
			.where(
				(dn.is_internal_customer == 1)
				& (dn.docstatus == 1)
				& (dn.status != "Closed")
				& dn.purchase_receipt_status.notin(["Closed", "Completely Received"])
				& (dn.is_return == 0)
				& (warehouse.destination_warehouse == request_data.get("warehouse"))
			)
			.orderby(dn.name, order=Order.desc)
			.run(as_dict=True)
		)
		return {"count": len(data), "data": data}


@frappe.whitelist()
def get_remaining_delivery_note_items():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_delivery_note(request_data)
		dni = frappe.qb.DocType("Delivery Note Item")
		batch = frappe.qb.DocType("Batch")
		data = (
			frappe.qb.from_(dni)
			.left_join(batch)
			.on(batch.name == dni.batch_no)
			.select(
				dni.name,
				dni.item_code,
				dni.item_name,
				dni.qty,
				dni.mrp,
				dni.skipped,
				dni.internal_received_qty,
				dni.custom_freebie_article,
				batch.mfg_code,
				dni.received_qty,
				dni.returned_qty,
			)
			.where(
				(dni.qty > (dni.internal_received_qty + dni.received_qty + dni.returned_qty))
				& (dni.skipped == 0)
				& (dni.docstatus != 2)
				& (dni.parent == request_data.get("delivery_note"))
			)
			.orderby(dni.idx)
			.run(as_dict=True)
		)
		barcode_map = get_barcode_map([row.item_code for row in data])  # all lines' barcodes in one query
		for row in data:
			row.update({"barcodes": barcode_map.get(row.item_code, [])})
		return data


@frappe.whitelist()
def get_skipped_delivery_note_items():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_delivery_note(request_data)
		data = frappe.get_list(
			"Delivery Note Item",
			filters={"skipped": 1, "docstatus": ["!=", 2], "parent": request_data.get("delivery_note")},
			fields=["name", "item_code", "item_name", "qty", "internal_received_qty", "mrp", "skipped"],
			order_by="idx",
			parent_doctype="Delivery Note",
		)
		return data


@frappe.whitelist()
def get_dn_item_detail():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_delivery_note(request_data)
		validate_delivery_note_item(request_data)
		dn = request_data.get("delivery_note")
		dn_item = request_data.get("delivery_note_item")
		if not request_data.get("parent_warehouse"):
			frappe.throw(_("Please define parent warehouse."))

		parent_warehouse = request_data.get("parent_warehouse")

		dn_detail = get_dn_detail(dn, dn_item)

		item_code = frappe.db.get_value("Delivery Note Item", dn_item, "item_code")

		item_barcodes = frappe.get_list(
			"Item Barcode", {"parent": item_code}, pluck="barcode", parent_doctype="Item"
		)
		variants = get_variants(item_barcodes)

		uoms = frappe.get_list(
			"UOM Conversion Detail",
			{"parent": item_code},
			["idx", "uom", "weight", "conversion_factor"],
			order_by="idx",
			parent_doctype="Item",
		)

		data = dn_detail[0].update(
			{
				"barcodes": item_barcodes,
				"variants": variants,
				"uoms": uoms,
				#'warehouses': [get_bin_qty(item_code= item_code,parent_warehouse= parent_warehouse)],
				"other_batches": [get_batch_qty(item_code=item_code, parent_warehouse=parent_warehouse)],
			}
		)

		return data


@frappe.whitelist()
def update_dn_item():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_delivery_note_item(request_data)
		validate_parent_delivery_note(request_data)
		if "skipped" not in request_data:
			frappe.throw(_("Please define skipped value."))
		frappe.db.set_value(
			"Delivery Note Item",
			request_data.get("delivery_note_item"),
			"skipped",
			request_data.get("skipped"),
		)
		return {
			"msg": "Delivery Note Item updated",
			"name": request_data.get("delivery_note_item"),
			"skipped": request_data.get("skipped"),
		}


def get_dn_detail(dn, dn_item):
	delivery_note = frappe.qb.DocType("Delivery Note")
	dni = frappe.qb.DocType("Delivery Note Item")
	item = frappe.qb.DocType("Item")
	batch = frappe.qb.DocType("Batch")
	# Both mrp columns are selected, as before; as_dict keeps the last one (Item.mrp).
	return (
		frappe.qb.from_(delivery_note)
		.left_join(dni)
		.on(dni.parent == delivery_note.name)
		.left_join(item)
		.on(item.name == dni.item_code)
		.left_join(batch)
		.on(batch.name == dni.batch_no)
		.select(
			delivery_note.name,
			delivery_note.order_id,
			delivery_note.customer,
			delivery_note.status,
			delivery_note.total_item_count,
			delivery_note.total_internal_received_qty,
			delivery_note.pr_submitted_count,
			delivery_note.total_returned_qty,
			dni.name.as_("delivery_note_item"),
			dni.item_code,
			dni.item_name,
			dni.qty,
			dni.mrp,
			dni.internal_received_qty,
			dni.received_qty,
			dni.returned_qty,
			item.mrp,
			item.freebie_article,
			item.shelf_life_in_days,
			dni.batch_no.as_("batch_name"),
			batch.manufacturing_date.as_("batch_manufacturing_date"),
			batch.batch_qty,
			batch.expiry_date.as_("batch_expiry_date"),
			batch.created_through_mobile_app.as_("batch_created_through_mobile_app"),
		)
		.where((delivery_note.name == dn) & (dni.name == dn_item))
		.run(as_dict=True)
	)


def validate_delivery_note(request_data):
	if not request_data.get("delivery_note"):
		frappe.throw(_("Select Delivery Note to get items."))
	if not frappe.db.exists("Delivery Note", request_data.get("delivery_note")):
		frappe.throw(_("Delivery Note {} not exists.").format(request_data.get("delivery_note")))
	if not frappe.has_permission(
		"Delivery Note", "read", request_data.get("delivery_note")
	) or not frappe.has_permission("Delivery Note", "write", request_data.get("delivery_note")):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if frappe.db.get_value("Delivery Note", request_data.get("delivery_note"), "docstatus") == 2:
		frappe.throw(_("Delivery Note {} is Cancelled.").format(request_data.get("delivery_note")))


def get_draft_receipt_item(dn_items):
	"""Name of a draft Purchase Receipt line for any of these DN lines, or None."""
	if not dn_items:
		return None
	pri = frappe.qb.DocType("Purchase Receipt Item")
	rows = (
		frappe.qb.from_(pri)
		.select(pri.name)
		.where((pri.docstatus == 0) & pri.delivery_note_item.isin(dn_items))
		.run()
	)
	return rows[0][0] if rows else None


def get_receipt_items_for_dn_items(dn_items):
	if not dn_items:
		return []
	pri = frappe.qb.DocType("Purchase Receipt Item")
	dn_item = frappe.qb.DocType("Delivery Note Item")
	pr = frappe.qb.DocType("Purchase Receipt")
	return (
		frappe.qb.from_(pri)
		.join(dn_item)
		.on(dn_item.name == pri.delivery_note_item)
		.join(pr)
		.on(pr.name == pri.parent)
		.select(
			pri.parent.as_("purchase_receipt"),
			pr.docstatus,
			pri.name,
			pri.item_code,
			pri.item_name,
			pri.mrp,
			pri.qty,
			pri.parent_sku,
			pri.delivery_note_item,
			pri.warehouse,
			dn_item.qty.as_("dn_item_qty"),
			pri.freebie_article,
		)
		.where((pri.docstatus != 2) & pri.delivery_note_item.isin(dn_items))
		.orderby(pri.idx)
		.run(as_dict=True)
	)


def validate_parent_delivery_note(request_data):
	"""Access check on the Delivery Note that owns the requested line."""
	delivery_note = frappe.db.get_value(
		"Delivery Note Item", request_data.get("delivery_note_item"), "parent"
	)
	validate_delivery_note({"delivery_note": delivery_note})


def validate_delivery_note_item(request_data):
	if not request_data.get("delivery_note_item"):
		frappe.throw(_("Select Delivery Note Item to get details."))
	if not frappe.db.exists("Delivery Note Item", request_data.get("delivery_note_item")):
		frappe.throw(_("Delivery Note Item {} not exists.").format(request_data.get("delivery_note_item")))


@frappe.whitelist()
def create_internal_purchase_receipt():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_delivery_note_item(request_data)
		validate_parent_delivery_note(request_data)
		if not request_data.get("qty"):
			frappe.throw(_("Please enter quantity for creating purchase receipt."))
		if not request_data.get("warehouse"):
			frappe.throw(_("Please enter warehouse for creating purchase receipt."))

		qty = flt(request_data.get("qty"))
		warehouse = request_data.get("warehouse")
		frappe.has_permission("Warehouse", "read", warehouse, throw=True)
		delivery_note_item = frappe.db.get_value(
			"Delivery Note Item", request_data.get("delivery_note_item"), ["*"], as_dict=True
		)
		internal_pr_validation(warehouse, delivery_note_item.item_code, delivery_note_item.batch_no)

		dn_remaining_qty = flt(delivery_note_item.qty) - flt(delivery_note_item.internal_received_qty)
		if qty > dn_remaining_qty:
			frappe.throw(_("Quantity can not be greater than {0}").format(dn_remaining_qty))

		dn_items = frappe.get_list(
			"Delivery Note Item",
			{"parent": delivery_note_item.parent, "docstatus": ["!=", 2]},
			pluck="name",
			parent_doctype="Delivery Note",
		)

		pr_exits = get_draft_receipt_item(dn_items)
		if pr_exits:
			update_purchase_receipt(pr_exits, delivery_note_item, qty, warehouse)
		else:
			doc = make_inter_company_purchase_receipt(
				delivery_note_item.parent, None, delivery_note_item.name, warehouse, qty
			)
			# Set Specified Warehouse as Defualt Value of Warehouse was fetched on creation
			for i in doc.items:
				i.warehouse = warehouse
			doc.save()
			frappe.msgprint(
				_("Purchase Receipt {0} created against {1}.").format(doc.name, delivery_note_item.parent)
			)


def update_purchase_receipt(pr_exits, delivery_note_item, qty, warehouse):
	purchase_receipt = frappe.db.get_value("Purchase Receipt Item", pr_exits, "parent")
	purchase_receipt_doc = frappe.get_doc("Purchase Receipt", purchase_receipt)
	purchase_receipt_doc.check_permission("write")
	conversion_rate = frappe.db.get_value("Delivery Note", delivery_note_item.parent, "conversion_rate")
	from_warehouse = frappe.db.get_value("Delivery Note", delivery_note_item.parent, "set_target_warehouse")

	if abs(delivery_note_item.internal_received_qty) < abs(delivery_note_item.qty):
		pr_item_exists = frappe.db.exists(
			"Purchase Receipt Item", {"delivery_note_item": delivery_note_item.name, "docstatus": 0}
		)
		if pr_item_exists:
			for item in purchase_receipt_doc.items:
				if item.name == pr_item_exists:
					item.qty = qty
					item.received_qty = qty
					item.stock_qty = qty * flt(delivery_note_item.conversion_factor)
					item.warehouse = warehouse
		else:
			purchase_receipt_doc.append(
				"items",
				{
					"delivery_note_item": delivery_note_item.name,
					"purchase_order": delivery_note_item.purchase_order,
					"bom": delivery_note_item.bom,
					"material_request": delivery_note_item.material_request,
					"material_request_item": delivery_note_item.material_request_item,
					"item_code": delivery_note_item.item_code,
					"qty": qty,
					"stock_qty": qty * flt(delivery_note_item.conversion_factor),
					"amount": qty * flt(delivery_note_item.rate),
					"base_amount": (qty * flt(delivery_note_item.rate) * flt(conversion_rate)),
					"warehouse": warehouse,
					"from_warehouse": from_warehouse,
					"batch_no": delivery_note_item.batch_no,
				},
			)
		purchase_receipt_doc.save()
		frappe.msgprint(
			_("Purchase Receipt {0} updated against {1}.").format(
				purchase_receipt_doc.name, delivery_note_item.parent
			)
		)


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def make_inter_company_purchase_receipt(source_name, target_doc=None, dn_item=None, warehouse=None, qty=0):
	return make_inter_company_transaction("Delivery Note", source_name, target_doc, dn_item, warehouse, qty)


def validate_inter_company_currency(doc, company):
	"""ERPNext v16 dropped this check from validate_inter_company_transaction. This mapper copies the source
	exchange rate to the target, so a document in another currency must still be refused, as in v14."""
	if frappe.get_cached_value("Company", company, "default_currency") != doc.currency:
		frappe.throw(
			_("Company currencies of both the companies should match for Inter Company Transactions.")
		)


def make_inter_company_transaction(
	doctype, source_name, target_doc=None, dn_item=None, warehouse=None, qty=0
):
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import (
		get_inter_company_details,
		set_purchase_references,
		update_address,
		update_taxes,
		validate_inter_company_transaction,
	)

	if doctype == "Delivery Note":
		source_doc = frappe.get_doc(doctype, source_name)
		target_doctype = "Purchase Receipt"
		source_document_warehouse_field = "target_warehouse"
		target_document_warehouse_field = "from_warehouse"
	else:
		source_doc = frappe.get_doc(doctype, source_name)
		target_doctype = "Delivery Note"
		source_document_warehouse_field = "from_warehouse"
		target_document_warehouse_field = "target_warehouse"

	validate_inter_company_transaction(source_doc, doctype)
	details = get_inter_company_details(source_doc, doctype)
	validate_inter_company_currency(source_doc, details.get("company"))

	def set_missing_values(source, target):
		target.run_method("set_missing_values")
		set_purchase_references(target)

		if target.doctype == "Purchase Receipt":
			master_doctype = "Purchase Taxes and Charges Template"
		else:
			master_doctype = "Sales Taxes and Charges Template"

		if not target.get("taxes") and target.get("taxes_and_charges"):
			for tax in get_taxes_and_charges(master_doctype, target.get("taxes_and_charges")):
				target.append("taxes", tax)

	def update_details(source_doc, target_doc, source_parent):
		target_doc.inter_company_invoice_reference = source_doc.name
		if target_doc.doctype == "Purchase Receipt":
			target_doc.company = details.get("company")
			target_doc.supplier = details.get("party")
			target_doc.buying_price_list = source_doc.selling_price_list
			target_doc.is_internal_supplier = 1
			target_doc.inter_company_reference = source_doc.name

			# Invert the address on target doc creation
			update_address(target_doc, "supplier_address", "address_display", source_doc.company_address)
			update_address(
				target_doc, "shipping_address", "shipping_address_display", source_doc.customer_address
			)
			update_address(
				target_doc, "billing_address", "billing_address_display", source_doc.customer_address
			)

			update_taxes(
				target_doc,
				party=target_doc.supplier,
				party_type="Supplier",
				company=target_doc.company,
				doctype=target_doc.doctype,
				party_address=target_doc.supplier_address,
				company_address=target_doc.shipping_address,
			)
		else:
			target_doc.company = details.get("company")
			target_doc.customer = details.get("party")
			target_doc.company_address = source_doc.supplier_address
			target_doc.selling_price_list = source_doc.buying_price_list
			target_doc.is_internal_customer = 1
			target_doc.inter_company_reference = source_doc.name

			# Invert the address on target doc creation
			update_address(
				target_doc, "company_address", "company_address_display", source_doc.supplier_address
			)
			update_address(
				target_doc, "shipping_address_name", "shipping_address", source_doc.shipping_address
			)
			update_address(target_doc, "customer_address", "address_display", source_doc.shipping_address)

			update_taxes(
				target_doc,
				party=target_doc.customer,
				party_type="Customer",
				company=target_doc.company,
				doctype=target_doc.doctype,
				party_address=target_doc.customer_address,
				company_address=target_doc.company_address,
				shipping_address_name=target_doc.shipping_address_name,
			)

	def update_item(obj, target, source_parent):
		target.qty = qty
		target.stock_qty = (qty) * flt(obj.conversion_factor)
		target.amount = (qty) * flt(obj.rate)
		target.base_amount = (qty) * flt(obj.rate) * flt(source_parent.conversion_rate)
		target.warehouse = warehouse

	doclist = get_mapped_doc(
		doctype,
		source_name,
		{
			doctype: {
				"doctype": target_doctype,
				"postprocess": update_details,
				"field_no_map": ["taxes_and_charges", "set_warehouse"],
			},
			doctype + " Item": {
				"doctype": target_doctype + " Item",
				"field_map": {
					source_document_warehouse_field: target_document_warehouse_field,
					"name": "delivery_note_item",
					"batch_no": "batch_no",
					"serial_no": "serial_no",
					"purchase_order": "purchase_order",
					"purchase_order_item": "purchase_order_item",
					"material_request": "material_request",
					"Material_request_item": "material_request_item",
				},
				"field_no_map": ["warehouse"],
				"postprocess": update_item,
				"condition": lambda doc: abs(doc.internal_received_qty) < abs(doc.qty)
				and doc.name == dn_item,
			},
		},
		target_doc,
		set_missing_values,
	)

	return doclist


@frappe.whitelist()
def get_purchase_receipt_items_for_dn():
	if frappe.request.data:
		request_data = json.loads(frappe.request.data)
		validate_delivery_note(request_data)
		dn_items = frappe.get_list(
			"Delivery Note Item",
			{"parent": request_data.get("delivery_note"), "docstatus": ["!=", 2]},
			pluck="name",
			parent_doctype="Delivery Note",
		)
		data = get_receipt_items_for_dn_items(dn_items)
		# data = frappe.db.sql(f"""
		# 	select pri.name, pri.item_code, pri.item_name, pri.mrp, pri.qty, pri.delivery_note_item
		# 	from `tabPurchase Receipt Item` pri
		# 	join `tabDelivery Note Item` as dn_item ON dn_item.name = pri.delivery_note_item
		# 	join `tabDelivery Note` as dn ON dn.name = dn_item.parent
		# 	where pri.delivery_note_item IN {dn_items}'
		# 	order by pri.idx""",
		# 	as_dict=True)
		return data


def internal_pr_validation(warehouse, item_code, batch_no):
	parent_name = frappe.db.get_value("Item", item_code, "parent_name")
	if parent_name and "-S " in frappe.db.get_value(
		"Warehouse", warehouse, "parent_warehouse"
	):  # check for saleable warehouse
		batches = get_batch_qty(warehouse=warehouse)
		for d in batches:
			if (
				frappe.db.get_value("Item", d.item_code, "parent_name") == parent_name
				and d.item_code != item_code
			):
				frappe.throw(_("The target warehouse already has an Item with the same parent_name."))
			if (
				d.item_code == item_code and d.warehouse == warehouse and d.name != batch_no
			):  # d.name = batch from sle
				frappe.throw(_("{0} has multiple batches for this Item.").format(warehouse))

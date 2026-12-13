import json
import os
from contextlib import contextmanager

import frappe
from frappe.database.schema import DbColumn
from frappe.utils import cstr, flt


def after_install():
	"""Create the app's custom fields and property setters on a new site; later changes ship as patches."""
	with fixed_decimal_default_check():
		add_naming_series_options()
		create_custom_fields()
		create_property_setter()
	validate_customized_doctypes()


@contextmanager
def fixed_decimal_default_check():
	"""Treat an empty decimal default as 0, so unchanged decimal columns are not altered."""
	original = DbColumn.default_changed_for_decimal
	DbColumn.default_changed_for_decimal = decimal_default_changed
	try:
		yield
	finally:
		DbColumn.default_changed_for_decimal = original


def decimal_default_changed(column, current_def):
	return flt(current_def["default"]) != flt(column.default)


def create_custom_fields():
	"""Create or update only new or changed custom fields, so unchanged tables are not altered."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	pending = {}
	for doctype, fields in load_custom_fields().items():
		for df in fields if isinstance(fields, list) else [fields]:
			if field_needs_update(doctype, df):
				pending.setdefault(doctype, []).append(df)

	if pending:
		# checked once per doctype at the end, since a field can refer to one created after it
		create_custom_fields(pending, ignore_validate=True)


def load_custom_fields():
	custom_fields = {}
	path = os.path.join(os.path.dirname(__file__), "apnaklub_mobile_app/custom_fields")
	for file in os.listdir(path):
		# nosemgrep: frappe-semgrep-rules.rules.security.frappe-security-file-traversal
		with open(os.path.join(path, file)) as f:
			custom_fields.update(json.load(f))
	return custom_fields


def field_needs_update(doctype, df):
	meta = frappe.get_meta("Custom Field")
	keys = [key for key in df if meta.has_field(key)]
	current = frappe.db.get_value(
		"Custom Field", {"dt": doctype, "fieldname": df["fieldname"]}, keys, as_dict=True
	)
	if not current:
		return True
	return any(cstr(current.get(key)) != cstr(df[key]) for key in keys)


# Property setter properties that change the database column or its index
SCHEMA_PROPERTIES = ("fieldtype", "length", "precision", "default", "unique", "search_index")


def create_property_setter():
	"""Create or update only new or changed property setters, and re-sync only tables they change."""
	from frappe.custom.doctype.property_setter.property_setter import make_property_setter

	frappe.logger("apnaklub_mobile_app").info("Creating/Updating Property Setters")
	doctypes_to_sync = set()
	for args in load_property_setters():
		if not property_setter_needs_update(args):
			continue
		make_property_setter(**args, validate_fields_for_doctype=False)
		if args["property"] in SCHEMA_PROPERTIES and not args.get("for_doctype"):
			doctypes_to_sync.add(args["doctype"])

	for doctype in doctypes_to_sync:
		frappe.clear_cache(doctype=doctype)
		frappe.db.updatedb(doctype)


def load_property_setters():
	property_setters = []
	path = os.path.join(os.path.dirname(__file__), "apnaklub_mobile_app/property_setters")
	for file in os.listdir(path):
		# nosemgrep: frappe-semgrep-rules.rules.security.frappe-security-file-traversal
		with open(os.path.join(path, file)) as f:
			for doctype, properties in json.load(f).items():
				property_setters.extend(
					{**args, "doctype": args.get("doctype") or doctype} for args in properties
				)
	return property_setters


def add_naming_series_options():
	"""Add the app's default naming series to the doctype's options, which the site otherwise owns."""
	from frappe.custom.doctype.property_setter.property_setter import make_property_setter

	for args in load_property_setters():
		if (
			args.get("fieldname") != "naming_series"
			or args["property"] != "default"
			or args.get("for_doctype")
		):
			continue
		meta = frappe.get_meta(args["doctype"])
		if not meta.has_field("naming_series"):
			continue
		options = meta.get_naming_series_options()
		if args["value"] in options:
			continue
		make_property_setter(
			args["doctype"],
			"naming_series",
			"options",
			"\n".join([*options, args["value"]]),
			"Text",
			validate_fields_for_doctype=False,
		)
		frappe.clear_cache(doctype=args["doctype"])


def validate_customized_doctypes():
	"""Run Frappe's field checks once per customized doctype, after every field and setter exists."""
	from frappe.core.doctype.doctype.doctype import validate_fields_for_doctype

	doctypes = set(load_custom_fields()) | {args["doctype"] for args in load_property_setters()}
	for doctype in sorted(doctypes):
		frappe.clear_cache(doctype=doctype)
		try:
			validate_fields_for_doctype(doctype)
		except frappe.ValidationError as e:
			raise frappe.ValidationError(f"Customization check failed for {doctype}: {e}") from e


def property_setter_needs_update(args):
	filters = {"doc_type": args["doctype"], "property": args["property"]}
	if args.get("for_doctype"):
		filters["doctype_or_field"] = "DocType"
	else:
		filters["doctype_or_field"] = "DocField"
		filters["field_name"] = args["fieldname"]
	current = frappe.db.get_value("Property Setter", filters, "value")
	return current is None or cstr(current) != cstr(args["value"])

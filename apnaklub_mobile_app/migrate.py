import json
import os
import frappe

def after_migrate():
	create_custom_fields()
	create_property_setter()


def create_custom_fields():
	CUSTOM_FIELDS = {}
	path = os.path.join(os.path.dirname(__file__), "apnaklub_mobile_app/custom_fields")																				
	for file in os.listdir(path):
		with open(os.path.join(path, file), "r") as f:
			CUSTOM_FIELDS.update(json.load(f))
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields(CUSTOM_FIELDS)


def create_property_setter():
	frappe.logger("apnaklub_mobile_app").info("Creating/Updating Property Setters")
	path = os.path.join(os.path.dirname(__file__), "apnaklub_mobile_app/property_setters")
	for file in os.listdir(path):
		with open(os.path.join(path, file), "r") as f:
			property_setters = json.load(f)
			for doctype, properties in property_setters.items():
				for args in properties:
					if not args.get("doctype"):
						args["doctype"] = doctype
					from frappe.custom.doctype.property_setter.property_setter import make_property_setter
					make_property_setter(**args)

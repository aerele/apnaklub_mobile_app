import frappe


# nosemgrep: frappe-semgrep-rules.rules.security.missing-argument-type-hint
@frappe.whitelist()
def get_contact_person_details(contact_person):
	contact_mails = frappe.db.get_list(
		"Contact Email",
		filters={"parent": contact_person, "is_primary": 0},
		fields=["email_id", "is_primary"],
		parent_doctype="Contact",
	)

	contact_person_details = {}

	for i, mail in enumerate(contact_mails, start=2):
		key = f"custom_supplier_email_{i}"
		contact_person_details[key] = mail.email_id

	return contact_person_details

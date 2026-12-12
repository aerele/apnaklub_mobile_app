# Copyright (c) 2023, Nirali Satapara and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

CLOSING_MODULE = (
	"apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher"
)


class ApnaklubSettings(Document):
	def on_update(self):
		ticked = [
			field
			for field in ("use_monthly_receivable_closing", "use_yearly_receivable_closing")
			if self.has_value_changed(field) and self.get(field)
		]
		if ticked:
			# the closings are built in the background, the settings save is not held up by them
			frappe.enqueue(
				f"{CLOSING_MODULE}.create_monthly_closings", queue="long", enqueue_after_commit=True
			)

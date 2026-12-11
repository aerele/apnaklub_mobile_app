"""The patch that deletes every Receivable Closing Voucher so each year is closed again."""

import frappe

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	process_closing,
)
from apnaklub_mobile_app.patches.v14_0.delete_receivable_closings import execute
from apnaklub_mobile_app.tests.receivable_closing_utils import (
	RCV,
	ReceivableClosingTestCase,
	make_closing,
	make_invoice,
)

DOCTYPES = ("Receivable Closing Balance", "Receivable Closing Customer", RCV)


class TestDeleteReceivableClosings(ReceivableClosingTestCase):
	def test_every_closing_with_its_customers_and_balances_is_deleted_and_none_is_made(self):
		(customer,) = self.make_customers(1)
		make_invoice(customer, 100, "2015-06-01")
		closing = make_closing()
		process_closing(closing.name)
		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "Completed")
		# the patch deletes every closing of the site, not only this test's
		self.assertTrue(all(frappe.db.count(doctype) for doctype in DOCTYPES))
		try:
			execute()
			self.assertEqual([frappe.db.count(doctype) for doctype in DOCTYPES], [0, 0, 0])
			# nothing is left to delete the second time, and nothing is created
			execute()
			self.assertEqual([frappe.db.count(doctype) for doctype in DOCTYPES], [0, 0, 0])
		finally:
			# undo the deletion, so the commit in tearDown does not delete the site's other closings
			frappe.db.rollback()

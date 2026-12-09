"""Receivable Closing Voucher progress: one customer fails for real, the others stay done, retry runs only it."""

import frappe

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	process_closing,
	retry,
)
from apnaklub_mobile_app.tests.receivable_closing_utils import (
	COMPANY,
	DEBTORS,
	DEBTORS_2,
	RCB,
	RCV,
	ReceivableClosingTestCase,
	clear_queued_jobs,
	make_closing,
	make_invoice,
)

CHILD = "Receivable Closing Customer"


class TestReceivableClosingProgress(ReceivableClosingTestCase):
	def test_one_failing_customer_leaves_the_others_done_and_retry_runs_only_it(self):
		customers = self.make_customers(4)
		for customer in customers:
			make_invoice(customer, 100, "2015-06-01")
		failing = customers[-1]
		make_invoice(failing, 40, "2015-06-02", account=DEBTORS_2)
		closing = make_closing()
		conflict = self.make_conflicting_row(closing, failing)

		process_closing(closing.name)

		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "Failed")
		statuses = {row.party: row.status for row in get_children(closing.name)}
		self.assertEqual(statuses, {**dict.fromkeys(customers[:-1], "Completed"), failing: "Failed"})
		self.assertEqual(self.balance_rows(closing, failing), [conflict])
		logs = frappe.get_all(
			"Error Log",
			filters={"reference_doctype": RCV, "reference_name": closing.name},
			fields=["method", "error"],
		)
		self.assertEqual([log.method for log in logs], ["Receivable Closing Customer Failed"])
		self.assertIn(closing.name, logs[0].error)
		self.assertIn(failing, logs[0].error)
		done_rows = self.balance_rows(closing, *customers[:-1])
		self.assertEqual(len(done_rows), 3)

		frappe.db.delete(RCB, {"name": conflict})
		retry(closing.name)
		self.assertEqual(clear_queued_jobs(), [closing.name])
		process_closing(closing.name)

		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "Completed")
		self.assertEqual({row.status for row in get_children(closing.name)}, {"Completed"})
		# the finished customers were not run again: their rows are the same ones
		self.assertEqual(self.balance_rows(closing, *customers[:-1]), done_rows)
		self.assertEqual(self.outstanding_by_account(closing, failing), {DEBTORS: 100.0, DEBTORS_2: 40.0})

	def make_conflicting_row(self, closing, customer, account=DEBTORS_2):
		"""Insert the row the job will want for the customer's second account, so its insert fails."""
		row = frappe.new_doc(RCB)
		row.update(
			{
				"receivable_closing_voucher": closing.name,
				"closing_date": closing.closing_date,
				"company": COMPANY,
				"party_type": "Customer",
				"party": customer,
				"account": account,
				"account_currency": "INR",
				"outstanding": 1,
			}
		)
		row.flags.ignore_permissions = row.flags.ignore_links = True
		row.insert()
		return row.name

	def balance_rows(self, closing, *customers):
		return sorted(
			frappe.get_all(
				RCB,
				filters={"receivable_closing_voucher": closing.name, "party": ("in", customers)},
				pluck="name",
			)
		)

	def outstanding_by_account(self, closing, customer):
		rows = frappe.get_all(
			RCB,
			filters={"receivable_closing_voucher": closing.name, "party": customer},
			fields=["account", "outstanding"],
		)
		return {row.account: row.outstanding for row in rows}


def get_children(voucher_name):
	return frappe.get_all(CHILD, filters={"parent": voucher_name}, fields=["party", "status"])

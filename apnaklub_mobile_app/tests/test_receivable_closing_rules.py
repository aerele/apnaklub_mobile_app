"""Receivable Closing Voucher rules: closing date, one closing per year, cancel, retry, unique balance rows."""

import frappe
from frappe.utils import getdate

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	is_job_running,
	process_closing,
	retry,
)
from apnaklub_mobile_app.tests.receivable_closing_utils import (
	COMPANY,
	DEBTORS,
	FUTURE_FY,
	FUTURE_FY_END,
	FUTURE_FY_START,
	FY1,
	FY1_END,
	FY2,
	FY2_END,
	OTHER_COMPANY,
	OTHER_FY,
	OTHER_FY_END,
	OTHER_FY_START,
	RCB,
	RCV,
	USER,
	ReceivableClosingTestCase,
	clear_queued_jobs,
	make_closing,
	make_fiscal_year,
	make_invoice,
)


class TestReceivableClosingRules(ReceivableClosingTestCase):
	def test_settings_flag_exists_and_is_off_by_default(self):
		meta = frappe.get_meta("Apnaklub Settings")
		self.assertTrue(meta.has_field("use_receivable_closing_in_ar_report"))
		# the shipped default, not the value this site happens to hold
		self.assertEqual(meta.get_field("use_receivable_closing_in_ar_report").default, "0")

	def test_closing_date_is_the_fiscal_year_end(self):
		doc = frappe.get_doc(
			{"doctype": RCV, "company": COMPANY, "fiscal_year": FY1, "closing_date": "2000-01-01"}
		)
		doc.insert()
		self.assertEqual(getdate(doc.closing_date), getdate(FY1_END))
		self.assertEqual(doc.status, "Draft")

	def test_submit_queues_the_job_under_the_voucher_name(self):
		doc = frappe.get_doc({"doctype": RCV, "company": COMPANY, "fiscal_year": FY1})
		doc.insert()
		doc.submit()
		self.assertEqual(clear_queued_jobs(), [doc.name])
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Queued")

	def test_second_closing_for_the_same_year_is_blocked(self):
		make_closing(FY1)
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": RCV, "company": COMPANY, "fiscal_year": FY1}).insert()

	def test_fiscal_year_of_another_company_is_blocked(self):
		make_fiscal_year(OTHER_FY, OTHER_FY_START, OTHER_FY_END, company=OTHER_COMPANY)
		self.assertTrue(frappe.db.exists("Fiscal Year", OTHER_FY))
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": RCV, "company": COMPANY, "fiscal_year": OTHER_FY}).insert()

	def test_cancel_deletes_the_rows_and_an_earlier_closing_may_be_cancelled_first(self):
		customer = self.make_customers(1)[0]
		make_invoice(customer, 100, "2015-06-01")
		make_invoice(customer, 50, "2016-06-01")
		first, second = self.close_both_years()
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": first.name}), 1)
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": second.name}), 1)

		# closings do not build on each other, so the earlier one can go while the later one stays
		frappe.get_doc(RCV, first.name).cancel()
		self.assertEqual(frappe.db.get_value(RCV, first.name, "status"), "Canceled")
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": first.name}), 0)
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": second.name}), 1)

		frappe.get_doc(RCV, second.name).cancel()
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": second.name}), 0)
		# a cancelled closing no longer blocks a new one for the same year
		make_closing(FY1)

	def test_second_closing_is_refused_while_another_is_unfinished(self):
		first = make_closing(FY1)
		for status in ("Queued", "In Progress", "Failed"):
			frappe.db.set_value(RCV, first.name, "status", status)
			second = frappe.get_doc({"doctype": RCV, "company": COMPANY, "fiscal_year": FY2})
			second.insert()
			with self.assertRaises(frappe.ValidationError) as caught:
				second.submit()
			self.assertIn(first.name, str(caught.exception))
			self.assertIn("has Failed" if status == "Failed" else status, str(caught.exception))
			second.delete()
		# allowed once the first completed
		frappe.db.set_value(RCV, first.name, "status", "Completed")
		make_closing(FY2)

	def test_second_closing_is_allowed_after_the_first_is_cancelled(self):
		first = make_closing(FY1)
		frappe.get_doc(RCV, first.name).cancel()
		make_closing(FY2)

	def test_fiscal_year_that_has_not_ended_is_refused(self):
		make_fiscal_year(FUTURE_FY, FUTURE_FY_START, FUTURE_FY_END)
		doc = frappe.get_doc({"doctype": RCV, "company": COMPANY, "fiscal_year": FUTURE_FY})
		with self.assertRaises(frappe.ValidationError) as caught:
			doc.insert()
		self.assertIn("has not ended", str(caught.exception))

	def test_unknown_fiscal_year_is_refused_with_a_clear_message(self):
		doc = frappe.get_doc({"doctype": RCV, "company": COMPANY, "fiscal_year": "_RCV No Such Year"})
		with self.assertRaises(frappe.ValidationError) as caught:
			doc.insert()
		self.assertIn("was not found", str(caught.exception))

	def test_job_does_not_run_on_a_closing_another_job_has_in_progress(self):
		customer = self.make_customers(1)[0]
		make_invoice(customer, 100, "2015-06-01")
		doc = make_closing(FY1)
		frappe.db.set_value(RCV, doc.name, "status", "In Progress")
		frappe.db.commit()  # the job runs in its own connection and rolls back what it did not commit
		process_closing(doc.name)
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "In Progress")
		self.assertEqual(frappe.db.count("Receivable Closing Customer", {"parent": doc.name}), 0)

	def test_stuck_closing_can_be_cancelled(self):
		doc = make_closing(FY1)
		frappe.db.set_value(RCV, doc.name, "status", "In Progress")
		self.assertFalse(is_job_running(doc.name))
		frappe.get_doc(RCV, doc.name).cancel()
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Canceled")

	def test_stuck_closing_is_retried_and_finishes(self):
		customer = self.make_customers(1)[0]
		make_invoice(customer, 100, "2015-06-01")
		doc = make_closing(FY1)
		frappe.db.set_value(RCV, doc.name, "status", "In Progress")
		frappe.get_doc(
			{
				"doctype": "Receivable Closing Customer",
				"name": frappe.generate_hash(length=10),
				"parent": doc.name,
				"parenttype": RCV,
				"parentfield": "customers",
				"idx": 1,
				"party_type": "Customer",
				"party": customer,
				"status": "Pending",
			}
		).db_insert()
		self.assertFalse(is_job_running(doc.name))

		retry(doc.name)
		self.assertEqual(clear_queued_jobs(), [doc.name])
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Queued")
		process_closing(doc.name)
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Completed")
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": doc.name, "party": customer}), 1)

	def test_retry_is_refused_for_an_accounts_user_and_for_a_completed_closing(self):
		doc = make_closing(FY1)
		frappe.db.set_value(RCV, doc.name, "status", "Failed")
		frappe.set_user(USER)
		with self.assertRaises(frappe.PermissionError):
			retry(doc.name)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Failed")

		frappe.db.set_value(RCV, doc.name, "status", "Queued")
		process_closing(doc.name)
		self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Completed")
		with self.assertRaises(frappe.ValidationError):
			retry(doc.name)
		clear_queued_jobs()

	def test_balance_row_is_unique_per_closing_party_and_account(self):
		doc = make_closing(FY1)
		customer = self.make_customers(1)[0]
		self.make_balance(doc, customer)
		with self.assertRaises(frappe.UniqueValidationError):
			self.make_balance(doc, customer)
		# another account of the same party is a different key
		self.make_balance(doc, customer, account="Debtors 2 - RCV")
		self.assertEqual(frappe.db.count(RCB, {"receivable_closing_voucher": doc.name}), 2)

	def make_balance(self, closing, customer, account=DEBTORS):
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
				"outstanding": 10,
			}
		)
		row.flags.ignore_permissions = row.flags.ignore_links = True
		row.insert()

	def close_both_years(self):
		first = make_closing(FY1)
		process_closing(first.name)
		second = make_closing(FY2)
		process_closing(second.name)
		for doc in (first, second):
			self.assertEqual(frappe.db.get_value(RCV, doc.name, "status"), "Completed")
		return first, second

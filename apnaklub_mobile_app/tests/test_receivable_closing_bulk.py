"""Receivable Closing job speed rules: rows saved in bulk, returns and journals read in batches, saved in groups."""

from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.utils import flt, now_datetime
from rq.timeouts import JobTimeoutException

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_balance.receivable_closing_balance import (
	get_open_vouchers,
	make_closing_entries,
)
from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher import (
	receivable_closing_voucher as job_module,
)
from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	process_closing,
	retry,
)
from apnaklub_mobile_app.tests.receivable_closing_utils import (
	COMPANY,
	DEBTORS,
	DEBTORS_2,
	FY1,
	FY1_END,
	FY2,
	RCB,
	RCV,
	USER,
	ReceivableClosingTestCase,
	clear_queued_jobs,
	make_balance_row,
	make_closing,
	make_invoice,
	make_return,
)

CHILD = "Receivable Closing Customer"
AMOUNTS = (
	"invoiced",
	"paid",
	"credit_note",
	"outstanding",
	"invoiced_in_account_currency",
	"paid_in_account_currency",
	"credit_note_in_account_currency",
	"outstanding_in_account_currency",
)


class TestReceivableClosingBulk(ReceivableClosingTestCase):
	def test_bulk_rows_equal_the_rows_a_document_insert_stores(self):
		customer = self.make_customers(1)[0]
		bulk_closing = make_closing(FY1)
		frappe.db.set_value(RCV, bulk_closing.name, "status", "Completed")
		document_closing = make_closing(FY2)
		frappe.set_user(USER)
		make_closing_entries(
			self.get_entries(customer), bulk_closing.name, COMPANY, bulk_closing.closing_date
		)
		for values in self.get_entries(customer):
			self.insert_as_document(values, document_closing)
		frappe.set_user("Administrator")

		bulk, document = (self.get_rows(closing) for closing in (bulk_closing, document_closing))
		self.assertEqual(len(bulk), 2)
		self.assertEqual(bulk, document)
		for row in bulk:
			self.assertEqual((row.docstatus, row.idx, row.owner, row.modified_by), (0, 0, USER, USER))
		stored = frappe.get_all(RCB, filters={"receivable_closing_voucher": bulk_closing.name}, fields=["*"])
		self.assertEqual({row.receivable_closing_voucher for row in stored}, {bulk_closing.name})
		self.assertEqual({str(row.closing_date) for row in stored}, {FY1_END})
		self.assertEqual({row.company for row in stored}, {COMPANY})
		self.assertEqual(len({row.name for row in stored}), 2)
		self.assertTrue(all(row.name and row.creation == row.modified for row in stored))
		self.assertLess((now_datetime() - stored[0].creation).total_seconds(), 60)

	def test_accounts_that_net_to_nothing_get_no_row(self):
		customer = self.make_customers(1)[0]
		closing = make_closing(FY1)
		settled = {**self.get_entries(customer)[0], "account": DEBTORS_2, "invoiced": 50.0, "paid": 50.0}
		settled["invoiced_in_account_currency"] = settled["paid_in_account_currency"] = 50.0
		entries = [self.get_entries(customer)[0], settled]
		make_closing_entries(entries, closing.name, COMPANY, closing.closing_date)
		self.assertEqual([row.account for row in self.get_rows(closing)], [DEBTORS])

	def test_the_job_saves_the_same_rows_as_before_for_a_customer_with_two_accounts(self):
		customer = self.make_customers(1)[0]
		make_invoice(customer, 100, "2015-06-01")
		make_invoice(customer, 40, "2015-06-02", account=DEBTORS_2)
		closing = make_closing()
		process_closing(closing.name)
		rows = {row.account: row for row in self.get_rows(closing)}
		self.assertEqual(
			{account: flt(row.outstanding) for account, row in rows.items()}, {DEBTORS: 100, DEBTORS_2: 40}
		)

	def test_a_return_in_another_batch_still_moves_onto_its_invoice(self):
		customers = self.make_customers(5)
		returns = {}
		for position in (1, 2, 4):  # one return in each of the three batches of two
			invoice = make_invoice(customers[position], 100, "2015-06-01")
			credit_note = make_return(invoice, 30, "2015-06-05")
			self.make_payment_against(customers[position], credit_note.name)
			returns[customers[position]] = {credit_note.name: invoice.name}
		for position in (0, 3):
			make_invoice(customers[position], 100, "2015-06-01")
		closing = make_closing()

		seen = {}
		with patch.object(job_module, "RETURNS_BATCH", 2), self.spy_on_closing_entries(seen):
			with self.count_queries("from `tabsales invoice`") as queries:
				process_closing(closing.name)

		self.assertEqual(
			{party: values[0] for party, values in seen.items()}, {c: returns.get(c, {}) for c in customers}
		)
		self.assertEqual(len(queries), 3)  # five customers in batches of two
		for customer, return_entries in returns.items():
			vouchers = get_open_vouchers(
				COMPANY, customer, closing.closing_date, return_entries=return_entries
			)
			self.assertEqual({row.voucher_no for row in vouchers}, set(return_entries.values()))

	def test_returns_are_read_once_for_a_batch_of_five_hundred_customers(self):
		for customer in self.make_customers(3):
			make_invoice(customer, 100, "2015-06-01")
		closing = make_closing()
		with self.count_queries("from `tabsales invoice`") as queries:
			process_closing(closing.name)
		self.assertEqual(len(queries), 1)

	def test_exchange_journals_are_read_once_for_the_whole_job(self):
		for customer in self.make_customers(5):
			make_invoice(customer, 100, "2015-06-01")
		closing = make_closing()
		with self.count_queries("from `tabjournal entry`") as queries:
			process_closing(closing.name)
		self.assertEqual(len(queries), 1)
		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "Completed")

	def test_the_link_cache_is_invalidated_before_each_saved_group(self):
		for customer in self.make_customers(5):
			make_invoice(customer, 100, "2015-06-01")
		closing = make_closing()
		# 5 customers in groups of 2 are saved 3 times, not once per row or once per job
		with patch.object(job_module, "COMMIT_EVERY", 2), patch.object(
			job_module, "invalidate_distinct_link_doctypes"
		) as invalidate:
			process_closing(closing.name)
		balance_calls = [call for call in invalidate.call_args_list if call.args[0] == RCB]
		self.assertEqual(len(balance_calls), 3)

	def test_customers_are_saved_in_groups_and_a_crash_loses_only_the_open_group(self):
		customers = self.prepare_customers(5)
		closing = make_closing()
		# the third group never starts: the job is stopped while it closes the fifth customer
		with patch.object(job_module, "COMMIT_EVERY", 2), self.stop_job_at(customers[4]):
			process_closing(closing.name)

		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "Failed")
		self.assertEqual(
			self.get_statuses(closing), {**dict.fromkeys(customers[:4], "Completed"), customers[4]: "Pending"}
		)
		self.assertEqual(self.balance_parties(closing), customers[:4])

		retry(closing.name)
		clear_queued_jobs()
		process_closing(closing.name)
		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "Completed")
		self.assertEqual(set(self.get_statuses(closing).values()), {"Completed"})
		self.assertEqual(self.balance_parties(closing), customers)

	def test_a_customer_closed_in_the_group_that_was_lost_is_not_left_completed(self):
		customers = self.prepare_customers(5)
		closing = make_closing()
		# the job stops on the fourth customer, so the third was closed but never saved
		with patch.object(job_module, "COMMIT_EVERY", 2), self.stop_job_at(customers[3]):
			process_closing(closing.name)

		statuses = self.get_statuses(closing)
		self.assertEqual(statuses[customers[2]], "Pending")
		self.assertEqual(self.balance_parties(closing), customers[:2])
		self.assertEqual(
			statuses, {**dict.fromkeys(customers[:2], "Completed"), **dict.fromkeys(customers[2:], "Pending")}
		)

		retry(closing.name)
		clear_queued_jobs()
		process_closing(closing.name)
		self.assertEqual(self.balance_parties(closing), customers)
		self.assertEqual(set(self.get_statuses(closing).values()), {"Completed"})

	def test_a_failing_customer_in_a_later_group_leaves_the_earlier_groups_done(self):
		customers = self.prepare_customers(5)
		closing = make_closing()
		conflict = make_balance_row(closing, customers[3], DEBTORS)

		with patch.object(job_module, "COMMIT_EVERY", 2):
			process_closing(closing.name)

		self.assertEqual(frappe.db.get_value(RCV, closing.name, "status"), "Failed")
		self.assertEqual(
			self.get_statuses(closing), {**dict.fromkeys(customers, "Completed"), customers[3]: "Failed"}
		)
		# the failing customer keeps only the row that was there, the job's own row for it was undone
		failed_rows = frappe.get_all(RCB, filters={"party": customers[3]}, pluck="name")
		self.assertEqual(failed_rows, [conflict])
		self.assertEqual(self.balance_parties(closing), customers)
		logs = frappe.get_all("Error Log", filters={"reference_name": closing.name}, pluck="method")
		self.assertEqual(logs, ["Receivable Closing Customer Failed"])

		frappe.db.delete(RCB, {"name": conflict})
		retry(closing.name)
		clear_queued_jobs()
		process_closing(closing.name)
		self.assertEqual(set(self.get_statuses(closing).values()), {"Completed"})
		self.assertEqual(sorted(self.balance_parties(closing)), customers)

	def test_if_the_savepoint_is_gone_the_unsaved_customers_stay_pending(self):
		customers = self.prepare_customers(5)
		closing = make_closing()
		conflict = make_balance_row(closing, customers[1], DEBTORS)
		real_rollback = frappe.db.rollback

		def rollback(*args, **kwargs):
			if kwargs.get("save_point"):
				raise frappe.db.OperationalError("SAVEPOINT does not exist")
			return real_rollback(*args, **kwargs)

		with patch.object(job_module, "COMMIT_EVERY", 3), patch.object(frappe.db, "rollback", rollback):
			process_closing(closing.name)

		statuses = self.get_statuses(closing)
		# the first customer was closed in the group the rollback undid, so it is Pending and has no rows
		self.assertEqual(statuses[customers[0]], "Pending")
		self.assertEqual(statuses[customers[1]], "Failed")
		self.assertEqual({statuses[c] for c in customers[2:]}, {"Completed"})
		self.assertNotIn(customers[0], self.balance_parties(closing))

		frappe.db.delete(RCB, {"name": conflict})
		retry(closing.name)
		clear_queued_jobs()
		process_closing(closing.name)
		self.assertEqual(set(self.get_statuses(closing).values()), {"Completed"})
		self.assertEqual(sorted(self.balance_parties(closing)), customers)

	def prepare_customers(self, count):
		customers = self.make_customers(count)
		for customer in customers:
			make_invoice(customer, 100, "2015-06-01")
		return customers

	def get_entries(self, customer):
		entries = []
		for account, invoiced, paid in ((DEBTORS, 100.0, 20.0), (DEBTORS_2, 40.0, 0.0)):
			entry = {
				"party_type": "Customer",
				"party": customer,
				"account": account,
				"account_currency": "INR",
			}
			for suffix in ("", "_in_account_currency"):
				entry.update(
					{
						f"invoiced{suffix}": invoiced,
						f"paid{suffix}": paid,
						f"credit_note{suffix}": 0.0,
					}
				)
			entries.append(entry)
		return entries

	def insert_as_document(self, values, closing):
		"""Save a closing row the way the job did before the bulk insert."""
		values = {**values, "outstanding": values["invoiced"] - values["paid"]}
		values["outstanding_in_account_currency"] = values["outstanding"]
		row = frappe.new_doc(RCB)
		row.update(values)
		row.update(
			{
				"receivable_closing_voucher": closing.name,
				"closing_date": closing.closing_date,
				"company": COMPANY,
			}
		)
		row.flags.ignore_permissions = row.flags.ignore_links = True
		row.insert()

	def get_rows(self, closing):
		"""The closing's rows without what differs between two inserts: name, times and the closing itself."""
		rows = frappe.get_all(
			RCB, filters={"receivable_closing_voucher": closing.name}, fields=["*"], order_by="account"
		)
		for row in rows:
			for field in ("name", "creation", "modified", "receivable_closing_voucher", "closing_date"):
				row.pop(field)
		return rows

	def make_payment_against(self, customer, credit_note):
		"""A payment ledger entry that names the credit note, which has to be moved onto its invoice."""
		frappe.get_doc(
			{
				"doctype": "Payment Ledger Entry",
				"posting_date": "2015-06-10",
				"company": COMPANY,
				"account_type": "Receivable",
				"account": DEBTORS,
				"account_currency": "INR",
				"party_type": "Customer",
				"party": customer,
				"voucher_type": "Payment Entry",
				"voucher_no": "_RCV PE",
				"against_voucher_type": "Sales Invoice",
				"against_voucher_no": credit_note,
				"amount": 5,
				"amount_in_account_currency": 5,
				"delinked": 0,
			}
		).insert(ignore_permissions=True, ignore_links=True)

	def get_statuses(self, closing):
		rows = frappe.get_all(CHILD, filters={"parent": closing.name}, fields=["party", "status"])
		return {row.party: row.status for row in rows}

	def balance_parties(self, closing):
		return sorted(
			frappe.get_all(RCB, filters={"receivable_closing_voucher": closing.name}, pluck="party")
		)

	@contextmanager
	def spy_on_closing_entries(self, seen):
		"""Record the returns and journals each customer is given."""
		real = job_module.get_closing_entries

		def spy(company, party, to_date, accounts, return_entries, err_journals):
			seen[party] = (dict(return_entries), err_journals)
			return real(company, party, to_date, accounts, return_entries, err_journals)

		with patch.object(job_module, "get_closing_entries", spy):
			yield

	@contextmanager
	def stop_job_at(self, customer):
		"""Raise the worker's timeout while the customer is closed."""
		real = job_module.get_closing_entries

		def stop(company, party, *args):
			if party == customer:
				raise JobTimeoutException("Task exceeded maximum timeout value")
			return real(company, party, *args)

		with patch.object(job_module, "get_closing_entries", stop):
			yield

	@contextmanager
	def count_queries(self, fragment):
		"""List the selects that contain the fragment."""
		found = []
		real = frappe.db.__class__.sql

		def sql(db, query, *args, **kwargs):
			text = " ".join(str(query).split()).lower()
			if text.startswith("select") and fragment in text:
				found.append(text)
			return real(db, query, *args, **kwargs)

		with patch.object(frappe.db.__class__, "sql", sql):
			yield found

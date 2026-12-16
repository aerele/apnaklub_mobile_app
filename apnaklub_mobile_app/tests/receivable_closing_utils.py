"""Shared setup for the Receivable Closing tests.

Builds a fresh company with its own fiscal years, customers, item and receivable accounts. The closing job
commits per customer, so nothing here can be rolled back: each test purges the transactions it made and the
class purges the masters when it ends.
"""

import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, now_datetime

from apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher import (
	run_closing,
)

COMPANY = "_RCV Test Co"
ABBR = "RCV"
DEBTORS = f"Debtors - {ABBR}"
DEBTORS_2 = f"Debtors 2 - {ABBR}"
DEBTORS_USD = f"Debtors USD - {ABBR}"
CASH = f"Cash - {ABBR}"
ITEM = "_RCV Service"
USER = "_rcv-accounts-user@example.com"
FY1, FY2, FY3 = "_RCV FY1", "_RCV FY2", "_RCV FY3"
FY1_START, FY1_END = "2015-04-01", "2016-03-31"
FY2_START, FY2_END = "2016-04-01", "2017-03-31"
FY3_START, FY3_END = "2017-04-01", "2018-03-31"
FUTURE_FY, FUTURE_FY_START, FUTURE_FY_END = "_RCV FY Future", "2099-04-01", "2100-03-31"
OTHER_COMPANY = "_RCV Other Co"  # a fiscal year may name a company that does not exist
OTHER_FY = "_RCV FY Other"
OTHER_FY_START, OTHER_FY_END = "2018-04-01", "2019-03-31"
RCV = "Receivable Closing Voucher"
RCB = "Receivable Closing Balance"
# doctypes (and their child tables) holding the company's transactions, deleted children first
TRANSACTIONS = {
	"Payment Ledger Entry": [],
	"GL Entry": [],
	"Account Closing Balance": [],
	"Period Closing Voucher": [],
	"Sales Invoice": ["Sales Invoice Item", "Sales Invoice Payment", "Sales Taxes and Charges"],
	"Payment Entry": ["Payment Entry Reference", "Payment Entry Deduction"],
	"Journal Entry": ["Journal Entry Account"],
}


class ReceivableClosingTestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		# cleanups run last-in-first-out: registered before the base class's rollback, this runs after it
		cls.addClassCleanup(purge_everything)
		cls.addClassCleanup(restore_series, get_series_current())
		super().setUpClass()
		purge_everything()
		make_company()
		make_fiscal_year(FY1, FY1_START, FY1_END)
		make_fiscal_year(FY2, FY2_START, FY2_END)
		make_fiscal_year(FY3, FY3_START, FY3_END)
		make_receivable_account(DEBTORS_2)
		make_receivable_account(DEBTORS_USD, currency="USD")
		make_item()
		make_accounts_user()
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		purge_transactions()
		frappe.db.commit()

	def make_customers(self, count):
		return [make_customer(f"_RCV Customer {i}") for i in range(1, count + 1)]


def clear_queued_jobs():
	"""Drop the job on_submit queued for after commit, so no worker later runs a closing the test purged."""
	queued = frappe.flags.enqueue_after_commit or []
	frappe.flags.enqueue_after_commit = []
	prefix = f"{frappe.local.site}::"
	return [(job.get("job_id") or "").removeprefix(prefix) for job in queued]


def make_closing(closing_date=FY1_END, run=True, company=COMPANY, closing_type="Monthly", fiscal_year=None):
	"""Submit a closing for the company, with its queued job dropped, and build it here unless run is False.

	A built closing gets its ledger read time set to now: the job allows a margin for uncommitted entries, but
	every document of a test is committed before, so only what the test changes later counts as changed.
	"""
	doc = frappe.get_doc(
		{
			"doctype": RCV,
			"company": company,
			"closing_type": closing_type,
			"fiscal_year": fiscal_year,
			"closing_date": closing_date,
		}
	)
	doc.insert()
	doc.submit()
	clear_queued_jobs()
	# the jobs read the closing in their own transactions
	frappe.db.commit()  # nosemgrep
	if run:
		run_closing(doc.name)
		frappe.db.set_value(RCV, doc.name, "ledger_as_of", now_datetime())
		frappe.db.commit()  # nosemgrep
		doc.reload()
	return doc


def make_company():
	if frappe.db.exists("Company", COMPANY):
		return
	frappe.get_doc(
		{
			"doctype": "Company",
			"company_name": COMPANY,
			"abbr": ABBR,
			"default_currency": "INR",
			"country": "India",
			"create_chart_of_accounts_based_on": "Standard Template",
			"chart_of_accounts": "Standard",
		}
	).insert()


def make_fiscal_year(name, start, end, company=COMPANY):
	if frappe.db.exists("Fiscal Year", name):
		return
	doc = frappe.get_doc(
		{
			"doctype": "Fiscal Year",
			"year": name,
			"year_start_date": start,
			"year_end_date": end,
			"companies": [{"company": company}],
		}
	)
	doc.flags.ignore_links = company != COMPANY
	doc.insert()


def make_receivable_account(name, currency=None):
	if frappe.db.exists("Account", name):
		return
	frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": name.rsplit(" - ", 1)[0],
			"parent_account": f"Accounts Receivable - {ABBR}",
			"company": COMPANY,
			"account_type": "Receivable",
			"account_currency": currency,
		}
	).insert()


def make_closing_account():
	"""The liability account a Period Closing Voucher posts the year's profit to."""
	name = f"_RCV Closing Reserve - {ABBR}"
	if not frappe.db.exists("Account", name):
		frappe.get_doc(
			{
				"doctype": "Account",
				"account_name": "_RCV Closing Reserve",
				"parent_account": f"Current Liabilities - {ABBR}",
				"company": COMPANY,
				"root_type": "Liability",
				"account_type": "",
			}
		).insert()
	return name


def make_period_closing(fiscal_year, posting_date):
	"""Submit a Period Closing Voucher of the test company."""
	doc = frappe.get_doc(
		{
			"doctype": "Period Closing Voucher",
			"transaction_date": posting_date,
			# a closing from the start of the fiscal year to the date, the period v16 requires
			"period_start_date": frappe.db.get_value("Fiscal Year", fiscal_year, "year_start_date"),
			"period_end_date": posting_date,
			"company": COMPANY,
			"fiscal_year": fiscal_year,
			"closing_account_head": make_closing_account(),
			"remarks": "RCV test",
		}
	)
	doc.insert()
	doc.submit()
	return doc


def make_item():
	if frappe.db.exists("Item", ITEM):
		return
	frappe.get_doc(
		{
			"doctype": "Item",
			"item_code": ITEM,
			"item_group": "Services",
			"stock_uom": "Nos",
			"is_stock_item": 0,
			"gst_hsn_code": "01011010",
		}
	).insert()


def make_customer(name):
	if not frappe.db.exists("Customer", name):
		frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": name,
				"customer_group": "Commercial",
				"territory": "All Territories",
				"customer_identification_number": name,  # mandatory custom field
			}
		).insert()
	return name


def make_accounts_user():
	if frappe.db.exists("User", USER):
		return
	frappe.get_doc(
		{
			"doctype": "User",
			"email": USER,
			"first_name": "RCV Accounts User",
			"send_welcome_email": 0,
			"roles": [{"role": "Accounts User"}],
		}
	).insert()


def make_invoice(customer, amount, date, account=DEBTORS, qty=1, **extra):
	"""Submit a Sales Invoice of one non-stock service line."""
	doc = frappe.get_doc(
		{
			"doctype": "Sales Invoice",
			"company": COMPANY,
			"customer": customer,
			"debit_to": account,
			"parent_warehouse": f"All Warehouses - {ABBR}",  # mandatory custom field
			"set_posting_time": 1,
			"posting_date": date,
			"due_date": add_days(date, 30),
			"items": [{"item_code": ITEM, "qty": qty, "rate": amount, "income_account": f"Sales - {ABBR}"}],
			**extra,
		}
	)
	doc.insert()
	doc.submit()
	return doc


def make_return(invoice, amount, date, own_outstanding=False):
	"""Submit a credit note against the invoice for a part of its value.

	By default it lowers the invoice's outstanding. With own_outstanding it keeps a negative outstanding of
	its own, which can then be refunded.
	"""
	doc = make_return_doc("Sales Invoice", invoice.name)
	doc.update_outstanding_for_self = int(own_outstanding)
	doc.set_posting_time = 1
	doc.posting_date = doc.due_date = date
	doc.items[0].qty = -1
	doc.items[0].rate = amount
	doc.insert()
	doc.submit()
	return doc


def make_credit_note(customer, amount, date):
	"""Submit a credit note that is not against any invoice."""
	return make_invoice(customer, amount, date, qty=-1, is_return=1)


def make_pos_invoice(customer, amount, paid, date, write_off=0):
	"""Submit a POS invoice paid in cash at billing, with an optional write-off."""
	return make_invoice(
		customer,
		amount,
		date,
		is_pos=1,
		payments=[{"mode_of_payment": "Cash", "account": CASH, "amount": paid}],
		write_off_amount=write_off,
		write_off_account=f"Write Off - {ABBR}",
		write_off_cost_center=f"Main - {ABBR}",
	)


def make_payment(invoice, date, amount=None):
	"""Submit a Payment Entry against an invoice, or a refund when the document is a credit note."""
	doc = get_payment_entry("Sales Invoice", invoice.name, party_amount=amount)
	doc.posting_date = date
	doc.reference_no, doc.reference_date = "RCV", date
	doc.insert()
	doc.submit()
	return doc


def make_split_payment(allocations, date):
	"""Submit one Payment Entry that pays several invoices of one customer, each by its own amount."""
	(first, first_amount), *rest = allocations
	doc = get_payment_entry("Sales Invoice", first.name, party_amount=first_amount)
	doc.posting_date = date
	doc.reference_no, doc.reference_date = "RCV", date
	for invoice, amount in rest:
		doc.append(
			"references",
			{
				"reference_doctype": "Sales Invoice",
				"reference_name": invoice.name,
				"due_date": invoice.due_date,
				"total_amount": invoice.grand_total,
				"outstanding_amount": invoice.outstanding_amount,
				"allocated_amount": amount,
			},
		)
	doc.paid_amount = doc.received_amount = sum(amount for _invoice, amount in allocations)
	doc.insert()
	doc.submit()
	return doc


def make_advance(customer, amount, date, account=DEBTORS):
	"""Submit a Payment Entry received from the customer and not allocated to any invoice."""
	doc = frappe.get_doc(
		{
			"doctype": "Payment Entry",
			"payment_type": "Receive",
			"company": COMPANY,
			"posting_date": date,
			"party_type": "Customer",
			"party": customer,
			"paid_from": account,
			"paid_to": CASH,
			"paid_amount": amount,
			"received_amount": amount,
			"reference_no": "RCV",
			"reference_date": date,
		}
	)
	doc.insert()
	doc.submit()
	return doc


def reconcile(payment, invoice):
	"""Allocate an unallocated payment to an invoice with the Payment Reconciliation tool."""
	tool = frappe.get_doc(
		{
			"doctype": "Payment Reconciliation",
			"company": COMPANY,
			"party_type": "Customer",
			"party": payment.party,
			"receivable_payable_account": payment.paid_from,
		}
	)
	tool.get_unreconciled_entries()
	payments = [row.as_dict() for row in tool.payments if row.reference_name == payment.name]
	invoices = [row.as_dict() for row in tool.invoices if row.invoice_number == invoice.name]
	tool.allocate_entries(frappe._dict(payments=payments, invoices=invoices))
	tool.reconcile()


def purge_transactions():
	"""Delete the test company's transactions, closings and closing balances."""
	closings = frappe.get_all(RCV, filters={"company": COMPANY}, pluck="name")
	if closings:
		# by closing, which is indexed: by company would lock every closing's rows
		frappe.db.delete(RCB, {"receivable_closing_voucher": ("in", closings)})
		frappe.db.delete("Receivable Closing Batch", {"parent": ("in", closings)})
		frappe.db.delete("Error Log", {"reference_doctype": RCV, "reference_name": ("in", closings)})
		frappe.db.delete("Comment", {"reference_doctype": RCV, "reference_name": ("in", closings)})
		frappe.db.delete("Version", {"ref_doctype": RCV, "docname": ("in", closings)})
	frappe.db.delete(RCV, {"company": COMPANY})
	for doctype, children in TRANSACTIONS.items():
		names_filter = {"company": COMPANY}
		if doctype in ("Payment Ledger Entry", "GL Entry", "Account Closing Balance"):
			frappe.db.delete(doctype, names_filter)
			continue
		names = frappe.get_all(doctype, filters=names_filter, pluck="name")
		for child in children:
			frappe.db.delete(child, {"parent": ("in", names)})
		frappe.db.delete(doctype, names_filter)


def purge_everything():
	"""Delete the transactions, then the masters the class built."""
	frappe.set_user("Administrator")
	frappe.db.rollback()
	purge_transactions()
	for doctype in ("Customer", "Item"):
		# LIKE would also match "xRCV ..." since _ is a wildcard, so filter the names exactly
		names = frappe.get_all(doctype, filters={"name": ("like", "%RCV %")}, pluck="name")
		for name in (name for name in names if name.startswith("_RCV ")):
			frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
	frappe.delete_doc("User", USER, force=True, ignore_missing=True)
	for fiscal_year in (FY1, FY2, FY3, OTHER_FY, FUTURE_FY):
		frappe.delete_doc("Fiscal Year", fiscal_year, force=True, ignore_missing=True)
	frappe.delete_doc("Company", COMPANY, force=True, ignore_missing=True)
	frappe.db.commit()


def get_series_name():
	"""The naming series counter of this year's closings."""
	return f"ACC-RCV-{now_datetime().year}-"


def get_series_current():
	rows = frappe.db.sql("select current from `tabSeries` where name=%s", get_series_name())
	return rows[0][0] if rows else None


def restore_series(current):
	"""Put the closing counter back to what it was before the tests used it."""
	if current is None:
		frappe.db.delete("Series", {"name": get_series_name()})
	else:
		frappe.db.sql("update `tabSeries` set current=%s where name=%s", (current, get_series_name()))
	frappe.db.commit()

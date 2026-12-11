# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Accounts Receivable that starts from the latest Receivable Closing Voucher on or before the report date.

The rows are core's, voucher by voucher: the closing holds the vouchers open on its date and only the ledger
after it is read (see closing_balances). With a filter a closing cannot answer, the core report runs.

Mirrors ERPNext 14.92.x ReceivablePayableReport. The core methods overridden here or relied on to allocate the
stored vouchers are pinned by a hash in tests/test_receivable_closing_core_pins.py, so an upgrade that changes
them fails there.
"""

import frappe
from erpnext.accounts.report.accounts_receivable.accounts_receivable import ReceivablePayableReport

from apnaklub_mobile_app.apnaklub_mobile_app.report.accounts_receivable_with_closing_balance.closing_balances import (
	REPORT_ARGS,
	ClosingReceivablePayableReport,
	get_applicable_closing,
	use_closing,
)


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not use_closing(filters):
		return ReceivablePayableReport(filters).run(dict(REPORT_ARGS))
	# with no closing yet, the whole ledger is read, still with the faster detail lookups
	return ClosingReceivablePayableReport(filters, get_applicable_closing(filters)).run(dict(REPORT_ARGS))

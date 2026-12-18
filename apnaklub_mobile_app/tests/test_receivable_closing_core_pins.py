"""Pin the ERPNext report code the closing report reuses or overrides, so an upgrade cannot change it unseen."""

import hashlib
import inspect

from erpnext.accounts.report.accounts_receivable.accounts_receivable import ReceivablePayableReport
from frappe.tests import IntegrationTestCase

# sha256 of each method's source in ERPNext 16.63
MIRRORED_METHODS = {
	"get_data": "6afcb9e48b38f40c5574240d767dc85faf9a4ef09638edf46c0609776997f66b",
	"init_voucher_balance": "50fcf1862bf45c96f57b29dc6aa07d91a70430730a95865a6a62db439c7b3c40",
	"update_voucher_balance": "5bdcfc25d6b2a49949469b1c782c21d22d2cc11403e3948cacd82e702dc8d4d0",
	"get_voucher_balance": "85c6747e59c247caa53a0d2c8b6709d5e81fd4c4d73d7097f6e0b0740ce950f2",
	"is_invoice": "ad71c2a7a8600dd51d94ed8a6469c7d07cdd9774d5fe4a3b81f2c92723a0c6dc",
	"is_return": "b7d8f352a730c33c589f1dbb798658679183aa3adf323afbd75e98b6f731ecbe",
	"get_invoices_based_on_sales_partner": "ceacc5e686fea45d8c9c239e3ef49151e76cb2229383d4824244adde6c27130c",
	"get_return_entries": "1aad0cf0bdeaa4d8d32ca0b90cb4842b37181cb8fa6e6d99169d7e014001ba9b",
	"get_exchange_rate_revaluations": "1baff674e39ca303e06a3a61c8cce47bc636390c5fb3b35969011563e5e73233",
	"get_invoice_details": "775e7c1262eeb713c91dcaa24279a48c1eced03768ed904a53a5362a3d187ef9",
	"build_data": "e06946f70655cee1a4fee818b465e458e3c843c4c0d59758c1ea4177ecb702ab",
	"get_party_details": "4be26af6d54fa8eb81d7f7eeadabed1a552c00360bee14ca5bfff0af56a137ba",
	"prepare_ple_query": "9e431342f355878cb768683aac464ebaf2d8e9485e652ebe2aa3371386f5e974",
	"add_common_filters": "f7b280f065d52e374db14a6183be68069d7e500b0ce14fdfcb7442a1c5fbfe92",
	"build_delivery_note_map": "3153088d774c46f36c57b34424a748cb077249e764128f511576737a8d58436a",
	"add_customer_filters": "e3fd864413c9ce92071762ab67c940abd062d048c2aab4cde5d2966ad0a93ab5",
	"add_user_permission_filters": "90f6a7ca3234d648710cbeda1127135a3f81213223464dafe2ca4d177efcd62a",
	"add_payment_term_template_filters": "a8032ea4d8d980b31a2a23aa3ee45336c990261012053666c35ef2f4ea69d568",
}


class TestReceivableClosingCorePins(IntegrationTestCase):
	def test_mirrored_core_methods_are_unchanged(self):
		for name, expected in MIRRORED_METHODS.items():
			source = inspect.getsource(getattr(ReceivablePayableReport, name))
			digest = hashlib.sha256(source.encode()).hexdigest()
			self.assertEqual(
				digest,
				expected,
				f"ReceivablePayableReport.{name} changed in ERPNext. Compare it with ClosingReceivablePayableReport "
				"in closing_balances.py, update the override if needed, then update this hash.",
			)

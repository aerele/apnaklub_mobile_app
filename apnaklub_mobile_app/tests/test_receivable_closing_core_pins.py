"""Pin the ERPNext report code the closing report reuses or overrides, so an upgrade cannot change it unseen."""

import hashlib
import inspect

from erpnext.accounts.report.accounts_receivable.accounts_receivable import ReceivablePayableReport
from frappe.tests.utils import FrappeTestCase

# sha256 of each method's source in ERPNext 14.92.15
MIRRORED_METHODS = {
	"get_data": "17fc9b9fbb642f461ce188de04805978204a81e197745b8d54274171f957c4cd",
	"init_voucher_balance": "39e26f586cf818ac6e025f5d93832a33835c07bf7faef55e696984825ed01216",
	"update_voucher_balance": "66dd18271f46dc12fae93fdec785a13ffcf59bfe803c7ad919953aa5688a7e68",
	"get_voucher_balance": "e41f2e57a2942e7580371fdf7dff98e30836ca81103b7cf598a76a24f29d5c1f",
	"is_invoice": "ad71c2a7a8600dd51d94ed8a6469c7d07cdd9774d5fe4a3b81f2c92723a0c6dc",
	"get_return_entries": "adc61a98457a20e34100e1334f488fef6aec2e0ca28db45884edebbe6e5046b9",
	"get_exchange_rate_revaluations": "1baff674e39ca303e06a3a61c8cce47bc636390c5fb3b35969011563e5e73233",
	"get_invoice_details": "3fee3feb6fc17e98e25be5d64b21ea0ab00944f728c3648196cc98c972f5b431",
	"build_data": "e06946f70655cee1a4fee818b465e458e3c843c4c0d59758c1ea4177ecb702ab",
	"get_party_details": "d8029251c86efae90ba4f729c3a9e6844e3c325dd2b2bbb6c6e2248f94d61895",
	"prepare_ple_query": "5cdf4a84b4151d2d72bbdabd89acc08924b7cc9a88516304a67b28fa0b5b552b",
	"add_common_filters": "f7b280f065d52e374db14a6183be68069d7e500b0ce14fdfcb7442a1c5fbfe92",
	"build_delivery_note_map": "2ef6790364d11ee211772c8f548b25b8fa8bcc0636a55e4febafce12dc4f2b53",
}


class TestReceivableClosingCorePins(FrappeTestCase):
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

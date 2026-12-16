# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Pin the ERPNext status updater code that status_updater.py mirrors or calls, so an upgrade cannot change it unseen.

When a hash changes, re-review customizations/status_updater/status_updater.py against the new core code (rows
core limits, allowance lookup, error text, update_qty order on Update Items), then update the hash here.
"""

import hashlib
import inspect

import frappe
from erpnext.controllers import status_updater as core
from erpnext.controllers.status_updater import StatusUpdater
from frappe.tests import IntegrationTestCase

from apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater import (
	ApnaklubStatusUpdater,
)

# sha256 of each source in ERPNext 16.63
MIRRORED_METHODS = {
	# the per-link loop and the return billing filter that rows_core_checks and check_rows_core_skips repeat
	"validate_qty": "e62f41925138a5ad15b85386185ec16453c7fb89db54262e983a800a9a034f37",
	# the rows core limits (stock, bundle and subcontracted rows), asked for by rows_core_checks
	"fetch_items_with_pending_qty": "72faa54c967278afb7ab7b9a834d462eb42b0de85b0819c1f4cb82843166b35c",
	# the allowance check the hook runs on the rows core skips
	"check_overflow_with_allowance": "b28af26f73d596ee7a79c667a275acd8ad0c40ce4218deb55e838a5b83477ba2",
	# the error the hook raises
	"limits_crossed_error": "fb6fcc5d336726adcbdc51c7898bc8c6e24c7a0cbf68545c07879e23a27815b6",
	# refreshes the linked quantities, then calls validate_qty, which the extension runs after
	"update_prevdoc_status": "273e2c18837a9e0109976a8882811d94eaa42b27fbd63ea342936695cf3edf14",
}
MIRRORED_FUNCTIONS = {
	# the item and global allowance lookup behind check_overflow_with_allowance
	"get_allowance_for": "e0f8e69f5a9e6bfeeaed6c7d172fb4c8cd382192f813b01cc44208570d38556a",
}


def digest(source):
	return hashlib.sha256(source.encode()).hexdigest()


class TestStatusUpdaterCorePins(IntegrationTestCase):
	def test_mirrored_core_methods_are_unchanged(self):
		for name, expected in MIRRORED_METHODS.items():
			self.assertEqual(
				digest(inspect.getsource(getattr(StatusUpdater, name))),
				expected,
				f"StatusUpdater.{name} changed in ERPNext. Re-review status_updater.py, then update this hash.",
			)

	def test_mirrored_core_functions_are_unchanged(self):
		for name, expected in MIRRORED_FUNCTIONS.items():
			self.assertEqual(
				digest(inspect.getsource(getattr(core, name))),
				expected,
				f"{name} changed in ERPNext. Re-review status_updater.py, then update this hash.",
			)

	def test_extension_wraps_core_validate_qty_of_every_extended_doctype(self):
		extended = frappe.get_hooks("extend_doctype_class", app_name="apnaklub_mobile_app")
		self.assertTrue(extended)
		for doctype in extended:
			with self.subTest(doctype=doctype):
				controller = frappe.get_doc({"doctype": doctype}).__class__
				self.assertTrue(issubclass(controller, ApnaklubStatusUpdater))
				self.assertTrue(issubclass(controller, StatusUpdater))
				# the extension comes first, so its validate_qty runs and reaches core's through super()
				self.assertIs(controller.validate_qty, ApnaklubStatusUpdater.validate_qty)

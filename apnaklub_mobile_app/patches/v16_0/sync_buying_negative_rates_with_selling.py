import frappe

from apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater import (
	SELLING_SETTINGS,
	sync_negative_rates_to_buying,
)


def execute():
	"""Buying documents allowed negative rates only when Selling Settings did; v16 reads Buying Settings."""
	sync_negative_rates_to_buying(frappe.get_single(SELLING_SETTINGS))

# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Fiscal years for tests that post on fixed dates.

before_tests makes the fiscal year of the year the test site is made in, so a test posting on a date of another
year makes that year itself. The class rollback removes it, but ERPNext keeps the fiscal years in its cache, so
the class also forgets them once rolled back.
"""

import frappe
from frappe.utils import getdate

# the cache keys ERPNext's Fiscal Year clears when one is changed (FiscalYear.clear_fiscal_year_cache)
FISCAL_YEAR_CACHE_KEYS = ["fiscal_years", "bootinfo"]


def ensure_fiscal_year(posting_date):
	"""Make the calendar fiscal year of the date when the site has none for it."""
	if frappe.db.exists(
		"Fiscal Year", {"year_start_date": ("<=", posting_date), "year_end_date": (">=", posting_date)}
	):
		return
	year = getdate(posting_date).year
	frappe.get_doc(
		doctype="Fiscal Year",
		year=str(year),
		year_start_date=f"{year}-01-01",
		year_end_date=f"{year}-12-31",
	).insert()


def forget_fiscal_years():
	"""Drop cached fiscal years, so one a rollback removed is not still used."""
	frappe.cache.delete_value(FISCAL_YEAR_CACHE_KEYS)

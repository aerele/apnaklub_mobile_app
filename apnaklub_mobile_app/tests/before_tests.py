"""Seed a fresh test site with the records the app's tests expect from the production-like test site."""

import frappe
from erpnext.setup.utils import enable_all_roles_and_domains, set_defaults_for_tests
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from frappe.desk.page.setup_wizard.setup_wizard import setup_complete
from frappe.utils import add_days, now_datetime, nowdate

from apnaklub_mobile_app.tests.test_sales_order_reservation_status import make_customer, make_item

COMPANY = "Apnaklub Test"
ABBR = "AT"
WAREHOUSE_TREE = {"BLR": ["BLR-S-A1"], "BLR2": ["BLR2-S-A1"]}
CUSTOMER = "ZZ Seed Customer"
RESERVED_ITEMS = ["ZZ-SEED-1", "ZZ-SEED-2", "ZZ-SEED-3"]
UNRESERVED_ITEM = "ZZ-SEED-4"
WAREHOUSE_TYPE = "Stores"


def before_tests():
	frappe.clear_cache()
	if not frappe.db.a_row_exists("Company"):
		complete_setup()
	prepare_test_site()
	make_company()
	make_warehouses()
	make_bins()
	frappe.db.commit()


def complete_setup():
	"""Set up as an Indian INR company like production, so new documents default to INR."""
	year = now_datetime().year
	setup_complete(
		{
			"currency": "INR",
			"full_name": "Test User",
			"company_name": COMPANY,
			"timezone": "Asia/Kolkata",
			"company_abbr": ABBR,
			"industry": "Retail",
			"country": "India",
			"fy_start_date": f"{year}-01-01",
			"fy_end_date": f"{year}-12-31",
			"language": "english",
			"company_tagline": "Testing",
			"email": "test@example.com",
			"password": "test",
			"chart_of_accounts": "Standard",
		}
	)


def prepare_test_site():
	"""What ERPNext's before_tests did after setup; v16 keeps only its helpers."""
	frappe.db.delete("Item Price")
	enable_all_roles_and_domains()
	set_defaults_for_tests()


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


def make_warehouses():
	if not frappe.db.exists("Warehouse Type", WAREHOUSE_TYPE):
		frappe.get_doc({"doctype": "Warehouse Type", "name": WAREHOUSE_TYPE}).insert()
	for group, children in WAREHOUSE_TREE.items():
		make_warehouse(group, f"All Warehouses - {ABBR}", is_group=1)
		for child in children:
			make_warehouse(child, f"{group} - {ABBR}")


def make_warehouse(name, parent, is_group=0):
	if frappe.db.exists("Warehouse", f"{name} - {ABBR}"):
		return
	frappe.get_doc(
		{
			"doctype": "Warehouse",
			"warehouse_name": name,
			"parent_warehouse": parent,
			"company": COMPANY,
			"is_group": is_group,
			"warehouse_type": WAREHOUSE_TYPE,
			"custom_parent_warehouse_abbr": name.split("-")[0],
		}
	).insert()


def make_bins():
	"""Bins with reserved qty from submitted Sales Orders, and one Bin with stock only."""
	warehouse = f"BLR-S-A1 - {ABBR}"
	make_customer(CUSTOMER)
	for item_code in [*RESERVED_ITEMS, UNRESERVED_ITEM]:
		if frappe.db.exists("Item", item_code):
			continue
		make_item(item_code)
		make_stock_entry(item_code=item_code, target=warehouse, qty=100, rate=10, company=COMPANY)
		if item_code in RESERVED_ITEMS:
			make_sales_order(item_code, warehouse)


def make_sales_order(item_code, warehouse):
	so = frappe.get_doc(
		{
			"doctype": "Sales Order",
			"company": COMPANY,
			"customer": CUSTOMER,
			"territory": "All Territories",
			"order_id": f"ZZ-SEED-{item_code}",
			"transaction_date": nowdate(),
			"delivery_date": add_days(nowdate(), 7),
			"set_warehouse": warehouse,
			"items": [{"item_code": item_code, "qty": 5, "rate": 20, "warehouse": warehouse}],
		}
	)
	so.insert()
	so.submit()

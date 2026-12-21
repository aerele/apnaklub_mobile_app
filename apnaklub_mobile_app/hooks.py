from . import __version__ as app_version

app_name = "apnaklub_mobile_app"
app_title = "Apnaklub Mobile App"
app_publisher = "Nirali Satapara"
app_description = "Apnaclub app"
app_email = "nirali@ascratech.com"
app_license = "MIT"
# the app extends ERPNext documents and reports, so it is installed after it
required_apps = ["frappe/erpnext"]


doctype_js = {
	"Pick List": "public/js/doctype_js/pick_list.js",
	"Sales Order": "public/js/doctype_js/sales_order.js",
	"Purchase Receipt": "public/js/doctype_js/purchase_receipt.js",
	"Purchase Order": "apnaklub_mobile_app/customizations/purchase_order/purchase_order.js",
	"Department": "apnaklub_mobile_app/customizations/department/department.js",
	"Purchase Invoice": "apnaklub_mobile_app/customizations/purchase_invoice/purchase_invoice.js",
	"Payment Entry": "apnaklub_mobile_app/customizations/payment_entry/payment_entry.js",
	"Delivery Note": "public/js/doctype_js/delivery_note.js",
}

after_install = "apnaklub_mobile_app.install.after_install"

doc_events = {
	"Purchase Order": {
		"validate": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.validate",
		"on_submit": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.on_submit",
		"on_update_after_submit": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.on_update_after_submit",
		"on_update": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.on_update",
		"on_cancel": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.on_cancel",
	},
	"Purchase Receipt": {
		"validate": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_receipt.validate",
		"on_update": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_receipt.on_update",
		"after_delete": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_receipt.after_delete",
		"on_submit": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_receipt.on_submit",
		"on_cancel": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_receipt.on_cancel",
	},
	"Pick List": {
		"validate": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list.validate",
		"before_save": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list.before_save",
		"on_cancel": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list.on_cancel",
		"on_trash": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list.on_trash",
		"on_submit": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list.on_submit",
		"before_submit": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list.before_submit",
		"before_cancel": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list.before_cancel",
	},
	"Delivery Note": {
		"before_save": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.delivery_note.before_save",
		"validate": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.delivery_note.validate",
		"on_cancel": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.delivery_note.on_cancel",
		"on_trash": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.delivery_note.on_trash",
		"on_submit": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.delivery_note.on_submit",
		"on_update": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.delivery_note.on_update",
		"on_update_after_submit": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.delivery_note.on_update_after_submit",
	},
	"Sales Invoice": {
		"validate": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.sales_invoice.validate",
	},
	"Buying Settings": {
		"validate": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.follow_selling_negative_rates",
	},
	"Selling Settings": {
		"on_update": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.sync_negative_rates_to_buying",
	},
	"Material Request": {
		"before_submit": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.validate_negative_rates",
		"before_cancel": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.validate_negative_rates",
	},
	"Subcontracting Receipt": {
		"before_submit": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.validate_negative_rates",
		"before_cancel": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.validate_negative_rates",
	},
	"Stock Entry": {
		"validate": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.stock_entry.validate",
	},
	"ToDo": {
		"after_insert": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.todo.after_insert",
	},
	"Warehouse": {
		"before_save": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.warehouse.before_save",
	},
	"Period Closing Voucher": {
		"on_submit": "apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher.on_period_closing_submit",
	},
	"Accounts Settings": {
		"validate": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.accounts_settings.accounts_settings.validate"
	},
}

override_whitelisted_methods = {
	"erpnext.stock.doctype.pick_list.pick_list.create_delivery_note": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list.create_delivery_note",
	"erpnext.stock.doctype.pick_list.pick_list.create_delivery": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.pick_list.create_delivery",
	"erpnext.buying.doctype.purchase_order.purchase_order.update_status": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.my_update_status",
	"erpnext.buying.doctype.purchase_order.purchase_order.close_or_unclose_purchase_orders": "apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.my_close_or_unclose_purchase_orders",
}
fixtures = [
	{"dt": "Client Script"},
	{"dt": "Server Script"},
]

scheduler_events = {
	"hourly": ["apnaklub_mobile_app.apnaklub_mobile_app.doc_events.purchase_order.auto_close_po"],
	"daily_long": [
		"apnaklub_mobile_app.apnaklub_mobile_app.doctype.receivable_closing_voucher.receivable_closing_voucher.create_monthly_closings"
	],
}

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/apnaklub_mobile_app/css/apnaklub_mobile_app.css"
# app_include_js = "/assets/apnaklub_mobile_app/js/apnaklub_mobile_app.js"

# include js, css files in header of web template
# web_include_css = "/assets/apnaklub_mobile_app/css/apnaklub_mobile_app.css"
# web_include_js = "/assets/apnaklub_mobile_app/js/apnaklub_mobile_app.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "apnaklub_mobile_app/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# "Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# "methods": "apnaklub_mobile_app.utils.jinja_methods",
# "filters": "apnaklub_mobile_app.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "apnaklub_mobile_app.install.before_install"
# after_install = "apnaklub_mobile_app.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "apnaklub_mobile_app.uninstall.before_uninstall"
# after_uninstall = "apnaklub_mobile_app.uninstall.after_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "apnaklub_mobile_app.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# "Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# "Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

# apnaklub's over-limit check runs inside core's own StatusUpdater.validate_qty, on every path core checks
extend_doctype_class = {
	"Sales Order": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.ApnaklubStatusUpdater",
	"Delivery Note": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.ApnaklubStatusUpdater",
	"Sales Invoice": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.ApnaklubStatusUpdater",
	"Purchase Order": [
		"apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.ApnaklubStatusUpdater",
		"apnaklub_mobile_app.apnaklub_mobile_app.customizations.purchase_order.purchase_order.ApnaklubPurchaseOrder",
	],
	"Purchase Receipt": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.ApnaklubStatusUpdater",
	"Purchase Invoice": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.ApnaklubStatusUpdater",
	"Material Request": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.ApnaklubStatusUpdater",
	"Pick List": "apnaklub_mobile_app.apnaklub_mobile_app.customizations.status_updater.status_updater.ApnaklubStatusUpdater",
}

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# "*": {
# "on_update": "method",
# "on_cancel": "method",
# "on_trash": "method"
# }
# }

# Scheduled Tasks
# ---------------

# scheduler_events = {
# "all": [
# "apnaklub_mobile_app.tasks.all"
# ],
# "daily": [
# "apnaklub_mobile_app.tasks.daily"
# ],
# "hourly": [
# "apnaklub_mobile_app.tasks.hourly"
# ],
# "weekly": [
# "apnaklub_mobile_app.tasks.weekly"
# ],
# "monthly": [
# "apnaklub_mobile_app.tasks.monthly"
# ],
# }

# Testing
# -------

before_tests = "apnaklub_mobile_app.tests.before_tests.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# "frappe.desk.doctype.event.event.get_events": "apnaklub_mobile_app.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# "Task": "apnaklub_mobile_app.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]


# User Data Protection
# --------------------

# user_data_fields = [
# {
# "doctype": "{doctype_1}",
# "filter_by": "{filter_by}",
# "redact_fields": ["{field_1}", "{field_2}"],
# "partial": 1,
# },
# {
# "doctype": "{doctype_2}",
# "filter_by": "{filter_by}",
# "partial": 1,
# },
# {
# "doctype": "{doctype_3}",
# "strict": False,
# },
# {
# "doctype": "{doctype_4}"
# }
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# "apnaklub_mobile_app.auth.validate"
# ]

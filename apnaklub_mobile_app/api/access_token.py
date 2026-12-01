import frappe
from frappe import _
from frappe.auth import LoginManager


@frappe.whitelist(allow_guest=True)
def get_access_api_token(usr, pwd):
	access_api_token = {}
	try:
		user = authenticate(usr, pwd)
	except frappe.AuthenticationError:
		access_api_token.update({"login_status": "Error", "message": _("Invalid login credentials")})
		return access_api_token
	except frappe.SecurityException as e:  # account locked after too many failed attempts
		frappe.clear_messages()
		access_api_token.update({"login_status": "Error", "message": str(e)})
		return access_api_token

	doc = frappe.get_doc("User", user)
	api_key = doc.api_key
	api_secret = doc.get_password("api_secret", raise_exception=False)
	if api_key and api_secret:
		api_token = "token " + api_key + ":" + api_secret
		access_api_token.update({"login_status": "Success", "access_token": api_token})

	return access_api_token


def authenticate(usr, pwd):
	"""Run Frappe's login checks and return the user's name.

	Covers what a bare password check skips: disabled users, account lockout after
	repeated failures, per-IP failure tracking, and login by email or username.
	LoginManager() is not instantiated because its constructor starts a browser
	session, which a token login does not need.
	"""
	login_manager = LoginManager.__new__(LoginManager)
	login_manager.authenticate(usr, pwd)
	return login_manager.user

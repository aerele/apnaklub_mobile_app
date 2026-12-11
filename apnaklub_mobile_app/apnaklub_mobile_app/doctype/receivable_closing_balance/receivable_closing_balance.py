# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""One voucher still open on the date of a Receivable Closing Voucher, with core's amounts for it."""

import frappe
from frappe.model.document import Document
from frappe.utils import now

BALANCE = "Receivable Closing Balance"
AMOUNT_FIELDS = [
	name + suffix for name in ("invoiced", "paid", "credit_note", "outstanding") for suffix in ("", "_in_account_currency")
]
COLUMNS = (
	"name",
	"creation",
	"modified",
	"owner",
	"modified_by",
	"receivable_closing_voucher",
	"closing_date",
	"company",
	"party_type",
	"party",
	"account",
	"account_currency",
	"voucher_type",
	"voucher_no",
	"posting_date",
	"cost_center",
	*AMOUNT_FIELDS,
)

# the columns each closing sets for itself when it copies rows from the one before
OWN_COLUMNS = ("name", "creation", "modified", "owner", "modified_by", "receivable_closing_voucher", "closing_date")


class ReceivableClosingBalance(Document):
	pass


def on_doctype_update():
	frappe.db.add_index(BALANCE, ["receivable_closing_voucher", "party"])
	frappe.db.add_unique(
		BALANCE,
		["receivable_closing_voucher", "party", "account", "voucher_type", "voucher_no"],
		constraint_name="unique_closing_voucher",
	)


def insert_balances(closing, rows):
	"""Write the open vouchers of a closing in bulk: a closing can hold hundreds of thousands."""
	timestamp = now()
	values = [
		(
			frappe.generate_hash(length=12),
			timestamp,
			timestamp,
			frappe.session.user,
			frappe.session.user,
			closing.name,
			closing.closing_date,
			closing.company,
			row.party_type,
			row.party,
			row.party_account,
			row.account_currency,
			row.voucher_type,
			row.voucher_no,
			row.posting_date,
			row.cost_center,
			*[row[field] for field in AMOUNT_FIELDS],
		)
		for row in rows
	]
	frappe.db.bulk_insert(BALANCE, COLUMNS, values, chunk_size=5000)
	return len(values)


def copy_balances(closing, previous_name, parties):
	"""Copy the previous closing's open vouchers of customers with no entry since it: they are the same on the new
	date. Read without locks and written in bulk, so batches copying at once do not block each other.
	"""
	if not parties:
		return 0
	balance = frappe.qb.DocType(BALANCE)
	copied = [column for column in COLUMNS if column not in OWN_COLUMNS]
	rows = (
		frappe.qb.from_(balance)
		.select(*copied)
		.where(balance.receivable_closing_voucher == previous_name)
		.where(balance.party.isin(parties))
		.run(as_dict=True)
	)
	timestamp, user = now(), frappe.session.user
	own = {
		"creation": timestamp,
		"modified": timestamp,
		"owner": user,
		"modified_by": user,
		"receivable_closing_voucher": closing.name,
		"closing_date": closing.closing_date,
	}
	values = [
		tuple(
			frappe.generate_hash(length=12) if column == "name" else own[column] if column in own else row[column]
			for column in COLUMNS
		)
		for row in rows
	]
	frappe.db.bulk_insert(BALANCE, COLUMNS, values, chunk_size=5000)
	return len(values)


def delete_balances(closing_name, parties=None):
	balance = frappe.qb.DocType(BALANCE)
	query = frappe.qb.from_(balance).delete().where(balance.receivable_closing_voucher == closing_name)
	if parties is not None:
		if not parties:
			return
		query = query.where(balance.party.isin(parties))
	query.run()

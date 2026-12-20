# Copyright (c) 2026, Gaertnerei Berger and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import cint, getdate


def set_posting_date_from_bill_date(doc, method=None):
	"""
	Book a draft Purchase Invoice on the supplier's invoice date (GitLab #88).

	DATEV takes the Belegdatum from the Posting Date and only accepts dates
	inside the exported period, and the Steuerberater wants the supplier's
	invoice date there. Runs before validate, so ERPNext checks fiscal year and
	due date against the new date. Off unless DATEV Settings turn it on.
	A date in a frozen or closed accounting period is left alone.
	"""
	if doc.docstatus != 0 or not doc.get("bill_date") or not doc.get("company"):
		return
	if not cint(frappe.db.get_value("DATEV Settings", doc.company, "posting_date_from_bill_date")):
		return

	bill_date = getdate(doc.bill_date)
	if doc.get("posting_date") and getdate(doc.posting_date) == bill_date:
		return

	if is_closed_for_purchase_invoices(doc.company, bill_date):
		frappe.msgprint(
			_(
				"Supplier Invoice Date {0} lies in a frozen or closed accounting period. The Posting Date stays {1}."
			).format(
				frappe.format_value(bill_date, {"fieldtype": "Date"}),
				frappe.format_value(doc.posting_date, {"fieldtype": "Date"}),
			),
			indicator="orange",
			alert=True,
		)
		return

	doc.set_posting_time = 1
	doc.posting_date = bill_date


def is_closed_for_purchase_invoices(company, posting_date):
	frozen_upto = frappe.db.get_single_value("Accounts Settings", "acc_frozen_upto")
	if frozen_upto and posting_date <= getdate(frozen_upto):
		return True

	accounting_period = frappe.qb.DocType("Accounting Period")
	closed_document = frappe.qb.DocType("Closed Document")
	return bool(
		frappe.qb.from_(accounting_period)
		.join(closed_document)
		.on(closed_document.parent == accounting_period.name)
		.select(accounting_period.name)
		.where(accounting_period.company == company)
		.where(accounting_period.start_date <= posting_date)
		.where(accounting_period.end_date >= posting_date)
		.where(closed_document.document_type == "Purchase Invoice")
		.where(closed_document.closed == 1)
		.limit(1)
		.run()
	)

# Copyright (c) 2026, Gaertnerei Berger and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, format_datetime, now_datetime
from frappe.utils.synchronization import filelock

from gaertnerei_berger.gaertnerei_berger.doctype.gaertnerei_berger_settings import journal_entry_backfill

SETTINGS_DOCTYPE = "Gaertnerei Berger Settings"

# (label, target table, target field, source table, link field on target, source field)
SALES_INVOICE_DATEV_BACKFILLS = (
	(
		"Sales Invoice: Account No",
		"Sales Invoice",
		"custom_datev_account_no",
		"Account",
		"debit_to",
		"account_number",
	),
	(
		"Sales Invoice Item: Account No",
		"Sales Invoice Item",
		"custom_datev_account_no",
		"Account",
		"income_account",
		"account_number",
	),
	(
		"Sales Invoice Item: BU-Schlüssel",
		"Sales Invoice Item",
		"custom_bu_schlussel",
		"Item Tax Template",
		"item_tax_template",
		"custom_bu_schlussel",
	),
)


# Purchase Invoices: same fills, from Credit To and Expense Account (GitLab #84).
PURCHASE_INVOICE_DATEV_BACKFILLS = (
	(
		"Purchase Invoice: Account No",
		"Purchase Invoice",
		"custom_datev_account_no",
		"Account",
		"credit_to",
		"account_number",
	),
	(
		"Purchase Invoice Item: Account No",
		"Purchase Invoice Item",
		"custom_datev_account_no",
		"Account",
		"expense_account",
		"account_number",
	),
	(
		"Purchase Invoice Item: BU-Schlüssel",
		"Purchase Invoice Item",
		"custom_bu_schlussel",
		"Item Tax Template",
		"item_tax_template",
		"custom_bu_schlussel",
	),
)
PI_ITEM_TAX_TEMPLATE_LABEL = "Purchase Invoice Item: Item Tax Template"


class GaertnereiBergerSettings(Document):
	pass


@frappe.whitelist()
def run_sales_invoice_datev_backfill():
	"""Fill empty DATEV fields on all Sales Invoices, once per site (GitLab #96).

	Only System Managers (write permission on the settings) may run it. Returns
	`{label: rows_filled}` for each backfill in `SALES_INVOICE_DATEV_BACKFILLS`.

	A second call is refused. To allow a rerun on purpose, a System Manager can set
	`si_datev_backfill_done` back to 0 (e.g. with `frappe.client.set_value`).
	"""
	frappe.has_permission(SETTINGS_DOCTYPE, "write", throw=True)
	_check_columns_exist(SALES_INVOICE_DATEV_BACKFILLS)

	def fill():
		return {
			label: _fill_empty_from_source(table, target_field, source_table, link_field, source_field)
			for label, table, target_field, source_table, link_field, source_field in SALES_INVOICE_DATEV_BACKFILLS
		}

	return _run_once("si_datev_backfill", fill)


@frappe.whitelist()
def run_purchase_invoice_datev_backfill():
	"""Fill empty DATEV fields on all Purchase Invoices, once per site (GitLab #84).

	First sets the Item Tax Template chosen in `pi_item_tax_template` on submitted and
	cancelled Purchase Invoice items that have none, then fills Account No and BU-Schlüssel
	like the Sales Invoice backfill, so those items get their BU-Schlüssel too.

	Only System Managers may run it. A second call is refused; to allow a rerun, set
	`pi_datev_backfill_done` back to 0.
	"""
	frappe.has_permission(SETTINGS_DOCTYPE, "write", throw=True)
	_check_columns_exist(PURCHASE_INVOICE_DATEV_BACKFILLS)

	template = frappe.db.get_single_value(SETTINGS_DOCTYPE, "pi_item_tax_template", cache=False)
	if not template:
		frappe.throw(
			_(
				"Select the Item Tax Template for Purchase Invoice items without one, and save, before running."
			)
		)

	def fill():
		results = {PI_ITEM_TAX_TEMPLATE_LABEL: _set_missing_pi_item_tax_template(template)}
		results.update(
			{
				label: _fill_empty_from_source(table, target_field, source_table, link_field, source_field)
				for label, table, target_field, source_table, link_field, source_field in PURCHASE_INVOICE_DATEV_BACKFILLS
			}
		)
		return results

	return _run_once("pi_datev_backfill", fill)


@frappe.whitelist()
def load_journal_entry_datev_backfill():
	"""Collect what the Journal Entry backfill would leave blank into the settings' tables (GitLab #118).

	Can be repeated until the run; values the user entered in the tables are kept.
	"""
	frappe.has_permission(SETTINGS_DOCTYPE, "write", throw=True)
	_check_journal_entry_columns_exist()
	settings = frappe.get_doc(SETTINGS_DOCTYPE)
	if cint(settings.je_datev_backfill_done):
		frappe.throw(_("The Journal Entry DATEV backfill has already been executed."))

	journal_entry_backfill.load_journal_entry_datev_backfill(settings)
	settings.je_datev_backfill_loaded_on = now_datetime()
	settings.save()
	return {
		"combinations": len(settings.je_bu_combinations),
		"header_blanks": len(settings.je_header_blanks),
	}


@frappe.whitelist()
def run_journal_entry_datev_backfill():
	"""Fill empty DATEV fields on all Journal Entries, once per site (GitLab #118).

	Uses the tables filled by `load_journal_entry_datev_backfill` and edited by the user. Only
	DATEV fields are written; see `journal_entry_backfill`. Only System Managers may run it. A
	second call is refused; to allow a rerun, set `je_datev_backfill_done` back to 0.
	"""
	frappe.has_permission(SETTINGS_DOCTYPE, "write", throw=True)
	_check_journal_entry_columns_exist()
	# Read from the document: get_single_value casts an empty Datetime to "now".
	if not frappe.get_doc(SETTINGS_DOCTYPE).je_datev_backfill_loaded_on:
		frappe.throw(_("Load the account combinations and review them before running."))

	def fill():
		settings = frappe.get_doc(SETTINGS_DOCTYPE)
		return journal_entry_backfill.fill_journal_entry_datev_fields(settings, _fill_empty_from_source)

	return _run_once("je_datev_backfill", fill)


def _check_journal_entry_columns_exist():
	missing = [
		f"{doctype}.{fieldname}"
		for doctype, fieldname in journal_entry_backfill.REQUIRED_COLUMNS
		if not frappe.db.has_column(doctype, fieldname)
	]
	if missing:
		frappe.throw(
			_("Cannot run the DATEV backfill. Missing columns: {0}. Run bench migrate first.").format(
				", ".join(missing)
			)
		)


def _run_once(prefix, fill):
	"""Run `fill()` under a file lock unless `<prefix>_done` is set, then record the run.

	`fill` returns `{label: rows_filled}`; that dict is stored in `<prefix>_result` and returned.
	"""
	with filelock(f"gaertnerei_berger_{prefix}"):
		state = _get_backfill_state_for_update(prefix)
		if cint(state.get(f"{prefix}_done")):
			frappe.throw(
				_("This one-time operation has already been executed on {0} by {1}.").format(
					format_datetime(state.get(f"{prefix}_on")), state.get(f"{prefix}_by")
				)
			)

		results = fill()

		frappe.db.set_single_value(
			SETTINGS_DOCTYPE,
			{
				f"{prefix}_done": 1,
				f"{prefix}_on": now_datetime(),
				f"{prefix}_by": frappe.session.user,
				f"{prefix}_result": "\n".join(f"{_(label)}: {count}" for label, count in results.items()),
			},
		)
		# Commit while the lock is still held. Frappe would only commit after the request
		# returns, and a second request waiting on the lock could then still read "not done".
		frappe.db.commit()

	return results


def _check_columns_exist(backfills):
	"""Refuse to run, before writing anything, if a target or source column is missing.

	Otherwise that backfill would be skipped and still be recorded as done.
	"""
	missing = [
		f"{doctype}.{fieldname}"
		for _label, table, target_field, source_table, link_field, source_field in backfills
		for doctype, fieldname in (
			(table, target_field),
			(table, link_field),
			(source_table, source_field),
		)
		if not frappe.db.has_column(doctype, fieldname)
	]
	if missing:
		frappe.throw(
			_("Cannot run the DATEV backfill. Missing columns: {0}. Run bench migrate first.").format(
				", ".join(missing)
			)
		)


def _get_backfill_state_for_update(prefix):
	"""Read the backfill state with a locking read, so it reflects the latest committed values.

	A plain read could return an older snapshot (InnoDB REPEATABLE READ) and miss a run that
	another request has just committed.
	"""
	rows = frappe.db.sql(
		"""
		SELECT field, value FROM `tabSingles`
		WHERE doctype = %s AND field IN (%s, %s, %s)
		FOR UPDATE
		""",
		(SETTINGS_DOCTYPE, f"{prefix}_done", f"{prefix}_on", f"{prefix}_by"),
	)
	return dict(rows)


def _fill_empty_from_source(table, target_field, source_table, link_field, source_field):
	"""Copy source_field into empty target_field via raw SQL, so no controller runs and `modified` stays.

	All identifiers come from the `SALES_INVOICE_DATEV_BACKFILLS` constant, never from the caller,
	so formatting them into the SQL is safe. The count is taken just before the UPDATE; an invoice
	saved in between could make it differ by a row, which only affects the reported number.
	"""
	join = f"`tab{table}` tgt JOIN `tab{source_table}` src ON src.name = tgt.`{link_field}`"
	where = f"IFNULL(tgt.`{target_field}`, '') = '' AND IFNULL(src.`{source_field}`, '') != ''"

	count = frappe.db.sql(f"SELECT COUNT(*) FROM {join} WHERE {where}")[0][0]
	if count:
		frappe.db.sql(f"UPDATE {join} SET tgt.`{target_field}` = src.`{source_field}` WHERE {where}")
	return count


def _set_missing_pi_item_tax_template(template):
	"""Set `template` on Purchase Invoice items without an Item Tax Template, via raw SQL.

	Only submitted and cancelled invoices: on a draft, the next save would recalculate taxes
	from the new template. Only invoices of the template's company. `item_tax_rate` and all
	amounts stay as they are; `modified` is not touched.
	"""
	join = "`tabPurchase Invoice Item` pii JOIN `tabPurchase Invoice` pi ON pi.name = pii.parent"
	where = (
		"IFNULL(pii.item_tax_template, '') = '' AND pi.docstatus IN (1, 2) "
		"AND pi.company = (SELECT company FROM `tabItem Tax Template` WHERE name = %(template)s)"
	)
	values = {"template": template}

	count = frappe.db.sql(f"SELECT COUNT(*) FROM {join} WHERE {where}", values)[0][0]
	if count:
		frappe.db.sql(f"UPDATE {join} SET pii.item_tax_template = %(template)s WHERE {where}", values)
	return count

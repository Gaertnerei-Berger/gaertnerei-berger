# Copyright (c) 2026, Gaertnerei Berger and contributors
# For license information, please see license.txt

"""One-time DATEV backfill for Journal Entries (GitLab #118).

Old Journal Entries never ran `gb_datev.journal_entry.validate_datev_fields`, so their DATEV
fields are blank. This module fills them in two stages:

1. `load_*`: collect what is missing into two tables on Gaertnerei Berger Settings, so the
   user can review and fill them: a BU-Schlüssel per account combination, and an Account No
   per party whose entries would stay blank.
2. `fill_journal_entry_datev_fields`: write the values, once (see `_run_once` in the settings).

Only DATEV fields are written: `custom_datev_account_no` and `custom_datev_against_account_no`
on the header, `custom_datev_account_no` and `custom_bu_schlussel` on the rows. Accounts,
amounts, rows, Item Tax Templates and `modified` never change, and `sync_datev_tax_lines`
never runs, because it adds tax rows and changes the party row's amount.
"""

from collections import defaultdict

import frappe

from gaertnerei_berger.gb_datev.journal_entry import (
	get_journal_entry_header_party_row,
	sync_journal_entry_header_datev_account_no,
)
from gaertnerei_berger.gb_datev.report.datev.datev import (
	get_item_tax_template_accounts,
	get_item_tax_template_bu_schluessel_by_account,
)

HEADER_FALLBACK_PARTY_ACCOUNT = "Use the party account's number"
HEADER_FALLBACK_MANUAL = "Leave for manual entry"

# Submitted and cancelled entries; drafts run `validate` on their next save anyway.
BOOKED = "je.docstatus IN (1, 2)"

ROW_ACCOUNT_NO_LABEL = "Journal Entry Account: Account No"
ROW_TEMPLATE_BU_LABEL = "Journal Entry Account: BU-Schlüssel (from Item Tax Template)"
ROW_COMBINATION_BU_LABEL = "Journal Entry Account: BU-Schlüssel (per account combination)"
HEADER_ACCOUNT_NO_LABEL = "Journal Entry: Account No"
HEADER_MANUAL_ACCOUNT_NO_LABEL = "Journal Entry: Account No (entered by hand)"

# Columns the backfill reads or writes; checked before anything is written.
REQUIRED_COLUMNS = (
	("Journal Entry", "custom_datev_account_no"),
	("Journal Entry", "custom_datev_against_account_no"),
	("Journal Entry Account", "custom_datev_account_no"),
	("Journal Entry Account", "custom_bu_schlussel"),
	("Journal Entry Account", "custom_item_tax_template"),
	("Journal Entry Account", "custom_datev_auto_tax"),
	("Item Tax Template", "custom_bu_schlussel"),
)


def load_journal_entry_datev_backfill(settings):
	"""Fill the settings' two tables from the data; values the user already entered are kept."""
	fallback = settings.je_header_fallback or HEADER_FALLBACK_PARTY_ACCOUNT

	entered_bu = {
		(row.business_account, row.tax_accounts or ""): row
		for row in settings.get("je_bu_combinations") or []
	}
	bu_by_tax_account = get_item_tax_template_bu_schluessel_by_account()
	settings.set("je_bu_combinations", [])
	for (business_account, tax_accounts), combination in sorted(_collect_bu_combinations().items()):
		entered = entered_bu.get((business_account, tax_accounts))
		settings.append(
			"je_bu_combinations",
			{
				"business_account": business_account,
				"tax_accounts": tax_accounts,
				"entries": len(combination["entries"]),
				"item_tax_template": entered.item_tax_template if entered else None,
				"bu_schlussel": entered.bu_schlussel
				if entered
				else _guess_bu(tax_accounts, bu_by_tax_account),
			},
		)

	entered_account_no = {
		(row.party_type or "", row.party or ""): row.account_no
		for row in settings.get("je_header_blanks") or []
	}
	_header_values, blanks = _collect_header_values(fallback)
	settings.set("je_header_blanks", [])
	for (party_type, party), entries in sorted(blanks.items()):
		settings.append(
			"je_header_blanks",
			{
				"party_type": party_type or None,
				"party": party or None,
				"entries": len(entries),
				"account_no": entered_account_no.get((party_type, party)) if party else None,
			},
		)


def fill_journal_entry_datev_fields(settings, fill_empty_from_source):
	"""Write the DATEV fields of old Journal Entries. Returns `{label: rows_filled}`."""
	results = {
		ROW_ACCOUNT_NO_LABEL: fill_empty_from_source(
			"Journal Entry Account", "custom_datev_account_no", "Account", "account", "account_number"
		),
		ROW_TEMPLATE_BU_LABEL: _fill_bu_from_row_template(),
		ROW_COMBINATION_BU_LABEL: _fill_bu_per_combination(settings.get("je_bu_combinations") or []),
	}

	fallback = settings.je_header_fallback or HEADER_FALLBACK_PARTY_ACCOUNT
	header_values, blanks = _collect_header_values(fallback)
	manual = {
		(row.party_type or "", row.party or ""): row.account_no
		for row in settings.get("je_header_blanks") or []
		if row.party and row.account_no
	}
	for key, entries in blanks.items():
		if manual.get(key):
			for name in entries:
				header_values[name] = (manual[key], "", True)

	results[HEADER_ACCOUNT_NO_LABEL] = 0
	results[HEADER_MANUAL_ACCOUNT_NO_LABEL] = 0
	for name, (account_no, against_account_no, entered_by_hand) in header_values.items():
		values = {"custom_datev_account_no": account_no}
		if against_account_no:
			values["custom_datev_against_account_no"] = against_account_no
		frappe.db.set_value("Journal Entry", name, values, update_modified=False)
		label = HEADER_MANUAL_ACCOUNT_NO_LABEL if entered_by_hand else HEADER_ACCOUNT_NO_LABEL
		results[label] += 1

	return results


def _business_rows_without_bu():
	"""Income/expense rows of booked entries with neither a BU-Schlüssel nor an Item Tax Template."""
	return frappe.db.sql(
		f"""
		SELECT jea.name, jea.parent, jea.account
		FROM `tabJournal Entry Account` jea
		JOIN `tabJournal Entry` je ON je.name = jea.parent
		JOIN `tabAccount` acc ON acc.name = jea.account
		WHERE {BOOKED}
			AND acc.root_type IN ('Income', 'Expense')
			AND IFNULL(acc.account_type, '') != 'Tax'
			AND IFNULL(jea.custom_bu_schlussel, '') = ''
			AND IFNULL(jea.custom_item_tax_template, '') = ''
			AND IFNULL(jea.custom_datev_auto_tax, 0) = 0
		""",
		as_dict=True,
	)


def _tax_accounts_by_entry():
	"""`{journal_entry: "tax account, tax account"}`, with the same tax-row rule as the export."""
	template_accounts = set(get_item_tax_template_accounts())
	rows = frappe.db.sql(
		f"""
		SELECT jea.parent, jea.account, IFNULL(jea.custom_datev_auto_tax, 0) AS auto_tax,
			IFNULL(acc.account_type, '') AS account_type
		FROM `tabJournal Entry Account` jea
		JOIN `tabJournal Entry` je ON je.name = jea.parent
		JOIN `tabAccount` acc ON acc.name = jea.account
		WHERE {BOOKED}
		""",
		as_dict=True,
	)
	tax_accounts = defaultdict(set)
	for row in rows:
		if row.auto_tax or row.account_type == "Tax" or row.account in template_accounts:
			tax_accounts[row.parent].add(row.account)
	return {entry: ", ".join(sorted(accounts)) for entry, accounts in tax_accounts.items()}


def _collect_bu_combinations():
	"""`{(business account, tax accounts): {"entries": set, "rows": list}}` for rows without BU."""
	tax_accounts = _tax_accounts_by_entry()
	combinations = defaultdict(lambda: {"entries": set(), "rows": []})
	for row in _business_rows_without_bu():
		combination = combinations[(row.account, tax_accounts.get(row.parent, ""))]
		combination["entries"].add(row.parent)
		combination["rows"].append(row.name)
	return combinations


def _guess_bu(tax_accounts, bu_by_tax_account):
	"""The export's legacy BU for these tax accounts, only when all of them agree on one value."""
	if not tax_accounts:
		return None
	candidates = set()
	for account in tax_accounts.split(", "):
		candidates |= bu_by_tax_account.get(account) or set()
	return next(iter(candidates)) if len(candidates) == 1 else None


def _fill_bu_from_row_template():
	"""BU from the row's own Item Tax Template, on business rows only.

	Tax rows (also auto tax rows, which keep their template) and Receivable/Payable rows never
	carry a BU (`journal_entry.clear_datev_fields_on_tax_rows`).
	"""
	where = f"""
		{BOOKED}
		AND IFNULL(jea.custom_bu_schlussel, '') = ''
		AND IFNULL(jea.custom_datev_auto_tax, 0) = 0
		AND IFNULL(acc.account_type, '') NOT IN ('Tax', 'Receivable', 'Payable')
		AND IFNULL(itt.custom_bu_schlussel, '') != ''
	"""
	join = """
		`tabJournal Entry Account` jea
		JOIN `tabJournal Entry` je ON je.name = jea.parent
		JOIN `tabAccount` acc ON acc.name = jea.account
		JOIN `tabItem Tax Template` itt ON itt.name = jea.custom_item_tax_template
	"""
	count = frappe.db.sql(f"SELECT COUNT(*) FROM {join} WHERE {where}")[0][0]
	if count:
		frappe.db.sql(f"UPDATE {join} SET jea.custom_bu_schlussel = itt.custom_bu_schlussel WHERE {where}")
	return count


def _fill_bu_per_combination(combination_rows):
	"""Write the BU the user set per account combination on matching rows that still have none."""
	bu_by_combination = {
		(row.business_account, row.tax_accounts or ""): row.bu_schlussel
		for row in combination_rows
		if row.bu_schlussel
	}
	if not bu_by_combination:
		return 0

	count = 0
	for key, combination in _collect_bu_combinations().items():
		bu = bu_by_combination.get(key)
		if not bu:
			continue
		# Row names come from the query above; the IN list is passed as a parameter.
		frappe.db.sql(
			"""
			UPDATE `tabJournal Entry Account` SET custom_bu_schlussel = %(bu)s
			WHERE name IN %(rows)s AND IFNULL(custom_bu_schlussel, '') = ''
			""",
			{"bu": bu, "rows": tuple(combination["rows"])},
		)
		count += len(combination["rows"])
	return count


def _collect_header_values(fallback):
	"""Header Account No for booked entries that have none.

	Returns `({entry: (account_no, against_account_no, False)}, {(party_type, party): [entry]})`:
	the values `validate` would set today, and the entries that stay blank, by party (empty key
	for entries without a single Customer or Supplier row).
	"""
	values = {}
	blanks = defaultdict(list)
	names = frappe.db.sql_list(
		f"""
		SELECT je.name FROM `tabJournal Entry` je
		WHERE {BOOKED} AND IFNULL(je.custom_datev_account_no, '') = ''
		ORDER BY je.name
		"""
	)
	for name in names:
		# Computed on the loaded document in memory; the document is never saved.
		doc = frappe.get_doc("Journal Entry", name)
		sync_journal_entry_header_datev_account_no(
			doc, party_account_fallback=fallback == HEADER_FALLBACK_PARTY_ACCOUNT
		)
		if doc.custom_datev_account_no:
			values[name] = (doc.custom_datev_account_no, doc.custom_datev_against_account_no or "", False)
			continue

		party_row = get_journal_entry_header_party_row(doc)
		key = (party_row.party_type, party_row.party) if party_row else ("", "")
		blanks[key].append(name)
	return values, blanks

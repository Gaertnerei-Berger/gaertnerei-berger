# Copyright (c) 2026, Gaertnerei Berger and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from gaertnerei_berger.gaertnerei_berger.doctype.gaertnerei_berger_settings.gaertnerei_berger_settings import (
	SETTINGS_DOCTYPE,
	load_journal_entry_datev_backfill,
	run_journal_entry_datev_backfill,
	run_purchase_invoice_datev_backfill,
	run_sales_invoice_datev_backfill,
)

BACKFILL_MODULE = (
	"gaertnerei_berger.gaertnerei_berger.doctype.gaertnerei_berger_settings.gaertnerei_berger_settings"
)
OLD_MODIFIED = "2020-01-01 10:00:00.000000"


class TestGaertnereiBergerSettings(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		# The backfill commits on purpose; keep it from committing test data to the site.
		commit_patcher = patch.object(frappe.db, "commit")
		self.commit = commit_patcher.start()
		self.addCleanup(commit_patcher.stop)
		frappe.db.set_single_value(SETTINGS_DOCTYPE, "si_datev_backfill_done", 0)

		_insert("Account", name="_Test GB Debtors", account_number="10000")
		_insert("Account", name="_Test GB Revenue", account_number="8400")
		_insert("Item Tax Template", name="_Test GB 19", custom_bu_schlussel="9")

		# Blank DATEV fields: must be filled.
		_insert("Sales Invoice", name="_Test GB SI Blank", debit_to="_Test GB Debtors", docstatus=1)
		_insert_item("_Test GB SI Blank", "_Test GB SII Blank")
		# Already filled: must be kept.
		_insert(
			"Sales Invoice",
			name="_Test GB SI Filled",
			debit_to="_Test GB Debtors",
			custom_datev_account_no="12345",
			docstatus=1,
		)
		_insert_item(
			"_Test GB SI Filled",
			"_Test GB SII Filled",
			custom_datev_account_no="4000",
			custom_bu_schlussel="3",
		)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_fills_empty_fields_from_sources(self):
		run_sales_invoice_datev_backfill()

		self.assertEqual(
			frappe.db.get_value("Sales Invoice", "_Test GB SI Blank", "custom_datev_account_no"), "10000"
		)
		self.assertEqual(
			frappe.db.get_value(
				"Sales Invoice Item", "_Test GB SII Blank", ["custom_datev_account_no", "custom_bu_schlussel"]
			),
			("8400", "9"),
		)

	def test_keeps_existing_values(self):
		run_sales_invoice_datev_backfill()

		self.assertEqual(
			frappe.db.get_value("Sales Invoice", "_Test GB SI Filled", "custom_datev_account_no"), "12345"
		)
		self.assertEqual(
			frappe.db.get_value(
				"Sales Invoice Item",
				"_Test GB SII Filled",
				["custom_datev_account_no", "custom_bu_schlussel"],
			),
			("4000", "3"),
		)

	def test_does_not_touch_modified(self):
		run_sales_invoice_datev_backfill()

		for doctype, name in (
			("Sales Invoice", "_Test GB SI Blank"),
			("Sales Invoice Item", "_Test GB SII Blank"),
		):
			self.assertEqual(str(frappe.db.get_value(doctype, name, "modified")), "2020-01-01 10:00:00")

	def test_records_execution_and_runs_only_once(self):
		run_sales_invoice_datev_backfill()

		self.assertTrue(frappe.db.get_single_value(SETTINGS_DOCTYPE, "si_datev_backfill_done", cache=False))
		self.assertEqual(
			frappe.db.get_single_value(SETTINGS_DOCTYPE, "si_datev_backfill_by", cache=False), "Administrator"
		)
		self.assertRaises(frappe.ValidationError, run_sales_invoice_datev_backfill)

	def test_commits_before_releasing_the_lock(self):
		lock_held = []
		self.commit.side_effect = lambda: lock_held.append(self.lock_is_held)
		self.lock_is_held = False

		class FakeLock:
			def __enter__(lock):
				self.lock_is_held = True

			def __exit__(lock, *exc):
				self.lock_is_held = False

		with patch(f"{BACKFILL_MODULE}.filelock", return_value=FakeLock()):
			run_sales_invoice_datev_backfill()

		self.assertEqual(lock_held, [True])

	def test_missing_column_refuses_to_run_and_records_nothing(self):
		original_has_column = frappe.db.has_column

		def has_column(doctype, fieldname):
			if (doctype, fieldname) == ("Item Tax Template", "custom_bu_schlussel"):
				return False
			return original_has_column(doctype, fieldname)

		with patch.object(frappe.db, "has_column", side_effect=has_column):
			self.assertRaises(frappe.ValidationError, run_sales_invoice_datev_backfill)

		self.assertFalse(frappe.db.get_single_value(SETTINGS_DOCTYPE, "si_datev_backfill_done", cache=False))
		self.assertFalse(frappe.db.get_value("Sales Invoice", "_Test GB SI Blank", "custom_datev_account_no"))

	def test_requires_system_manager(self):
		frappe.set_user("Guest")
		self.assertRaises(frappe.PermissionError, run_sales_invoice_datev_backfill)


class TestPurchaseInvoiceDatevBackfill(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		commit_patcher = patch.object(frappe.db, "commit")
		commit_patcher.start()
		self.addCleanup(commit_patcher.stop)

		_insert(
			"Company", name="_Test GB Co", company_name="_Test GB Co", abbr="_TGBC", default_currency="EUR"
		)
		_insert("Account", name="_Test GB Creditors", account_number="70000")
		_insert("Account", name="_Test GB Expense", account_number="5400")
		_insert("Item Tax Template", name="_Test GB igE", company="_Test GB Co", custom_bu_schlussel="94")
		_insert("Item Tax Template", name="_Test GB VSt 19", company="_Test GB Co", custom_bu_schlussel="9")
		frappe.db.set_single_value(
			SETTINGS_DOCTYPE, {"pi_datev_backfill_done": 0, "pi_item_tax_template": "_Test GB igE"}
		)

		for name, docstatus in (("_Test GB PI Submitted", 1), ("_Test GB PI Draft", 0)):
			_insert(
				"Purchase Invoice",
				name=name,
				company="_Test GB Co",
				credit_to="_Test GB Creditors",
				docstatus=docstatus,
			)
		# No template on a submitted invoice: gets the igE template and its BU-Schlüssel.
		_insert_pi_item("_Test GB PI Submitted", "_Test GB PII No Template")
		# Has a template: keeps it.
		_insert_pi_item("_Test GB PI Submitted", "_Test GB PII 19", item_tax_template="_Test GB VSt 19")
		# Draft: the next save would recalculate taxes, so no template is set.
		_insert_pi_item("_Test GB PI Draft", "_Test GB PII Draft")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_sets_template_and_fills_datev_fields(self):
		results = run_purchase_invoice_datev_backfill()

		self.assertEqual(
			frappe.db.get_value("Purchase Invoice", "_Test GB PI Submitted", "custom_datev_account_no"),
			"70000",
		)
		fields = ["item_tax_template", "custom_datev_account_no", "custom_bu_schlussel", "modified"]
		self.assertEqual(
			_row("Purchase Invoice Item", "_Test GB PII No Template", fields),
			("_Test GB igE", "5400", "94", "2020-01-01 10:00:00"),
		)
		self.assertEqual(
			_row("Purchase Invoice Item", "_Test GB PII 19", fields),
			("_Test GB VSt 19", "5400", "9", "2020-01-01 10:00:00"),
		)
		self.assertEqual(
			_row("Purchase Invoice Item", "_Test GB PII Draft", fields),
			(None, "5400", None, "2020-01-01 10:00:00"),
		)
		self.assertEqual(results["Purchase Invoice Item: Item Tax Template"], 1)

		self.assertTrue(frappe.db.get_single_value(SETTINGS_DOCTYPE, "pi_datev_backfill_done", cache=False))
		self.assertRaises(frappe.ValidationError, run_purchase_invoice_datev_backfill)

	def test_refuses_without_template(self):
		frappe.db.set_single_value(SETTINGS_DOCTYPE, "pi_item_tax_template", None)
		self.assertRaises(frappe.ValidationError, run_purchase_invoice_datev_backfill)
		self.assertFalse(frappe.db.get_single_value(SETTINGS_DOCTYPE, "pi_datev_backfill_done", cache=False))


class TestJournalEntryDatevBackfill(FrappeTestCase):
	"""GitLab #118: DATEV fields on old Journal Entries, without touching accounts or amounts."""

	def setUp(self):
		frappe.set_user("Administrator")
		commit_patcher = patch.object(frappe.db, "commit")
		commit_patcher.start()
		self.addCleanup(commit_patcher.stop)

		settings = frappe.get_doc(SETTINGS_DOCTYPE)
		settings.update(
			{
				"je_datev_backfill_done": 0,
				"je_datev_backfill_loaded_on": None,
				"je_header_fallback": "Leave for manual entry",
				"je_bu_combinations": [],
				"je_header_blanks": [],
			}
		)
		settings.save()

		_insert(
			"Company",
			name="_Test GB JE Co",
			company_name="_Test GB JE Co",
			abbr="_TGJE",
			default_currency="EUR",
		)
		for name, number, root_type, account_type in (
			("_Test GB JE Revenue", "4400", "Income", "Income Account"),
			("_Test GB JE VAT", "3806", "Liability", "Tax"),
			("_Test GB JE Debtors", "1200", "Asset", "Receivable"),
			("_Test GB JE Bank", "1800", "Asset", "Bank"),
			("_Test GB JE Cash", "1600", "Asset", "Cash"),
		):
			_insert(
				"Account", name=name, account_number=number, root_type=root_type, account_type=account_type
			)
		_insert("Item Tax Template", name="_Test GB JE 19", company="_Test GB JE Co", custom_bu_schlussel="3")
		_insert(
			"Item Tax Template Detail",
			name="_Test GB JE 19 Detail",
			parent="_Test GB JE 19",
			parenttype="Item Tax Template",
			parentfield="taxes",
			tax_type="_Test GB JE VAT",
			tax_rate=19,
		)
		_insert("Customer", name="_Test GB JE Numbered", customer_name="_Test GB JE Numbered")
		_insert(
			"Party Account",
			name="_Test GB JE Numbered Account",
			parent="_Test GB JE Numbered",
			parenttype="Customer",
			parentfield="accounts",
			company="_Test GB JE Co",
			debtor_creditor_number="10123",
		)
		_insert("Customer", name="_Test GB JE Unnumbered", customer_name="_Test GB JE Unnumbered")

		# Sales entries: customer, revenue, VAT; old rows without any DATEV field.
		_insert_je(
			"_Test GB JE Sale 1",
			[
				_party("_Test GB JE Numbered"),
				_credit("_Test GB JE Revenue", 100),
				_credit("_Test GB JE VAT", 19),
			],
		)
		_insert_je(
			"_Test GB JE Sale 2",
			[
				_party("_Test GB JE Unnumbered"),
				_credit("_Test GB JE Revenue", 100),
				_credit("_Test GB JE VAT", 19),
			],
		)
		# Revenue row with its own template: BU comes from the template, not the table.
		_insert_je(
			"_Test GB JE Sale 3",
			[
				_party("_Test GB JE Numbered"),
				_credit("_Test GB JE Revenue", 100, custom_item_tax_template="_Test GB JE 19"),
				_credit("_Test GB JE VAT", 19),
			],
		)
		# Bank an Kasse transfer.
		_insert_je("_Test GB JE Transfer", [_debit("_Test GB JE Bank", 50), _credit("_Test GB JE Cash", 50)])
		# Draft: header stays empty.
		_insert_je(
			"_Test GB JE Draft",
			[
				_party("_Test GB JE Numbered"),
				_credit("_Test GB JE Revenue", 100),
				_credit("_Test GB JE VAT", 19),
			],
			docstatus=0,
		)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _blank(self, settings):
		return next(row for row in settings.je_header_blanks if row.party == "_Test GB JE Unnumbered")

	def _combination(self, settings):
		return next(
			row for row in settings.je_bu_combinations if row.business_account == "_Test GB JE Revenue"
		)

	def test_load_lists_combinations_and_parties_without_number(self):
		load_journal_entry_datev_backfill()
		settings = frappe.get_doc(SETTINGS_DOCTYPE)

		combination = self._combination(settings)
		self.assertEqual(combination.tax_accounts, "_Test GB JE VAT")
		self.assertEqual(combination.entries, 2)  # Sale 3 has a template, the draft is not booked
		self.assertEqual(combination.bu_schlussel, "3")  # the export's guess from the VAT account

		# The site may hold other old entries; only the test parties are checked.
		blanks = {
			(row.party_type, row.party): row.entries
			for row in settings.je_header_blanks
			if (row.party or "").startswith("_Test GB JE")
		}
		self.assertEqual(blanks, {("Customer", "_Test GB JE Unnumbered"): 1})

	def test_reload_keeps_entered_values(self):
		load_journal_entry_datev_backfill()
		settings = frappe.get_doc(SETTINGS_DOCTYPE)
		self._combination(settings).bu_schlussel = "9"
		self._blank(settings).account_no = "10999"
		settings.save()

		load_journal_entry_datev_backfill()
		settings = frappe.get_doc(SETTINGS_DOCTYPE)
		self.assertEqual(self._combination(settings).bu_schlussel, "9")
		self.assertEqual(self._blank(settings).account_no, "10999")

	def test_run_fills_only_datev_fields(self):
		before = _je_rows()
		load_journal_entry_datev_backfill()
		settings = frappe.get_doc(SETTINGS_DOCTYPE)
		self._combination(settings).bu_schlussel = "9"
		self._blank(settings).account_no = "10999"
		settings.save()

		run_journal_entry_datev_backfill()

		header = {
			name: tuple(
				frappe.db.get_value(
					"Journal Entry", name, ["custom_datev_account_no", "custom_datev_against_account_no"]
				)
			)
			for name in (
				"_Test GB JE Sale 1",
				"_Test GB JE Sale 2",
				"_Test GB JE Sale 3",
				"_Test GB JE Transfer",
				"_Test GB JE Draft",
			)
		}
		self.assertEqual(
			header,
			{
				"_Test GB JE Sale 1": ("10123", None),
				"_Test GB JE Sale 2": ("10999", None),
				"_Test GB JE Sale 3": ("10123", None),
				"_Test GB JE Transfer": ("1800", "1600"),
				"_Test GB JE Draft": (None, None),
			},
		)

		after = _je_rows()
		bu = {(parent, account): row["custom_bu_schlussel"] for (parent, account), row in after.items()}
		self.assertEqual(bu[("_Test GB JE Sale 1", "_Test GB JE Revenue")], "9")
		self.assertEqual(bu[("_Test GB JE Sale 2", "_Test GB JE Revenue")], "9")
		self.assertEqual(bu[("_Test GB JE Sale 3", "_Test GB JE Revenue")], "3")
		self.assertFalse(bu[("_Test GB JE Sale 1", "_Test GB JE VAT")])
		self.assertFalse(bu[("_Test GB JE Sale 1", "_Test GB JE Debtors")])
		self.assertEqual(
			after[("_Test GB JE Sale 1", "_Test GB JE Revenue")]["custom_datev_account_no"], "4400"
		)

		# Same rows, accounts, amounts, templates and timestamps as before.
		unchanged = (
			"debit",
			"credit",
			"debit_in_account_currency",
			"credit_in_account_currency",
			"custom_item_tax_template",
			"modified",
		)
		self.assertEqual(after.keys(), before.keys())
		for key, row in after.items():
			self.assertEqual({f: row[f] for f in unchanged}, {f: before[key][f] for f in unchanged}, key)
		self.assertEqual(
			str(frappe.db.get_value("Journal Entry", "_Test GB JE Sale 2", "modified")), "2020-01-01 10:00:00"
		)

		self.assertRaises(frappe.ValidationError, run_journal_entry_datev_backfill)

	def test_party_account_fallback(self):
		frappe.db.set_single_value(SETTINGS_DOCTYPE, "je_header_fallback", "Use the party account's number")
		load_journal_entry_datev_backfill()
		self.assertFalse(
			[
				row
				for row in frappe.get_doc(SETTINGS_DOCTYPE).je_header_blanks
				if row.party == "_Test GB JE Unnumbered"
			]
		)

		run_journal_entry_datev_backfill()
		self.assertEqual(
			frappe.db.get_value("Journal Entry", "_Test GB JE Sale 2", "custom_datev_account_no"), "1200"
		)

	def test_refuses_to_run_before_loading(self):
		self.assertRaises(frappe.ValidationError, run_journal_entry_datev_backfill)


def _party(customer, amount=119):
	return {
		"account": "_Test GB JE Debtors",
		"party_type": "Customer",
		"party": customer,
		"debit": amount,
		"debit_in_account_currency": amount,
	}


def _debit(account, amount, **values):
	return {"account": account, "debit": amount, "debit_in_account_currency": amount, **values}


def _credit(account, amount, **values):
	return {"account": account, "credit": amount, "credit_in_account_currency": amount, **values}


def _insert_je(name, rows, docstatus=1):
	_insert("Journal Entry", name=name, company="_Test GB JE Co", docstatus=docstatus)
	for idx, row in enumerate(rows, start=1):
		_insert(
			"Journal Entry Account",
			name=f"{name} {idx}",
			parent=name,
			parenttype="Journal Entry",
			parentfield="accounts",
			idx=idx,
			docstatus=docstatus,
			**row,
		)


def _je_rows():
	rows = frappe.get_all(
		"Journal Entry Account",
		filters={"parent": ("like", "_Test GB JE %")},
		fields=["*"],
	)
	return {(row.parent, row.account): row for row in rows}


def _row(doctype, name, fields):
	values = frappe.db.get_value(doctype, name, fields)
	return tuple(str(v) if k == "modified" else (v or None) for k, v in zip(fields, values, strict=True))


def _insert_pi_item(parent, name, **values):
	_insert(
		"Purchase Invoice Item",
		name=name,
		parent=parent,
		parenttype="Purchase Invoice",
		parentfield="items",
		expense_account="_Test GB Expense",
		**values,
	)


def _insert(doctype, **values):
	"""Insert a bare row without validation, so the test does not depend on a full ERPNext setup."""
	frappe.get_doc(
		{"doctype": doctype, "creation": OLD_MODIFIED, "modified": OLD_MODIFIED, **values}
	).db_insert()


def _insert_item(parent, name, **values):
	_insert(
		"Sales Invoice Item",
		name=name,
		parent=parent,
		parenttype="Sales Invoice",
		parentfield="items",
		income_account="_Test GB Revenue",
		item_tax_template="_Test GB 19",
		**values,
	)

# Copyright (c) 2026, Gaertnerei Berger and contributors
# For license information, please see license.txt

"""
Payments, change and write-off of POS Sales Invoices (GitLab #99).

ERPNext posts them on the POS invoice itself. Grouping replaces the invoice's GL
rows with item rows, so without settlement rows the Debitor stays open in DATEV.
Orientation follows Payment Entry Receive: Kasse/Bank on Konto, Debitor on
Gegenkonto, S.
"""

from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import frappe

from gaertnerei_berger.gb_datev.report.datev.datev import group_sales_invoice_buchungsstapel
from gaertnerei_berger.gb_datev.test_invoice_orientation import InvoiceExportCase, invoice

DATEV_MODULE = "gaertnerei_berger.gb_datev.report.datev.datev"
UMSATZ = "Umsatz (ohne Soll/Haben-Kz)"
SH = "Soll/Haben-Kennzeichen"
GEGENKONTO = "Gegenkonto (ohne BU-Schlüssel)"

DEBITOR = "10000"
ACCOUNT_NUMBERS = {
	"Kasse - _TG": "1000",
	"EC-Karte - _TG": "1360",
	"Rundung - _TG": "4980",
}


def gl_row(amount, indicator, konto, party=False):
	row = {
		UMSATZ: Decimal(str(amount)),
		SH: indicator,
		"Konto": konto,
		GEGENKONTO: "9999",
		"BU-Schlüssel": "",
		"Belegdatum": "2026-12-01",
		"Belegfeld 1": "ACC-SINV-2026-00099",
		"Buchungstext": "POS",
		"Beleginfo - Art 1": "Sales Invoice",
		"Beleginfo - Inhalt 1": "ACC-SINV-2026-00099",
	}
	if party:
		row["Beleginfo - Art 3"] = "Customer"
		row["Beleginfo - Inhalt 3"] = "Laufkunde"
	return row


def pos_invoice(sign=1, payments=None, **values):
	doc = frappe._dict(
		name="ACC-SINV-2026-00099",
		company="_Test GmbH",
		customer="Laufkunde",
		debit_to="Debitoren - _TG",
		is_pos=1,
		is_return=1 if sign < 0 else 0,
		account_for_change_amount="Kasse - _TG",
		change_amount=0,
		base_change_amount=0,
		items=[
			frappe._dict(
				custom_datev_account_no="8400",
				custom_bu_schlussel="",
				base_net_amount=sign * 100,
			)
		],
		payments=[
			frappe._dict(mode_of_payment=mode, account=account, amount=amount, base_amount=amount)
			for mode, account, amount in (payments or [("Bar", "Kasse - _TG", sign * 100)])
		],
	)
	doc.update(values)
	return doc


class TestPosSalesInvoiceSettlement(TestCase):
	def group(self, doc, post_change_gl_entries=0):
		transactions = [gl_row(100, "S", "1400", party=True), gl_row(100, "H", "8400")]
		with (
			patch(f"{DATEV_MODULE}.load_voucher_doc", return_value=doc),
			patch(f"{DATEV_MODULE}.get_party_account_number", return_value=DEBITOR),
			patch(
				f"{DATEV_MODULE}.get_payment_entry_account_number",
				side_effect=lambda account_name, fallback_row: ACCOUNT_NUMBERS.get(account_name, ""),
			),
			patch(f"{DATEV_MODULE}.get_settings_bu_schluessel", return_value=""),
			patch(f"{DATEV_MODULE}.get_post_change_gl_entries", return_value=post_change_gl_entries),
		):
			return group_sales_invoice_buchungsstapel(
				transactions, {"company": "_Test GmbH", "against_account": "9999"}
			)

	@staticmethod
	def summary(rows):
		return sorted(
			(row["Konto"], row[GEGENKONTO], float(row[UMSATZ]), row[SH], row["BU-Schlüssel"])
			for row in rows
		)

	def test_cash_payment_clears_debitor(self):
		rows = self.group(pos_invoice())
		self.assertEqual(
			self.summary(rows),
			[("1000", DEBITOR, 100.0, "S", ""), (DEBITOR, "8400", 100.0, "S", "")],
		)
		self.assertEqual({row["Belegfeld 1"] for row in rows}, {"ACC-SINV-2026-00099"})
		self.assertEqual(sorted(str(row[UMSATZ]) for row in rows), ["100.00", "100.00"])

	def test_receive_bu_from_datev_settings(self):
		with patch(f"{DATEV_MODULE}.get_settings_bu_schluessel", return_value="90") as bu:
			doc = pos_invoice()
			transactions = [gl_row(100, "S", "1400", party=True)]
			with (
				patch(f"{DATEV_MODULE}.load_voucher_doc", return_value=doc),
				patch(f"{DATEV_MODULE}.get_party_account_number", return_value=DEBITOR),
				patch(f"{DATEV_MODULE}.get_payment_entry_account_number", return_value="1000"),
				patch(f"{DATEV_MODULE}.get_post_change_gl_entries", return_value=0),
			):
				rows = group_sales_invoice_buchungsstapel(transactions, {"company": "_Test GmbH"})
		bu.assert_called_with("_Test GmbH", "receive_bu_schluessel")
		self.assertIn(("1000", DEBITOR, 100.0, "S", "90"), self.summary(rows))

	def test_one_row_per_payment_mode(self):
		rows = self.group(
			pos_invoice(payments=[("Bar", "Kasse - _TG", 40), ("EC", "EC-Karte - _TG", 60)])
		)
		self.assertEqual(
			self.summary(rows),
			[
				("1000", DEBITOR, 40.0, "S", ""),
				(DEBITOR, "8400", 100.0, "S", ""),
				("1360", DEBITOR, 60.0, "S", ""),
			],
		)

	def test_change_reduces_cash_row_when_change_gl_entries_are_off(self):
		# Customer paid 120 in cash for 100; ERPNext books Kasse 100
		rows = self.group(
			pos_invoice(payments=[("Bar", "Kasse - _TG", 120)], change_amount=20, base_change_amount=20)
		)
		self.assertEqual(
			self.summary(rows),
			[("1000", DEBITOR, 100.0, "S", ""), (DEBITOR, "8400", 100.0, "S", "")],
		)

	def test_change_is_own_row_when_change_gl_entries_are_on(self):
		rows = self.group(
			pos_invoice(payments=[("Bar", "Kasse - _TG", 120)], change_amount=20, base_change_amount=20),
			post_change_gl_entries=1,
		)
		self.assertEqual(
			self.summary(rows),
			[
				("1000", DEBITOR, 20.0, "H", ""),
				("1000", DEBITOR, 120.0, "S", ""),
				(DEBITOR, "8400", 100.0, "S", ""),
			],
		)

	def test_change_off_leaves_other_payment_modes_alone(self):
		rows = self.group(
			pos_invoice(
				payments=[("EC", "EC-Karte - _TG", 100)],
				account_for_change_amount="Kasse - _TG",
				change_amount=0,
				base_change_amount=0,
			)
		)
		self.assertIn(("1360", DEBITOR, 100.0, "S", ""), self.summary(rows))

	def test_write_off(self):
		rows = self.group(
			pos_invoice(
				payments=[("Bar", "Kasse - _TG", 99.99)],
				write_off_account="Rundung - _TG",
				write_off_amount=0.01,
				base_write_off_amount=0.01,
			)
		)
		self.assertEqual(
			self.summary(rows),
			[
				("1000", DEBITOR, 99.99, "S", ""),
				(DEBITOR, "8400", 100.0, "S", ""),
				("4980", DEBITOR, 0.01, "S", ""),
			],
		)

	def test_return_refund_flips_to_haben(self):
		rows = self.group(pos_invoice(sign=-1))
		self.assertEqual(
			self.summary(rows),
			[("1000", DEBITOR, 100.0, "H", ""), (DEBITOR, "8400", 100.0, "H", "")],
		)

	def test_account_without_number_falls_back_to_temporary_account(self):
		rows = self.group(pos_invoice(payments=[("Gutschein", "Gutscheine - _TG", 100)]))
		self.assertIn(("9999", DEBITOR, 100.0, "S", ""), self.summary(rows))

	def test_non_pos_sales_invoice_has_no_settlement_rows(self):
		rows = self.group(
			pos_invoice(is_pos=0, write_off_account="Rundung - _TG", base_write_off_amount=1)
		)
		self.assertEqual(self.summary(rows), [(DEBITOR, "8400", 100.0, "S", "")])

	def test_settlement_rows_are_flagged_for_mapping(self):
		rows = self.group(pos_invoice())
		payment = next(row for row in rows if row["Konto"] == "1000")
		self.assertTrue(payment["_datev_settlement_row"])
		self.assertEqual(payment["_datev_party_no"], DEBITOR)
		self.assertEqual(payment["_datev_party_column"], GEGENKONTO)


class TestPosSalesInvoiceExport(InvoiceExportCase):
	"""Whole export: payment rows lose the due date, the invoice row keeps it."""

	def test_payment_row_gets_no_due_date(self):
		doc = invoice(
			"RG-POS",
			"8400",
			"",
			is_pos=1,
			payments=[frappe._dict(account="Kasse - T", amount=100, base_amount=100)],
		)
		with patch(f"{DATEV_MODULE}.get_post_change_gl_entries", return_value=0):
			rows = self.export({("Sales Invoice", "RG-POS"): doc}, query_due_date="2026-12-31")
		self.assertEqual(
			sorted((row["Konto"], row[GEGENKONTO], row[SH], row["Fälligkeit"]) for row in rows),
			[("10035", "8400", "S", "2026-12-31"), ("1600", "10035", "S", None)],
		)

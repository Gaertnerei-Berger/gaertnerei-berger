# Copyright (c) 2026, Gaertnerei Berger and contributors
# For license information, please see license.txt

"""Payment Entries with deductions (Skonto) or exchange differences (GitLab #105)."""

from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import frappe

from gaertnerei_berger.gb_datev.report.datev import test_datev
from gaertnerei_berger.gb_datev.report.datev.datev import (
	apply_buchungsstapel_mapping,
	apply_payment_entry_belegfeld_1,
)

# Helpers only: subclassing the test class would run its tests here again
PaymentHelpers = test_datev.TestDatevPaymentEntryMultiInvoice

DATEV_MODULE = "gaertnerei_berger.gb_datev.report.datev.datev"
UMSATZ = "Umsatz (ohne Soll/Haben-Kz)"
SH = "Soll/Haben-Kennzeichen"
BU = "BU-Schlüssel"


class TestPaymentDeductions(TestCase):
	PAYMENT = PaymentHelpers.PAYMENT
	setUp = PaymentHelpers.setUp
	gl_row = PaymentHelpers.gl_row
	payment_doc = PaymentHelpers.payment_doc
	group = PaymentHelpers.group
	summary = PaymentHelpers.summary

	def receive(self, *rows):
		# setUp already builds customer rows
		return list(rows)

	def use_supplier(self):
		self.party_type, self.invoice_doctype = "Supplier", "Purchase Invoice"

	def map(self, grouped, payment_doc):
		"""The Payment Entry mappings Gärtnerei Berger uses."""
		mappings = {
			"Payment Entry": {
				direction: [
					frappe._dict(map_to_field="paid_amount", map_to_column=UMSATZ),
					frappe._dict(map_to_field="custom_datev_account_no", map_to_column="Konto"),
					frappe._dict(
						map_to_field="custom_datev_against_account_no",
						map_to_column="Gegenkonto (ohne BU-Schlüssel)",
					),
					frappe._dict(map_to_field="custom_bu_schlussel", map_to_column=BU),
				]
				for direction in ("Receivable", "Payable")
			}
		}
		with (
			patch(f"{DATEV_MODULE}.get_buchungsstapel_mappings", return_value=mappings),
			patch(f"{DATEV_MODULE}.get_account_maps", return_value=({}, {})),
			patch(f"{DATEV_MODULE}.load_voucher_doc", return_value=payment_doc),
		):
			return apply_buchungsstapel_mapping(grouped, {"company": "My Company"})

	def lines(self, rows):
		return [(r[UMSATZ], r[SH], r["Konto"], r["Gegenkonto (ohne BU-Schlüssel)"], r[BU]) for r in rows]

	def test_receive_with_skonto(self):
		"""Example from #105: 97 Bank an Debitor, 3 Skonto an Debitor."""
		rows = self.receive(
			self.gl_row(97, "S", "1820", party=False),
			self.gl_row(3, "S", "8736", party=False),
			self.gl_row(100, "H", "10318", against="ACC-SINV-1"),
		)
		doc = self.payment_doc("Receive")
		doc["paid_amount"] = 97
		mapped = self.map(self.group(rows, doc), doc)

		self.assertEqual(
			self.lines(mapped),
			[
				(Decimal("97.00"), "S", "1820", "10318", "80"),
				(Decimal("3.00"), "S", "8736", "10318", ""),
			],
		)
		switched = apply_payment_entry_belegfeld_1(mapped, {"payment_belegfeld_1": "invoice"})
		self.assertEqual([r["Belegfeld 1"] for r in switched], ["ACC-SINV-1", "ACC-SINV-1"])

	def test_pay_with_skonto(self):
		"""Kreditor an Bank 97, Kreditor an Skonto 3: Kreditor debited 100."""
		self.use_supplier()
		rows = [
			self.gl_row(97, "H", "1820", party=False),
			self.gl_row(3, "H", "3736", party=False),
			self.gl_row(100, "S", "70001", against="ACC-PINV-1"),
		]
		doc = self.payment_doc("Pay")
		doc["paid_amount"] = 97
		mapped = self.map(self.group(rows, doc), doc)

		self.assertEqual(
			self.lines(mapped),
			[
				(Decimal("97.00"), "S", "70001", "1820", "90"),
				(Decimal("3.00"), "S", "70001", "3736", ""),
			],
		)

	def test_receive_with_exchange_gain(self):
		"""Bank 1050, Debitor 1000 at the invoice rate, 50 gain: Debitor an Kursertrag."""
		rows = self.receive(
			self.gl_row(1050, "S", "1820", party=False),
			self.gl_row(50, "H", "2668", party=False),
			self.gl_row(1000, "H", "10318", against="ACC-SINV-1"),
		)
		grouped = self.group(rows, self.payment_doc("Receive"))

		self.assertEqual(
			self.lines(grouped),
			[
				(Decimal("1050.00"), "S", "1820", "10318", ""),
				(Decimal("50.00"), "H", "2668", "10318", ""),
			],
		)

	def test_skonto_split_over_several_invoices(self):
		"""Each invoice keeps its own lines, so DATEV OPOS closes each one."""
		rows = self.receive(
			self.gl_row(194, "S", "1820", party=False),
			self.gl_row(6, "S", "8736", party=False),
			self.gl_row(100, "H", "10318", against="ACC-SINV-1"),
			self.gl_row(50, "H", "10318", against="ACC-SINV-2"),
			self.gl_row(50, "H", "10318", against="ACC-SINV-3"),
		)
		doc = self.payment_doc("Receive")
		mapped = self.map(self.group(rows, doc), doc)

		self.assertEqual(
			[
				(*line, r.get("_datev_payment_reference"))
				for line, r in zip(self.lines(mapped), mapped, strict=True)
			],
			[
				(Decimal("97.00"), "S", "1820", "10318", "80", "ACC-SINV-1"),
				(Decimal("3.00"), "S", "8736", "10318", "", "ACC-SINV-1"),
				(Decimal("48.50"), "S", "1820", "10318", "80", "ACC-SINV-2"),
				(Decimal("1.50"), "S", "8736", "10318", "", "ACC-SINV-2"),
				(Decimal("48.50"), "S", "1820", "10318", "80", "ACC-SINV-3"),
				(Decimal("1.50"), "S", "8736", "10318", "", "ACC-SINV-3"),
			],
		)

	def test_split_rounding_keeps_totals(self):
		rows = self.receive(
			self.gl_row(97, "S", "1820", party=False),
			self.gl_row(1, "S", "8736", party=False),
			self.gl_row(2, "S", "8731", party=False),
			self.gl_row(33.33, "H", "10318", against="ACC-SINV-1"),
			self.gl_row(33.33, "H", "10318", against="ACC-SINV-2"),
			self.gl_row(33.34, "H", "10318", against="ACC-SINV-3"),
		)
		grouped = self.group(rows, self.payment_doc("Receive"))

		def total(konto):
			return sum(r[UMSATZ] for r in grouped if r["Konto"] == konto)

		self.assertEqual(
			(total("1820"), total("8736"), total("8731")), (Decimal("97"), Decimal("1"), Decimal("2"))
		)
		for invoice in ("ACC-SINV-1", "ACC-SINV-2", "ACC-SINV-3"):
			invoice_rows = [r for r in grouped if r.get("_datev_payment_reference") == invoice]
			self.assertEqual(
				sum(r[UMSATZ] for r in invoice_rows),
				next(r[UMSATZ] for r in rows if r.get("Beleginfo - Inhalt 2") == invoice),
			)

	def test_skonto_with_credit_note(self):
		"""The credit note runs against the payment, so does its Skonto share."""
		rows = self.receive(
			self.gl_row(97, "S", "1820", party=False),
			self.gl_row(3, "S", "8736", party=False),
			self.gl_row(120, "H", "10318", against="ACC-SINV-1"),
			self.gl_row(20, "S", "10318", against="ACC-SINV-2"),
		)
		grouped = self.group(rows, self.payment_doc("Receive"))

		self.assertEqual(
			[
				(*line[:3], r.get("_datev_payment_reference"))
				for line, r in zip(self.lines(grouped), grouped, strict=True)
			],
			[
				(Decimal("116.40"), "S", "1820", "ACC-SINV-1"),
				(Decimal("3.60"), "S", "8736", "ACC-SINV-1"),
				(Decimal("19.40"), "H", "1820", "ACC-SINV-2"),
				(Decimal("0.60"), "H", "8736", "ACC-SINV-2"),
			],
		)

	def test_per_payment_mode_keeps_one_bank_line(self):
		rows = self.receive(
			self.gl_row(194, "S", "1820", party=False),
			self.gl_row(6, "S", "8736", party=False),
			self.gl_row(100, "H", "10318", against="ACC-SINV-1"),
			self.gl_row(100, "H", "10318", against="ACC-SINV-2"),
		)
		grouped = self.group(rows, self.payment_doc("Receive"), payment_line_mode="per_payment")

		self.assertEqual(
			self.summary(grouped),
			[
				(Decimal("194.00"), "S", "1820", "10318", None),
				(Decimal("6.00"), "S", "8736", "10318", None),
			],
		)
		self.assertFalse(any(r.get("_datev_payment_reference") for r in grouped))

	def test_rows_that_do_not_balance_stay_raw(self):
		rows = self.receive(
			self.gl_row(97, "S", "1820", party=False),
			self.gl_row(2, "S", "8736", party=False),
			self.gl_row(100, "H", "10318", against="ACC-SINV-1"),
		)
		self.assertEqual(self.group(rows, self.payment_doc("Receive")), rows)

	def test_no_bank_row_stays_raw(self):
		rows = self.receive(
			self.gl_row(97, "S", "1800", party=False),
			self.gl_row(3, "S", "8736", party=False),
			self.gl_row(100, "H", "10318", against="ACC-SINV-1"),
		)
		self.assertEqual(self.group(rows, self.payment_doc("Receive")), rows)

# Copyright (c) 2026, Gaertnerei Berger and contributors
# For license information, please see license.txt

"""Belegfeld 1 that lets DATEV OPOS match payments and credit notes (GitLab #121)."""

from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import frappe

from gaertnerei_berger.gb_datev.report.datev.datev import (
	apply_payment_entry_belegfeld_1,
	set_credit_note_offset_invoice,
	split_unreferenced_party_row,
)
from gaertnerei_berger.gb_datev.report.datev import test_datev

# Helpers only: subclassing the test class would run its tests here again
PaymentHelpers = test_datev.TestDatevPaymentEntryMultiInvoice

DATEV_MODULE = "gaertnerei_berger.gb_datev.report.datev.datev"
SH = "Soll/Haben-Kennzeichen"
UMSATZ = "Umsatz (ohne Soll/Haben-Kz)"
INVOICE_SETTINGS = {"payment_belegfeld_1": "invoice"}


class TestReconciledPayment(TestCase):
	"""
	A payment matched to its invoice afterwards (Payment Reconciliation).

	ERPNext updates the Payment Entry references, not its GL: the party GL row
	names no invoice. Seen on production: ACC-PAY-2026-00062 paid the opening
	entry ACC-JV-2026-00013 and stayed open in DATEV OPOS.
	"""

	PAYMENT = PaymentHelpers.PAYMENT
	setUp = PaymentHelpers.setUp
	gl_row = PaymentHelpers.gl_row
	payment_doc = PaymentHelpers.payment_doc
	summary = PaymentHelpers.summary

	def reconciled_doc(self, payment_type, *references, currency="EUR"):
		doc = self.payment_doc(payment_type)
		doc["party_account_currency"] = currency
		doc["references"] = [
			frappe._dict(reference_doctype=doctype, reference_name=name, allocated_amount=amount)
			for doctype, name, amount in references
		]
		return doc

	def cached_value(self, doctype, name, field):
		if doctype == "Party Type":
			return "Receivable" if name == "Customer" else "Payable"
		return "EUR"

	def group(self, rows, payment_doc, **filters):
		with patch(f"{DATEV_MODULE}.frappe.get_cached_value", side_effect=self.cached_value):
			return PaymentHelpers.group(self, rows, payment_doc, **filters)

	def split(self, doc, party_rows):
		with patch(f"{DATEV_MODULE}.frappe.get_cached_value", side_effect=self.cached_value):
			return split_unreferenced_party_row(doc, party_rows)

	def test_refund_to_customer_against_credit_note(self):
		"""ERPNext books a refund in the payment's direction: one line, no rest."""
		party_rows = [self.gl_row(100, "S", "10318")]
		doc = self.reconciled_doc("Pay", ("Sales Invoice", "ACC-SINV-3", -100))
		rows = self.split(doc, party_rows)
		self.assertEqual(
			[(r["Umsatz (ohne Soll/Haben-Kz)"], r[SH], r["Beleginfo - Inhalt 2"]) for r in rows],
			[(Decimal("100.00"), "S", "ACC-SINV-3")],
		)

	def test_sales_order_advance_stays(self):
		party_rows = [self.gl_row(100, "H", "10318")]
		doc = self.reconciled_doc("Receive", ("Sales Order", "SAL-ORD-1", 100))
		self.assertIs(self.split(doc, party_rows), party_rows)

	def test_separate_advance_account_stays(self):
		party_rows = [self.gl_row(100, "H", "10318")]
		doc = self.reconciled_doc("Receive", ("Sales Invoice", "ACC-SINV-1", 100))
		doc["book_advance_payments_in_separate_party_account"] = 1
		self.assertIs(self.split(doc, party_rows), party_rows)

	def test_cent_rounding_gives_no_rest_row(self):
		party_rows = [self.gl_row(100, "H", "10318")]
		doc = self.reconciled_doc("Receive", ("Sales Invoice", "ACC-SINV-1", 99.995))
		self.assertEqual(len(self.split(doc, party_rows)), 1)

	def test_reconciled_payment_gets_the_settled_document(self):
		self.party_type, self.invoice_doctype = "Supplier", "Purchase Invoice"
		rows = [self.gl_row(169.50, "H", "1820", party=False), self.gl_row(169.50, "S", "70032")]
		doc = self.reconciled_doc("Pay", ("Journal Entry", "ACC-JV-2026-00013", 169.50))
		grouped = apply_payment_entry_belegfeld_1(self.group(rows, doc), INVOICE_SETTINGS)

		self.assertEqual(len(grouped), 1)
		self.assertEqual(grouped[0]["Belegfeld 1"], "ACC-JV-2026-00013")
		self.assertEqual(grouped[0]["Beleginfo - Inhalt 1"], self.PAYMENT)

	def test_reconciled_against_two_invoices_and_a_rest(self):
		rows = [self.gl_row(250, "S", "1820", party=False), self.gl_row(250, "H", "10318")]
		doc = self.reconciled_doc(
			"Receive",
			("Sales Invoice", "ACC-SINV-1", 100),
			("Sales Invoice", "ACC-SINV-2", 120),
		)
		grouped = self.group(rows, doc, payment_line_mode="per_invoice")

		self.assertEqual(
			[(r[0], r[1], r[4]) for r in self.summary(grouped)],
			[
				(Decimal("100.00"), "S", "ACC-SINV-1"),
				(Decimal("120.00"), "S", "ACC-SINV-2"),
				(Decimal("30.00"), "S", None),
			],
		)

	def test_reconciled_with_credit_note_flips_its_line(self):
		rows = [self.gl_row(80, "S", "1820", party=False), self.gl_row(80, "H", "10318")]
		doc = self.reconciled_doc(
			"Receive",
			("Sales Invoice", "ACC-SINV-1", 100),
			("Sales Invoice", "ACC-SINV-3", -20),
		)
		grouped = self.group(rows, doc, payment_line_mode="per_invoice")
		self.assertEqual(
			[(r[0], r[1], r[4]) for r in self.summary(grouped)],
			[(Decimal("100.00"), "S", "ACC-SINV-1"), (Decimal("20.00"), "H", "ACC-SINV-3")],
		)

	def test_gl_reference_wins(self):
		party_rows = [self.gl_row(100, "H", "10318", against="ACC-SINV-1")]
		doc = self.reconciled_doc("Receive", ("Sales Invoice", "ACC-SINV-9", 100))
		self.assertIs(split_unreferenced_party_row(doc, party_rows), party_rows)

	def test_unallocated_payment_stays(self):
		party_rows = [self.gl_row(100, "H", "10318")]
		self.assertIs(split_unreferenced_party_row(self.reconciled_doc("Receive"), party_rows), party_rows)

	def test_references_larger_than_payment_stay(self):
		party_rows = [self.gl_row(100, "H", "10318")]
		doc = self.reconciled_doc("Receive", ("Sales Invoice", "ACC-SINV-1", 150))
		self.assertIs(self.split(doc, party_rows), party_rows)

	def test_foreign_party_currency_stays(self):
		party_rows = [self.gl_row(100, "H", "10318")]
		doc = self.reconciled_doc("Receive", ("Sales Invoice", "ACC-SINV-1", 100), currency="USD")
		self.assertIs(self.split(doc, party_rows), party_rows)


class TestCreditNoteBelegfeld(TestCase):
	def rows(self, is_return, against):
		doc = frappe._dict(name="ACC-PINV-2026-00085", is_return=is_return)
		base_row = {"Beleginfo - Inhalt 2": against}
		rows = [{"Belegfeld 1": doc.name, "Beleginfo - Inhalt 1": doc.name}]
		return set_credit_note_offset_invoice(doc, base_row, rows)

	def belegfeld(self, rows, setting):
		return apply_payment_entry_belegfeld_1(rows, {"credit_note_belegfeld_1": setting})[0]["Belegfeld 1"]

	def test_default_keeps_credit_note_number(self):
		rows = self.rows(1, "ACC-PINV-2026-00083")
		self.assertEqual(self.belegfeld(rows, "credit_note"), "ACC-PINV-2026-00085")

	def test_setting_uses_original_invoice(self):
		rows = self.rows(1, "ACC-PINV-2026-00083")
		self.assertEqual(self.belegfeld(rows, "original_invoice"), "ACC-PINV-2026-00083")
		self.assertEqual(rows[0]["Beleginfo - Inhalt 1"], "ACC-PINV-2026-00085")

	def test_credit_note_with_own_outstanding_keeps_its_number(self):
		rows = self.rows(1, "ACC-PINV-2026-00085")
		self.assertEqual(self.belegfeld(rows, "original_invoice"), "ACC-PINV-2026-00085")

	def test_normal_invoice_is_untouched(self):
		rows = self.rows(0, "ACC-PINV-2026-00083")
		self.assertEqual(self.belegfeld(rows, "original_invoice"), "ACC-PINV-2026-00085")

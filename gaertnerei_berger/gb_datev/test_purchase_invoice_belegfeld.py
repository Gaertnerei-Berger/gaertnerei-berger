# Copyright (c) 2026, Gaertnerei Berger and contributors
# For license information, please see license.txt

"""Supplier invoice number in Belegfeld 1 and posting date from bill date (GitLab #88)."""

from datetime import date
from unittest import TestCase
from unittest.mock import patch

import frappe

from gaertnerei_berger.gb_datev import purchase_invoice
from gaertnerei_berger.gb_datev.report.datev.datev import (
	apply_payment_entry_belegfeld_1,
	apply_purchase_invoice_belegfeld_1,
	get_purchase_invoice_warnings,
)

DATEV_MODULE = "gaertnerei_berger.gb_datev.report.datev.datev"
BILL_NO = {"purchase_invoice_belegfeld_1": "bill_no"}
PINV = "ACC-PINV-2026-00040"
BILLS = {PINV: "RE-4711", "ACC-PINV-2026-00041": "", "ACC-PINV-2026-00042": "RE 2026.1"}


def fake_get_all(doctype, filters=None, fields=None, **kwargs):
	names = filters["name"][1]
	if "bill_date" in fields:
		if PINV not in names:
			return []
		return [frappe._dict(name=PINV, posting_date=date(2026, 2, 8), bill_date=date(2026, 1, 7))]
	return [frappe._dict(name=n, bill_no=b) for n, b in BILLS.items() if n in names]


class TestPurchaseInvoiceBelegfeld(TestCase):
	def apply(self, rows, filters=BILL_NO):
		with patch(f"{DATEV_MODULE}.frappe.get_all", side_effect=fake_get_all):
			return apply_purchase_invoice_belegfeld_1(rows, dict(filters))

	def invoice_row(self, name=PINV):
		return {"Belegfeld 1": name, "Beleginfo - Art 1": "Purchase Invoice", "Beleginfo - Inhalt 1": name}

	def test_default_keeps_erpnext_number(self):
		rows = self.apply([self.invoice_row()], {})
		self.assertEqual(rows[0]["Belegfeld 1"], PINV)

	def test_invoice_row_gets_bill_no(self):
		rows = self.apply([self.invoice_row()])
		self.assertEqual(rows[0]["Belegfeld 1"], "RE-4711")
		self.assertEqual(rows[0]["Beleginfo - Inhalt 1"], PINV)
		self.assertNotIn("_datev_belegfeld_warning", rows[0])

	def test_payment_row_follows_its_invoice(self):
		payment = {
			"Belegfeld 1": "ACC-PAY-2026-00041",
			"Beleginfo - Art 1": "Payment Entry",
			"Beleginfo - Inhalt 1": "ACC-PAY-2026-00041",
			"_datev_payment_reference": PINV,
		}
		rows = apply_payment_entry_belegfeld_1([payment], {"payment_belegfeld_1": "invoice"})
		self.assertEqual(self.apply(rows)[0]["Belegfeld 1"], "RE-4711")

	def test_payment_with_own_number_is_untouched(self):
		payment = {"Belegfeld 1": "ACC-PAY-2026-00041", "Beleginfo - Art 1": "Payment Entry"}
		self.assertEqual(self.apply([payment])[0]["Belegfeld 1"], "ACC-PAY-2026-00041")

	def test_missing_bill_no_keeps_number_and_warns(self):
		rows = self.apply([self.invoice_row("ACC-PINV-2026-00041")])
		self.assertEqual(rows[0]["Belegfeld 1"], "ACC-PINV-2026-00041")
		self.assertEqual(rows[0]["_datev_belegfeld_warning"][0], "missing_bill_no")

	def test_invalid_bill_no_is_used_and_warns(self):
		rows = self.apply([self.invoice_row("ACC-PINV-2026-00042")])
		self.assertEqual(rows[0]["Belegfeld 1"], "RE 2026.1")
		self.assertEqual(rows[0]["_datev_belegfeld_warning"][0], "invalid_bill_no")

	def test_warnings_once_per_invoice_and_date_mismatch(self):
		missing = self.invoice_row("ACC-PINV-2026-00041")
		rows = self.apply([missing, dict(missing), self.invoice_row()])
		with patch(f"{DATEV_MODULE}.frappe.get_all", side_effect=fake_get_all), patch(
			f"{DATEV_MODULE}.frappe.format_value", side_effect=lambda value, df: str(value)
		):
			warnings = get_purchase_invoice_warnings(rows, BILL_NO)
		self.assertEqual(len(warnings), 2)
		self.assertIn("ACC-PINV-2026-00041", warnings[0])
		self.assertIn("2026-02-08", warnings[1])

	def test_no_warnings_with_default_settings(self):
		self.assertEqual(get_purchase_invoice_warnings([self.invoice_row()], {}), [])


class TestPostingDateFromBillDate(TestCase):
	def run_hook(self, enabled=1, closed=False, **values):
		doc = frappe._dict(
			docstatus=0,
			company="Gärtnerei Berger",
			posting_date=date(2026, 2, 8),
			bill_date=date(2026, 1, 7),
			set_posting_time=0,
		)
		doc.update(values)
		with patch.object(purchase_invoice.frappe.db, "get_value", return_value=enabled), patch.object(
			purchase_invoice, "is_closed_for_purchase_invoices", return_value=closed
		), patch.object(purchase_invoice.frappe, "msgprint"), patch.object(
			purchase_invoice.frappe, "format_value", side_effect=lambda value, df: str(value)
		):
			purchase_invoice.set_posting_date_from_bill_date(doc)
		return doc

	def test_draft_takes_bill_date(self):
		doc = self.run_hook()
		self.assertEqual(doc.posting_date, date(2026, 1, 7))
		self.assertEqual(doc.set_posting_time, 1)

	def test_off_by_default(self):
		self.assertEqual(self.run_hook(enabled=0).posting_date, date(2026, 2, 8))

	def test_closed_period_is_left_alone(self):
		self.assertEqual(self.run_hook(closed=True).posting_date, date(2026, 2, 8))

	def test_submitted_invoice_is_untouched(self):
		self.assertEqual(self.run_hook(docstatus=1).posting_date, date(2026, 2, 8))

	def test_without_bill_date_nothing_changes(self):
		self.assertEqual(self.run_hook(bill_date=None).posting_date, date(2026, 2, 8))

# Copyright (c) 2026, Gaertnerei Berger and contributors
# For license information, please see license.txt

"""Buchungstext instead of ERPNext's own remarks (GitLab #124)."""

from unittest import TestCase
from unittest.mock import patch

import frappe

from gaertnerei_berger.gb_datev.report.datev.datev import (
	is_erpnext_default_remark,
	replace_default_buchungstext,
)

DATEV_MODULE = "gaertnerei_berger.gb_datev.report.datev.datev"

NAMES = {
	("Customer", "K-0308"): "div, Kunde",
	("Supplier", "L-0236"): "Hako Paxan",
	("Supplier", "L-0255"): "Tankstelle",
}
BILLS = {"ACC-PINV-2026-00040": "RE 4711"}


def row(voucher_type, voucher_no, text, party_type=None, party=None, **fields):
	return {
		"Buchungstext": text,
		"Beleginfo - Art 1": voucher_type,
		"Beleginfo - Inhalt 1": voucher_no,
		"Beleginfo - Art 3": party_type,
		"Beleginfo - Inhalt 3": party,
		**fields,
	}


class TestDefaultRemark(TestCase):
	def test_erpnext_remarks_are_recognised(self):
		for text in (
			"No Remarks",
			"Keine Anmerkungen",
			"",
			None,
			"Amount EUR 169.5 to L-0032 Transaction reference no d60b66f8",
			"Amount EUR 799.6099999999999 to L-0236 Transaction reference",
			"Amount EUR 28.0 received from K-0108 Transaction reference n",
			"Betrag EUR 6.99 An L-0251 Transaktion Referenznummer 3dfa894",
			"Against Supplier Invoice 2511392 dated 01.01.2026",
			"Gegen Lieferantenrechnung 4849 von 08.01.2026",
		):
			self.assertTrue(is_erpnext_default_remark(text), text)

	def test_user_remarks_stay(self):
		for text in ("Fleurop 12/25", "Wolbert Bernd, Miscanthus-Ernte", "EB-Wert", "Amount due for plants"):
			self.assertFalse(is_erpnext_default_remark(text), text)


class TestReplaceDefaultBuchungstext(TestCase):
	def replace(self, *rows):
		def get_all(doctype, filters, fields):
			names = filters["name"][1]
			if doctype == "Purchase Invoice":
				return [frappe._dict(name=n, bill_no=BILLS.get(n)) for n in names]
			field = fields[1]
			return [frappe._dict({"name": n, field: NAMES.get((doctype, n))}) for n in names]

		with patch(f"{DATEV_MODULE}.frappe.get_all", side_effect=get_all):
			return [r["Buchungstext"] for r in replace_default_buchungstext(list(rows))]

	def test_sales_invoice_gets_customer_name(self):
		texts = self.replace(row("Sales Invoice", "RG-260021", "No Remarks", "Customer", "K-0308"))
		self.assertEqual(texts, ["div, Kunde"])

	def test_purchase_invoice_gets_supplier_name_and_bill_no(self):
		texts = self.replace(
			row(
				"Purchase Invoice",
				"ACC-PINV-2026-00065-1",
				"Gegen Lieferantenrechnung 4849 von 08.01.2026",
				"Supplier",
				"L-0255",
				**{"Beleginfo - Inhalt 5": "4849"},
			)
		)
		self.assertEqual(texts, ["Tankstelle 4849"])

	def test_payment_gets_party_and_settled_bill_no(self):
		texts = self.replace(
			row(
				"Payment Entry",
				"ACC-PAY-2026-00090",
				"Amount EUR 424.21 to L-0236 Transaction reference no 6d4284c",
				"Supplier",
				"L-0236",
				_datev_payment_reference="ACC-PINV-2026-00040",
			),
			row(
				"Payment Entry",
				"ACC-PAY-2026-00071",
				"Amount EUR 100.0 received from K-0308 Transaction reference",
				"Customer",
				"K-0308",
				**{"Beleginfo - Inhalt 2": "RG-260021"},
			),
		)
		self.assertEqual(texts, ["Hako Paxan RE 4711", "div, Kunde RG-260021"])

	def test_unallocated_payment_gets_party_only(self):
		texts = self.replace(
			row(
				"Payment Entry",
				"ACC-PAY-2026-00062",
				"Amount EUR 169.5 to L-0236 Transaction reference no d60b66f8",
				"Supplier",
				"L-0236",
				**{"Beleginfo - Inhalt 2": "ACC-PAY-2026-00062"},
			)
		)
		self.assertEqual(texts, ["Hako Paxan"])

	def test_user_remark_stays(self):
		remark = row("Purchase Invoice", "ACC-PINV-2026-00007", "Heyl b.v. EU", "Supplier", "L-0236")
		texts = self.replace(remark)
		self.assertEqual(texts, ["Heyl b.v. EU"])

	def test_row_without_party_gets_empty_text(self):
		self.assertEqual(self.replace(row("Journal Entry", "ACC-JV-2026-00001", "No Remarks")), [""])

	def test_internal_transfer_keeps_erpnext_text(self):
		# No party: ERPNext's text names the accounts, so it stays
		text = "Amount EUR 500.0 transferred from 1200 - Bank to 1000 - Kasse"
		self.assertEqual(self.replace(row("Payment Entry", "ACC-PAY-2026-00100", text)), [text])

	def test_unknown_party_falls_back_to_id_and_text_is_cut(self):
		texts = self.replace(
			row(
				"Purchase Invoice", "X", "No Remarks", "Supplier", "L-9999", **{"Beleginfo - Inhalt 5": "9" * 70}
			)
		)
		self.assertEqual(len(texts[0]), 60)
		self.assertTrue(texts[0].startswith("L-9999 999"))

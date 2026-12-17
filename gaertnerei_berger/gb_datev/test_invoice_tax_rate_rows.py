# Copyright (c) 2026, Gaertnerei Berger and contributors
# For license information, please see license.txt

"""
One Buchungsstapel row per account and tax rate on an invoice (GitLab #125).

The Steuerberater expects a purchase invoice with 7 % and 19 % goods to show
as two bookings. Items whose tax comes from the invoice's Taxes and Charges
table (no Item Tax Template on the item) were grouped into one row.
"""

import json
from decimal import Decimal
from unittest.mock import patch

import frappe

from gaertnerei_berger.gb_datev.report.datev.datev import get_invoice_total_gap_warnings
from gaertnerei_berger.gb_datev.test_invoice_orientation import (
	DATEV_MODULE,
	GEGENKONTO,
	KREDITOR,
	SH,
	UMSATZ,
	InvoiceExportCase,
)

VST_7 = "1571 - Abziehbare Vorsteuer 7% - _TG"
VST_19 = "1576 - Abziehbare Vorsteuer 19% - _TG"


def item(item_code, net, konto="3400", template="", rate=None, bu=""):
	return frappe._dict(
		item_code=item_code,
		custom_datev_account_no=konto,
		custom_bu_schlussel=bu,
		item_tax_template=template,
		item_tax_rate=json.dumps(rate) if rate else "{}",
		base_net_amount=Decimal(net),
	)


def tax_row(account, rate, detail, amount):
	return frappe._dict(
		account_head=account,
		rate=rate,
		charge_type="On Net Total",
		base_tax_amount_after_discount_amount=Decimal(amount),
		item_wise_tax_detail=json.dumps(detail),
	)


def purchase_invoice(name, items, taxes, grand_total):
	return frappe._dict(
		name=name,
		company="_Test GmbH",
		is_return=0,
		due_date="2026-01-31",
		items=items,
		taxes=taxes,
		base_grand_total=Decimal(grand_total),
	)


# BU-Schlüssel of the Item Tax Templates per tax account, as on the customer site
TEMPLATE_BU = {VST_7: {"8"}, VST_19: {"9"}}


def mixed_invoice(name="ER-2"):
	return purchase_invoice(
		name,
		[item("PFLANZE", "100.00"), item("TOPF", "50.00")],
		[
			tax_row(VST_7, 7, {"PFLANZE": [7, 7.0], "TOPF": [0, 0]}, "7.00"),
			tax_row(VST_19, 19, {"PFLANZE": [0, 0], "TOPF": [19, 9.5]}, "9.50"),
		],
		"166.50",
	)


class TestInvoiceRowsPerTaxRate(InvoiceExportCase):
	template_bu = TEMPLATE_BU

	def setUp(self):
		patcher = patch(
			f"{DATEV_MODULE}.get_item_tax_template_bu_schluessel_by_account",
			side_effect=lambda: self.template_bu,
		)
		patcher.start()
		self.addCleanup(patcher.stop)

	def export_rows(self, voucher, basis="gross"):
		return self.export({("Purchase Invoice", voucher.name): voucher}, invoice_amount_basis=basis)

	def rows(self, voucher, basis="gross"):
		rows = self.export_rows(voucher, basis)
		return [(row["Konto"], row[GEGENKONTO], row[SH], row["BU-Schlüssel"], row[UMSATZ]) for row in rows]

	def test_item_tax_templates_give_two_rows(self):
		# Works today: each item carries its own Item Tax Template
		voucher = purchase_invoice(
			"ER-1",
			[
				item("PFLANZE", "100.00", template="7% Vst", rate={VST_7: 7}, bu="8"),
				item("TOPF", "50.00", template="19% Vst", rate={VST_19: 19}, bu="9"),
			],
			[tax_row(VST_7, 7, {}, "7.00"), tax_row(VST_19, 19, {}, "9.50")],
			"166.50",
		)
		self.assertEqual(
			sorted(self.rows(voucher)),
			[
				(KREDITOR, "3400", "H", "8", Decimal("107.00")),
				(KREDITOR, "3400", "H", "9", Decimal("59.50")),
			],
		)

	def test_invoice_level_taxes_give_one_row_per_rate(self):
		# Tax only on the invoice (Purchase Taxes and Charges Template), items on one account
		self.assertEqual(
			sorted(self.rows(mixed_invoice())),
			[
				(KREDITOR, "3400", "H", "8", Decimal("107.00")),
				(KREDITOR, "3400", "H", "9", Decimal("59.50")),
			],
		)

	def test_invoice_level_taxes_net_basis(self):
		self.assertEqual(
			sorted(self.rows(mixed_invoice("ER-3"), basis="net")),
			[
				(KREDITOR, "3400", "H", "8", Decimal("100.00")),
				(KREDITOR, "3400", "H", "9", Decimal("50.00")),
			],
		)

	def test_ambiguous_template_bu_stays_empty(self):
		# Two templates use the 7 % account with different BU: no guess
		self.template_bu = {VST_7: {"8", "2"}, VST_19: {"9"}}
		self.assertEqual(
			sorted(row[3] for row in self.rows(mixed_invoice("ER-5"))),
			["", "9"],
		)

	def test_item_bu_wins_over_template_bu(self):
		voucher = mixed_invoice("ER-6")
		voucher["items"][0]["custom_bu_schlussel"] = "18"
		self.assertEqual(sorted(row[3] for row in self.rows(voucher)), ["18", "9"])

	def test_valuation_rows_are_not_tax(self):
		voucher = mixed_invoice("ER-7")
		voucher["taxes"].append(
			frappe._dict(
				account_head="Fracht - _TG",
				category="Valuation",
				item_wise_tax_detail=json.dumps({"PFLANZE": [10, 10.0], "TOPF": [10, 5.0]}),
			)
		)
		self.assertEqual(sorted(row[4] for row in self.rows(voucher)), [Decimal("59.50"), Decimal("107.00")])

	def test_no_warning_when_rows_add_up(self):
		self.assertEqual(get_invoice_total_gap_warnings(self.export_rows(mixed_invoice("ER-8"))), [])

	def test_item_without_account_is_reported(self):
		# The 19 % item has no DATEV account: its row is missing, the export says so
		voucher = mixed_invoice("ER-9")
		voucher["items"][1]["custom_datev_account_no"] = ""
		with patch(
			f"{DATEV_MODULE}.get_invoice_item_konto", side_effect=lambda vt, i, c: i.custom_datev_account_no
		):
			rows = self.export_rows(voucher)
		warnings = get_invoice_total_gap_warnings(rows)
		self.assertEqual(len(warnings), 1)
		self.assertIn("ER-9", warnings[0])

	def test_same_rate_items_still_sum(self):
		voucher = purchase_invoice(
			"ER-4",
			[item("PFLANZE", "100.00"), item("ERDE", "20.00")],
			[tax_row(VST_7, 7, {"PFLANZE": [7, 7.0], "ERDE": [7, 1.4]}, "8.40")],
			"128.40",
		)
		self.assertEqual(self.rows(voucher), [(KREDITOR, "3400", "H", "8", Decimal("128.40"))])

	def test_sales_invoice_with_invoice_level_taxes(self):
		ust_7, ust_19 = "3801 - Umsatzsteuer 7% - _TG", "3806 - Umsatzsteuer 19% - _TG"
		self.template_bu = {ust_7: {"2"}, ust_19: {"3"}}
		voucher = purchase_invoice(
			"RG-1",
			[item("PFLANZE", "100.00", konto="8300"), item("TOPF", "50.00", konto="8400")],
			[
				tax_row(ust_7, 7, {"PFLANZE": [7, 7.0], "TOPF": [0, 0]}, "7.00"),
				tax_row(ust_19, 19, {"PFLANZE": [0, 0], "TOPF": [19, 9.5]}, "9.50"),
			],
			"166.50",
		)
		rows = self.export({("Sales Invoice", "RG-1"): voucher}, invoice_amount_basis="gross")
		self.assertEqual(
			sorted((row[GEGENKONTO], row["BU-Schlüssel"], row[UMSATZ]) for row in rows),
			[("8300", "2", Decimal("107.00")), ("8400", "3", Decimal("59.50"))],
		)

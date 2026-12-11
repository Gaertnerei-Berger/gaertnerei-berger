# Copyright (c) 2026, Gaertnerei Berger and contributors
# For license information, please see license.txt

"""
Invoice orientation in the Buchungsstapel export (GitLab #97).

DATEV's S/H refers to Konto. Invoices put the Personenkonto on Konto, so a
normal invoice is Debitor Soll / Kreditor Haben; DATEV rejected the old
mixed rows with REW02890 because they read as Gutschriften.
"""

import json
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from gaertnerei_berger.gb_datev.report.datev.datev import (
	add_storno_rows,
	clear_faelligkeit_off_invoice_side,
	get_purchase_invoice_params,
	get_sales_invoice_params,
	keep_soll_haben_with_personenkonto,
	prepare_buchungsstapel_transactions,
)
from gaertnerei_berger.patches.post_model_sync import drop_invoice_account_mappings
from gaertnerei_berger.patches.post_model_sync.seed_datev_mapping_records import BUCHUNGSSTAPEL_REPORT

DATEV_MODULE = "gaertnerei_berger.gb_datev.report.datev.datev"
UMSATZ = "Umsatz (ohne Soll/Haben-Kz)"
SH = "Soll/Haben-Kennzeichen"
GEGENKONTO = "Gegenkonto (ohne BU-Schlüssel)"

DEBITOR = "10035"
KREDITOR = "70063"


def gl_row(voucher_type, voucher_no, party_type):
	return {
		UMSATZ: Decimal("100.00"),
		SH: "S",
		"Konto": "",
		GEGENKONTO: "",
		"BU-Schlüssel": "",
		"Belegdatum": "2026-12-01",
		"Belegfeld 1": voucher_no,
		"Buchungstext": "Test",
		"Beleginfo - Art 1": voucher_type,
		"Beleginfo - Inhalt 1": voucher_no,
		"Beleginfo - Art 3": party_type,
		"Beleginfo - Inhalt 3": "_Test Partei",
		# The GL query; the Mapping fills it from due_date
		"Fälligkeit": None,
	}


def invoice(voucher_no, item_konto, bu, sign=1, is_return=0, **fields):
	return frappe._dict(
		name=voucher_no,
		company="_Test GmbH",
		is_return=is_return,
		due_date="2026-12-31",
		custom_datev_account_no=fields.pop("header_konto", ""),
		items=[
			frappe._dict(
				custom_datev_account_no=item_konto, custom_bu_schlussel=bu, base_net_amount=100 * sign
			)
		],
		**fields,
	)


def mapping(*pairs):
	return [frappe._dict(map_to_field=field, map_to_column=column) for field, column in pairs]


# Mappings as found on the customer site: header (Personenkonto) on Konto,
# item account on Gegenkonto, plus the due date
LIVE_INVOICE_MAPPING = mapping(
	("custom_datev_account_no", "Konto"),
	("items.custom_datev_account_no", GEGENKONTO),
	("due_date", "Fälligkeit"),
)


class InvoiceExportCase(TestCase):
	def export(self, vouchers, mappings=None, query_due_date=None, debitor=DEBITOR, **filters):
		gl_rows = [
			gl_row(voucher_type, voucher.name, "Customer" if voucher_type == "Sales Invoice" else "Supplier")
			for (voucher_type, _), voucher in vouchers.items()
		]
		for row in gl_rows:
			row["Fälligkeit"] = query_due_date
		export_filters = {
			"company": "_Test GmbH",
			"against_account": "9090",
			"invoice_amount_basis": "net",
			**filters,
		}

		def party_number(party_type, **kwargs):
			return debitor if party_type == "Customer" else KREDITOR

		with (
			patch(f"{DATEV_MODULE}.get_transactions", return_value=gl_rows),
			patch(f"{DATEV_MODULE}.load_voucher_doc", side_effect=lambda vt, vn: vouchers.get((vt, vn))),
			patch(f"{DATEV_MODULE}.get_buchungsstapel_mappings", return_value=mappings or {}),
			patch(f"{DATEV_MODULE}.get_account_maps", return_value=({}, {})),
			patch(f"{DATEV_MODULE}.get_party_account_number", side_effect=party_number),
			patch(f"{DATEV_MODULE}.get_automatic_account_numbers", return_value=set()),
			patch(f"{DATEV_MODULE}.get_invoice_settlement_gegenkonto", return_value="1600"),
			patch(f"{DATEV_MODULE}.get_settings_bu_schluessel", return_value=""),
		):
			return prepare_buchungsstapel_transactions(export_filters)

	def summary(self, rows):
		return [(row["Konto"], row[GEGENKONTO], row[SH], row["BU-Schlüssel"]) for row in rows]


class TestInvoiceOrientation(InvoiceExportCase):
	def test_sales_invoice_debitor_soll(self):
		rows = self.export({("Sales Invoice", "RG-1"): invoice("RG-1", "8300", "")})
		self.assertEqual(self.summary(rows), [(DEBITOR, "8300", "S", "")])

	def test_purchase_invoice_kreditor_haben(self):
		rows = self.export({("Purchase Invoice", "ER-1"): invoice("ER-1", "3300", "8")})
		self.assertEqual(self.summary(rows), [(KREDITOR, "3300", "H", "8")])

	def test_returns_flip(self):
		rows = self.export(
			{
				("Sales Invoice", "RG-2"): invoice("RG-2", "8300", "", sign=-1, is_return=1),
				("Purchase Invoice", "ER-2"): invoice("ER-2", "3300", "8", sign=-1, is_return=1),
			}
		)
		self.assertEqual(
			sorted(self.summary(rows)),
			[(DEBITOR, "8300", "H", ""), (KREDITOR, "3300", "S", "8")],
		)

	def test_live_mapping_keeps_orientation(self):
		# Header account on Konto, items on Gegenkonto: the customer's live config.
		# Before #97 this produced Debitor Haben and DATEV rejected the due date.
		rows = self.export(
			{
				("Sales Invoice", "RG-3"): invoice("RG-3", "8300", "", header_konto="1400"),
				("Purchase Invoice", "ER-3"): invoice("ER-3", "3300", "8", header_konto="1600"),
			},
			mappings={
				"Sales Invoice": {"Both": LIVE_INVOICE_MAPPING},
				"Purchase Invoice": {"Both": LIVE_INVOICE_MAPPING},
			},
		)
		self.assertEqual(
			sorted(self.summary(rows)),
			[(DEBITOR, "8300", "S", ""), (KREDITOR, "3300", "H", "8")],
		)

	def test_swapping_mapping_cannot_move_invoice_accounts(self):
		rows = self.export(
			{("Sales Invoice", "RG-4"): invoice("RG-4", "8300", "", header_konto=DEBITOR)},
			mappings={
				"Sales Invoice": {
					"Both": mapping(
						("items.custom_datev_account_no", "Konto"),
						("custom_datev_account_no", GEGENKONTO),
					)
				}
			},
		)
		self.assertEqual(self.summary(rows), [(DEBITOR, "8300", "S", "")])


class TestFaelligkeit(InvoiceExportCase):
	def test_invoice_keeps_due_date_from_mapping(self):
		rows = self.export(
			{("Sales Invoice", "RG-5"): invoice("RG-5", "8300", "")},
			mappings={"Sales Invoice": {"Both": LIVE_INVOICE_MAPPING}},
		)
		self.assertEqual(str(rows[0]["Fälligkeit"]), "2026-12-31")

	def test_customer_without_debitor_number_gets_no_due_date(self):
		# No Debitor number: Konto falls back to the receivable account (GitLab #120)
		rows = self.export(
			{("Sales Invoice", "RG-260009"): invoice("RG-260009", "8300", "")},
			mappings={"Sales Invoice": {"Both": LIVE_INVOICE_MAPPING}},
			debitor="1410",
			account_number_length=4,
		)
		self.assertEqual(self.summary(rows), [("1410", "8300", "S", "")])
		self.assertIsNone(rows[0]["Fälligkeit"])

	def test_return_gets_no_due_date_from_mapping(self):
		rows = self.export(
			{
				("Sales Invoice", "RG-6"): invoice("RG-6", "8300", "", sign=-1, is_return=1),
				("Purchase Invoice", "ER-6"): invoice("ER-6", "3300", "8", sign=-1, is_return=1),
			},
			mappings={
				"Sales Invoice": {"Both": LIVE_INVOICE_MAPPING},
				"Purchase Invoice": {"Both": LIVE_INVOICE_MAPPING},
			},
		)
		self.assertEqual([row["Fälligkeit"] for row in rows], [None, None])

	def test_return_due_date_is_empty_in_query(self):
		for params in (get_sales_invoice_params, get_purchase_invoice_params):
			fields = params({})[0]
			self.assertIn("is_return = 1 THEN NULL", fields)

	def due_dates(self, rows):
		return [
			(row["Konto"], row[GEGENKONTO], row[SH], row["Fälligkeit"] and str(row["Fälligkeit"]))
			for row in rows
		]

	def test_negative_line_on_invoice_gets_no_due_date(self):
		purchase = invoice("ER-7", "3300", "8")
		purchase["items"].append(
			frappe._dict(custom_datev_account_no="3730", custom_bu_schlussel="8", base_net_amount=-20)
		)
		rows = self.export(
			{("Purchase Invoice", "ER-7"): purchase},
			mappings={"Purchase Invoice": {"Both": LIVE_INVOICE_MAPPING}},
		)
		self.assertEqual(
			self.due_dates(rows),
			[(KREDITOR, "3300", "H", "2026-12-31"), (KREDITOR, "3730", "S", None)],
		)

	def test_paid_and_written_off_rows_get_no_due_date(self):
		purchase = invoice(
			"ER-8",
			"3300",
			"8",
			is_paid=1,
			cash_bank_account="Kasse - T",
			base_paid_amount=90,
			write_off_account="Abschreibung - T",
			base_write_off_amount=10,
		)
		for mappings, query_due_date in (
			({"Purchase Invoice": {"Both": LIVE_INVOICE_MAPPING}}, None),
			(None, "2026-12-31"),
		):
			with self.subTest(from_mapping=bool(mappings)):
				rows = self.export(
					{("Purchase Invoice", "ER-8"): purchase},
					mappings=mappings,
					query_due_date=query_due_date,
				)
				self.assertEqual(
					self.due_dates(rows),
					[
						(KREDITOR, "3300", "H", "2026-12-31"),
						(KREDITOR, "1600", "S", None),
						(KREDITOR, "1600", "S", None),
					],
				)

	def test_storno_has_no_due_date(self):
		row = {
			SH: "S",
			"Konto": DEBITOR,
			GEGENKONTO: "8300",
			"Fälligkeit": "2026-12-31",
			"_datev_cancelled": True,
		}
		result = add_storno_rows([row], {"include_cancelled": 1, "storno_mode": "swap_soll_haben"})
		self.assertEqual(result[0]["Fälligkeit"], "2026-12-31")
		self.assertIsNone(result[1]["Fälligkeit"])
		self.assertEqual(result[1][SH], "H")


class TestClearFaelligkeitOffInvoiceSide(TestCase):
	def row(self, party_type, sh, party_column=None, party_no=DEBITOR, other_no="8300"):
		row = {SH: sh, "Beleginfo - Art 3": party_type, "Fälligkeit": "2026-12-31"}
		if party_column == GEGENKONTO:
			row["Konto"], row[GEGENKONTO] = other_no, party_no
		else:
			row["Konto"], row[GEGENKONTO] = party_no, other_no
		if party_column:
			row["_datev_party_column"] = party_column
		return row

	def kept(self, row, account_number_length=4):
		filters = {"account_number_length": account_number_length}
		return clear_faelligkeit_off_invoice_side([row], filters)[0]["Fälligkeit"] is not None

	def test_invoice_side_keeps_due_date(self):
		self.assertTrue(self.kept(self.row("Customer", "S")))
		self.assertTrue(self.kept(self.row("Supplier", "H")))

	def test_gutschrift_side_drops_due_date(self):
		# Raw GL rows (GL mirror) book the party account on Konto
		self.assertFalse(self.kept(self.row("Customer", "H")))
		self.assertFalse(self.kept(self.row("Supplier", "S")))

	def test_party_on_gegenkonto_reads_sh_the_other_way(self):
		self.assertTrue(self.kept(self.row("Supplier", "S", party_column=GEGENKONTO)))
		self.assertFalse(self.kept(self.row("Supplier", "H", party_column=GEGENKONTO)))

	def test_rows_without_customer_or_supplier_keep_due_date(self):
		self.assertTrue(self.kept(self.row(None, "S")))
		self.assertTrue(self.kept(self.row("Employee", "S")))
		# The Personenkonto may sit on either side
		self.assertTrue(self.kept(self.row(None, "S", party_no="8300", other_no=DEBITOR)))

	def test_sachkonto_drops_due_date(self):
		# REW02418: DATEV keeps open items on Personenkonten only (GitLab #120)
		self.assertFalse(self.kept(self.row("Customer", "S", party_no="1410")))
		self.assertFalse(self.kept(self.row("Supplier", "S", party_column=GEGENKONTO, party_no="1600")))
		self.assertFalse(self.kept(self.row(None, "S", party_no="1410")))

	def test_customer_is_judged_by_its_own_column(self):
		# Debitor number missing, but a Personenkonto on the other side is not the invoice party
		self.assertFalse(self.kept(self.row("Customer", "S", party_no="1410", other_no=KREDITOR)))

	def test_account_number_length_comes_from_settings(self):
		# A 5-digit Sachkontenlänge makes 10035 a Sachkonto
		self.assertFalse(self.kept(self.row("Customer", "S", party_no="10035"), account_number_length=5))


class TestKeepSollHabenWithPersonenkonto(TestCase):
	def journal_row(self, konto, gegenkonto, sh="H"):
		return {
			"Konto": konto,
			GEGENKONTO: gegenkonto,
			SH: sh,
			"_datev_party_no": DEBITOR,
			"_datev_party_column": GEGENKONTO,
		}

	def test_flips_when_mapping_moved_party_to_konto(self):
		row = self.journal_row(DEBITOR, "4300")
		keep_soll_haben_with_personenkonto([row])
		self.assertEqual(row[SH], "S")
		self.assertEqual(row["_datev_party_column"], "Konto")

	def test_keeps_when_party_stays(self):
		row = self.journal_row("4300", DEBITOR)
		keep_soll_haben_with_personenkonto([row])
		self.assertEqual(row[SH], "H")

	def test_keeps_when_party_is_gone(self):
		row = self.journal_row("4300", "9090")
		keep_soll_haben_with_personenkonto([row])
		self.assertEqual(row[SH], "H")

	def test_ignores_rows_without_party(self):
		row = {"Konto": "1800", GEGENKONTO: "1600", SH: "S"}
		keep_soll_haben_with_personenkonto([row])
		self.assertEqual(row[SH], "S")


class TestDropInvoiceAccountMappingsPatch(FrappeTestCase):
	def make_mapping(self, voucher_type, rows):
		name = f"{voucher_type} - Both"
		if frappe.db.exists("DATEV Mapping", name):
			frappe.delete_doc("DATEV Mapping", name, force=True)
		doc = frappe.new_doc("DATEV Mapping")
		doc.voucher_type = voucher_type
		doc.party_account_type = "Both"
		for field, column in rows:
			doc.append(
				"mapping_fields",
				{"report_type": BUCHUNGSSTAPEL_REPORT, "map_to_field": field, "map_to_column": column},
			)
		doc.insert(ignore_permissions=True)
		return doc.name

	def columns(self, name):
		return sorted(frappe.get_all("DATEV Mapping Field", filters={"parent": name}, pluck="map_to_column"))

	def test_keeps_only_metadata_rows(self):
		sales = self.make_mapping(
			"Sales Invoice",
			[
				("items.amount", UMSATZ),
				("custom_datev_account_no", "Konto"),
				("items.custom_datev_account_no", GEGENKONTO),
				("items.custom_bu_schlussel", "BU-Schlüssel"),
				("due_date", "Fälligkeit"),
			],
		)
		purchase = self.make_mapping(
			"Purchase Invoice",
			[
				("custom_datev_account_no", GEGENKONTO),
				("items.custom_datev_account_no", "Konto"),
				("bill_no", "Beleginfo - Inhalt 5"),
				("due_date", "Fälligkeit"),
			],
		)
		payment = self.make_mapping("Payment Entry", [("custom_datev_account_no", "Konto")])

		drop_invoice_account_mappings.execute()

		self.assertEqual(self.columns(sales), ["Fälligkeit"])
		self.assertEqual(self.columns(purchase), ["Beleginfo - Inhalt 5", "Fälligkeit"])
		self.assertEqual(self.columns(payment), ["Konto"])


class TestGrossRowsMatchGrandTotal(InvoiceExportCase):
	"""Gross rows add up to the invoice total, so Is Paid leaves no cent open (GitLab #123)."""

	VAT = "1576 - Vorsteuer 19% - _TG"

	def paid_invoice(self, voucher_no, nets, grand_total, sign=1, is_return=0, konto="4530"):
		items = [
			frappe._dict(
				custom_datev_account_no=konto,
				custom_bu_schlussel="9",
				item_tax_rate=json.dumps({self.VAT: 19}),
				base_net_amount=Decimal(net) * sign,
			)
			for net in nets
		]
		return frappe._dict(
			name=voucher_no,
			company="_Test GmbH",
			is_return=is_return,
			due_date="2026-01-08",
			items=items,
			taxes=[frappe._dict(account_head=self.VAT)],
			base_grand_total=Decimal(grand_total) * sign,
			is_paid=1,
			cash_bank_account="Kasse - _TG",
			base_paid_amount=Decimal(grand_total) * sign,
		)

	def amounts(self, rows):
		return [(row["Konto"], row[GEGENKONTO], row[SH], row[UMSATZ]) for row in rows]

	def test_is_paid_invoice_nets_to_zero(self):
		# 2 x 10,02 net: 11,92 + 11,92 gross per item, but ERPNext: 20,04 + 3,81 = 23,85
		voucher = self.paid_invoice("ER-123", ["10.02", "10.02"], "23.85")
		rows = self.export({("Purchase Invoice", "ER-123"): voucher}, invoice_amount_basis="gross")
		self.assertEqual(
			self.amounts(rows),
			[(KREDITOR, "4530", "H", Decimal("23.85")), (KREDITOR, "1600", "S", Decimal("23.85"))],
		)

	def test_gap_goes_to_largest_row(self):
		voucher = self.paid_invoice("ER-124", ["10.02", "10.02"], "35.75")
		voucher["items"].append(
			frappe._dict(
				custom_datev_account_no="4805",
				custom_bu_schlussel="9",
				item_tax_rate=json.dumps({self.VAT: 19}),
				base_net_amount=Decimal("10.00"),
			)
		)
		rows = self.export({("Purchase Invoice", "ER-124"): voucher}, invoice_amount_basis="gross")
		# 23,84 + 11,90 = 35,74; the cent goes to 4530, the larger row
		self.assertEqual(
			[row[UMSATZ] for row in rows[:2]],
			[Decimal("23.85"), Decimal("11.90")],
		)

	def test_return_matches_negative_grand_total(self):
		voucher = self.paid_invoice("ER-125", ["10.02", "10.02"], "23.85", sign=-1, is_return=1)
		rows = self.export({("Purchase Invoice", "ER-125"): voucher}, invoice_amount_basis="gross")
		self.assertEqual(rows[0][SH], "S")
		self.assertEqual(rows[0][UMSATZ], Decimal("23.85"))

	def test_return_with_two_lines_on_one_account_adds_up(self):
		# Both lines negative: -11,92 + -11,92, not -11,92 + 11,92 = 0
		voucher = self.paid_invoice("ER-128", ["10.02", "10.02"], "23.85", sign=-1, is_return=1)
		rows = self.export({("Purchase Invoice", "ER-128"): voucher}, invoice_amount_basis="net")
		self.assertEqual((rows[0][SH], rows[0][UMSATZ]), ("S", Decimal("20.04")))

	def test_large_gap_is_left_alone(self):
		# A charge without item account is no rounding difference
		voucher = self.paid_invoice("ER-126", ["10.02", "10.02"], "30.00")
		rows = self.export({("Purchase Invoice", "ER-126"): voucher}, invoice_amount_basis="gross")
		self.assertEqual(rows[0][UMSATZ], Decimal("23.84"))

	def test_net_basis_is_unchanged(self):
		voucher = self.paid_invoice("ER-127", ["10.02", "10.02"], "23.85")
		rows = self.export({("Purchase Invoice", "ER-127"): voucher}, invoice_amount_basis="net")
		self.assertEqual(rows[0][UMSATZ], Decimal("20.04"))

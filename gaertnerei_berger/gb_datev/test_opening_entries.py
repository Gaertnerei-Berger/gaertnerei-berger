# Copyright (c) 2026, Gaertnerei Berger and contributors
# For license information, please see license.txt

"""DATEV Settings "Opening Entries": leave opening bookings out (GitLab #122)."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import today

from gaertnerei_berger.gb_datev.report.datev import datev


class TestOpeningEntries(FrappeTestCase):
	def test_export_is_the_default(self):
		self.assertEqual(datev.get_opening_entries_filter({}), "")
		self.assertEqual(datev.get_opening_entries_filter({"opening_entries": "export"}), "")

	def test_leave_out_filters_both_kinds(self):
		sql = datev.get_opening_entries_filter({"opening_entries": "leave_out"})
		self.assertIn("IFNULL(gl.is_opening, 'No') != 'Yes'", sql)
		self.assertIn("'Opening Entry'", sql)

	def test_opening_journal_entry_is_left_out(self):
		"""An Opening Entry JE (like ACC-JV-2026-00013 on production) leaves the export."""
		company = frappe.get_all("Company", pluck="name", limit=1)[0]
		accounts = frappe.get_all(
			"Account",
			filters={
				"company": company,
				"is_group": 0,
				"account_type": ["not in", ["Receivable", "Payable", "Stock", "Bank", "Cash"]],
				"root_type": ["in", ["Asset", "Liability"]],
			},
			pluck="name",
			limit=2,
		)
		je = frappe.get_doc(
			{
				"doctype": "Journal Entry",
				"voucher_type": "Opening Entry",
				"is_opening": "Yes",
				"company": company,
				"posting_date": today(),
				"accounts": [
					{"account": accounts[0], "debit_in_account_currency": 10},
					{"account": accounts[1], "credit_in_account_currency": 10},
				],
			}
		).insert()
		je.submit()

		def voucher_nos(setting):
			filters = frappe._dict(
				company=company,
				from_date=today(),
				to_date=today(),
				against_account="9000",
				opening_account="9000",
				opening_entries=setting,
			)
			return {row["Beleginfo - Inhalt 1"] for row in datev.run_query(filters, "", "", "", as_dict=1)}

		self.assertIn(je.name, voucher_nos("export"))
		self.assertNotIn(je.name, voucher_nos("leave_out"))

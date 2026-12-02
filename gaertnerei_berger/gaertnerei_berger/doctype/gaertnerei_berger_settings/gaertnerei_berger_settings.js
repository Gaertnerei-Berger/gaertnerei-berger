// Copyright (c) 2026, Gaertnerei Berger and contributors
// For license information, please see license.txt

// One-time DATEV backfills for Sales Invoices (GitLab #96), Purchase Invoices (GitLab #84) and
// Journal Entries (GitLab #118).
// This script only handles the look of the buttons; the "runs only once" rule is enforced on
// the server.

const BACKFILL_METHOD_PATH =
	"gaertnerei_berger.gaertnerei_berger.doctype.gaertnerei_berger_settings.gaertnerei_berger_settings";

const BACKFILLS = {
	si: {
		method: "run_sales_invoice_datev_backfill",
		run_label: () => __("Run once: Fill DATEV fields on Sales Invoices"),
		title: () => __("Fill DATEV fields on Sales Invoices"),
		info: () =>
			__(
				"Fills the empty DATEV fields of all existing Sales Invoices from their current sources: Account No (from Debit To), item Account No (from Income Account) and item BU-Schlüssel (from Item Tax Template)."
			),
		done_alert: (on, by) =>
			__(
				"Sales Invoice DATEV backfill was executed on {0} by {1}. This operation cannot be run again.",
				[on, by]
			),
		pending_alert: () =>
			__("One-time operation pending: DATEV fields on Sales Invoices have not been filled yet."),
		confirm: () =>
			__(
				"<p><b>This is a one-time operation.</b> It can be executed only once and cannot be undone.</p><p>It fills empty DATEV fields (Account No, BU-Schlüssel) on all Sales Invoices. Existing values are kept. No timestamps, amounts, taxes or GL entries are changed.</p><p>Do you want to run it now?</p>"
			),
		freeze: () => __("Filling DATEV fields on Sales Invoices..."),
	},
	pi: {
		method: "run_purchase_invoice_datev_backfill",
		run_label: () => __("Run once: Fill DATEV fields on Purchase Invoices"),
		title: () => __("Fill DATEV fields on Purchase Invoices"),
		info: () =>
			__(
				"Sets the selected Item Tax Template on items of submitted and cancelled Purchase Invoices that have none. Then fills the empty DATEV fields of all existing Purchase Invoices: Account No (from Credit To), item Account No (from Expense Account) and item BU-Schlüssel (from Item Tax Template)."
			),
		done_alert: (on, by) =>
			__(
				"Purchase Invoice DATEV backfill was executed on {0} by {1}. This operation cannot be run again.",
				[on, by]
			),
		pending_alert: () =>
			__("One-time operation pending: DATEV fields on Purchase Invoices have not been filled yet."),
		confirm: () =>
			__(
				"<p><b>This is a one-time operation.</b> It can be executed only once and cannot be undone.</p><p>It sets the selected Item Tax Template on Purchase Invoice items without one, and fills empty DATEV fields (Account No, BU-Schlüssel) on all Purchase Invoices. Existing values are kept. No timestamps, amounts, taxes or GL entries are changed.</p><p>Do you want to run it now?</p>"
			),
		freeze: () => __("Filling DATEV fields on Purchase Invoices..."),
	},
	je: {
		method: "run_journal_entry_datev_backfill",
		run_label: () => __("Run once: Fill DATEV fields on Journal Entries"),
		title: () => __("Fill DATEV fields on Journal Entries"),
		info: () =>
			__(
				"Fills the empty DATEV fields of submitted and cancelled Journal Entries: row Account No (from the account), row BU-Schlüssel (from the row's Item Tax Template, else from the table per account combination) and the header Account No (from the Debitor/Kreditor number, else as set below). First load the account combinations, review and fill the tables, save, then run."
			),
		done_alert: (on, by) =>
			__(
				"Journal Entry DATEV backfill was executed on {0} by {1}. This operation cannot be run again.",
				[on, by]
			),
		pending_alert: () =>
			__("One-time operation pending: DATEV fields on Journal Entries have not been filled yet."),
		confirm: () =>
			__(
				"<p><b>This is a one-time operation.</b> It can be executed only once and cannot be undone.</p><p>It fills empty DATEV fields (Account No, BU-Schlüssel) on all submitted and cancelled Journal Entries, using the tables as they are saved now. Existing values are kept. No accounts, amounts, rows, Item Tax Templates, timestamps or GL entries are changed.</p><p>Do you want to run it now?</p>"
			),
		freeze: () => __("Filling DATEV fields on Journal Entries..."),
	},
};

frappe.ui.form.on("Gaertnerei Berger Settings", {
	refresh(frm) {
		// The form has one headline: show a pending backfill first, else the last executed one.
		const alerts = [];
		for (const [key, backfill] of Object.entries(BACKFILLS)) {
			render_backfill(frm, key, backfill, alerts);
		}
		const pending = alerts.find((alert) => alert.color === "orange");
		const alert = pending || alerts[alerts.length - 1];
		frm.dashboard.set_headline_alert(alert.text, alert.color);

		// Rows come only from "Load account combinations".
		for (const table of ["je_bu_combinations", "je_header_blanks"]) {
			frm.set_df_property(table, "cannot_delete_rows", 1);
		}
	},

	load_je_datev_backfill(frm) {
		if (frm.is_dirty()) {
			frappe.msgprint(__("Please save the settings first."));
			return;
		}
		frappe.call({
			method: `${BACKFILL_METHOD_PATH}.load_journal_entry_datev_backfill`,
			freeze: true,
			freeze_message: __("Loading account combinations..."),
			callback(r) {
				const counts = r.message || {};
				frappe.show_alert({
					message: __("{0} account combinations and {1} parties without Account No loaded.", [
						cint(counts.combinations),
						cint(counts.header_blanks),
					]),
					indicator: "green",
				});
				frm.reload_doc();
			},
		});
	},

	run_si_datev_backfill(frm) {
		run_backfill(frm, "si");
	},

	run_pi_datev_backfill(frm) {
		if (!frm.doc.pi_item_tax_template) {
			frappe.msgprint(
				__(
					"Select the Item Tax Template for Purchase Invoice items without one, and save, before running."
				)
			);
			return;
		}
		run_backfill(frm, "pi");
	},

	run_je_datev_backfill(frm) {
		if (!frm.doc.je_datev_backfill_loaded_on) {
			frappe.msgprint(__("Load the account combinations and review them before running."));
			return;
		}
		run_backfill(frm, "je");
	},
});

function render_backfill(frm, key, backfill, alerts) {
	// Rendered here instead of in the HTML field's options, because Frappe does not translate
	// static HTML field content.
	frm.get_field(`${key}_datev_backfill_info`).$wrapper.html(`
		<div class="text-muted small">
			<p><b>${backfill.title()}</b></p>
			<p>${backfill.info()}</p>
			<ul>
				<li>${__("This is a one-time operation. It can be executed only once and cannot be undone.")}</li>
				<li>${__("Only empty fields are filled. Existing values are kept.")}</li>
				<li>${__("No timestamps, amounts, taxes or GL entries are changed.")}</li>
			</ul>
		</div>
	`);

	const done = frm.doc[`${key}_datev_backfill_done`];
	const button_field = `run_${key}_datev_backfill`;
	// Set the label through the field definition: the Button control rewrites its text
	// from df.label on every refresh, so a direct .text() change would not stick.
	frm.set_df_property(
		button_field,
		"label",
		done ? __("Already executed (one-time operation)") : backfill.run_label()
	);

	const $button = frm.get_field(button_field).$input;
	if ($button) {
		$button.prop("disabled", !!done).toggleClass("btn-warning", !done).toggleClass("btn-default", !!done);
	}

	alerts.push(
		done
			? {
					color: "green",
					text: backfill.done_alert(
						frappe.datetime.str_to_user(frm.doc[`${key}_datev_backfill_on`]),
						frappe.utils.escape_html(frm.doc[`${key}_datev_backfill_by`] || "")
					),
				}
			: { color: "orange", text: backfill.pending_alert() }
	);
}

function run_backfill(frm, key) {
	if (frm.doc[`${key}_datev_backfill_done`]) return;
	if (frm.is_dirty()) {
		frappe.msgprint(__("Please save the settings first."));
		return;
	}

	const backfill = BACKFILLS[key];
	frappe.confirm(backfill.confirm(), () => {
		frappe.call({
			method: `${BACKFILL_METHOD_PATH}.${backfill.method}`,
			freeze: true,
			freeze_message: backfill.freeze(),
			callback(r) {
				const lines = Object.entries(r.message || {}).map(
					([label, count]) => `${__(label)}: <b>${cint(count)}</b>`
				);
				frappe.msgprint({
					title: __("DATEV fields filled"),
					indicator: "green",
					message: lines.join("<br>"),
				});
				frm.reload_doc();
			},
		});
	});
}

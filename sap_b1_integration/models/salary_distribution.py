from odoo import _, api, fields, models
from odoo.exceptions import UserError


class SalaryDistribution(models.Model):
    _inherit = "salary.distribution"

    sap_posting_date = fields.Date(
        string="SAP Posting Date",
        help="Posting date of the journal entries in SAP. Empty: the last day of the payslip batch.",
    )
    sap_entry_ids = fields.One2many("sap.b1.journal.entry", "distribution_id", string="SAP Journal Entries")
    sap_entry_count = fields.Integer(compute="_compute_sap_entry_count")
    sap_status = fields.Selection(
        [("not_posted", "Not Posted"), ("partial", "Partially Posted"), ("error", "Error"), ("posted", "Posted")],
        string="SAP Status",
        compute="_compute_sap_status",
        store=True,
    )

    def _compute_sap_entry_count(self):
        for rec in self:
            rec.sap_entry_count = len(rec.sap_entry_ids)

    @api.depends("sap_entry_ids.state")
    def _compute_sap_status(self):
        for rec in self:
            states = set(rec.sap_entry_ids.mapped("state"))
            if not states:
                rec.sap_status = "not_posted"
            elif states == {"posted"}:
                rec.sap_status = "posted"
            elif "error" in states:
                rec.sap_status = "error"
            elif "posted" in states:
                rec.sap_status = "partial"
            else:
                rec.sap_status = "not_posted"

    def _prepare_sap_entries(self):
        """One SAP journal entry per salary rule, like the accounting sheet."""
        self.ensure_one()
        existing = self.sap_entry_ids.salary_rule_id
        vals_list = []
        rules = self.journal_line_ids.salary_rule_id
        for sequence, rule in enumerate(rules, start=1):
            if rule in existing:
                continue
            lines = self.journal_line_ids.filtered(lambda l: l.salary_rule_id == rule)
            vals_list.append({
                "distribution_id": self.id,
                "salary_rule_id": rule.id,
                **self._sap_document_vals(rule),
                "sequence": sequence,
                "posting_date": self.sap_posting_date or self.date_end,
                "memo": lines[:1].remarks,
                "amount": sum(lines.mapped("debit")),
                "reference": "OD-SD%s-R%s" % (self.id, rule.id),
            })
        return self.env["sap.b1.journal.entry"].create(vals_list)

    @api.model
    def _sap_document_vals(self, rule):
        """AP invoice of the supplier or journal voucher, from the salary rule."""
        if rule.dist_ap_invoice:
            return {"doc_type": "ap_invoice", "supplier_code": (rule.dist_supplier_code or "").strip()}
        return {"doc_type": "voucher", "supplier_code": False}

    def action_post_to_sap(self):
        self.ensure_one()
        if self.state != "validated":
            raise UserError(_("Validate the distribution before posting it to SAP."))
        self._prepare_sap_entries()
        entries = self.sap_entry_ids.filtered(lambda e: e.state != "posted")
        if not entries:
            raise UserError(_("All the journal entries of this distribution are already posted to SAP."))
        # an account fixed on the salary rule after a failed attempt is taken into account
        self._refresh_journal_accounts(entries.salary_rule_id)
        # posting date / document type may have been changed after a failed attempt
        entries.write({"posting_date": self.sap_posting_date or self.date_end})
        for entry in entries:
            entry.write(self._sap_document_vals(entry.salary_rule_id))
        return entries.action_post()

    def _refresh_journal_accounts(self, rules):
        for line in self.journal_line_ids.filtered(lambda l: l.salary_rule_id in rules):
            rule = line.salary_rule_id
            if line.special_side:
                vals = self._account_vals(*rule._get_distribution_special_account(line.special_side), line.gl_name)
            elif line.is_payable:
                vals = self._account_vals(*rule._get_distribution_payable_account(), line.gl_name)
            else:
                vals = self._account_vals(*rule._get_distribution_account(line.department_id), line.gl_name)
            line.write({key: vals[key] for key in ("gl_code", "sys_code", "missing_account")})

    def action_reset_draft(self):
        if any(entry.state == "posted" for entry in self.sap_entry_ids):
            raise UserError(_("Journal entries of this distribution are already posted to SAP B1. "
                              "Cancel them in SAP first; a posted distribution cannot be reset."))
        self.sap_entry_ids.unlink()
        return super().action_reset_draft()

    def action_open_sap_entries(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id("sap_b1_integration.action_sap_journal_entry")
        action["domain"] = [("distribution_id", "=", self.id)]
        action["context"] = {"default_distribution_id": self.id}
        return action

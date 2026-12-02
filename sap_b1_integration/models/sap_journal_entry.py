from odoo import _, api, fields, models
from odoo.exceptions import UserError

# SAP B1 field lengths (OJDT / JDT1)
MEMO_SIZE = 50
REFERENCE_SIZE = 100
REFERENCE3_SIZE = 27


class SapJournalEntry(models.Model):
    _name = "sap.b1.journal.entry"
    _description = "SAP B1 Journal Entry"
    _inherit = ["mail.thread"]
    _order = "distribution_id desc, sequence, id"

    name = fields.Char(compute="_compute_name", store=True)
    sequence = fields.Integer()
    distribution_id = fields.Many2one(
        "salary.distribution", string="Distribution", required=True, ondelete="restrict", index=True
    )
    salary_rule_id = fields.Many2one("hr.salary.rule", string="Salary Rule", required=True)
    connection_id = fields.Many2one("sap.b1.connection", string="SAP Login")
    company_id = fields.Many2one(related="distribution_id.company_id", store=True)
    currency_id = fields.Many2one(related="distribution_id.currency_id")
    posting_date = fields.Date(required=True)
    memo = fields.Char(help="Journal entry memo (Remarks), max 50 characters in SAP.")
    reference = fields.Char(string="Odoo Key", required=True, index=True,
                            help="Unique key sent as Reference3, used to never post the same entry twice.")
    amount = fields.Monetary(string="Total Debit")
    state = fields.Selection(
        [("to_post", "To Post"), ("posted", "Posted"), ("error", "Error")],
        default="to_post",
        required=True,
        tracking=True,
    )
    sap_jdt_num = fields.Char(string="SAP Transaction No.", tracking=True, help="JdtNum of the journal entry in SAP.")
    sap_number = fields.Char(string="SAP Number")
    posted_date = fields.Datetime(readonly=True)
    error_message = fields.Text()
    log_ids = fields.Many2many("sap.b1.api.log", compute="_compute_log_ids", string="API Logs")
    line_ids = fields.Many2many("salary.distribution.journal", compute="_compute_line_ids", string="Lines")
    payload_preview = fields.Text(string="JSON to SAP", compute="_compute_payload_preview")

    _sql_constraints = [
        ("reference_uniq", "UNIQUE(reference)", "This journal entry already exists."),
    ]

    @api.depends("distribution_id.name", "salary_rule_id.name")
    def _compute_name(self):
        for entry in self:
            entry.name = "%s - %s" % (entry.distribution_id.name or "", entry.salary_rule_id.name or "")

    def _compute_log_ids(self):
        Log = self.env["sap.b1.api.log"]
        for entry in self:
            entry.log_ids = Log.search([("res_model", "=", self._name), ("res_id", "=", entry.id)])

    @api.depends("distribution_id.journal_line_ids", "salary_rule_id")
    def _compute_line_ids(self):
        for entry in self:
            entry.line_ids = entry.distribution_id.journal_line_ids.filtered(
                lambda l: l.salary_rule_id == entry.salary_rule_id)

    @api.depends("line_ids", "posting_date", "memo", "connection_id")
    def _compute_payload_preview(self):
        Log = self.env["sap.b1.api.log"]
        for entry in self:
            try:
                entry.payload_preview = Log._json(entry._prepare_payload())
            except UserError as e:
                entry.payload_preview = e.args[0]

    # ------------------------------------------------------------------
    # Payload
    # ------------------------------------------------------------------
    def _prepare_payload(self):
        self.ensure_one()
        connection = self.connection_id or self.env["sap.b1.connection"].search(
            [("company_id", "=", self.company_id.id)], limit=1)
        if not connection:
            raise UserError(_("No active SAP B1 login is configured."))
        lines = []
        for line in self.line_ids:
            if line.missing_account:
                raise UserError(_("%(entry)s: the line %(line)s has no GL Account Code or SYS Code.",
                                  entry=self.name, line=line.gl_name))
            vals = {
                "AccountCode": line.sys_code,
                "Debit": round(line.debit, 2),
                "Credit": round(line.credit, 2),
                "LineMemo": (line.gl_name or "")[:MEMO_SIZE],
            }
            if connection.send_project and line.project_code:
                vals["ProjectCode"] = line.project_code
            if connection.sbu_field != "none" and line.sbu_code:
                vals[connection.sbu_field] = line.sbu_code
            lines.append(vals)
        if not lines:
            raise UserError(_("%s has no journal line.", self.name))
        date = fields.Date.to_string(self.posting_date)
        return {
            "ReferenceDate": date,
            "DueDate": date,
            "TaxDate": date,
            "Memo": (self.memo or "")[:MEMO_SIZE],
            "Reference": (self.distribution_id.name or "")[:REFERENCE_SIZE],
            "Reference2": (self.salary_rule_id.code or "")[:REFERENCE_SIZE],
            "Reference3": self.reference[:REFERENCE3_SIZE],
            "JournalEntryLines": lines,
        }

    # ------------------------------------------------------------------
    # Posting
    # ------------------------------------------------------------------
    def _find_in_sap(self):
        """Return the SAP journal entry already created for this key (lost answer, double click ...)."""
        self.ensure_one()
        result = self.connection_id._request(
            "JournalEntries?$select=JdtNum,Number&$filter=Reference3 eq '%s'" % self.reference,
            "GET", res_model=self._name, res_id=self.id, note=_("Duplicate check"),
        )
        if result["ok"] and isinstance(result["data"], dict) and result["data"].get("value"):
            return result["data"]["value"][0]
        return None

    def _post(self):
        for entry in self.filtered(lambda e: e.state != "posted"):
            entry.connection_id = entry.connection_id or self.env["sap.b1.connection"]._get_default(entry.company_id)
            try:
                payload = entry._prepare_payload()
            except UserError as e:
                entry.write({"state": "error", "error_message": e.args[0]})
                continue
            existing = entry._find_in_sap()
            if existing:
                entry._set_posted(existing, _("Already in SAP, linked without posting again."))
                continue
            result = entry.connection_id._request(
                "JournalEntries", "POST", payload, res_model=entry._name, res_id=entry.id,
                note=entry.name,
            )
            if result["ok"]:
                entry._set_posted(result["data"] or {})
            else:
                entry.write({"state": "error", "error_message": result.get("error")})
                entry.message_post(body=_("SAP posting failed: %s", result.get("error")))

    def _set_posted(self, data, note=None):
        self.write({
            "state": "posted",
            "sap_jdt_num": str(data.get("JdtNum") or ""),
            "sap_number": str(data.get("Number") or ""),
            "posted_date": fields.Datetime.now(),
            "error_message": False,
        })
        self.message_post(body=note or _("Posted to SAP B1, transaction %s.", self.sap_jdt_num))

    def action_post(self):
        self._post()
        return self._notify_result()

    def _notify_result(self):
        posted = self.filtered(lambda e: e.state == "posted")
        failed = self - posted
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "warning" if failed else "success",
                "title": _("SAP B1 posting"),
                "message": _("%(posted)s journal entries posted, %(failed)s failed.",
                             posted=len(posted), failed=len(failed)),
                "sticky": bool(failed),
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def unlink(self):
        if any(entry.state == "posted" for entry in self):
            raise UserError(_("A journal entry posted to SAP cannot be deleted."))
        return super().unlink()

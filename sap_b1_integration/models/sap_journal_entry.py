from odoo import _, api, fields, models
from odoo.exceptions import UserError

# SAP B1 field lengths (OJDT / JDT1, OPCH / PCH1)
MEMO_SIZE = 50
REFERENCE_SIZE = 100
REFERENCE3_SIZE = 27
COMMENTS_SIZE = 254
NUM_AT_CARD_SIZE = 100
ITEM_DESCRIPTION_SIZE = 100

DOC_TYPES = [("voucher", "Journal Voucher"), ("ap_invoice", "AP Invoice Draft")]
AP_INVOICE_OBJECT = "18"  # oPurchaseInvoices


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
    doc_type = fields.Selection(DOC_TYPES, string="SAP Document", default="voucher", required=True,
                                help="Journal Voucher (JournalVouchersService_Add) or AP invoice draft (Drafts, DocObjectCode 18), "
        "posted manually by the SAP team.")
    supplier_code = fields.Char(string="Supplier Code", help="SAP B1 business partner code of the AP invoice.")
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
    sap_jdt_num = fields.Char(string="SAP Doc Entry", tracking=True,
                              help="DocEntry of the AP invoice draft in SAP (journal vouchers return no number).")
    sap_number = fields.Char(string="SAP Doc Number", help="DocNum of the AP invoice draft in SAP.")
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
    def _get_connection(self):
        self.ensure_one()
        connection = self.connection_id or self.env["sap.b1.connection"].search(
            [("company_id", "=", self.company_id.id)], limit=1)
        if not connection:
            raise UserError(_("No active SAP B1 login is configured."))
        return connection

    def _check_lines(self):
        self.ensure_one()
        for line in self.line_ids:
            if line.missing_account:
                raise UserError(_("%(entry)s: the line %(line)s has no GL Account Code or SYS Code.",
                                  entry=self.name, line=line.gl_name))
        if not self.line_ids:
            raise UserError(_("%s has no journal line.", self.name))

    def _dimension_vals(self, connection, line):
        vals = {}
        if connection.send_project and line.project_code:
            vals["ProjectCode"] = line.project_code
        if connection.sbu_field != "none" and line.sbu_code:
            vals[connection.sbu_field] = line.sbu_code
        return vals

    def _prepare_payload(self):
        self.ensure_one()
        connection = self._get_connection()
        self._check_lines()
        if self.doc_type == "ap_invoice":
            return self._prepare_ap_invoice_payload(connection)
        return self._prepare_voucher_payload(connection)

    def _prepare_voucher_payload(self, connection):
        """JournalVouchersService_Add: the journal entry is added as a journal voucher in SAP."""
        lines = []
        for line in self.line_ids:
            lines.append({
                "AccountCode": line.sys_code,
                "Debit": round(line.debit, 2),
                "Credit": round(line.credit, 2),
                "LineMemo": (line.gl_name or "")[:MEMO_SIZE],
                **self._dimension_vals(connection, line),
            })
        date = fields.Date.to_string(self.posting_date)
        return {"JournalVoucher": {"JournalEntry": {
            "ReferenceDate": date,
            "DueDate": date,
            "TaxDate": date,
            "Memo": (self.memo or "")[:MEMO_SIZE],
            "Reference": (self.distribution_id.name or "")[:REFERENCE_SIZE],
            "Reference2": (self.salary_rule_id.code or "")[:REFERENCE_SIZE],
            "Reference3": self.reference[:REFERENCE3_SIZE],
            "JournalEntryLines": lines,
        }}}

    def _prepare_ap_invoice_payload(self, connection):
        """AP invoice draft (Drafts, DocObjectCode 18, service type), posted manually by the SAP team:
        one document line per journal line except the payable side, which SAP replaces by the supplier account."""
        if not (self.supplier_code or "").strip():
            raise UserError(_("%s is an AP invoice without Supplier Code.", self.name))
        lines = []
        for line in self.line_ids.filtered(lambda l: not l.is_payable and l.special_side != "credit"):
            vals = {
                "AccountCode": line.sys_code,
                # service documents take the amount from LineTotal (Price is ignored, no quantity)
                "LineTotal": round(line.debit - line.credit, 2),
                "ItemDescription": (line.gl_name or "")[:ITEM_DESCRIPTION_SIZE],
                **self._dimension_vals(connection, line),
            }
            if (connection.ap_vat_group or "").strip():
                vals["VatGroup"] = connection.ap_vat_group.strip()
            lines.append(vals)
        if not lines:
            raise UserError(_("%s has no AP invoice line.", self.name))
        date = fields.Date.to_string(self.posting_date)
        return {
            "CardCode": self.supplier_code.strip(),
            "DocObjectCode": AP_INVOICE_OBJECT,
            "DocType": "dDocument_Service",
            "DocDate": date,
            "DocDueDate": date,
            "TaxDate": date,
            "NumAtCard": self.reference[:NUM_AT_CARD_SIZE],
            "Comments": ("%s - %s" % (self.distribution_id.name or "", self.memo or ""))[:COMMENTS_SIZE],
            "DocumentLines": lines,
        }

    # ------------------------------------------------------------------
    # Posting
    # ------------------------------------------------------------------
    def _sap_search(self, endpoint):
        result = self.connection_id._request(
            endpoint, "GET", res_model=self._name, res_id=self.id, note=_("Duplicate check"))
        if result["ok"] and isinstance(result["data"], dict) and result["data"].get("value"):
            return result["data"]["value"][0]
        return None

    def _find_in_sap(self):
        """Return the SAP document already created for this Odoo key (lost answer, posted twice ...).
        - AP invoice: a draft with this key (NumAtCard), or the AP invoice the SAP team posted from it
          (not cancelled).
        - Journal voucher: the journal entry the SAP team posted from it (Reference3). A voucher that is not
          posted yet cannot be searched in the Service Layer."""
        self.ensure_one()
        key = self.reference.replace("'", "''")
        if self.doc_type == "ap_invoice":
            return (self._sap_search("Drafts?$select=DocEntry,DocNum&$filter=NumAtCard eq '%s'" % key)
                    or self._sap_search("PurchaseInvoices?$select=DocEntry,DocNum&$filter=NumAtCard eq '%s' "
                                        "and Cancelled eq 'tNO'" % key))
        return self._sap_search("JournalEntries?$select=JdtNum,Number&$filter=Reference3 eq '%s'"
                                % key[:REFERENCE3_SIZE])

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
            endpoint = "Drafts" if entry.doc_type == "ap_invoice" else "JournalVouchersService_Add"
            result = entry.connection_id._request(
                endpoint, "POST", payload, res_model=entry._name, res_id=entry.id, note=entry.name,
            )
            if result["ok"]:
                entry._set_posted(result["data"] or {})
            else:
                error = result.get("error") or ""
                if not result.get("status_code"):
                    # no answer from SAP: the document may have been created anyway
                    error = _("%s\nSAP did not answer: check in SAP that the document was not created "
                              "before posting again.", error)
                entry.write({"state": "error", "error_message": error})
                entry.message_post(body=_("SAP posting failed: %s", error))

    def _set_posted(self, data, note=None):
        data = data if isinstance(data, dict) else {}
        self.write({
            "state": "posted",
            "sap_jdt_num": str(data.get("DocEntry") or data.get("JdtNum") or ""),
            "sap_number": str(data.get("DocNum") or data.get("Number") or ""),
            "posted_date": fields.Datetime.now(),
            "error_message": False,
        })
        if note:
            body = note
        elif self.doc_type == "ap_invoice":
            body = _("AP invoice draft created in SAP B1 (draft %s), to be posted by the SAP team.",
                     self.sap_number or self.sap_jdt_num)
        else:
            body = _("Journal voucher added in SAP B1.")
        self.message_post(body=body)

    def action_post(self):
        self._post()
        return self._notify_result()

    def action_reset_to_post(self):
        """Post again a document cancelled in SAP (e.g. posted with a wrong amount)."""
        for entry in self.filtered(lambda e: e.state == "posted"):
            entry.message_post(body=_("Reset to post again (SAP document %s was cancelled in SAP).",
                                      entry.sap_number or entry.sap_jdt_num or "-"))
            entry.write({"state": "to_post", "sap_jdt_num": False, "sap_number": False, "posted_date": False})
        return True

    def _notify_result(self):
        posted = self.filtered(lambda e: e.state == "posted")
        failed = self - posted
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "warning" if failed else "success",
                "title": _("SAP B1 posting"),
                "message": _("%(posted)s documents posted, %(failed)s failed.",
                             posted=len(posted), failed=len(failed)),
                "sticky": bool(failed),
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def unlink(self):
        if any(entry.state == "posted" for entry in self):
            raise UserError(_("A journal entry posted to SAP cannot be deleted."))
        return super().unlink()

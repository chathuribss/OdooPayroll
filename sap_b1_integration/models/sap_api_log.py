import json

from odoo import _, api, fields, models


class SapApiLog(models.Model):
    _name = "sap.b1.api.log"
    _description = "SAP B1 API Log"
    _order = "request_date desc, id desc"
    _rec_name = "endpoint"

    connection_id = fields.Many2one("sap.b1.connection", string="SAP Login", ondelete="set null")
    endpoint = fields.Char(required=True)
    method = fields.Selection(
        [("GET", "GET"), ("POST", "POST"), ("PATCH", "PATCH"), ("DELETE", "DELETE")],
        required=True,
        default="POST",
    )
    status = fields.Selection(
        [
            ("pending", "Pending"),
            ("success", "Success"),
            ("error", "Error"),
            ("timeout", "Timeout"),
            ("auth_error", "Authentication Error"),
        ],
        required=True,
        default="pending",
        index=True,
    )
    status_code = fields.Integer(string="HTTP Status")
    request_payload = fields.Text()
    response_data = fields.Text()
    error_message = fields.Text()
    request_date = fields.Datetime(required=True, default=fields.Datetime.now, index=True)
    response_date = fields.Datetime()
    duration_ms = fields.Float(string="Duration (ms)", compute="_compute_duration_ms", store=True)
    res_model = fields.Char(string="Related Model")
    res_id = fields.Integer(string="Related Record ID")
    sap_doc_entry = fields.Char(string="SAP Key", help="DocEntry / JdtNum returned by SAP.")
    sap_doc_num = fields.Char(string="SAP Number")
    note = fields.Char()
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company, required=True)

    @api.depends("request_date", "response_date")
    def _compute_duration_ms(self):
        for log in self:
            if log.request_date and log.response_date:
                log.duration_ms = (log.response_date - log.request_date).total_seconds() * 1000
            else:
                log.duration_ms = 0.0

    @api.model
    def _json(self, data):
        if data is None or data == "":
            return False
        if isinstance(data, str):
            return data
        return json.dumps(data, indent=2, default=str, ensure_ascii=False)

    @api.model
    def _start(self, connection, endpoint, method, payload=None, res_model=None, res_id=None, note=None):
        return self.sudo().create({
            "connection_id": connection.id,
            "endpoint": endpoint,
            "method": method,
            "request_payload": self._json(payload),
            "res_model": res_model,
            "res_id": res_id,
            "note": note,
        })

    def _finish(self, status, status_code=None, response=None, error=None):
        self.ensure_one()
        vals = {
            "status": status,
            "status_code": status_code,
            "response_data": self._json(response),
            "error_message": error,
            "response_date": fields.Datetime.now(),
        }
        if isinstance(response, dict):
            key = response.get("JdtNum") or response.get("DocEntry")
            number = response.get("Number") or response.get("DocNum")
            vals["sap_doc_entry"] = str(key) if key else False
            vals["sap_doc_num"] = str(number) if number else False
        self.sudo().write(vals)

    def action_open_record(self):
        self.ensure_one()
        if not self.res_model or not self.res_id or self.res_model not in self.env:
            return False
        return {
            "type": "ir.actions.act_window",
            "name": _("Related Record"),
            "res_model": self.res_model,
            "res_id": self.res_id,
            "view_mode": "form",
        }

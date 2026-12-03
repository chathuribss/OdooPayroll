import logging

import requests
import urllib3

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

SBU_FIELDS = [
    ("none", "Not sent"),
    ("CostingCode", "Distribution Rule 1 (CostingCode)"),
    ("CostingCode2", "Distribution Rule 2 (CostingCode2)"),
    ("CostingCode3", "Distribution Rule 3 (CostingCode3)"),
    ("CostingCode4", "Distribution Rule 4 (CostingCode4)"),
    ("CostingCode5", "Distribution Rule 5 (CostingCode5)"),
]


class SapConnection(models.Model):
    _name = "sap.b1.connection"
    _description = "SAP B1 Login"
    _inherit = ["mail.thread"]
    _order = "sequence, id"

    name = fields.Char(required=True, default="SAP B1", tracking=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company, required=True)

    base_url = fields.Char(
        string="Service Layer URL", required=True, default="https://sap-server:50000/b1s/v2", tracking=True
    )
    company_db = fields.Char(string="Company DB", required=True, tracking=True, help="e.g. PBSS_LIVE")
    username = fields.Char(string="SAP Username", required=True, tracking=True)
    password = fields.Char(string="SAP Password", required=True, groups="base.group_system")
    verify_ssl = fields.Boolean(
        string="Verify SSL Certificate", help="Untick for a Service Layer using a self-signed certificate."
    )
    timeout = fields.Integer(string="Request Timeout (s)", default=60)

    # journal entry mapping
    send_project = fields.Boolean(string="Send Project Code", default=True, help="Sent as ProjectCode.")
    sbu_field = fields.Selection(
        SBU_FIELDS, string="Send SBU as", default="CostingCode", required=True,
        help="SAP field of the journal entry line that receives the SBU code of the department.",
    )

    ap_vat_group = fields.Char(
        string="AP Invoice Tax Code",
        default="EX",
        help="SAP tax code (VatGroup) sent on every AP invoice line, e.g. an exempt code for EPF / ETF. "
        "Empty: SAP uses the default tax code of the supplier / account.",
    )

    # status
    last_login_date = fields.Datetime(readonly=True)
    failed_attempts = fields.Integer(readonly=True)
    max_attempts = fields.Integer(string="Max Failed Logins", default=5)
    is_blocked = fields.Boolean(compute="_compute_is_blocked")
    session_ids = fields.One2many("sap.b1.session", "connection_id", string="Sessions")
    log_count = fields.Integer(compute="_compute_log_count")

    @api.depends("failed_attempts", "max_attempts")
    def _compute_is_blocked(self):
        for connection in self:
            connection.is_blocked = bool(connection.max_attempts) and connection.failed_attempts >= connection.max_attempts

    def _compute_log_count(self):
        data = self.env["sap.b1.api.log"]._read_group([("connection_id", "in", self.ids)], ["connection_id"], ["__count"])
        counts = {connection.id: count for connection, count in data}
        for connection in self:
            connection.log_count = counts.get(connection.id, 0)

    @api.model
    def _get_default(self, company=None):
        company = company or self.env.company
        connection = self.search([("company_id", "=", company.id)], limit=1)
        if not connection:
            raise UserError(_("No active SAP B1 login is configured for %s. "
                              "Go to SAP B1 > Configuration > SAP Logins.", company.name))
        return connection

    # ------------------------------------------------------------------
    # Login / requests
    # ------------------------------------------------------------------
    def _url(self, endpoint):
        return "%s/%s" % (self.base_url.rstrip("/"), endpoint.lstrip("/"))

    def _http(self, method, url, **kwargs):
        if not self.verify_ssl:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        return requests.request(method, url, verify=self.verify_ssl, timeout=self.timeout or 60, **kwargs)

    def _login(self):
        """Open a new Service Layer session. Returns the session or raises UserError."""
        self.ensure_one()
        if self.is_blocked:
            raise UserError(_("SAP login %s is blocked after %s failed attempts. Reset it on the SAP login form.",
                              self.name, self.failed_attempts))
        connection = self.sudo()
        payload = {"CompanyDB": connection.company_db, "UserName": connection.username,
                   "Password": connection.password}
        log = self.env["sap.b1.api.log"]._start(
            self, "Login", "POST", {**payload, "Password": "********"}, note=_("Login"))
        try:
            response = self._http("POST", self._url("Login"), json=payload)
        except requests.exceptions.RequestException as e:
            log._finish("timeout" if isinstance(e, requests.exceptions.Timeout) else "error", error=str(e))
            raise UserError(_("Cannot reach the SAP Service Layer at %s:\n%s", self.base_url, e))
        if response.status_code != 200:
            self.sudo().failed_attempts += 1
            log._finish("auth_error", response.status_code, response.text, self._error_text(response))
            raise UserError(_("SAP login failed: %s", self._error_text(response)))
        data = response.json()
        log._finish("success", response.status_code, {k: v for k, v in data.items() if k != "SessionId"})
        self.sudo().write({"failed_attempts": 0, "last_login_date": fields.Datetime.now()})
        return self.env["sap.b1.session"].sudo().create({
            "connection_id": self.id,
            "session_id": data.get("SessionId"),
            "route_id": response.cookies.get("ROUTEID"),
            "version": data.get("Version"),
            "session_timeout": data.get("SessionTimeout") or 30,
        })

    def _get_session(self, force_login=False):
        self.ensure_one()
        session = not force_login and self.env["sap.b1.session"].sudo()._get_active(self)
        return session or self._login()

    def _request(self, endpoint, method="GET", payload=None, res_model=None, res_id=None, note=None):
        """Authenticated Service Layer call, logged in the API log.
        Returns a dict: {ok, status_code, data, error, log}. Never raises for SAP business errors."""
        self.ensure_one()
        log = self.env["sap.b1.api.log"]._start(self, endpoint, method, payload, res_model, res_id, note)
        for attempt in (1, 2):
            try:
                session = self._get_session(force_login=attempt == 2)
            except UserError as e:
                log._finish("auth_error", error=str(e.args[0]))
                return {"ok": False, "error": str(e.args[0]), "log": log}
            try:
                response = self._http(method, self._url(endpoint), json=payload,
                                      headers={"Cookie": session._cookie_header()})
            except requests.exceptions.Timeout as e:
                log._finish("timeout", error=str(e))
                return {"ok": False, "error": _("SAP did not answer in time: %s", e), "log": log}
            except requests.exceptions.RequestException as e:
                log._finish("error", error=str(e))
                return {"ok": False, "error": _("Cannot reach SAP: %s", e), "log": log}
            if response.status_code == 401 and attempt == 1:
                session.sudo().unlink()  # expired on the SAP side, login again
                continue
            break
        data = None
        if response.content:
            try:
                data = response.json()
            except ValueError:
                data = response.text
        if response.status_code in (200, 201, 204):
            session.sudo()._touch()
            log._finish("success", response.status_code, data)
            return {"ok": True, "status_code": response.status_code, "data": data, "log": log}
        error = self._error_text(response)
        log._finish("auth_error" if response.status_code == 401 else "error", response.status_code, data, error)
        return {"ok": False, "status_code": response.status_code, "data": data, "error": error, "log": log}

    @api.model
    def _error_text(self, response):
        try:
            error = response.json().get("error", {})
            message = error.get("message", {})
            text = message.get("value") if isinstance(message, dict) else message
            return "%s %s" % (error.get("code", ""), text or response.text)
        except (ValueError, AttributeError):
            return "%s %s" % (response.status_code, response.text[:500])

    # ------------------------------------------------------------------
    # Buttons
    # ------------------------------------------------------------------
    def action_test_connection(self):
        self.ensure_one()
        session = self._login()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",
                "title": _("SAP connection successful"),
                "message": _("Logged in to %(db)s (Service Layer version %(version)s).",
                             db=self.company_db, version=session.version or "-"),
            },
        }

    def action_reset_attempts(self):
        self.sudo().write({"failed_attempts": 0})

    def action_logout(self):
        for session in self.session_ids.filtered("is_active"):
            try:
                self._http("POST", self._url("Logout"), headers={"Cookie": session._cookie_header()})
            except requests.exceptions.RequestException:
                _logger.info("SAP logout failed for session %s", session.session_id)
        self.session_ids.sudo().unlink()

    def action_open_logs(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id("sap_b1_integration.action_sap_api_log")
        action["domain"] = [("connection_id", "=", self.id)]
        return action

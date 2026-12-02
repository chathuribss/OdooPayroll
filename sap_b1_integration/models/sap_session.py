from datetime import timedelta

from odoo import api, fields, models

# a session is not re-used during its last minute, to avoid expiring in the middle of a request
EXPIRY_MARGIN = timedelta(minutes=1)


class SapSession(models.Model):
    _name = "sap.b1.session"
    _description = "SAP B1 Session"
    _order = "login_time desc"
    _rec_name = "session_id"

    connection_id = fields.Many2one("sap.b1.connection", string="SAP Login", required=True, ondelete="cascade")
    session_id = fields.Char(string="Session ID", required=True)
    route_id = fields.Char(string="Route ID", help="ROUTEID cookie of the Service Layer load balancer.")
    version = fields.Char()
    session_timeout = fields.Integer(string="Timeout (minutes)", default=30)
    login_time = fields.Datetime(required=True, default=fields.Datetime.now)
    expires_at = fields.Datetime(compute="_compute_expires_at", store=True)
    is_active = fields.Boolean(string="Active", compute="_compute_is_active")
    company_db = fields.Char(related="connection_id.company_db")
    user_name = fields.Char(related="connection_id.username")

    @api.depends("login_time", "session_timeout")
    def _compute_expires_at(self):
        for session in self:
            session.expires_at = session.login_time + timedelta(minutes=session.session_timeout or 30)

    def _compute_is_active(self):
        now = fields.Datetime.now()
        for session in self:
            session.is_active = bool(session.expires_at and session.expires_at > now)

    @api.model
    def _get_active(self, connection):
        return self.search([
            ("connection_id", "=", connection.id),
            ("expires_at", ">", fields.Datetime.now() + EXPIRY_MARGIN),
        ], limit=1)

    def _touch(self):
        # every successful call extends the session on the SAP side
        self.write({"login_time": fields.Datetime.now()})

    def _cookie_header(self):
        self.ensure_one()
        cookie = "B1SESSION=%s" % self.session_id
        if self.route_id:
            cookie += "; ROUTEID=%s" % self.route_id
        return cookie

    @api.model
    def _cron_cleanup(self):
        self.search([("expires_at", "<", fields.Datetime.now() - timedelta(days=1))]).unlink()

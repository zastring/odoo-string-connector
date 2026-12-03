import logging
from contextlib import contextmanager
from urllib.parse import urlparse

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import config

_logger = logging.getLogger(__name__)

KEY_NAME = "String connector"
RULE_NAME = "String: sync leads"  # created in Odoo by String over the API
ALLOWED_SUFFIX = "thestring.net"
TIMEOUT = 60  # String verifies the key against this Odoo before answering.


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    string_url = fields.Char(
        string="String address",
        config_parameter="string_connector.url",
        help="Your String workspace address, e.g. https://yourcompany.thestring.net",
    )
    string_pairing_code = fields.Char(
        string="Pairing code",
        help="In String: Integrations > Odoo > Connect from Odoo. The code works once, for 15 minutes.",
    )
    string_connected = fields.Boolean(compute="_compute_string_connected")

    @api.depends("string_url")
    def _compute_string_connected(self):
        connected = self.env["ir.config_parameter"].sudo().get_param("string_connector.connected") == "1"
        for record in self:
            record.string_connected = connected

    def _string_base_url(self):
        url = (self.string_url or "").strip().rstrip("/")
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        # Any address (http, localhost) only on a development or test server, never in production.
        dev = self._string_dev_server() and (
            self.env["ir.config_parameter"].sudo().get_param("string_connector.allow_any_url") == "1"
        )
        is_string_host = host == ALLOWED_SUFFIX or host.endswith("." + ALLOWED_SUFFIX)
        if not dev and (parsed.scheme != "https" or not is_string_host or parsed.query or parsed.username):
            raise UserError(_("Enter your String address, for example https://yourcompany.thestring.net"))
        return "%s://%s" % (parsed.scheme, parsed.netloc)

    @api.model
    def _string_dev_server(self):
        return bool(config.get("dev_mode") or config.get("test_enable"))

    def _odoo_public_url(self):
        """This Odoo's address as String accepts it: https and the host, without a port or path.

        web.base.url can hold http (behind a TLS proxy) or a port; String only calls an HTTPS origin.
        """
        raw = (self.env["ir.config_parameter"].sudo().get_param("web.base.url") or "").strip()
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        if not host:
            raise UserError(_("Set this Odoo's public address (web.base.url) before connecting String."))
        if self._string_dev_server() and parsed.scheme == "http" and host in ("localhost", "127.0.0.1"):
            return "%s://%s" % (parsed.scheme, parsed.netloc)
        return "https://%s" % host

    @api.model
    def _string_revoke_keys(self, committed=False):
        """Remove every key this app created, for any user.

        With committed=True the removal runs and commits in its own cursor, so
        it also sees (and removes) a key committed by _string_new_key().
        """
        if not committed:
            self.env["res.users.apikeys"].sudo().search([("name", "=", KEY_NAME)])._remove()
            return
        with self._string_committed_env() as env:
            env["res.users.apikeys"].sudo().search([("name", "=", KEY_NAME)])._remove()

    @api.model
    def _string_remove_rule(self):
        """Remove the automation rule String added, so Odoo stops calling String."""
        rules = self.env["base.automation"].sudo().with_context(active_test=False).search([("name", "=", RULE_NAME)])
        rules.action_server_ids.sudo().unlink()
        rules.unlink()

    @contextmanager
    def _string_committed_env(self):
        """An environment on its own cursor, committed when the block ends."""
        with self.env.registry.cursor() as cr:
            yield api.Environment(cr, self.env.uid, self.env.context)

    def _string_new_key(self):
        """Create the key in its own committed transaction: String verifies it
        against this Odoo while the button's own transaction is still open,
        and would not see an uncommitted key."""
        self._string_revoke_keys(committed=True)
        with self._string_committed_env() as env:
            return env["res.users.apikeys"]._generate(None, KEY_NAME, None)

    def action_string_connect(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only an administrator can connect String."))
        code = (self.string_pairing_code or "").strip()
        if not code:
            raise UserError(_("Paste the pairing code from String first."))
        base = self._string_base_url()
        odoo_url = self._odoo_public_url()

        # A dedicated key for String, under the administrator who connects
        # (String adds its sync rule in Odoo with it, which needs Settings rights).
        api_key = self._string_new_key()

        try:
            response = requests.post(
                base + "/api/v1/odoo/pair",
                json={
                    "code": code,
                    "base_url": odoo_url,
                    "database": self.env.cr.dbname,
                    "login": self.env.user.login,
                    "api_key": api_key,
                },
                headers={"Accept": "application/json", "User-Agent": "String-Odoo-App/1.0"},
                timeout=TIMEOUT,
                allow_redirects=False,
            )
            body = response.json() if response.headers.get("Content-Type", "").startswith("application/json") else {}
        except requests.RequestException:
            self._string_revoke_keys(committed=True)
            raise UserError(_("String could not be reached. Check the address and try again."))

        if response.status_code != 200 or not body.get("connected"):
            self._string_revoke_keys(committed=True)
            message = body.get("message") or _("String refused the connection (HTTP %s).", response.status_code)
            raise UserError(message)

        params = self.env["ir.config_parameter"].sudo()
        params.set_param("string_connector.url", base)
        params.set_param("string_connector.connected", "1")
        params.set_param("string_connector.dashboard_url", body.get("dashboard_url") or base)
        _logger.info("String connected for database %s", self.env.cr.dbname)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",
                "title": _("String is connected"),
                "message": _("Odoo stages now reach String. Choose in String what each stage reports to your ad platforms."),
                "next": {"type": "ir.actions.act_window_close"},
            },
        }

    def action_string_disconnect(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only an administrator can disconnect String."))
        self._string_revoke_keys(committed=True)
        self._string_remove_rule()
        self.env["ir.config_parameter"].sudo().set_param("string_connector.connected", "0")
        return {"type": "ir.actions.client", "tag": "reload"}

    @api.model
    def action_string_open(self):
        url = self.env["ir.config_parameter"].sudo().get_param("string_connector.dashboard_url")
        if not url:
            return self.env["ir.actions.actions"]._for_xml_id("base.res_config_setting_act_window") | {
                "context": {"module": "string_connector"},
            }
        return {"type": "ir.actions.act_url", "url": url, "target": "new"}

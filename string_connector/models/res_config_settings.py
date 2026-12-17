import hashlib
import hmac
import json
import logging
import time
from contextlib import contextmanager
from urllib.parse import urlparse

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import config

_logger = logging.getLogger(__name__)

KEY_NAME = "String connector"
RULE_NAME = "String: sync leads"  # created in Odoo by String over the API
# Every rule String adds over the API (leads, CRM calendars, CRM catalogue). Disconnecting removes all of
# them: a calendar or product rule left behind kept posting to the String account Odoo had left.
RULE_NAMES = (RULE_NAME, "String: sync calendar", "String: sync products")
# What a connection leaves in the System Parameters; cleared on disconnect and uninstall.
CONNECTION_PARAMS = (
    "string_connector.start_token",
    "string_connector.start_status",
    "string_connector.connected",
    "string_connector.dashboard_url",
    "string_connector.embed_secret",
    "string_connector.workspace",
    "string_connector.connected_by",
)
ALLOWED_SUFFIX = "thestring.net"
# String's central address: "Start with String" opens a workspace before there is one to pair with.
# A test server may point it elsewhere with the string_connector.central_url System Parameter.
CENTRAL_URL = "https://production.thestring.net"
TIMEOUT = 60  # String verifies the key against this Odoo before answering.

EMBED_ERRORS = {
    "email_taken": "Your email already has a String account. Ask your String administrator to link it to your Odoo user.",
    "no_email": "Add an email to your Odoo user to open String here.",
    "two_factor": "Your company uses two-step verification in String: open String in your browser and sign in.",
    "seat_limit": "Your String plan has no free seat for a new user. Ask your String administrator.",
    "inactive": "Your String account is deactivated. Ask your String administrator.",
    "not_allowed": "Your String account has more rights than String gives inside Odoo. Open String in your browser and sign in.",
    "odoo_not_connected": "String does not recognise this Odoo. An administrator connects it again in Settings > String.",
    "no_role": "String has no agent role to give you. Ask your String administrator to add one, then try again.",
    "email_link": "Your email already has a String account. Open the link below and confirm with your String password to link it, then open String here again.",
    "busy": "String is already opening for you. Wait a few seconds and try again.",
}


class StringLinkRequired(UserError):
    """The Odoo user's email already has a String account: String sent a link that lets them link it."""

    def __init__(self, message, url):
        super().__init__(message)
        self.url = url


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
    string_workspace = fields.Char(string="String workspace", compute="_compute_string_connected")
    string_connected_by = fields.Char(string="Connected by", compute="_compute_string_connected")
    string_starting = fields.Boolean(compute="_compute_string_connected")

    @api.depends("string_url")
    def _compute_string_connected(self):
        params = self.env["ir.config_parameter"].sudo()
        connected = params.get_param("string_connector.connected") == "1"
        for record in self:
            record.string_connected = connected
            record.string_workspace = connected and (params.get_param("string_connector.workspace") or False)
            record.string_connected_by = connected and (params.get_param("string_connector.connected_by") or False)
            record.string_starting = not connected and bool(params.get_param("string_connector.start_token"))

    def _string_base_url(self, url=None):
        url = ((self.string_url if url is None else url) or "").strip().rstrip("/")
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
    def _string_remove_rule(self, committed=False):
        """Remove every automation rule String added (leads, calendar, products), so Odoo stops calling String.

        With committed=True the removal runs and commits in its own cursor: String's unpair may already have
        deleted the same rows over XML-RPC, and unlinking them from this transaction's older snapshot would
        fail to serialize (Odoo then retries the whole button).
        """
        if not committed:
            self._string_unlink_rules(self.env)
            return
        with self._string_committed_env() as env:
            self._string_unlink_rules(env)

    @api.model
    def _string_unlink_rules(self, env):
        rules = env["base.automation"].sudo().with_context(active_test=False).search([("name", "in", RULE_NAMES)])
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
            return env["res.users.apikeys"]._generate(None, KEY_NAME)

    def action_string_open_connect(self):
        """Opens the Connect window. The code is typed there, not in the settings form: Odoo saves the
        settings before running a settings button, and that save emptied the code field, so Connect
        silently did nothing."""
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only an administrator can connect String."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Connect to String"),
            "res_model": "string.connect.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_string_url": self.env["ir.config_parameter"].sudo().get_param("string_connector.url") or False},
        }

    def action_string_connect(self):
        self.ensure_one()
        return self._string_pair(self.string_url, self.string_pairing_code)

    @api.model
    def _string_pair(self, url, code):
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only an administrator can connect String."))
        code = (code or "").strip()
        if not code:
            raise UserError(_("Paste the pairing code from String first."))
        base = self._string_base_url(url)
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
        # Signs the String screen's sign-in requests (one per Odoo user who opens String inside Odoo).
        params.set_param("string_connector.embed_secret", body.get("embed_secret") or False)
        params.set_param("string_connector.workspace", body.get("workspace") or False)
        params.set_param("string_connector.connected_by", body.get("connected_by") or False)
        _logger.info("String connected for database %s", self.env.cr.dbname)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",
                "title": _("String is connected"),
                "message": _("Odoo stages now reach String. Choose in String what each stage reports to your ad platforms."),
                # The settings page is reloaded, so it shows the connection instead of the Connect form.
                "next": {"type": "ir.actions.client", "tag": "reload"},
            },
        }

    # "Start with String": no String workspace yet. String opens one for this administrator's email (taken from
    # Odoo with the key, not typed here), connects this Odoo to it, and the app collects the result.

    def _string_central_url(self):
        configured = (self.env["ir.config_parameter"].sudo().get_param("string_connector.central_url") or "").strip()
        return self._string_base_url(configured) if configured else CENTRAL_URL

    def action_string_start(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only an administrator can connect String."))
        if not (self.env.user.email or "").strip():
            raise UserError(_("Add an email to your Odoo user first: String sends your sign-in details there."))
        central = self._string_central_url()
        odoo_url = self._odoo_public_url()
        api_key = self._string_new_key()
        try:
            response = requests.post(
                central + "/api/v1/crm/odoo/start",
                json={
                    "base_url": odoo_url,
                    "database": self.env.cr.dbname,
                    "login": self.env.user.login,
                    "api_key": api_key,
                    "company": self.env.company.name or "",
                },
                headers={"Accept": "application/json", "User-Agent": "String-Odoo-App/1.3"},
                timeout=TIMEOUT,
                allow_redirects=False,
            )
            body = response.json() if response.headers.get("Content-Type", "").startswith("application/json") else {}
        except requests.RequestException:
            self._string_revoke_keys(committed=True)
            raise UserError(_("String could not be reached. Try again in a moment."))
        if response.status_code != 200 or not body.get("poll_token"):
            self._string_revoke_keys(committed=True)
            raise UserError(body.get("message") or _("String refused to start (HTTP %s).", response.status_code))
        if body.get("status") == "awaiting_connection":
            # String already knows this email or this Odoo: the administrator pairs from String instead.
            self._string_revoke_keys(committed=True)
            raise UserError(body.get("message"))
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("string_connector.url", central)
        params.set_param("string_connector.start_token", body["poll_token"])
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",
                "title": _("String is opening your workspace"),
                "message": body.get("message") or _("Check your email for your String sign-in details."),
                "next": {"type": "ir.actions.client", "tag": "reload"},
            },
        }

    def action_string_check_start(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only an administrator can connect String."))
        status = self._string_finish_start()
        if status == "connected":
            return {"type": "ir.actions.client", "tag": "reload"}
        if status in ("awaiting_connection", "failed", "unknown"):
            raise UserError(self.env["ir.config_parameter"].sudo().get_param("string_connector.start_status") or _("String could not open your workspace."))
        raise UserError(_("String is still opening your workspace. Try again in a minute."))

    @api.model
    def _string_finish_start(self):
        """Asks String how the start went; once connected, keeps what opening String inside Odoo needs."""
        params = self.env["ir.config_parameter"].sudo()
        token = params.get_param("string_connector.start_token")
        if not token:
            return None
        try:
            response = requests.post(
                self._string_central_url() + "/api/v1/crm/odoo/start/status",
                json={"poll_token": token},
                headers={"Accept": "application/json", "User-Agent": "String-Odoo-App/1.3"},
                timeout=20,
                allow_redirects=False,
            )
            body = response.json() if response.headers.get("Content-Type", "").startswith("application/json") else {}
        except requests.RequestException:
            return "provisioning"
        status = "unknown" if response.status_code == 404 else (body.get("status") or "provisioning")
        if status == "provisioning":
            return status
        params.set_param("string_connector.start_token", False)
        if status == "connected" and body.get("embed_secret"):
            params.set_param("string_connector.url", body.get("dashboard_url") or params.get_param("string_connector.url"))
            params.set_param("string_connector.connected", "1")
            params.set_param("string_connector.dashboard_url", body.get("dashboard_url") or False)
            params.set_param("string_connector.embed_secret", body["embed_secret"])
            params.set_param("string_connector.workspace", body.get("workspace") or False)
            params.set_param("string_connector.connected_by", body.get("connected_by") or False)
            params.set_param("string_connector.start_status", False)
            _logger.info("String started and connected for database %s", self.env.cr.dbname)
            return "connected"
        # Not connected after all (an existing account, or a failure): the key String did not use is removed.
        self._string_revoke_keys(committed=True)
        params.set_param("string_connector.start_status", body.get("message") or False)
        return status

    def action_string_disconnect(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only an administrator can disconnect String."))
        # String first, while the key still works: it removes its rules in Odoo and forgets this Odoo.
        self._string_tell_unpaired()
        self._string_revoke_keys(committed=True)
        self._string_remove_rule(committed=True)
        params = self.env["ir.config_parameter"].sudo()
        for key in CONNECTION_PARAMS:
            params.set_param(key, "0" if key == "string_connector.connected" else False)
        return {"type": "ir.actions.client", "tag": "reload"}

    @api.model
    def _string_signed_post(self, path, payload, timeout=20):
        params = self.env["ir.config_parameter"].sudo()
        base = params.get_param("string_connector.url")
        secret = params.get_param("string_connector.embed_secret")
        if not base or not secret:
            return None
        body = json.dumps(payload, separators=(",", ":"))
        timestamp = str(int(time.time()))
        signature = hmac.new(secret.encode(), (timestamp + "." + body).encode(), hashlib.sha256).hexdigest()
        return requests.post(
            base.rstrip("/") + path,
            data=body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "String-Odoo-App/1.2",
                "X-String-Timestamp": timestamp,
                "X-String-Signature": signature,
            },
            timeout=timeout,
            allow_redirects=False,
        )

    @api.model
    def _string_tell_unpaired(self):
        """Best effort: String may be unreachable. The rules are removed here as well, either way."""
        try:
            self._string_signed_post("/api/v1/odoo/unpair", {"database": self.env.cr.dbname})
        except requests.RequestException:
            _logger.warning("String could not be told about the disconnect")

    @api.model
    def action_string_open(self):
        params = self.env["ir.config_parameter"].sudo()
        if params.get_param("string_connector.connected") != "1" and params.get_param("string_connector.start_token"):
            # Started with String: the workspace may be ready by now.
            self._string_finish_start()
        if params.get_param("string_connector.connected") != "1":
            return self.env["ir.actions.actions"]._for_xml_id("base.res_config_setting_act_window") | {
                "context": {"module": "string_connector"},
            }
        if not params.get_param("string_connector.embed_secret"):
            # Paired before the String screen existed: String opens in a new tab until the app is paired again.
            return {"type": "ir.actions.act_url", "url": params.get_param("string_connector.dashboard_url"), "target": "new"}
        # The inbox, WhatsApp and every String screen, inside Odoo, signed in as this Odoo user.
        return {"type": "ir.actions.client", "tag": "string_connector.frame", "name": "String"}

    @api.model
    def _string_embed_url(self, user):
        """A single-use link that signs this Odoo user into String (the frame of the String screen)."""
        params = self.env["ir.config_parameter"].sudo()
        if params.get_param("string_connector.connected") != "1" or not params.get_param("string_connector.url") or not params.get_param("string_connector.embed_secret"):
            raise UserError(_("String is not connected. An administrator connects it in Settings > String."))
        try:
            response = self._string_signed_post("/api/v1/odoo/embed", {
                "database": self.env.cr.dbname,
                "user": {
                    "id": user.id,
                    "email": (user.email or "").strip(),
                    "name": user.name or "",
                    "admin": user.has_group("base.group_system"),
                },
            })
            answer = response.json() if response.headers.get("Content-Type", "").startswith("application/json") else {}
        except requests.RequestException:
            raise UserError(_("String could not be reached. Try again in a moment."))
        url = answer.get("url") or ""
        if response.status_code == 200 and url.startswith("https://"):
            return url
        link = answer.get("link_url") or ""
        if answer.get("error") == "email_taken" and link.startswith("https://"):
            raise StringLinkRequired(EMBED_ERRORS["email_link"], link)
        raise UserError(EMBED_ERRORS.get(answer.get("error"), _("String could not open (HTTP %s).", response.status_code)))


class StringConnectWizard(models.TransientModel):
    """The Connect window: its own record, so the code typed here reaches the button."""

    _name = "string.connect.wizard"
    _description = "Connect to String"

    string_url = fields.Char(
        string="String address",
        required=True,
        help="Shown next to the pairing code in String: Integrations > Odoo > Connect from Odoo.",
    )
    string_pairing_code = fields.Char(string="Pairing code", required=True)

    def action_connect(self):
        self.ensure_one()
        return self.env["res.config.settings"]._string_pair(self.string_url, self.string_pairing_code)

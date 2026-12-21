from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import requests

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

PATH = "odoo.addons.string_connector.models.res_config_settings.requests.post"


def _response(status, body):
    response = MagicMock()
    response.status_code = status
    response.headers = {"Content-Type": "application/json"}
    response.json.return_value = body
    return response


@tagged("post_install", "-at_install")
class TestStringConnect(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param("string_connector.allow_any_url", False)
        test_env = self.env

        # The app commits the key on its own cursor (String verifies it at
        # once); in tests that cursor is the test transaction.
        @contextmanager
        def same_env(_self):
            yield test_env

        patcher = patch.object(type(self.env["res.config.settings"]), "_string_committed_env", same_env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _settings(self, url="https://clinic.thestring.net", code="ABCD-1234"):
        return self.env["res.config.settings"].create({"string_url": url, "string_pairing_code": code})

    def _keys(self):
        return self.env["res.users.apikeys"].sudo().search([("name", "=", "String connector")])

    def test_connect_sends_a_new_key_and_marks_connected(self):
        with patch(PATH, return_value=_response(200, {"connected": True, "dashboard_url": "https://clinic.thestring.net"})) as post:
            self._settings().action_string_connect()

        url = post.call_args.args[0]
        payload = post.call_args.kwargs["json"]
        self.assertEqual(url, "https://clinic.thestring.net/api/v1/odoo/pair")
        self.assertEqual(payload["code"], "ABCD-1234")
        self.assertEqual(payload["database"], self.env.cr.dbname)
        self.assertEqual(payload["login"], self.env.user.login)
        self.assertEqual(len(payload["api_key"]), 40)
        self.assertEqual(len(self._keys()), 1)
        self.assertEqual(self.env["ir.config_parameter"].sudo().get_param("string_connector.connected"), "1")

    def test_start_with_string_sends_a_key_to_string_and_waits(self):
        self.env.user.email = "admin@clinic.sa"
        with patch(PATH, return_value=_response(200, {"status": "confirm_email", "poll_token": "tok", "message": "Code"})) as post:
            action = self._settings(url=False, code=False).action_string_start()
        self.assertEqual(action["res_model"], "string.start.wizard")

        self.assertEqual(post.call_args.args[0], "https://production.thestring.net/api/v1/crm/odoo/start")
        self.assertEqual(len(post.call_args.kwargs["json"]["api_key"]), 40)
        self.assertNotIn("email", post.call_args.kwargs["json"])  # String reads it from Odoo with the key
        params = self.env["ir.config_parameter"].sudo()
        self.assertEqual(params.get_param("string_connector.start_token"), "tok")
        self.assertEqual(len(self._keys()), 1)
        self.assertTrue(self._settings().string_confirming)

        with patch(PATH, return_value=_response(200, {"status": "provisioning", "message": "Opening"})) as post:
            self.env["string.start.wizard"].create({"code": " 123456 "}).action_confirm()
        self.assertEqual(post.call_args.args[0], "https://production.thestring.net/api/v1/crm/odoo/start/confirm")
        self.assertEqual(post.call_args.kwargs["json"], {"poll_token": "tok", "code": "123456"})
        self.assertTrue(self._settings().string_starting)

        body = {"status": "connected", "connected": True, "embed_secret": "sec", "dashboard_url": "https://clinic.thestring.net", "workspace": "Clinic"}
        with patch(PATH, return_value=_response(200, body)) as post:
            self.assertEqual(self.env["res.config.settings"]._string_finish_start()[0], "connected")
            # String drops the secret only once this Odoo saved it.
            self.assertEqual(post.call_count, 1)
            self.env.cr.postcommit.run()
        self.assertEqual(post.call_args.args[0], "https://production.thestring.net/api/v1/crm/odoo/start/received")
        self.assertEqual(post.call_args.kwargs["json"], {"poll_token": "tok"})
        self.assertEqual(params.get_param("string_connector.connected"), "1")
        self.assertEqual(params.get_param("string_connector.embed_secret"), "sec")
        self.assertEqual(params.get_param("string_connector.url"), "https://clinic.thestring.net")
        self.assertFalse(params.get_param("string_connector.start_token"))

    def test_a_start_string_already_knows_removes_the_key(self):
        self.env.user.email = "admin@clinic.sa"
        with patch(PATH, return_value=_response(200, {"status": "awaiting_connection", "message": "Sign in"})):
            with self.assertRaises(UserError):
                self._settings(url=False, code=False).action_string_start()
        self.assertFalse(self._keys())

    def _started(self, confirm=False):
        self.env.user.email = "admin@clinic.sa"
        with patch(PATH, return_value=_response(200, {"status": "confirm_email", "poll_token": "tok"})):
            self._settings(url=False, code=False).action_string_start()
        if not confirm:
            self.env["ir.config_parameter"].sudo().set_param("string_connector.start_confirm", False)

    def test_a_failed_start_shows_the_start_button_again(self):
        self._started()
        with patch(PATH, return_value=_response(200, {"status": "failed", "message": "Try again"})):
            # A notification, not an error: an error would roll back what was cleared.
            action = self._settings(url=False, code=False).action_string_check_start()
        self.assertEqual(action["params"]["message"], "Try again")
        settings = self._settings()
        self.assertFalse(settings.string_starting)
        self.assertFalse(settings.string_confirming)
        self.assertFalse(self._keys())

    def test_an_unknown_start_keeps_the_key_string_may_be_using(self):
        self._started()
        with patch(PATH, return_value=_response(404, {"error": "unknown"})):
            self._settings(url=False, code=False).action_string_check_start()
        self.assertEqual(len(self._keys()), 1)
        self.assertFalse(self._settings().string_starting)

    def test_a_refused_new_start_keeps_the_key_of_the_one_that_waits_for_its_code(self):
        self._started(confirm=True)
        key = self._keys()
        with patch(PATH, return_value=_response(429, {"error": "too_many_requests", "message": "Later"})):
            with self.assertRaises(UserError):
                self._settings(url=False, code=False).action_string_start()
        self.assertEqual(self._keys(), key)
        with patch(PATH, side_effect=requests.ConnectionError()):
            with self.assertRaises(UserError):
                self._settings(url=False, code=False).action_string_start()
        self.assertEqual(self._keys(), key)
        with patch(PATH, return_value=_response(422, {"message": "Wrong pairing code"})):
            with self.assertRaises(UserError):
                self._settings().action_string_connect()
        self.assertEqual(self._keys(), key)
        self.assertTrue(self._settings().string_confirming)

        # An accepted one replaces it.
        self._started(confirm=True)
        self.assertEqual(len(self._keys()), 1)
        self.assertNotEqual(self._keys(), key)

    def test_a_start_never_suggests_string_central_address_for_pairing(self):
        self._started()
        with patch(PATH, return_value=_response(200, {"status": "failed", "message": "Try again"})):
            self._settings(url=False, code=False).action_string_check_start()
        action = self._settings(url=False, code=False).action_string_open_connect()
        self.assertFalse(action["context"]["default_string_url"])

    def test_a_wrong_code_can_be_typed_again_and_an_expired_one_starts_over(self):
        self._started(confirm=True)
        wizard = self.env["string.start.wizard"].create({"code": "000000"})
        with patch(PATH, return_value=_response(422, {"error": "invalid_code", "message": "Wrong"})):
            with self.assertRaises(UserError):
                wizard.action_confirm()
        self.assertTrue(self._settings().string_confirming)
        with patch(PATH, return_value=_response(200, {"status": "failed", "message": "Expired"})):
            self.assertEqual(wizard.action_confirm()["params"]["message"], "Expired")
        self.assertFalse(self._settings().string_confirming)
        self.assertFalse(self._keys())

    def test_connect_keeps_the_key_that_signs_the_string_screen(self):
        body = {"connected": True, "dashboard_url": "https://clinic.thestring.net", "embed_secret": "abc"}
        with patch(PATH, return_value=_response(200, body)):
            self._settings().action_string_connect()
        self.assertEqual(self.env["ir.config_parameter"].sudo().get_param("string_connector.embed_secret"), "abc")

    def test_the_odoo_address_is_sent_as_an_https_origin(self):
        # Behind a TLS proxy web.base.url often says http, sometimes with the port.
        self.env["ir.config_parameter"].sudo().set_param("web.base.url", "http://crm.clinic.sa:8069")
        with patch(PATH, return_value=_response(200, {"connected": True})) as post:
            self._settings().action_string_connect()

        self.assertEqual(post.call_args.kwargs["json"]["base_url"], "https://crm.clinic.sa")

    def test_a_refused_pairing_revokes_the_key(self):
        with patch(PATH, return_value=_response(422, {"message": "The pairing code is wrong, used or expired."})):
            with self.assertRaises(UserError):
                self._settings().action_string_connect()

        self.assertFalse(self._keys())
        self.assertNotEqual(self.env["ir.config_parameter"].sudo().get_param("string_connector.connected"), "1")

    def test_only_string_addresses_are_accepted(self):
        with patch(PATH) as post:
            for url in ("http://clinic.thestring.net", "https://evil.example.com", "https://thestring.net.evil.com"):
                with self.assertRaises(UserError):
                    self._settings(url=url).action_string_connect()
        post.assert_not_called()
        self.assertFalse(self._keys())

    def test_reconnecting_replaces_the_previous_key(self):
        ok = _response(200, {"connected": True})
        with patch(PATH, return_value=ok):
            self._settings().action_string_connect()
            self._settings(code="WXYZ-9876").action_string_connect()

        self.assertEqual(len(self._keys()), 1)

    def test_disconnect_revokes_the_key(self):
        with patch(PATH, return_value=_response(200, {"connected": True})):
            settings = self._settings()
            settings.action_string_connect()
        settings.action_string_disconnect()

        self.assertFalse(self._keys())
        self.assertEqual(self.env["ir.config_parameter"].sudo().get_param("string_connector.connected"), "0")

    def test_disconnect_removes_every_rule_string_added(self):
        model = self.env["ir.model"]._get("crm.lead")
        names = ("String: sync leads", "String: sync calendar", "String: sync products")
        for name in names:
            self.env["base.automation"].create({
                "name": name, "model_id": model.id, "trigger": "on_create_or_write",
                "action_server_ids": [(0, 0, {"name": "Notify String", "model_id": model.id, "state": "webhook",
                                              "webhook_url": "https://clinic.thestring.net/api/v1/odoo/webhook/x"})],
            })
        self._settings().action_string_disconnect()

        # A calendar or product rule left behind kept posting to the String account Odoo had left.
        self.assertFalse(self.env["base.automation"].with_context(active_test=False).search([("name", "in", names)]))

    def test_disconnect_tells_string_first_signed(self):
        body = {"connected": True, "embed_secret": "s3cret", "workspace": "Clinic", "connected_by": "admin@clinic.sa"}
        with patch(PATH, return_value=_response(200, body)):
            settings = self._settings()
            settings.action_string_connect()
        with patch(PATH, return_value=_response(200, {"disconnected": True})) as post:
            settings.action_string_disconnect()

        self.assertEqual(post.call_args.args[0], "https://clinic.thestring.net/api/v1/odoo/unpair")
        self.assertIn("X-String-Signature", post.call_args.kwargs["headers"])
        params = self.env["ir.config_parameter"].sudo()
        self.assertFalse(params.get_param("string_connector.workspace"))
        self.assertFalse(params.get_param("string_connector.embed_secret"))

    def test_the_connect_window_keeps_the_code_and_connects(self):
        """The settings form saved itself before its button ran and lost the code: the window keeps it."""
        action = self._settings(code=False).action_string_open_connect()
        self.assertEqual(action["res_model"], "string.connect.wizard")
        wizard = self.env["string.connect.wizard"].create({"string_url": "https://clinic.thestring.net", "string_pairing_code": "ABCD-1234"})
        body = {"connected": True, "workspace": "Clinic", "connected_by": "admin@clinic.sa"}
        with patch(PATH, return_value=_response(200, body)) as post:
            result = wizard.action_connect()

        self.assertEqual(post.call_args.kwargs["json"]["code"], "ABCD-1234")
        self.assertEqual(result["params"]["next"], {"type": "ir.actions.client", "tag": "reload"})
        settings = self.env["res.config.settings"].create({})
        self.assertTrue(settings.string_connected)
        self.assertEqual(settings.string_workspace, "Clinic")
        self.assertEqual(settings.string_connected_by, "admin@clinic.sa")


@tagged("post_install", "-at_install")
class TestStringFrame(TransactionCase):
    """The String screen inside Odoo: a signed request gets this Odoo user's sign-in link."""

    def setUp(self):
        super().setUp()
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("string_connector.url", "https://clinic.thestring.net")
        params.set_param("string_connector.connected", "1")
        params.set_param("string_connector.embed_secret", "s3cret")

    def test_the_menu_opens_string_inside_odoo(self):
        action = self.env["res.config.settings"].action_string_open()
        self.assertEqual(action["type"], "ir.actions.client")
        self.assertEqual(action["tag"], "string_connector.frame")

    def test_the_sign_in_request_is_signed_for_this_user(self):
        import hashlib
        import hmac

        answer = _response(200, {"url": "https://dashboard.thestring.net/embed/odoo#code=x&tenant_url=y"})
        with patch(PATH, return_value=answer) as post:
            url = self.env["res.config.settings"]._string_embed_url(self.env.user)

        self.assertEqual(url, "https://dashboard.thestring.net/embed/odoo#code=x&tenant_url=y")
        self.assertEqual(post.call_args.args[0], "https://clinic.thestring.net/api/v1/odoo/embed")
        headers = post.call_args.kwargs["headers"]
        body = post.call_args.kwargs["data"]
        expected = hmac.new(b"s3cret", (headers["X-String-Timestamp"] + "." + body).encode(), hashlib.sha256).hexdigest()
        self.assertEqual(headers["X-String-Signature"], expected)
        self.assertIn('"id":%d' % self.env.user.id, body)

    def test_a_taken_email_gets_the_link_to_link_the_account(self):
        from odoo.addons.string_connector.models.res_config_settings import StringLinkRequired

        answer = _response(409, {"error": "email_taken", "link_url": "https://dashboard.thestring.net/embed/link#ticket=t"})
        with patch(PATH, return_value=answer):
            with self.assertRaises(StringLinkRequired) as caught:
                self.env["res.config.settings"]._string_embed_url(self.env.user)
        self.assertEqual(caught.exception.url, "https://dashboard.thestring.net/embed/link#ticket=t")

    def test_a_refusal_is_shown_in_words(self):
        with patch(PATH, return_value=_response(409, {"error": "email_taken"})):
            with self.assertRaises(UserError):
                self.env["res.config.settings"]._string_embed_url(self.env.user)

    def test_every_refusal_string_sends_has_words(self):
        for error in ("no_role", "busy", "seat_limit", "two_factor"):
            with patch(PATH, return_value=_response(429 if error == "busy" else 409, {"error": error})):
                with self.assertRaises(UserError) as caught:
                    self.env["res.config.settings"]._string_embed_url(self.env.user)
            self.assertNotIn("HTTP", str(caught.exception))

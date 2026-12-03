from contextlib import contextmanager
from unittest.mock import MagicMock, patch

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

    def test_disconnect_removes_the_rule_string_added(self):
        model = self.env["ir.model"]._get("crm.lead")
        self.env["base.automation"].create({
            "name": "String: sync leads", "model_id": model.id, "trigger": "on_create_or_write",
            "action_server_ids": [(0, 0, {"name": "Notify String", "model_id": model.id, "state": "webhook",
                                          "webhook_url": "https://clinic.thestring.net/api/v1/odoo/webhook/x"})],
        })
        self._settings().action_string_disconnect()

        self.assertFalse(self.env["base.automation"].with_context(active_test=False).search([("name", "=", "String: sync leads")]))

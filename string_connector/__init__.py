from . import controllers, models


def uninstall_hook(env):
    """Revoke the key String received, so removing the app cuts the access."""
    env["res.config.settings"]._string_revoke_keys()
    env["res.config.settings"]._string_remove_rule()
    params = env["ir.config_parameter"].sudo()
    for key in ("string_connector.url", "string_connector.connected", "string_connector.dashboard_url", "string_connector.embed_secret"):
        params.set_param(key, False)

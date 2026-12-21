from . import controllers, models


def uninstall_hook(env):
    """Revoke the key String received, so removing the app cuts the access."""
    env["res.config.settings"]._string_revoke_keys()
    env["res.config.settings"]._string_remove_rule()
    params = env["ir.config_parameter"].sudo()
    from .models.res_config_settings import CONNECTION_PARAMS

    for key in ("string_connector.url",) + CONNECTION_PARAMS:
        params.set_param(key, False)

{
    "name": "String Connector",
    "summary": "Connect Odoo CRM to String: send real outcomes (booked, won, lost) to Meta, TikTok, Snapchat, LinkedIn and X, and build lookalike audiences from your best customers.",
    "version": "18.0.1.0.1",
    "category": "Sales/CRM",
    "author": "String (Elselassel Al-Dhakia Co. for Information Technology)",
    "website": "https://thestring.net",
    "license": "LGPL-3",
    "depends": ["crm", "base_automation"],
    "data": [
        "views/res_config_settings_views.xml",
        "views/string_menus.xml",
    ],
    "images": ["static/description/banner.png"],
    "installable": True,
    "application": True,
    "auto_install": False,
    "uninstall_hook": "uninstall_hook",
}

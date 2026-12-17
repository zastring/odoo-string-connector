{
    "name": "String Leads & CAPI",
    "summary": "Leads, CAPI & lookalikes: Meta, TikTok, Snap, LinkedIn, X",
    "version": "17.0.1.3.0",
    "category": "Sales/CRM",
    "author": "String (Elselassel Al-Dhakia Co. for Information Technology)",
    "website": "https://thestring.net",
    "license": "LGPL-3",
    "depends": ["crm", "base_automation"],
    "data": [
        "security/ir.model.access.csv",
        "views/res_config_settings_views.xml",
        "views/string_menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "string_connector/static/src/js/string_frame.js",
            "string_connector/static/src/xml/string_frame.xml",
        ],
    },
    "images": [
        "static/description/banner.png",
        "static/description/string_connect_screenshot.png",
        "static/description/string_leads_screenshot.png",
        "static/description/string_stage_mapping_screenshot.png",
        "static/description/string_capi_results_screenshot.png",
        "static/description/string_whatsapp_inbox_screenshot.png",
    ],
    "installable": True,
    "application": True,
    "auto_install": False,
    "uninstall_hook": "uninstall_hook",
}

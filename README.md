# String Leads & CAPI for Odoo

Odoo app that connects Odoo CRM to [String](https://thestring.net): lead outcomes (booked, won, lost) are sent to Meta, TikTok, Snapchat, LinkedIn and X, and your best customers become lookalike audiences. The String menu in Odoo opens the String inbox (WhatsApp, messages, website chat) inside Odoo, already signed in as the Odoo user.

- Module: `string_connector/` (technical name unchanged; the app was called "String Connector" before 18.0.1.1.1)
- Odoo version: 17.0 (this branch). Other versions live on their own branches.
- License: LGPL-3, free.

## Install

Copy `string_connector/` into your Odoo addons path, update the apps list, and install **String Leads & CAPI**. Then open **Settings > String**, paste your String address and the one-time pairing code from String (**Integrations > Odoo**), and click **Connect**.

## Upgrading from 18.0.1.0.x

To open String inside Odoo, an administrator connects again once (**Settings > String > Disconnect**, then **Connect** with a new pairing code). Until then, the String menu opens String in a new browser tab as before.

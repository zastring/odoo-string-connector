/** @odoo-module **/
import { Component } from "@odoo/owl";
import { registry } from "@web/core/registry";

// String inside Odoo: the String workspace, signed in as the Odoo user, in a frame filling the action area.
export class StringFrame extends Component {
    static template = "string_connector.StringFrame";
    static props = ["*"];
}

registry.category("actions").add("string_connector.frame", StringFrame);

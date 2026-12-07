from markupsafe import escape

from odoo import _, http
from odoo.exceptions import UserError
from odoo.http import request


class StringFrame(http.Controller):
    @http.route("/string_connector/frame", type="http", auth="user", methods=["GET"])
    def frame(self, **kwargs):
        """The String screen inside Odoo loads this page in its frame: String signs this Odoo user in."""
        try:
            url = request.env["res.config.settings"]._string_embed_url(request.env.user)
        except UserError as error:
            body = "<html><body style='font-family:sans-serif;padding:24px'><p>%s</p></body></html>" % escape(str(error))
            return request.make_response(body, headers=[("Content-Type", "text/html; charset=utf-8")], status=200)
        return request.redirect(url, code=303, local=False)

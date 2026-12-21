from markupsafe import escape

from odoo import _, http
from odoo.exceptions import UserError
from odoo.http import request

from ..models.res_config_settings import StringLinkRequired

PAGE = "<html><body style='font-family:sans-serif;padding:24px;max-width:520px'>%s</body></html>"


class StringFrame(http.Controller):
    @http.route("/string_connector/frame", type="http", auth="user", methods=["GET"])
    def frame(self, **kwargs):
        """The String screen inside Odoo loads this page in its frame: String signs this Odoo user in."""
        try:
            url = request.env["res.config.settings"]._string_embed_url(request.env.user)
        except StringLinkRequired as error:
            # A new tab: the String sign-in (password, two-step verification) runs outside Odoo's frame.
            body = PAGE % ("<p>%s</p><p><a href='%s' target='_blank' rel='noopener noreferrer'>%s</a></p>" % (
                escape(str(error)), escape(error.url), escape(_("Link my String account"))))
            return request.make_response(body, headers=[("Content-Type", "text/html; charset=utf-8")], status=200)
        except UserError as error:
            body = PAGE % ("<p>%s</p>" % escape(str(error)))
            return request.make_response(body, headers=[("Content-Type", "text/html; charset=utf-8")], status=200)
        return request.redirect(url, code=303, local=False)

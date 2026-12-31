# -*- coding: utf-8 -*-
"""Octorate webhook endpoint."""
from openerp import http
from openerp.http import Response, request

from .. import octorate_connect

ANSWERS = {200: 'OK', 400: 'Bad request', 401: 'Unauthorized'}

# Odoo takes any application/json request as JSON-RPC, which an `http` route
# refuses, and a `json` route cannot choose the status code nor see the raw
# envelope. Octorate posts plain JSON: handle this single path as HTTP.
_get_request = http.Root.get_request


def get_request(self, httprequest):
    if httprequest.path == octorate_connect.WEBHOOK_PATH:
        return http.HttpRequest(httprequest)
    return _get_request(self, httprequest)


http.Root.get_request = get_request


class OctorateWebhook(http.Controller):
    # public: the caller is authenticated by the signature of the content
    @http.route(octorate_connect.WEBHOOK_PATH, type='http', auth='public',
                methods=['POST'], csrf=False)
    def webhook(self, **params):
        event_model = request.env['channel.manager.webhook.event'].sudo()
        status = event_model._receive(request.httprequest.get_data())
        return Response(ANSWERS[status], status=status,
                        content_type='text/plain;charset=utf-8')

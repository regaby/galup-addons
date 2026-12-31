# -*- coding: utf-8 -*-
"""Octorate Connect REST client.

See doc/octorate_connect_contract.md. Errors are subclasses of
``OctorateConnectError`` whose message can be shown to the user. As in
``octorate_connect``, callers check permissions.
"""
import functools
from datetime import datetime, timedelta

import requests

from openerp import fields

from . import octorate_connect as connect

REFRESH_PATH = '/rest/v1/identity/refresh'
APP_LOGIN_PATH = '/rest/v1/identity/apilogin'
PORTAL_PATH = '/rest/v1/portal/apiportal'
SUBSCRIPTION_PATH = '/rest/v1/subscription'
# stored when Octorate created the portal but sent no usable id
UNKNOWN_PORTAL_ID = 'unknown'
SITE_URL = 'https://avemar.galup.com.ar'
# our own channel: we only push reservations, so no ARI nor content is asked
PORTAL = {
    'internalName': 'avemar_pms',
    'externalName': 'Avemar PMS',
    'website': SITE_URL,
    'loginUrl': SITE_URL,
    # required; the public Odoo company logo, so the URL resolves
    'banner': SITE_URL + '/logo.png',
    'requiresHotelId': False,
    # required; empty: no content is managed (null would mean "clear")
    'contentMetas': [],
}
# refresh the access token when it expires within this time
REFRESH_MARGIN = timedelta(minutes=5)
# the spec example of a refresh response carries no `expires_in`
ACCESS_LIFETIME = 86400


def _refresh(env):
    """Obtain and store a new access token, and return it."""
    response, name = connect.send(
        requests.post, 'POST', connect.get_base_url(env), REFRESH_PATH,
        data={
            'client_id': connect.get_param(env, 'client_id'),
            'client_secret': connect.get_param(env, 'client_secret'),
            'refresh_token': connect.get_param(env, 'refresh_token'),
        },
        timeout=connect.TIMEOUT,
    )
    if response.status_code != 200:
        raise connect.OctorateApiError(
            response.status_code, name,
            'Octorate rejected the token refresh')
    try:
        body = response.json()
        access_token = body['access_token']
        refresh_token = body.get('refresh_token')
        expires_in = int(body.get('expires_in') or ACCESS_LIFETIME)
    except (ValueError, KeyError, TypeError, AttributeError):
        access_token = None
    if not access_token:
        raise connect.OctorateConnectError(
            'Octorate did not return a new access token.')
    connect.store_tokens(env, access_token, refresh_token, expires_in)
    return access_token


def _access_token(env):
    token = connect.get_param(env, 'access_token')
    expiry = connect.get_param(env, 'token_expiry')
    if (not token or not expiry or fields.Datetime.from_string(expiry)
            <= datetime.utcnow() + REFRESH_MARGIN):
        return _refresh(env)
    return token


def call(env, method, path, params=None, json=None, timeout=connect.TIMEOUT,
         data=None):
    """Call an API `path` (``/rest/v1/...``) and return the parsed JSON.

    `data` is sent form encoded. Return None when the response body is empty.
    """
    if not connect.get_param(env, 'refresh_token'):
        raise connect.OctorateNotConnectedError()
    base_url = connect.get_base_url(env)
    token = _access_token(env)
    sender = functools.partial(requests.request, method)

    def attempt(token):
        return connect.send(
            sender, method, base_url, path,
            headers={'Authorization': 'Bearer %s' % token},
            params=params, json=json, data=data, timeout=timeout)

    response, name = attempt(token)
    if response.status_code == 401:
        # an unauthorized request was not executed: safe to send again
        response, name = attempt(_refresh(env))
    if not 200 <= response.status_code < 300:
        raise connect.OctorateApiError(response.status_code, name)
    if not response.content.strip():
        return None
    try:
        return response.json()
    except ValueError:
        raise connect.OctorateApiError(
            response.status_code,
            message='Octorate sent an unreadable response')


def _json_object(response):
    """Return the JSON object of a response, or an empty dict."""
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _app_token(env):
    """Return an application (``ApiOperations``) token. It is not stored."""
    client_id = connect.get_param(env, 'client_id')
    client_secret = connect.get_param(env, 'client_secret')
    if not client_id or not client_secret:
        raise connect.OctorateConnectError(
            'Set the Connect client id and client secret first.')
    # As in Octorate's authentication guide ("Admin Operations Flow"): only
    # client_id and client_secret, form-encoded, no grant_type. Verified on the
    # test environment on 2026-12-31 (the token reads /rest/v1/api/configuration).
    response, name = connect.send(
        requests.post, 'POST', connect.get_base_url(env), APP_LOGIN_PATH,
        data={
            'client_id': client_id,
            'client_secret': client_secret,
        },
        timeout=connect.TIMEOUT,
    )
    if not 200 <= response.status_code < 300:
        raise connect.OctorateApiError(
            response.status_code, name,
            'Octorate rejected the application login')
    body = _json_object(response)
    token = body.get('access_token') or body.get('accessToken')
    if not token:
        raise connect.OctorateConnectError(
            'Octorate did not return an application token.')
    return token


def create_portal(env):
    """Create our channel in Octorate and store its portal id.

    Return (HTTP status, response field names, portal id or None).
    """
    portal_id = connect.get_param(env, 'portal_id')
    if portal_id:
        raise connect.OctorateConnectError(
            'The Octorate channel was already created (portal id: %s). To '
            'create another one, first delete the system parameter '
            '%sportal_id.' % (portal_id, connect.PARAM_PREFIX))
    token = _app_token(env)
    try:
        response, name = connect.send(
            requests.post, 'POST', connect.get_base_url(env), PORTAL_PATH,
            headers={'Authorization': 'Bearer %s' % token},
            json=PORTAL, timeout=connect.TIMEOUT,
        )
    except connect.OctorateNotRespondingError:
        raise connect.OctorateConnectError(
            connect.NOT_RESPONDING + ' The channel may have been created: ask '
            'Octorate before pressing the button again.')
    if not 200 <= response.status_code < 300:
        raise connect.OctorateApiError(
            response.status_code, name,
            'Octorate rejected the channel creation')
    # the spec documents no response: accept a bare object or a `data` wrapper
    body = _json_object(response)
    if isinstance(body.get('data'), dict):
        body = body['data']
    portal_id = u'%s' % body.get('id', u'')
    portal_id = portal_id if portal_id.isdigit() else None
    connect.set_param(env, 'portal_id', portal_id or UNKNOWN_PORTAL_ID)
    fields_sent = sorted(
        key for key in body if connect.ERROR_NAME.match(key))
    return response.status_code, fields_sent, portal_id


def _active_subscriptions(env):
    """Return {(event, endpoint): enabled} of the existing subscriptions."""
    result = call(env, 'GET', SUBSCRIPTION_PATH)
    # undocumented response: accept a bare array, a `data` wrapper or nothing
    if isinstance(result, dict):
        result = result.get('data')
    elif result is None:
        result = []
    if not isinstance(result, list):
        # creating blindly could duplicate subscriptions
        raise connect.OctorateConnectError(
            'Octorate sent an unreadable subscription list, nothing was '
            'created.')
    return dict(
        ((item.get('type'), item.get('endpoint')), item.get('enabled'))
        for item in result if isinstance(item, dict))


def subscribe_webhooks(env):
    """Subscribe our endpoint to the reservation events it is missing.

    Return (endpoint, [(event, outcome)]). A creation failure is reported in
    the outcomes and stops the remaining ones, to save quota.
    """
    site = env['ir.config_parameter'].sudo().get_param('web.base.url') or ''
    if not site.lower().startswith('https://'):
        raise connect.OctorateConnectError(
            'The system parameter web.base.url must start with https:// to '
            'receive webhooks.')
    if not connect.get_param(env, 'webhook_key'):
        raise connect.OctorateConnectError(
            'Set the webhook signing key first: without it every delivery is '
            'rejected.')
    endpoint = site.rstrip('/') + connect.WEBHOOK_PATH
    existing = _active_subscriptions(env)
    outcomes = []
    failed = False
    for event in connect.WEBHOOK_EVENTS:
        if (event, endpoint) in existing:
            outcome = u'already subscribed'
            if existing[event, endpoint] is False:
                outcome += u' (disabled in Octorate)'
        elif failed:
            outcome = u'not tried'
        else:
            try:
                call(env, 'POST', '%s/%s' % (SUBSCRIPTION_PATH, event),
                     data={'url': endpoint})
                outcome = u'subscribed'
            except connect.OctorateConnectError as error:
                failed = True
                outcome = u'failed: %s' % unicode(error)
        outcomes.append((event, outcome))
    return endpoint, outcomes

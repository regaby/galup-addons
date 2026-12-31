# -*- coding: utf-8 -*-
"""Octorate Connect configuration and OAuth authorization-code flow.

See doc/octorate_connect_contract.md. Configuration and tokens live in
``ir.config_parameter``, readable by system administrators only. Functions
taking ``env`` access them with superuser rights: callers check permissions.
"""
import binascii
import hmac
import json
import logging
import os
import re
import time
import urllib
from datetime import datetime, timedelta

import requests

from openerp import fields

from .octorate import OCTORATE_CA_BUNDLE

_logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = 'https://api.octorate.com/connect'
AUTHORIZATION_URL = 'https://admin.octorate.com/octobook/identity/oauth.xhtml'
TOKEN_PATH = '/rest/v1/identity/token'
CALLBACK_PATH = '/octorate/oauth/callback'
WEBHOOK_PATH = '/octorate/webhook'
# webhook events we subscribe to and import
WEBHOOK_EVENTS = (
    'RESERVATION_CREATED',
    'RESERVATION_CHANGE',
    'RESERVATION_CANCELLED',
)
PARAM_PREFIX = 'octorate.connect.'
# seconds
TIMEOUT = 15
STATE_LIFETIME = 600
NOT_RESPONDING = 'Octorate is not responding, try again in a few minutes.'
# no spaces nor hyphens: free text and token-like values are never taken
ERROR_NAME = re.compile(r'^[A-Za-z0-9_.]{1,60}$')


class OctorateConnectError(Exception):
    """The message is meant to be shown to the administrator."""


class OctorateNotConnectedError(OctorateConnectError):
    def __init__(self):
        super(OctorateNotConnectedError, self).__init__(
            'Odoo is not connected to Octorate. An administrator must press '
            '"Connect to Octorate" in the Channel Manager settings.')


class OctorateNotRespondingError(OctorateConnectError):
    def __init__(self):
        super(OctorateNotRespondingError, self).__init__(NOT_RESPONDING)


class OctorateApiError(OctorateConnectError):
    """Octorate answered with an error: `status` and `name` (may be None)."""

    def __init__(self, status, name=None,
                 message='Octorate rejected the request'):
        detail = 'HTTP %s, %s' % (status, name) if name else 'HTTP %s' % status
        super(OctorateApiError, self).__init__(
            '%s (%s).' % (message, detail))
        self.status = status
        self.name = name


def get_param(env, name):
    return env['ir.config_parameter'].sudo().get_param(PARAM_PREFIX + name)


def set_param(env, name, value):
    """Store a parameter; an empty value removes it."""
    env['ir.config_parameter'].sudo().set_param(
        PARAM_PREFIX + name, value or False, groups=['base.group_system'])


def get_base_url(env):
    return get_param(env, 'base_url') or DEFAULT_BASE_URL


def get_redirect_uri(env):
    web_base_url = env['ir.config_parameter'].sudo().get_param('web.base.url')
    return (web_base_url or '').rstrip('/') + CALLBACK_PATH


def _utf8(value):
    if isinstance(value, unicode):
        return value.encode('utf-8')
    return value or ''


def build_authorization_url(client_id, redirect_uri, state):
    query = urllib.urlencode([
        ('client_id', _utf8(client_id)),
        ('redirect_uri', _utf8(redirect_uri)),
        ('state', _utf8(state)),
    ])
    return '%s?%s' % (AUTHORIZATION_URL, query)


def start_authorization(env):
    """Return the Octorate authorization URL for a new, single-use state."""
    client_id = get_param(env, 'client_id')
    if not client_id or not get_param(env, 'client_secret'):
        raise OctorateConnectError(
            'Set the Connect client id and client secret first.')
    state = binascii.hexlify(os.urandom(32))
    redirect_uri = get_redirect_uri(env)
    # the token exchange must send the very same redirect_uri
    set_param(env, 'oauth_state', json.dumps({
        'state': state,
        'created': int(time.time()),
        'redirect_uri': redirect_uri,
    }))
    return build_authorization_url(client_id, redirect_uri, state)


def _consume_state(env, state):
    """Return the pending authorization matching `state` and discard it."""
    stored = get_param(env, 'oauth_state')
    if not stored or not state:
        return None
    pending = json.loads(stored)
    # a mismatch keeps the pending one: a forged call must not cancel it
    if not hmac.compare_digest(_utf8(pending['state']), _utf8(state)):
        return None
    set_param(env, 'oauth_state', False)
    if time.time() - pending['created'] > STATE_LIFETIME:
        return None
    return pending


def _error_name(response):
    """Return the error name of an Octorate (or OAuth) error body, or None."""
    try:
        body = response.json()
        name = body.get('type') or body.get('error')
    except (ValueError, AttributeError):
        return None
    if isinstance(name, basestring) and ERROR_NAME.match(name):
        return str(name)
    return None


def send(sender, method, base_url, path, **kwargs):
    """Call `sender(url, **kwargs)`. Return (response, error name).

    Only the method, path, status, error name and duration are logged: URLs,
    headers and bodies may carry secrets or guest data.
    """
    if not base_url.lower().startswith('https://'):
        raise OctorateConnectError('The Connect base URL must use https.')
    started = time.time()

    def elapsed():
        return int((time.time() - started) * 1000)

    try:
        response = sender(
            base_url.rstrip('/') + path, verify=OCTORATE_CA_BUNDLE,
            allow_redirects=False, **kwargs)
    except requests.RequestException as error:
        _logger.error('Octorate %s %s failed: %s after %d ms',
                      method, path, type(error).__name__, elapsed())
        raise OctorateNotRespondingError()
    if 200 <= response.status_code < 300:
        _logger.info('Octorate %s %s returned HTTP %s in %d ms',
                     method, path, response.status_code, elapsed())
        return response, None
    name = _error_name(response)
    _logger.error('Octorate %s %s returned HTTP %s %s in %d ms',
                  method, path, response.status_code, name or '-', elapsed())
    return response, name


def exchange_code(base_url, client_id, client_secret, code, redirect_uri):
    """Exchange an authorization code for (access, refresh, lifetime)."""
    response, name = send(
        requests.post, 'POST', base_url, TOKEN_PATH,
        data={
            'client_id': client_id,
            'client_secret': client_secret,
            'code': code,
            'redirect_uri': redirect_uri,
            'grant_type': 'code',
        },
        timeout=TIMEOUT,
    )
    # never log or show the body: it may carry tokens or echo the request
    if response.status_code != 200:
        raise OctorateApiError(response.status_code, name,
                               'Octorate rejected the token request')
    try:
        body = response.json()
        access_token = body['access_token']
        refresh_token = body['refresh_token']
        expires_in = int(body['expires_in'])
    except (ValueError, KeyError, TypeError):
        access_token = refresh_token = expires_in = None
    if not access_token or not refresh_token or not expires_in > 0:
        _logger.error('Octorate token response lacks the expected fields')
        raise OctorateConnectError('Octorate did not return the tokens.')
    return access_token, refresh_token, expires_in


def store_tokens(env, access_token, refresh_token, expires_in):
    """An empty `refresh_token` keeps the stored one."""
    expiry = datetime.utcnow() + timedelta(seconds=expires_in)
    set_param(env, 'access_token', access_token)
    if refresh_token:
        set_param(env, 'refresh_token', refresh_token)
    set_param(env, 'token_expiry', fields.Datetime.to_string(expiry))


def get_connection_status(env):
    # the refresh token does not expire, the access token is renewable
    if not get_param(env, 'refresh_token'):
        return 'Not connected'
    return 'Connected (access token expires %s UTC)' % get_param(
        env, 'token_expiry')


def complete_authorization(env, params):
    """Handle the callback query. Return (success, message).

    Failures are returned instead of raised so that the transaction commits
    and a used state stays discarded.
    """
    pending = _consume_state(env, params.get('state'))
    if pending is None:
        _logger.warning('Octorate callback with an invalid or expired state')
        return False, (
            'Invalid or expired authorization request. Start again from the '
            'Channel Manager settings.')
    if params.get('error'):
        _logger.warning('Octorate callback reported an authorization error')
        return False, u'Octorate did not authorize the connection: %s' % (
            params['error'][:100])
    if not params.get('code'):
        return False, 'Octorate did not send an authorization code.'
    try:
        tokens = exchange_code(
            get_base_url(env),
            get_param(env, 'client_id'),
            get_param(env, 'client_secret'),
            params['code'],
            pending['redirect_uri'])
    except OctorateConnectError as error:
        return False, unicode(error)
    store_tokens(env, *tokens)
    _logger.info('Octorate Connect authorization completed')
    return True, 'Connected to Octorate.'

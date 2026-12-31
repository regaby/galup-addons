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


def call(env, method, path, params=None, json=None, timeout=connect.TIMEOUT):
    """Call an API `path` (``/rest/v1/...``) and return the parsed JSON.

    Return None when the response body is empty.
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
            params=params, json=json, timeout=timeout)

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

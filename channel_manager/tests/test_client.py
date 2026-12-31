# -*- coding: utf-8 -*-
"""Octorate Connect API client.

No test reaches the network: ``requests.request`` and ``requests.post`` are
always mocked and every credential is a fake value.
"""
import json
import logging
from datetime import datetime, timedelta

import mock
import requests

from openerp import fields
from openerp.exceptions import AccessError, UserError
from openerp.tests import common

from .. import octorate_client as client
from .. import octorate_connect as connect
from ..octorate import OCTORATE_CA_BUNDLE

SETTINGS_MODEL = 'channel.manager.config.settings'
BASE_URL = 'https://connect.example.com/connect'
REFRESH_URL = BASE_URL + '/rest/v1/identity/refresh'
NOT_RESPONDING = u'Octorate is not responding, try again in a few minutes.'
SECRETS = ('fake-client-secret', 'fake-access', 'fake-refresh',
           'new-access', 'new-refresh', 'Bearer', 'body-marker')


def reply(status=200, body=None, content=None):
    if content is None:
        content = '' if body is None else json.dumps(body)
    response = mock.Mock(status_code=status, content=content)
    response.json.side_effect = lambda: json.loads(content)
    return response


def refresh_reply(**extra):
    return reply(body=dict(
        {'access_token': 'new-access', 'expires_in': 86400}, **extra))


def error_reply(status, name):
    return reply(status, {'type': name, 'message': 'body-marker'})


class Capture(logging.Handler):
    def __init__(self):
        logging.Handler.__init__(self)
        self.lines = []

    def emit(self, record):
        self.lines.append(self.format(record))


# Post-install: at-install tests are skipped on databases without demo data.
@common.at_install(False)
@common.post_install(True)
class TestOctorateClient(common.TransactionCase):

    def setUp(self):
        super(TestOctorateClient, self).setUp()
        self.request = self.patch_requests('request', reply(body={'ok': True}))
        self.post = self.patch_requests('post', refresh_reply())
        self.env['ir.config_parameter'].search(
            [('key', '=like', 'octorate.connect.%')]).unlink()
        for name, value in (('base_url', BASE_URL),
                            ('client_id', 'fake-client-id'),
                            ('client_secret', 'fake-client-secret'),
                            ('accommodation_id', '237887'),
                            ('access_token', 'fake-access'),
                            ('refresh_token', 'fake-refresh')):
            connect.set_param(self.env, name, value)
        self.expire_in(hours=12)
        self.logs = Capture()
        logger = logging.getLogger('openerp.addons.channel_manager')
        logger.addHandler(self.logs)
        self.addCleanup(logger.removeHandler, self.logs)

    def patch_requests(self, name, response):
        patcher = mock.patch.object(requests, name, return_value=response)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def expire_in(self, **delta):
        connect.set_param(
            self.env, 'token_expiry', fields.Datetime.to_string(
                datetime.utcnow() + timedelta(**delta)))

    def param(self, name):
        return connect.get_param(self.env, name)

    def call(self, method='GET', path='/rest/v1/thing', **kwargs):
        return client.call(self.env, method, path, **kwargs)

    def bearer(self, index=-1):
        return self.request.call_args_list[index][1]['headers'][
            'Authorization']

    def assertNothingSensitiveLogged(self):
        logged = '\n'.join(self.logs.lines)
        self.assertTrue(logged)
        for secret in SECRETS:
            self.assertNotIn(secret, logged)

    # Request

    def test_request(self):
        result = self.call(params={'page': 1})

        self.assertEqual(result, {'ok': True})
        args, kwargs = self.request.call_args
        self.assertEqual(args, ('GET', BASE_URL + '/rest/v1/thing'))
        self.assertEqual(kwargs['headers'],
                         {'Authorization': 'Bearer fake-access'})
        self.assertEqual(kwargs['params'], {'page': 1})
        self.assertIsNone(kwargs['json'])
        self.assertEqual(kwargs['verify'], OCTORATE_CA_BUNDLE)
        self.assertEqual(kwargs['timeout'], 15)
        self.assertFalse(kwargs['allow_redirects'])
        self.assertFalse(self.post.called)
        self.assertNothingSensitiveLogged()

    def test_request_with_json_body_and_timeout(self):
        self.call('POST', json={'refer': 'x'}, timeout=5)

        kwargs = self.request.call_args[1]
        self.assertEqual(kwargs['json'], {'refer': 'x'})
        self.assertEqual(kwargs['timeout'], 5)

    def test_empty_body_is_none(self):
        self.request.return_value = reply()

        self.assertIsNone(self.call('POST'))

    def test_unreadable_body_is_an_api_error(self):
        self.request.return_value = reply(content='<html>body-marker</html>')

        with self.assertRaises(connect.OctorateApiError) as caught:
            self.call()
        self.assertNotIn('body-marker', unicode(caught.exception))

    def test_not_connected(self):
        connect.set_param(self.env, 'refresh_token', False)

        with self.assertRaises(connect.OctorateNotConnectedError) as caught:
            self.call()
        self.assertIn('Connect to Octorate', unicode(caught.exception))
        self.assertFalse(self.request.called)
        self.assertFalse(self.post.called)

    def test_plain_http_is_refused(self):
        connect.set_param(self.env, 'base_url', 'http://connect.example.com')

        with self.assertRaises(connect.OctorateConnectError):
            self.call()
        self.assertFalse(self.request.called)

    # Refresh

    def test_refresh_near_expiry(self):
        self.expire_in(minutes=4)
        before = datetime.utcnow().replace(microsecond=0)

        self.call()

        args, kwargs = self.post.call_args
        self.assertEqual(args, (REFRESH_URL,))
        self.assertEqual(kwargs['data'], {
            'client_id': 'fake-client-id',
            'client_secret': 'fake-client-secret',
            'refresh_token': 'fake-refresh',
        })
        self.assertNotIn('params', kwargs)
        self.assertEqual(kwargs['verify'], OCTORATE_CA_BUNDLE)
        self.assertEqual(kwargs['timeout'], 15)
        self.assertFalse(kwargs['allow_redirects'])
        self.assertEqual(self.bearer(), 'Bearer new-access')
        self.assertEqual(self.param('access_token'), 'new-access')
        self.assertEqual(self.param('refresh_token'), 'fake-refresh')
        expiry = fields.Datetime.from_string(self.param('token_expiry'))
        self.assertTrue(expiry >= before + timedelta(seconds=86400))
        self.assertNothingSensitiveLogged()

    def test_refresh_stores_a_new_refresh_token(self):
        self.expire_in(minutes=-1)
        self.post.return_value = refresh_reply(refresh_token='new-refresh')

        self.call()

        self.assertEqual(self.param('refresh_token'), 'new-refresh')

    def test_refresh_without_stored_expiry(self):
        connect.set_param(self.env, 'token_expiry', False)

        self.call()

        self.assertEqual(self.post.call_count, 1)

    def test_refresh_without_lifetime_assumes_24_hours(self):
        self.expire_in(minutes=1)
        self.post.return_value = reply(body={'access_token': 'new-access'})

        self.call()

        expiry = fields.Datetime.from_string(self.param('token_expiry'))
        self.assertTrue(expiry > datetime.utcnow() + timedelta(hours=23))

    def test_refresh_without_access_token_fails(self):
        self.expire_in(minutes=1)
        self.post.return_value = reply(body={'expires_in': 86400})

        with self.assertRaises(connect.OctorateConnectError):
            self.call()
        self.assertFalse(self.request.called)
        self.assertEqual(self.param('access_token'), 'fake-access')

    def test_refresh_rejected_reports_error_name(self):
        self.expire_in(minutes=1)
        self.post.return_value = error_reply(403, 'ApiSecurityException')

        with self.assertRaises(connect.OctorateApiError) as caught:
            self.call()
        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(caught.exception.name, 'ApiSecurityException')
        self.assertFalse(self.request.called)
        self.assertNothingSensitiveLogged()

    # 401

    def test_unauthorized_refreshes_and_retries_once(self):
        self.request.side_effect = [reply(401), reply(body=[1])]

        self.assertEqual(self.call(), [1])

        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(self.bearer(0), 'Bearer fake-access')
        self.assertEqual(self.bearer(1), 'Bearer new-access')

    def test_second_unauthorized_is_an_api_error(self):
        self.request.return_value = error_reply(401, 'ApiKeyInvalid')

        with self.assertRaises(connect.OctorateApiError) as caught:
            self.call()

        self.assertEqual(caught.exception.status, 401)
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(self.post.call_count, 1)
        self.assertNothingSensitiveLogged()

    # Errors

    def test_network_errors(self):
        for error in (requests.Timeout('body-marker'),
                      requests.ConnectionError('body-marker')):
            self.request.side_effect = error
            with self.assertRaises(
                    connect.OctorateNotRespondingError) as caught:
                self.call()
            self.assertEqual(unicode(caught.exception), NOT_RESPONDING)
        self.assertNothingSensitiveLogged()

    def test_network_error_while_refreshing(self):
        self.expire_in(minutes=1)
        self.post.side_effect = requests.Timeout()

        with self.assertRaises(connect.OctorateNotRespondingError):
            self.call()
        self.assertFalse(self.request.called)

    def test_api_error_exposes_octorate_error_name(self):
        self.request.return_value = error_reply(403, 'WrongEnviroment')

        with self.assertRaises(connect.OctorateApiError) as caught:
            self.call('POST', json={'guest': 'body-marker'})

        error = caught.exception
        self.assertEqual((error.status, error.name), (403, 'WrongEnviroment'))
        self.assertEqual(
            unicode(error),
            u'Octorate rejected the request (HTTP 403, WrongEnviroment).')
        logged = '\n'.join(self.logs.lines)
        for text in ('POST', '/rest/v1/thing', '403', 'WrongEnviroment', 'ms'):
            self.assertIn(text, logged)
        self.assertNothingSensitiveLogged()

    def test_unusable_error_bodies_give_no_name(self):
        for response in (
                reply(500, content='<html>body-marker</html>'),
                reply(500, ['body-marker']),
                reply(500, {'type': 'body-marker with spaces'}),
                reply(302)):
            self.request.return_value = response
            with self.assertRaises(connect.OctorateApiError) as caught:
                self.call()
            self.assertIsNone(caught.exception.name)
        self.assertNothingSensitiveLogged()

    def test_exchange_code_reports_error_name(self):
        self.post.return_value = error_reply(403, 'ApiQuotaException')

        with self.assertRaises(connect.OctorateApiError) as caught:
            connect.exchange_code(
                BASE_URL, 'fake-client-id', 'fake-client-secret', 'fake-code',
                'https://odoo.example.com/callback')

        self.assertIn('403', unicode(caught.exception))
        self.assertIn('ApiQuotaException', unicode(caught.exception))
        self.assertIn('ApiQuotaException', '\n'.join(self.logs.lines))
        self.assertNothingSensitiveLogged()

    # Settings

    def test_saving_removes_all_whitespace_from_credentials(self):
        self.env[SETTINGS_MODEL].create({
            'connect_client_id': u' fake \tid\n',
            'connect_client_secret': u'fake-cli ent\r\n-se\xa0cret ',
            'connect_webhook_key': u'whsec_ fake',
            'connect_accommodation_id': u' 237887\n',
            'connect_channel_id': u' 999 ',
        }).execute()

        self.assertEqual(self.param('client_id'), 'fakeid')
        self.assertEqual(self.param('client_secret'), 'fake-client-secret')
        self.assertEqual(self.param('webhook_key'), 'whsec_fake')
        self.assertEqual(self.param('accommodation_id'), '237887')
        self.assertEqual(self.param('channel_id'), '999')

    def test_saving_rejects_non_numeric_ids(self):
        for field in ('connect_accommodation_id', 'connect_channel_id'):
            record = self.env[SETTINGS_MODEL].create({field: '23 7887'})
            with self.assertRaises(UserError):
                record.set_connect_params()

    # Test connection

    def connection_message(self, body, **values):
        self.request.return_value = reply(body=body)
        record = self.env[SETTINGS_MODEL].create(values)
        with self.assertRaises(UserError) as caught:
            record.test_octorate_connection()
        return unicode(caught.exception.args[0])

    def test_connection_lists_accommodations(self):
        accommodations = [{'id': '237887', 'name': u'Ap\xe1rt Test'},
                          {'id': '1', 'name': 'Other'}]
        for body in (accommodations, {'data': accommodations}):
            message = self.connection_message(body)

            self.assertEqual(
                self.request.call_args[0],
                ('GET', BASE_URL + '/rest/v1/accommodation'))
            self.assertIn(u'237887 - Ap\xe1rt Test', message)
            self.assertIn(u'1 - Other', message)
            self.assertNotIn('Warning', message)

    def test_connection_warns_on_accommodation_mismatch(self):
        message = self.connection_message(
            [{'id': '1', 'name': 'Other'}],
            connect_accommodation_id='237887')

        self.assertIn('Warning', message)
        self.assertIn('237887', message)

    def test_connection_without_configured_accommodation(self):
        connect.set_param(self.env, 'accommodation_id', False)

        message = self.connection_message([{'id': '1', 'name': 'Other'}])

        self.assertIn('Warning', message)

    def test_connection_with_unexpected_response(self):
        for body in ({'ok': True}, [], None):
            message = self.connection_message(body)

            self.assertIn('no accommodation', message)

    def test_connection_shows_client_errors(self):
        connect.set_param(self.env, 'refresh_token', False)

        message = self.connection_message([])

        self.assertIn('not connected', message)

    def test_connection_is_admin_only(self):
        groups = [self.env.ref('base.group_user').id,
                  self.env.ref('channel_manager.group_channel_manager').id]
        user = self.env['res.users'].with_context(
            no_reset_password=True).create({
                'name': 'Octorate client user',
                'login': 'octorate_client_user',
                'groups_id': [(6, 0, groups)],
            })
        record = self.env[SETTINGS_MODEL].sudo(user).create({})

        with self.assertRaises(AccessError):
            record.test_octorate_connection()
        self.assertFalse(self.request.called)

# -*- coding: utf-8 -*-
"""Octorate Connect configuration and OAuth authorization-code flow.

No test reaches the network: ``requests.post`` is always mocked and every
credential is a fake value.
"""
import json
import urlparse
from datetime import datetime, timedelta

import mock
import requests

from openerp import fields, http
from openerp.exceptions import AccessError
from openerp.tests import common

from .. import octorate_connect as connect
from ..controllers import controllers
from ..octorate import OCTORATE_CA_BUNDLE
from .test_connect_contract import load_fixture

SETTINGS_MODEL = 'channel.manager.config.settings'
BASE_URL = 'https://odoo.example.com'
REDIRECT_URI = BASE_URL + '/octorate/oauth/callback'
SETTINGS = {
    'connect_base_url': 'https://connect.example.com/connect',
    'connect_client_id': 'fake+client&id',
    'connect_client_secret': 'fake-client-secret',
    'connect_webhook_key': 'whsec_fake',
    'connect_accommodation_id': '237887',
    'connect_channel_id': '999',
}
TOKEN_PARAMS = ('access_token', 'refresh_token', 'token_expiry')


def token_response(status=200, body=None):
    response = mock.Mock(status_code=status)
    if body is None:
        body = load_fixture('token_response.json')
    if isinstance(body, Exception):
        response.json.side_effect = body
    else:
        response.json.return_value = body
    return response


# Post-install: at-install tests are skipped on databases without demo data.
@common.at_install(False)
@common.post_install(True)
class TestOctorateOAuth(common.TransactionCase):

    def setUp(self):
        super(TestOctorateOAuth, self).setUp()
        patcher = mock.patch.object(
            requests, 'post', return_value=token_response())
        self.post = patcher.start()
        self.addCleanup(patcher.stop)
        icp = self.env['ir.config_parameter']
        icp.search([('key', '=like', 'octorate.connect.%')]).unlink()
        icp.set_param('web.base.url', BASE_URL)

    def param(self, name):
        return connect.get_param(self.env, name)

    def configure(self):
        for field, value in SETTINGS.items():
            connect.set_param(self.env, field[len('connect_'):], value)

    def start(self):
        """Start an authorization and return the state sent to Octorate."""
        self.configure()
        url = connect.start_authorization(self.env)
        query = urlparse.parse_qs(urlparse.urlparse(url).query)
        return query['state'][0]

    def callback(self, **params):
        return connect.complete_authorization(self.env, params)

    def assertNoTokens(self):
        for name in TOKEN_PARAMS:
            self.assertFalse(self.param(name), '%s was stored' % name)

    def plain_user(self):
        groups = [self.env.ref('base.group_user').id,
                  self.env.ref('channel_manager.group_channel_manager').id]
        return self.env['res.users'].with_context(
            no_reset_password=True).create({
                'name': 'Octorate test user',
                'login': 'octorate_test_user',
                'groups_id': [(6, 0, groups)],
            })

    # Authorization URL

    def test_authorization_url_encodes_params_and_stores_state(self):
        self.configure()
        url = connect.start_authorization(self.env)

        base, query = url.split('?', 1)
        self.assertEqual(
            base,
            'https://admin.octorate.com/octobook/identity/oauth.xhtml')
        self.assertNotIn(' ', query)
        self.assertNotIn(REDIRECT_URI, query)
        params = urlparse.parse_qs(query)
        self.assertEqual(params['client_id'], ['fake+client&id'])
        self.assertEqual(params['redirect_uri'], [REDIRECT_URI])
        state = params['state'][0]
        self.assertTrue(len(state) >= 32)
        self.assertEqual(
            json.loads(self.param('oauth_state'))['state'], state)

    def test_state_is_random(self):
        self.assertNotEqual(self.start(), self.start())

    def test_authorization_needs_client_credentials(self):
        with self.assertRaises(connect.OctorateConnectError):
            connect.start_authorization(self.env)

    # Callback

    def test_callback_stores_tokens(self):
        state = self.start()
        before = datetime.utcnow().replace(microsecond=0)

        ok, _message = self.callback(code='fake-code', state=state)

        self.assertTrue(ok)
        self.assertEqual(self.param('access_token'), 'fixture-access-token')
        self.assertEqual(self.param('refresh_token'), 'fixture-refresh-token')
        expiry = fields.Datetime.from_string(self.param('token_expiry'))
        lifetime = timedelta(seconds=86400)
        self.assertTrue(
            before + lifetime <= expiry <= datetime.utcnow() + lifetime)

    def test_exchange_request(self):
        state = self.start()

        self.callback(code='fake-code', state=state)

        self.assertEqual(self.post.call_count, 1)
        args, kwargs = self.post.call_args
        self.assertEqual(
            args[0],
            'https://connect.example.com/connect/rest/v1/identity/token')
        # a dict in `data` is what makes requests send a form
        self.assertEqual(kwargs['data'], {
            'client_id': 'fake+client&id',
            'client_secret': 'fake-client-secret',
            'code': 'fake-code',
            'redirect_uri': REDIRECT_URI,
            'grant_type': 'code',
        })
        self.assertNotIn('json', kwargs)
        self.assertEqual(kwargs['verify'], OCTORATE_CA_BUNDLE)
        self.assertEqual(kwargs['timeout'], 15)
        self.assertFalse(kwargs['allow_redirects'])

    def test_redirect_uri_is_the_one_authorized(self):
        state = self.start()
        self.env['ir.config_parameter'].set_param(
            'web.base.url', 'http://other.example.com')

        self.callback(code='fake-code', state=state)

        self.assertEqual(
            self.post.call_args[1]['data']['redirect_uri'], REDIRECT_URI)

    def test_callback_rejects_wrong_state(self):
        state = self.start()

        for params in ({'code': 'c', 'state': 'forged'},
                       {'code': 'c', 'state': u'forg\xe9'},
                       {'code': 'c'}):
            self.assertFalse(self.callback(**params)[0])

        self.assertFalse(self.post.called)
        self.assertNoTokens()
        # a forged call does not cancel the pending authorization
        self.assertTrue(self.callback(code='c', state=state)[0])

    def test_callback_rejects_missing_state(self):
        self.configure()

        self.assertFalse(self.callback(code='c', state='anything')[0])
        self.assertFalse(self.post.called)

    def test_callback_rejects_expired_state(self):
        state = self.start()
        stored = json.loads(self.param('oauth_state'))
        stored['created'] -= 601
        connect.set_param(self.env, 'oauth_state', json.dumps(stored))

        self.assertFalse(self.callback(code='c', state=state)[0])
        self.assertFalse(self.post.called)
        self.assertNoTokens()

    def test_callback_rejects_reused_state(self):
        state = self.start()
        self.assertTrue(self.callback(code='c', state=state)[0])

        self.assertFalse(self.callback(code='c', state=state)[0])
        self.assertEqual(self.post.call_count, 1)

    def test_callback_reports_authorization_error(self):
        state = self.start()

        ok, message = self.callback(error='access_denied', state=state)

        self.assertFalse(ok)
        self.assertIn('access_denied', message)
        self.assertFalse(self.post.called)
        self.assertFalse(self.param('oauth_state'))

    def test_callback_without_code(self):
        state = self.start()

        self.assertFalse(self.callback(state=state)[0])
        self.assertFalse(self.post.called)

    def test_failed_exchange_stores_nothing(self):
        self.post.return_value = token_response(status=401)
        state = self.start()

        ok, message = self.callback(code='fake-code', state=state)

        self.assertFalse(ok)
        self.assertIn('401', message)
        self.assertNoTokens()

    def test_unusable_token_response_stores_nothing(self):
        incomplete = load_fixture('token_response.json')
        del incomplete['refresh_token']
        bad_expiry = dict(load_fixture('token_response.json'), expires_in='x')
        for body in (incomplete, bad_expiry, [], ValueError('not JSON')):
            self.post.return_value = token_response(body=body)
            state = self.start()
            self.assertFalse(self.callback(code='c', state=state)[0])
            self.assertNoTokens()

    def test_network_error_stores_nothing(self):
        self.post.side_effect = requests.Timeout()
        state = self.start()

        self.assertFalse(self.callback(code='c', state=state)[0])
        self.assertNoTokens()

    def test_secrets_are_never_sent_over_plain_http(self):
        state = self.start()
        connect.set_param(self.env, 'base_url', 'http://connect.example.com')

        self.assertFalse(self.callback(code='c', state=state)[0])
        self.assertFalse(self.post.called)

    def test_logs_do_not_leak_secrets(self):
        with mock.patch.object(connect, '_logger') as logger:
            state = self.start()
            self.callback(code='fake-code', state=state)
            self.post.return_value = token_response(status=400)
            self.callback(code='fake-code', state=self.start())

        logged = repr(logger.mock_calls)
        for secret in ('fake-client-secret', 'fake-code', state,
                       'fixture-access-token', 'fixture-refresh-token'):
            self.assertNotIn(secret, logged)

    # Settings

    def test_settings_round_trip(self):
        settings = self.env[SETTINGS_MODEL]
        settings.create(dict(SETTINGS)).execute()

        for field, value in SETTINGS.items():
            self.assertEqual(self.param(field[len('connect_'):]), value)
        defaults = settings.default_get(settings.fields_get().keys())
        for field, value in SETTINGS.items():
            self.assertEqual(defaults[field], value)
        self.assertEqual(defaults['connect_redirect_uri'], REDIRECT_URI)
        # saving again what the form shows keeps the values
        settings.create(defaults).execute()
        for field, value in SETTINGS.items():
            self.assertEqual(self.param(field[len('connect_'):]), value)

    def test_settings_default_base_url(self):
        settings = self.env[SETTINGS_MODEL]
        defaults = settings.default_get(['connect_base_url'])

        self.assertEqual(
            defaults['connect_base_url'],
            'https://api.octorate.com/connect')

    def test_settings_connection_status(self):
        settings = self.env[SETTINGS_MODEL]
        status = settings.default_get(['connect_status'])['connect_status']
        self.assertEqual(status, 'Not connected')

        self.callback(code='fake-code', state=self.start())

        status = settings.default_get(['connect_status'])['connect_status']
        self.assertIn(self.param('token_expiry'), status)
        self.assertNotIn('fixture-', status)

    def test_connect_button_saves_form_and_redirects(self):
        record = self.env[SETTINGS_MODEL].create(dict(SETTINGS))

        action = record.connect_octorate()

        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertEqual(action['target'], 'self')
        self.assertIn('state=', action['url'])
        self.assertEqual(self.param('client_secret'), 'fake-client-secret')

    # Access

    def test_secrets_are_admin_only(self):
        self.env[SETTINGS_MODEL].create(dict(SETTINGS)).execute()
        self.callback(code='fake-code', state=self.start())
        user = self.plain_user()

        icp = self.env['ir.config_parameter'].sudo(user)
        for name in ('client_secret', 'webhook_key') + TOKEN_PARAMS:
            self.assertFalse(icp.get_param('octorate.connect.' + name))

        record = self.env[SETTINGS_MODEL].search([], limit=1, order='id desc')
        with self.assertRaises(AccessError):
            record.sudo(user).read(['connect_client_secret'])
        settings = self.env[SETTINGS_MODEL].sudo(user)
        defaults = settings.default_get(settings.fields_get().keys())
        self.assertFalse(
            [key for key in defaults if key.startswith('connect_')])

    def test_non_admin_cannot_change_or_connect(self):
        self.configure()
        user = self.plain_user()
        settings = self.env[SETTINGS_MODEL].sudo(user)
        record = settings.create({})

        record.set_connect_params()

        self.assertEqual(self.param('client_secret'), 'fake-client-secret')
        with self.assertRaises(AccessError):
            record.connect_octorate()
        self.assertFalse(self.param('oauth_state'))

    # Controller

    def http_callback(self, env, **params):
        # openerp's Response reads the global request, unbound in tests
        request = mock.Mock(env=env, endpoint=None)
        with mock.patch.object(controllers, 'request', request), \
                mock.patch.object(http, 'request', request):
            return controllers.OctorateOAuth().callback(**params)

    def test_route_rejects_non_admin_and_keeps_state(self):
        state = self.start()
        env = self.env(user=self.plain_user())

        response = self.http_callback(env, code='c', state=state)

        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.post.called)
        self.assertTrue(self.param('oauth_state'))

    def test_route_redirects_to_settings_on_success(self):
        state = self.start()

        response = self.http_callback(self.env, code='c', state=state)

        action = self.env.ref(
            'channel_manager.action_hr_channel_manager_configuration')
        self.assertEqual(response.status_code, 303)
        self.assertIn('action=%d' % action.id, response.headers['Location'])

    def test_route_shows_escaped_error_page(self):
        state = self.start()

        response = self.http_callback(
            self.env, error='<script>x</script>', state=state)

        self.assertEqual(response.status_code, 400)
        page = response.get_data()
        self.assertNotIn('<script>', page)
        self.assertIn('&lt;script&gt;', page)

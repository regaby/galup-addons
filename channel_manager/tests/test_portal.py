# -*- coding: utf-8 -*-
"""Creation of our own channel (API portal).

No test reaches the network: ``requests.post`` and ``requests.request`` are
always mocked and every credential is a fake value.
"""
import logging

import mock
import requests

from openerp.exceptions import AccessError, UserError
from openerp.tests import common

from .. import octorate_connect as connect
from ..octorate import OCTORATE_CA_BUNDLE
from .test_client import Capture, error_reply, reply

SETTINGS_MODEL = 'channel.manager.config.settings'
BASE_URL = 'https://connect.example.com/connect'
LOGIN_URL = BASE_URL + '/rest/v1/identity/apilogin'
PORTAL_URL = BASE_URL + '/rest/v1/portal/apiportal'
SITE = 'https://avemar.galup.com.ar'
SECRETS = ('fake-client-secret', 'fake-app-token', 'fake-access',
           'fake-refresh', 'Bearer', 'body-marker')


def login_reply(**body):
    return reply(body=body or {'access_token': 'fake-app-token'})


# Post-install: at-install tests are skipped on databases without demo data.
@common.at_install(False)
@common.post_install(True)
class TestOctoratePortal(common.TransactionCase):

    def setUp(self):
        super(TestOctoratePortal, self).setUp()
        self.request = self.patch_requests('request')
        self.post = self.patch_requests('post')
        self.replies(login_reply(), reply(body={'id': 321}))
        self.env['ir.config_parameter'].search(
            [('key', '=like', 'octorate.connect.%')]).unlink()
        for name, value in (('base_url', BASE_URL),
                            ('client_id', 'fake-client-id'),
                            ('client_secret', 'fake-client-secret'),
                            ('access_token', 'fake-access'),
                            ('refresh_token', 'fake-refresh'),
                            ('token_expiry', '2099-01-01 00:00:00')):
            connect.set_param(self.env, name, value)
        self.logs = Capture()
        logger = logging.getLogger('openerp.addons.channel_manager')
        logger.addHandler(self.logs)
        self.addCleanup(logger.removeHandler, self.logs)

    def patch_requests(self, name):
        patcher = mock.patch.object(requests, name)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def replies(self, *responses):
        self.post.side_effect = list(responses)

    def press(self):
        record = self.env[SETTINGS_MODEL].create({})
        action = record.create_octorate_channel()
        return action, record

    def failure(self):
        record = self.env[SETTINGS_MODEL].create({})
        with self.assertRaises(UserError) as caught:
            record.create_octorate_channel()
        return unicode(caught.exception.args[0])

    def portal_id(self):
        return connect.get_param(self.env, 'portal_id')

    def assertNothingSensitive(self, message):
        logged = '\n'.join(self.logs.lines)
        self.assertTrue(logged)
        for secret in SECRETS:
            self.assertNotIn(secret, logged)
            self.assertNotIn(secret, message)

    def test_application_token_request(self):
        self.press()

        args, kwargs = self.post.call_args_list[0]
        self.assertEqual(args, (LOGIN_URL,))
        self.assertEqual(kwargs['data'], {
            'client_id': 'fake-client-id',
            'client_secret': 'fake-client-secret',
            'grant_type': 'client_credentials',
        })
        self.assertNotIn('json', kwargs)
        self.assertEqual(kwargs['verify'], OCTORATE_CA_BUNDLE)
        self.assertEqual(kwargs['timeout'], 15)
        self.assertFalse(kwargs['allow_redirects'])

    def test_portal_request_uses_the_application_token(self):
        self.press()

        self.assertEqual(self.post.call_count, 2)
        args, kwargs = self.post.call_args_list[1]
        self.assertEqual(args, (PORTAL_URL,))
        self.assertEqual(kwargs['headers'],
                         {'Authorization': 'Bearer fake-app-token'})
        self.assertEqual(kwargs['json'], {
            'internalName': 'avemar_pms',
            'externalName': 'Avemar PMS',
            'website': SITE,
            'loginUrl': SITE,
            'banner': SITE + '/logo.png',
            'requiresHotelId': False,
            'contentMetas': [],
        })
        self.assertNotIn('data', kwargs)
        self.assertEqual(kwargs['verify'], OCTORATE_CA_BUNDLE)
        self.assertEqual(kwargs['timeout'], 15)
        self.assertFalse(kwargs['allow_redirects'])
        # the per-property OAuth token takes no part
        self.assertFalse(self.request.called)

    def test_camel_case_token_is_accepted(self):
        self.replies(login_reply(accessToken='fake-app-token'),
                     reply(body={'id': 321}))

        self.press()

        self.assertEqual(self.portal_id(), '321')

    def test_application_token_is_not_stored(self):
        self.press()

        stored = self.env['ir.config_parameter'].search(
            [('value', '=', 'fake-app-token')])
        self.assertFalse(stored)
        self.assertEqual(connect.get_param(self.env, 'access_token'),
                         'fake-access')

    def test_success_stores_the_portal_id_and_shows_it(self):
        for body in ({'id': 321}, {'data': {'id': 321}}):
            connect.set_param(self.env, 'portal_id', False)
            self.replies(login_reply(), reply(201, body))

            # returning (not raising) lets the transaction commit
            action, record = self.press()

            self.assertEqual(self.portal_id(), '321')
            self.assertEqual(action['type'], 'ir.actions.act_window')
            self.assertEqual(action['res_model'], SETTINGS_MODEL)
            self.assertEqual(action['res_id'], record.id)
            self.assertEqual(action['target'], 'new')
            message = record.connect_result
            for text in ('HTTP 201', '321', 'email', 'channelId',
                         'Channel Id'):
                self.assertIn(text, message)
            self.assertNothingSensitive(message)

    def test_response_without_id_still_blocks_a_second_creation(self):
        for response in (reply(), reply(body={}),
                         reply(content='<html>body-marker</html>'),
                         reply(body={'id': 'body-marker'})):
            connect.set_param(self.env, 'portal_id', False)
            self.replies(login_reply(), response)

            action, record = self.press()

            self.assertEqual(self.portal_id(), 'unknown')
            self.assertIn('no portal id', record.connect_result)
            self.assertNothingSensitive(record.connect_result)

    def test_second_press_refuses_without_http(self):
        self.press()
        self.post.reset_mock()

        message = self.failure()

        self.assertIn('321', message)
        self.assertIn('octorate.connect.portal_id', message)
        self.assertFalse(self.post.called)

    def test_login_error_shows_the_error_name(self):
        self.replies(error_reply(403, 'ApiSecurityException'))

        message = self.failure()

        self.assertIn('403', message)
        self.assertIn('ApiSecurityException', message)
        self.assertEqual(self.post.call_count, 1)
        self.assertFalse(self.portal_id())
        self.assertNothingSensitive(message)

    def test_login_without_token_fails(self):
        for response in (reply(), reply(body=['body-marker']),
                         reply(body={'expires_in': 1})):
            self.replies(response)
            self.post.reset_mock()

            message = self.failure()

            self.assertIn('token', message)
            self.assertEqual(self.post.call_count, 1)
            self.assertFalse(self.portal_id())

    def test_portal_error_shows_the_error_name(self):
        self.replies(login_reply(), error_reply(400, 'ApiValidationException'))

        message = self.failure()

        self.assertIn('400', message)
        self.assertIn('ApiValidationException', message)
        self.assertFalse(self.portal_id())
        self.assertNothingSensitive(message)

    def test_timeout_on_creation_warns_before_retrying(self):
        self.replies(login_reply(), requests.Timeout('body-marker'))

        message = self.failure()

        self.assertIn('not responding', message)
        self.assertIn('may have been created', message)
        self.assertFalse(self.portal_id())
        self.assertNothingSensitive(message)

    def test_missing_client_credentials(self):
        for name in ('client_id', 'client_secret'):
            value = connect.get_param(self.env, name)
            connect.set_param(self.env, name, False)

            message = self.failure()

            self.assertIn('client id and client secret', message)
            self.assertFalse(self.post.called)
            connect.set_param(self.env, name, value)

    def test_creation_is_admin_only(self):
        groups = [self.env.ref('base.group_user').id,
                  self.env.ref('channel_manager.group_channel_manager').id]
        user = self.env['res.users'].with_context(
            no_reset_password=True).create({
                'name': 'Octorate portal user',
                'login': 'octorate_portal_user',
                'groups_id': [(6, 0, groups)],
            })
        record = self.env[SETTINGS_MODEL].sudo(user).create({})

        with self.assertRaises(AccessError):
            record.create_octorate_channel()
        self.assertFalse(self.post.called)

    def test_result_dialog_does_not_replace_the_settings_form(self):
        view = self.env[SETTINGS_MODEL].fields_view_get(view_type='form')

        self.assertIn('create_octorate_channel', view['arch'])

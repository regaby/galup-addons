# -*- coding: utf-8 -*-
"""Webhook endpoint and webhook subscriptions.

The route is exercised over real HTTP against a server started by the test: with
``workers`` set in the configuration Odoo serves no request while the tests run.
No test reaches Octorate: ``requests.request`` is mocked for outbound calls and
every key, token and guest is fake.
"""
import hashlib
import hmac
import json
import logging
import os
import threading

import mock
import requests
from werkzeug.serving import make_server

from openerp import api
from openerp.exceptions import AccessError, UserError
from openerp.service import wsgi_server
from openerp.tests import common

from .. import octorate_connect as connect
from .test_client import Capture, error_reply, reply

EVENT_MODEL = 'channel.manager.webhook.event'
SETTINGS_MODEL = 'channel.manager.config.settings'
KEY = 'fixture-webhook-key'
FIXTURES = os.path.join(os.path.dirname(__file__), 'fixtures')
CREATED = 'RESERVATION_CREATED'
CHANGE = 'RESERVATION_CHANGE'
CANCELLED = 'RESERVATION_CANCELLED'
BASE_URL = 'https://connect.example.com/connect'
LIST_URL = BASE_URL + '/rest/v1/subscription'
SITE = 'https://odoo.example.com'
ENDPOINT = SITE + '/octorate/webhook'
# content of the deliveries that must never reach the log
SENSITIVE = (KEY, 'Jane', 'Example', 'jane.example', 'FIXTURE-REF-1',
             'Synthetic note', 'body-marker')


def fixture(name='webhook_reservation_created.json'):
    with open(os.path.join(FIXTURES, name)) as handle:
        return json.load(handle)


def sign(content, key=KEY):
    return hmac.new(key, content.encode('utf-8'), hashlib.sha1).hexdigest()


def envelope(event_type=CREATED, **changes):
    """A signed envelope whose content is the fixture one plus `changes`."""
    body = fixture()
    content = json.loads(body['content'])
    content.update(changes)
    body['content'] = json.dumps(content)
    body['hmac'] = sign(body['content'])
    body['type'] = event_type
    return body


def stub_import(event, content):
    event.write({'state': 'processed', 'message': 'stub import'})


class WebhookSetup(object):
    """Shared by the HTTP and the transaction test cases."""

    def configure(self):
        self.env['ir.config_parameter'].search(
            [('key', '=like', 'octorate.connect.%')]).unlink()
        self.events = self.env[EVENT_MODEL]
        self.events.search([]).unlink()
        for name, value in (('webhook_key', KEY),
                            ('accommodation_id', '999999'),
                            ('channel_id', '555')):
            connect.set_param(self.env, name, value)
        # these tests cover the reception: the import has its own (test_import)
        patcher = mock.patch.object(
            type(self.events), '_import_reservation', stub_import)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.logs = Capture()
        logger = logging.getLogger('openerp.addons.channel_manager')
        logger.addHandler(self.logs)
        self.addCleanup(logger.removeHandler, self.logs)

    def stored(self):
        self.env.invalidate_all()
        return self.events.search([], order='id')

    def receive(self, body):
        status = self.events.sudo()._receive(json.dumps(body))
        self.assertEqual(status, 200)
        return self.stored()[-1]

    def assertNothingSensitiveLogged(self):
        logged = '\n'.join(self.logs.lines)
        self.assertTrue(logged)
        for secret in SENSITIVE:
            self.assertNotIn(secret, logged)


# Post-install: at-install tests are skipped on databases without demo data.
@common.at_install(False)
@common.post_install(True)
class TestWebhookRoute(WebhookSetup, common.HttpCase):

    def setUp(self):
        super(TestWebhookRoute, self).setUp()
        # the server thread works on the test cursor, not on self.cr
        self.env = api.Environment(self.registry.test_cr, self.uid, {})
        self.configure()
        self.save()
        server = make_server('127.0.0.1', 0, wsgi_server.application)
        thread = threading.Thread(target=server.serve_forever)
        thread.daemon = True
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = 'http://127.0.0.1:%d/octorate/webhook' % server.server_port

    def save(self):
        """Keep the changes: closing a request rolls back the others."""
        self.env.cr.commit()
        # with workers, a flagged cache makes the server close the shared cursor
        # (rolling back the request) before the request commits
        self.registry.reset_any_cache_cleared()

    def deliver(self, body, content_type='application/json'):
        if not isinstance(body, basestring):
            body = json.dumps(body)
        return requests.post(
            self.url, data=body, headers={'Content-Type': content_type},
            cookies={'session_id': self.session_id}, timeout=10)

    def assertRejected(self, response, status=401):
        self.assertEqual(response.status_code, status)
        self.assertLess(len(response.content), 40)
        self.assertFalse(self.stored())
        self.assertNothingSensitiveLogged()

    def test_signed_delivery_is_stored(self):
        body = fixture()

        response = self.deliver(body)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, 'OK')
        event = self.stored()
        self.assertEqual(len(event), 1)
        self.assertEqual(event.event_type, CREATED)
        self.assertEqual(event.reservation_id, '900000001')
        self.assertEqual(event.refer, 'FIXTURE-REF-1')
        self.assertEqual(event.accommodation_id, '999999')
        self.assertEqual(event.channel_id, '142')
        self.assertEqual(event.channel_name, 'Booking')
        self.assertEqual(event.content, body['content'])
        self.assertTrue(event.received_at)
        self.assertEqual(event.state, 'processed')
        self.assertEqual(event.message, 'stub import')
        self.assertEqual(event.attempts, 1)

    def test_json_variants_of_the_content_type(self):
        response = self.deliver(
            fixture('webhook_reservation_cancelled.json'),
            'application/json; charset=utf-8')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.stored().event_type, CANCELLED)

    def test_wrong_signature(self):
        body = fixture()
        body['hmac'] = sign(body['content'], 'another-key')

        self.assertRejected(self.deliver(body))

    def test_altered_content(self):
        body = fixture()
        body['content'] += ' '

        self.assertRejected(self.deliver(body))

    def test_missing_signature(self):
        for value in (None, '', 123, u'\xf1'):
            body = fixture()
            body['hmac'] = value

            self.assertRejected(self.deliver(body))

    def test_missing_webhook_key(self):
        connect.set_param(self.env, 'webhook_key', False)
        self.save()
        body = fixture()
        body['hmac'] = sign(body['content'], '')

        self.assertRejected(self.deliver(body))

    def test_malformed_envelope(self):
        for body in ('not json body-marker', '', '["body-marker"]',
                     {'type': CREATED, 'hmac': 'x'},
                     {'type': CREATED, 'hmac': 'x', 'content': {'id': 1}}):
            self.assertRejected(self.deliver(body), 400)

    def test_get_is_not_allowed(self):
        response = requests.get(
            self.url, cookies={'session_id': self.session_id}, timeout=10)

        self.assertEqual(response.status_code, 405)

    def test_processing_error_still_answers_200(self):
        def fail(event, content):
            event.write({'refer': 'half-done'})
            raise ValueError('body-marker Jane')

        with mock.patch.object(
                type(self.events), '_import_reservation', fail):
            response = self.deliver(fixture())

        self.assertEqual(response.status_code, 200)
        event = self.stored()
        self.assertEqual(event.state, 'error')
        self.assertIn('ValueError', event.message)
        self.assertEqual(event.attempts, 1)
        # what the failed hook wrote was rolled back
        self.assertEqual(event.refer, 'FIXTURE-REF-1')
        self.assertNothingSensitiveLogged()


@common.at_install(False)
@common.post_install(True)
class TestWebhookEvent(WebhookSetup, common.TransactionCase):

    def setUp(self):
        super(TestWebhookEvent, self).setUp()
        self.configure()

    def user(self, *groups):
        return self.env['res.users'].with_context(
            no_reset_password=True).create({
                'name': 'Webhook test user',
                'login': 'webhook_test_user',
                'groups_id': [(6, 0, [self.env.ref(g).id for g in groups])],
            })

    def test_unreadable_signed_content_is_kept_as_error(self):
        content = u'[1]'

        event = self.receive(
            {'type': CREATED, 'content': content, 'hmac': sign(content)})

        self.assertEqual(event.state, 'error')
        self.assertEqual(event.content, content)

    def test_non_ascii_content(self):
        content = u'{"id": 7, "channelName": "Ni\xf1o"}'

        event = self.receive(
            {'type': CREATED, 'content': content, 'hmac': sign(content)})

        self.assertEqual(event.state, 'processed')
        self.assertEqual(event.channel_name, u'Ni\xf1o')

    def test_other_accommodation_is_ignored(self):
        event = self.receive(envelope(accommodation={'id': '111'}))

        self.assertEqual(event.state, 'ignored')
        self.assertIn('accommodation', event.message)

    def test_own_channel_echo_is_ignored(self):
        event = self.receive(envelope(channelId=555))

        self.assertEqual(event.state, 'ignored')
        self.assertIn('own channel', event.message)

    def test_without_channel_id_nothing_is_taken_as_echo(self):
        connect.set_param(self.env, 'channel_id', False)

        event = self.receive(envelope(channelId=555))

        self.assertEqual(event.state, 'processed')
        self.assertIn('stub import', event.message)
        self.assertIn('channel id is not configured', event.message)

    def test_unknown_event_type_is_ignored(self):
        event = self.receive(envelope('CHAT_MESSAGE_RECEIVED'))

        self.assertEqual(event.state, 'ignored')

    def test_duplicate_delivery_is_ignored(self):
        body = envelope()

        first = self.receive(body)
        second = self.receive(body)

        self.assertEqual(first.state, 'processed')
        self.assertEqual(second.state, 'ignored')
        self.assertIn('duplicate', second.message)

    def test_same_content_with_another_type_or_content_is_not_duplicate(self):
        self.receive(envelope())

        self.assertEqual(self.receive(envelope(CHANGE)).state, 'processed')
        self.assertEqual(
            self.receive(envelope(roomGross=1.0)).state, 'processed')

    def test_redelivery_after_an_error_is_processed(self):
        with mock.patch.object(type(self.events), '_import_reservation',
                               side_effect=ValueError('boom')):
            self.assertEqual(self.receive(envelope()).state, 'error')

        self.assertEqual(self.receive(envelope()).state, 'processed')

    def test_import_hook_receives_the_content(self):
        with mock.patch.object(type(self.events),
                               '_import_reservation') as hook:
            self.receive(envelope())

        self.assertEqual(hook.call_args[0][0]['id'], 900000001)

    def test_process_again(self):
        with mock.patch.object(type(self.events), '_import_reservation',
                               side_effect=ValueError('boom')):
            event = self.receive(envelope())

        event.process_again()

        self.assertEqual(event.state, 'processed')
        self.assertEqual(event.attempts, 2)

    def test_access_of_the_channel_manager_group(self):
        event = self.receive(envelope())
        user = self.user('base.group_user',
                         'channel_manager.group_channel_manager')

        self.assertEqual(event.sudo(user).state, 'processed')
        with self.assertRaises(AccessError):
            event.sudo(user).write({'state': 'received'})
        with self.assertRaises(AccessError):
            event.sudo(user).process_again()

    def test_portal_has_no_access(self):
        event = self.receive(envelope())
        user = self.user('base.group_portal')

        with self.assertRaises(AccessError):
            event.sudo(user).read(['content'])

    def test_views_and_menu(self):
        form = self.events.fields_view_get(view_type='form')['arch']
        self.assertIn('process_again', form)
        action = self.env.ref(
            'channel_manager.action_octorate_webhook_event')
        self.assertEqual(action.res_model, EVENT_MODEL)
        self.assertTrue(self.env.ref(
            'channel_manager.menu_octorate_webhook_event'))


@common.at_install(False)
@common.post_install(True)
class TestWebhookSubscription(WebhookSetup, common.TransactionCase):

    def setUp(self):
        super(TestWebhookSubscription, self).setUp()
        self.configure()
        patcher = mock.patch.object(requests, 'request')
        self.request = patcher.start()
        self.addCleanup(patcher.stop)
        for name, value in (('base_url', BASE_URL),
                            ('access_token', 'fake-access'),
                            ('refresh_token', 'fake-refresh'),
                            ('token_expiry', '2099-01-01 00:00:00')):
            connect.set_param(self.env, name, value)
        self.set_site(SITE + '/')

    def set_site(self, url):
        self.env['ir.config_parameter'].set_param('web.base.url', url)

    def subscribed(self, *events, **extra):
        return [dict({'id': 1, 'type': event, 'endpoint': ENDPOINT,
                      'enabled': True}, **extra) for event in events]

    def press(self):
        record = self.env[SETTINGS_MODEL].create({})
        action = record.subscribe_octorate_webhooks()
        self.assertEqual(action['target'], 'new')
        self.assertEqual(action['res_id'], record.id)
        return record.connect_result

    def failure(self):
        record = self.env[SETTINGS_MODEL].create({})
        with self.assertRaises(UserError) as caught:
            record.subscribe_octorate_webhooks()
        return unicode(caught.exception.args[0])

    def requested(self):
        return [(args, kwargs['data'])
                for args, kwargs in self.request.call_args_list]

    def created(self, event):
        return (('POST', LIST_URL + '/' + event), {'url': ENDPOINT})

    def test_creates_the_three_events_after_one_list_call(self):
        self.request.side_effect = [
            reply(body=[]), reply(), reply(), reply()]

        message = self.press()

        self.assertEqual(self.requested(), [
            (('GET', LIST_URL), None), self.created(CREATED),
            self.created(CHANGE), self.created(CANCELLED)])
        for kwargs in (call[1] for call in self.request.call_args_list):
            self.assertIsNone(kwargs['json'])
        for event in (CREATED, CHANGE, CANCELLED):
            self.assertIn(u'%s: subscribed' % event, message)
        self.assertIn(ENDPOINT, message)

    def test_creates_only_the_missing_events(self):
        others = [{'type': CHANGE, 'endpoint': 'https://other.example.com/x'}]
        body = {'data': self.subscribed(CREATED) + others}
        self.request.side_effect = [reply(body=body), reply(), reply()]

        message = self.press()

        self.assertEqual(self.requested()[1:], [
            self.created(CHANGE), self.created(CANCELLED)])
        self.assertIn(u'%s: already subscribed' % CREATED, message)

    def test_nothing_to_create(self):
        body = self.subscribed(CREATED, CHANGE) + self.subscribed(
            CANCELLED, enabled=False)
        self.request.side_effect = [reply(body=body)]

        message = self.press()

        self.assertEqual(self.request.call_count, 1)
        self.assertIn(u'%s: already subscribed (disabled' % CANCELLED,
                      message)

    def test_unreadable_list_creates_nothing(self):
        self.request.side_effect = [reply(body={'message': 'body-marker'})]

        message = self.failure()

        self.assertIn('list', message)
        self.assertEqual(self.request.call_count, 1)

    def test_list_error(self):
        self.request.side_effect = [error_reply(403, 'ApiSecurityException')]

        self.assertIn('ApiSecurityException', self.failure())
        self.assertEqual(self.request.call_count, 1)

    def test_creation_error_stops_and_reports_what_was_done(self):
        self.request.side_effect = [
            reply(body=[]), reply(), error_reply(429, 'ApiQuotaException')]

        message = self.press()

        self.assertEqual(self.request.call_count, 3)
        self.assertIn(u'%s: subscribed' % CREATED, message)
        self.assertIn(u'%s: failed' % CHANGE, message)
        self.assertIn('ApiQuotaException', message)
        self.assertIn(u'%s: not tried' % CANCELLED, message)
        self.assertNotIn('body-marker', message)

    def test_https_is_required(self):
        for url in ('http://odoo.example.com', False):
            self.set_site(url)

            self.assertIn('https', self.failure())
        self.assertFalse(self.request.called)

    def test_webhook_key_is_required(self):
        connect.set_param(self.env, 'webhook_key', False)

        self.assertIn('webhook signing key', self.failure())
        self.assertFalse(self.request.called)

    def test_admin_only(self):
        user = self.env['res.users'].with_context(
            no_reset_password=True).create({
                'name': 'Webhook test user',
                'login': 'webhook_test_user',
                'groups_id': [(6, 0, [
                    self.env.ref('base.group_user').id,
                    self.env.ref(
                        'channel_manager.group_channel_manager').id])],
            })
        record = self.env[SETTINGS_MODEL].sudo(user).create({})

        with self.assertRaises(AccessError):
            record.subscribe_octorate_webhooks()
        self.assertFalse(self.request.called)

    def test_button_is_in_the_settings_form(self):
        view = self.env[SETTINGS_MODEL].fields_view_get(view_type='form')

        self.assertIn('subscribe_octorate_webhooks', view['arch'])

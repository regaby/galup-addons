# -*- coding: utf-8 -*-
"""Recover wizard: fetch one reservation from Connect and import it.

Every guest, room and token is fake and HTTP is mocked.
"""
import json

import mock
import requests

from openerp.exceptions import AccessError, UserError
from openerp.tests import common

from .. import octorate_connect as connect
from ..octorate import OCTORATE_CA_BUNDLE
from .test_import import ImportCase, single

WIZARD = 'recover.reservation'
URL = ('https://api.octorate.com/connect/rest/v1/reservation/999999/'
       '900000001')


def response(status, body):
    result = mock.Mock(status_code=status, content=json.dumps(body))
    result.json.return_value = body
    return result


# Post-install: at-install tests are skipped on databases without demo data.
@common.at_install(False)
@common.post_install(True)
class TestRecover(ImportCase):

    def setUp(self):
        super(TestRecover, self).setUp()
        for name, value in (('access_token', 'fake-access'),
                            ('refresh_token', 'fake-refresh'),
                            ('token_expiry', '2099-01-01 00:00:00')):
            connect.set_param(self.env, name, value)
        self.user = self.new_user(
            'recover-test', 'channel_manager.group_channel_manager')
        self.answer(single())

    def new_user(self, login, *groups):
        ids = [self.env.ref(g).id for g in ('base.group_user',) + groups]
        return self.env['res.users'].with_context(
            no_reset_password=True).create(
                {'name': login, 'login': login, 'groups_id': [(6, 0, ids)]})

    def answer(self, body, status=200):
        self.request.return_value = response(status, body)

    def recover(self, reservation_id='900000001', user=None):
        """Run the wizard and return the text it shows."""
        wizard = self.env[WIZARD].sudo(user or self.user).create(
            {'reservation_id': reservation_id})
        action = wizard.recover()
        self.assertEqual(
            (action['res_model'], action['res_id'], action['target']),
            (WIZARD, wizard.id, 'new'))
        self.env.invalidate_all()
        return wizard.result

    def assertRefused(self, text, **kwargs):
        with self.assertRaises(UserError) as caught:
            self.recover(**kwargs)
        self.assertIn(text, caught.exception.args[0])
        self.assertFalse(self.found())

    def test_reservation_is_fetched_and_created(self):
        result = self.recover(u' 900000001 ')
        self.assertIn('created', result)
        self.assertEqual(self.found().state, 'confirm')
        self.request.assert_called_once_with(
            'GET', URL, headers={'Authorization': 'Bearer fake-access'},
            params=None, json=None, data=None, timeout=15,
            verify=OCTORATE_CA_BUNDLE, allow_redirects=False)
        # no loopback to /test
        self.assertFalse(self.post.called)

    def test_second_run_changes_nothing(self):
        self.recover()
        result = self.recover()
        self.assertIn('unchanged', result)
        self.assertEqual(len(self.found()), 1)
        self.assertEqual(len(self.found().reservation_line), 1)

    def test_changed_reservation_is_updated(self):
        self.recover()
        self.answer(single(roomGross=600.0))
        self.assertIn('updated', self.recover())
        self.assertEqual(self.found().reservation_line.list_price, 200.0)

    def test_cancelled_status_cancels(self):
        self.recover()
        self.answer(single(status='CANCELLED'))
        self.assertIn('cancelled', self.recover())
        self.assertEqual(self.found().state, 'cancel')
        self.assertFalse(self.post.called)

    def test_webhook_history_is_respected(self):
        self.processed(single(), 'RESERVATION_CANCELLED')
        self.assertIn('already cancelled', self.recover())
        self.assertFalse(self.found())

    def test_not_found(self):
        self.answer({'type': 'NotFound'}, 404)
        self.assertRefused('not found in Octorate (HTTP 404, NotFound)')

    def test_api_error_shows_its_name(self):
        self.answer({'type': 'ApiForbidden'}, 403)
        self.assertRefused('HTTP 403, ApiForbidden')

    def test_timeout(self):
        self.request.side_effect = requests.Timeout()
        self.assertRefused(connect.NOT_RESPONDING)

    def test_not_connected(self):
        connect.set_param(self.env, 'refresh_token', False)
        self.assertRefused('not connected')
        self.assertFalse(self.request.called)

    def test_id_must_be_digits(self):
        for value in (u'12a', u'1/2', u'../1', u' ', u'\xb2'):
            self.assertRefused('only digits', reservation_id=value)
        self.assertFalse(self.request.called)

    def test_accommodation_id_is_required(self):
        connect.set_param(self.env, 'accommodation_id', False)
        self.assertRefused('accommodation id')
        self.assertFalse(self.request.called)

    def test_other_accommodation_is_refused(self):
        self.answer(single(accommodation={'id': '111111'}))
        self.assertRefused('another accommodation')

    def test_own_reservation_is_not_imported(self):
        self.answer(single(channelId=555))
        self.assertIn('our own reservation', self.recover())
        self.assertFalse(self.found())

    def test_unimportable_reservation(self):
        self.answer(single(product=424242))
        self.assertRefused('Unknown room type')

    def test_unreadable_reservation(self):
        self.answer(single(checkin='tomorrow'))
        self.assertRefused('Invalid date-time')
        self.answer([])
        self.assertRefused('unreadable')

    def test_only_channel_managers_may_recover(self):
        other = self.new_user('recover-other')
        with self.assertRaises(AccessError):
            self.recover(user=other)
        self.assertFalse(self.request.called)

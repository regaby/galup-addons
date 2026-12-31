# -*- coding: utf-8 -*-
"""Import of Connect reservations into hotel.reservation.

Every guest, room and key is fake. The currency refresh and all HTTP calls are
mocked: nothing reaches Octorate, AFIP or any other service.
"""
import json
import os

import mock

from openerp.tests import common

from .. import octorate_connect as connect
from .. import octorate_import
from .test_webhook import (
    CANCELLED, CHANGE, CREATED, EVENT_MODEL, KEY, sign)

FIXTURES = os.path.join(os.path.dirname(__file__), 'fixtures')
RATE_SERVICE = 'currency.rate.update.service'
CHECKIN = '2030-03-10T18:00:00Z[UTC]'
CHECKOUT = '2030-03-13T13:00:00Z[UTC]'


def load(name):
    with open(os.path.join(FIXTURES, name)) as handle:
        return json.load(handle)


def single(**changes):
    data = load('reservation_booking_single.json')
    data.update(changes)
    return data


def rooms(index, **changes):
    data = load('reservation_booking_multiroom.json')[index]
    data.update(changes)
    return data


@common.at_install(False)
@common.post_install(True)
class TestNormalize(common.TransactionCase):

    def test_single_fixture(self):
        data = octorate_import.normalize(single())
        self.assertEqual(data['octorate_id'], u'900000001')
        self.assertEqual(data['refer'], u'FIXTURE-REF-1')
        self.assertEqual(data['ota_id'], u'FIXTURE-OTA-1')
        self.assertEqual(data['channel_id'], u'142')
        self.assertEqual(data['channel_name'], u'Booking')
        self.assertEqual(data['status'], u'CONFIRMED')
        self.assertEqual(data['product'], u'100001')
        self.assertEqual(data['checkin_date'], '2030-03-10')
        self.assertEqual(data['checkout_date'], '2030-03-13')
        self.assertEqual(data['created'], '2030-01-15 12:00:00')
        self.assertEqual(data['updated'], '2030-01-15 12:00:00')
        self.assertEqual(data['gross'], 300.0)
        self.assertEqual(data['currency'], u'USD')
        self.assertEqual((data['adults'], data['children']), (2, 0))
        self.assertEqual(data['observations'],
                         u'Synthetic note: late arrival')
        self.assertEqual(data['guest'], {
            'name': u'JANE EXAMPLE',
            'email': u'jane.example@example.com',
            'phone': u'+5400000000001',
            'street': u'FAKE STREET 123',
            'city': u'FAKETOWN',
            'zip': u'0000',
            'country_code': u'AR',
            'nationality_code': u'AR',
        })

    def test_multiroom_fixture(self):
        first, second = [octorate_import.normalize(rooms(i)) for i in (0, 1)]
        self.assertEqual(first['refer'], second['refer'])
        self.assertEqual(
            (first['octorate_id'], second['octorate_id']),
            (u'900000002', u'900000003'))
        self.assertEqual((first['product'], second['product']),
                         (u'100001', u'100002'))
        self.assertEqual((second['adults'], second['children']), (2, 1))
        self.assertEqual(second['gross'], 450.0)

    def test_dates_are_local_to_the_accommodation(self):
        # 02:00 UTC is still the previous day in Buenos Aires
        data = octorate_import.normalize(single(
            checkin='2030-03-11T02:00:00Z[UTC]'))
        self.assertEqual(data['checkin_date'], '2030-03-10')

    def test_guest_dates_are_the_fallback(self):
        content = single()
        del content['checkin'], content['checkout']
        data = octorate_import.normalize(content)
        self.assertEqual((data['checkin_date'], data['checkout_date']),
                         ('2030-03-10', '2030-03-13'))

    def test_currency_object_and_missing_contact(self):
        content = single(currency={'code': 'USD'})
        for key in ('email', 'phone', 'address'):
            del content['guests'][0][key]
        data = octorate_import.normalize(content)
        self.assertEqual(data['currency'], u'USD')
        self.assertFalse(data['guest']['email'])
        self.assertFalse(data['guest']['street'])

    def test_invalid_date_is_refused(self):
        self.assertRaises(ValueError, octorate_import.normalize,
                          single(checkin='tomorrow'))


class ImportCase(common.TransactionCase):
    """Hotel, rooms and mocks needed to import; it holds no tests."""

    def setUp(self):
        super(ImportCase, self).setUp()
        self.env['ir.config_parameter'].search(
            [('key', '=like', 'octorate.connect.%')]).unlink()
        for name, value in (('webhook_key', KEY),
                            ('accommodation_id', '999999'),
                            ('channel_id', '555')):
            connect.set_param(self.env, name, value)
        self.events = self.env[EVENT_MODEL]
        self.events.search([]).unlink()
        self.reservations = self.env['hotel.reservation']
        self.env['hotel.room.type'].search([
            ('room_type_id', 'in', ['100001', '100002'])
        ]).write({'room_type_id': False})
        self.double = self.room_type('Test Double', '100001')
        self.triple = self.room_type('Test Triple', '100002')
        self.room_1 = self.room(self.double, 'T101')
        self.room_2 = self.room(self.double, 'T102')
        self.room_3 = self.room(self.triple, 'T201')
        for xml_id, name in (('142', 'Booking.com'), ('4', 'Expedia')):
            if not self.env['channel.manager'].search(
                    [('xml_id', '=', xml_id)]):
                self.env['channel.manager'].create(
                    {'name': name, 'xml_name': name, 'xml_id': xml_id})
        if not self.env['product.pricelist'].search([]):
            self.env['product.pricelist'].create({'name': 'Test pricelist'})
        if not self.env['account.tax'].search(
                [('name', '=', 'IVA Ventas 21%')]):
            self.env['account.tax'].create(
                {'name': 'IVA Ventas 21%', 'amount': 21})
        self.refresh = self.patch_object(
            type(self.env[RATE_SERVICE]), 'refresh_currency')
        self.post = self.patch_object_path('requests.post')
        self.request = self.patch_object_path('requests.request')

    def patch_object(self, target, name):
        patcher = mock.patch.object(target, name)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def patch_object_path(self, path):
        patcher = mock.patch(path)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def room_type(self, name, product):
        return self.env['hotel.room.type'].create(
            {'name': name, 'capacity': 4, 'room_type_id': product})

    def room(self, room_type, name):
        return self.env['hotel.room'].create(
            {'name': name, 'categ_id': room_type.cat_id.id})

    def deliver(self, content, event_type=CREATED):
        body = json.dumps(content)
        status = self.events.sudo()._receive(json.dumps({
            'type': event_type, 'content': body, 'hmac': sign(body)}))
        self.assertEqual(status, 200)
        self.env.invalidate_all()
        return self.events.search([], order='id desc', limit=1)

    def processed(self, content, event_type=CREATED):
        event = self.deliver(content, event_type)
        self.assertEqual(event.state, 'processed', event.message)
        return event

    def assertError(self, event, text):
        self.assertEqual(event.state, 'error', event.message)
        self.assertIn(text, event.message)

    def found(self, ota_id='FIXTURE-OTA-1'):
        return self.reservations.search([('res_id', '=', ota_id)])

    def multi(self):
        return self.found('FIXTURE-OTA-2')

    def assignments(self, reservation):
        return self.env['hotel.room.reservation.line'].search([
            ('reservation_id', '=', reservation.id),
            ('state', '=', 'assigned')])

    def ids_of(self, reservation):
        return sorted(reservation.bb_id_list.mapped('bb_id'))

    def assertNoOutbound(self):
        self.assertFalse(self.post.called)
        self.assertFalse(self.request.called)


# Post-install: at-install tests are skipped on databases without demo data.
@common.at_install(False)
@common.post_install(True)
class TestImport(ImportCase):

    # creation

    def test_created_reservation_is_confirmed(self):
        event = self.processed(single())
        self.assertIn('created', event.message)
        reservation = self.found()
        self.assertEqual(len(reservation), 1)
        self.assertEqual(reservation.state, 'confirm')
        self.assertEqual(reservation.channel_manager_id.xml_id, '142')
        self.assertEqual(reservation.checkin, '2030-03-10 15:00:00')
        self.assertEqual(reservation.checkout, '2030-03-13 13:00:00')
        self.assertEqual(
            (reservation.checkin_date, reservation.checkout_date),
            ('2030-03-10', '2030-03-13'))
        self.assertEqual(
            (reservation.checkin_hour, reservation.checkout_hour), (12, 10))
        self.assertEqual((reservation.adults, reservation.children), (2, 0))
        line = reservation.reservation_line
        self.assertEqual(len(line), 1)
        self.assertIn(line.reserve, self.room_1 | self.room_2)
        self.assertEqual(line.list_price, 100.0)
        self.assertEqual(reservation.bb_id, '900000001')
        self.assertEqual(reservation.bb_id_list.bb_id, '900000001')
        self.assertEqual(reservation.bb_id_list.line_id, line)
        self.assertEqual(len(self.assignments(reservation)), 1)
        # Booking.com also keeps the dollar total (user decision 2026-12-31)
        self.assertEqual(reservation.dolar, 300.0)
        self.assertEqual(
            reservation.dolar_rate,
            round(1 / self.env.ref('base.USD').rate, 2))
        self.assertEqual(reservation.tax_id.name, 'IVA Ventas 21%')
        self.assertEqual(reservation.observations,
                         'Synthetic note: late arrival')
        partner = reservation.partner_id
        self.assertEqual(partner.name, 'JANE EXAMPLE')
        self.assertEqual(partner.email, 'jane.example@example.com')
        self.assertEqual(partner.country_id.code, 'AR')
        self.assertEqual(partner.nationality_id.code, 'AR')
        self.assertTrue(self.refresh.called)
        self.assertNoOutbound()

    def test_existing_partner_is_reused(self):
        partner = self.env['res.partner'].create({'name': 'JANE EXAMPLE'})
        self.processed(single())
        self.assertEqual(self.found().partner_id, partner)

    def test_expedia_keeps_the_dollar_total(self):
        self.processed(single(channelId=4, channelName='Expedia'))
        self.assertEqual(self.found().channel_manager_id.xml_id, '4')
        self.assertEqual(self.found().dolar, 300.0)

    def test_currency_refresh_failure_does_not_abort(self):
        self.refresh.side_effect = ValueError('rate service down')
        self.processed(single())
        self.assertEqual(self.found().state, 'confirm')

    def test_second_room_joins_the_reservation(self):
        self.processed(rooms(0))
        event = self.processed(rooms(1))
        self.assertIn('added', event.message)
        reservation = self.multi()
        self.assertEqual(len(reservation), 1)
        self.assertEqual(reservation.state, 'confirm')
        self.assertEqual(len(reservation.reservation_line), 2)
        self.assertEqual(self.ids_of(reservation),
                         ['900000002', '900000003'])
        self.assertEqual((reservation.adults, reservation.children), (4, 1))
        self.assertEqual(len(self.assignments(reservation)), 2)
        # dollar total of the whole booking: both rooms
        self.assertEqual(reservation.dolar, 750.0)
        self.assertEqual(
            sorted(reservation.reservation_line.mapped('list_price')),
            [100.0, 150.0])
        self.assertNoOutbound()

    def test_two_rooms_of_a_type_get_different_rooms(self):
        self.processed(rooms(0))
        self.processed(rooms(1, product=100001))
        booked = self.multi().reservation_line.mapped('reserve')
        self.assertEqual(booked, self.room_1 | self.room_2)

    def test_duplicate_delivery_adds_nothing(self):
        self.processed(single())
        event = self.deliver(single())
        self.assertEqual(event.state, 'ignored')
        # same booking, different content: still no second line
        event = self.processed(single(channelNotes='other'), CHANGE)
        self.assertIn('unchanged', event.message)
        self.assertEqual(len(self.found()), 1)
        self.assertEqual(len(self.found().reservation_line), 1)
        self.assertEqual(len(self.found().bb_id_list), 1)

    # changes

    def test_change_of_dates(self):
        self.processed(single())
        room = self.found().reservation_line.reserve
        event = self.processed(single(
            checkin='2030-03-20T18:00:00Z[UTC]',
            checkout='2030-03-22T13:00:00Z[UTC]',
            updateTime='2030-02-01T12:00:00Z[UTC]'), CHANGE)
        self.assertIn('updated', event.message)
        reservation = self.found()
        self.assertEqual(reservation.state, 'confirm')
        self.assertEqual(
            (reservation.checkin_date, reservation.checkout_date),
            ('2030-03-20', '2030-03-22'))
        self.assertEqual(reservation.reservation_line.reserve, room)
        self.assertEqual(reservation.reservation_line.list_price, 150.0)
        self.assertEqual(self.assignments(reservation).check_in,
                         '2030-03-20 15:00:00')
        self.assertEqual(len(reservation.bb_id_list), 1)
        self.assertNoOutbound()

    def test_change_of_room_type(self):
        self.processed(single())
        self.processed(single(
            product=100002, updateTime='2030-02-01T12:00:00Z[UTC]'), CHANGE)
        self.assertEqual(self.found().reservation_line.reserve, self.room_3)
        self.assertEqual(self.assignments(self.found()).room_id, self.room_3)

    def test_older_change_is_ignored(self):
        self.processed(single(
            roomGross=360.0, updateTime='2030-02-01T12:00:00Z[UTC]'), CHANGE)
        event = self.deliver(single())
        self.assertEqual(event.state, 'ignored')
        self.assertIn('older', event.message)
        self.assertEqual(self.found().reservation_line.list_price, 120.0)

    def test_checked_in_reservation_is_not_changed(self):
        self.processed(single())
        self.found().write({'state': 'done'})
        event = self.deliver(single(
            roomGross=360.0, updateTime='2030-02-01T12:00:00Z[UTC]'), CHANGE)
        self.assertError(event, 'checked in')
        event = self.deliver(single(status='CANCELLED'), CANCELLED)
        self.assertError(event, 'checked in')
        self.assertEqual(self.found().state, 'done')

    def legacy_reservation(self, bb_id):
        reservation = self.processed(single()) and self.found()
        reservation.bb_id_list.write({'line_id': False, 'bb_id': bb_id})
        self.events.search([]).unlink()
        return reservation

    def test_legacy_reservation_is_not_duplicated(self):
        reservation = self.legacy_reservation('111')
        event = self.deliver(single())
        self.assertEqual(event.state, 'ignored', event.message)
        self.assertEqual(self.found(), reservation)
        self.assertEqual(len(reservation.reservation_line), 1)

    def test_legacy_reservation_with_matching_id_is_adopted(self):
        reservation = self.legacy_reservation('900000001')
        self.processed(single(), CHANGE)
        self.assertEqual(reservation.bb_id_list.line_id,
                         reservation.reservation_line)

    # cancellation

    def cancelled(self, content):
        content.update(status='CANCELLED',
                       updateTime='2030-02-01T12:00:00Z[UTC]')
        return self.processed(content, CANCELLED)

    def test_cancel_one_room_of_two(self):
        self.processed(rooms(0))
        self.processed(rooms(1))
        event = self.cancelled(rooms(0))
        self.assertIn('cancelled room', event.message)
        reservation = self.multi()
        self.assertEqual(reservation.state, 'confirm')
        self.assertEqual(reservation.reservation_line.reserve, self.room_3)
        self.assertEqual(self.ids_of(reservation), ['900000003'])
        self.assertEqual(reservation.bb_id, '900000003')
        self.assertEqual((reservation.adults, reservation.children), (2, 1))
        self.assertEqual(self.assignments(reservation).room_id, self.room_3)
        self.assertNoOutbound()

    def test_cancel_last_room_cancels_without_calling_back(self):
        self.processed(single())
        event = self.cancelled(single())
        self.assertIn('reservation', event.message)
        reservation = self.found()
        self.assertEqual(reservation.state, 'cancel')
        self.assertFalse(self.assignments(reservation))
        self.assertEqual(reservation.res_id, 'FIXTURE-OTA-1')
        self.assertNoOutbound()

    def test_cancel_before_creation(self):
        self.cancelled(single())
        event = self.deliver(single())
        self.assertEqual(event.state, 'ignored')
        self.assertIn('cancelled', event.message)
        self.assertFalse(self.found())

    def test_new_room_after_the_other_was_cancelled(self):
        self.processed(rooms(0))
        self.cancelled(rooms(0))
        self.processed(rooms(1))
        reservation = self.multi()
        self.assertEqual(len(reservation), 1)
        self.assertEqual(reservation.state, 'confirm')
        self.assertEqual(reservation.reservation_line.reserve, self.room_3)
        self.assertEqual(self.ids_of(reservation), ['900000003'])

    def test_cancel_without_the_flag_keeps_calling_octorate(self):
        self.processed(single())
        with mock.patch.object(type(self.reservations), 'get_xml') as xml:
            self.found().cancel_reservation()
        xml.assert_called_once_with('Cancelled')

    # refusals

    def test_unknown_channel_is_ignored(self):
        event = self.deliver(single(channelId=999, channelName='Other'))
        self.assertEqual(event.state, 'ignored')
        self.assertIn('unknown channel 999', event.message)
        self.assertFalse(self.found())

    def test_unknown_room_type_is_an_error(self):
        self.assertError(self.deliver(single(product=123)), 'room type')
        self.assertFalse(self.found())

    def test_no_free_room_is_an_error(self):
        self.processed(rooms(0, product=100002))
        event = self.deliver(single(product=100002))
        self.assertError(event, 'no free room')
        self.assertFalse(self.found())

    def test_failed_change_keeps_the_reservation(self):
        self.processed(rooms(0, product=100002))
        event = self.deliver(rooms(1), CHANGE)
        self.assertError(event, 'no free room')
        self.assertEqual(self.multi().state, 'confirm')
        self.assertEqual(len(self.assignments(self.multi())), 1)

    def test_other_currency_is_an_error(self):
        self.assertError(self.deliver(single(currency='ARS')), 'currency')
        self.assertFalse(self.found())

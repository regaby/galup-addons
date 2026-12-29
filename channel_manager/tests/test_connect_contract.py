# -*- coding: utf-8 -*-
"""Pin the Octorate Connect contract (see doc/octorate_connect_contract.md).

The fixtures are synthetic: they follow the OpenAPI schemas and examples, they
are not captured traffic.
"""
import hashlib
import hmac
import io
import json
import os
import re
import ssl

from openerp.tests import common

from ..octorate import OCTORATE_CA_BUNDLE

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES_DIR = os.path.join(MODULE_DIR, 'tests', 'fixtures')
CONTRACT_DOC = os.path.join(MODULE_DIR, 'doc', 'octorate_connect_contract.md')

# Fake key used to sign the webhook fixtures. Never a real one.
FIXTURE_WEBHOOK_KEY = 'fixture-webhook-key'

# Required by the spec (ApiReservationReqDTO/RespDTO) plus what we need.
RESERVATION_REQUIRED = [
    'id', 'status', 'refer', 'channelId', 'product', 'checkin', 'checkout',
    'createTime', 'updateTime', 'roomGross', 'totalGuest', 'totalChildren',
    'totalInfants', 'guests',
]
GUEST_REQUIRED = [
    'type', 'givenName', 'familyName', 'checkin', 'checkout', 'sex',
]
TOKEN_REQUIRED = ['access_token', 'refresh_token', 'expires_in', 'token_type']
ENVELOPE_REQUIRED = ['content', 'hmac', 'type', 'subscription']
ROOM_REQUIRED = ['id', 'name', 'accommodationId']


def load_fixture(name):
    with io.open(os.path.join(FIXTURES_DIR, name), encoding='utf-8') as f:
        return json.load(f)


def mapped_paths():
    """Connect paths of the doc mapping rows whose status is `found`."""
    with io.open(CONTRACT_DOC, encoding='utf-8') as f:
        text = f.read()
    section = text.split(u'## Reservation model -> Odoo mapping')[1]
    section = section.split(u'\n## ')[0]
    paths = []
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.split(u'|')[1:-1]]
        if len(cells) >= 4 and cells[3] == u'found':
            paths.extend(re.findall(u'`([^`]+)`', cells[2]))
    return paths


def resolve(data, path):
    """Follow `a.b` and `guests[BOOKER].c`; raise KeyError when missing."""
    for part in path.split('.'):
        match = re.match(r'^(\w+)\[(\w+)\]$', part)
        if match:
            key, guest_type = match.groups()
            found = [g for g in data[key] if g.get('type') == guest_type]
            if not found:
                raise KeyError(part)
            data = found[0]
        else:
            data = data[part]
    return data


# Post-install: at-install tests are skipped on databases without demo data.
@common.at_install(False)
@common.post_install(True)
class TestConnectContract(common.TransactionCase):

    def _reservations(self):
        """Every reservation carried by the fixtures, by origin."""
        result = [('single', load_fixture('reservation_booking_single.json'))]
        for room in load_fixture('reservation_booking_multiroom.json'):
            result.append(('multiroom', room))
        for name in ('created', 'cancelled'):
            envelope = load_fixture('webhook_reservation_%s.json' % name)
            result.append((name, json.loads(envelope['content'])))
        return result

    def assertHasKeys(self, data, keys, origin):
        missing = [key for key in keys if key not in data]
        self.assertFalse(missing, '%s lacks %s' % (origin, missing))

    def test_token_fixture(self):
        self.assertHasKeys(
            load_fixture('token_response.json'), TOKEN_REQUIRED, 'token')

    def test_reservation_required_fields(self):
        for origin, reservation in self._reservations():
            self.assertHasKeys(reservation, RESERVATION_REQUIRED, origin)
            for guest in reservation['guests']:
                self.assertHasKeys(guest, GUEST_REQUIRED, origin)

    def test_mapped_fields_exposed(self):
        paths = mapped_paths()
        self.assertTrue(paths, 'no `found` rows in the doc mapping')
        for origin, reservation in self._reservations():
            for path in paths:
                try:
                    resolve(reservation, path)
                except KeyError:
                    self.fail('%s does not expose %s' % (origin, path))

    def test_multiroom_shares_refer(self):
        rooms = load_fixture('reservation_booking_multiroom.json')
        self.assertEqual(len(rooms), 2)
        self.assertEqual(len(set(r['refer'] for r in rooms)), 1)
        self.assertEqual(len(set(r['id'] for r in rooms)), 2)

    def test_webhook_envelopes(self):
        expected = {
            'created': ('RESERVATION_CREATED', 'CONFIRMED'),
            'cancelled': ('RESERVATION_CANCELLED', 'CANCELLED'),
        }
        for name, (event, status) in expected.items():
            envelope = load_fixture('webhook_reservation_%s.json' % name)
            self.assertHasKeys(envelope, ENVELOPE_REQUIRED, name)
            self.assertEqual(envelope['type'], event)
            # content is a string, signed exactly as received
            self.assertIsInstance(envelope['content'], basestring)
            signature = hmac.new(
                FIXTURE_WEBHOOK_KEY, envelope['content'].encode('utf-8'),
                hashlib.sha1).hexdigest()
            self.assertEqual(envelope['hmac'], signature)
            self.assertEqual(
                json.loads(envelope['content'])['status'], status)

    def test_roomrates_listing(self):
        products = load_fixture('roomrates_listing.json')
        for product in products:
            self.assertHasKeys(product, ROOM_REQUIRED, 'roomrates')
        rooms = [p for p in products if not p.get('derivedRule')]
        rates = [p for p in products if p.get('derivedRule')]
        self.assertEqual((len(rooms), len(rates)), (1, 1))
        self.assertEqual(rates[0]['derivedRule']['parent'], rooms[0]['id'])

    def test_ca_bundle_has_pinned_roots(self):
        # Regression: api.octorate.com must stay verifiable on the 2017 image
        with io.open(OCTORATE_CA_BUNDLE, encoding='ascii') as f:
            self.assertEqual(f.read().count(u'BEGIN CERTIFICATE'), 3)
        context = ssl.SSLContext(ssl.PROTOCOL_SSLv23)
        context.load_verify_locations(cafile=OCTORATE_CA_BUNDLE)
        self.assertEqual(context.cert_store_stats()['x509_ca'], 3)

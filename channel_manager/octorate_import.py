# -*- coding: utf-8 -*-
"""Pure normalization of a Connect reservation (``ApiReservationRespDTO``).

One Connect reservation is one room. See "Reservation model -> Odoo mapping"
in doc/octorate_connect_contract.md.
"""
import re
from datetime import datetime

import pytz

DEFAULT_TIMEZONE = 'America/Argentina/Buenos_Aires'
# '2020-03-19T23:00:00Z[UTC]'; only UTC is accepted
_DATETIME = re.compile(
    r'^(\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?)(?:\.\d+)?Z?(?:\[UTC\])?$')
_DATE = re.compile(r'^\d{4}-\d\d-\d\d$')


def _text(value):
    if value is None or value is False:
        return False
    return (u'%s' % value).strip() or False


def _upper(value):
    value = _text(value)
    return value and value.upper()


def _dict(value):
    return value if isinstance(value, dict) else {}


def _utc(value):
    """Return a naive UTC datetime, None when there is no value."""
    if not value:
        return None
    match = _DATETIME.match(value)
    if not match:
        raise ValueError('Invalid date-time in the reservation.')
    text = match.group(1)
    if len(text) == 16:
        text += ':00'
    return datetime.strptime(text, '%Y-%m-%dT%H:%M:%S')


def _server_datetime(value):
    value = _utc(value)
    return value and value.strftime('%Y-%m-%d %H:%M:%S')


def _local_date(value, timezone, fallback):
    """Date of the stay: the UTC date-time seen from the accommodation.

    The guest date is only the fallback: the reservation value is the one
    Octorate moves when the stay changes.
    """
    moment = _utc(value)
    if moment:
        return pytz.utc.localize(moment).astimezone(timezone).strftime(
            '%Y-%m-%d')
    if fallback and _DATE.match(fallback):
        return str(fallback)
    raise ValueError('The reservation has no check-in or check-out date.')


def _timezone(content):
    name = _dict(content.get('accommodation')).get('timeZone')
    try:
        return pytz.timezone(name or DEFAULT_TIMEZONE)
    except pytz.UnknownTimeZoneError:
        return pytz.timezone(DEFAULT_TIMEZONE)


def _booker(content):
    guests = [g for g in content.get('guests') or [] if isinstance(g, dict)]
    bookers = [g for g in guests if g.get('type') == 'BOOKER']
    return (bookers or guests or [{}])[0]


def _currency(value):
    # a string in the spec examples, an object in its schema (undocumented keys)
    if isinstance(value, dict):
        value = (value.get('code') or value.get('currencyCode')
                 or value.get('name') or value.get('id'))
    return _upper(value)


def normalize(content):
    """Return the values the importer needs; raise ValueError when unusable."""
    booker = _booker(content)
    timezone = _timezone(content)
    total = int(content.get('totalGuest') or 0)
    children = int(content.get('totalChildren') or 0)
    name = u' '.join(filter(None, [
        _text(booker.get('givenName')), _text(booker.get('familyName'))]))
    refer = _text(content.get('refer'))
    return {
        'octorate_id': _text(content.get('id')),
        'refer': refer,
        # OPEN: which of channelRefer and refer is the OTA booking id. The
        # former is taken when present; both are searched for duplicates.
        'ota_id': _text(content.get('channelRefer')) or refer,
        'channel_id': _text(content.get('channelId')),
        'channel_name': _text(content.get('channelName')),
        'status': _upper(content.get('status')),
        'product': _text(content.get('product')),
        'checkin_date': _local_date(
            content.get('checkin'), timezone, booker.get('checkin')),
        'checkout_date': _local_date(
            content.get('checkout'), timezone, booker.get('checkout')),
        'created': _server_datetime(content.get('createTime')),
        'updated': _server_datetime(content.get('updateTime')),
        'gross': float(content.get('roomGross') or 0.0),
        'currency': _currency(content.get('currency')),
        # OPEN: whether totalGuest counts the infants
        'adults': max(total - children, 1),
        'children': children,
        'observations': _text(content.get('channelNotes')),
        'guest': {
            'name': name.upper() or False,
            # OPEN: may be withheld and only served by contactInfo
            'email': _text(booker.get('email')),
            'phone': _text(booker.get('phone')),
            'street': _upper(booker.get('address')),
            'city': _upper(booker.get('city')),
            'zip': _text(booker.get('zipCode')),
            # the guest has no state or province
            'country_code': _upper(booker.get('residenceCountry')),
            'nationality_code': _upper(booker.get('nationality')),
        },
    }

# -*- coding: utf-8 -*-
"""Apply a normalized Connect reservation to hotel.reservation.

One hotel.reservation per OTA booking, one line per room. Each room is a
Connect reservation of its own, kept in channel.manager.bb.id with the values
last received, so that repeated deliveries change nothing and manual changes
in Odoo are not reverted by a delivery that brings nothing new.

Nothing here calls Octorate. Callers run it inside a savepoint: a failure
leaves no partial change.
"""
import logging

from openerp import api, models
from openerp.tools import float_compare

from .. import octorate_connect as connect
from .. import octorate_import

_logger = logging.getLogger(__name__)

TAX_NAME = 'IVA Ventas 21%'
CURRENCY = u'USD'
# stored in UTC: 12:00 and 10:00 in Argentina, as the legacy importer did
CHECKIN_TIME = '15:00:00'
CHECKOUT_TIME = '13:00:00'


class OctorateImportError(Exception):
    """A reservation that needs a person. The message must be ASCII."""


def _checkin(date):
    return '%s %s' % (date, CHECKIN_TIME)


def _checkout(date):
    return '%s %s' % (date, CHECKOUT_TIME)


def _room_values(data):
    """What channel.manager.bb.id remembers about one room."""
    return {
        'product': data['product'],
        'gross': data['gross'],
        'adults': data['adults'],
        'children': data['children'],
    }


def _room_changed(bb, data):
    return (bb.product != data['product']
            or float_compare(bb.gross, data['gross'], precision_digits=2)
            or bb.adults != data['adults']
            or bb.children != data['children'])


class ChannelManagerReservationImport(models.AbstractModel):
    _name = 'channel.manager.reservation.import'

    @api.model
    def foreign_reason(self, accommodation_id, channel_id):
        """Why a reservation with these ids is not ours to import, or None."""
        accommodation = connect.get_param(self.env, 'accommodation_id')
        if (accommodation and accommodation_id
                and accommodation_id != accommodation):
            return 'other accommodation'
        channel = connect.get_param(self.env, 'channel_id')
        if channel and channel_id == channel:
            return 'echo of our own channel'
        return None

    @api.model
    def apply_content(self, content, cancelled=False):
        """Import a Connect reservation (``ApiReservationRespDTO``).

        Entry point of the webhook and of the recover wizard. `cancelled`
        forces a cancellation whatever the status of the content says.
        Return ``(event state, message)``.
        """
        data = octorate_import.normalize(content)
        cancelled = cancelled or data['status'] == 'CANCELLED'
        if not cancelled and data['octorate_id']:
            events = self.env['channel.manager.webhook.event']
            if events._was_cancelled(data['octorate_id']):
                return 'ignored', 'the room was already cancelled'
            if events._is_older(data):
                return 'ignored', 'older than a processed delivery'
        return self.apply(data, cancelled)

    @api.model
    def apply(self, data, cancelled):
        """Import one room. Return ``(event state, message)``."""
        channel = self.env['channel.manager'].search(
            [('xml_id', '=', data['channel_id'])], limit=1)
        if not channel:
            name = (data['channel_name'] or u'?').encode('ascii', 'replace')
            return 'ignored', u'unknown channel %s (%s)' % (
                data['channel_id'], name)
        if not data['octorate_id'] or not data['ota_id']:
            raise OctorateImportError('The reservation has no id or refer.')
        self._lock()
        if cancelled:
            return self._cancel(data, channel)
        return self._upsert(data, channel)

    def _lock(self):
        """Serialize imports: rooms of one booking arrive at the same time.

        Updating shared rows makes a concurrent import fail with a
        serialization error, which Odoo answers by running the request again
        on a fresh snapshot.
        """
        self.env.cr.execute('UPDATE channel_manager SET write_date = '
                            "(now() at time zone 'UTC')")

    # lookup

    def _find(self, data, channel):
        """Return ``(reservation, bb record of this room)``, maybe empty."""
        channels = (channel.id, False)
        bbs = self.env['channel.manager.bb.id'].search([
            ('bb_id', '=', data['octorate_id']),
            ('reservation_id', '!=', False)])
        bbs = bbs.filtered(
            lambda b: b.reservation_id.channel_manager_id.id in channels)
        if bbs:
            return bbs[0].reservation_id, bbs[0]
        found = self.env['hotel.reservation'].search([
            ('res_id', 'in', list(set(filter(None, [
                data['ota_id'], data['refer']])))),
            ('channel_manager_id', 'in', list(channels))], order='id desc')
        active = found.filtered(lambda r: r.state != 'cancel')
        return (active or found)[:1], bbs

    def _line_of(self, reservation, bb):
        """The line of a room; rooms imported by the legacy code are paired
        by position, as the legacy code created them."""
        if bb.line_id:
            return bb.line_id
        lines = reservation.reservation_line.sorted(key=lambda l: l.id)
        bbs = reservation.bb_id_list.sorted(key=lambda b: b.id)
        if bb and not bbs.mapped('line_id') and len(lines) == len(bbs):
            return lines[list(bbs).index(bb)]
        return self.env['hotel_reservation.line']

    # creation and changes

    def _upsert(self, data, channel):
        if data['currency'] not in (CURRENCY, False):
            raise OctorateImportError(
                'Unsupported currency: only %s prices are imported.'
                % CURRENCY)
        if data['checkout_date'] <= data['checkin_date']:
            raise OctorateImportError('The check-out is not after check-in.')
        room_type = self.env['hotel.room.type'].search(
            [('room_type_id', '=', data['product'])], limit=1)
        if not room_type:
            raise OctorateImportError(
                'Unknown room type: no room type has the Octorate product id '
                '%s (it may be a derived rate).'
                % data['product'].encode('ascii', 'replace'))
        reservation, bb = self._find(data, channel)
        if not reservation:
            return self._create(data, channel, room_type)

        same_dates = (
            reservation.checkin_date == data['checkin_date']
            and reservation.checkout_date == data['checkout_date'])
        line = self._line_of(reservation, bb) if bb else bb.line_id
        if not line and not reservation.bb_id_list.mapped('line_id'):
            # legacy or manual reservation whose rooms cannot be told apart
            if same_dates:
                return 'ignored', u'%s already exists, rooms not linked' % (
                    reservation.reservation_no)
            raise OctorateImportError(
                'The reservation exists but its rooms are not linked to '
                'Octorate ids: change it by hand.')
        if reservation.state == 'cancel':
            if not bb and self._all_cancelled_by_ota(reservation):
                return self._reopen(data, reservation, room_type)
            if bb and same_dates:
                return 'ignored', u'%s is cancelled in Odoo' % (
                    reservation.reservation_no)
            raise OctorateImportError(
                'The reservation is cancelled in Odoo: not reopened.')

        adopted = line and not bb.line_id
        if adopted:
            # first delivery of a legacy room: only the dates are comparable
            bb.write(dict(_room_values(data), line_id=line.id))
        if line and same_dates and not _room_changed(bb, data):
            return 'processed', u'%s unchanged' % reservation.reservation_no
        if reservation.state == 'done':
            raise OctorateImportError(
                'The guest is already checked in: change the folio by hand.')
        if not line and not same_dates:
            raise OctorateImportError(
                'The new room has other dates than the reservation.')
        return self._update(data, reservation, bb, line, room_type,
                            same_dates)

    def _create(self, data, channel, room_type):
        nights = self._nights(data)
        room = self._free_room(room_type.cat_id, data)
        tax = self.env['account.tax'].search(
            [('name', '=', TAX_NAME)], limit=1)
        if not tax:
            _logger.warning('Octorate import: tax %s not found', TAX_NAME)
        partner = self._partner(data['guest'])
        reservation = self.env['hotel.reservation'].create({
            'res_id': data['ota_id'],
            'bb_id': data['octorate_id'],
            'channel_manager_id': channel.id,
            'partner_id': partner.id,
            'partner_invoice_id': partner.id,
            'partner_shipping_id': partner.id,
            'pricelist_id': self.env['product.pricelist'].search(
                [], limit=1).id,
            'checkin': _checkin(data['checkin_date']),
            'checkout': _checkout(data['checkout_date']),
            'checkin_date': data['checkin_date'],
            'checkout_date': data['checkout_date'],
            'checkin_hour': 12,
            'checkout_hour': 10,
            'adults': data['adults'],
            'children': data['children'],
            'observations': data['observations'],
            'tax_id': tax.id,
            'dolar_rate': self._dollar_rate(),
            'dolar': data['gross'],
            'reservation_line': [(0, 0, {
                'list_price': data['gross'] / nights,
                'reserve': [(6, 0, room.ids)],
            })],
        })
        self.env['channel.manager.bb.id'].create(dict(
            _room_values(data),
            bb_id=data['octorate_id'],
            reservation_id=reservation.id,
            line_id=reservation.reservation_line.id))
        reservation.confirmed_reservation()
        return 'processed', u'created %s with room %s' % (
            reservation.reservation_no, room.name)

    def _update(self, data, reservation, bb, line, room_type, same_dates):
        """Write one room of a reservation, moving rooms when needed."""
        lines = reservation.reservation_line
        move_type = bool(line) and any(
            r.categ_id != room_type.cat_id for r in line.reserve)
        rebook = (not line or move_type or not same_dates
                  or reservation.state == 'draft')
        if rebook:
            # free our own rooms first, so that they count as available
            self.env['hotel.room.reservation.line'].search(
                [('reservation_id', '=', reservation.id)]).unlink()
            reservation.set_to_draft_reservation()
        reservation.write({
            'checkin': _checkin(data['checkin_date']),
            'checkout': _checkout(data['checkout_date']),
            'checkin_date': data['checkin_date'],
            'checkout_date': data['checkout_date'],
        })
        nights = self._nights(data)
        taken = []
        if not same_dates or move_type:
            # the dates belong to the reservation: every room follows them
            for other in lines:
                chosen = []
                for room in other.reserve:
                    categ = (room_type.cat_id if other == line
                             else room.categ_id)
                    new = self._free_room(categ, data, taken, prefer=room)
                    taken.append(new.id)
                    chosen.append(new.id)
                other.write({'reserve': [(6, 0, chosen)]})
        price = data['gross'] / nights
        if line:
            line.write({'list_price': price})
            bb.write(_room_values(data))
            done = u'updated room %s of' % u', '.join(
                line.reserve.mapped('name'))
        else:
            room = self._free_room(
                room_type.cat_id, data, lines.mapped('reserve').ids)
            line = self.env['hotel_reservation.line'].create({
                'line_id': reservation.id,
                'list_price': price,
                'reserve': [(6, 0, room.ids)],
            })
            self.env['channel.manager.bb.id'].create(dict(
                _room_values(data),
                bb_id=data['octorate_id'],
                reservation_id=reservation.id,
                line_id=line.id))
            done = u'added room %s to' % room.name
        reservation.invalidate_cache()
        self._write_totals(reservation)
        if rebook:
            reservation.confirmed_reservation()
        if not same_dates and len(lines) > 1:
            done = u'moved the dates of all rooms and %s' % done
        return 'processed', u'%s %s' % (done, reservation.reservation_no)

    def _reopen(self, data, reservation, room_type):
        """A room arrives after the others of its booking were cancelled."""
        self.env['hotel.room.reservation.line'].search(
            [('reservation_id', '=', reservation.id)]).unlink()
        reservation.set_to_draft_reservation()
        reservation.reservation_line.unlink()
        reservation.bb_id_list.unlink()
        reservation.invalidate_cache()
        # no write on the guests here: it would require the lines just removed
        reservation.bb_id = data['octorate_id']
        same_dates = (
            reservation.checkin_date == data['checkin_date']
            and reservation.checkout_date == data['checkout_date'])
        state, message = self._update(
            data, reservation, self.env['channel.manager.bb.id'],
            self.env['hotel_reservation.line'], room_type, same_dates)
        return state, u'reopened: %s' % message

    # cancellation

    def _cancel(self, data, channel):
        reservation, bb = self._find(data, channel)
        if not reservation:
            return 'processed', u'cancelled before being imported'
        number = reservation.reservation_no
        if reservation.state == 'cancel':
            return 'processed', u'%s already cancelled' % number
        lines = reservation.reservation_line
        line = self._line_of(reservation, bb) if bb else bb.line_id
        if not line:
            if reservation.bb_id_list.mapped('line_id'):
                return 'processed', u'room not in %s, nothing to cancel' % (
                    number)
            if len(lines) > 1:
                raise OctorateImportError(
                    'The rooms of the reservation are not linked to Octorate '
                    'ids: cancel the room by hand.')
        if reservation.state == 'done':
            raise OctorateImportError(
                'The guest is already checked in: cancel the folio by hand.')
        if line and len(lines) > 1:
            rooms = u', '.join(line.reserve.mapped('name'))
            line.unlink()
            bb.unlink()
            reservation.invalidate_cache()
            if reservation.bb_id == data['octorate_id']:
                reservation.bb_id = reservation.bb_id_list[:1].bb_id
            self._write_totals(reservation)
            return 'processed', u'cancelled room %s of %s' % (rooms, number)
        reservation.with_context(octorate_no_push=True).cancel_reservation()
        return 'processed', u'cancelled reservation %s' % number

    def _all_cancelled_by_ota(self, reservation):
        ids = reservation.bb_id_list.mapped('bb_id')
        return bool(ids) and all(
            self.env['channel.manager.webhook.event']._was_cancelled(i)
            for i in ids)

    # values

    def _write_totals(self, reservation):
        """Guests and dollar subtotal are the sum of the rooms, only known
        when every line is linked to one."""
        bbs = reservation.bb_id_list
        if len(bbs.filtered('line_id')) != len(reservation.reservation_line):
            return
        reservation.write({
            'adults': sum(bbs.mapped('adults')),
            'children': sum(bbs.mapped('children')),
            # dollar total of the booking, for every channel (Booking too)
            'dolar': sum(bbs.mapped('gross')),
        })

    def _dollar_rate(self):
        """Refresh the dollar rate; on failure the last known one is used."""
        try:
            with self.env.cr.savepoint():
                self.env['currency.rate.update.service'].sudo().search(
                    []).refresh_currency()
        except Exception as error:
            _logger.warning('Octorate import: currency refresh failed (%s)',
                            type(error).__name__)
        self.env.invalidate_all()
        return round(1 / self.env.ref('base.USD').rate, 2)

    def _nights(self, data):
        return self.env['hotel.reservation']._get_dur(
            _checkin(data['checkin_date']), _checkout(data['checkout_date']))

    def _free_room(self, category, data, taken=(), prefer=None):
        """First room of the category that is free every night of the stay."""
        summary = self.env['room.reservation.summary'].check_reservation(
            [category.id], '%s 12:00:00' % data['checkin_date'],
            '%s 10:00:00' % data['checkout_date'])
        free = [
            room['value'][0]['room_id'] for room in summary['room_summary']
            if room['value']
            and all(day['state'] == 'Libre' for day in room['value'])]
        free = [room_id for room_id in free if room_id not in taken]
        if not free:
            raise OctorateImportError(
                'There is no free room of the type for Octorate product %s '
                'from %s to %s.' % (
                    data['product'].encode('ascii', 'replace'),
                    data['checkin_date'], data['checkout_date']))
        if prefer and prefer.id in free:
            return prefer
        return self.env['hotel.room'].browse(free[0])

    def _partner(self, guest):
        """Partner with the guest name, created when there is none."""
        if not guest['name']:
            raise OctorateImportError('The reservation has no guest name.')
        partners = self.env['res.partner']
        partner = partners.search([('name', '=', guest['name'])], limit=1)
        if partner:
            return partner
        values = {key: guest[key] for key in (
            'name', 'email', 'phone', 'street', 'city', 'zip')}
        values['customer'] = True
        for field, code in (('country_id', guest['country_code']),
                            ('nationality_id', guest['nationality_code'])):
            if code:
                values[field] = self.env['res.country'].search(
                    [('code', '=', code)], limit=1).id
        return partners.create(values)

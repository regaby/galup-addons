# -*- coding: utf-8 -*-
"""Deliveries received from the Octorate webhooks.

See doc/octorate_connect_contract.md. The raw ``content`` carries guest data:
it is stored, never logged.
"""
import hashlib
import hmac
import json
import logging

from psycopg2.extensions import TransactionRollbackError

from openerp import api, fields, models, tools
from openerp.exceptions import AccessError

from .. import octorate_connect as connect
from .. import octorate_import

_logger = logging.getLogger(__name__)


def _utf8(value):
    return value.encode('utf-8') if isinstance(value, unicode) else value


def _json_object(text):
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _text(value):
    """Return a scalar of the content as text, False when there is none."""
    if isinstance(value, (basestring, int, long)) and value != u'':
        return u'%s' % value
    return False


def _accommodation_id(content):
    accommodation = content.get('accommodation')
    if isinstance(accommodation, dict):
        return _text(accommodation.get('id'))
    return False


def _valid_signature(key, content, signature):
    """`signature` is the HMAC-SHA1 hex of `content` exactly as received."""
    if not key or not isinstance(signature, basestring):
        return False
    expected = hmac.new(_utf8(key), _utf8(content), hashlib.sha1).hexdigest()
    return hmac.compare_digest(expected, _utf8(signature))


class ChannelManagerWebhookEvent(models.Model):
    _name = 'channel.manager.webhook.event'
    _description = 'Octorate webhook event'
    _order = 'id desc'
    _rec_name = 'reservation_id'

    event_type = fields.Char(string='Event', readonly=True)
    reservation_id = fields.Char(
        string='Octorate Reservation Id', readonly=True, index=True)
    refer = fields.Char(string='Refer', readonly=True)
    accommodation_id = fields.Char(string='Accommodation Id', readonly=True)
    channel_id = fields.Char(string='Channel Id', readonly=True)
    channel_name = fields.Char(string='Channel', readonly=True)
    content = fields.Text(string='Content', readonly=True)
    content_hash = fields.Char(string='Content Hash', readonly=True)
    received_at = fields.Datetime(
        string='Received', readonly=True, default=fields.Datetime.now)
    state = fields.Selection([
        ('received', 'Received'),
        ('ignored', 'Ignored'),
        ('processed', 'Processed'),
        ('error', 'Error'),
    ], string='State', default='received', readonly=True)
    message = fields.Char(string='Detail', readonly=True)
    attempts = fields.Integer(string='Attempts', readonly=True)

    @api.model
    def _receive(self, body):
        """Verify, store and process a delivery. Return the HTTP status.

        Nothing is stored unless the signature is valid. Callers use sudo.
        """
        envelope = _json_object(body)
        if envelope is None:
            return self._reject(400, None, 'malformed envelope')
        event_type = envelope.get('type')
        content = envelope.get('content')
        if not isinstance(content, basestring):
            return self._reject(400, event_type, 'malformed envelope')
        key = connect.get_param(self.env, 'webhook_key')
        if not key:
            return self._reject(401, event_type, 'no webhook key configured')
        if not _valid_signature(key, content, envelope.get('hmac')):
            return self._reject(401, event_type, 'invalid signature')
        data = _json_object(content) or {}
        self.create({
            'event_type': _text(event_type),
            'reservation_id': _text(data.get('id')),
            'refer': _text(data.get('refer')),
            'accommodation_id': _accommodation_id(data),
            'channel_id': _text(data.get('channelId')),
            'channel_name': _text(data.get('channelName')),
            'content': content,
            'content_hash': hashlib.sha256(_utf8(content)).hexdigest(),
        })._process_safely()
        return 200

    @api.model
    def _reject(self, status, event_type, reason):
        # the event type is unverified input: log it only if it looks like one
        if not (isinstance(event_type, basestring)
                and connect.ERROR_NAME.match(event_type)):
            event_type = '-'
        _logger.warning('Octorate webhook rejected: %s (event %s)',
                        reason, str(event_type))
        return status

    @api.multi
    def process_again(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError('Only administrators can process events again.')
        for event in self.sudo():
            event._process_safely()
        return True

    @api.multi
    def _process_safely(self):
        """Run `_process`; a failure is recorded on the event, not raised."""
        self.ensure_one()
        self.attempts += 1
        try:
            with self.env.cr.savepoint():
                self._process()
        except TransactionRollbackError:
            # concurrent update: Odoo runs the whole request again
            raise
        except Exception as error:
            # drop whatever the rolled back savepoint left in the cache
            self.env.clear()
            name = type(error).__name__
            _logger.error('Octorate webhook event %s failed: %s',
                          self.id, name)
            self.write({
                'state': 'error',
                'message': u'%s: %s' % (
                    name, tools.ustr(error)[:200]),
            })

    @api.multi
    def _process(self):
        """Filter out what must not be imported and import the rest."""
        self.ensure_one()
        data = _json_object(self.content)
        if data is None:
            raise ValueError('The content is not a JSON object.')
        reason = self._ignore_reason()
        if reason:
            self.write({'state': 'ignored', 'message': reason})
            return
        self._import_reservation(data)
        if not connect.get_param(self.env, 'channel_id'):
            self.message = u'%s (own channel id is not configured)' % (
                self.message or u'')

    @api.multi
    def _ignore_reason(self):
        if self.event_type not in connect.WEBHOOK_EVENTS:
            return 'unsupported event type'
        accommodation = connect.get_param(self.env, 'accommodation_id')
        if (accommodation and self.accommodation_id
                and self.accommodation_id != accommodation):
            return 'other accommodation'
        channel = connect.get_param(self.env, 'channel_id')
        if channel and self.channel_id == channel:
            return 'echo of our own channel'
        if self.reservation_id and self.search_count([
                ('id', '!=', self.id),
                ('state', '=', 'processed'),
                ('event_type', '=', self.event_type),
                ('reservation_id', '=', self.reservation_id),
                ('content_hash', '=', self.content_hash)]):
            return 'duplicate delivery'
        return None

    @api.multi
    def _import_reservation(self, content):
        """Import the reservation of one event.

        `self` is one event with superuser rights and `content` the parsed
        reservation (``ApiReservationRespDTO``). Sets ``state`` ('processed' or
        'ignored') and ``message``. Raising rolls back the hook and marks the
        event 'error'. Deliveries repeat and may arrive out of order.
        """
        data = octorate_import.normalize(content)
        cancelled = (self.event_type == 'RESERVATION_CANCELLED'
                     or data['status'] == 'CANCELLED')
        state, message = None, None
        if not cancelled and data['octorate_id']:
            if self._was_cancelled(data['octorate_id']):
                state, message = 'ignored', 'the room was already cancelled'
            elif self._is_older(data):
                state, message = 'ignored', 'older than a processed delivery'
        if not state:
            state, message = self.env[
                'channel.manager.reservation.import'].apply(data, cancelled)
        self.write({'state': state, 'message': message})

    @api.model
    def _processed_contents(self, reservation_id):
        """``(event type, content)`` of the processed events of one room."""
        events = self.search([('reservation_id', '=', reservation_id),
                              ('state', '=', 'processed')])
        return [(e.event_type, _json_object(e.content) or {}) for e in events]

    @api.model
    def _was_cancelled(self, reservation_id):
        return any(
            event_type == 'RESERVATION_CANCELLED'
            or content.get('status') == 'CANCELLED'
            for event_type, content in self._processed_contents(
                reservation_id))

    @api.model
    def _is_older(self, data):
        if not data['updated']:
            return False
        for _, content in self._processed_contents(data['octorate_id']):
            try:
                updated = octorate_import.normalize(content)['updated']
            except ValueError:
                continue
            if updated and updated > data['updated']:
                return True
        return False

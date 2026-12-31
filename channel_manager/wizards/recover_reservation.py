# -*- coding: utf-8 -*-
"""Import one reservation again, asking Octorate Connect for it by id."""
import re

from openerp import api, fields, models
from openerp.exceptions import AccessError, UserError

from .. import octorate_client as client
from .. import octorate_connect as connect
from ..models.reservation_import import OctorateImportError
from ..models.webhook_event import _accommodation_id, _text

GROUPS = ('channel_manager.group_channel_manager', 'base.group_system')
_DIGITS = re.compile(r'^[0-9]+$')


class RecoverReservation(models.TransientModel):

    _name = 'recover.reservation'
    _description = 'recover.reservation'

    reservation_id = fields.Char(
        string='Reservation ID',
        required=True,
    )
    result = fields.Text(string='Result', readonly=True)

    @api.multi
    def recover(self):
        self.ensure_one()
        if not any(self.env.user.has_group(group) for group in GROUPS):
            raise AccessError('Only channel managers can recover reservations.')
        self.result = self._recover((self.reservation_id or u'').strip())
        return {
            'type': 'ir.actions.act_window',
            'name': 'Recover reservation',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'view_type': 'form',
            'views': [(False, 'form')],
            'target': 'new',
        }

    @api.multi
    def _recover(self, reservation_id):
        """Fetch and import one reservation; return the text to show."""
        content = self._fetch(reservation_id)
        # as the webhook does: the importer needs more than the user's rights
        importer = self.env['channel.manager.reservation.import'].sudo()
        reason = importer.foreign_reason(
            _accommodation_id(content), _text(content.get('channelId')))
        if reason == 'other accommodation':
            raise UserError(
                'The reservation belongs to another accommodation, nothing '
                'was imported.')
        if reason:
            return (u'This is our own reservation (created by Odoo), nothing '
                    u'was imported.')
        try:
            state, message = importer.apply_content(content)
        except (OctorateImportError, ValueError) as error:
            raise UserError(u'The reservation was not imported: %s' % error)
        done = u'Done' if state == 'processed' else u'Nothing imported'
        result = u'%s: %s' % (done, message)
        if not connect.get_param(self.env, 'channel_id'):
            result += u' (own channel id is not configured)'
        return result

    @api.model
    def _fetch(self, reservation_id):
        """Return the reservation as Octorate has it now."""
        if not _DIGITS.match(reservation_id):
            raise UserError('The reservation id must contain only digits.')
        accommodation = connect.get_param(self.env, 'accommodation_id')
        if not accommodation:
            raise UserError(
                'Set the accommodation id in the Channel Manager settings '
                'first.')
        try:
            body = client.call(
                self.env, 'GET', '/rest/v1/reservation/%s/%s' % (
                    str(accommodation), str(reservation_id)))
        except connect.OctorateApiError as error:
            if error.status == 404:
                raise UserError(
                    'Reservation %s was not found in Octorate (HTTP 404%s).' % (
                        str(reservation_id),
                        ', %s' % error.name if error.name else ''))
            raise UserError(unicode(error))
        except connect.OctorateConnectError as error:
            raise UserError(unicode(error))
        if isinstance(body, dict) and isinstance(body.get('data'), dict):
            body = body['data']
        if not isinstance(body, dict):
            raise UserError('Octorate sent an unreadable reservation.')
        return body

# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

# from openerp.osv import fields, osv
# from openerp import api, fields, models, _
import logging

from openerp import SUPERUSER_ID, api
from openerp.exceptions import AccessError, UserError
from openerp.osv import fields, osv

from .. import octorate_client, octorate_connect

_logger = logging.getLogger(__name__)

SYSTEM = 'base.group_system'
# ir.config_parameter names, shown in the form as `connect_<name>`
CONNECT_PARAMS = (
    'base_url',
    'client_id',
    'client_secret',
    'webhook_key',
    'accommodation_id',
    'channel_id',
)
# pasted values may carry inner spaces; these never contain any
NO_SPACE_PARAMS = ('client_id', 'client_secret', 'webhook_key')
NUMERIC_PARAMS = ('accommodation_id', 'channel_id')

def _connection_report(result, configured_id):
    # the spec declares a bare array, its examples wrap lists in `data`
    if isinstance(result, dict):
        result = result.get('data')
    accommodations = [
        (u'%s' % item['id'], item.get('name') or u'')
        for item in (result if isinstance(result, list) else [])
        if isinstance(item, dict) and item.get('id')]
    if not accommodations:
        return u'Connected, but Octorate returned no accommodation.'
    lines = [u'Connection OK. Accommodations this token can access:']
    lines += [u'%s - %s' % item for item in accommodations]
    if not configured_id:
        lines.append(u'Warning: no Accommodation Id is configured.')
    elif configured_id not in dict(accommodations):
        lines.append(
            u'Warning: the configured Accommodation Id %s is not among them.'
            % configured_id)
    return u'\n'.join(lines)


def _channel_report(status, response_fields, portal_id):
    lines = [u'Channel created in Octorate (HTTP %s).' % status]
    if portal_id:
        lines.append(u'Portal id: %s' % portal_id)
    else:
        lines.append(u'Octorate sent no portal id.')
    lines += [
        u'Response fields: %s' % (u', '.join(response_fields) or u'none'),
        u'',
        u'Next: email Octorate so they confirm the channelId to use, then '
        u'write it in the "Channel Id" field and press Apply.',
    ]
    return u'\n'.join(lines)


def _webhook_report(endpoint, outcomes):
    lines = [u'Webhook endpoint: %s' % endpoint, u'']
    lines += [u'%s: %s' % item for item in outcomes]
    return u'\n'.join(lines)


class channel_manager_configuration(osv.osv):
    _name = 'channel.manager.config.settings'
    _inherit = 'res.config.settings'	
    
    _columns = {
        'apikey': fields.char('Api Key'),
        'property_id': fields.char('Property Id'),
        # Octorate Connect, stored in ir.config_parameter
        'connect_base_url': fields.char('Base URL', groups=SYSTEM),
        'connect_client_id': fields.char('Client Id', groups=SYSTEM),
        'connect_client_secret': fields.char('Client Secret', groups=SYSTEM),
        'connect_webhook_key': fields.char(
            'Webhook Signing Key', groups=SYSTEM),
        'connect_accommodation_id': fields.char(
            'Accommodation Id', groups=SYSTEM),
        'connect_channel_id': fields.char('Channel Id', groups=SYSTEM),
        'connect_redirect_uri': fields.char(
            'Redirect URI', readonly=True, groups=SYSTEM),
        'connect_status': fields.char(
            'Connection Status', readonly=True, groups=SYSTEM),
        # only filled to show the result of a button in a dialog
        'connect_result': fields.text(
            'Result', readonly=True, groups=SYSTEM),
    }

    def _is_system(self, cr, uid, context=None):
        return self.pool['res.users'].has_group(cr, uid, SYSTEM)

    def get_default_connect_params(self, cr, uid, fields_list, context=None):
        if not self._is_system(cr, uid, context=context):
            return {}
        env = api.Environment(cr, uid, context or {})
        res = dict(
            ('connect_%s' % name, octorate_connect.get_param(env, name))
            for name in CONNECT_PARAMS)
        res['connect_base_url'] = octorate_connect.get_base_url(env)
        res['connect_redirect_uri'] = octorate_connect.get_redirect_uri(env)
        res['connect_status'] = octorate_connect.get_connection_status(env)
        return res

    def set_connect_params(self, cr, uid, ids, context=None):
        # reachable by RPC: only administrators may write these parameters
        if not self._is_system(cr, uid, context=context):
            return
        env = api.Environment(cr, uid, context or {})
        record = self.browse(cr, uid, ids[0], context=context)
        for name in CONNECT_PARAMS:
            value = (record['connect_%s' % name] or '').strip()
            if name in NO_SPACE_PARAMS:
                value = u''.join(value.split())
            if name in NUMERIC_PARAMS and value and not value.isdigit():
                raise UserError('%s must contain digits only.'
                                % self._columns['connect_%s' % name].string)
            octorate_connect.set_param(env, name, value)

    def connect_octorate(self, cr, uid, ids, context=None):
        if not self._is_system(cr, uid, context=context):
            raise AccessError('Only administrators can connect to Octorate.')
        # keep what was typed in the form even without pressing Apply
        self.set_connect_params(cr, uid, ids, context=context)
        env = api.Environment(cr, uid, context or {})
        try:
            url = octorate_connect.start_authorization(env)
        except octorate_connect.OctorateConnectError as error:
            raise UserError(unicode(error))
        return {
            'type': 'ir.actions.act_url',
            'url': url,
            'target': 'self',
        }

    def test_octorate_connection(self, cr, uid, ids, context=None):
        """Show which accommodations the saved token can access.

        The result is a UserError so that nothing typed in the form is saved.
        """
        if not self._is_system(cr, uid, context=context):
            raise AccessError('Only administrators can test the connection.')
        env = api.Environment(cr, uid, context or {})
        record = self.browse(cr, uid, ids[0], context=context)
        try:
            result = octorate_client.call(
                env, 'GET', '/rest/v1/accommodation')
        except octorate_connect.OctorateConnectError as error:
            raise UserError(unicode(error))
        raise UserError(_connection_report(
            result, (record.connect_accommodation_id or u'').strip()))

    def create_octorate_channel(self, cr, uid, ids, context=None):
        """Create our channel and show the result in a dialog.

        Success returns an action instead of raising: a UserError would roll
        back the stored portal id.
        """
        if not self._is_system(cr, uid, context=context):
            raise AccessError('Only administrators can create the channel.')
        env = api.Environment(cr, uid, context or {})
        try:
            result = octorate_client.create_portal(env)
        except octorate_connect.OctorateConnectError as error:
            raise UserError(unicode(error))
        return self._show_result(
            cr, uid, ids, 'Octorate channel', _channel_report(*result),
            context=context)

    def subscribe_octorate_webhooks(self, cr, uid, ids, context=None):
        """Subscribe our webhook endpoint and show the result in a dialog."""
        if not self._is_system(cr, uid, context=context):
            raise AccessError('Only administrators can subscribe webhooks.')
        env = api.Environment(cr, uid, context or {})
        try:
            result = octorate_client.subscribe_webhooks(env)
        except octorate_connect.OctorateConnectError as error:
            raise UserError(unicode(error))
        return self._show_result(
            cr, uid, ids, 'Octorate webhooks', _webhook_report(*result),
            context=context)

    def _show_result(self, cr, uid, ids, title, text, context=None):
        """Return a dialog with `text`; unlike a UserError it commits."""
        self.write(cr, uid, ids, {'connect_result': text}, context=context)
        env = api.Environment(cr, uid, context or {})
        view = env.ref('channel_manager.view_octorate_channel_result')
        return {
            'type': 'ir.actions.act_window',
            'name': title,
            'res_model': self._name,
            'res_id': ids[0],
            'view_mode': 'form',
            'view_type': 'form',
            'views': [(view.id, 'form')],
            'target': 'new',
        }

    def set_apikey(self, cr, uid, ids, context=None):
        apikey = self.browse(cr, uid, ids, context=context).apikey
        res = self.pool.get('ir.values').set_default(cr, SUPERUSER_ID, 'channel.manager.config.settings', 'apikey', apikey)
        return res

    def set_property_id(self, cr, uid, ids, context=None):
        property_id = self.browse(cr, uid, ids, context=context).property_id
        res = self.pool.get('ir.values').set_default(cr, SUPERUSER_ID, 'channel.manager.config.settings', 'property_id', property_id)
        return res
    

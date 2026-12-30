# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

# from openerp.osv import fields, osv
# from openerp import api, fields, models, _
import logging

from openerp import SUPERUSER_ID, api
from openerp.exceptions import AccessError, UserError
from openerp.osv import fields, osv

from .. import octorate_connect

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

    def set_apikey(self, cr, uid, ids, context=None):
        apikey = self.browse(cr, uid, ids, context=context).apikey
        res = self.pool.get('ir.values').set_default(cr, SUPERUSER_ID, 'channel.manager.config.settings', 'apikey', apikey)
        return res

    def set_property_id(self, cr, uid, ids, context=None):
        property_id = self.browse(cr, uid, ids, context=context).property_id
        res = self.pool.get('ir.values').set_default(cr, SUPERUSER_ID, 'channel.manager.config.settings', 'property_id', property_id)
        return res
    

from openerp import models, fields, api
import requests
from openerp.exceptions import except_orm, UserError, ValidationError

class RecoverReservation(models.TransientModel):

    _name = 'recover.reservation'
    _description = 'recover.reservation'

    channel_id = fields.Many2one(
        'channel.manager',
        string='Portal',
        required=True,
    )
    reservation_id = fields.Char(
        string='Reservation ID',
        required=True,
    )

    @api.multi
    def recover(self):
        config_obj = self.env['channel.manager.config.settings']
        config = config_obj.search([],order="id desc",limit=1)
        xml = {
            'status': u'new', 
            'reservationid': self.reservation_id,
            'siteid': self.channel_id.xml_id,
            'site': self.channel_id.xml_name,
            'propertyid': config.property_id,
            'from_avemar': True,
        }
        headers = {'Content-Type': 'application/x-www-form-urlencoded;charset=utf-8'}
        url = self.env['ir.config_parameter'].get_param('web.base.url') + '/test'
        msg = requests.post(url, data=xml, headers=headers).text
        raise UserError(msg)

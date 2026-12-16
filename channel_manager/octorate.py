# -*- coding: utf-8 -*-
import os

# CA bundle used to verify api.octorate.com. The Odoo 9 image ships a 2017
# system CA store that lacks "DigiCert TLS RSA4096 Root G5", the root Octorate
# chains to since December 2026. Update this file if Octorate changes its CA.
OCTORATE_CA_BUNDLE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), 'data', 'octorate_ca.pem')

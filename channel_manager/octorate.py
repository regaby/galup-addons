# -*- coding: utf-8 -*-
import os

# CA bundle used to verify api.octorate.com. The Odoo 9 image ships a 2017
# system CA store that cannot verify Octorate's current chains, so we pin the
# roots ourselves:
# - DigiCert TLS RSA4096 Root G5 (Octorate's certificate until 2026-12-22)
# - ISRG Root X1 and ISRG Root X2 (Let's Encrypt, used since 2026-12-22)
# Update this file if Octorate changes its CA again.
OCTORATE_CA_BUNDLE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), 'data', 'octorate_ca.pem')

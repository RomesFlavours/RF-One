"""RF-One production entrypoint: preserve Legal Entity and every existing Web route.

Shift is registered with the same RF-One account session and Registry-area
authorization; no staging URL, account injection or temporary UAT token.
"""
from legal_entity_dossier_wsgi import app
from db import SessionFactory
from auth import require_login, load_current_account
from rf_shift import register_production

register_production(app, SessionFactory=SessionFactory,
                    require_login=require_login,
                    load_current_account=load_current_account)

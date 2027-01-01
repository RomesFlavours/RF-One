"""RF-One production release overlay: keep deployed app and its other modules intact.

The corresponding activation is also committed in RF-One Web/app.py so future
full builds inherit the feature without this overlay. Activation is idempotent.
"""
from app import app, SessionFactory, require_admin, require_csrf
from legal_entity_admin_routes import activate_legal_entity_dossier
activate_legal_entity_dossier(
    app, SessionFactory=SessionFactory,
    require_admin=require_admin, require_csrf=require_csrf)

"""Staging-only Training PDF editor overlay. The original staging WSGI guard remains authoritative."""
import re
from db import SessionFactory
import auth
import staging_wsgi as stage
from training_workspace_routes import install as install_training_workspace
from visual_menu_routes import register_visual_menu_routes

_previous_allowed = stage.allowed_path

def training_editor_allowed(path, method):
    if path == '/training/manage/content':
        return method in ('GET', 'HEAD')
    if path in ('/training/manage/content/save', '/training/manage/content/import-pdf'):
        return method == 'POST'
    if method in ('GET', 'HEAD') and re.fullmatch(r'/training/manage/content/[0-9]+/preview', path):
        return True
    if method in ('GET', 'HEAD') and re.fullmatch(r'/training/course-file/[0-9]+', path):
        return True
    if method in ('GET', 'HEAD') and re.fullmatch(r'/training/course-assignment/[0-9]+', path):
        return True
    if path in ('/training/access', '/training/sign-in') and method in ('GET', 'HEAD', 'POST'):
        return True
    return _previous_allowed(path, method)

stage.allowed_path = training_editor_allowed
app = stage.app
app.config['MAX_CONTENT_LENGTH'] = 30 * 1024 * 1024
app.config['MAX_FORM_MEMORY_SIZE'] = 2 * 1024 * 1024
install_training_workspace(app, SessionFactory=SessionFactory, auth=auth)
register_visual_menu_routes(app, SessionFactory=SessionFactory,
    load_current_account=auth.load_current_account, require_csrf=auth.require_csrf)

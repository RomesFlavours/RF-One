"""Staging-only development Home; MyRF remains a separate personal workspace.

Do not install in production. Do not copy operational module databases.
"""
import os
from flask import render_template, request, redirect
import auth

def install_staging_workspace(app):
    if os.environ.get('RFONE_STAGING_WORLD_MODE') != '1':
        return
    original_home=app.view_functions.get('home')
    if original_home is None:
        raise RuntimeError('MyRF personal home is missing: refuse staging replacement')

    app.add_url_rule('/myrf/home', endpoint='staging_personal_myrf',
                     view_func=original_home, methods=['GET'])

    @app.get('/staging')
    @auth.require_login
    def staging_workspace():
        return render_template('staging_workspace.html')

    @app.get('/staging/security-system')
    @auth.require_login
    def staging_security_system_preview():
        return render_template('staging_security_system_preview.html')

    @app.before_request
    def staging_root_is_development_home():
        if request.method == 'GET' and request.path == '/':
            return redirect('/staging', code=302)
        return None

"""Overlay the canonical Security System onto the *currently deployed* image.
Preserve production Registry/Shift/Management code rather than replacing it
with a possibly older repository copy.
"""
from pathlib import Path
import sys

app_file=Path(sys.argv[1])
home_file=Path(sys.argv[2])
app=app_file.read_text()
home=home_file.read_text()
if "from security_system import attach2 as attach_security_system" not in app:
    app += (
        "\n# Canonical Security System — explicit migration outside web startup.\n"
        "from security_system import attach2 as attach_security_system\n"
        "attach_security_system(app, SessionFactory, auth)\n"
    )
if "Security System</strong>" not in home:
    anchor='    <a class="home-row" href="{{ url_for(\'profile\') }}"><strong>Profile</strong>'
    assert home.count(anchor)==1, "Refuse to change unexpected production MyRF template"
    home=home.replace(anchor,
        '    <a class="home-row" href="{{ url_for(\'security_passkeys\') }}"><strong>Security System</strong> &mdash; Passkeys and secure sign-in settings.</a>\n'+anchor)
if "register a passkey" not in home:
    anchor='<header class="myrf-heading">'
    assert home.count(anchor)==1, "Refuse to change unexpected MyRF heading"
    home=home.replace(anchor,
        '{% if request.args.get(\'enroll\') == \'1\' %}\n'
        '<div class="info" role="status">Your email sign-in was verified. You may <a href="{{ url_for(\'security_passkeys\') }}">register a passkey</a> for next time, or continue to MyRF.</div>\n'
        '{% endif %}\n'+anchor)
# A just-verified password can enroll a passkey within a short freshness window.
if "session['rf_fresh']" not in app:
    app=app.replace(
        "from flask import Flask, abort, flash, g, redirect, render_template, request, send_from_directory, url_for",
        "from flask import Flask, abort, flash, g, redirect, render_template, request, send_from_directory, url_for, session")
    app=app.replace("import os\\n", "import os\\nfrom time import time as _security_time\\n", 1)
    anchor="        log_in(result.account.id, result.account.session_version)\\n"
    assert app.count(anchor)==1, "Password login anchor changed"
    app=app.replace(anchor, anchor +
        "        session['rf_fresh'] = result.account.id\\n" +
        "        session['rf_time'] = _security_time()\\n")

assert "register_shift_production" in app or "register_shift" in app, "Production Shift integration must survive"
assert "MyRF" in home and "RF-One modules" in home
compile(app, str(app_file), "exec")
app_file.write_text(app)
home_file.write_text(home)
print("SECURITY_OVERLAY_EXISTING_PRODUCTION_MODULES_PRESERVED",flush=True)

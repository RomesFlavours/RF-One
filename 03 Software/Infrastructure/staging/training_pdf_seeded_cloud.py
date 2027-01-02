"""Isolated Training staging entrypoint; rejects any production or unverified DB."""
import os
from sqlalchemy.engine.url import make_url

if os.environ.get("RFONE_STAGING_MODE") != "management":
    raise RuntimeError("Training PDF editor must run only in management staging")
url = make_url(os.environ["RFONE_DATABASE_URL"])
host = os.environ["RFONE_STAGING_DB_HOST"]
if (url.host != host or not (url.database or "").startswith("rfone_staging_")
        or not (url.username or "").startswith("rfone_staging_")
        or url.drivername not in ("postgresql", "postgresql+psycopg2")):
    raise RuntimeError("Training PDF editor refused a non-staging database")
if os.environ.get("RFONE_PUBLIC_BASE_URL"):
    raise RuntimeError("Training PDF editor may not use the production public entry")

from training_cloud import app
# The seed is idempotent and creates an UNPUBLISHED Training draft only.
# Initial deployment uses a single Gunicorn worker to avoid a seed race.
import staging_seed_course  # noqa: F401
from training_pdf_db_smoke import run as verify_staging_course
verify_staging_course()

from db import SessionFactory
import auth as _training_auth
from training_pdf_staging_access import install as _install_stage_invite
_install_stage_invite(app, SessionFactory, _training_auth)

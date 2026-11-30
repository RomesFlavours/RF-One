"""Production entry point (gunicorn wsgi:app). Configuration comes from the environment;
no tables are created and no Clover call is made here."""
import os

import bootstrap  # noqa: F401
from rfone_data_store.database import create_configured_engine, create_session_factory
from app import create_app
from pickup import KitchenCallLink

# Kitchen Call (the servers' phones) is optional: without it pickups still show on the pass.
_link_url, _link_token = os.environ.get('KITCHEN_CALL_URL'), os.environ.get('KITCHEN_CALL_LINK_TOKEN')
_link = KitchenCallLink(_link_url, _link_token) if _link_url and _link_token else None

app = create_app(create_session_factory(create_configured_engine(os.environ['RFONE_DATABASE_URL'])),
                 secret=os.environ.get('KITCHEN_BOARD_SECRET'),
                 view_token=os.environ.get('KITCHEN_BOARD_VIEW_TOKEN'),
                 release_token=os.environ.get('KITCHEN_BOARD_RELEASE_TOKEN'),
                 language=os.environ.get('RFONE_UI_LANGUAGE', 'en'),
                 call_link=_link, link_token=_link_token if _link else None)


@app.get('/health')
def health():
    return {'ok': True}

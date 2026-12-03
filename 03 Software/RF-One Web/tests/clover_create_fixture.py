"""Disposable SQLite with WP and MD, for the Clover creation tests and the sandbox check."""
from datetime import datetime, timezone
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[2]
for p in ('RF-One Data Store', 'RF-One Web', 'Training'):
    sys.path.insert(0, str(ROOT / p))
from rfone_data_store import models as m, access_profiles as profiles  # noqa: E402
from rfone_data_store import people_registry as people, student_registry  # noqa: E402,F401
from rfone_data_store import kitchen  # noqa: E402,F401
from rfone_data_store.training import enrollment, workspace as ws  # noqa: E402,F401
from rfone_data_store.database import create_configured_engine, create_session_factory  # noqa: E402


def build(path, *, wp='WP', md='MD', role='Server'):
    engine = create_configured_engine('sqlite:///' + str(path))
    m.Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    ids = {}
    with factory() as db:
        source = m.SourceSystem(code='CLOVER', name='Clover'); db.add(source); db.flush()
        for key, mid in (('WP', wp), ('MD', md)):
            entity = m.LegalEntity(legal_name='LE ' + key, status='ACTIVE'); db.add(entity); db.flush()
            company = profiles.CompanyContext(name=key, kind='COMPANY', legal_entity_id=entity.id, active=True)
            rest = m.Restaurant(name=key, legal_entity_id=entity.id)
            merchant = m.Merchant(name=key, source_system_id=source.id, source_merchant_id=mid)
            db.add_all([company, rest, merchant]); db.flush()
            loc = m.Location(name=key, merchant_id=merchant.id, source_system_id=source.id, source_location_id=mid, timezone='America/New_York')
            db.add(loc); db.flush()
            db.add(m.RestaurantLocation(restaurant_id=rest.id, location_id=loc.id, is_primary=True)); db.flush()
            ids[key] = dict(company=company.id, restaurant=rest.id, location=loc.id)
        area = m.OperationalArea(name='FOH', active=True); r = m.RestaurantRole(name=role, active=True); r2 = m.RestaurantRole(name='Host', active=True)
        db.add_all([area, r, r2]); db.flush()
        admin = m.RFOneAccount(username='admin', display_name='Admin', password_hash='!', status='ACTIVE', is_owner=True, is_admin=True, session_version=1)
        who = m.RFOneAccount(username='test.hire', display_name='Testina Prova', email='testina@example.com', password_hash='!', status='ACTIVE', is_owner=False, is_admin=False, session_version=1)
        db.add_all([admin, who]); db.flush()
        mem = profiles.CompanyMembership(account_id=who.id, company_id=ids['MD']['company']); db.add(mem); db.flush()
        db.add(profiles.RoleProfileAssignment(membership_id=mem.id, role_id=r.id, area_id=area.id))
        db.commit()
        ids.update(admin=admin.id, who=who.id, membership=mem.id, area=area.id, role=r.id, role2=r2.id)
    return engine, factory, ids

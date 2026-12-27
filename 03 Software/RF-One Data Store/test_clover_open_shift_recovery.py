"""Clover open-shift regression: disposable SQLite, simulated read-only Clover."""
from datetime import datetime, time, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import patch
import unittest
from sqlalchemy import select, func
from rfone_data_store import models as m
from rfone_data_store.database import create_configured_engine, create_session_factory
from rfone_data_store.technical.connectors.clover import acquisition
from rfone_data_store.technical.connectors.clover.source_guard import CloverSourceUnavailableError

UTC=timezone.utc
NOW=datetime(2026,12,27,23,tzinfo=UTC)
OLD=NOW-timedelta(days=10)
def ms(d):return int(d.timestamp()*1000)
def withtz(d):return d.replace(tzinfo=UTC) if d.tzinfo is None else d

class Fixture:
    def __init__(self):
        self.engine=create_configured_engine('sqlite:///:memory:')
        # Only the connector tables and their actual FK dependencies: the
        # integrated staging image may contain unrelated optional domains.
        tables=set()
        def include(table):
            if table in tables:return
            tables.add(table)
            for fk in table.foreign_keys:include(fk.column.table)
        for cls in (m.SourceSystem,m.Merchant,m.Location,m.Employee,m.Shift,m.IngestionRun,m.SourceRecord):
            include(cls.__table__)
        m.Base.metadata.create_all(self.engine,tables=list(tables))
        self.db=create_session_factory(self.engine)()
        s=m.SourceSystem(code='CLOVER',name='Clover')
        self.db.add(s);self.db.flush();self.source=s.id
        self.sites={};self.employees={}
        for site in ('WP','MD'):
            mer=m.Merchant(name=site,source_system_id=s.id,source_merchant_id=site)
            self.db.add(mer);self.db.flush()
            loc=m.Location(name=site,merchant_id=mer.id,source_system_id=s.id,source_location_id=site,timezone='America/New_York',operating_day_cutoff_time=time(4),currency='USD')
            self.db.add(loc);self.db.flush();self.sites[site]=loc.id
            e=m.Employee(location_id=loc.id,source_system_id=s.id,source_employee_id='E-'+site,display_name='Employee '+site,active=True)
            self.db.add(e);self.db.flush();self.employees[site]=e.id
        self.db.commit()
    def add(self,site,sid,start=OLD,end=None,override_end=None):
        row=m.Shift(source_system_id=self.source,source_shift_id=sid,location_id=self.sites[site],employee_id=self.employees[site],clock_in=start,clock_out=end,override_out_time=override_end)
        self.db.add(row);self.db.commit();return row.id
    def row(self,sid):return self.db.scalar(select(m.Shift).where(m.Shift.source_shift_id==sid))
    def raw(self,site,sid,start=OLD,end=None,override_end=None):
        r={'id':sid,'employee':{'id':'E-'+site},'inTime':ms(start)}
        if end is not None:r['outTime']=ms(end)
        if override_end is not None:r['overrideOutTime']=ms(override_end)
        return r
    def run(self,site,rows,*,truncated=False,now=NOW):
        run=m.IngestionRun(source_system_id=self.source,location_id=self.sites[site],started_at=now,status='RUNNING')
        self.db.add(run);self.db.flush()
        client=SimpleNamespace(merchant_id=site)
        answer=SimpleNamespace(ok=True,elements=rows,truncated_by_safety_guard=truncated)
        with patch.object(acquisition,'paginate',return_value=answer) as pag:
            n=acquisition._fetch_and_ingest_shifts(client,self.db,period_start=now-timedelta(days=1),period_end=now,source_system_id=self.source,employee_by_source_id={'E-'+site:self.employees[site]},ingestion_run_id=run.id,retrieved_at=now)
            pag.assert_called_once_with(client,'/v3/merchants/'+site+'/shifts')
        self.db.commit();return n
    def close(self):self.db.close();self.engine.dispose()

class RecoveryTest(unittest.TestCase):
    def setUp(self):self.f=Fixture()
    def tearDown(self):self.f.close()
    def test_reconcile_old_open_shifts_and_current_window(self):
        f=self.f; end=OLD+timedelta(hours=8)
        ids={k:f.add('WP',k) for k in ('close','override','open','invalid')}
        f.add('WP','closed',end=end);f.add('WP','already-override',override_end=end)
        md=f.add('MD','other'); rows=[f.raw('WP','close',end=end),f.raw('WP','override',override_end=end),f.raw('WP','open'),f.raw('WP','invalid',end=OLD-timedelta(hours=1)),f.raw('WP','closed',end=end+timedelta(hours=1)),f.raw('WP','already-override',end=end+timedelta(hours=1)),f.raw('WP','other',end=end),f.raw('WP','new',NOW-timedelta(hours=8),NOW-timedelta(hours=1))]
        self.assertEqual(f.run('WP',rows),3)
        self.assertEqual(f.row('close').id,ids['close'])
        self.assertEqual(withtz(f.row('close').clock_out),end)
        self.assertEqual(withtz(f.row('override').override_out_time),end)
        for k in ('open','invalid','other'):self.assertIsNone(f.row(k).clock_out)
        self.assertEqual(withtz(f.row('closed').clock_out),end)
        self.assertIsNone(f.row('already-override').clock_out)
        self.assertEqual(f.row('other').id,md)
        self.assertEqual(f.row('other').location_id,f.sites['MD'])
        self.assertEqual(f.db.scalar(select(func.count()).select_from(m.Shift)),8)
        self.assertEqual(f.db.scalar(select(func.count()).select_from(m.SourceRecord).where(m.SourceRecord.entity_type=='shift')),3)
        self.assertEqual(f.run('WP',rows,now=NOW+timedelta(days=2)),0)
        self.assertEqual(f.run('MD',[f.raw('MD','other',end=end)]),1)
        self.assertEqual(withtz(f.row('other').clock_out),end)
        self.assertEqual(f.row('other').location_id,f.sites['MD'])
    def test_incomplete_page_never_closes(self):
        f=self.f;f.add('WP','open')
        with self.assertRaises(CloverSourceUnavailableError):
            f.run('WP',[f.raw('WP','open',end=OLD+timedelta(hours=8))],truncated=True)
        f.db.rollback();self.assertIsNone(f.row('open').clock_out)

if __name__=='__main__':unittest.main(verbosity=2)

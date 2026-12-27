"""One-time in-AWS import of original ADP workbooks only (no Bank mutations)."""
import os, sqlite3, tempfile, hashlib, json
from pathlib import Path
from sqlalchemy import text
from db import SessionFactory
import adp_archive
import adp_cost
import payroll_reader

def migrate():
    s3=adp_archive.client()
    bucket=os.environ['RFONE_BANK_MIGRATION_BUCKET']
    key=os.environ['RFONE_BANK_MIGRATION_KEY']
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/'state.sqlite3'
        # Ephemeral private AWS task disk; no state or payroll is ever exported.
        s3.download_file(bucket,key,str(path))
        with sqlite3.connect(f'file:{path}?mode=ro',uri=True) as con:
            con.execute('PRAGMA query_only=ON')
            rows=con.execute("SELECT filename,digest,original,created_at FROM bank_enrichment_files WHERE kind='adp' ORDER BY id").fetchall()
            if not rows: raise RuntimeError('No original ADP reports in source; aborting migration')
            with SessionFactory.begin() as db:
                adp_archive.require_archive(db)
                count=0;gross=0;expense=0;expected=set()
                for filename,digest,raw,stamp in rows:
                    if hashlib.sha256(raw).hexdigest()!=digest:raise ValueError('Bank ADP digest mismatch')
                    report=payroll_reader.parse_adp(raw)
                    adp_cost.save(db,report,digest,'Migrated from Bank')
                    adp_archive.attach(db,digest,filename,raw,stamp or '')
                    expected.add(digest);count+=len(report['lines'])
                    gross+=sum(x['total_paid_minor'] for x in report['lines'])
                    expense+=sum(x['total_expenses_minor'] for x in report['lines'])
                actual={r['digest'] for r in adp_archive.records(db) if r['has_original']}
                assert expected<=actual
                print('ADP_IMPORT_VERIFIED',json.dumps(dict(reports=len(expected),lines=count,gross_minor=gross,expense_minor=expense)))
            if os.environ.get('RFONE_ADP_PUBLISH')=='1':
                with SessionFactory.begin() as db:
                    print('ADP_PROJECTION_VERIFIED',adp_archive.publish(db))
if __name__=='__main__':migrate()

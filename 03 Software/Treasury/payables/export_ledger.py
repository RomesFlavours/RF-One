"""Record the committed ledger in order under a dedicated staging lock."""
from sqlalchemy import text
import json,os
from returns import public_state

def export(db,store=None):
    if not (os.getenv('RFONE_STAGING_MODE') and os.getenv('RFONE_TREASURY_ENABLED')=='1'
            and os.getenv('RFONE_STAGING_DB_HOST') and db.get_bind().url.host==os.getenv('RFONE_STAGING_DB_HOST')):
        raise RuntimeError('Expected isolated staging')
    if store is None:
        import boto3
        from botocore.config import Config
        store=boto3.client('s3',region_name='us-east-1',config=Config(connect_timeout=2,read_timeout=5,retries={'max_attempts':1}))
    with db.begin():
        db.execute(text('select pg_advisory_xact_lock(79123012)'))
        state=db.scalar(text("select payload from rf_ap_stage where mode='staging'"))
        if state is None or state.get('tests'):raise ValueError('Only persisted staging records')
        payload=dict(mode='staging',state=public_state(state),revision=state.get('revision',0))
        store.put_object(Bucket='rfone-staging-build-418674484214-us-east-1',Key='treasury-uat/returns/state.json',
            Body=json.dumps(payload).encode(),ServerSideEncryption='AES256',ContentType='application/json')

def boot(factory,logger):
    if os.getenv('RFONE_STAGE_AP_RETURNS')!='1':
        return
    try:
        with factory() as db:
            if not os.getenv('RFONE_STAGING_DB_HOST') or db.get_bind().url.host!=os.getenv("RFONE_STAGING_DB_HOST"):
                return
            with db.begin():
                db.execute(text('select pg_advisory_xact_lock(79123011)'))
                db.execute(text('create table if not exists rf_ap_stage(mode text primary key,payload jsonb not null)'))
                from payables import start
                db.execute(text("insert into rf_ap_stage values('staging',cast(:p as jsonb)) on conflict(mode) do nothing"),dict(p=json.dumps(start())))
            export(db)
    except Exception:
        logger.warning("Staging payment status export unavailable; retry on next Treasury refresh")

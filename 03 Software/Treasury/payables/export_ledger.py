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

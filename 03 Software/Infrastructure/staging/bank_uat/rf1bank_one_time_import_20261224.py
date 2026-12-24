#!/usr/bin/env python3
"""Controlled one-time import of RF Bank dataset into private RF1 World UAT S3.

Uses a source read-only SQLite backup, verifies exact row counts/foreign keys,
refuses to overwrite an existing object and never touches production resources.
This is an IMPORT operation, not a persistent third Bank runtime.

  python rf1bank_one_time_import.py --source <rfbank-demo.sqlite3> --check-only
  python rf1bank_one_time_import.py --source <rfbank-demo.sqlite3> --upload

--upload requires a locally authenticated AWS profile with staging-only PutObject.
"""
import argparse
import hashlib
import json
import sqlite3
import tempfile
from pathlib import Path

BUCKET = 'rfone-staging-build-418674484214-us-east-1'
KEY = 'bank-uat/private/state.sqlite3'
AWS_ACCOUNT = '418674484214'
COUNTS = {
    'financial_transactions': 3299,
    'raw_bank_transactions': 3299,
    'bank_transaction_explanations': 3496,
}
STATES = {'COMPLETE': 42, 'NEEDS_OPERATOR': 209}


def check_con(conn):
    if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
        raise ValueError('Invalid Bank SQLite integrity')
    bad_fk = conn.execute('PRAGMA foreign_key_check').fetchall()
    if bad_fk:
        raise ValueError(f'Broken foreign keys: {len(bad_fk)}')
    found = {}
    for table, expected in COUNTS.items():
        actual = conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
        if actual != expected:
            raise ValueError(f'{table} count differs: {actual}, expected {expected}')
        found[table] = actual
    for state, expected in STATES.items():
        actual = conn.execute('SELECT count(*) FROM bank_transaction_allocations WHERE status=?',(state,)).fetchone()[0]
        if actual != expected:
            raise ValueError(f'{state} count differs: {actual}, expected {expected}')
        found[state] = actual
    return found


def prepare(source: Path, dest: Path) -> dict:
    """Uses SQLite backup API to preserve an online-consistent copy."""
    src_uri = source.resolve().as_uri() + '?mode=ro'
    if not source.is_file():
        raise FileNotFoundError(source)
    with sqlite3.connect(src_uri, uri=True) as a, sqlite3.connect(str(dest)) as b:
        a.backup(b)
    with sqlite3.connect(dest.resolve().as_uri()+'?mode=ro',uri=True) as c:
        counts = check_con(c)
    with dest.open('rb') as handle:
        sha256=hashlib.file_digest(handle,'sha256').hexdigest()
    return {'counts': counts, 'size': dest.stat().st_size, 'sha256':sha256}


def upload(path: Path, data: dict):
    try:
        import boto3
        from botocore.exceptions import ClientError
    except ImportError:
        return upload_with_cli(path, data)
    sess=boto3.Session(region_name='us-east-1')
    account=sess.client('sts').get_caller_identity()['Account']
    if account != AWS_ACCOUNT:
        raise PermissionError(f'Wrong AWS account {account}; staging required')
    s3=sess.client('s3')
    policy=s3.get_public_access_block(Bucket=BUCKET)['PublicAccessBlockConfiguration']
    if not all(policy.get(k) is True for k in ('BlockPublicAcls','IgnorePublicAcls','BlockPublicPolicy','RestrictPublicBuckets')):
        raise PermissionError('Destination not private; refusing upload')
    encryption=s3.get_bucket_encryption(Bucket=BUCKET)
    if not encryption.get('ServerSideEncryptionConfiguration'):
        raise PermissionError('Destination not encrypted')
    try:
        s3.head_object(Bucket=BUCKET, Key=KEY)
    except ClientError as exc:
        status=exc.response.get('ResponseMetadata',{}).get('HTTPStatusCode')
        code=exc.response.get('Error',{}).get('Code')
        if status != 404 and code not in ('NoSuchKey','NotFound','404'):
            raise PermissionError('Cannot certify absence of existing staged DB') from exc
    else:
        raise FileExistsError('Staging Bank object already exists; refusing overwrite')
    with path.open('rb') as stream:
        s3.put_object(Bucket=BUCKET,Key=KEY,Body=stream,IfNoneMatch='*',ServerSideEncryption='AES256',
                      ContentType='application/x-sqlite3',
                      Metadata={'source':'stage-bank-uat','record-count':'3299','sha256':data['sha256']})
    head=s3.head_object(Bucket=BUCKET,Key=KEY)
    if head.get('ContentLength') != data['size'] or head.get('ServerSideEncryption')!='AES256' or head.get('Metadata',{}).get('sha256')!=data['sha256']:
        raise RuntimeError('Stage upload completed but S3 verification failed')
    return {'object':f's3://{BUCKET}/{KEY}','verified_size':head['ContentLength'],'encryption':head.get('ServerSideEncryption')}


def upload_with_cli(path: Path, data: dict):
    """Use already-installed AWS CLI v2 when embedded Python lacks boto3."""
    import subprocess
    import os
    def aws(*args, expect_missing=False):
        p=subprocess.run(['aws',*args,'--region','us-east-1','--output','json'],
                         text=True,capture_output=True,check=False)
        if p.returncode:
            if expect_missing and ('Not Found' in p.stderr or '404' in p.stderr or 'NoSuchKey' in p.stderr):
                return None
            raise RuntimeError('AWS command failed: ' + p.stderr[:400])
        return json.loads(p.stdout)
    if aws('sts','get-caller-identity')['Account'] != AWS_ACCOUNT:
        raise PermissionError('Wrong AWS account; staging required')
    privacy=aws('s3api','get-public-access-block','--bucket',BUCKET)['PublicAccessBlockConfiguration']
    if not all(privacy.get(k) is True for k in ('BlockPublicAcls','IgnorePublicAcls','BlockPublicPolicy','RestrictPublicBuckets')):
        raise PermissionError('Staging bucket not private')
    encryption=aws('s3api','get-bucket-encryption','--bucket',BUCKET)
    if not encryption.get('ServerSideEncryptionConfiguration'):
        raise PermissionError('Staging bucket not encrypted')
    if aws('s3api','head-object','--bucket',BUCKET,'--key',KEY,expect_missing=True) is not None:
        raise FileExistsError('Staging Bank already exists; refusing overwrite')
    aws('s3api','put-object','--bucket',BUCKET,'--key',KEY,'--body',str(path),
        '--server-side-encryption','AES256','--content-type','application/x-sqlite3',
        '--if-none-match','*','--metadata',f"source=stage-bank-uat,record-count=3299,sha256={data['sha256']}")
    head=aws('s3api','head-object','--bucket',BUCKET,'--key',KEY)
    if (head.get('ContentLength')!=data['size'] or head.get('ServerSideEncryption')!='AES256'
        or head.get('Metadata',{}).get('sha256')!=data['sha256']):
        raise RuntimeError('Upload verification failed')
    return {'object':f's3://{BUCKET}/{KEY}','verified_size':head['ContentLength'],
            'encryption':head['ServerSideEncryption'],'method':'AWS CLI'}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,required=True)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--check-only',action='store_true')
    g.add_argument('--upload',action='store_true')
    a=p.parse_args()
    with tempfile.TemporaryDirectory(prefix='rfone-world-bank-import-') as folder:
        target=Path(folder)/'state.sqlite3'
        out=prepare(a.source,target)
        if a.upload:
            out.update(upload(target,out))
            out['status']='STAGE_IMPORT_VERIFIED'
        else:
            out['status']='LOCAL_SNAPSHOT_VALIDATED_ONLY'
        print(json.dumps(out,indent=2))

if __name__=='__main__':
    main()

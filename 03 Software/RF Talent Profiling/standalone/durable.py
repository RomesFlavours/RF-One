"""Private versioned staging archive; native SQLite engine remains unchanged.

A request opens the latest complete SQLite snapshot, uses native transactions,
then conditionally commits the complete snapshot. S3 ETag CAS prevents lost
updates even during rolling deployment. Local backend is for explicit tests/seed only.
"""
import hashlib
import os
import sqlite3
import tempfile
import threading
from pathlib import Path
from contextlib import contextmanager
from rfone_data_store.training.aae09.engine import runtime

MAX_BYTES=64*1024*1024
KEY="rftp26/archive.sqlite3"
SCHEMA_VERSION="rftp26-1"

class ArchiveError(Exception):pass
class ArchiveConflict(ArchiveError):pass

class S3Backend:
    def __init__(self,bucket,account,*,client=None):
        if not bucket or not account:raise ArchiveError("Dedicated staging bucket required")
        if client is None:
            import boto3
            from botocore.config import Config
            client=boto3.client("s3",region_name="us-east-1",config=Config(
                connect_timeout=5,read_timeout=15,retries={"mode":"standard","total_max_attempts":2}))
        self.client=client;self.bucket=bucket;self.account=account
    def load(self):
        try:
            r=self.client.get_object(Bucket=self.bucket,Key=KEY,ExpectedBucketOwner=self.account)
            body=r["Body"]
            try:
                if r["ContentLength"]>MAX_BYTES:raise ArchiveError("Archive capacity")
                data=body.read(MAX_BYTES+1)
            finally:body.close()
            if len(data)!=r["ContentLength"] or len(data)>MAX_BYTES or not r.get("ETag") or not r.get("VersionId") or r["VersionId"]=="null":
                raise ArchiveError("Invalid or unversioned archive")
            return data,r["ETag"]
        except ArchiveError:raise
        except Exception as e:raise ArchiveError("Archive read unavailable") from e
    def save(self,data,etag):
        if not etag or len(data)>MAX_BYTES:raise ArchiveError("Archive capacity or missing revision")
        try:
            r=self.client.put_object(Bucket=self.bucket,Key=KEY,Body=data,IfMatch=etag,
                    ExpectedBucketOwner=self.account,ServerSideEncryption="AES256",ContentType="application/octet-stream")
            if not r.get("ETag") or not r.get("VersionId") or r["VersionId"]=="null":
                raise ArchiveError("Archive write not confirmed as versioned")
        except ArchiveError:raise
        except Exception as e:
            code=getattr(e,"response",{}).get("ResponseMetadata",{}).get("HTTPStatusCode")
            if code in (409,412):raise ArchiveConflict("Archive changed; reload before retrying") from e
            raise ArchiveError("Archive save not confirmed") from e

class LocalBackend:
    """Atomic durable local fixture, single file CAS with process-level lock."""
    def __init__(self,path):self.path=Path(path)
    @contextmanager
    def locked(self):
        import fcntl
        with open(str(self.path)+".lock","a+b") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            try:yield
            finally:fcntl.flock(lock,fcntl.LOCK_UN)
    def load(self):
        try:
            with self.locked():
                data=self.path.read_bytes()
                if len(data)>MAX_BYTES:raise ArchiveError("Archive capacity")
                return data,hashlib.sha256(data).hexdigest()
        except ArchiveError:raise
        except Exception as e:raise ArchiveError("Archive read unavailable") from e
    def save(self,data,etag):
        if len(data)>MAX_BYTES:raise ArchiveError("Archive capacity")
        with self.locked():
            if hashlib.sha256(self.path.read_bytes()).hexdigest()!=etag:raise ArchiveConflict("Archive changed; reload")
            fd,name=tempfile.mkstemp(dir=self.path.parent,prefix=".archive-")
            try:
                with os.fdopen(fd,"wb") as f:f.write(data);f.flush();os.fsync(f.fileno())
                os.replace(name,self.path)
                directory=os.open(self.path.parent,os.O_DIRECTORY)
                try:os.fsync(directory)
                finally:os.close(directory)
            finally:
                if os.path.exists(name):os.unlink(name)

# Tables owned by the standalone staging app, not RF1 Registry or production.
SCHEMA="""
CREATE TABLE archive_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE accounts(
 id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, label TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('owner','reviewer','participant')),
 password_hash TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
 change_required INTEGER NOT NULL CHECK(change_required IN (0,1)),
 created_at REAL NOT NULL, failures INTEGER NOT NULL DEFAULT 0, blocked_until REAL NOT NULL DEFAULT 0);
CREATE TABLE logins(
 token_hash TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id), expires_at REAL NOT NULL);
CREATE TABLE reviewer_grants(
 reviewer_id INTEGER NOT NULL REFERENCES accounts(id), person_id INTEGER NOT NULL REFERENCES accounts(id),
 granted_at REAL NOT NULL, PRIMARY KEY(reviewer_id,person_id));
CREATE TABLE attempts(
 id INTEGER PRIMARY KEY, person_id INTEGER NOT NULL REFERENCES accounts(id),
 session_id TEXT NOT NULL UNIQUE REFERENCES sessions(id), native_token TEXT NOT NULL,
 started_at REAL NOT NULL, completed_at REAL, profile_sha TEXT, start_nonce TEXT NOT NULL, cases_payload TEXT NOT NULL,
 UNIQUE(person_id,start_nonce),
 FOREIGN KEY(profile_sha) REFERENCES profile_snapshots(profile_sha));
CREATE INDEX ix_attempts_person ON attempts(person_id,id);
CREATE TABLE notes(
 id INTEGER PRIMARY KEY, attempt_id INTEGER NOT NULL REFERENCES attempts(id),
 case_id TEXT NOT NULL, field TEXT NOT NULL CHECK(field IN ('initial','revision')),
 note TEXT NOT NULL, recorded_at REAL NOT NULL, request_nonce TEXT NOT NULL, UNIQUE(attempt_id,request_nonce));
CREATE UNIQUE INDEX ix_note_initial ON notes(attempt_id,case_id) WHERE field='initial';
CREATE TABLE access_audit(
 id INTEGER PRIMARY KEY, actor_id INTEGER REFERENCES accounts(id), event TEXT NOT NULL,
 person_id INTEGER REFERENCES accounts(id), attempt_id INTEGER REFERENCES attempts(id), occurred_at REAL NOT NULL);
"""

def seal(store,path):
    # Ensure WAL is checkpointed into a standalone complete SQLite file.
    if store.db.execute("PRAGMA quick_check").fetchone()[0]!="ok":raise ArchiveError("Archive integrity check failed")
    checkpoint=store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if checkpoint[0]!=0:raise ArchiveError("Archive checkpoint busy")
    if store.db.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower()!="delete":raise ArchiveError("Archive journal checkpoint failed")
    store.close()
    data=Path(path).read_bytes()
    if len(data)>MAX_BYTES:raise ArchiveError("Archive capacity; no write confirmed")
    return data

def seed(path,owner_hash,pack):
    """One-time offline creation. Explicitly refuses existing path."""
    import time
    path=Path(path)
    if not owner_hash.startswith("scrypt:"):raise ValueError("Owner scrypt hash required")
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600);os.close(fd)
    store=runtime.Store(path)
    try:
        store.db.executescript(SCHEMA)
        store.db.execute("INSERT INTO archive_meta VALUES ('schema',?)",(SCHEMA_VERSION,))
        store.db.execute("INSERT INTO accounts(username,label,role,password_hash,change_required,created_at) VALUES (?,?,?,?,?,?)",
                         ("owner","Owner","owner",owner_hash,0,time.time()))
        store.register(pack)
        seal(store,path)
    finally:
        try:store.close()
        except sqlite3.ProgrammingError:pass

class Snapshot:
    def __init__(self,backend):
        self.backend=backend;self.store=None;self.closed=False
        self.directory=tempfile.TemporaryDirectory(prefix="rf26-")
        self.path=Path(self.directory.name)/"archive.sqlite3"
        try:
            data,self.etag=backend.load()
            if not data.startswith(b"SQLite format 3\0") or len(data)>MAX_BYTES:raise ArchiveError("Archive format invalid")
            self.path.write_bytes(data)
            os.chmod(self.path,0o600)
            self.store=runtime.Store(self.path)
            row=self.store.db.execute("SELECT value FROM archive_meta WHERE key='schema'").fetchone()
            if not row or row[0]!=SCHEMA_VERSION:raise ArchiveError("Archive schema mismatch")
            if self.store.db.execute("PRAGMA quick_check").fetchone()[0]!="ok":raise ArchiveError("Archive integrity check failed")
            if self.store.db.execute("SELECT count(*) FROM accounts WHERE role='owner' AND enabled=1").fetchone()[0]!=1:
                raise ArchiveError("Archive owner unavailable")
        except Exception as e:
            self.close()
            if isinstance(e,ArchiveError):raise
            raise ArchiveError("Archive could not be opened") from e
    @property
    def db(self):return self.store.db
    def commit(self):
        if self.closed:raise ArchiveError("Archive already closed")
        data=seal(self.store,self.path)
        self.store=None
        self.backend.save(data,self.etag)
        self.closed=True
    def close(self):
        if self.store is not None:
            try:self.store.close()
            except sqlite3.ProgrammingError:pass
            self.store=None
        self.directory.cleanup();self.closed=True

class Archive:
    def __init__(self,backend):self.backend=backend;self.lock=threading.RLock()
    def open(self):return Snapshot(self.backend)

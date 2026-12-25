"""Optional email acquisition for invoices@romesflavours.com (Aruba IMAP).

Runs ONLY when a dedicated staging mailbox credential secret is configured.
No mailbox password in Git/AWS env. Creates the SAME ordered S3 manifest
consumed by Purchasing's OpenAI reader as scanner/tablet uploads.
No incoming email is regarded as a verified invoice or Bank decision.
"""
from __future__ import annotations

import hashlib
import os
import imaplib
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser

import boto3

log=logging.getLogger("purchasing.invoice.email")
BUCKET_ENV="PURCHASING_STAGE_BUCKET"
SECRET_ENV="PURCHASING_IMAP_SECRET"
INBOX_PREFIX="purchasing-inbox/private/"
EXT={".pdf",".jpg",".jpeg",".png",".webp",".tif",".tiff"}


def _digest_fileparts(parts):
    h=hashlib.sha256()
    for _,body in parts:
        h.update(len(body).to_bytes(8,"big"))
        h.update(body)
    return h.hexdigest()


def extract_attachments(raw:bytes):
    msg=BytesParser(policy=policy.default).parsebytes(raw)
    files=[]
    for part in msg.walk():
        name=part.get_filename()
        if not name:continue
        name=name.rsplit("/",1)[-1].rsplit("\\",1)[-1]
        ext=os.path.splitext(name.lower())[1]
        if ext not in EXT:continue
        body=part.get_payload(decode=True) or b""
        if 0<len(body)<=12*1024*1024:
            files.append((name,body))
        if len(files)>12:break
    return files[:12],msg


def poll(*, s3_client=None, secrets_client=None, imap_factory=None):
    if os.environ.get("PURCHASING_STAGE_BUCKET","").startswith("rfone-staging-") is False:
        raise RuntimeError("Email ingestion must use isolated staging storage.")
    secret_id=os.environ.get(SECRET_ENV)
    if not secret_id:
        return {"status":"NOT_CONFIGURED","ingested":0}
    sm=secrets_client or boto3.client("secretsmanager",region_name="us-east-1")
    raw=sm.get_secret_value(SecretId=secret_id).get("SecretString","")
    settings=json.loads(raw)
    host=settings.get("host");username=settings.get("username");password=settings.get("password")
    if not host or not username or not password:
        raise RuntimeError("Mail credential secret is incomplete.")
    if not (username.lower()=="invoices@romesflavours.com"):
        raise RuntimeError("Refusing unexpected mailbox account.")
    conn=(imap_factory or imaplib.IMAP4_SSL)(host,int(settings.get("port",993)))
    total=0
    bucket=os.environ[BUCKET_ENV]
    s3=s3_client or boto3.client("s3",region_name="us-east-1")
    try:
        conn.login(username,password)
        typ,_=conn.select("INBOX",readonly=False)
        if typ!="OK":raise RuntimeError("Could not open invoices mailbox.")
        typ,data=conn.uid("SEARCH",None,"UNSEEN")
        if typ!="OK":raise RuntimeError("IMAP message search failed.")
        uids=(data[0] or b"").split()[:35]
        for uid in uids:
            typ,parts=conn.uid("FETCH",uid,"(RFC822)")
            if typ!="OK" or not parts:continue
            content=next((part[1] for part in parts if isinstance(part,tuple) and len(part)>1),None)
            if not content:continue
            attachments,msg=extract_attachments(content)
            if not attachments:
                continue  # Never mark unrelated messages read.
            message_id=str(msg.get("Message-ID") or "")[:256]
            stable=hashlib.sha256(username.encode()+b"|" + uid +b"|" + message_id.encode()).hexdigest()
            invoice_id=str(uuid.uuid5(uuid.NAMESPACE_DNS,stable))
            path=f"{INBOX_PREFIX}{invoice_id}"
            manifest_key=path+"/manifest.json"
            try:
                s3.head_object(Bucket=bucket,Key=manifest_key)
                conn.uid("STORE",uid,"+FLAGS","(\\Seen)")
                continue
            except Exception as ex:
                if getattr(ex,"response",{}).get("Error",{}).get("Code") not in ("404","NoSuchKey","NotFound"):
                    raise
            entries=[]
            for index,(name,body) in enumerate(attachments,1):
                ext=os.path.splitext(name.lower())[1]
                key=f"{path}/originals/{index:02d}{ext}"
                s3.put_object(Bucket=bucket,Key=key,Body=body,ServerSideEncryption="AES256")
                entries.append({"key":key,"name":name,"sha256":hashlib.sha256(body).hexdigest()})
            s3.put_object(Bucket=bucket,Key=manifest_key,
                Body=json.dumps({"id":invoice_id,"channel":"EMAIL",
                    "created_at":datetime.now(timezone.utc).isoformat(),
                    "source_digest":_digest_fileparts(attachments),
                    "files":entries,"email_message_id_sha256":hashlib.sha256(message_id.encode()).hexdigest()
                }).encode(),ContentType="application/json",ServerSideEncryption="AES256")
            conn.uid("STORE",uid,"+FLAGS","(\\Seen)")
            total+=1
    finally:
        try:conn.logout()
        except Exception:pass
    log.info("PURCHASING_EMAIL_ACQUIRED count=%d",total)
    return {"status":"OK","ingested":total}


def handler(event,context):
    return poll()

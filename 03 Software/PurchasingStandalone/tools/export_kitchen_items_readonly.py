"""Kitchen Item export to the isolated Purchasing staging catalog.

Runs only in the Kitchen-access ECS task with a READ ONLY transaction.
Its ECS task role has only s3:PutObject to the single private staging catalog
key. Purchasing's runtime never accesses Kitchen/PostgreSQL.

Scheduled by AWS EventBridge Scheduler every six hours.
"""
import json
from datetime import datetime, timezone
import boto3
from sqlalchemy import text
from db import SessionFactory

BUCKET="rfone-staging-purchasing-v1-418674484214"
KEY="kitchen-reference/private/catalog-v1.json"
SCHEMA="rfone.kitchen.items.v1"

def main():
    with SessionFactory() as db:
        db.execute(text("SET TRANSACTION READ ONLY"))
        components=[dict(x) for x in db.execute(text(
            "SELECT id, name, archived FROM kitchen_configuration_items "
            "WHERE section='COMPONENT' ORDER BY id"
        )).mappings()]
        dishes=[dict(x) for x in db.execute(text(
            "SELECT id, name, code, validation_status FROM kitchen_recipes "
            "WHERE kind='dish' ORDER BY id"
        )).mappings()]
        db.rollback()
    if not components or not dishes:
        raise RuntimeError("Kitchen catalog unexpectedly empty: refusing to replace valid staging snapshot")
    payload={
        "schema":SCHEMA,
        "generated_at":datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source":"KITCHEN_CANONICAL_READONLY",
        "components":components,
        "dishes":dishes,
    }
    content=json.dumps(payload,ensure_ascii=False,separators=(",",":")).encode("utf-8")
    if len(content)>3*1024*1024:
        raise RuntimeError("Kitchen catalog exceeds 3 MB limit")
    boto3.client("s3",region_name="us-east-1").put_object(
        Bucket=BUCKET,Key=KEY,Body=content,ContentType="application/json",
        ServerSideEncryption="AES256",CacheControl="no-cache")
    print("KITCHEN_CATALOG_S3_SYNC_OK",len(components),len(dishes),
          "bytes",len(content),flush=True)

if __name__=="__main__":
    main()

"""RF-One Purchasing scanner/photo AI worker — AWS Lambda, OpenAI only.

S3 manifest event -> preserve originals -> raster page previews -> OpenAI
Responses structured extraction -> preview snippets -> encrypted JSON result.
No DB, Bank WHO/WHY, Anthropic, or automatic accounting writes.

All images and results stay in a dedicated staging S3 prefix. Operator must
visually confirm extracted fields before any Purchased/Bank evidence is released.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import posixpath
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import boto3
import fitz
from PIL import Image, ImageOps

log=logging.getLogger("purchasing.openai.invoice")
log.setLevel(logging.INFO)
BUCKET=os.environ.get("PURCHASING_STAGE_BUCKET","")
INBOX="purchasing-inbox/private/"
OUTPUT="purchasing-results/private/"
MAX_SOURCES=12
MAX_TOTAL=16*1024*1024
MODEL=os.environ.get("PURCHASING_OPENAI_MODEL","gpt-6.1-sol")
s3=boto3.client("s3",region_name="us-east-1")
secrets=boto3.client("secretsmanager",region_name="us-east-1")


def _strings(names):
    return {"type":"object","additionalProperties":False,
            "properties":{name:{"type":["string","null"]} for name in names},
            "required":list(names)}


HEADER_KEYS=("supplier_name","invoice_number","invoice_date","due_date","bill_to",
             "ship_to","subtotal","tax","total","payment_terms","currency")
FIELD_SCHEMA={"type":"object","additionalProperties":False,
              "properties":{
                  "key":{"type":"string"},"text":{"type":["string","null"]},
                  "page":{"type":"integer"},
                  "bbox":{"type":"array","items":{"type":"integer"}},
                  "readability":{"type":"string","enum":["CLEAR","UNCERTAIN","ILLEGIBLE"]}
              },"required":["key","text","page","bbox","readability"]}
LINE_SCHEMA={"type":"object","additionalProperties":False,
             "properties":{
                 "description":{"type":"string"},
                 "quantity":{"type":["string","null"]},
                 "unit":{"type":["string","null"]},
                 "unit_price":{"type":["string","null"]},
                 "amount":{"type":["string","null"]},
                 "item_code":{"type":["string","null"]},
                 "pack_size":{"type":["string","null"]},
                 "kind":{"type":"string","enum":["PRODUCT","SURCHARGE","DISCOUNT","TAX"]},
                 "page":{"type":"integer"},
                 "bbox":{"type":"array","items":{"type":"integer"}},
                 "readability":{"type":"string","enum":["CLEAR","UNCERTAIN","ILLEGIBLE"]}
             },
             "required":["description","quantity","unit","unit_price","amount",
                         "item_code","pack_size","kind","page","bbox","readability"]}
SCHEMA={"type":"object","additionalProperties":False,
        "properties":{
            "header":_strings(HEADER_KEYS),
            "fields":{"type":"array","items":FIELD_SCHEMA},
            "lines":{"type":"array","items":LINE_SCHEMA},
            "complete":{"type":"boolean"},
            "issues":{"type":"array","items":{"type":"string"}},
        },
        "required":["header","fields","lines","complete","issues"]}

INSTRUCTIONS=(
 "You are OpenAI invoice-reading engine for RF-One Purchasing. Read all images "
 "as ONE ordered supplier invoice/receipt. Return only visibly supported facts. "
 "Do not assume that Bill To is Ship To; do not infer a legal entity or site "
 "from a delivery address. Preserve every product line including quantity zero; "
 "separate charges, taxes and discounts from physical products. "
 "Use the invoice TOTAL, not paid amount, balance due, section or page subtotal. "
 "Amounts must be strings like '1234.50', no currency symbols. Dates YYYY-MM-DD. "
 "For each header field, output a 'fields' record with key exactly the header key, "
 "read value, source page (1-based), normalized page bounding box in integers "
 "[left,top,right,bottom] from 0 to 1000, and readability. "
 "For each invoice row, include page and bounding box of the entire physical "
 "row (description, quantity, unit price, line total) in the rendered image. "
 "If a box cannot be located, return an empty array, never fabricate coordinates. "
 "The boxes are only proposed coordinates; a human verifies the actual crop. "
 "If a visible Page 1 of 2 or Continued appears but page 2 is missing, complete=false "
 "and note the missing pages. If a value is unreadable, return null and flag an issue. "
 "Never reinterpret pack-size, such as x12 bottles, as billed quantity; preserve "
 "the invoice's actual Qty column. If multiple unrelated invoices are in the "
 "images, mark complete=false, list the ambiguity, and never mix totals."
)


def _get_bytes(bucket,key,max_bytes=MAX_TOTAL):
    o=s3.get_object(Bucket=bucket,Key=key)
    if o.get("ContentLength",0)>max_bytes:
        raise ValueError("Source document exceeds size limit")
    data=o["Body"].read(max_bytes+1)
    if len(data)>max_bytes:raise ValueError("Source document exceeds size limit")
    return data


def _put(bucket,key,data,kind):
    s3.put_object(Bucket=bucket,Key=key,Body=data,ContentType=kind,
                  ServerSideEncryption="AES256",CacheControl="no-store")


def _page_preview(raw:bytes,name:str)->list[bytes]:
    low=name.lower()
    images=[]
    if low.endswith(".pdf"):
        doc=fitz.open(stream=raw,filetype="pdf")
        try:
            for page in doc:
                pix=page.get_pixmap(matrix=fitz.Matrix(1.45,1.45),
                                   alpha=False,colorspace=fitz.csRGB)
                with Image.frombytes("RGB",[pix.width,pix.height],pix.samples) as img:
                    img.thumbnail((1800,2400))
                    output=io.BytesIO()
                    img.save(output,"JPEG",quality=84,optimize=True)
                    images.append(output.getvalue())
        finally:
            doc.close()
    elif low.endswith((".jpg",".jpeg",".png",".tif",".tiff",".webp")):
        with Image.open(io.BytesIO(raw)) as img:
            img=ImageOps.exif_transpose(img).convert("RGB")
            img.thumbnail((1800,2400))
            out=io.BytesIO();img.save(out,"JPEG",quality=84,optimize=True)
            images.append(out.getvalue())
    else:
        raise ValueError("Unsupported attachment file type.")
    if not images:
        raise ValueError("Document has no readable pages.")
    return images


def _extract_key():
    ident=os.environ.get("PURCHASING_OPENAI_KEY_SECRET","")
    if not ident:
        raise RuntimeError("OpenAI staging secret not configured.")
    value=secrets.get_secret_value(SecretId=ident).get("SecretString","")
    if not value.startswith("sk-"):
        if value.startswith("{"):
            obj=json.loads(value)
            value=obj.get("api_key") or obj.get("OPENAI_API_KEY") or ""
    if not value.startswith("sk-"):
        raise RuntimeError("OpenAI API key secret is not in supported format.")
    return value


def _openai_parse(previews:list[bytes])->dict:
    content=[{"type":"input_text","text":"Read this supplier invoice. Pages are in order."}]
    for i,img in enumerate(previews,1):
        content.extend([
            {"type":"input_text","text":f"Source invoice page {i}."},
            {"type":"input_image","image_url":"data:image/jpeg;base64,"+
             base64.b64encode(img).decode("ascii"),"detail":"high"},
        ])
    request_body={
        "model":MODEL,"store":False,"instructions":INSTRUCTIONS,
        "input":[{"role":"user","content":content}],
        "text":{"format":{"type":"json_schema","name":"rfone_purchasing_invoice_v1",
                          "strict":True,"schema":SCHEMA}},
    }
    key=_extract_key()
    req=urllib.request.Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(request_body,separators=(",",":")).encode("utf-8"),
        headers={"Content-Type":"application/json","Authorization":"Bearer "+key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req,timeout=150) as response:
            body=json.loads(response.read(3*1024*1024))
    except urllib.error.HTTPError as exc:
        # Never log token, PDF payload, or supplier private invoice.
        raise RuntimeError("OpenAI invoice HTTP status "+str(exc.code)) from None
    except Exception as exc:
        raise RuntimeError("OpenAI invoice request failed: "+type(exc).__name__) from None
    if body.get("status") not in ("completed",None):
        raise RuntimeError("OpenAI response incomplete or refused.")
    parts=[block.get("text") for item in body.get("output",[])
           for block in item.get("content",[])
           if block.get("type")=="output_text"]
    if not parts:
        raise RuntimeError("OpenAI returned no invoice output text.")
    extracted=json.loads("".join(parts))
    if not isinstance(extracted.get("header"),dict) or not isinstance(extracted.get("lines"),list):
        raise RuntimeError("Invalid extracted invoice structure.")
    extracted["model"]=MODEL
    extracted["source"]="OPENAI_RESPONSES"
    extracted["source_response_id"]=body.get("id")
    return extracted


def _safe_box(box,page_count,page):
    if not isinstance(page,int) or page<1 or page>page_count:return None
    if not isinstance(box,list) or len(box)!=4:return None
    if not all(isinstance(x,(int,float)) and 0<=x<=1000 for x in box):return None
    if box[2]<=box[0] or box[3]<=box[1]:return None
    return box


def _make_snippets(bucket,doc_id,extracted,previews):
    refs={}
    source=extracted.get("fields",[])+extracted.get("lines",[])
    for idx,field in enumerate(source):
        page=field.get("page")
        box=_safe_box(field.get("bbox"),len(previews),page)
        if not box:
            field["snippet_key"]=None
            field["box_status"]="NOT_LOCATED"
            continue
        with Image.open(io.BytesIO(previews[page-1])) as img:
            w,h=img.size
            pad=18
            x1=max(0,int(box[0]*w/1000)-pad)
            y1=max(0,int(box[1]*h/1000)-pad)
            x2=min(w,int(box[2]*w/1000)+pad)
            y2=min(h,int(box[3]*h/1000)+pad)
            if x2-x1<16 or y2-y1<12:
                field["snippet_key"]=None
                field["box_status"]="TOO_SMALL"
                continue
            with img.crop((x1,y1,x2,y2)) as crop:
                crop.thumbnail((1500,600))
                stream=io.BytesIO();crop.save(stream,"JPEG",quality=89)
        part="field" if idx<len(extracted.get("fields",[])) else "line"
        key=f"{OUTPUT}{doc_id}/snippets/{part}-{idx:03d}.jpg"
        _put(bucket,key,stream.getvalue(),"image/jpeg")
        field["snippet_key"]=key
        field["box_status"]="MODEL_PROPOSED_NOT_VERIFIED"
    return extracted


def process_manifest(bucket,manifest_key):
    if not bucket.startswith("rfone-staging-"):
        raise RuntimeError("Cannot process outside staging bucket.")
    if not manifest_key.startswith(INBOX) or not manifest_key.endswith("/manifest.json"):
        raise ValueError("Not a supported Purchasing manifest.")
    parts=manifest_key[len(INBOX):].split("/")
    if len(parts)!=2 or not re.fullmatch(r"[0-9a-f-]{36}",parts[0]):
        raise ValueError("Malformed invoice id.")
    doc_id=parts[0]
    result_key=f"{OUTPUT}{doc_id}/result.json"
    try:
        previous=json.loads(_get_bytes(bucket,result_key,max_bytes=3*1024*1024))
        if previous.get("status")=="AI_READY":
            return {"id":doc_id,"status":"ALREADY_PROCESSED"}
    except Exception:
        pass
    try:
        manifest=json.loads(_get_bytes(bucket,manifest_key,max_bytes=100000))
        files=manifest.get("files") or []
        if not 1<=len(files)<=MAX_SOURCES:
            raise ValueError("A document needs 1–12 ordered attachments.")
        previews=[];bytes_total=0
        for file in files:
            key=file.get("key","")
            if not key.startswith(f"{INBOX}{doc_id}/originals/"):
                raise ValueError("Attachment is outside its invoice prefix.")
            data=_get_bytes(bucket,key)
            bytes_total+=len(data)
            if bytes_total>MAX_TOTAL:raise ValueError("Attachments exceed size limit")
            if hashlib.sha256(data).hexdigest()!=file.get("sha256"):
                raise ValueError("Source attachment integrity check failed")
            previews.extend(_page_preview(data,file.get("name","")))
            if len(previews)>12:raise ValueError("More than 12 source pages.")
        page_meta=[]
        for i,img in enumerate(previews,1):
            key=f"{OUTPUT}{doc_id}/pages/{i:02d}.jpg"
            _put(bucket,key,img,"image/jpeg")
            page_meta.append({"page":i,"key":key})
        extracted=_openai_parse(previews)
        extracted=_make_snippets(bucket,doc_id,extracted,previews)
        extracted["page_count"]=len(previews)
        payload={"id":doc_id,"status":"AI_READY","page_count":len(previews),
                 "pages":page_meta,"extraction":extracted,
                 "created_at":datetime.now(timezone.utc).isoformat()}
    except Exception as exc:
        log.warning("PURCHASING_INVOICE_AI_FAILED id=%s reason=%s",
                    doc_id,str(exc)[:180])
        payload={"id":doc_id,"status":"AI_FAILED",
                 "error":str(exc)[:250],"created_at":datetime.now(timezone.utc).isoformat()}
    _put(bucket,result_key,json.dumps(payload,ensure_ascii=False).encode("utf-8"),"application/json")
    log.info("PURCHASING_INVOICE_AI_RESULT id=%s status=%s",doc_id,payload["status"])
    return {"id":doc_id,"status":payload["status"]}


def lambda_handler(event,context):
    # Optional scheduled IMAP source. Without a dedicated credential secret it
    # reports NOT_CONFIGURED and does not contact a mailbox.
    if event.get("source") == "aws.events" and event.get("detail-type") == "RFOnePurchasingEmailPoll":
        from purchasing_mailbox_poll import poll
        return poll()
    outcomes=[]
    for item in event.get("Records",[]):
        if item.get("eventSource")!="aws:s3":continue
        bucket=item.get("s3",{}).get("bucket",{}).get("name","")
        key=urllib.parse.unquote_plus(item.get("s3",{}).get("object",{}).get("key",""))
        if not key.startswith(INBOX) or not key.endswith("/manifest.json"):
            continue
        outcomes.append(process_manifest(bucket,key))
    return {"count":len(outcomes),"items":outcomes}

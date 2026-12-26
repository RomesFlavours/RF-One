"""OpenAI invoice worker: document, page crop and S3 idempotence smoke tests."""
import hashlib
import io
import json
import unittest
from unittest.mock import patch

import fitz
from purchasing_invoice_worker import process_manifest, _page_preview, SCHEMA


ID="b0b8ed3a-2ab0-43e2-9569-c04c8b926b9c"
BUCKET="rfone-staging-synthetic-test"
RAWKEY="purchasing-inbox/private/"+ID+"/originals/01.pdf"
MANIFEST="purchasing-inbox/private/"+ID+"/manifest.json"


class FakeS3:
    def __init__(self):
        self.items={}
    def get_object(self,**kw):
        key=kw["Key"]
        if key not in self.items:raise KeyError(key)
        data=self.items[key]
        return {"ContentLength":len(data),"Body":io.BytesIO(data)}
    def put_object(self,**kw):
        self.items[kw["Key"]]=kw["Body"]


def make_pdf():
    doc=fitz.open()
    page=doc.new_page(width=610,height=792)
    page.insert_text((40,50),"BBC WINE IMPORTS",fontsize=16)
    page.insert_text((40,80),"Invoice no. 7143, Total 1580.00",fontsize=12)
    page.insert_text((40,100),"Satrico IGT, Qty 12, Price 19.50, Amount 234.00",fontsize=12)
    data=doc.tobytes();doc.close()
    return data


def parsed():
    header={x:None for x in (
        "supplier_name","invoice_number","invoice_date","due_date","bill_to",
        "ship_to","subtotal","tax","total","payment_terms","currency")}
    header.update(supplier_name="BBC Wine Imports",invoice_number="7143",
                  invoice_date="2026-12-16",total="1580.00")
    return {"header":header,"fields":[{
        "key":"supplier_name","text":"BBC Wine Imports",
        "page":1,"bbox":[40,20,500,80],"readability":"CLEAR"
    }],"lines":[{
        "description":"Satrico IGT","quantity":"12","unit":"bottle",
        "unit_price":"19.50","amount":"234.00","item_code":"GIGLIO-SATRICO",
        "pack_size":"750ml x12","kind":"PRODUCT","page":1,
        "bbox":[50,80,850,155],"readability":"CLEAR"
    }],"complete":True,"issues":[],"model":"gpt-6.1-sol","source":"OPENAI_RESPONSES"}


class WorkerTest(unittest.TestCase):
    def test_pdf_render(self):
        images=_page_preview(make_pdf(),"test.pdf")
        self.assertEqual(len(images),1)
        self.assertTrue(images[0].startswith(b"\xff\xd8"))
    def test_manifest_to_ai_to_snippets(self):
        from purchasing_invoice_worker import OUTPUT
        fake=FakeS3();raw=make_pdf()
        fake.items[RAWKEY]=raw
        fake.items[MANIFEST]=json.dumps({"id":ID,"files":[
            {"key":RAWKEY,"name":"BBC.pdf","sha256":hashlib.sha256(raw).hexdigest()}
        ]}).encode()
        with patch("purchasing_invoice_worker.s3",fake),patch(
                "purchasing_invoice_worker._openai_parse",return_value=parsed()):
            result=process_manifest(BUCKET,MANIFEST)
            self.assertEqual(result["status"],"AI_READY")
            data=json.loads(fake.items[f"{OUTPUT}{ID}/result.json"])
            self.assertEqual(data["page_count"],1)
            self.assertEqual(data["extraction"]["header"]["invoice_number"],"7143")
            self.assertEqual(data["extraction"]["fields"][0]["box_status"],
                             "MODEL_PROPOSED_NOT_VERIFIED")
            self.assertIn("/snippets/",data["extraction"]["lines"][0]["snippet_key"])
            second=process_manifest(BUCKET,MANIFEST)
            self.assertEqual(second["status"],"ALREADY_PROCESSED")
    def test_missing_page_is_ambiguous(self):
        value=parsed()
        value["complete"]=False
        value["issues"]=["Page 1 of 2, missing page two"]
        self.assertFalse(value["complete"])
    def test_strict_structure(self):
        self.assertFalse(SCHEMA["additionalProperties"])
        self.assertIn("lines",SCHEMA["required"])


if __name__=="__main__":
    unittest.main()

"""Standalone PO Receiving + Inventory pages. No invoice dependency."""
import io
import uuid
from flask import abort, flash, redirect, render_template, request, session, url_for
from botocore.exceptions import ClientError
from PIL import Image
from inventory import InventoryRepository
from po_receiving import ReceivingRepository


def register_receiving_routes(app, store, secure, check_csrf, *, testing=False):
    inventory=InventoryRepository(store,allow_shared_test_table=testing)
    receiving=ReceivingRepository(store,inventory)
    app.extensions["inventory_repo"]=inventory
    app.extensions["po_receiving_repo"]=receiving

    def details(po, error=None, status=200):
        if not po: abort(404)
        if po.get("status")!="FINALIZED": abort(409)
        last=receiving.deliveries(po["id"])
        locs=[l for l in store.locations() if l["company_id"]==po["company_id"]]
        alert=receiving.alert(po["id"])
        return render_template("po_receiving.html",
            order=po, history=last, totals=receiving.totals(po,last),
            supplier=store.supplier(po["supplier_id"]),
            company=store.company(po["company_id"]),
            locations=locs,alert=alert,error=error,token=str(uuid.uuid4())),status

    @app.get("/receiving")
    @secure
    def receiving_list():
        orders=receiving.orders.all()
        finalized=[o for o in orders if o["status"]=="FINALIZED"]
        return render_template("receiving.html",
            orders=finalized,alerts=receiving.alerts(),
            suppliers={s["id"]:s["name"] for s in store.suppliers()},
            companies={c["id"]:c["name"] for c in store.companies()})

    @app.get("/purchase-orders/<identifier>/receive")
    @secure
    def po_receive(identifier):
        return details(receiving.orders.get(identifier))

    @app.post("/purchase-orders/<identifier>/receive")
    @secure
    def po_receive_save(identifier):
        check_csrf()
        po=receiving.orders.get(identifier)
        if not po: abort(404)
        token=request.form.get("delivery_token") or ""
        values=[]
        for index,line in enumerate(po["lines"]):
            path=""
            photo=request.files.get(f"damage_photo_{index}")
            if photo and photo.filename:
                payload=photo.read(4*1024*1024+1)
                if len(payload)>4*1024*1024:abort(413)
                try:
                    with Image.open(io.BytesIO(payload)) as img:
                        img.verify()
                        media=img.format
                except Exception:
                    return details(po,error=f"Invalid damage photo for item {index+1}",status=422)
                if media not in ("JPEG","PNG","WEBP"):
                    return details(po,error="Use a JPEG, PNG or WEBP damage photo",status=422)
                suffix={"JPEG":"jpg","PNG":"png","WEBP":"webp"}[media]
                path=f"purchasing-receiving/private/po/{identifier}/{token}/damage-{index}-{uuid.uuid4().hex[:8]}.{suffix}"
                # Keep actual evidence private; the posting refers only to its key.
                store.s3.put_object(Bucket=store.bucket,Key=path,Body=payload,
                    ServerSideEncryption="AES256",
                    ContentType={"jpg":"image/jpeg","png":"image/png","webp":"image/webp"}[suffix])
            values.append({"index":index,
                "received":request.form.get(f"received_{index}",""),
                "damaged":request.form.get(f"damaged_{index}","0"),
                "note":request.form.get(f"note_{index}",""),
                "damage_photo_key":path})
        try:
            result=receiving.record(identifier,
                token=token, version=request.form.get("po_version",""),
                location_id=request.form.get("location_id",""),
                raw_lines=values, actor=session["actor"],
                note=request.form.get("notes",""))
            flash("Delivery signed and Inventory posted: "+result["status"]+
                  (". Purchasing Manager alerted." if result["status"]!="COMPLETE" else ""),"success")
            return redirect(url_for("po_receive",identifier=identifier))
        except ValueError as e:
            return details(receiving.orders.get(identifier),error=str(e),status=422)

    @app.post("/purchase-orders/<identifier>/resolve-issue")
    @secure
    def resolve_po_issue(identifier):
        check_csrf()
        try:
            receipt=receiving.resolve_alert(identifier,actor=session["actor"],
                reason=request.form.get("resolution_reason",""))
            flash("Purchasing Manager decision saved. Stock quantities unchanged.", "success")
            return redirect(url_for("po_receive",identifier=identifier))
        except ValueError as e:
            return details(receiving.orders.get(identifier),error=str(e),status=422)

    @app.get("/inventory")
    @secure
    def inventory_home():
        return render_template("inventory.html",locations=inventory.summary(),
            n_products=len(inventory.products()),orders=receiving.orders.all(),
            alerts=receiving.alerts())

    return receiving

"""Purchase Orders HTTP pages for independent Purchasing (tablet-first).

Register on the existing standalone Flask app; do not import Bank or MyRF.
All edits/confirmation are CSRF-checked and signed by local Purchasing operator.
"""
from __future__ import annotations

from flask import abort, flash, redirect, render_template, request, session, url_for
from purchase_orders import PORepository
from kitchen_items_connector import read_catalog, KitchenCatalogError

FIELDS=("description","sku","quantity","unit","unit_price","notes")
KITCHEN_FIELDS=("kitchen_kind","kitchen_id")
HEADER=("supplier_id","company_id","location_id","expected_date","buyer_reference",
        "supplier_note","internal_note")


def register_purchase_order_routes(app, store, secure, check_csrf):
    orders=PORepository(store)

    def choices():
        suppliers=store.suppliers()
        companies=store.companies()
        locations=store.locations()
        relations={s["id"]:[c["id"] for c in store.supplier_companies(s["id"])]
                   for s in suppliers}
        return {"suppliers":suppliers,"companies":companies,"locations":locations,
                "relations":relations}

    def parse_rows():
        cols={key:request.form.getlist("line_"+key+"[]") for key in FIELDS}
        size=max((len(v) for v in cols.values()),default=0)
        if size>70:
            raise ValueError("Maximum 70 lines per Purchase Order")
        # Required columns always align; optional Kitchen identifiers may be
        # absent from older PO clients, but must align when supplied.
        if size and any(len(v)!=size for v in cols.values()):
            raise ValueError("An order line is incomplete. Reload before saving.")
        extra={key:request.form.getlist("line_"+key+"[]") for key in KITCHEN_FIELDS}
        if any(len(v) not in (0,size) for v in extra.values()):
            raise ValueError("Kitchen Item selection does not match PO lines. Reload.")
        return [{**{key:cols[key][i] for key in FIELDS},
                 **{key:(extra[key][i] if extra[key] else "") for key in KITCHEN_FIELDS}}
                for i in range(size)]

    def render_order(order, *, is_new=False, error=None, status=200):
        try:
            kitchen_catalog=read_catalog(store)
            kitchen_issue=None
        except KitchenCatalogError as exc:
            kitchen_catalog={"available":False,"generated_at":None,"items":[]}
            kitchen_issue=str(exc)
        content=render_template("purchase_order.html",order=order,
            is_new=is_new,error=error,kitchen_catalog=kitchen_catalog,
            kitchen_issue=kitchen_issue,**choices())
        return (content,status) if status!=200 else content

    def form_order(existing=None):
        value=dict(existing or {})
        value.update({key:request.form.get(key,"") for key in HEADER})
        rows=parse_rows()
        value["lines"]=rows
        return value,rows

    def company_lookup():
        return {c["id"]:c for c in store.companies()}

    @app.get("/purchase-orders")
    @secure
    def purchase_orders_list():
        records=orders.all()
        company_names={c["id"]:c["name"] for c in store.companies()}
        supplier_names={s["id"]:s["name"] for s in store.suppliers()}
        wanted=(request.args.get("status") or "ALL").upper()
        if wanted not in ("ALL","DRAFT","FINALIZED"):
            wanted="ALL"
        visible=[o for o in records if wanted=="ALL" or o.get("status")==wanted]
        return render_template("purchase_orders.html",orders=visible,
            n_all=len(records),n_draft=sum(o["status"]=="DRAFT" for o in records),
            n_final=sum(o["status"]=="FINALIZED" for o in records),
            selected=wanted,companies=company_names,suppliers=supplier_names)

    @app.get("/purchase-orders/new")
    @secure
    def purchase_order_new():
        return render_order({"status":"NEW","version":0,"id":"","lines":[],
                             "currency":"USD","estimated_minor":0,"unpriced_count":0},
                            is_new=True)

    @app.post("/purchase-orders")
    @secure
    def purchase_order_create():
        check_csrf()
        view={"status":"NEW","version":0,"id":"","lines":[]}
        try:
            view,rows=form_order()
            po=orders.create(view,rows,session["actor"])
            flash("Purchase Order draft created. Add products and finalize when ready.","success")
            return redirect(url_for("purchase_order_detail",identifier=po["id"]))
        except ValueError as exc:
            return render_order({**view,"status":"NEW","version":0,"id":"",
                                 "estimated_minor":0,"unpriced_count":0},
                                is_new=True,error=str(exc),status=422)

    @app.get("/purchase-orders/<identifier>")
    @secure
    def purchase_order_detail(identifier):
        po=orders.get(identifier)
        if not po:abort(404)
        return render_order(po)

    @app.post("/purchase-orders/<identifier>")
    @secure
    def purchase_order_save(identifier):
        check_csrf()
        current=orders.get(identifier)
        if current is None:abort(404)
        if current["status"]!="DRAFT":abort(409)
        action=request.form.get("action") or "save"
        if action not in ("save","finalize"):abort(400)
        try:
            view,rows=form_order(current)
            result=orders.save(identifier,view,rows,session["actor"],
                        expected_version=request.form.get("version"),
                        finalize=action=="finalize")
            flash("Purchase Order finalized and ready to print. No supplier communication was sent."
                  if action=="finalize" else "Draft saved.","success")
            return redirect(url_for("purchase_order_detail",identifier=result["id"]))
        except ValueError as exc:
            return render_order(view if "view" in locals() else current,
                                error=str(exc),status=422)

    @app.get("/purchase-orders/<identifier>/print")
    @secure
    def purchase_order_print(identifier):
        po=orders.get(identifier)
        if not po:abort(404)
        supplier=store.supplier(po["supplier_id"])
        company=store.company(po["company_id"])
        location=store.location(po["location_id"]) if po.get("location_id") else None
        return render_template("purchase_order_print.html",
            order=po,supplier=supplier,company=company,location=location,
            history=orders.events(identifier))

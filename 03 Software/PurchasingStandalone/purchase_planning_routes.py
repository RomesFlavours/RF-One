"""Tablet Purchase Planning: inspect fast Kitchen list, count stock, produce one supplier draft PO.

No sales-based proposal without certified recipe × actual sales evidence.
No automatic vendor communication. Counted stock is an observation, NOT an Inventory write.
"""
import json
import uuid
from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for
from kitchen_items_connector import read_catalog, KitchenCatalogError
from purchase_planning import PlanningRepository


def register_planning_routes(app, store, secure, check_csrf):
    planner=PlanningRepository(store)
    app.extensions["purchasing_planner"]=planner

    def view(error=None, original=None, code=200):
        try:
            catalog=read_catalog(store)
            issue=None
        except KitchenCatalogError as exc:
            catalog={"available":False,"items":[],"generated_at":None}
            issue=str(exc)
        suppliers=store.suppliers()
        buyers=store.companies()
        locations=store.locations()
        associations={s["id"]:[c["id"] for c in store.supplier_companies(s["id"])] for s in suppliers}
        payload={"items":catalog["items"],"stats":planner.statistics()}
        html=render_template("purchase_planning.html",catalog=catalog,issues=issue,
            suppliers=suppliers,companies=buyers,locations=locations,
            relations=associations,seed=payload,orig=original or {},
            error=error,token=(original or {}).get("token") or str(uuid.uuid4()))
        return (html,code) if code!=200 else html

    @app.get("/purchase-planning")
    @secure
    def purchase_planning():
        return view()

    @app.get("/purchase-planning/packaging")
    @secure
    def planning_packaging():
        supplier_id=(request.args.get("supplier_id") or "").strip()
        if not supplier_id or not store.supplier(supplier_id):
            return jsonify({"error":"Choose a valid supplier"}),400
        return jsonify({"packages":planner.packages(supplier_id)})

    @app.post("/purchase-planning/generate")
    @secure
    def purchase_planning_generate():
        check_csrf()
        form={k:request.form.get(k,"") for k in
              ("token","supplier_id","company_id","location_id",
               "expected_date","buyer_reference","supplier_note","days")}
        try:
            raw=request.form.get("selected_json") or ""
            if len(raw)>120000:raise ValueError("Planning selection is too large")
            selection=json.loads(raw)
            if not isinstance(selection,list):raise ValueError("No products selected")
            form["selected"]=selection
            po=planner.create_draft(form,session["actor"])
            flash("Purchase Planning complete. Draft Purchase Order created with supplier packages; no order has been sent.","success")
            return redirect(url_for("purchase_order_detail",identifier=po["id"]))
        except (ValueError,json.JSONDecodeError) as exc:
            return view(error=str(exc),original=form,code=422)

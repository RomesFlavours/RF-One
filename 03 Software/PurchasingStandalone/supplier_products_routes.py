"""Supplier products and human-reviewed Kitchen component associations.

Products exist only because a verified supplier invoice contains the item.
A verified invoice can be signed before an ingredient match is confirmed.
Neither operation affects PO Receiving or Inventory.
"""
from flask import flash,redirect,render_template,request,session,url_for,abort
from kitchen_items_connector import read_catalog,KitchenCatalogError
from supplier_invoice_catalog import SupplierInvoiceCatalog


def register_supplier_product_routes(app,store,secure,check_csrf):
    catalog=SupplierInvoiceCatalog(store)
    app.extensions["supplier_invoice_catalog"]=catalog

    @app.get("/supplier-products")
    @secure
    def supplier_product_list():
        try:
            source=read_catalog(store)
            choices=[r for r in source.get("items",[]) if r["kind"]=="COMPONENT"]
        except KitchenCatalogError:
            choices=[]
        suppliers={s["id"]:s["name"] for s in store.suppliers()}
        unmatched=sorted(catalog.unmatched(),key=lambda p:(suppliers.get(p["supplier_id"],""),
              p.get("vendor_description","").casefold(),p.get("uid","")))
        linked=sorted(catalog.matched(),key=lambda p:(
              p.get("kitchen_name","").casefold(),suppliers.get(p["supplier_id"],"")))
        return render_template("supplier_products.html",
            unmatched=unmatched,linked=linked,ingredients=choices,
            suppliers=suppliers,
            eligible_invoices=sum(i.get("status")=="VERIFIED" for i in store.invoices()),
            indexed_invoices=sum(i.get("status")=="VERIFIED" and bool(catalog.indexed(i["id"]))
                                 for i in store.invoices()))

    @app.post("/supplier-products/sync")
    @secure
    def supplier_products_sync():
        check_csrf()
        try:
            n=catalog.sync_unindexed(limit=75)
            flash(f"{n} verified invoice(s) synchronized into the commercial product catalog. Unverified invoices are excluded.","success")
        except (ValueError,RuntimeError) as e:
            flash(str(e),"error")
        return redirect(url_for("supplier_product_list"))

    @app.post("/supplier-products/<supplier_id>/<uid>/match")
    @secure
    def supplier_product_match(supplier_id,uid):
        check_csrf()
        try:
            product=catalog.match(supplier_id,uid,
                 request.form.get("kitchen_id",""),session["actor"],
                 request.form.get("reason",""))
            flash(f"{product.get('vendor_description','Supplier product')} → {product['kitchen_name']} confirmed. Planner will use verified invoice facts only.","success")
        except ValueError as e:
            flash(str(e),"error")
        return redirect(url_for("supplier_product_list"))

    @app.get("/supplier-products/<supplier_id>/<uid>/history")
    @secure
    def supplier_product_history(supplier_id,uid):
        product=catalog.profile(supplier_id,uid)
        if not product:abort(404)
        return render_template("supplier_product_history.html",
               product=product,supplier=store.supplier(supplier_id),
               history=catalog.history_summary(supplier_id,uid))

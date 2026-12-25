"""Retired per-record confirmation routes cannot mutate anything."""
from flask import Flask
from bank_movements import install

app=Flask("consolidation-legacy-disabled")
install(app,lambda f: f,lambda session: None)
with app.test_client() as client:
    routes=[
       "/bank/reconciliation/123/confirm",
       "/bank/reconciliation/123/save",
       "/bank/reconciliation/123/for-whom",
       "/bank/reconciliation/123/reopen",
       "/bank/transactions/123/who-why",
       "/bank/transactions/123/reclassify",
       "/bank/transactions/who-why/bulk",
    ]
    for route in routes:
        res=client.post(route)
        assert res.status_code==410,(route,res.status_code,res.data[:180])
        assert b"Consolida Bank" in res.data
    response=client.get("/bank/reconciliation")
    assert response.status_code==303,response.status_code
    assert response.headers["Location"].endswith("/bank/movimenti")
print("BANK_LEGACY_ROW_CONFIRMATION_ROUTES_DISABLED_PASS")

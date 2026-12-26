"""HTTP contract check for read-only WHY AI search on the real staging catalog.

Uses a fake Bedrock model; the actual Bedrock model is verified separately.
No authentication or CSRF bypass is included in deployed source, only here.
"""
from flask import Flask
import bank_movements
from db import SessionFactory


def run():
    app=Flask("bank-why-ai-test")
    app.secret_key="test-only"
    bank_movements.install(app, gate=lambda route:route, current_account=lambda _:None)
    with SessionFactory() as db:
        current=bank_movements.catalog(db)
        version=bank_movements._digest(current)
        expected_why_ids=set(current["why"])
    assert len(expected_why_ids) >= 80
    calls=[]
    old_ai=bank_movements.bank_why_ai.suggest_why
    old_csrf=bank_movements.auth.require_csrf
    try:
        bank_movements.auth.require_csrf=lambda:None
        def fake(question,catalog):
            calls.append((question,catalog))
            assert "trasloco privato" in question
            assert set(catalog)==expected_why_ids
            return [{"id":64,"reason":"Spesa personale di abitazione."}]
        bank_movements.bank_why_ai.suggest_why=fake
        client=app.test_client()
        result=client.post("/bank/movimenti/why-ai-suggest",data={
            "query":"Dimmi il miglior WHY per un trasloco privato",
            "catalogVersion":version,
        })
        assert result.status_code==200,(result.status_code,result.data[:500])
        data=result.get_json()
        assert data["suggestions"]==[{"id":64,"reason":"Spesa personale di abitazione."}]
        assert data["catalogVersion"]==version
        assert len(calls)==1
        stale=client.post("/bank/movimenti/why-ai-suggest",data={
            "query":"Dimmi il miglior WHY per un trasloco privato",
            "catalogVersion":"stale catalog",
        })
        assert stale.status_code==409,(stale.status_code,stale.data[:200])
        assert len(calls)==1
        short=client.post("/bank/movimenti/why-ai-suggest",data={
            "query":"a", "catalogVersion":version,
        })
        assert short.status_code==400
        assert len(calls)==1
        print("BANK_WHY_AI_HTTP_CONTRACT_PASS",{
            "active_catalog":len(expected_why_ids),
            "suggestion":data["suggestions"][0]["id"],
            "stale_catalog_rejected":True,
            "short_query_rejected":True,
        })
    finally:
        bank_movements.bank_why_ai.suggest_why=old_ai
        bank_movements.auth.require_csrf=old_csrf


if __name__=="__main__":
    run()

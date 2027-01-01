"""Staging only. Source facts are read inside the Treasury transaction."""
from sqlalchemy import text
from flask import abort
from uuid import uuid4

QUERIES = {
    "TIPS": """
        SELECT i.id, l.id entity, l.legal_name, c.period_start, c.period_end,
               i.amount_minor::numeric / 100 amount,
               'Employee #' || i.employee_id beneficiary,
               'Tips cycle #' || c.id purpose
        FROM tip_payment_instructions i
        JOIN tip_payment_cycles c ON c.id=i.payment_cycle_id
        JOIN restaurants r ON r.id=c.restaurant_id
        JOIN legal_entities l ON l.id=r.legal_entity_id
        WHERE c.status='OPEN' AND i.status='READY' AND i.amount_minor>0
          AND i.provider IS NULL AND i.provider_transaction_id IS NULL
          AND i.idempotency_key IS NULL AND l.status='ACTIVE'
          AND r.default_currency IS NOT DISTINCT FROM 'USD'
    """,
    "COMPENSATION": """
        SELECT s.id,l.id entity,l.legal_name,s.period_start,s.period_end,
               totals.gross amount, 'Payroll budget only' beneficiary,
               'Gross forecast · reported tips $' || totals.tips || ' · no transfer' purpose
        FROM approved_compensation_snapshots s
        JOIN legal_entities l ON l.id=s.legal_entity_id
        JOIN LATERAL (
           SELECT sum(gross_pay) gross, sum(tips_amount) tips
           FROM approved_employee_compensation_results WHERE snapshot_id=s.id
        ) totals ON totals.gross>0
        WHERE l.status='ACTIVE'
          AND NOT EXISTS (SELECT 1 FROM compensation_reconciliations x WHERE x.snapshot_id=s.id)
          AND NOT EXISTS (SELECT 1 FROM compensation_export_confirmations x WHERE x.snapshot_id=s.id)
    """
}

def grants(db, account):
    return list(db.execute(text("""SELECT domain_code FROM rfone_account_domain_access
        WHERE account_id=:actor AND enabled AND scope='ALL'
          AND domain_code IN ('TIPS','COMPENSATION')"""),dict(actor=account.id)).scalars())

def inbox(db, domains):
    out = {}
    for domain in domains:
        sql = """SELECT src.*,q.status FROM (""" + QUERIES[domain] + """) src
            LEFT JOIN treasury_payment_requests q ON q.source_module=:domain
                AND q.source_reference=CAST(src.id AS text)
            ORDER BY (q.status IS NULL) DESC, src.period_end DESC, src.id DESC LIMIT 100"""
        out[domain] = db.execute(text(sql),dict(domain=domain)).mappings().all()
    return out

def read_source(db, account, domain, ref):
    if domain not in QUERIES or domain not in grants(db, account):
        abort(403)
    if not ref.isascii() or not ref.isdigit() or len(ref)>10 or not 0<int(ref)<=2147483647 or ref!=str(int(ref)):
        abort(400)
    lock = (" AND i.id=:ref FOR UPDATE OF i,c,r,l" if domain=="TIPS"
            else " AND s.id=:ref FOR UPDATE OF s,l")
    src = db.execute(text(QUERIES[domain]+lock),dict(ref=int(ref))).mappings().one_or_none()
    if not src:
        abort(409,"Source no longer available. Refresh Treasury.")
    return dict(company="LE:"+str(src.entity), beneficiary=src.beneficiary, amount=src.amount,
                purpose=f"{src.purpose} · {src.period_start.date()} – {src.period_end.date()}")

def submit(db, account, domain, ref):
    data = read_source(db,account,domain,ref)
    existing = db.execute(text("""SELECT id FROM treasury_payment_requests
        WHERE source_module=:domain AND source_reference=:ref"""),dict(domain=domain,ref=ref)).first()
    if existing:
        abort(409,"Already requested")
    params = dict(data, rid=str(uuid4()), eid=str(uuid4()), actor=account.id, domain=domain, ref=ref)
    db.execute(text("""INSERT INTO treasury_payment_requests
        (id,payer_company_id,source_module,source_reference,beneficiary_reference,purpose,amount,requested_by_id)
        VALUES (:rid,:company,:domain,:ref,:beneficiary,:purpose,:amount,:actor)"""),params)
    db.execute(text("""INSERT INTO treasury_payment_events
        (id,request_id,event_type,actor_account_id,to_status,notes)
        VALUES (:eid,:rid,'CREATED',:actor,'PENDING_APPROVAL',:purpose)"""),params)
    db.commit()

def check_source(db,account,row,action):
    domain=row['source_module']
    if domain=='MANUAL':
        return
    if domain not in grants(db, account):
        abort(403)
    if action=='APPROVE':
        src=read_source(db,account,domain,row['source_reference'])
        if any(src[key]!=row[col] for key,col in [('company','payer_company_id'),
                ('amount','amount'),('beneficiary','beneficiary_reference'),('purpose','purpose')]):
            abort(409,'Source changed. Reject this request and review the original.')

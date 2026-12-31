"""Staging only. Export with a read-only Selling connection, include shift_rows
in the existing Selling aggregate JSON, then load via the staging connection.
No customer, employee or receipt identifiers are transferred.
"""
import sqlalchemy as sa

SQL = """with data as (
 select o.id,o.location_id loc,(o.client_created_at at time zone 'America/New_York') ts,
 o.total gross, sum(coalesce(t.amount,0)) tips
 from orders o join payments p on p.order_id=o.id and p.result='SUCCESS'
 left join payment_tips t on t.payment_id=p.id
 where o.location_id in (1,2) and o.business_date >= current_date-60 and o.business_date < (now() at time zone 'America/New_York')::date
 and o.client_created_at is not null and o.state='locked' and not coalesce(o.test_mode,false) and o.total>0
 and not exists(select 1 from refunds r where r.order_id=o.id and not r.voided and r.status='SUCCESS')
 group by o.id,o.location_id,o.client_created_at,o.total)
 select loc,cast(ts as date),cast(extract(hour from ts)*2+floor(extract(minute from ts)/30) as int),sum(gross),sum(tips) from data group by 1,2,3"""


def shift_rows(con):
    if con.execute(sa.text("show transaction_read_only")).scalar() != "on":
        raise RuntimeError("Read-only source required")
    rows = [[l, str(d), k, int(g), int(t)] for l,d,k,g,t in con.execute(sa.text(SQL))]
    if {r[0] for r in rows} != {1, 2}:
        raise ValueError("Incomplete Clover snapshot")
    return rows


def load_snapshot(db, obj):
    import os
    if not (db.url.host == os.environ['RFONE_STAGING_DB_HOST'] and 'staging-quarantine' in db.url.host
            and db.url.database == 'rfone_staging_management'):
        raise RuntimeError("Staging target required")
    rows = obj['shift_rows']
    if {r[0] for r in rows} != {1, 2}:
        raise ValueError("Incomplete Clover snapshot")
    with db.begin() as con:
        con.execute(sa.text('create table if not exists staging_shift_30_v1 (loc int,day date,k int check(k between 0 and 47),gross bigint,tips bigint,primary key(loc,day,k))'))
        con.execute(sa.text('insert into staging_shift_30_v1 values (:l,:d,:k,:g,:t) on conflict(loc,day,k) do update set gross=excluded.gross,tips=excluded.tips'),[dict(l=l,d=d,k=k,g=g,t=t) for l,d,k,g,t in rows])
       
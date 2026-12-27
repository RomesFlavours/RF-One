import os,json,sqlalchemy as sa
host=os.environ['RFONE_STAGING_DB_HOST']
assert 'staging-quarantine' in host
auth=json.loads(os.environ['STAGE_ADMIN_SECRET'])
db=sa.create_engine(sa.URL.create("postgresql+psycopg2",username=auth["username"],password=auth["password"],host=host,port=5432,database="rfone"))
with db.connect() as con:
 con.execute(sa.text('set transaction read only'))
 sql="""with pay as (
 select order_id,sum(amount-tax_amount_source) cents from payments where result='SUCCESS' group by 1
 ), tags as (
 select ic.item_id,bool_or(c.name in ('Appetizers','Bruschetta & Soupe')) starter,
 bool_or(c.name='Dessert') dessert,bool_or(c.name like 'Wine Red%' or c.name like 'Wine White%' or c.name='BBC Wines') wine
 from item_categories ic join categories c on c.id=ic.category_id group by 1
 ), lines as (
 select i.order_id,
 sum(case when i.is_revenue and not coalesce(i.is_order_fee,false) then coalesce(nullif(i.quantity,0),1) else 0 end) items,
 max(case when trim(i.source_name)='# Guest' then case when i.quantity>=1000 and mod(i.quantity,1000)=0 then i.quantity/1000 else i.quantity end end) guests,
 count(*) filter(where trim(i.source_name)='# Guest') marks,
 count(distinct i.guest_number) filter(where i.is_revenue and i.guest_number>0) seats,
 max(i.guest_number) filter(where i.is_revenue) maxseat,
 bool_or(i.is_revenue and t.item_id is not null) classified,
 bool_or(i.is_revenue and wine) wine,bool_or(i.is_revenue and starter) starter,bool_or(i.is_revenue and dessert) dessert
 from order_items i left join tags t on i.item_id=t.item_id
 where i.source_present is not false and i.refunded_flag is not true group by 1
 )
 select o.location_id,o.business_date,(o.client_created_at at time zone 'America/New_York')::time>=time '16:30',
 e.display_name,o.employee_id,p.cents,l.items,l.guests,l.marks,l.seats,l.maxseat,l.classified,l.wine,l.starter,l.dessert
 from orders o join pay p on p.order_id=o.id join lines l on l.order_id=o.id
 join employees e on e.id=o.employee_id
 where o.location_id in (1,2) and o.business_date between '2026-01-01' and '2026-12-20' and o.state='locked'
 and o.test_mode is not true and p.cents>0 and l.items>0
 and not exists(select 1 from refunds r where r.order_id=o.id and not r.voided and r.status='SUCCESS')"""
 import collections
 data=collections.defaultdict(lambda:collections.Counter())
 for loc,day,late,name,emp,cents,items,g,marks,seats,maxseat,classified,wine,starter,dessert in con.execute(sa.text(sql)):
    site='wp' if loc==1 else 'md'
    row=data[site,day,'Evening' if late else 'Morning',(name or 'Clover')+' · '+str(emp)]
    sales=float(cents)/100
    row.update(dict(orders=1,sales=sales,items=float(items)))
    if marks==1 and g and 1<=g<=60 and int(g)==g:
        row.update(dict(guest_sales=sales,guest_items=float(items),guests=int(g),declared=1))
    elif marks==0 and seats and seats==maxseat and seats<=60:
        row.update(dict(seat_sales=sales,seat_items=float(items),seats=seats,estimated=1))
    if classified:
        row.update(dict(classified=1,wine=int(bool(wine)),starter=int(bool(starter)),dessert=int(bool(dessert))))
for site in ('wp','md'):
 rows=[v for k,v in data.items() if k[0]==site]
 assert rows
 print(site,len(rows),dict(sum(rows,collections.Counter())))
target=sa.create_engine(sa.URL.create("postgresql+psycopg2",username='rfone_staging_app',password=os.environ['STAGE_APP_PASSWORD'],host=host,port=5432,database='rfone_staging_management'))
with target.begin() as conn:
 conn.execute(sa.text("""create table if not exists selling_rules_v1(id bigserial primary key,scope text not null,effective date not null,settings jsonb not null,actor bigint not null,created_at timestamptz default now());
 create table if not exists selling_daily_v1(site text not null,day date not null,shift text not null,person text not null,metrics jsonb not null,primary key(site,day,shift,person))"""))
 print('schema ok')
 conn.execute(sa.text("insert into selling_daily_v1 values(:s,:d,:h,:p,cast(:m as jsonb)) on conflict(site,day,shift,person) do update set metrics=excluded.metrics"),[dict(s=s,d=d,h=h,p=p,m=json.dumps(m)) for (s,d,h,p),m in data.items()])
 print('rows',conn.execute(sa.text("select site,min(day),max(day),sum((metrics->>'orders')::int) from selling_daily_v1 group by site")).all())
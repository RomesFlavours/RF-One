import os,json,sqlalchemy as sa
db=sa.create_engine(os.environ['RFONE_DATABASE_URL'],connect_args={'options':'-c default_transaction_read_only=on -c statement_timeout=45000'})
with db.connect() as con:
 assert con.execute(sa.text('show transaction_read_only')).scalar()=='on'
 import sys
 sys.path.insert(0,'/app/RF-One Data Store')
 from rfone_data_store.technical.connectors.clover.parser import parse_guest_number
 assert parse_guest_number('Guest 3 (From Table PT11)')==3
 fixes={v:parse_guest_number(v) for v, in con.execute(sa.text("select distinct guest_label_raw from order_items where guest_number is null and guest_label_raw<>'' and source_present is not false")) if parse_guest_number(v)}
 print('History',con.execute(sa.text("select location_id,min(business_date),max(business_date) from orders group by 1")).all())
 audit=con.execute(sa.text("""select o.location_id,count(*),count(distinct i.order_id),count(distinct (i.order_id,cast(cast(:fixes as jsonb)->>i.guest_label_raw as int))) from order_items i join orders o on o.id=i.order_id where i.source_present is not false and i.guest_number is null and cast(:fixes as jsonb)->>i.guest_label_raw is not null and o.location_id in (1,2) and o.business_date < (now() at time zone 'America/New_York')::date group by 1"""),dict(fixes=json.dumps(fixes))).all()
 print('Reparsed lines, orders, distinct seats',audit)
 sql="""with pay as (
 select order_id,sum(amount-tax_amount_source) cents from payments where result='SUCCESS' group by 1
 ), tags as (
 select ic.item_id,bool_or(c.name in ('Appetizers','Bruschetta & Soupe')) starter,
 bool_or(c.name='Dessert') dessert,bool_or(c.name like 'Wine Red%' or c.name like 'Wine White%' or c.name='BBC Wines') wine,
 bool_or(c.name in ('Wine Red - Bottle','Wine White - Bottle')) bottle,
 bool_or(c.name in ('Wine Red - Glass','Wine White - Glass')) glass
 from item_categories ic join categories c on c.id=ic.category_id group by 1
 ), lines as (
 select i.order_id,
 sum(case when i.is_revenue and not coalesce(i.is_order_fee,false) then coalesce(nullif(i.quantity,0),1) else 0 end) items,
 max(case when trim(i.source_name)='# Guest' then case when i.quantity>=1000 and mod(i.quantity,1000)=0 then i.quantity/1000 else i.quantity end end) guests,
 count(*) filter(where trim(i.source_name)='# Guest') marks,
 count(distinct seat.n) filter(where i.is_revenue and seat.n>0) seats,
 max(seat.n) filter(where i.is_revenue) maxseat,
 count(*) filter(where i.guest_number is null and seat.n is not null and i.is_revenue) recovered,
 bool_or(i.is_revenue and t.item_id is not null) classified,
 bool_or(i.is_revenue and wine) wine,bool_or(i.is_revenue and starter) starter,bool_or(i.is_revenue and dessert) dessert,
 sum(u) filter(where bottle and not glass) bqty,
 sum(u*i.historical_unit_price) filter(where bottle and not glass) bcents,
 sum(u) filter(where glass and not bottle) gqty,
 sum(u*i.historical_unit_price) filter(where glass and not bottle) gcents,
 count(*) filter(where t.wine and i.is_revenue and (bottle=glass or u is null)) unresolved
 from order_items i cross join lateral (select coalesce(i.guest_number,cast(cast(:fixes as jsonb)->>i.guest_label_raw as int)) n) seat left join tags t on i.item_id=t.item_id cross join lateral (select case when i.is_revenue and i.historical_unit_price>0 and coalesce(i.quantity,1)>0 and not coalesce(i.is_order_fee,false) then coalesce(i.quantity,1) end as u) units
 where i.source_present is not false and i.refunded_flag is not true group by 1
 )
 select o.location_id,o.business_date,(o.client_created_at at time zone 'America/New_York')::time>=time '16:30',
 o.source_employee_id,o.employee_id,p.cents,l.items,l.guests,l.marks,l.seats,l.maxseat,l.classified,l.wine,l.starter,l.dessert,l.bqty,l.bcents,l.gqty,l.gcents,l.unresolved,l.recovered
 from orders o join pay p on p.order_id=o.id join lines l on l.order_id=o.id
 join employees e on e.id=o.employee_id
 where o.location_id in (1,2) and o.business_date < (now() at time zone 'America/New_York')::date and o.source_employee_id is not null and o.state='locked'
 and o.test_mode is not true and p.cents>0 and l.items>0
 and not exists(select 1 from refunds r where r.order_id=o.id and not r.voided and r.status='SUCCESS')"""
 import collections
 data=collections.defaultdict(lambda:collections.Counter())
 for loc,day,late,name,emp,cents,items,g,marks,seats,maxseat,classified,wine,starter,dessert,bq,bc,gq,gc,missing,recovered in con.execute(sa.text(sql),dict(fixes=json.dumps(fixes))):
    site='wp' if loc==1 else 'md'
    row=data[site,day,'Evening' if late else 'Morning',name]
    row.update(dict(bottle_units=float(bq or 0),bottle_value=float(bc or 0)/100,glass_units=float(gq or 0),glass_value=float(gc or 0)/100,wine_unresolved=missing))
    if recovered:
        row.update(dict(recovered_lines=recovered,recovered_orders=1))
        print('Transfer',site,day,recovered,seats,maxseat,marks)
    sales=float(cents)/100
    row.update(dict(orders=1,sales=sales,items=float(items)))
    if marks==1 and g and 1<=g<=60 and int(g)==g:
        row.update(dict(seat_checks=int(bool(seats)),seat_mismatch=int(bool(seats) and seats!=g),guest_sales=sales,guest_items=float(items),guests=int(g),declared=1))
    elif marks==0 and seats and seats==maxseat and seats<=60:
        row.update(dict(seat_sales=sales,seat_items=float(items),seats=seats,estimated=1))
    if marks==0 and seats:row['numbered']+=1
    if marks>1:row['multiple']+=1
    if classified:
        row.update(dict(classified=1,wine=int(bool(wine)),starter=int(bool(starter)),dessert=int(bool(dessert))))
import boto3,gzip,datetime
bucket='rfone-staging-build-418674484214-us-east-1'
key='selling/aggregate-v2.json.gz'
s3=boto3.client('s3',region_name='us-east-1')
assert {k[0] for k in data}=={'wp','md'}
rows=[[s,d.isoformat(),h,p,m] for (s,d,h,p),m in data.items()]
for site in ('wp','md'):
 print(site,max(r[1] for r in rows if r[0]==site),dict(sum([r[4] for r in rows if r[0]==site],collections.Counter())))
assert all(any(r[0]==site and r[4]['orders']>0 for r in rows) for site in ('wp','md'))
print('Replay',len(rows),sum(m['recovered_lines'] for m in data.values()))
payload=json.dumps(dict(rows=rows,created=datetime.datetime.now(datetime.timezone.utc).isoformat()),allow_nan=False).encode()
s3.put_object(Bucket=bucket,Key=key,Body=gzip.compress(payload),ServerSideEncryption='AES256')
print('exported',len(rows))
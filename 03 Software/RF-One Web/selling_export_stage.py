import os,json,sqlalchemy as sa
db=sa.create_engine(os.environ['RFONE_DATABASE_URL'],connect_args={'options':'-c default_transaction_read_only=on -c statement_timeout=45000'})
with db.connect() as con:
 assert con.execute(sa.text('show transaction_read_only')).scalar()=='on'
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
 count(distinct i.guest_number) filter(where i.is_revenue and i.guest_number>0) seats,
 max(i.guest_number) filter(where i.is_revenue) maxseat,
 bool_or(i.is_revenue and t.item_id is not null) classified,
 bool_or(i.is_revenue and wine) wine,bool_or(i.is_revenue and starter) starter,bool_or(i.is_revenue and dessert) dessert,
 sum(u) filter(where bottle and not glass) bqty,
 sum(u*i.historical_unit_price) filter(where bottle and not glass) bcents,
 sum(u) filter(where glass and not bottle) gqty,
 sum(u*i.historical_unit_price) filter(where glass and not bottle) gcents,
 count(*) filter(where t.wine and i.is_revenue and (bottle=glass or u is null)) unresolved
 from order_items i left join tags t on i.item_id=t.item_id cross join lateral (select case when i.is_revenue and i.historical_unit_price>0 and coalesce(i.quantity,1)>0 and not coalesce(i.is_order_fee,false) then coalesce(i.quantity,1) end as u) units
 where i.source_present is not false and i.refunded_flag is not true group by 1
 )
 select o.location_id,o.business_date,(o.client_created_at at time zone 'America/New_York')::time>=time '16:30',
 o.source_employee_id,o.employee_id,p.cents,l.items,l.guests,l.marks,l.seats,l.maxseat,l.classified,l.wine,l.starter,l.dessert,l.bqty,l.bcents,l.gqty,l.gcents,l.unresolved
 from orders o join pay p on p.order_id=o.id join lines l on l.order_id=o.id
 join employees e on e.id=o.employee_id
 where o.location_id in (1,2) and o.business_date >= '2026-01-01' and o.business_date < (now() at time zone 'America/New_York')::date and o.source_employee_id is not null and o.state='locked'
 and o.test_mode is not true and p.cents>0 and l.items>0
 and not exists(select 1 from refunds r where r.order_id=o.id and not r.voided and r.status='SUCCESS')"""
 import collections
 data=collections.defaultdict(lambda:collections.Counter())
 for loc,day,late,name,emp,cents,items,g,marks,seats,maxseat,classified,wine,starter,dessert,bq,bc,gq,gc,missing in con.execute(sa.text(sql)):
    site='wp' if loc==1 else 'md'
    row=data[site,day,'Evening' if late else 'Morning',name]
    row.update(dict(bottle_units=float(bq or 0),bottle_value=float(bc or 0)/100,glass_units=float(gq or 0),glass_value=float(gc or 0)/100,wine_unresolved=missing))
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
payload=json.dumps(dict(rows=rows,created=datetime.datetime.now(datetime.timezone.utc).isoformat()),allow_nan=False).encode()
s3.put_object(Bucket=bucket,Key=key,Body=gzip.compress(payload),ServerSideEncryption='AES256')
print('exported',len(rows))

import os,json,sqlalchemy as sa
import boto3,gzip,datetime
bucket='rfone-staging-build-418674484214-us-east-1'
key='selling/aggregate-v2.json.gz'
s3=boto3.client('s3',region_name='us-east-1')

db=sa.create_engine(os.environ['RFONE_DATABASE_URL'])
assert db.url.host==os.environ['RFONE_STAGING_DB_HOST'] and 'staging-quarantine' in db.url.host and db.url.database=='rfone_staging_management'
obj=json.loads(gzip.decompress(s3.get_object(Bucket=bucket,Key=key)['Body'].read()))
rows=[dict(s=s,d=d,h=h,p=p,m=json.dumps(m),stamp=obj['created']) for s,d,h,p,m in obj['rows']]
assert {x['s'] for x in rows}=={'wp','md'}
with db.begin() as cn:
 def q(sql):return cn.execute(sa.text(sql))
 q("select pg_advisory_xact_lock(hashtext('selling-v2'))")
 q("""create table if not exists selling_clover_v2(site text,day date,shift text,external_id text,metrics jsonb not null,refreshed timestamptz not null,primary key(site,day,shift,external_id))""")
 for s,d,stamp in q("select site,max(day),max(refreshed) from selling_clover_v2 group by site"):
    assert max(r['d'] for r in rows if r['s']==s)>=d.isoformat() and datetime.datetime.fromisoformat(obj['created'])>=stamp
 q("delete from selling_clover_v2")
 cn.execute(sa.text("insert into selling_clover_v2 values(:s,:d,:h,:p,cast(:m as jsonb),:stamp)"),rows)
 q("""create or replace view selling_servers_v2 as
 select d.site,d.day,d.shift,d.metrics,d.refreshed,r.emp,r.person||' · '||r.emp as person
 from selling_clover_v2 d join employee_clover_links l on l.location_id=case d.site when 'wp' then 1 when 'md' then 2 end and l.external_employee_id=d.external_id and l.state='PRESENT'
 join (select distinct company,emp,person from stage_registry_roles_v1 where role_name='Server') r on r.emp=l.employee_id and lower(r.company)=d.site""")
 for table in ['selling_clover_v2','selling_servers_v2']:
    result=q("select site,max(day),count(*),sum((metrics->>'orders')::int),sum((metrics->>'declared')::int),sum((metrics->>'numbered')::int),sum((metrics->>'seat_checks')::int),sum((metrics->>'seat_mismatch')::int) from "+table+" group by 1").all()
    print(table,result)
    assert len(result)==2
 print('servers',q("select site,count(distinct emp) from selling_servers_v2 group by 1").all())

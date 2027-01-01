import os,json,re,hashlib,zlib,unicodedata
from collections import defaultdict,Counter
from datetime import date
from decimal import Decimal
from sqlalchemy import text
from flask import request,render_template,abort,redirect,flash
import payroll_reader as reader
import adp_archive

FIELDS=reader.AMOUNTS
PENDING='Da verificare'
def norm(s):
    return ' '.join(re.findall('[A-Z0-9]+',unicodedata.normalize('NFKD',s or '').encode('ascii','ignore').decode().upper()))
def department(area,role):
    for txt in (area,role):
        if re.search(r'\b(MANAGEMENT|GENERAL MANAGER|MGMT|MGT|GM|OWNER)\b',txt):return 'Management'
        if re.search(r'\b(FOH|FRONT OF HOUSE|SERVER|BARTENDER|HOST|HOSTESS|BUSSER|WAITER|WAITRESS)\b',txt):return 'FOH'
        if re.search(r'\b(BOH|BACK OF HOUSE|KITCHEN|CHEF|COOK|PREP|DISHWASHER|PASTA MAKER)\b',txt):return 'BOH'
    return PENDING

def site_label(site):
    n=norm(site)
    if 'WINTER PARK' in n or n in ('RFWP','WP'):return 'Winter Park'
    if 'MOUNT DORA' in n or n in ('RFMD','MD'):return 'Mount Dora'
    return PENDING

def registry(db):
    index=defaultdict(set)
    history=defaultdict(list)
    for emp,person,display,fullname,site,area,role,start,end in db.execute(text("""
        select e.id,p.id,e.display_name,p.full_name,r.name,o.code,rr.code,a.valid_from,a.valid_to
        from employees e left join person_employee_links l on l.employee_id=e.id
        left join candidate_persons p on p.id=l.person_id
        left join employee_assignments a on a.employee_id=e.id
        left join restaurants r on r.id=a.restaurant_id
        left join operational_areas o on o.id=a.operational_area_id
        left join restaurant_roles rr on rr.id=a.restaurant_role_id""")):
        key='p'+str(person) if person else 'e'+str(emp)
        for name in (display,fullname):
            tokens=norm(name).split()
            if len(tokens)>1:
                index[tokens[0],tokens[-1]].add(key)
        if site:
            history[key].append((site,norm(area),norm(role),str(start or '')[:10],str(end or '')[:10]))
    profiles=defaultdict(list)
    for emp,person,site,area,role,start,end in db.execute(text("""
        select m.employee_id,l.person_id,c.name,concat(o.name,' ',o.code),concat(r.name,' ',r.code),
               greatest(m.valid_from,a.valid_from),least(m.valid_to,a.valid_to)
        from rfone_person_company_memberships m join rfone_company_contexts c on c.id=m.company_id
        join rfone_role_profile_assignments a on a.membership_id=m.id
        join restaurant_roles r on r.id=a.role_id
        join operational_areas o on o.id=a.area_id
        left join person_employee_links l on l.employee_id=m.employee_id
        where m.employee_id is not null""")):
        key='p'+str(person) if person else 'e'+str(emp)
        profiles[key].append((site,norm(area),norm(role),str(start or '')[:10],str(end or '')[:10]))
    for key,records in profiles.items():
        history[key]=records
    observed=defaultdict(set)
    shifts=defaultdict(list)
    for emp,pid,area,role in db.execute(text("""
        select x.employee_id,l.person_id,x.declared_department,x.original_key
        from registry_person_source_roles x left join person_employee_links l on l.employee_id=x.employee_id
        union all
        select x.employee_id,l.person_id,null,r.name from employee_source_roles x
        join source_roles r on r.id=x.source_role_id left join person_employee_links l on l.employee_id=x.employee_id""")):
        key='p'+str(pid) if pid else 'e'+str(emp)
        val=department(norm(area),norm(role))
        if val!=PENDING:observed[key].add(val)
    for emp,pid,day,site in db.execute(text("""
        select distinct s.employee_id,l.person_id,(s.clock_in at time zone 'America/New_York')::date,t.name
        from shifts s join locations t on t.id=s.location_id
        left join person_employee_links l on l.employee_id=s.employee_id
        where s.clock_in is not null and s.clock_in>='2025-12-01'""")):
        key='p'+str(pid) if pid else 'e'+str(emp)
        shifts[key].append((day,site_label(site)))
    return index,history,observed,shifts

def resolve(reg,line):
    name=line['name']
    last,sep,first=name.partition(',')
    if not sep or not norm(first) or not norm(last):return PENDING,PENDING,PENDING
    identity=reg[0].get((norm(first).split()[0],norm(last).split()[-1]),set())
    if len(identity)!=1:return PENDING,PENDING,PENDING
    who=next(iter(identity))
    sites=set()
    areas=set()
    records=reg[1].get(who,[])
    current=[x for x in records if x[3]<=line['check_date'] and (not x[4] or line['check_date']<x[4])]
    for site,area,role,start,end in current or records:
        sites.add(site_label(site))
        areas.add(department(area,role))
    def group(values):
        if len(values)!=1 or PENDING in values:return PENDING
        return next(iter(values))+(' · da confermare' if not current else '')
    site,area=group(sites),group(areas)
    if len(reg)>2:
        if area==PENDING and len(reg[2][who])==1 and not (areas-{PENDING}):
            area=next(iter(reg[2][who]))+' · proposta ruolo'
        if site==PENDING:
            day=date.fromisoformat(line['check_date'])
            near={label for when,label in reg[3][who] if 0<(day-when).days<=14}
            if len(near)==1 and PENDING not in near:
                site=next(iter(near))+' · proposta turni'
    return who,site,area

def save(db,report,digest,actor):
    lines=report['lines']
    company=report['company'].strip()
    if not company or not lines or set(FIELDS)-set(report['declared_totals']):
        raise ValueError('Report incompleto')
    reader.verify(lines,report['declared_count'],report['declared_totals'])
    data=[]
    for l in lines:
        date.fromisoformat(l['check_date'])
        if l['total_paid_minor']-l['tax_withheld_minor']-l['deductions_minor']!=l['net_pay_minor']:raise ValueError('Netto incoerente')
        if l['total_paid_minor']+l['employer_liability_minor']!=l['total_expenses_minor']:
            raise ValueError('Costo incoerente')
        data.append({k:l[k] for k in (*FIELDS,'check_date','name','is_void','hours','source_row')})
    days=sorted(x['check_date'] for x in data)
    db.execute(text("select pg_advisory_xact_lock(86270155)"))
    for h,c,f,t in db.execute(text('select digest,company,first_day,last_day from compensation_adp_reports')):
        if h==digest:return False
        if norm(c)==norm(company) and f<=days[-1] and t>=days[0]:
            raise ValueError('Periodo già importato o sovrapposto per questa società.')
    db.execute(text('insert into compensation_adp_reports(digest,company,first_day,last_day,lines,actor) values(:h,:c,:f,:t,:l,:a)'),
               dict(h=digest,c=company,f=days[0],t=days[-1],l=json.dumps(data),a=actor))
    return True

def read(db):
    reg=registry(db)
    overrides=defaultdict(list)
    for c,n,f,t,site,area in db.execute(text('select company,beneficiary,start_day,end_day,site,area from compensation_adp_allocations order by id')):
        overrides[c,n].append((f,t,site,area))
    result=[]
    for h,c,data in db.execute(text('select digest,company,lines from compensation_adp_reports order by company,first_day')):
        for l in json.loads(data):
            person,site,area=resolve(reg,l)
            l['name']=' '.join(l['name'].upper().split())
            l['manual']=False
            for f,t,s,a in overrides[c,l['name']]:
                if f<=l['check_date']<=t:
                    if a!='Registry':
                        site,area=s,a
                        l['manual']=True
                    else:
                        person,site,area=resolve(reg,l)
                        l['manual']=False
            l.update(company=c,person=person,site=site,area=area,ref=h[:8])
            result.append(l)
    return result

def money(n):return f'{Decimal(n)/100:,.2f}'
def totals(rows):
    return [sum((Decimal(l['hours']) for l in rows),Decimal(0))]+[money(sum(l[k] for l in rows)) for k in FIELDS]
def report(rows,params):
    options={k:sorted(set(r[k] for r in rows)) for k in ['company','site','area','name']}
    start=params.get('start','')
    end=params.get('end','')
    subset=[r for r in rows if all(not params.get(k) or r[k]==params[k] for k in options)
            and r['check_date']>=start and (not end or r['check_date']<=end)]
    groups={}
    for k in options:
        groups[k]=[]
        for label in options[k]:
            lines=[r for r in subset if r[k]==label]
            if lines:groups[k].append((label,len(lines),totals(lines)))
    return dict(options=options,groups=groups,total=totals(subset),rows=sorted(subset,key=lambda r:r['check_date'],reverse=True),money=money,fields=FIELDS,
                pending=sum(PENDING in (r['site'],r['area']) or ' · ' in r['site']+r['area'] for r in subset),external=sum(r['area']=='Esterni' for r in subset))

def install(app):
    from db import SessionFactory
    import auth
    from rfone_data_store import rfone_web_session as access
    @app.route('/compensation/adp',methods=['GET','POST'])
    def cost_adp():
        with SessionFactory() as db:
            account=auth.load_current_account(db)
            if not account or account.status!='ACTIVE' or not account.is_owner or not access.account_may_enter_domain(db,account,'COMPENSATION'):abort(403)
            if request.method=='POST':
                auth.require_csrf()
                if request.form.get('action')=='publish':
                    try:
                        adp_archive.publish(db)
                        db.commit()
                        flash('Dati ADP disponibili in Bank.', 'success')
                    except Exception:
                        db.rollback()
                        flash('Pubblicazione non riuscita.', 'error')
                    return redirect('/compensation/adp')
                if request.form.get('action')=='allocate':
                    r=request.form
                    c,n,f,t,site,area=[r.get(k,'').strip() for k in ('company','name','start','end','site','area')]
                    if area not in ('FOH','BOH','Management','Esterni','Registry') or not site or len(site)>90 or not f or not t or f>t:abort(400)
                    if not any(x['company']==c and x['name']==n and f<=x['check_date']<=t for x in read(db)):abort(400)
                    db.execute(text('insert into compensation_adp_allocations(company,beneficiary,start_day,end_day,site,area,actor) values(:c,:n,:f,:t,:s,:a,:u)'),dict(c=c,n=n,f=f,t=t,s=site,a=area,u=str(account.id)))
                    db.commit()
                    return redirect('/compensation/adp')
                f=request.files.get('report')
                if not f or not f.filename.lower().endswith('.xlsx'):abort(400)
                raw=f.read(10000001)
                if len(raw)>10000000:abort(413)
                try:
                    z=reader.parse_adp(raw)
                    if not set(reader.COLUMNS).issubset(z['headers']):raise ValueError()
                    digest=hashlib.sha256(raw).hexdigest()
                    adp_archive.ensure_columns(db)
                    added=save(db,z,digest,str(account.id))
                    if added:
                        adp_archive.attach(db,digest,f.filename,raw,__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat())
                    db.commit()
                    try:
                        adp_archive.publish(db)
                        db.commit()
                    except Exception:
                        db.rollback()
                        app.logger.exception('COMP_ADP_BANK_PUBLICATION_FAILED')
                        flash('Report conservato in Compensation. Sincronizzazione automatica con Bank non riuscita. Riprova importando lo stesso file: il report non verrà duplicato.', 'error')
                    flash('Report importato.' if added else 'Report già acquisito.', 'success')
                except Exception:
                    db.rollback()
                    flash('Importazione annullata. Controllare formato Payroll Summary, totali e periodi sovrapposti.', 'error')
                return redirect('/compensation/adp')
            return render_template('adp_cost.html',archive=adp_archive.records(db),**report(read(db),request.args))
    @app.after_request
    def protect_adp(response):
        if request.path=='/compensation/adp':
            response.headers['Cache-Control']='private, no-store'
        return response

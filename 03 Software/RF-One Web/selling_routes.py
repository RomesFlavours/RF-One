import json
from selling_matrix import site_matrix,shift_matrix,with_covers
from sqlalchemy import text
from flask import abort,request,render_template,redirect
from selling_engine import METRICS,defaults,report,configure
from selling_insights import insights
from datetime import date,timedelta

def register_selling(app,SessionFactory,require_admin,require_csrf,current_account_id):
    @app.context_processor
    def selling_cards():
        if request.endpoint!='performance_home':return {}
        from auth import load_current_account
        with SessionFactory() as db:
            account=load_current_account(db)
            if not account or not account.is_admin:return {}
            def cards(site,start,end):
                result=[]
                for k,name in [('wp','Winter Park'),('md','Mount Dora')]:
                    if site not in ('all',k):continue
                    for h in ('Morning','Evening'):
                        args=dict(site=k,start=start,end=end,shift=h,scope=k+'-'+h)
                        rules=db.execute(text("select settings from selling_rules_v1 where scope=:scope and effective<=:start order by effective desc,id desc limit 1"),args).scalar() or defaults()
                        rows=[dict(person=r.person,**with_covers(r.metrics)) for r in db.execute(text("select person,metrics from selling_servers_v2 where site=:site and shift=:shift and day between :start and :end"),args).mappings()]
                        if rows:
                            result.append((k,name,h,report(rows,defaults()|rules)[0],all(not v[1] for v in rules.values())))
                db.close()
                return result
            return dict(selling_cards=cards)
    @app.route('/performance/selling',methods=['GET','POST'])
    @require_admin
    def selling():
        site=request.args.get('site','all')
        shift=request.args.get('shift','Both')
        if site not in ('wp','md','all') or shift not in ('Morning','Evening','Both'):abort(400)
        msg='Rule version saved.' if request.args.get('saved') else ''
        with SessionFactory() as db:
            latest,stamp,stale=db.execute(text("""select max(day),to_char(max(refreshed) at time zone 'America/New_York','YYYY-MM-DD HH24:MI'),max(refreshed)<now()-interval '9 hours' from selling_clover_v2""")).one()
            if not latest:abort(503)
            try:
                end=date.fromisoformat(request.args.get('end',latest.isoformat()))
                start=date.fromisoformat(request.args.get('start',(end-timedelta(days=27)).isoformat()))
                if start>end:abort(400)
            except ValueError:abort(400)
            scopes=[(k,name,h) for k,name in [('wp','Winter Park'),('md','Mount Dora')] if site in (k,'all') for h in ('Morning','Evening') if shift in (h,'Both')]
            action=request.form.get('ai_action')
            proposal=None
            preview={}
            instruction=request.form.get('instruction','Prezzo medio del vino per Server, bottiglie e bicchieri separati, minimo 5 unità per formato. Peso 5% per ciascun formato.')
            if request.method=='POST' and action:
                from itsdangerous import URLSafeTimedSerializer,BadSignature
                import selling_ai
                require_csrf()
                signer=URLSafeTimedSerializer(app.secret_key,salt='selling-ai-v1')
                keys=[k+'-'+h for k,_,h in scopes]
                context=[str(current_account_id()),keys,str(start),str(end)]
                try:
                    if action=='preview':
                        try:spec=selling_ai.draft(instruction,keys)
                        except ValueError:raise
                        except Exception:raise ValueError('AI service unavailable. No changes saved.')
                    elif action=='approve':
                        data=signer.loads(request.form['token'],max_age=1200)
                        if data['ctx']!=context:raise ValueError('Filters changed. Preview again.')
                        spec=data['spec']
                    else:abort(400)
                    versions={}
                    for key in keys:
                        args=dict(scope=key,start=start)
                        if action=='approve':db.execute(text("select pg_advisory_xact_lock(hashtext(:scope))"),args)
                        versions[key]=db.execute(text("select coalesce(max(id),0) from selling_rules_v1 where scope=:scope"),args).scalar()
                        old=db.execute(text("select settings from selling_rules_v1 where scope=:scope and effective<=:start order by effective desc,id desc limit 1"),args).scalar() or {}
                        preview[key]=selling_ai.apply_spec(defaults()|old,spec)
                    if action=='approve':
                        if data['versions']!=versions:raise ValueError('Rules changed. Preview again.')
                        for key,settings in preview.items():
                            db.execute(text("insert into selling_rules_v1(scope,effective,settings,actor) values(:scope,:effective,cast(:settings as jsonb),:actor)"),dict(scope=key,effective=start,settings=json.dumps(settings),actor=current_account_id()))
                        db.commit()
                        return redirect(f'/performance/selling?site={site}&shift={shift}&start={start}&end={end}&saved=1',303)
                    proposal=signer.dumps(dict(ctx=context,versions=versions,spec=spec))
                    msg='AI simulation · unsaved. The matrix below uses the proposed weights.'
                except (ValueError,BadSignature) as ex:
                    db.rollback()
                    preview={}
                    msg='Expired or invalid proposal.' if isinstance(ex,BadSignature) else str(ex)
            elif request.method=='POST':
                require_csrf()
                scope=request.form['scope']
                if scope not in [k+'-'+h for k,_,h in scopes]:abort(400)
                try:
                    params=dict(scope=scope,effective=date.fromisoformat(request.form['effective']),settings=json.dumps(configure(request.form)),actor=current_account_id())
                    db.execute(text("select pg_advisory_xact_lock(hashtext(:scope))"),params)
                    rev=db.execute(text("select coalesce(max(id),0) from selling_rules_v1 where scope=:scope"),params).scalar()
                    if str(rev)!=request.form['revision']:raise ValueError("Rule changed. Review the latest version before saving.")
                    db.execute(text("insert into selling_rules_v1(scope,effective,settings,actor) values(:scope,:effective,cast(:settings as jsonb),:actor)"),params)
                    db.commit()
                    return redirect(f'/performance/selling?site={site}&shift={shift}&start={start}&end={end}&saved=1',303)
                except ValueError as ex:
                    db.rollback()
                    msg=str(ex)
            panels=[]
            tables={}
            roster=db.execute(text("select distinct lower(company) site,person||' · '||emp person from stage_registry_roles_v1 where role_name='Server' and company in ('WP','MD')")).mappings().all()
            earlier=start-(end-start)-timedelta(days=1) if (end-start).days<start.toordinal()-1 else start
            for k,name,h in scopes:
                args=dict(site=k,shift=h,start=start,end=end,scope=k+'-'+h)
                history=db.execute(text("select id,effective,settings from selling_rules_v1 where scope=:scope order by effective desc,id desc"),args).mappings().all()
                active=next((x for x in history if x.effective<=start),None)
                rules=defaults()|(active.settings if active else {})
                args['earlier']=earlier
                raw=[dict(person=r.person,day=r.day,**with_covers(r.metrics)) for r in db.execute(text("select person,day,metrics from selling_servers_v2 where site=:site and shift=:shift and day between :earlier and :end"),args).mappings()]
                rows=[r for r in raw if r['day']>=start]
                previous=[r for r in raw if r['day']<start]
                tables.setdefault(name,[]).append(shift_matrix(rows,[x.person for x in roster if x.site==k],preview.get(args['scope'],rules),h))
                total,people=report(rows,rules)
                span=db.execute(text("select min(day),max(day) from selling_servers_v2 where site=:site"),args).one()
                reviews=insights(rows,previous,[x.person for x in roster if x.site==k],rules,bool(span[0] and earlier>=span[0] and earlier<start and end<=span[1]))
                panels.append(dict(reviews=reviews,name=name,shift=h,total=total,people=people,rules=rules,history=history,scope=args['scope'],version=active.id if active else 'preview',revision=max([x.id for x in history],default=0),span=f'Available {span[0]} – {span[1]}',basis='Current Registry Servers only'))
            return render_template('selling.html',preview=preview,proposal=proposal,instruction=instruction,matrices=[site_matrix(n,v) for n,v in tables.items()],panels=panels,earlier=earlier,previous_end=start-timedelta(days=1) if earlier<start else None,site=site,shift=shift,start=start,end=end,metrics=METRICS,message=msg,source=f'Clover through {latest} · Sync {stamp} ET',stale=stale)

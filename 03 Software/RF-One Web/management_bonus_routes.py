from datetime import date
from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from rfone_data_store.payroll_calculation import incentive_rules as svc, management_bonus as old
from rfone_data_store import models as m
from rfone_data_store.payroll_calculation.compensation_period import run_business_dates

def register_management_bonus(app, *, gate, SessionFactory, current_account, require_csrf):
    def page(mode):
        with SessionFactory() as db:
            account=current_account(db)
            if not account.is_admin:abort(403)
            endpoint='incentive_pools' if mode=='pools' else 'incentive_rules'
            model=svc.IncentivePool if mode=='pools' else svc.IncentiveRule
            sites=old.sites(db);site_names={l.id:l.name for _,l in sites}
            if not sites:abort(404)
            q=request.values.get('q','').strip();site_filter=request.values.get('site',type=int);status_filter=request.values.get('status','')
            if site_filter and site_filter not in site_names:abort(400)
            filters=dict(q=q,site=site_filter,status=status_filter)
            edit_id=request.values.get('row_id',type=int)
            row=db.get(model,edit_id) if edit_id else None
            if edit_id and not row:abort(404)
            editing=request.method=='POST' or bool(edit_id) or request.args.get('new')=='1'
            error=None
            if request.method=='POST':
                require_csrf()
                try:
                    first=date.fromisoformat(request.form.get('first',''))
                    last=date.fromisoformat(request.form['last']) if request.form.get('last') else None
                    kwargs=dict(row_id=edit_id,name=request.form.get('name'),location_id=request.form.get('location_id',type=int),
                                first=first,last=last,enabled=request.form.get('enabled')=='1',actor=account.id)
                    if mode=='pools':
                        saved=svc.save_pool(db,percentage=request.form.get('value'),**kwargs)
                    else:
                        saved=svc.save_rule(db,employee_id=request.form.get('employee_id',type=int),pool_id=request.form.get('pool_id',type=int),
                                kind=request.form.get('kind'),value=request.form.get('value'),**kwargs)
                    saved_id=saved.id;db.commit();flash('Saved. No payroll data changed.','info')
                    return redirect(url_for(endpoint,**filters,_anchor=f'row-{saved_id}'))
                except (ValueError,IntegrityError) as exc:
                    db.rollback();error=str(exc) if isinstance(exc,ValueError) else 'Concurrent edit. Reload and retry.'
            today=date.today()
            pools=list(db.scalars(select(svc.IncentivePool).order_by(svc.IncentivePool.title,svc.IncentivePool.location_id,svc.IncentivePool.valid_from.desc())))
            all_rows=pools if mode=='pools' else list(db.scalars(select(model).order_by(model.title,model.location_id,model.valid_from.desc())))
            pool_names={p.id:p.title for p in pools}
            people={p.id:p.display_name for p in old.managers(db,None,today)}
            ids={r.employee_id for r in all_rows} if mode=='rules' else set()
            if ids:
                people.update({p.id:p.display_name for p in db.scalars(select(m.Employee).where(m.Employee.id.in_(ids)))})
            rows=[]
            for r in all_rows:
                st=svc.status(r,today)
                if mode=='rules' and r.kind=='POOL_WEIGHT':
                    p=next((p for p in pools if p.id==r.pool_id),None)
                    if st=='Active' and p and svc.status(p,today)!='Active':st='Pool inactive'
                words=[r.title,site_names.get(r.location_id,''),st]
                if mode=='rules':words.extend([people.get(r.employee_id,''),pool_names.get(r.pool_id,''),svc.TYPES.get(r.kind,'')])
                if site_filter and r.location_id!=site_filter:continue
                if status_filter and st!=status_filter:continue
                if q and q.lower() not in ' '.join(words).lower():continue
                rows.append((r,st))
            if request.method=='POST':form=request.form
            else:
                form=dict(name=row.title if row else '',location_id=row.location_id if row else site_filter or sites[0][1].id,
                          value=(row.percentage if mode=='pools' else row.value) if row else '',first=row.valid_from if row else today,
                          last=(row.valid_to or '') if row else '',enabled='1' if not row or row.enabled else '0',
                          employee_id=row.employee_id if row and mode=='rules' else '',pool_id=(row.pool_id or '') if row and mode=='rules' else '',
                          kind=row.kind if row and mode=='rules' else 'POOL_WEIGHT')
            return render_template('incentive_config.html',mode=mode,endpoint=endpoint,rows=rows,total=len(all_rows),sites=sites,
                site_names=site_names,people=people,pools=pools,pool_names=pool_names,types=svc.TYPES,
                filters=filters,editing=editing,row=row,form=form,error=error,today=today)
    @app.route('/compensation/incentive-pools',methods=['GET','POST'])
    @gate
    def incentive_pools():return page('pools')
    @app.route('/compensation/incentive-rules',methods=['GET','POST'])
    @gate
    def incentive_rules():return page('rules')
    @app.route('/compensation/management-bonus')
    @gate
    def management_bonus():
        with SessionFactory() as db:
            if not current_account(db).is_admin:abort(403)
            sites=old.sites(db)
            location_id=request.args.get('location_id',type=int) or (sites[0][1].id if sites else None)
            selected=next(((e,l) for e,l in sites if l.id==location_id),None)
            if not selected:abort(404)
            entity,location=selected
            runs=list(db.scalars(select(m.CompensationPreparationRun).where(m.CompensationPreparationRun.legal_entity_id==entity)
                .order_by(m.CompensationPreparationRun.period_start.desc(),m.CompensationPreparationRun.id.desc())))
            run_id=request.args.get('run_id',type=int)
            run=next((r for r in runs if r.id==run_id),None)
            if run_id and not run:abort(404)
            result=error=None
            if run:
                try:result=svc.preview(db,location,*run_business_dates(run))
                except ValueError as e:error=str(e)
            return render_template('incentive_preview.html',sites=sites,location=location,runs=runs,run=run,result=result,error=error)

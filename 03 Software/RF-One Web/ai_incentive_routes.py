from datetime import date
from flask import abort, flash, redirect, render_template, request, session, url_for
from sqlalchemy import select
from rfone_data_store import models as m
from rfone_data_store.payroll_calculation import ai_incentive_engine as svc, management_bonus as common, incentive_rules as manual
from rfone_data_store.payroll_calculation.compensation_period import run_business_dates

def register_ai_incentives(app, *, gate, SessionFactory, current_account, require_csrf):
    @app.route('/compensation/ai-rules',methods=['GET','POST'])
    @gate
    def compensation_ai_rules():
        with SessionFactory() as db:
            actor=current_account(db)
            if not actor.is_admin:abort(403)
            sites=common.sites(db)
            site=request.values.get('location_id',type=int) or (sites[0][1].id if sites else None)
            selected=next(((entity,loc) for entity,loc in sites if loc.id==site),None)
            if selected is None:abort(404)
            entity,loc=selected
            error=None; text=request.form.get('instruction',''); draft=None
            saved=session.get('comp_ai_draft')
            versions=list(db.scalars(select(svc.AIIncentiveRule).where(svc.AIIncentiveRule.location_id==site).order_by(svc.AIIncentiveRule.valid_from.desc())))
            if request.method=='POST':
                require_csrf()
                try:
                    if request.form.get('action')=='draft':
                        session.pop('comp_ai_draft',None)
                        draft=svc.draft(text)
                        session['comp_ai_draft']={'site':site,'text':text,'spec':draft}
                    elif request.form.get('action')=='save':
                        if not saved or saved['site']!=site:raise ValueError('Create an AI draft first.')
                        first=date.fromisoformat(request.form.get('first',''))
                        manual.location_lock(db,site)
                        if any(v.valid_from==first for v in versions):raise ValueError('A version already starts on this date.')
                        db.add(svc.AIIncentiveRule(location_id=site,valid_from=first,kind='KITCHEN_REMAINDER',instruction=saved['text'],spec=svc.validate(saved['spec']),author=actor.id))
                        db.commit();session.pop('comp_ai_draft',None)
                        flash('Rule saved. No payroll amounts have changed.','info')
                        return redirect(url_for('compensation_ai_rules',location_id=site))
                except ValueError as e:db.rollback();error=str(e)
            if not text:text=svc.INITIAL_TEXT
            snapshots=list(db.scalars(select(svc.KitchenEvidence).where(svc.KitchenEvidence.location_id==site).order_by(svc.KitchenEvidence.first.desc())))
            runs=list(db.scalars(select(m.CompensationPreparationRun).where(m.CompensationPreparationRun.legal_entity_id==entity).order_by(m.CompensationPreparationRun.period_start.desc())))
            periods={(str(x.first),str(x.last)):('snapshot',x) for x in snapshots}
            for r in runs:
                f,l=run_business_dates(r);periods.setdefault((str(f),str(l)),('run',r))
            period=request.args.get('period') or (':'.join(next(iter(periods))) if periods else '')
            result=None;rule=None
            if period:
                selected=periods.get(tuple(period.split(':')))
                if not selected:abort(400)
                kind,obj=selected;f,l=map(date.fromisoformat,period.split(':'))
                rule=next((v for v in versions if v.valid_from<=f),None)
                if rule is None:result={'problems':['No rule effective for this period.']}
                elif any(f<v.valid_from<=l for v in versions):result={'problems':['Rule changes within payroll period.']}
                else:
                    try:result=svc.calculate(rule.spec,obj.payload if kind=='snapshot' else svc.evidence_for_run(db,entity,loc,obj))
                    except ValueError as exc:result={'problems':[str(exc)]}
            return render_template('ai_incentive_rules.html',sites=sites,site=site,location=loc,versions=versions,instruction=text,draft=draft,error=error,today=date.today(),periods=periods,period=period,result=result,rule=rule,roles=svc.ROLES)

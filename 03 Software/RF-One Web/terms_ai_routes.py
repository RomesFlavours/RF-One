from datetime import date
from flask import abort,flash,redirect,render_template,request,session,url_for
from sqlalchemy import select
from rfone_data_store import models as m
from rfone_data_store.payroll_calculation import terms_ai as svc,management_bonus as common

def register(app,*,gate,SessionFactory,current_account,require_csrf,roster):
    @app.route('/compensation/incentive-terms',methods=['GET','POST'])
    @gate
    def compensation_incentive_terms():
        with SessionFactory() as db:
            actor=current_account(db)
            sites=common.sites(db)
            site=request.values.get('location_id',type=int) or (sites[0][1].id if sites else None)
            match=next(((eid,loc) for eid,loc in sites if loc.id==site),None)
            if not match:abort(404)
            eid,loc=match
            people=list(db.scalars(roster(db,eid,loc,None).order_by(m.Employee.display_name,m.Employee.id)))
            names={p.id:p.display_name for p in people}
            error=None;draft=None;instruction=request.form.get('instruction','')
            if request.method=='POST':
                require_csrf()
                try:
                    action=request.form.get('action')
                    if action=='draft':
                        session.pop('comp_terms_draft',None)
                        draft=svc.interpret(instruction,[{'id':p.id,'name':p.display_name} for p in people])
                        session['comp_terms_draft']={'site':site,'instruction':instruction,**draft}
                    elif action=='save':
                        saved=session.get('comp_terms_draft')
                        if not saved or saved['site']!=site:raise ValueError('Interpret the instruction before approving it.')
                        first=date.fromisoformat(request.form.get('first',''))
                        last=date.fromisoformat(request.form['last']) if request.form.get('last') else None
                        svc.save(db,site,name=request.form.get('name','').strip(),first=first,last=last,instruction=saved['instruction'],spec=saved['spec'],actor=actor.id,allowed=names)
                        db.commit();session.pop('comp_terms_draft',None)
                        flash('Incentive rule saved. It will be evaluated during payroll preparation.','info')
                        return redirect(url_for('compensation_incentive_terms',location_id=site))
                    elif action=='end':
                        db.get(m.Location,site,with_for_update=True)
                        rule=db.get(svc.Rule,request.form.get('rule_id',type=int),with_for_update=True)
                        end=date.fromisoformat(request.form.get('last',''))
                        if not rule or rule.location_id!=site:abort(404)
                        if end<max(rule.valid_from,date.today()) or rule.valid_to and end>rule.valid_to:raise ValueError('End date cannot change past validity or extend a closed version.')
                        rule.valid_to=end;db.commit()
                        return redirect(url_for('compensation_incentive_terms',location_id=site))
                    else:abort(400)
                except ValueError as exc:db.rollback();error=str(exc)
            saved=session.get('comp_terms_draft')
            if not draft and saved and saved['site']==site:
                draft={'name':saved['name'],'spec':saved['spec']};instruction=saved['instruction']
            rules=list(db.scalars(select(svc.Rule).where(svc.Rule.location_id==site).order_by(svc.Rule.name,svc.Rule.valid_from.desc())))
            return render_template('compensation_incentive_terms.html',sites=sites,site=site,loc=loc,rules=rules,draft=draft,instruction=instruction,error=error,names=names,today=date.today(),roles=svc.kitchen.ROLES)

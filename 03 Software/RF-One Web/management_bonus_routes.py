from datetime import date
from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from rfone_data_store.payroll_calculation import management_bonus as svc
from rfone_data_store import models as m
from rfone_data_store.payroll_calculation.compensation_period import run_business_dates

def register_management_bonus(app, *, gate, SessionFactory, current_account, require_csrf):
    @app.route('/compensation/management-bonus', methods=['GET','POST'])
    @gate
    def management_bonus():
        with SessionFactory() as db:
            account = current_account(db)
            # Economic configuration is privileged, not inherited from a manager's Registry role.
            if not account.is_admin:
                abort(403)
            sites = svc.sites(db)
            location_id = request.values.get('location_id', type=int)
            if location_id is None and sites:
                location_id = sites[0][1].id
            selected = next(((e,l) for e,l in sites if l.id==location_id),None)
            if not selected:
                abort(404)
            entity_id,location=selected
            runs=list(db.scalars(select(m.CompensationPreparationRun).where(m.CompensationPreparationRun.legal_entity_id==entity_id)
                                 .order_by(m.CompensationPreparationRun.period_start.desc(),m.CompensationPreparationRun.id.desc())))
            run_id=request.values.get('run_id',type=int)
            run=next((r for r in runs if r.id==run_id),None)
            if run_id and not run:
                abort(404)
            try:
                effective=date.fromisoformat(request.values.get('effective') or (run_business_dates(run)[0] if run else date.today()).isoformat())
            except ValueError:
                abort(400)
            if request.method=='POST':
                require_csrf()
                try:
                    svc.save_rule(db,location_id=location_id,entity_id=entity_id,effective=effective,
                                  percentage=request.form.get('percentage',''),actor=account.id,
                                  weights={k[7:]:v for k,v in request.form.items() if k.startswith('weight_')})
                    db.commit()
                    flash('Management bonus rule saved. No payroll data changed.','info')
                except (ValueError,IntegrityError) as exc:
                    db.rollback()
                    flash(str(exc) if isinstance(exc,ValueError) else 'Rule changed concurrently. Reload and retry.','error')
                return redirect(url_for('management_bonus',location_id=location_id,effective=effective.isoformat(),run_id=run_id))
            rule=svc.rule_for(db,location_id,effective)
            managers=svc.managers(db,entity_id,effective)
            result=error=None
            if run:
                try:
                    first,last=run_business_dates(run)
                    result=svc.calculate(db,entity_id=entity_id,location=location,first=first,last=last)
                except ValueError as exc:
                    error=str(exc)
            return render_template('management_bonus.html', sites=sites,location=location, effective=effective,
                    rule=rule,managers=managers,runs=runs,run=run,result=result,error=error)

"""Apply to staging image only, keeping the active Tips and app versions."""
from pathlib import Path
root=Path('/app/RF-One Data Store/rfone_data_store/tips')
calc=root/'calculation_run_service.py'
s=calc.read_text()
hook='    run.state = m.TIPS_RUN_STATE_FINAL\n    session.flush()'
assert s.count(hook)==2
calc.write_text(s.replace(hook,hook+'''
    import os
    if os.getenv("RFONE_TREASURY_ENABLED")=="1" and os.getenv("RFONE_STAGING_MODE"):
        from tip_batches import finalized
        finalized(session,run.id)'''))
p=root/'payment_cycle_service.py'
s=p.read_text()
for fn in ['start_payment_cycle','approve_and_pay_cycle','retry_instruction']:
 a=s.index('def '+fn+'(')
 z=s.index('\n',s.index(':',s.index(') ->',a)))
 s=s[:z]+'''
    import os
    if os.getenv("RFONE_TREASURY_ENABLED")=="1" and os.getenv("RFONE_STAGING_MODE"):
        raise ValueError("Tips payments are handled by Treasury in staging.")'''+s[z:]
p.write_text(s)
p=Path("tips_validation_routes.py")
s=p.read_text()
hook='            run = report["run"]'
assert hook in s
s=s.replace(hook,hook+'''
            import tip_batches
            batch_rows=tip_batches.view(db,run.id) if tip_batches.enabled() else []''').replace('report=report, run=run,','report=report, run=run, batches=batch_rows, treasury_view=False,')
hook='            run, reason = run_svc.validate_run('
assert hook in s
s=s.replace(hook,'''            if request.form.get("decision")=="RESUBMIT":
                import tip_batches
                from uuid import UUID
                if not tip_batches.enabled() or not account:
                    abort(403)
                try:
                    tip_batches.finalized(db,run_id,UUID(request.form.get("replace","")),account.id)
                    db.commit()
                except ValueError as err:
                    abort(409,str(err))
                return redirect(url_for("tips_validation_run",run_id=run_id))
'''+hook)
p.write_text(s+'\nfrom flask import request, abort\n')
p=Path('templates/tips_validation_run.html')
s=p.read_text()
assert '{% endblock' in s
i=s.rindex('{% endblock')
p.write_text(s[:i]+"""{% if batches %}{% include 'tip_list.html' %}{% endif %}"""+s[i:])
p=Path("staging_guard.py")
p.write_text(p.read_text()+'''
_before_tip_batches=allowed_path
def allowed_path(path,method):
    import os,re
    if (os.getenv("RFONE_TREASURY_ENABLED")=="1" and os.getenv("RFONE_STAGING_MODE")
        and os.getenv("RFONE_STAGING_DB_HOST")):
        if method=="GET" and re.fullmatch(r"/tips/runs(?:/[0-9]+)?",path):
            return True
        if method=="POST" and re.fullmatch(r"/tips/runs/[0-9]+/validate",path):
            return True
    return _before_tip_batches(path,method)
''')

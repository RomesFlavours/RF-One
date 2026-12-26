import sqlite3,json,sys
d=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True);d.row_factory=sqlite3.Row
for t in ('employees','candidate_persons','payroll_provider_employee_identities','employee_payroll_results','payroll_import_runs','payroll_runs','employee_assignments'):
 if d.execute("select 1 from sqlite_master where type='table' and name=?",(t,)).fetchone():
  n=d.execute('select count(*) from "'+t+'"').fetchone()[0]
  print('TABLE_COUNT',t,n)
if d.execute("select 1 from sqlite_master where type='table' and name='candidate_persons'").fetchone():
 print('CANDIDATE_FOSTER_MATCHES',json.dumps([dict(x) for x in d.execute("select id,full_name,restaurant_id from candidate_persons where upper(full_name) like '%FOST%' limit 12")]))
for f in d.execute("select id,filename,summary,parsed_json from bank_enrichment_files where kind='adp'"):
 x=json.loads(f['parsed_json'] or '{}')
 print('ADP_FILE',json.dumps({'id':f['id'],'filename':f['filename'],'summary':f['summary'],'keys':sorted(x.keys()),'types':{k:type(v).__name__ for k,v in x.items()},'lengths':{k:len(v) for k,v in x.items() if isinstance(v,(list,dict))}},default=str))
 # Determine whether the file contains detailed employee pay roster information.
 for key,v in x.items():
  if isinstance(v,list) and v:
   sample=v[0]
   print('ADP_COLLECTION_SCHEMA',json.dumps({'id':f['id'],'key':key,'entry_keys':sorted(sample.keys()) if isinstance(sample,dict) else type(sample).__name__},default=str))

"""Read-only check of Fosterr King's historical Registry and ADP evidence."""
import sqlite3,json,sys
d=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True);d.row_factory=sqlite3.Row
tables={r['name'] for r in d.execute("select name from sqlite_master where type='table'")}
def rows(q,p=()):
    return [dict(x) for x in d.execute(q,p)]
names=['FOST','KING']
emps=rows("""select id,display_name,active,location_id,source_system_id,source_employee_id
 from employees where upper(display_name) like '%FOST%' or upper(display_name) like '%KING%'
 order by display_name""")
selected=[r for r in emps if 'FOST' in (r['display_name'] or '').upper() or ('KING' in (r['display_name'] or '').upper() and len(emps)<30)]
print("REGISTRY_MATCHES",json.dumps(selected[:20],default=str))
ids=[r['id'] for r in selected if 'FOST' in (r['display_name'] or '').upper()]
if ids:
 marks=','.join(['?']*len(ids))
 if 'employee_assignments' in tables:
  print("REGISTRY_ASSIGNMENTS",json.dumps(rows("select employee_id,restaurant_id,valid_from,valid_to,assignment_source from employee_assignments where employee_id in ("+marks+")",ids),default=str))
 if 'employee_compensation_terms' in tables:
  print("COMPENSATION_TERMS",json.dumps(rows("select employee_id,legal_entity_id,compensation_basis,valid_from,valid_to,source_note from employee_compensation_terms where employee_id in ("+marks+")",ids),default=str))
 if 'payroll_provider_employee_identities' in tables:
  print("ADP_IDENTITIES_BY_EMPLOYEE",json.dumps(rows("select employee_id,source_system_id,restaurant_id,mapping_status,external_display_reference from payroll_provider_employee_identities where employee_id in ("+marks+")",ids),default=str))
 if 'employee_payroll_results' in tables:
  print("PAYROLL_RESULTS",json.dumps(rows("select employee_id,payroll_run_id,source_pay_frequency_label,review_status from employee_payroll_results where employee_id in ("+marks+") limit 40",ids),default=str))
print("ADP_IDENTITIES_BY_NAME",json.dumps(rows("select employee_id,source_system_id,restaurant_id,mapping_status,external_display_reference from payroll_provider_employee_identities where upper(coalesce(external_display_reference,'')) like '%FOST%' limit 20"),default=str))
if 'payroll_import_runs' in tables:
 print("PAYROLL_IMPORT_SUMMARY",json.dumps(rows("select id,restaurant_id,source_system_id,payroll_run_id,status,employees_represented_count,unresolved_employee_count,source_file_name from payroll_import_runs order by id desc limit 18"),default=str))
if 'payroll_runs' in tables:
 print("PAYROLL_DATE_COVERAGE",json.dumps(rows("select source_system_id,count(*) as n,min(pay_date) as first_pay,max(pay_date) as last_pay from payroll_runs group by source_system_id"),default=str))
if 'bank_enrichment_files' in tables:
 print("BANK_ADP_ENRICHMENTS",json.dumps(rows("select id,filename,summary,created_at from bank_enrichment_files where kind='adp'"),default=str))
for t in sorted(tables):
 if t in ['people','persons','registry_people','registry_persons','candidate_persons','employment_relationships','employee_identity_links']:
  print("POSSIBLE_PERSON_TABLE",t,[x[1] for x in d.execute('pragma table_info("'+t+'")')])

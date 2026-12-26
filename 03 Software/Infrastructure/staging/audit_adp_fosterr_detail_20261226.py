import sqlite3,json,sys,re
d=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True);d.row_factory=sqlite3.Row
for f in d.execute("select id,filename,parsed_json from bank_enrichment_files where kind='adp'"):
 p=json.loads(f['parsed_json']);lines=p.get('lines',[])
 names=sorted({re.sub(r'\\s+',' ',str(x.get('name') or '').upper()).strip() for x in lines if x.get('name')})
 matches=[{'name':x.get('name'),'date':x.get('check_date'),'row':x.get('source_row')} for x in lines if 'FOST' in str(x.get('name') or '').upper() or 'KING' in str(x.get('name') or '').upper()]
 dates=sorted({str(x.get('check_date')) for x in lines if x.get('check_date')})
 print('ADP_COVERAGE',json.dumps({'id':f['id'],'filename':f['filename'],'period_from':p.get('period_from'),'period_to':p.get('period_to'),'check_date_first':dates[0] if dates else None,'check_date_last':dates[-1] if dates else None,'count_lines':len(lines),'distinct_names':len(names),'foster_king_matches':matches[:14]}))

from pathlib import Path
import re
from shutil import copyfile
root=Path('/srv/bank/app/RF-One Web')
src=Path(__file__).parent
assert root.is_dir()
# Apply exact context hunks, no fuzzy matching or unrelated overwrites.
lines=(src/'adp.patch').read_text().splitlines(keepends=True)
i=0
while i<len(lines):
    assert lines[i].startswith('--- a/')
    rel=lines[i][6:].strip();i+=1
    assert lines[i].strip()=='+++ b/'+rel;i+=1
    p=root/rel; s=p.read_text()
    while i<len(lines) and lines[i].startswith('@@ '):
        i+=1;old=[];new=[]
        while i<len(lines) and not lines[i].startswith(('@@ ','--- a/')):
            ln=lines[i];i+=1
            assert ln[0] in ' +-'
            if ln[0]!='+':old.append(ln[1:])
            if ln[0]!='-':new.append(ln[1:])
        old=''.join(old);new=''.join(new)
        assert s.count(old)==1, f'Unexpected production Bank context: {rel}'
        s=s.replace(old,new,1)
    p.write_text(s)
copyfile(src/'bank_compensation_adp.py', root/'bank_compensation_adp.py')
p=root/'bank_enrichment_routes.py'; t=p.read_text()
old="saved=saved,token=token,valid=len(valid))"
assert t.count(old)==1
t=t.replace(old,"saved=saved,token=token,valid=len(valid), compensation_url=__import__('os').environ.get('BANK_PRODUCTION_WEB_URL','').rstrip('/')+'/compensation/adp')")
p.write_text(t)
p=root/'templates/bank_enrichments.html'; t=p.read_text()
assert t.count('href="/compensation/adp"')==1
p.write_text(t.replace('href="/compensation/adp"','href="{{ compensation_url }}"'))

for f in ['bank_movements.py','bank_enrichment_routes.py','bank_compensation_adp.py']:
    p=root/f;compile(p.read_text(),str(p),'exec')
assert "WHERE f.kind!='adp'" in (root/'bank_movements.py').read_text()
assert "WHERE kind!='adp'" in (root/'bank_enrichment_routes.py').read_text()
assert "if kind=='adp': raise ValueError" in (root/'bank_enrichment_routes.py').read_text()
print('BANK_ADP_SOURCE_CHECK_PASS')

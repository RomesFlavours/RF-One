from pathlib import Path
p = Path("staging_hub.py")
t = p.read_text()
anchor = 'SAFE_EXACT.update({"/staging", "/myrf/staging"})'
assert t.count(anchor)==1
p.write_text(t.replace(anchor,anchor+chr(10)+'    SAFE_EXACT.add("/performance")'))

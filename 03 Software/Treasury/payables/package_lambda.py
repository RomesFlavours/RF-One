from pathlib import Path
from zipfile import ZipFile,ZIP_DEFLATED
with ZipFile('returns.zip','w',ZIP_DEFLATED) as z:
 s=Path("payables.py").read_text()
 z.writestr("payables.py","from collections import Counter\nfrom datetime import datetime\nfrom zoneinfo import ZoneInfo\nfrom bank_projection import key\n"+s[s.index('def today'):s.index('def allowed')]+s[s.index('def start'):s.index('def cents')])
 z.write('bank_projection.py')
 z.write('returns.py')
 z.writestr("publish_returns.py",Path('publish_returns.py').read_text().replace('from native_returns import BUCKET,PREFIX',"""BUCKET='rfone-staging-build-418674484214-us-east-1'
PREFIX='treasury-uat/returns/'"""))

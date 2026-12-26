"""Regression: RF Bank production shell and How works on a disposable DB clone."""
from __future__ import annotations
import shutil, tempfile, sys
from pathlib import Path
from production_bank_server import build_app
from production_bank_sso import AuthorizedBankUser, issue

SECRET="bank-shell-synthetic-test-secret-20261226-123456789abcdefghijklmnopqrstuvwxyz"

class Store:
    def __init__(self,src):
        self.src=Path(src)
        self.saved=0
    def download(self,dst):
        shutil.copyfile(self.src,dst)
        return '"synthetic-etag"'
    def save(self,src,etag):
        assert Path(src).stat().st_size>20_000_000
        self.saved+=1
        return '"synthetic-etag-'+str(self.saved)+'"'
    def keep_history(self,label):
        return "synthetic"

def test(path):
    with tempfile.TemporaryDirectory() as data:
        app=build_app(store=Store(path),data_dir=Path(data),
                      flask_secret=SECRET,sso_secret=SECRET,
                      world_url="https://rfone.romesflavours.com")
        app.testing=True
        client=app.test_client()
        token=issue(SECRET,AuthorizedBankUser("bank-ui-smoke-user","Bank UI",1800,True,True))
        login=client.post("/sso/launch",data={"ticket":token})
        assert login.status_code==303,(login.status_code,login.data[:200])
        mov=client.get("/bank/movimenti")
        assert mov.status_code==200,(mov.status_code,mov.data[:200])
        html=mov.get_data(as_text=True)
        assert 'href="https://rfone.romesflavours.com/"' in html
        assert 'How works' in html
        assert 'rfbank.movimenti.compactHeader.v3' in html
        assert 'compact(false);' in html
        assert 'height:76px;' in html
        how=client.get("/bank/instructions")
        assert how.status_code==200,(how.status_code,how.data[:200])
        explanation=how.get_data(as_text=True)
        assert 'How works' in explanation
        assert 'Consolida Bank' in explanation
        assert 'WHO' in explanation and 'WHY' in explanation
        assert 'Torna a Movimenti' in explanation
        print("BANK_RFONE_BRAND_AND_HOW_WORKS_E2E_PASS",{
            "sso":login.status_code,"movimenti":mov.status_code,
            "how_works":how.status_code,"global_home_correct":True,
            "header_expanded_by_default":True
        })

if __name__=="__main__":
    test(sys.argv[1])

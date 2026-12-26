"""Full isolated Bank production SSO handoff test on disposable staging data.

No production credentials, S3 writes, or app changes. A fake store is used.
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from production_bank_server import build_app
from production_bank_sso import AuthorizedBankUser, issue


SECRET = "synthetic-only-for-production-bank-sso-integration-tests-123456789"


class FakeS3Store:
    def __init__(self, path: Path):
        self.path = path
        self.saves = 0
    def download(self, dest: Path):
        shutil.copyfile(self.path, dest)
        return '"synthetic-etag"'
    def save(self, src: Path, if_match: str):
        assert src.exists() and src.stat().st_size > 20_000_000
        self.saves += 1
        return f'"synthetic-etag-{self.saves}"'
    def keep_history(self, label):
        return 'synthetic-rollback-copy'


def main(path):
    with tempfile.TemporaryDirectory() as data:
        store = FakeS3Store(Path(path))
        app = build_app(
            store=store, data_dir=Path(data),
            flask_secret=SECRET, sso_secret=SECRET,
            world_url="https://rfone.romesflavours.com")
        app.testing = True
        client = app.test_client()
        health = client.get('/health')
        assert health.status_code == 200, health.status_code
        anonymous = client.get('/bank/movimenti')
        assert anonymous.status_code in (302, 303),anonymous.status_code
        assert "/bank/launch" in anonymous.headers["Location"],anonymous.headers
        wrong = client.get('/sso/launch')
        assert wrong.status_code == 405
        ticket = issue(SECRET, AuthorizedBankUser(
            username="bank-production-login-fixture",
            display_name="Bank Test User",
            source_account_id=1700,
            bank_enabled=True,
            account_active=True))
        signed = client.post('/sso/launch', data={"ticket":ticket})
        assert signed.status_code == 303,(signed.status_code,signed.data[:500])
        assert signed.headers["Location"].endswith("/bank/movimenti")
        # Session binding must survive the redirect and read Bank staging data.
        verified = client.get('/bank/movimenti')
        assert verified.status_code == 200,(verified.status_code,verified.data[:500])
        replay = client.post('/sso/launch', data={"ticket":ticket})
        assert replay.status_code == 403,replay.status_code
        assert store.saves >= 1, store.saves
        print("BANK_PRODUCTION_SSO_E2E_CLONED_DATA_PASS", {
            "health":health.status_code,"anonymous":anonymous.status_code,
            "sso":signed.status_code,"movimenti":verified.status_code,
            "replay_denied":replay.status_code,
            "state_checkpoints":store.saves})
if __name__ == "__main__":
    import sys
    main(sys.argv[1])

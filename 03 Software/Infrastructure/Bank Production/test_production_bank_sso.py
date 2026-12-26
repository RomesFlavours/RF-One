"""Production RF Bank SSO security regression, no real credentials or accounts."""
import sqlite3
from production_bank_sso import (
    AuthorizedBankUser, issue, verify, consume, ISSUER,
)

def run():
    secret = "synthetic-unit-test-secret-never-used-in-deployment-1234567890"
    user = AuthorizedBankUser(
        username="p-bank-user",
        display_name="Bank Owner",
        source_account_id=77,
        bank_enabled=True,
        account_active=True,
    )
    ticket = issue(secret, user)
    parsed = verify(secret, ticket)
    assert parsed.username == "p-bank-user"
    assert parsed.source_account_id == 77
    assert ISSUER == "rfone-production-web"
    db = sqlite3.connect(":memory:")
    matched = consume(db, secret, ticket)
    assert matched == parsed
    assert db.execute("SELECT count(*) FROM production_bank_used_tickets").fetchone()[0] == 1
    try:
        consume(db, secret, ticket)
        raise AssertionError("SSO replay accepted")
    except PermissionError:
        pass
    for invalid in [
        AuthorizedBankUser("stage-admin", "Staging", 1, True, True),
        AuthorizedBankUser("p-bank-user", "Disabled", 77, False, True),
        AuthorizedBankUser("p-bank-user", "Disabled", 77, True, False),
    ]:
        try:
            issue(secret, invalid)
            raise AssertionError("Invalid Bank SSO origin authorized")
        except PermissionError:
            pass
    try:
        verify("another-synthetic-secret-12345678901234567890", ticket)
        raise AssertionError("Wrong issuer signing secret accepted")
    except PermissionError:
        pass
    print("BANK_PRODUCTION_SSO_REPLAY_AND_PERMISSION_PASS")

if __name__ == "__main__":
    run()

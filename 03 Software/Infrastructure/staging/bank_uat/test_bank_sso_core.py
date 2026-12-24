import sqlite3
import pytest
from bank_sso_core import AuthorizedOwner, consume, issue, verify

SECRET = 'staging-only-unit-test-key-not-production-123456'
OWNER = AuthorizedOwner('stage-view-owner', True, True, True)


def test_launch_and_one_time_use():
    db=sqlite3.connect(':memory:')
    ticket=issue(SECRET, OWNER)
    assert verify(SECRET, ticket, OWNER.username)['sub']==OWNER.username
    assert consume(db, SECRET, ticket, OWNER.username) == OWNER.username
    with pytest.raises(PermissionError):
        consume(db, SECRET, ticket, OWNER.username)


@pytest.mark.parametrize('owner',[
    AuthorizedOwner('stage-manager', False, True, True),
    AuthorizedOwner('stage-view-owner', True, False, True),
    AuthorizedOwner('stage-view-owner', True, True, False),
    AuthorizedOwner('production-owner', True, True, True),
])
def test_reject_non_owner_or_wrong_environment(owner):
    with pytest.raises(PermissionError):
        issue(SECRET,owner)


def test_reject_wrong_identity_and_tampering():
    token=issue(SECRET,OWNER)
    with pytest.raises(PermissionError):
        verify(SECRET,token,'stage-manager')
    with pytest.raises(PermissionError):
        verify(SECRET,token+'x',OWNER.username)


def test_nonce_not_stored_in_cleartext():
    db=sqlite3.connect(':memory:')
    token=issue(SECRET,OWNER)
    payload=verify(SECRET,token,OWNER.username)
    consume(db,SECRET,token,OWNER.username)
    assert db.execute('select count(*) from stage_bank_used_tickets').fetchone()[0]==1
    assert payload['nonce'] not in str(db.execute('select * from stage_bank_used_tickets').fetchall())

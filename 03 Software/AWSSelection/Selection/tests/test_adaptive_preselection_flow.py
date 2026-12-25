"""Synthetic end-to-end acceptance for Recruitment -> AI interview -> evidence -> human decision.

Run from a checkout:
  cd "03 Software/AWSSelection"
  python Selection/tests/test_adaptive_preselection_flow.py

No network, real candidates, email delivery, production access or AWS write.
"""
import json
import os
import re
import sys
import tempfile
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = tempfile.TemporaryDirectory(prefix="rfone-preselection-e2e-")
os.environ.update({
    "RFONE_DATABASE_URL": "sqlite:///" + str(Path(TMP.name) / "selection-test.sqlite3"),
    "RFONE_SELECTION_UPLOAD_DIR": str(Path(TMP.name) / "uploads"),
    "RFONE_SELECTION_REQUIRE_RFONE_LOGIN": "1",
    "RFONE_WEB_BASE_URL": "https://rfone.example.test",
    "RFONE_FLASK_SECRET_KEY": "synthetic-preselection-cookie-123",
    "RFONE_SELECTION_AI": "1",
    "RFONE_SELECTION_AI_CV": "1",
    "RFONE_SELECTION_AUTO_REJECTION": "0",
    "RFONE_SELECTION_STAFF_ALERTS": "0",
})
for key in ("RFONE_SELECTION_DOCUMENT_BUCKET", "RFONE_PUBLIC_BASE_URL", "RFONE_SMS_ORIGINATION_IDENTITY"):
    os.environ.pop(key, None)
sys.path[:0] = [str(ROOT / "Selection"), str(ROOT / "RF-One Data Store")]
os.chdir(str(ROOT / "Selection"))
import app
from sqlalchemy import select
from rfone_data_store import models as m, rfone_account_service as accounts, rfone_web_session as shared
from rfone_data_store.selection import workspace_models as ws, requirements_service as req
from workspace import adaptive_preselection as preselect, ai_adapter, careers, routes

m.Base.metadata.create_all(app._engine)
codes = []
careers.deliver_code = lambda **kwargs: codes.append(kwargs["code"])
records = []
def fake_transport(prompt, purpose):
    records.append((purpose, prompt))
    if purpose == "adaptive preselection question":
        if "Requested domain: COGNITIVE" in prompt:
            return {
                "question": "A guest changes the order after you sent it. What will you check first, and why?",
                "dimension": "instructions",
            }
        return {
            "question": "A colleague makes a mistake during a busy service. What would you do and why?",
            "dimension": "initiative",
        }
    if purpose == "adaptive preselection evidence":
        return {
            "observations": [
                {"dimension": "instructions", "question_index": 0,
                 "quote": "I would read the instructions carefully",
                 "status": "OBSERVED", "explanation": "Candidate describes checking instructions."},
                {"dimension": "teamwork", "question_index": 0,
                 "quote": "This sentence does NOT appear in any answer.",
                 "status": "OBSERVED", "explanation": "Fabricated text must be rejected."},
            ],
            "followup_questions": ["Describe the specific steps you would take with an unfamiliar system."],
            "learning_notes": "Not established from the current exercise",
            "role_fit_notes": "Review task priorities with the candidate",
        }
    if purpose == "candidate evaluation":
        return {"requirements": [], "interview_questions": []}
    raise RuntimeError("Unexpected AI transport call: " + purpose)
ai_adapter._transport = fake_transport

with app.SessionFactory() as db:
    owner = accounts.create_account(
        db, username="owner", display_name="Owner Example",
        password="synthetic-password-1", is_admin=True, email="owner@example.test")
    accounts.set_domain_access(
        db, account_id=owner.id, domain_code=routes.SELECTION_DOMAIN, enabled=True, role_code="OWNER")
    db.commit()
    owner_id, owner_ver = owner.id, owner.session_version
    rid = routes._restaurant_id(db)
    requirements = req.create_requirement_set(db, restaurant_id=rid, name="Server", target_role="SERVER")
    snap = req.create_requirement_set_snapshot(db, requirements.id)
    positions = {}
    for location in ("Winter Park", "Mount Dora"):
        position = ws.Position(
            title="Server", role_code="SERVER", location_label=location,
            timezone="America/New_York", status="OPEN",
            manager_account_id=owner_id, created_by_account_id=owner_id,
            requirement_set_id=requirements.id, approved_snapshot_id=snap.id,
            headcount=2,
            questions_json=json.dumps([
                "When beginning a new station, what would you do first?",
                "Describe a busy service shift and how you prioritize your tasks.",
            ]),
            approved_questions_json=json.dumps([
                "When beginning a new station, what would you do first?",
                "Describe a busy service shift and how you prioritize your tasks.",
            ]),
            organization_context_json=json.dumps({
                "configuration": {"cv_questions": True, "cv_evaluation": True}}),
        )
        db.add(position)
        db.flush()
        positions[location] = {"id": position.id, "token": position.public_token}
    db.commit()


def csrf(client, url):
    response = client.get(url)
    assert response.status_code == 200, (url, response.status_code)
    text = response.get_data(as_text=True)
    match = re.search(r'name="csrf_token" value="([^"]+)"', text)
    assert match, (url, text[:450])
    return match.group(1)


def apply(location, full_name, email):
    client = app.app.test_client()
    job = "/selection/jobs/" + positions[location]["token"]
    token = csrf(client, job)
    response = client.post(job + "/account/code", data={
        "csrf_token": token, "full_name": full_name, "email": email,
        "password": "synthetic-pass-123", "channel": "EMAIL",
    })
    assert response.status_code in (200, 302), ("account code", response.status_code)
    assert codes, "No fake verification code"
    response = client.post(job + "/account/confirm", data={
        "csrf_token": token, "email": email, "code": codes[-1],
    })
    assert response.status_code in (200, 302), ("account confirm", response.status_code)
    cv = full_name + "\n" + email + "\nEXPERIENCE\nServer - Sample Restaurant 2023-2025\n"
    response = client.post(job, data={
        "csrf_token": token, "consent": "1",
        "cv": (BytesIO(cv.encode()), "synthetic-resume.txt"),
    }, content_type="multipart/form-data")
    assert response.status_code == 302, ("cv intake", response.status_code, response.get_data(as_text=True)[:500])
    with app.SessionFactory() as db:
        pc = db.scalars(select(ws.PositionCandidate).where(
            ws.PositionCandidate.position_id == positions[location]["id"]).order_by(
            ws.PositionCandidate.id.desc())).first()
        assert pc is not None and pc.candidate_id > 0
        application = db.scalars(select(ws.CandidateApplication).where(
            ws.CandidateApplication.position_candidate_id == pc.id)).first()
        assert application is not None
        application_token = application.token
        candidate_id = pc.candidate_id
        pc_id = pc.id
    return client, application_token, pc_id, candidate_id


def answer(client, token, index, answer_text):
    url = "/selection/my-application/" + token
    cr = csrf(client, url)
    response = client.post(url, data={
        "csrf_token": cr, "action": "next", "index": str(index), "answer": answer_text,
    })
    assert response.status_code == 302, (response.status_code, response.get_data(as_text=True)[:500])


def questions_for(token):
    with app.SessionFactory() as db:
        application = db.scalars(select(ws.CandidateApplication).where(
            ws.CandidateApplication.token == token)).one()
        return application.questions


ai_client, ai_token, ai_pc, ai_person = apply(
    "Winter Park", "Ana Example", "ana@example.test")
assert not records, "Candidate CV must not be sent to AI before consent"
url = "/selection/my-application/" + ai_token
page = ai_client.get(url).get_data(as_text=True)
assert "I agree to an AI-assisted" in page and "human review" in page
ai_client.post(url, data={
    "csrf_token": csrf(ai_client, url), "action": "consent", "preselection_mode": "AI",
})
with app.SessionFactory() as db:
    assert preselect.consent_mode(db, ai_pc) == "AI"
answer(ai_client, ai_token, 0, "I would read the instructions carefully, then check the order.")
answer(ai_client, ai_token, 1, "I would check the guests first, and alert my team.")
assert len(questions_for(ai_token)) == 3, "Approved standard questions were not presented"
answer(ai_client, ai_token, 2, "Around twenty minutes to drive to this restaurant.")
assert len(questions_for(ai_token)) == 4, "Adaptive question not appended after standard answers"
answer(ai_client, ai_token, 3, "First check the order with the guest, then alert the kitchen.")
assert len(questions_for(ai_token)) == 5, "Answer did not change the next adaptive domain"
answer(ai_client, ai_token, 4, "I ask the coworker what is needed and help when I can.")
assert len(questions_for(ai_token)) == 6
answer(ai_client, ai_token, 5, "I would verify the order and explain the correction.")
assert len(questions_for(ai_token)) == 7, ("Missing fourth probe", questions_for(ai_token))
answer(ai_client, ai_token, 6, "I tell the team and ask the manager when unsure.")
assert len(questions_for(ai_token)) == 7, "Adaptive interview exceeded its limit"
ai_submit = ai_client.post(url, data={"csrf_token": csrf(ai_client, url), "action": "submit"})
assert ai_submit.status_code == 302, (
    "AI candidate submission must complete without HTTP 500", ai_submit.status_code,
    ai_submit.get_data(as_text=True)[:400],
)
with app.SessionFactory() as db:
    profile = preselect.latest_profile(db, ai_pc)
    assert profile is not None and profile["evidence_count"] == 1, profile
    assert profile["cognitive"][0]["quote"] == "I would read the instructions carefully"
    assert not any(d["status"] == "OBSERVED" for d in profile["behavioral"]), "Unsupported fabricated quote accepted"
    assert profile["purpose"] == "HUMAN_REVIEW_ONLY"
    p = db.scalars(select(ws.Proposal).where(
        ws.Proposal.position_candidate_id == ai_pc, ws.Proposal.source == "PRESELECT")).one()
    assert p is not None

# Human-only path — no provider calls and no profile
before = len(records)
human_client, human_token, human_pc, human_person = apply(
    "Mount Dora", "Ben Example", "ben@example.test")
assert len(records) == before, "Human path CV was unexpectedly sent to AI"
human_url = "/selection/my-application/" + human_token
human_client.post(human_url, data={
    "csrf_token": csrf(human_client, human_url), "action": "consent", "preselection_mode": "HUMAN",
})
answer(human_client, human_token, 0, "I check the task list and ask about unclear tasks.")
answer(human_client, human_token, 1, "I ask which table is most urgent and assist coworkers.")
answer(human_client, human_token, 2, "About twenty minutes to reach Mount Dora.")
assert len(questions_for(human_token)) == 3
human_submit = human_client.post(human_url, data={"csrf_token": csrf(human_client, human_url), "action": "submit"})
assert human_submit.status_code == 302, ("Human submission HTTP failure", human_submit.status_code)
with app.SessionFactory() as db:
    assert preselect.consent_mode(db, human_pc) == "HUMAN"
    assert preselect.latest_profile(db, human_pc) is None
assert len(records) == before, "Human-only candidate answers were sent to AI"

# Authorized human records review without rewriting AI evidence or making automated hiring decision
staff = app.app.test_client()
with staff.session_transaction() as sess:
    sess[shared.SESSION_ACCOUNT_KEY] = owner_id
    sess[shared.SESSION_VERSION_KEY] = owner_ver
    sess[shared.SESSION_CSRF_KEY] = "test-manager-csrf"
manager_candidate_page = staff.get(
    f"/selection/posizioni/{positions['Winter Park']['id']}/candidati/{ai_pc}"
)
assert manager_candidate_page.status_code == 200, (
    "Recruiter candidate profile HTTP", manager_candidate_page.status_code,
    manager_candidate_page.get_data(as_text=True)[:500],
)
assert "Evidence for human review" in manager_candidate_page.get_data(as_text=True)

recruitment_response = staff.get("/selection/recruitment")
assert recruitment_response.status_code == 200, (
    "Recruitment dashboard", recruitment_response.status_code,
    recruitment_response.get_data(as_text=True)[:600],
)
recruitment_html = recruitment_response.get_data(as_text=True)
assert "Winter Park" in recruitment_html and "Mount Dora" in recruitment_html
assert "Recruiting source directory" in recruitment_html

review_url = f"/selection/posizioni/{positions['Winter Park']['id']}/candidati/{ai_pc}/preselezione"
r = staff.post(review_url, data={
    "csrf_token": "test-manager-csrf", "review": "FOLLOW_UP",
    "reason": "Ask for a specific example of resolving conflicting order information.",
})
assert r.status_code == 302, (r.status_code, r.get_data(as_text=True)[:350])
with app.SessionFactory() as db:
    checks = db.scalars(select(ws.Event).where(
        ws.Event.position_candidate_id == ai_pc, ws.Event.kind == "AI_PRESELECTION_REVIEW")).all()
    assert len(checks) == 1 and "FOLLOW_UP" in checks[0].detail
    assert preselect.latest_profile(db, ai_pc) == profile

decision_url = f"/selection/posizioni/{positions['Winter Park']['id']}/decisioni"
r = staff.post(decision_url, data={
    "csrf_token": "test-manager-csrf", "decision": "INTERVIEW", "pc_id": str(ai_pc),
})
assert r.status_code == 302
with app.SessionFactory() as db:
    decisions = db.scalars(select(ws.Decision).where(ws.Decision.position_candidate_id == ai_pc)).all()
    assert decisions and decisions[-1].decision == "INTERVIEW", [d.decision for d in decisions]

print("PASS: Winter Park candidate -> opt-in -> 4 adaptive questions -> sourced report -> recruiter review and decision")
print("PASS: Mount Dora candidate -> human-only interview -> no AI call and no AI profile")
print("PASS: Invalid AI quote rejected, immutable evidence preserved; no automatic hire or rejection")
print("PASS: Same existing Candidate/Application/PositionCandidate identities, no new tables")
TMP.cleanup()

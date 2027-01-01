"""RF-One | Organization V2 — isolated competency-led staging application.

No production database, payroll, Clover, Registry or authority mutations.
Writes are confined to orgv2_* tables in a dedicated encrypted staging RDS.
Bootstrapping is an explicit CLI operation, never triggered on an HTTP request.
"""
from __future__ import annotations

import json
import os
import secrets
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import quote

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import (
    Boolean, Column, Date, DateTime, ForeignKey, Integer, MetaData, String, Table,
    Text, UniqueConstraint, create_engine, func, select, text
)
from sqlalchemy.engine import URL

ROOT = Path(__file__).resolve().parent
CATEGORIES = {
    "DIRECTION_CONTROL": ("Direzione e controllo", "Strategia, progetti, performance e standard"),
    "FOH_GUEST": ("FOH e clienti", "Servizio, accoglienza e ospitalità"),
    "BOH_PRODUCTION": ("BOH e cucina", "Produzione, qualità e formazione tecnica"),
    "PURCHASING_SUPPLY": ("Acquisti e magazzino", "Fornitori, prezzi, ricevimento e inventario"),
    "WORKFORCE": ("Persone e formazione", "Selezione, turni, crescita e compensation"),
    "FINANCE_ADMIN": ("Finanza e amministrazione", "Contabilità, tesoreria e riconciliazione"),
    "GROWTH_RFONE": ("Marketing e sviluppo", "Clienti, espansione e RF-One"),
    "ON_SITE_TRUST": ("Occhio del padrone", "Presenza fiduciaria durante ogni servizio")
}
SKILLS = {
    "strategy": "Strategia", "organization": "Organizzazione", "projects": "Project management",
    "control": "Controllo di gestione", "boh": "BOH tecnico",
    "foh": "Servizio FOH", "training": "Formazione", "recruitment": "Selezione",
    "purchasing": "Acquisti e fornitori", "marketing": "Marketing e sviluppo",
    "finance": "Finanza", "technology": "RF-One / tecnologia",
    "onsite": "Presidio operativo", "research": "Ricerca e benchmarking"
}
SITES = {"WP": "Winter Park", "MD": "Mount Dora"}
SLOTS = ("Lunch", "Dinner")
TRUSTED = {"PINO", "ANTHONY", "TATIANA", "GIOVANNA", "MATTEO"}
metadata = MetaData()
people = Table("orgv2_people", metadata,
    Column("key", String(32), primary_key=True),
    Column("name", String(100), nullable=False),
    Column("strengths", Text, nullable=False, default=""),
    Column("availability", String(60), nullable=False, default="Da verificare"),
    Column("notes", Text, nullable=False, default=""),
    Column("trusted", Boolean, nullable=False, default=False),
    Column("is_placeholder", Boolean, nullable=False, default=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
)
processes = Table("orgv2_processes", metadata,
    Column("code", String(20), primary_key=True),
    Column("category", String(32), nullable=False),
    Column("name", String(160), nullable=False),
    Column("objective", Text, nullable=False, default=""),
    Column("owner", String(32), nullable=True),
    Column("backup", String(32), nullable=True),
    Column("consulted", Text, nullable=False, default=""),
    Column("scope", String(12), nullable=False, default="BOTH"),
    Column("kpi", Text, nullable=False, default=""),
    Column("automation", String(24), nullable=False, default="DA_VALUTARE"),
    Column("status", String(20), nullable=False, default="DA_VALIDARE"),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
)
skills = Table("orgv2_skills", metadata,
    Column("id", Integer, primary_key=True),
    Column("person_key", String(32), ForeignKey("orgv2_people.key"), nullable=False),
    Column("skill_key", String(40), nullable=False),
    Column("level", Integer, nullable=False, default=0),
    Column("evidence", Text, nullable=False, default=""),
    UniqueConstraint("person_key", "skill_key", name="uq_orgv2_person_skill")
)
coverage = Table("orgv2_coverage", metadata,
    Column("id", Integer, primary_key=True),
    Column("day", Date, nullable=False),
    Column("site", String(2), nullable=False),
    Column("slot", String(8), nullable=False),
    Column("foh", String(32), nullable=True),
    Column("boh", String(32), nullable=True),
    Column("eye", String(32), nullable=True),
    Column("notes", Text, nullable=False, default=""),
    UniqueConstraint("day", "site", "slot", name="uq_orgv2_shift_coverage")
)
decisions = Table("orgv2_decisions", metadata,
    Column("id", Integer, primary_key=True),
    Column("title", String(160), nullable=False),
    Column("unknowns", Text, nullable=False),
    Column("consulted", Text, nullable=False),
    Column("decision", Text, nullable=False, default=""),
    Column("person_key", String(32), nullable=True),
    Column("verification", Text, nullable=False, default=""),
    Column("created_at", DateTime(timezone=True), server_default=func.now())
)


def stage_database_url():
    raw = os.environ.get("RFONE_ORG_DB_SECRET", "")
    if not raw:
        raise RuntimeError("RFONE_ORG_DB_SECRET must be configured for isolated staging")
    value = json.loads(raw)
    host = value.get("host") or os.environ.get("RFONE_ORG_DB_HOST", "")
    if not host.startswith("rfone-organization-staging-") or not host.endswith(".rds.amazonaws.com"):
        raise RuntimeError("Refusing DB connection outside isolated Organization staging RDS")
    return URL.create(
        "postgresql+psycopg2",
        username=value["username"], password=value["password"],
        host=host, port=int(value.get("port", 5432)),
        database=os.environ.get("RFONE_ORG_DB_NAME", "rfone")
    )


def site_coverage_status(row, roster):
    """A named person alone does not establish qualified, actual shift coverage."""
    missing = []
    for role, skill, label in (("foh", "foh", "FOH"), ("boh", "boh", "BOH")):
        person = roster.get(row.get(role)) if row else None
        if not person:
            missing.append(label)
        elif person.get("is_placeholder"):
            missing.append(label + " (serve persona reale)")
        elif person.get("skill_levels", {}).get(skill, 0) < 2:
            missing.append(label + " (competenza da verificare)")
    eye = roster.get(row.get("eye")) if row else None
    if not eye or not eye.get("trusted") or eye.get("is_placeholder"):
        missing.append("Occhio del padrone")
    return missing


def review_metrics(proc_rows, person_rows, cov_rows, roster_override=None):
    roster = roster_override if roster_override is not None else {p["key"]: p for p in person_rows}
    owners = {k: 0 for k in roster}
    missing_owner, missing_backup, missing_kpi = [], [], []
    for p in proc_rows:
        if not p["owner"] or p["owner"] not in roster:
            missing_owner.append(p["code"])
        else:
            owners[p["owner"]] += 1
        if not p["backup"] or p["backup"] not in roster:
            missing_backup.append(p["code"])
        if not p["kpi"].strip():
            missing_kpi.append(p["code"])
    gaps = []
    for c in cov_rows:
        miss = site_coverage_status(c, roster)
        if miss:
            gaps.append({"day": str(c["day"]), "site": c["site"], "slot": c["slot"], "missing": miss})
    loads = sorted(
        [{"key": k, "name": roster[k]["name"], "count": val} for k, val in owners.items() if val],
        key=lambda x: -x["count"]
    )
    return dict(
        process_count=len(proc_rows), people_count=len(person_rows),
        missing_owner=missing_owner, missing_backup=missing_backup,
        missing_kpi=missing_kpi, gaps=gaps, loads=loads,
        overloaded=[p for p in loads if p["count"] > 10],
        complete=sum(bool(p["owner"] and p["backup"] and p["kpi"].strip()) for p in proc_rows)
    )


def _seed(engine):
    catalog = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
    if len(catalog["processes"]) != 49:
        raise RuntimeError("Expected 49 processes in catalog")
    people_extra = [
        ("WP_HEAD_CHEF", "Head Chef WP", "Gestione operativa della cucina di Winter Park.", True),
        ("MD_TEAM_LEADER", "Team Leader", "Coordinamento operativo FOH per turno a Mount Dora.", True),
    ]
    with engine.begin() as c:
        count = c.scalar(select(func.count()).select_from(processes))
        if count:
            print("Organization V2 already seeded:", count, flush=True)
            return
        for p in catalog["positions"]:
            key, label = p["id"], p["name"]
            name = {
                "PINO": "Pino", "SHELBI": "Shelbi", "ANTHONY": "Anthony",
                "TATIANA": "Tatiana", "GIOVANNA": "Giovanna", "MATTEO": "Matteo",
                "SARA": "Sara", "SHIFT_FOH": "Coordinatore FOH di turno",
                "SHIFT_BOH": "Coordinatore BOH di turno", "RECEIVING": "Addetto Receiving",
                "OWNER_EYE": "Occhio del padrone (funzione)"
            }[key]
            c.execute(people.insert().values(
                key=key, name=name, strengths=p["description"],
                trusted=key in TRUSTED,
                is_placeholder=key in {"SHIFT_FOH", "SHIFT_BOH", "RECEIVING", "OWNER_EYE"}
            ))
        for key, name, description, placeholder in people_extra:
            c.execute(people.insert().values(key=key, name=name, strengths=description, is_placeholder=placeholder))
        for item in catalog["processes"]:
            name = item["process_name"].split(" ", 1)[-1]
            c.execute(processes.insert().values(
                code=item["id"], category=item["module"], name=name,
                objective=f"Risultato richiesto: {name}.", owner=item["accountable_position"],
                consulted=item["consulted"], scope=item["scope"],
                status="DA_VALIDARE"  # no implicit management approval
            ))
        default_levels = {
            "PINO": {"strategy": 4, "finance": 4, "control": 4, "organization": 4},
            "SHELBI": {"organization": 4, "technology": 4, "strategy": 4, "projects": 3},
            "ANTHONY": {"boh": 4, "control": 3, "projects": 2, "purchasing": 3},
            "TATIANA": {"foh": 4, "training": 4, "onsite": 4},
            "GIOVANNA": {"organization": 4, "recruitment": 4, "marketing": 3, "purchasing": 3, "onsite": 4},
            "MATTEO": {"boh": 4, "training": 3, "onsite": 4},
            "SARA": {"research": 3, "marketing": 2}
        }
        for person_key, map_ in default_levels.items():
            for sk, level in map_.items():
                c.execute(skills.insert().values(
                    person_key=person_key, skill_key=sk, level=level,
                    evidence="Ipotesi iniziale dalle analisi; da confermare con osservazioni e risultati."
                ))
    print("Organization V2 seeded: 49 processes, 13 people/functions", flush=True)


def create_app(test_engine=None):
    app = Flask(__name__, template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    if test_engine is None and os.environ.get("RFONE_ORG_STAGING") != "1":
        raise RuntimeError("Organization V2 must run only in isolated staging")
    if test_engine is None:
        auth = json.loads(os.environ["RFONE_ORG_AUTH_SECRET"])
        if len(auth["password"]) < 20 or len(auth["flask_key"]) < 32:
            raise RuntimeError("Staging secret too weak")
        app.secret_key = auth["flask_key"]
        engine = create_engine(stage_database_url(), pool_pre_ping=True, pool_recycle=300)
    else:
        auth = {"username": "stage-owner", "password": "test-password-is-long-enough-123"}
        app.secret_key = "test-only-" + "a" * 64
        engine = test_engine
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=test_engine is None,
        MAX_CONTENT_LENGTH=64 * 1024
    )

    def read_rows(stmt):
        with engine.connect() as c:
            return [dict(r) for r in c.execute(stmt).mappings()]

    def roster():
        out = {p["key"]: p for p in read_rows(select(people).order_by(people.c.name))}
        for item in read_rows(select(skills)):
            if item["person_key"] in out:
                out[item["person_key"]].setdefault("skill_levels", {})[item["skill_key"]] = item["level"]
        return out

    def protected(fn):
        @wraps(fn)
        def inner(*args, **kwargs):
            if not session.get("org_logged_in"):
                return redirect(url_for("login"))
            return fn(*args, **kwargs)
        return inner

    def verify_csrf():
        if not secrets.compare_digest(
            request.form.get("csrf", ""), session.get("csrf", "unassigned")):
            abort(403)

    def require_admin():
        if not session.get("org_logged_in"):
            abort(403)
        verify_csrf()

    def render(page, **context):
        return render_template(
            page + ".html", active=page, roster=roster(), categories=CATEGORIES,
            skills_list=SKILLS, csrf=session.get("csrf"),
            now=date.today(), sites=SITES, timedelta=timedelta, **context
        )

    @app.after_request
    def secure_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; base-uri 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/health")
    def health():
        try:
            with engine.connect() as c:
                c.execute(text("select 1"))
            return jsonify(status="ok", app="organization-v2", env="staging"), 200
        except Exception:
            return jsonify(status="unavailable"), 503

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            u = request.form.get("username", "")
            p = request.form.get("password", "")
            if secrets.compare_digest(u, auth["username"]) and secrets.compare_digest(p, auth["password"]):
                session.clear()
                session["org_logged_in"] = True
                session["csrf"] = secrets.token_urlsafe(32)
                return redirect(url_for("process_map"))
            flash("Credenziali non valide.", "error")
        return render_template("login.html")

    @app.post("/logout")
    @protected
    def logout():
        verify_csrf()
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    @protected
    def root():
        return redirect(url_for("process_map"))

    @app.get("/processes")
    @protected
    def process_map():
        area = request.args.get("area", "")
        search = request.args.get("q", "").strip().lower()
        rows = read_rows(select(processes).order_by(processes.c.code))
        if area in CATEGORIES:
            rows = [p for p in rows if p["category"] == area]
        if search:
            rows = [p for p in rows if search in (p["name"] + " " + p["code"] + " " + p["consulted"]).lower()]
        allp = read_rows(select(processes))
        totals = {k: sum(p["category"] == k for p in allp) for k in CATEGORIES}
        return render("processes", rows=rows, area=area, q=search, totals=totals, count=len(allp))

    @app.get("/process/<code>")
    @protected
    def process_detail(code):
        rows = read_rows(select(processes).where(processes.c.code == code))
        if not rows:
            abort(404)
        return render("process_detail", p=rows[0])

    @app.post("/process/<code>")
    @protected
    def save_process(code):
        require_admin()
        owner = request.form.get("owner", "")
        backup = request.form.get("backup", "")
        valid_people = roster()
        if owner and owner not in valid_people or backup and backup not in valid_people:
            abort(400)
        if owner and backup and owner == backup:
            flash("Il sostituto deve essere diverso dal responsabile.", "error")
            return redirect(url_for("process_detail", code=code))
        status = request.form.get("status", "DA_VALIDARE")
        if status not in ("DA_VALIDARE", "IN_VERIFICA", "CONFERMATO"):
            abort(400)
        with engine.begin() as c:
            result = c.execute(processes.update().where(processes.c.code == code).values(
                owner=owner or None, backup=backup or None,
                objective=request.form.get("objective", "")[:1500],
                consulted=request.form.get("consulted", "")[:1500],
                kpi=request.form.get("kpi", "")[:500],
                automation=request.form.get("automation", "DA_VALUTARE")[:24],
                status=status,
                updated_at=datetime.now(timezone.utc)
            ))
        if not result.rowcount:
            abort(404)
        flash("Processo aggiornato nella simulazione.", "success")
        return redirect(url_for("process_detail", code=code))

    @app.get("/people")
    @protected
    def people_page():
        rows = read_rows(select(people).order_by(people.c.is_placeholder, people.c.name))
        person_skills = read_rows(select(skills))
        map_skills = {}
        for item in person_skills:
            map_skills.setdefault(item["person_key"], []).append(item)
        by_owner = {}
        for p in read_rows(select(processes)):
            by_owner[p["owner"]] = by_owner.get(p["owner"], 0) + 1
        return render("people", rows=rows, person_skills=map_skills, by_owner=by_owner)

    @app.post("/people/create")
    @protected
    def create_simulated_person():
        require_admin()
        name = request.form.get("name", "").strip()[:100]
        if len(name) < 2:
            abort(400)
        key = "SIM_" + secrets.token_hex(6).upper()
        with engine.begin() as c:
            c.execute(people.insert().values(
                key=key, name=name,
                strengths="Nuova persona in simulazione: competenze da documentare.",
                availability="Da verificare", trusted=False, is_placeholder=False))
        flash("Persona aggiunta alla simulazione. Registry non è stato modificato.", "success")
        return redirect(url_for("person_detail", key=key))

    @app.get("/person/<key>")
    @protected
    def person_detail(key):
        data = read_rows(select(people).where(people.c.key == key))
        if not data:
            abort(404)
        ranked = {s["skill_key"]: s for s in read_rows(select(skills).where(skills.c.person_key == key))}
        assigned = read_rows(select(processes).where(processes.c.owner == key).order_by(processes.c.code))
        return render("person_detail", p=data[0], ranked=ranked, assigned=assigned)

    @app.post("/person/<key>")
    @protected
    def save_person(key):
        require_admin()
        with engine.begin() as c:
            r = c.execute(people.update().where(people.c.key == key).values(
                strengths=request.form.get("strengths", "")[:1600],
                availability=request.form.get("availability", "")[:60],
                notes=request.form.get("notes", "")[:1200],
                updated_at=datetime.now(timezone.utc)))
        if not r.rowcount:
            abort(404)
        flash("Scheda aggiornata.", "success")
        return redirect(url_for("person_detail", key=key))

    @app.post("/person/<key>/skill")
    @protected
    def save_skill(key):
        require_admin()
        sk = request.form.get("skill_key", "")
        if sk not in SKILLS or key not in roster():
            abort(400)
        try:
            level = int(request.form.get("level", "-1"))
        except ValueError:
            abort(400)
        if level not in range(0, 5):
            abort(400)
        evidence = request.form.get("evidence", "")[:900]
        with engine.begin() as c:
            existing = c.execute(
                select(skills.c.id).where(skills.c.person_key == key, skills.c.skill_key == sk)
            ).scalar()
            if existing:
                c.execute(skills.update().where(skills.c.id == existing).values(level=level, evidence=evidence))
            else:
                c.execute(skills.insert().values(person_key=key, skill_key=sk, level=level, evidence=evidence))
        flash("Competenza aggiornata con evidenza.", "success")
        return redirect(url_for("person_detail", key=key))

    def coverage_range():
        start_raw = request.args.get("start")
        try:
            start = date.fromisoformat(start_raw) if start_raw else date.today()
        except (TypeError, ValueError):
            start = date.today()
        return start

    @app.get("/coverage")
    @protected
    def coverage_page():
        start = coverage_range()
        end = start + timedelta(days=6)
        existing = read_rows(select(coverage).where(coverage.c.day >= start, coverage.c.day <= end))
        row_map = {(r["day"], r["site"], r["slot"]): r for r in existing}
        who = roster()
        days = []
        gaps = 0
        for i in range(7):
            d = start + timedelta(days=i)
            slots = []
            for site in SITES:
                for slot in SLOTS:
                    row = row_map.get((d, site, slot))
                    missing = site_coverage_status(row, who)
                    gaps += bool(missing)
                    slots.append({"site": site, "slot": slot, "row": row, "missing": missing})
            days.append({"date": d, "slots": slots})
        return render("coverage", days=days, start=start, end=end, gaps=gaps, trusted=TRUSTED)

    @app.post("/coverage")
    @protected
    def save_coverage():
        require_admin()
        try:
            day = date.fromisoformat(request.form["day"])
        except (TypeError, ValueError, KeyError):
            abort(400)
        site, slot = request.form.get("site"), request.form.get("slot")
        if site not in SITES or slot not in SLOTS:
            abort(400)
        people_map = roster()
        vals = {field: request.form.get(field, "") or None for field in ("foh", "boh", "eye")}
        if any(v and v not in people_map for v in vals.values()):
            abort(400)
        if vals["eye"] and not people_map[vals["eye"]]["trusted"]:
            abort(400)
        with engine.begin() as c:
            row = c.execute(select(coverage.c.id).where(
                coverage.c.day == day, coverage.c.site == site, coverage.c.slot == slot)).scalar()
            payload = dict(vals, notes=request.form.get("notes", "")[:500])
            if row:
                c.execute(coverage.update().where(coverage.c.id == row).values(**payload))
            else:
                c.execute(coverage.insert().values(day=day, site=site, slot=slot, **payload))
        flash("Simulazione della copertura aggiornata. Non modifica Shift.", "success")
        return redirect(url_for("coverage_page", start=str(day)))

    @app.get("/review")
    @protected
    def review_page():
        p = read_rows(select(processes))
        folks = read_rows(select(people))
        today = date.today()
        cov = read_rows(select(coverage).where(coverage.c.day >= today, coverage.c.day <= today+timedelta(days=6)))
        cov_key = {(v["day"], v["site"], v["slot"]): v for v in cov}
        week_rows = [cov_key.get((today+timedelta(days=i), site, slot), dict(
            day=today+timedelta(days=i), site=site, slot=slot, foh=None, boh=None, eye=None))
            for i in range(7) for site in SITES for slot in SLOTS]
        metrics = review_metrics(p, folks, week_rows, roster_override=roster())
        logs = read_rows(select(decisions).order_by(decisions.c.id.desc()).limit(12))
        candidate_code = request.args.get("process", "")
        candidate_person = request.args.get("candidate", "")
        simulation = None
        chosen = next((x for x in p if x["code"] == candidate_code), None)
        new_owner = next((x for x in folks if x["key"] == candidate_person), None)
        if chosen and new_owner:
            original_load = next((x["count"] for x in metrics["loads"] if x["key"] == candidate_person), 0)
            simulation = dict(
                process=chosen, person=new_owner,
                old_load=original_load, new_load=original_load + (chosen["owner"] != candidate_person),
                old_owner=chosen["owner"],
                warning="Sovraccarico ipotetico" if original_load + 1 > 10 else "Nessuna soglia di carico superata"
            )
        return render("review", metrics=metrics, logs=logs, candidate=candidate_code,
                      new_owner=candidate_person, simulation=simulation,
                      all_processes=sorted(p, key=lambda x:x["code"]))

    @app.post("/review/decision")
    @protected
    def add_decision():
        require_admin()
        title = request.form.get("title", "").strip()[:160]
        unknowns = request.form.get("unknowns", "").strip()[:1800]
        consulted = request.form.get("consulted", "").strip()[:1800]
        if not title or not unknowns or not consulted:
            flash("Titolo, informazioni mancanti e persone consultate sono necessari.", "error")
            return redirect(url_for("review_page"))
        with engine.begin() as c:
            c.execute(decisions.insert().values(
                title=title, unknowns=unknowns, consulted=consulted,
                decision=request.form.get("decision", "")[:1800],
                person_key=request.form.get("person_key") or None,
                verification=request.form.get("verification", "")[:1200]))
        flash("Decisione registrata nella simulazione.", "success")
        return redirect(url_for("review_page"))

    @app.get("/api/summary")
    @protected
    def summary_api():
        p = read_rows(select(processes))
        folks = read_rows(select(people))
        return jsonify(review_metrics(p, folks, []))

    @app.errorhandler(404)
    def not_found(_):
        return "Pagina non trovata", 404

    return app


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "bootstrap":
        if os.environ.get("RFONE_ORG_STAGING") != "1":
            raise RuntimeError("Never bootstrap outside isolated staging")
        db = create_engine(stage_database_url(), pool_pre_ping=True)
        metadata.create_all(db)
        _seed(db)
    else:
        app = create_app()
        app.run(host="127.0.0.1", port=8080, debug=False)
else:
    # Importing the module in offline unit tests must not contact any AWS database.
    app = create_app() if os.environ.get("RFONE_ORG_STAGING") == "1" else None

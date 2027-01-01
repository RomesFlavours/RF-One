#!/usr/bin/env python3
"""Idempotent RF 2027 Organization process catalog import.

SAFE BY DEFAULT: --apply and RF2027_CONFIRM=APPLY both required.
Does not grant authority, update Registry/Clover, salaries, access roles or employee position occupancy.
Does not remove unrelated organizational records.
"""
from __future__ import annotations
import argparse
import json
import os
from datetime import datetime, timezone
from sqlalchemy import create_engine, select, func, text
from sqlalchemy.orm import Session
from rfone_data_store import models as m
from rfone_data_store import organizational_responsibility_service as org

CATALOG = json.loads(r'''{
  "title": "RF 2027 Organization – competency process catalog",
  "version": "2027-01-01",
  "status": "proposed for activation; never grants payroll, payment, Registry/Clover or job authority",
  "baseline_processes": 46,
  "additional_process_records": 3,
  "positions": [
    {
      "id": "PINO",
      "name": "Pino – CEO & Strategic Direction",
      "description": "Overall company direction, approved strategic and financial decisions, manager coordination and final authority."
    },
    {
      "id": "SHELBI",
      "name": "Shelbi – Organization, Legacy & RF-One",
      "description": "Lateral strategic advisor; independent review, organization, business principles, RF-One coherence; does not manage shifts."
    },
    {
      "id": "ANTHONY",
      "name": "Anthony – Management Control, Projects & BOH Standards",
      "description": "Cost control, projects, supplier price benchmarking; defines BOH technical standards and designs/directs quality and quantity maintenance programs; flexible operational advisory presence, not daily restaurant GM; handles delegated current affairs during CEO travel."
    },
    {
      "id": "TATIANA",
      "name": "Tatiana – FOH Service Excellence",
      "description": "Service standards, guest experience and practical FOH training across sites; normally on site at WP without exclusive WP authority."
    },
    {
      "id": "GIOVANNA",
      "name": "Giovanna – Organization, Talent & Growth",
      "description": "Organization, recruiting, Training School, supplier and permits, new openings, marketing, onsite MD presence; not permanent MD GM."
    },
    {
      "id": "MATTEO",
      "name": "Matteo – BOH Operations",
      "description": "Direct manager of MD kitchen, coordinates with WP Head Chef; implements kitchen standards and BOH training."
    },
    {
      "id": "SARA",
      "name": "Sara – Market Research & Business Development",
      "description": "Remote research, supplier benchmarking, group/event outreach, data collection and report assistance; employment status TBD."
    },
    {
      "id": "SHIFT_FOH",
      "name": "FOH Shift Lead",
      "description": "Qualified FOH on-duty operational coordinator for each shift, with delegated decisions only."
    },
    {
      "id": "SHIFT_BOH",
      "name": "BOH Shift Lead",
      "description": "Qualified kitchen on-duty operational coordinator, includes WP Head Chef or MD designated substitute."
    },
    {
      "id": "RECEIVING",
      "name": "Receiving Lead",
      "description": "Designated shift employee verifying receipt and recording evidence in Receiving; no purchasing or payment authority by default."
    },
    {
      "id": "OWNER_EYE",
      "name": "L'occhio del padrone – On-site Trust Coverage",
      "description": "Mandatory trusted ownership representative onsite during service for WP and MD, selected per Shift from authorized persons; not automatic general manager or unlimited authority."
    }
  ],
  "processes": [
    {
      "id": "A01",
      "domain": "RESTAURANT",
      "module": "DIRECTION_CONTROL",
      "process_name": "RF2027/A01 Strategy/investments/budget",
      "accountable_position": "PINO",
      "consulted": "Pino + Shelbi",
      "scope": "BOTH"
    },
    {
      "id": "A02",
      "domain": "RESTAURANT",
      "module": "DIRECTION_CONTROL",
      "process_name": "RF2027/A02 Organization/Legacy",
      "accountable_position": "SHELBI",
      "consulted": "Shelbi + Pino",
      "scope": "BOTH"
    },
    {
      "id": "A03",
      "domain": "RESTAURANT",
      "module": "DIRECTION_CONTROL",
      "process_name": "RF2027/A03 Project portfolio/control",
      "accountable_position": "ANTHONY",
      "consulted": "Anthony",
      "scope": "BOTH"
    },
    {
      "id": "A04",
      "domain": "RESTAURANT",
      "module": "DIRECTION_CONTROL",
      "process_name": "RF2027/A04 Cost control/margins/budget variances",
      "accountable_position": "ANTHONY",
      "consulted": "Anthony",
      "scope": "BOTH"
    },
    {
      "id": "A05",
      "domain": "RESTAURANT",
      "module": "DIRECTION_CONTROL",
      "process_name": "RF2027/A05 Management KPI/performance analysis",
      "accountable_position": "ANTHONY",
      "consulted": "Anthony + Shelbi",
      "scope": "BOTH"
    },
    {
      "id": "A06",
      "domain": "RESTAURANT",
      "module": "DIRECTION_CONTROL",
      "process_name": "RF2027/A06 BOH technical standard design",
      "accountable_position": "ANTHONY",
      "consulted": "Anthony with Matteo feedback",
      "scope": "BOTH"
    },
    {
      "id": "A07",
      "domain": "RESTAURANT",
      "module": "DIRECTION_CONTROL",
      "process_name": "RF2027/A07 BOH quality/quantity maintenance programs (design AND direction)",
      "accountable_position": "ANTHONY",
      "consulted": "Anthony, implementation Matteo/WP Head Chef",
      "scope": "BOTH"
    },
    {
      "id": "B01",
      "domain": "RESTAURANT",
      "module": "FOH_GUEST",
      "process_name": "RF2027/B01 Reservations/reception",
      "accountable_position": "TATIANA",
      "consulted": "Tatiana + shift TL",
      "scope": "BOTH"
    },
    {
      "id": "B02",
      "domain": "RESTAURANT",
      "module": "FOH_GUEST",
      "process_name": "RF2027/B02 FOH service organization",
      "accountable_position": "TATIANA",
      "consulted": "Tatiana",
      "scope": "BOTH"
    },
    {
      "id": "B03",
      "domain": "RESTAURANT",
      "module": "FOH_GUEST",
      "process_name": "RF2027/B03 Server/host practical training",
      "accountable_position": "TATIANA",
      "consulted": "Tatiana",
      "scope": "BOTH"
    },
    {
      "id": "B04",
      "domain": "RESTAURANT",
      "module": "FOH_GUEST",
      "process_name": "RF2027/B04 Sensitive guests/complaint intervention",
      "accountable_position": "SHIFT_FOH",
      "consulted": "FOH qualified shift lead, Tatiana as specialist",
      "scope": "BOTH"
    },
    {
      "id": "B05",
      "domain": "RESTAURANT",
      "module": "FOH_GUEST",
      "process_name": "RF2027/B05 Wine/bar/upselling",
      "accountable_position": "TATIANA",
      "consulted": "Tatiana + Giovanna",
      "scope": "BOTH"
    },
    {
      "id": "B06",
      "domain": "RESTAURANT",
      "module": "FOH_GUEST",
      "process_name": "RF2027/B06 Reviews/guest satisfaction",
      "accountable_position": "GIOVANNA",
      "consulted": "Tatiana + Giovanna (+ Sara for replies under approved guidelines)",
      "scope": "BOTH"
    },
    {
      "id": "C01",
      "domain": "RESTAURANT",
      "module": "BOH_PRODUCTION",
      "process_name": "RF2027/C01 Recipe specifications",
      "accountable_position": "ANTHONY",
      "consulted": "Anthony, Matteo consulted",
      "scope": "BOTH"
    },
    {
      "id": "C02",
      "domain": "RESTAURANT",
      "module": "BOH_PRODUCTION",
      "process_name": "RF2027/C02 Production planning",
      "accountable_position": "MATTEO",
      "consulted": "Matteo + WP Head Chef",
      "scope": "BOTH"
    },
    {
      "id": "C03",
      "domain": "RESTAURANT",
      "module": "BOH_PRODUCTION",
      "process_name": "RF2027/C03 BOH service execution",
      "accountable_position": "SHIFT_BOH",
      "consulted": "scheduled qualified kitchen lead each shift",
      "scope": "BOTH"
    },
    {
      "id": "C04",
      "domain": "RESTAURANT",
      "module": "BOH_PRODUCTION",
      "process_name": "RF2027/C04 Quality/portion checks",
      "accountable_position": "ANTHONY",
      "consulted": "Anthony directs control program; Matteo/WP Head Chef perform and correct",
      "scope": "BOTH"
    },
    {
      "id": "C05",
      "domain": "RESTAURANT",
      "module": "BOH_PRODUCTION",
      "process_name": "RF2027/C05 BOH practical training",
      "accountable_position": "MATTEO",
      "consulted": "Matteo + WP Head Chef",
      "scope": "BOTH"
    },
    {
      "id": "C06",
      "domain": "RESTAURANT",
      "module": "BOH_PRODUCTION",
      "process_name": "RF2027/C06 Food safety/cleaning/kitchen maintenance",
      "accountable_position": "MATTEO",
      "consulted": "qualified operational referent, Matteo supports; mandatory regulatory compliance never diluted",
      "scope": "BOTH"
    },
    {
      "id": "D01",
      "domain": "RESTAURANT",
      "module": "PURCHASING_SUPPLY",
      "process_name": "RF2027/D01 Demand forecast/orders",
      "accountable_position": "MATTEO",
      "consulted": "Matteo + kitchen leads / RF-One planner",
      "scope": "BOTH"
    },
    {
      "id": "D02",
      "domain": "RESTAURANT",
      "module": "PURCHASING_SUPPLY",
      "process_name": "RF2027/D02 Supplier terms/commercial conditions",
      "accountable_position": "ANTHONY",
      "consulted": "Anthony + Giovanna",
      "scope": "BOTH"
    },
    {
      "id": "D03",
      "domain": "RESTAURANT",
      "module": "PURCHASING_SUPPLY",
      "process_name": "RF2027/D03 Price review/benchmarking",
      "accountable_position": "ANTHONY",
      "consulted": "Anthony + Sara",
      "scope": "BOTH"
    },
    {
      "id": "D04",
      "domain": "RESTAURANT",
      "module": "PURCHASING_SUPPLY",
      "process_name": "RF2027/D04 Receiving/quantity and quality signoff",
      "accountable_position": "RECEIVING",
      "consulted": "scheduled receiving person",
      "scope": "BOTH"
    },
    {
      "id": "D05",
      "domain": "RESTAURANT",
      "module": "PURCHASING_SUPPLY",
      "process_name": "RF2027/D05 Inventory/waste/consumption",
      "accountable_position": "MATTEO",
      "consulted": "Matteo + Anthony",
      "scope": "BOTH"
    },
    {
      "id": "D06",
      "domain": "RESTAURANT",
      "module": "PURCHASING_SUPPLY",
      "process_name": "RF2027/D06 Imports/wine/logistics",
      "accountable_position": "GIOVANNA",
      "consulted": "Giovanna + specialist support",
      "scope": "BOTH"
    },
    {
      "id": "E01",
      "domain": "RESTAURANT",
      "module": "WORKFORCE",
      "process_name": "RF2027/E01 Recruitment sourcing",
      "accountable_position": "GIOVANNA",
      "consulted": "Giovanna + Sara",
      "scope": "BOTH"
    },
    {
      "id": "E02",
      "domain": "RESTAURANT",
      "module": "WORKFORCE",
      "process_name": "RF2027/E02 Selection/assessment",
      "accountable_position": "GIOVANNA",
      "consulted": "Giovanna, relevant technical assessor",
      "scope": "BOTH"
    },
    {
      "id": "E03",
      "domain": "RESTAURANT",
      "module": "WORKFORCE",
      "process_name": "RF2027/E03 Training School/certification",
      "accountable_position": "GIOVANNA",
      "consulted": "Giovanna + FOH/BOH experts",
      "scope": "BOTH"
    },
    {
      "id": "E04",
      "domain": "RESTAURANT",
      "module": "WORKFORCE",
      "process_name": "RF2027/E04 Registry and authorized personnel data administration",
      "accountable_position": "GIOVANNA",
      "consulted": "Giovanna + controlled RF-One roles",
      "scope": "BOTH"
    },
    {
      "id": "E05",
      "domain": "RESTAURANT",
      "module": "WORKFORCE",
      "process_name": "RF2027/E05 Shift planning/capacity",
      "accountable_position": "TATIANA",
      "consulted": "Tatiana + qualified shift coordinators, shared WP/MD",
      "scope": "BOTH"
    },
    {
      "id": "E06",
      "domain": "RESTAURANT",
      "module": "WORKFORCE",
      "process_name": "RF2027/E06 Timekeeping verification",
      "accountable_position": "SHIFT_FOH",
      "consulted": "shift leads + RF-One",
      "scope": "BOTH"
    },
    {
      "id": "E07",
      "domain": "RESTAURANT",
      "module": "WORKFORCE",
      "process_name": "RF2027/E07 Compensation/payroll/tips",
      "accountable_position": "ANTHONY",
      "consulted": "Anthony oversight; authorized payroll administrators execute; finance approval separate",
      "scope": "BOTH"
    },
    {
      "id": "E08",
      "domain": "RESTAURANT",
      "module": "WORKFORCE",
      "process_name": "RF2027/E08 Talent Profiling/development",
      "accountable_position": "GIOVANNA",
      "consulted": "Giovanna + Shelbi (never use personality scores as automatic employment verdicts)",
      "scope": "BOTH"
    },
    {
      "id": "F01",
      "domain": "RESTAURANT",
      "module": "FINANCE_ADMIN",
      "process_name": "RF2027/F01 POS cash and daily closing",
      "accountable_position": "SHIFT_FOH",
      "consulted": "qualified shift lead + RF-One",
      "scope": "BOTH"
    },
    {
      "id": "F02",
      "domain": "RESTAURANT",
      "module": "FINANCE_ADMIN",
      "process_name": "RF2027/F02 Sales/cost analysis",
      "accountable_position": "ANTHONY",
      "consulted": "Anthony",
      "scope": "BOTH"
    },
    {
      "id": "F03",
      "domain": "RESTAURANT",
      "module": "FINANCE_ADMIN",
      "process_name": "RF2027/F03 Invoices and Bank reconciliation",
      "accountable_position": "ANTHONY",
      "consulted": "Anthony oversight + authorized admin",
      "scope": "BOTH"
    },
    {
      "id": "F04",
      "domain": "RESTAURANT",
      "module": "FINANCE_ADMIN",
      "process_name": "RF2027/F04 Treasury/payment authorization",
      "accountable_position": "PINO",
      "consulted": "Pino or **explicitly approved** delegate only; segregation of duties",
      "scope": "BOTH"
    },
    {
      "id": "F05",
      "domain": "RESTAURANT",
      "module": "FINANCE_ADMIN",
      "process_name": "RF2027/F05 CPA/taxes/legal filings",
      "accountable_position": "PINO",
      "consulted": "external professionals + Pino",
      "scope": "BOTH"
    },
    {
      "id": "F06",
      "domain": "RESTAURANT",
      "module": "FINANCE_ADMIN",
      "process_name": "RF2027/F06 Cash/runway/financial planning",
      "accountable_position": "PINO",
      "consulted": "Pino + Anthony",
      "scope": "BOTH"
    },
    {
      "id": "G01",
      "domain": "RESTAURANT",
      "module": "GROWTH_RFONE",
      "process_name": "RF2027/G01 Marketing/communications",
      "accountable_position": "GIOVANNA",
      "consulted": "Giovanna + Sara",
      "scope": "BOTH"
    },
    {
      "id": "G02",
      "domain": "RESTAURANT",
      "module": "GROWTH_RFONE",
      "process_name": "RF2027/G02 Group/retirement/lodging development",
      "accountable_position": "SARA",
      "consulted": "Sara + Giovanna",
      "scope": "BOTH"
    },
    {
      "id": "G03",
      "domain": "RESTAURANT",
      "module": "GROWTH_RFONE",
      "process_name": "RF2027/G03 Events/weddings/partnerships",
      "accountable_position": "GIOVANNA",
      "consulted": "Giovanna + Sara",
      "scope": "BOTH"
    },
    {
      "id": "G04",
      "domain": "RESTAURANT",
      "module": "GROWTH_RFONE",
      "process_name": "RF2027/G04 New restaurant opening",
      "accountable_position": "GIOVANNA",
      "consulted": "Giovanna + Anthony + Shelbi",
      "scope": "BOTH"
    },
    {
      "id": "G05",
      "domain": "RESTAURANT",
      "module": "GROWTH_RFONE",
      "process_name": "RF2027/G05 Property/permits/facilities",
      "accountable_position": "GIOVANNA",
      "consulted": "Giovanna + Pino + experts",
      "scope": "BOTH"
    },
    {
      "id": "G06",
      "domain": "RESTAURANT",
      "module": "GROWTH_RFONE",
      "process_name": "RF2027/G06 RF-One functional architecture/processes",
      "accountable_position": "SHELBI",
      "consulted": "Shelbi + subject matter specialists",
      "scope": "BOTH"
    },
    {
      "id": "G07",
      "domain": "RESTAURANT",
      "module": "GROWTH_RFONE",
      "process_name": "RF2027/G07 RF-One release/security/integrations",
      "accountable_position": "SHELBI",
      "consulted": "Shelbi + qualified technical team; obey staging/review/approval, access security and formal deploy restrictions",
      "scope": "BOTH"
    },
    {
      "id": "A08",
      "domain": "RESTAURANT",
      "module": "DIRECTION_CONTROL",
      "process_name": "RF2027/A08 Socratic decision-method development",
      "accountable_position": "SHELBI",
      "consulted": "Pino and all functional specialists; teach method throughout organization",
      "scope": "BOTH"
    },
    {
      "id": "H01-WP",
      "domain": "RESTAURANT",
      "module": "ON_SITE_TRUST",
      "process_name": "RF2027/H01 L'occhio del padrone",
      "accountable_position": "OWNER_EYE",
      "consulted": "Trusted onsite: Pino, Anthony, Tatiana, Giovanna, Matteo; Shelbi only if later explicitly qualified. Assign per shift.",
      "scope": "WP"
    },
    {
      "id": "H01-MD",
      "domain": "RESTAURANT",
      "module": "ON_SITE_TRUST",
      "process_name": "RF2027/H01 L'occhio del padrone",
      "accountable_position": "OWNER_EYE",
      "consulted": "Trusted onsite: Pino, Anthony, Tatiana, Giovanna, Matteo; Shelbi only if later explicitly qualified. Assign per shift.",
      "scope": "MD"
    }
  ]
}''')
PREFIX = "RF2027/"
EXPECTED_PROCESS_RECORDS = 49
EXPECTED_POSITIONS = 11

def one_location(db: Session, token: str):
    locations = list(db.scalars(select(m.Location)))
    # Verified production names: "Rome's Flavours - WP" / "- MD".
    aliases = {"Winter Park": ("winter park", " - wp"), "Mount Dora": ("mount dora", " - md")}
    terms = aliases.get(token, (token.lower(),))
    matches = [loc for loc in locations if any(loc.name.lower().endswith(t) or t in loc.name.lower() for t in terms)]
    if len(matches) != 1:
        raise RuntimeError(f"Expected exactly one {token} location; found {len(matches)}")
    return matches[0]

def summary(db):
    tables = [m.Position, m.PositionScope, m.PositionAssignment, m.ProcessOwnership, m.PositionBackup]
    return {cls.__tablename__: db.scalar(select(func.count()).select_from(cls)) for cls in tables}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--allow-non-rf2027-processes", action="store_true",
        help="Preserve other process owners; explicit opt-in to allow non-empty organizations.")
    args = parser.parse_args()
    if args.apply and os.environ.get("RF2027_CONFIRM") != "APPLY":
        parser.error("Set RF2027_CONFIRM=APPLY to authorize writes")
    url = os.environ["RFONE_DATABASE_URL"]
    engine = create_engine(url, pool_pre_ping=True)
    with Session(engine) as db:
        database = db.execute(text("select current_database()")).scalar_one()
        if database != args.expected_database:
            raise RuntimeError(f"Database mismatch: expected {args.expected_database!r}, got {database!r}")
        before = summary(db)
        existing = list(db.scalars(select(m.ProcessOwnership)))
        untagged = [p for p in existing if not p.process_name.startswith(PREFIX)]
        if untagged and not args.allow_non_rf2027_processes:
            raise RuntimeError(
                f"{len(untagged)} non-RF2027 process ownership records found; "
                "refusing to overwrite/reroute existing processes."
            )
        if CATALOG["baseline_processes"] != 46 or len(CATALOG["processes"]) != EXPECTED_PROCESS_RECORDS:
            raise RuntimeError("Catalog size mismatch")
        # A review of actual production location identifiers is mandatory before writes.
        wp = one_location(db, "Winter Park")
        md = one_location(db, "Mount Dora")
        ids = {"WP": wp.id, "MD": md.id}
        print(json.dumps({"database":database, "mode":"APPLY" if args.apply else "DRY_RUN",
                          "before":before, "locations":list(ids.keys()),
                          "catalog_process_records":len(CATALOG["processes"]),
                          "catalog_positions":len(CATALOG["positions"]),
                          "non_rf2027_processes_preserved":len(untagged)},sort_keys=True),flush=True)
        if not args.apply:
            return
        # One transaction; no implicit changes to source of truth for employment or payment.
        pos = {}
        for item in CATALOG["positions"]:
            matches = list(db.scalars(select(m.Position).where(m.Position.name == item["name"])))
            if len(matches) > 1:
                raise RuntimeError(f"Ambiguous existing Position: {item['name']}")
            p = matches[0] if matches else org.create_position(
                db, name=item["name"], description=item["description"])
            p.description = item["description"]
            if not p.is_active:
                p.is_active = True
            scopes = list(db.scalars(select(m.PositionScope).where(m.PositionScope.position_id == p.id)))
            if not scopes:
                org.add_position_scope(db, position=p, scope_type=m.POSITION_SCOPE_GLOBAL)
            pos[item["id"]] = p
        # Replace only this catalog's previously imported RF2027 rows.
        for row in [p for p in existing if p.process_name.startswith(PREFIX)]:
            db.delete(row)
        db.flush()
        for item in CATALOG["processes"]:
            scope_type, scope_id = ((m.POSITION_SCOPE_OPERATIONAL_UNIT, ids[item["scope"]])
                                    if item["scope"] in ids else (None, None))
            org.set_process_ownership(db, domain=item["domain"], module=item["module"],
                process_name=item["process_name"], position=pos[item["accountable_position"]],
                scope_type=scope_type, scope_id=scope_id)
        db.flush()
        actual = list(db.scalars(select(m.ProcessOwnership).where(
            m.ProcessOwnership.process_name.like(PREFIX + "%"))))
        if len(actual) != EXPECTED_PROCESS_RECORDS:
            raise RuntimeError(f"Post-import process count mismatch: {len(actual)}")
        assert len(pos) == EXPECTED_POSITIONS
        after = summary(db)
        db.commit()
        print(json.dumps({"status":"COMMITTED","database":database,"after":after,
                          "rf2027_processes":len(actual),"rf2027_positions":len(pos),
                          "note":"Position occupants and turn coverage are NOT auto-assigned."},
                         sort_keys=True),flush=True)

if __name__ == "__main__":
    main()

#!/usr/bin/env python
"""Registry -> Clover roles for one site (HIRE_FLOW_001, Product Owner 2026-12-03).

    python clover_role_sync.py --site "Rome's Flavours - MD"            # plan only: reads, writes nothing
    python clover_role_sync.py --site "Rome's Flavours - MD" --apply    # renames/creates roles, updates people

Uses RFONE_DATABASE_URL and the Clover writer configuration (RFONE_CLOVER_EMPLOYEE_CREATE: sandbox, production
or simulated). Prints the role names to rename or create, the people whose roles change (same Clover ID) and
the names to verify. One site per run; the other merchant is never read or written.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sqlalchemy import select  # noqa: E402

from rfone_data_store import models as m, hire_flow as hf, clover_role_sync as sync  # noqa: E402
from rfone_data_store.database import create_configured_engine, create_session_factory  # noqa: E402
from rfone_data_store.technical.connectors.clover import employee_writer as clover  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--site", required=True, help="Restaurant name, e.g. \"Rome's Flavours - MD\"")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    factory = create_session_factory(create_configured_engine(os.environ["RFONE_DATABASE_URL"]))
    with factory() as db:
        restaurant = db.scalar(select(m.Restaurant).where(m.Restaurant.name == args.site))
        the_site = hf.site(db, restaurant.id) if restaurant else None
        if the_site is None or not the_site.merchant_id:
            print("Unknown site or site without a Clover merchant."); return 2
        writer = clover.get_writer(the_site.merchant_id)
        report = sync.site_report(db, the_site, writer, apply=args.apply)
        if args.apply:
            db.commit()
    out = {"site": report.site, "merchant": report.merchant, "mode": writer.mode, "applied": args.apply,
           "roles": [dict(action=a.kind, registry=a.name, clover=a.clover_name) for a in report.roles if a.kind != "OK"],
           "people": report.people, "to_verify": report.to_verify, "errors": report.errors}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())

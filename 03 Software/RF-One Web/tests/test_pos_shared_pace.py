#!/usr/bin/env python
"""One Clover pace per restaurant, shared by every web worker and instance (Shelbi, 18 Dec 2026).

Several SharedPacer objects (each one standing for a separate worker) share one database file: together they
stay under the rate and the at-once limit, a slot held by a dead worker comes back when its lease runs out,
an error inside a call still gives the slot back, two restaurants do not wait on each other, and without the
pace tables (migration not applied yet) every worker paces itself as before, then picks the shared line up
again once the tables exist. Throwaway SQLite database, no Clover. `main()` returns an exit code."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
sys.path.insert(0, os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store")))
_FD, _DB = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_pos_pace_test_")
os.close(_FD)
os.remove(_DB)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_DB.replace(os.sep, '/')}"

from sqlalchemy import create_engine, text  # noqa: E402
from rfone_data_store import models as m  # noqa: E402,F401
from rfone_data_store.pos import clover_pos, models as pm  # noqa: E402

PACE_TABLES = [pm.PosCloverPace.__table__, pm.PosCloverSlot.__table__]


def run_calls(pacers, n, hold=0.05, fail_every=0):
    """n calls spread over the pacers, all started together. Returns (start times, peak at once, errors)."""
    starts, inside, peak, errors = [], [0], [0], [0]
    lock = threading.Lock()

    def one(i):
        try:
            with pacers[i % len(pacers)]:
                with lock:
                    starts.append(time.time())
                    inside[0] += 1
                    peak[0] = max(peak[0], inside[0])
                time.sleep(hold)
                with lock:
                    inside[0] -= 1
                if fail_every and i % fail_every == 0:
                    raise ValueError("the call failed")
        except ValueError:
            with lock:
                errors[0] += 1

    ths = [threading.Thread(target=one, args=(i,)) for i in range(n)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    return sorted(starts), peak[0], errors[0]


def busiest_second(starts):
    return max(sum(1 for t in starts if s <= t < s + 1.0) for s in starts)


def main() -> int:
    passed, failed = [], []

    def check(name, ok, detail=""):
        (passed if ok else failed).append(name)
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))

    eng = create_engine(os.environ["RFONE_DATABASE_URL"])

    # ---- before the migration: no pace tables, each worker paces itself, nothing crashes
    p = clover_pos.SharedPacer("MD1", 20, 3, clover_pos.Pacer(50, 2))
    starts, peak, _ = run_calls([p], 4)
    check("no pace tables yet: the calls still go through, paced by the worker itself",
          len(starts) == 4 and p.fallback_calls == 4 and p.shared_calls == 0 and peak <= 2, (p.fallback_calls, peak))

    # ---- the tables exist (migration applied): the same worker picks the shared line up again after a while
    pm.PosCloverPace.__table__.metadata.create_all(eng, tables=PACE_TABLES)
    with p:
        pass
    check("right after a failure the worker keeps its own pace for a while (no database storm)", p.shared_calls == 0)
    p._down_until = 0.0
    with p:
        pass
    check("once the tables exist the worker uses the shared line", p.shared_calls == 1)

    # ---- four workers, one line: rate and at-once limits hold for all of them together
    workers = [clover_pos.SharedPacer("MD", 10, 3, clover_pos.Pacer(50, 5)) for _ in range(4)]
    t0 = time.time()
    starts, peak, _ = run_calls(workers, 24, hold=0.2)
    took = time.time() - t0
    check("four workers together never run more than the at-once limit", peak <= 3, peak)
    check("four workers together stay at the rate (at most rate + 1 calls in any second)",
          busiest_second(starts) <= 11, busiest_second(starts))
    check("24 calls at 10 a second take about 2.3 s, not 4 x faster", 2.0 <= took < 4.5, took)
    check("every call went through the shared line", sum(w.shared_calls for w in workers) == 24
          and sum(w.fallback_calls for w in workers) == 0)
    with eng.connect() as c:
        held = c.execute(text("SELECT count(*) FROM pos_clover_slots WHERE merchant_id = 'MD' AND holder IS NOT NULL")).scalar()
        nslots = c.execute(text("SELECT count(*) FROM pos_clover_slots WHERE merchant_id = 'MD'")).scalar()
    check("every slot is given back after the calls", held == 0, held)
    check("one slot row per at-once place", nslots == 3, nslots)

    # ---- an error inside a call gives the slot back
    w = clover_pos.SharedPacer("MDERR", 50, 2, clover_pos.Pacer(50, 2))
    _, _, errors = run_calls([w], 6, hold=0.01, fail_every=2)
    with eng.connect() as c:
        held = c.execute(text("SELECT count(*) FROM pos_clover_slots WHERE merchant_id = 'MDERR' AND holder IS NOT NULL")).scalar()
    check("a call that fails still gives its slot back", errors == 3 and held == 0, (errors, held))

    # ---- a dead worker's slot comes back when its lease runs out
    dead = clover_pos.SharedPacer("MDDEAD", 50, 2, clover_pos.Pacer(50, 2))
    with dead:
        pass
    with eng.begin() as c:
        c.execute(text("UPDATE pos_clover_slots SET holder = 'dead-worker', lease_until = :t WHERE merchant_id = 'MDDEAD'"),
                  {"t": time.time() + 0.6})
    t0 = time.time()
    with dead:
        waited = time.time() - t0
    check("all slots held by a dead worker: the next call waits for the lease, then goes", 0.5 <= waited < 2.0, waited)
    with eng.begin() as c:
        c.execute(text("UPDATE pos_clover_slots SET holder = 'dead-worker', lease_until = :t WHERE merchant_id = 'MDDEAD'"),
                  {"t": time.time() - 1})
    t0 = time.time()
    with dead:
        waited = time.time() - t0
    check("an expired lease is free at once", waited < 0.3, waited)

    # ---- two restaurants do not wait on each other
    a = clover_pos.SharedPacer("WPX", 5, 1, clover_pos.Pacer(50, 1))
    b = clover_pos.SharedPacer("MDX", 5, 1, clover_pos.Pacer(50, 1))
    t0 = time.time()
    starts, _, _ = run_calls([a, b], 4, hold=0.01)
    check("two restaurants each have their own line (4 calls at 5 a second each take about 0.2 s)",
          time.time() - t0 < 0.6, time.time() - t0)

    # ---- the line in the database is the same whoever asks
    with eng.connect() as c:
        rows = c.execute(text("SELECT merchant_id FROM pos_clover_pace ORDER BY merchant_id")).scalars().all()
    check("one pace row per restaurant", rows == sorted(set(rows)) and {"MD", "MDX", "WPX"} <= set(rows), rows)

    # ---- the database goes away mid-service: the worker falls back, nothing is lost
    gone = clover_pos.SharedPacer("MDGONE", 50, 2, clover_pos.Pacer(50, 2))
    with gone:
        pass
    with eng.begin() as c:
        c.execute(text("DROP TABLE pos_clover_slots"))
    with gone:
        pass
    check("the pace tables vanish mid-service: the call still goes, on the worker's own pace",
          gone.shared_calls == 1 and gone.fallback_calls == 1, (gone.shared_calls, gone.fallback_calls))
    pm.PosCloverSlot.__table__.create(eng)

    # ---- settings: per restaurant, from the environment, one pacer per restaurant per worker
    clover_pos._PACERS.clear()
    for k in (clover_pos.RATE_ENV, clover_pos.CONCURRENT_ENV):
        os.environ.pop(k, None)
    d = clover_pos.pacer_for("D1")
    check("defaults: 14 a second and 4 at once for the whole restaurant, own pace 7 and 2 as the fallback",
          d.rate == 14 and d.concurrent == 4 and d.fallback.rate == 7, (d.rate, d.concurrent, d.fallback.rate))
    os.environ[clover_pos.RATE_ENV], os.environ[clover_pos.CONCURRENT_ENV] = "16", "5"
    clover_pos._PACERS.clear()
    e2 = clover_pos.pacer_for("D1")
    check("RFONE_POS_CLOVER_RATE / _CONCURRENT set the shared pace", e2.rate == 16 and e2.concurrent == 5)
    check("one pacer per restaurant in a worker", e2 is clover_pos.pacer_for("D1") and e2 is not clover_pos.pacer_for("D2"))
    os.environ.pop(clover_pos.RATE_ENV)
    os.environ.pop(clover_pos.CONCURRENT_ENV)
    clover_pos._PACERS.clear()

    off = clover_pos.SharedPacer("OFF", 0, 1, clover_pos.Pacer(0, 1))
    with off:
        pass
    check("rate 0 turns pacing off (no database at all)", off.shared_calls == 0 and off.fallback_calls == 0)

    eng.dispose()
    if clover_pos._PACE_ENGINE is not None:
        clover_pos._PACE_ENGINE.dispose()
    print(f"{len(passed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        try:
            os.remove(_DB)
        except OSError:
            pass
    sys.exit(code)

"""Controllo degli estratti da RFBank 18/12, adattato allo schema di Sviluppo."""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from . import monthly_source
from sqlalchemy import text, inspect
SHORT_HOLE_DAYS = 10                        # holes up to this length between inferred periods are normal
LONG_HOLE_DAYS = 31                         # a longer hole (or a whole calendar month) is asked about
TAIL_DAYS = 3                               # a Source ending this many days before the others is listed

GAP_MISSING_STATEMENT = "MISSING_STATEMENT"
GAP_POSSIBLE_MISSING = "POSSIBLE_MISSING"
GAP_START_UNKNOWN = "START_UNKNOWN"
GAP_NO_FILES = "NO_FILES"
GAP_AMAZON_REPORT = "AMAZON_REPORT"

FACT = "COVERAGE_FACT"
INTAKE = "INTAKE_FILE"
ANSWER_NO_MOVEMENTS = "NO_MOVEMENTS"
ANSWER_NOT_IN_USE = "NOT_IN_USE"
ANSWER_IN_USE_SINCE = "IN_USE_SINCE"
ANSWER_CLOSED = "CLOSED"
FACT_STATEMENT_PERIOD = "STATEMENT_PERIOD"
ANSWER_LABELS = {
    ANSWER_NO_MOVEMENTS: 'Non ci sono stati movimenti in queste date',
    ANSWER_NOT_IN_USE: 'Non in uso (da questa data, fino a nuovo avviso)',
    ANSWER_IN_USE_SINCE: 'In uso soltanto dal primo file',
    ANSWER_CLOSED: 'Chiuso / non più utilizzato',
}
_DECLARED = re.compile(r"(?<!\d)(20\d{6})(?!\d)\D{0,4}?(?:to\D{0,3})?(?<!\d)(20\d{6})(?!\d)", re.I)


def _label(instrument) -> str:
    digits = instrument.last_four or (instrument.external_account_identifier or "")[-4:]
    name = instrument.display_name or f"Source #{instrument.id}"
    return name if not digits or digits in name else f"{name} ··{digits}"


def _fmt(day: date | None) -> str:
    return day.strftime("%d %b %Y") if day else "—"


def declared_period(file_name: str | None) -> tuple[date, date] | None:
    """The period an export states in its file name: the first two dates YYYYMMDD in order, at most 400 days
    apart (`Chase3144_Activity20260101_20260930_20261007.csv`, `orders_from_20260101_to_20261026_….csv`). One date
    alone is a download date and states no period."""
    match = _DECLARED.search(file_name or "")
    if not match:
        return None
    try:
        start, end = (datetime.strptime(g, "%Y%m%d").date() for g in match.groups())
    except ValueError:
        return None
    return (start, end) if start <= end and (end - start).days <= 400 else None

# ---------------------------------------------------------------------------
# Completeness
# ---------------------------------------------------------------------------

@dataclass
class Gap:
    """One blocking request: what to upload (or answer) and why."""

    kind: str
    source_id: int | None
    source: str
    start: date
    end: date
    reason: str
    answers: tuple = ()

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.source_id or 0}:{self.start.isoformat()}:{self.end.isoformat()}"

    @property
    def after(self) -> date:
        """The day after the gap: for a START_UNKNOWN gap, the first day of the Source's files."""
        return self.end + timedelta(days=1)

    @property
    def request(self) -> str:
        dates = f"{_fmt(self.start)} – {_fmt(self.end)}"
        if self.kind == GAP_AMAZON_REPORT:
            return f"Carica un report ordini Amazon Business che copra {dates}."
        if self.kind == GAP_MISSING_STATEMENT:
            return f"Carica l’estratto di {self.source} per {dates}."
        if self.kind == GAP_NO_FILES:
            return f"Carica il file di {self.source} per {dates}, oppure indica perché non è presente."
        if self.kind == GAP_START_UNKNOWN:
            return f"{self.source}: carica il file per {dates}, oppure indica da quando è in uso."
        return f"{self.source}: carica il file per {dates}, oppure conferma che non ci sono stati movimenti."


@dataclass
class FilePeriod:
    batch_id: int
    file_name: str
    first: date
    last: date
    start: date
    end: date
    basis: str            # DECLARED (file name) / CONFIRMED (a person) / MOVEMENTS (first and last movement)
    note: str = ""


@dataclass
class SourceCoverage:
    source_id: int
    source: str
    kind: str
    files: list = field(default_factory=list)
    intervals: list = field(default_factory=list)   # [start, end, proven]
    required_from: date | None = None
    required_to: date | None = None
    status: str = ""


@dataclass
class Completeness:
    window_start: date | None
    window_end: date | None
    sources: list
    gaps: list
    uncertainties: list
    notes: list
    report_gaps: list = field(default_factory=list)

    @property
    def has_data(self) -> bool:
        return self.window_end is not None

    @property
    def ready(self) -> bool:
        return self.has_data and not self.gaps


def _merge(intervals) -> list[list]:
    """Merge [start, end, proven] intervals that touch; a merged interval is proven only where all parts are."""
    out: list[list] = []
    for start, end, proven in sorted(intervals, key=lambda x: (x[0], x[1])):
        if out and start <= out[-1][1] + timedelta(days=1):
            out[-1][1] = max(out[-1][1], end)
            out[-1][2] = out[-1][2] and proven
        else:
            out.append([start, end, proven])
    return out


def _subtract(span: tuple[date, date], covered: list) -> list[tuple[date, date]]:
    """The parts of `span` that no interval of `covered` (start, end, …) covers."""
    holes, cursor = [], span[0]
    for c in sorted(covered, key=lambda x: x[0]):
        if c[1] < cursor:
            continue
        if c[0] > span[1]:
            break
        if c[0] > cursor:
            holes.append((cursor, min(c[0] - timedelta(days=1), span[1])))
        if c[1] >= span[1]:
            return holes
        cursor = max(cursor, c[1] + timedelta(days=1))
    if cursor <= span[1]:
        holes.append((cursor, span[1]))
    return holes


def _whole_month_inside(start: date, end: date) -> bool:
    first = start if start.day == 1 else (start.replace(day=1) + timedelta(days=32)).replace(day=1)
    last_of_month = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    return last_of_month <= end


def facts(session: Session) -> list[dict]:
    """The coverage facts people stated, oldest first."""

    if not inspect(session.connection()).has_table("bank_work_facts"):
        return []
    return [dict(json.loads(payload), id=identity) for identity,payload in
            session.execute(text("SELECT id,payload FROM bank_work_facts ORDER BY id"))]

def _fact_ranges(session: Session, all_facts: list[dict]) -> dict[int, list]:
    """Per Source, the dates people stated need nessun file: facts, and earlier month resolutions."""
    out: dict[int, list] = defaultdict(list)
    for f in all_facts:
        if f.get("fact") == ANSWER_NO_MOVEMENTS:
            out[f["source_id"]].append((date.fromisoformat(f["start"]), date.fromisoformat(f["end"]), True))
        elif f.get("fact") == ANSWER_NOT_IN_USE:
            # "Not in use" holds until further notice: later days are not asked again (a file of the Source
            # still counts for its own days).
            out[f["source_id"]].append((date.fromisoformat(f["start"]), date.max, True))
    for coverage, month in session.execute(select(m.BankMonthlyInstrumentCoverage, m.BankMonthlySourcePeriod.period_month)
                                           .join(m.BankMonthlySourcePeriod,
                                                 m.BankMonthlySourcePeriod.id == m.BankMonthlyInstrumentCoverage.period_id)):
        if coverage.resolution in (m.RESOLUTION_NO_ACTIVITY, m.RESOLUTION_NOT_EXPECTED):
            start, end = monthly_source.period_bounds(int(month[:4]), int(month[5:7]))
            out[coverage.payment_instrument_id].append((start, end, True))
    return out


def file_periods(session: Session, all_facts: list[dict] | None = None) -> dict[int | None, list[FilePeriod]]:
    """Every accepted bank file with the period it proves, per Source."""
    confirmed = {f["batch_id"]: f for f in (all_facts if all_facts is not None else facts(session))
                 if f.get("fact") == FACT_STATEMENT_PERIOD and f.get("batch_id")}
    out: dict[int | None, list[FilePeriod]] = defaultdict(list)
    for b in session.scalars(select(m.BankImportBatch).where(
            m.BankImportBatch.status != "REJECTED", m.BankImportBatch.date_range_start.is_not(None),
            m.BankImportBatch.date_range_end.is_not(None)).order_by(m.BankImportBatch.id)):
        first, last = b.date_range_start, b.date_range_end
        fp = FilePeriod(b.id, b.original_file_name, first, last, first, last, "MOVEMENTS")
        if b.id in confirmed:
            fp.start, fp.end = date.fromisoformat(confirmed[b.id]["start"]), date.fromisoformat(confirmed[b.id]["end"])
            fp.basis = "CONFIRMED"
        else:
            declared = declared_period(b.original_file_name)
            if declared and declared[0] <= first and last <= declared[1]:
                fp.start, fp.end, fp.basis = declared[0], declared[1], "DECLARED"
            elif declared:
                fp.note = "Le date nel nome non comprendono tutti i movimenti."
        out[b.payment_instrument_id].append(fp)
    return out


def window(session: Session, periods: dict | None = None) -> tuple[date | None, date | None]:
    """Work start (control start, or first day any bank file covers) and the last day any bank file covers."""
    periods = periods if periods is not None else file_periods(session)
    all_files = [fp for files in periods.values() for fp in files]
    if not all_files:
        return None, None
    control = monthly_source.get_control_start_month(session)
    start = monthly_source.period_bounds(int(control[:4]), int(control[5:7]))[0] if control else \
        min(fp.start for fp in all_files)
    end = max(fp.end for fp in all_files)
    return (start, end) if start <= end else (None, None)


def _stated_start(instrument, first_posting: date | None, all_facts: list[dict]) -> date | None:
    """When a person said the Source came into use: an IN_USE_SINCE fact, or a start date recorded earlier than
    its first movement (a derived "birth" equal to the first movement proves nothing)."""
    stated = [date.fromisoformat(f["start"]) for f in all_facts
              if f.get("fact") == ANSWER_IN_USE_SINCE and f.get("source_id") == instrument.id]
    if stated:
        return stated[-1]
    start = instrument.effective_start_date
    return start if start and (first_posting is None or start < first_posting) else None


def completeness(session: Session) -> Completeness:
    all_facts = facts(session)
    periods = file_periods(session, all_facts)
    start, end = window(session, periods)
    notes = []
    if start is None:
        return Completeness(None, None, [], [], [], notes)
    stated_no_file = _fact_ranges(session, all_facts)
    inferred = sum(1 for files in periods.values() for fp in files if fp.basis == "MOVEMENTS")
    if inferred:
        notes.append(f"Per {inferred} file il periodo è ricavato dal primo e dall’ultimo movimento. "
                     "Sono coperti solo i giorni compresi tra queste date.")
    sources, gaps, uncertainties = [], [], []
    for instrument in monthly_source.relevant_instruments(session):
        files = periods.get(instrument.id, [])
        cov = SourceCoverage(instrument.id, _label(instrument), instrument.instrument_type, files)
        cov.intervals = _merge((fp.start, fp.end, fp.basis != "MOVEMENTS") for fp in files)
        sources.append(cov)
        closed_end = instrument.effective_end_date if instrument.status == "INACTIVE" else None
        closed = instrument.status == "INACTIVE" and instrument.lifecycle_end_reason is not None
        first_posting = monthly_source.first_posting_date(session, instrument.id)
        stated = _stated_start(instrument, first_posting, all_facts)
        req_from = max(start, stated) if stated else start
        answered = stated_no_file.get(instrument.id, [])
        if closed and (closed_end is None or closed_end < req_from) and not files:
            cov.status = "chiuso"
            continue
        if not files:
            if stated and stated > end:
                cov.status = "non ancora in uso"
                continue
            holes = _subtract((req_from, end), answered)
            if not holes:
                cov.status = "nessun file necessario (risposta registrata)"
                continue
            cov.status = "nessun file"
            for h_start, h_end in holes:
                gaps.append(Gap(GAP_NO_FILES, instrument.id, cov.source, h_start, h_end,
                                f"Bank non ha file né movimenti di {cov.source}. L’assenza di movimenti "
                                "non dimostra che manchino dati o che il conto sia inutilizzato: indica la situazione corretta.",
                                answers=(ANSWER_NOT_IN_USE, ANSWER_NO_MOVEMENTS, ANSWER_CLOSED)))
            continue
        req_to = min(cov.intervals[-1][1], closed_end) if closed_end else cov.intervals[-1][1]
        cov.required_from, cov.required_to = req_from, req_to
        covered = cov.intervals + [(a, b, True) for a, b, _ in answered]
        first_file = cov.intervals[0][0]
        if not stated and req_from < first_file:
            # The first movement does not prove when the Source opened.
            opening = [h for h in _subtract((req_from, first_file - timedelta(days=1)), answered)]
            for h_start, h_end in opening:
                days = (h_end - h_start).days + 1
                if days <= SHORT_HOLE_DAYS:
                    continue   # the first movement a few days into the work: normal
                if days <= LONG_HOLE_DAYS and not _whole_month_inside(h_start, h_end):
                    uncertainties.append(dict(
                        source_id=instrument.id, start=h_start, end=h_end,
                        text=f"{cov.source}: i file iniziano il {_fmt(first_file)}, {days} giorni dopo l’inizio del controllo. "
                             f"Se hai un estratto per {_fmt(h_start)} – {_fmt(h_end)}, caricalo."))
                    continue
                gaps.append(Gap(GAP_START_UNKNOWN, instrument.id, cov.source, h_start, h_end,
                                f"I file di {cov.source} iniziano il {_fmt(first_file)}, mentre il controllo parte dal "
                                f"{_fmt(start)}. Non è stata dichiarata una data di inizio: il primo movimento non dimostra "
                                "quando il conto o la carta sono entrati in uso.",
                                answers=(ANSWER_IN_USE_SINCE, ANSWER_NO_MOVEMENTS)))
            covered.append((req_from, first_file - timedelta(days=1), True))   # asked above, not twice
        for h_start, h_end in _subtract((req_from, req_to), covered):
            days = (h_end - h_start).days + 1
            before = next((iv for iv in reversed(cov.intervals) if iv[1] < h_start), None)
            after = next((iv for iv in cov.intervals if iv[0] > h_end), None)
            proven = bool(before and after and before[2] and after[2])
            if proven:
                gaps.append(Gap(GAP_MISSING_STATEMENT, instrument.id, cov.source, h_start, h_end,
                                "Queste date sono comprese tra due estratti che dichiarano il proprio periodo: "
                                "manca un estratto.", answers=(ANSWER_NO_MOVEMENTS,)))
            elif days > LONG_HOLE_DAYS or _whole_month_inside(h_start, h_end):
                gaps.append(Gap(GAP_POSSIBLE_MISSING, instrument.id, cov.source, h_start, h_end,
                                f"Nessun file di {cov.source} copre questi {days} giorni e i file non dichiarano il proprio "
                                "periodo. I giorni senza movimenti non dimostrano l’assenza di un file: indica "
                                "la situazione corretta.", answers=(ANSWER_NO_MOVEMENTS,)))
            elif days > SHORT_HOLE_DAYS:
                uncertainties.append(dict(
                    source_id=instrument.id, start=h_start, end=h_end,
                    text=f"{cov.source}: nessun movimento dal {_fmt(h_start)} al {_fmt(h_end)} ({days} giorni). I file "
                         "non dichiarano il periodo: Bank non può sapere se manca un estratto. Se un estratto "
                         "copre questi giorni, caricalo."))
        cov.status = "controllato fino al " + _fmt(req_to)
        if (end - req_to).days > TAIL_DAYS:
            uncertainties.append(dict(
                source_id=instrument.id, start=req_to + timedelta(days=1), end=end, tail=True,
                text=f"{cov.source}: i dati terminano il {_fmt(req_to)} (gli altri file arrivano al {_fmt(end)}). Il controllo arriva "
                     f"fino al {_fmt(req_to)}; carica un file più recente quando disponibile."))
    return Completeness(start, end, sources, gaps, uncertainties, notes)

def record_fact(session: Session, *, source_id: int, fact: str, start: date, end: date | None,
                account_id: int | None, note: str | None = None, batch_id: int | None = None) -> dict:
    """Record a person's factual statement, traced (who, when, what). The caller commits.

    NO_MOVEMENTS covers [start, end]; NOT_IN_USE holds from `start` until further notice (`end` is kept as the
    date it was stated for); IN_USE_SINCE also writes the Source's start date (explicit
    configuration); CLOSED closes the Source through the existing lifecycle (`monthly_source.set_source_active`);
    STATEMENT_PERIOD states the period of one file of the Source and must contain its movements."""
    instrument = session.get(m.PaymentInstrument, source_id)
    if instrument is None or not instrument.is_payment_source:
        raise ValueError("Questa richiesta non è più attuale: ricarica la pagina.")
    if fact not in (ANSWER_NO_MOVEMENTS, ANSWER_NOT_IN_USE, ANSWER_IN_USE_SINCE, ANSWER_CLOSED, FACT_STATEMENT_PERIOD):
        raise ValueError("Scegli una delle risposte disponibili.")
    end = end or start
    if end < start:
        raise ValueError("La data finale precede quella iniziale.")
    if fact == FACT_STATEMENT_PERIOD:
        batch = session.get(m.BankImportBatch, batch_id or 0)
        if batch is None or batch.payment_instrument_id != source_id:
            raise ValueError("Il file non appartiene a questo conto o carta.")
        if not (start <= batch.date_range_start and batch.date_range_end <= end):
            raise ValueError(f"Il periodo deve comprendere i movimenti del file ({_fmt(batch.date_range_start)} – "
                             f"{_fmt(batch.date_range_end)}).")
    if fact == ANSWER_IN_USE_SINCE:
        instrument.effective_start_date = start
    if fact == ANSWER_CLOSED:
        monthly_source.set_source_active(session, instrument=instrument, active=False)
    data = dict(source_id=source_id, source=_label(instrument), fact=fact, start=start.isoformat(),
                end=end.isoformat(), batch_id=batch_id, note=(note or "").strip()[:500] or None,
                account_id=account_id, at=datetime.now(timezone.utc).isoformat(timespec="seconds"))

    session.execute(text("CREATE TABLE IF NOT EXISTS bank_work_facts (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)"))
    session.execute(text("INSERT INTO bank_work_facts(payload) VALUES (:payload)"), {"payload": json.dumps(data)})
    session.flush()
    return data

"""Lettori locali ricavati da RFBank del 18 dicembre. Nessuna chiamata esterna."""
import csv
import io
import re
from io import BytesIO, StringIO
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zipfile import ZipFile

COLUMNS = {
    "Pay Frequency": "pay_frequency", "Department": "department", "Check Date": "check_date_original",
    "Name": "name", "Hours": "hours", "Total Paid": "total_paid_minor", "Tax Withheld": "tax_withheld_minor",
    "Deductions": "deductions_minor", "Net Pay": "net_pay_minor",
    "Payment Details/Check No": "payment_details_original", "Employer Liability": "employer_liability_minor",
    "Total Expenses": "total_expenses_minor",
}
AMOUNTS = ("total_paid_minor", "tax_withheld_minor", "deductions_minor", "net_pay_minor",
           "employer_liability_minor", "total_expenses_minor")
REQUIRED = ("Name", "Check Date", "Net Pay")

def _json_cell(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def _decimal(v):
    if v is None or (isinstance(v, str) and not v.strip()):
        return Decimal(0)
    d = Decimal(str(v).replace(",", "").strip())
    if not d.is_finite():
        raise InvalidOperation()
    return d


def _cents(v):
    d = _decimal(v) * 100
    if d != d.to_integral_value():
        raise InvalidOperation()
    return int(d)


def _check_date(v):
    """('2026-01-21', is_void) from '01/21/2026 ' or '01/21/2026  - Void' or a real date cell."""
    if isinstance(v, datetime):
        return v.date().isoformat(), False
    if isinstance(v, date):
        return v.isoformat(), False
    raw = str(v or "").strip()
    void = bool(re.search(r"-\s*Void$", raw, flags=re.I))
    day = re.sub(r"\s*-\s*Void$", "", raw, flags=re.I).strip()
    return datetime.strptime(day, "%m/%d/%Y").date().isoformat(), void


def _parse_sheet(sheet):
    if (sheet.max_column or 0) > 256 or (sheet.max_row or 0) > 100000:
        raise ValueError("Il foglio supera il limite di 100.000 righe o 256 colonne.")
    rows = list(sheet.values)
    meta = {"company": "", "report_title": "", "period_from": "", "period_to": ""}
    header_index = None
    for i, row in enumerate(rows[:32]):
        cells = [str(v or "").strip() for v in (row or ())]
        for v in cells:
            if v.startswith("Company:"):
                meta["company"] = v.partition(":")[2].strip()
            elif v.startswith("Report:"):
                meta["report_title"] = v.partition(":")[2].strip()
            elif v.startswith("Check Dates From:"):
                meta["period_from"] = v.partition(":")[2].strip()
            elif v.startswith("To:"):
                meta["period_to"] = v.partition(":")[2].strip()
        if set(REQUIRED) <= set(cells):
            header_index = i
            break
    is_summary = (sheet.title.strip().casefold() == "payroll summary"
                  or meta["report_title"].casefold() == "payroll summary")
    if header_index is None or not is_summary:
        return None
    headers = [str(v or "").strip() for v in rows[header_index]]
    position = {h: i for i, h in enumerate(headers) if h}
    lines, declared, declared_count = [], None, None
    pending_totals = False
    for i in range(header_index + 1, len(rows)):
        row = list(rows[i] or ())
        cell = lambda h: row[position[h]] if h in position and position[h] < len(row) else None
        first = str(row[0] if row else "").strip()
        if first.startswith("Company Totals and Count"):
            declared_count = int(re.search(r"(\d+)\s*$", first).group(1))
            pending_totals = True
            continue
        if pending_totals:
            if any(v not in (None, "") for v in row):
                declared = row
                pending_totals = False
            continue
        if declared is not None:
            break          # "Pay Frequency Totals" and anything after the company totals
        if not str(cell("Name") or "").strip() and not str(cell("Check Date") or "").strip():
            continue       # blank spacer row
        try:
            check_date, void = _check_date(cell("Check Date"))
            line = {"source_row": i + 1, "check_date": check_date, "is_void": void,
                    "raw": [_json_cell(v) for v in row]}
            for header, field in COLUMNS.items():
                value = cell(header)
                if field in AMOUNTS:
                    line[field] = _cents(value)
                elif field == "hours":
                    line[field] = str(_decimal(value))
                else:
                    line[field] = "" if value is None else str(value)
            if not line["name"].strip():
                raise ValueError()
        except (ValueError, InvalidOperation, AttributeError):
            raise ValueError(f"Riga {i + 1} del report ADP illeggibile (data, nominativo o importo).") from None
        line["name"] = line["name"].strip()
        line["pay_frequency"] = line["pay_frequency"].strip()
        line["department"] = line["department"].strip()
        line["check_date_original"] = line["check_date_original"].strip()
        # Original cell kept in payment_details_original; the normalized value only drops whitespace/nbsp.
        line["payment_details"] = line["payment_details_original"].replace("\xa0", " ").strip()
        lines.append(line)
    if not lines:
        raise ValueError("Il report ADP non contiene righe leggibili.")
    if declared is None or declared_count is None:
        raise ValueError("Il report ADP non contiene la riga 'Company Totals and Count': impossibile verificarlo.")
    totals = {}
    try:
        for header, field in COLUMNS.items():
            if field in AMOUNTS:
                totals[field] = _cents(declared[position[header]])
            elif field == "hours":
                totals[field] = str(_decimal(declared[position[header]]))
    except (KeyError, IndexError, ValueError, InvalidOperation):
        raise ValueError("Totali del report ADP illeggibili.") from None
    verify(lines, declared_count, totals)
    return dict(meta, headers=headers, lines=lines, declared_count=declared_count, declared_totals=totals)


def line_totals(lines):
    totals = {f: sum(line[f] for line in lines) for f in AMOUNTS}
    totals["hours"] = str(sum((Decimal(line["hours"]) for line in lines), Decimal(0)))
    return totals


def payment_count(lines):
    """ADP's "Count" counts the payments issued: rows that are not voids and have a net pay other than zero.
    Void rows and zero-net rows (e.g. pay fully absorbed by withholding) are kept but not counted by ADP."""
    return sum(1 for line in lines if not line["is_void"] and line["net_pay_minor"] != 0)


def verify(lines, declared_count, declared_totals):
    """Payment count and every economic total must equal the report's own totals row, to the cent."""
    if payment_count(lines) != declared_count:
        raise ValueError(f"Il report ADP dichiara {declared_count} pagamenti ma ne contiene {payment_count(lines)}.")
    computed = line_totals(lines)
    for field, value in declared_totals.items():
        same = Decimal(computed[field]) == Decimal(value) if field == "hours" else computed[field] == value
        if not same:
            raise ValueError(f"Totale '{field}' del report ADP non coincide con la somma delle righe.")


def parse_adp(content):
    import openpyxl
    # Read only workbook tables, never formulas, macros or links to other files.
    with ZipFile(BytesIO(content)) as archive:
        if sum(i.file_size for i in archive.infolist()) > 128 * 1024 * 1024:
            raise ValueError("Il report Excel supera la dimensione leggibile.")
    book = openpyxl.load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)
    try:
        for sheet in book:
            report = _parse_sheet(sheet)
            if report is not None:
                return report
    finally:
        book.close()
    raise ValueError("Formato Excel non riconosciuto. Per ADP scegli il report Payroll Summary.")


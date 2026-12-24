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

HEADERS = {'Date', 'Time', 'Name', 'Type', 'Status', 'Currency', 'Amount', 'Fees', 'Total', 'Transaction ID'}
MONEY = r'-?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}'


def minor(value):
    try:
        number = Decimal(str(value).replace(',', '').strip()) * 100
        if not number.is_finite() or number != number.to_integral_value():
            raise ValueError()
        return int(number)
    except (InvalidOperation, ValueError):
        raise ValueError('Importo PayPal non leggibile.') from None


def day(value):
    try:
        return datetime.strptime(value.strip(), '%m/%d/%Y').date().isoformat()
    except ValueError:
        raise ValueError('Data PayPal non leggibile.') from None


def parse_csv(content):
    try:
        text = content.decode('utf-8-sig')
    except UnicodeError:
        text = content.decode('cp1252')
    reader = csv.DictReader(StringIO(text, newline=''))
    if not HEADERS <= set(reader.fieldnames or []):
        raise ValueError('Formato CSV PayPal non riconosciuto: usa il report attività con Transaction ID.')
    events = []
    for number, row in enumerate(reader, 2):
        if not any(row.values()):
            continue
        try:
            if None in row or any(row.get(k) is None for k in HEADERS):
                raise ValueError('Colonne incomplete.')
            currency = row['Currency'].strip().upper()
            identifier = row['Transaction ID'].strip()
            if not identifier or not re.fullmatch(r'[A-Z]{3}', currency):
                raise ValueError('Transaction ID o valuta mancante.')
            amount, fees, total = (minor(row[k]) for k in ('Amount', 'Fees', 'Total'))
            if amount + fees != total:
                raise ValueError('Amount, Fees e Total non quadrano.')
            events.append(dict(transaction_id=identifier, date=day(row['Date']),
                time=row['Time'].strip(), timezone=row.get('TimeZone', '').strip(),
                name=row['Name'].strip(), type=row['Type'].strip(), status=row['Status'].strip(),
                currency=currency, amount_minor=amount, fees_minor=fees, total_minor=total,
                reference_id=row.get('Reference Txn ID', '').strip() or row.get('Reference Transaction ID', '').strip(),
                funding=[], raw=row, source_row=number))
        except ValueError as exc:
            raise ValueError(f'Riga PayPal {number}: {exc}') from None
    if not events:
        raise ValueError('Il CSV PayPal non contiene operazioni.')
    return dict(format='CSV', account=None, events=events)


def parse_pdf(content):
    try:
        from pypdf import PdfReader
    except ImportError:
        raise ValueError('Per leggere gli statement PayPal installa la dipendenza pypdf indicata in requirements-paypal.txt.') from None
    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted or len(reader.pages) > 100:
            raise ValueError('PDF protetto o con più di 100 pagine.')
        text = '\n'.join(p.extract_text() or '' for p in reader.pages)
    except Exception as exc:
        raise ValueError('Statement PDF PayPal non leggibile: serve un PDF testuale non protetto.') from exc
    if 'PAYPAL ACCOUNT' not in text or 'Statement Period' not in text:
        raise ValueError('Il PDF non è uno statement PayPal riconosciuto.')
    accounts = set(re.findall(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', text))
    if len(accounts) != 1:
        raise ValueError('Account PayPal assente o ambiguo nello statement.')
    # PayPal sometimes wraps the last digit of the year onto a separate line.
    events = []
    for page_number, page in enumerate(reader.pages, 1):
        body = re.sub(r'(\d{2}/\d{2}/202)\s+(\d)\b', r'\1\2', page.extract_text() or '')
        if 'ACCOUNT ACTIVITY' not in body:
            continue
        body = body.split('ACCOUNT ACTIVITY', 1)[1]
        first_event = len(events)
        for match in re.finditer(r'(?m)^\s*(\d{2}/\d{2}/\d{4})\s+(.+?)(?=\n\s*\d{2}/\d{2}/\d{4}\s|\Z)', body, re.S):
            date_text, block = match.groups()
            ids = re.findall(r'(?<!Ref )\bID:\s*([A-Z0-9]+)', block)
            totals = re.search(r'\b([A-Z]{3})\s+('+MONEY+r')\s+('+MONEY+r')\s+('+MONEY+r')', block)
            if len(ids) != 1 or not totals:
                raise ValueError(f'Operazione PDF non leggibile a pagina {page_number}; nessun dato importato.')
            prefix = re.split(r'\bID:', block, maxsplit=1)[0]
            funding = re.findall(r'([^\n]+?\bx-[0-9]{4})[^\n]*', prefix)
            description = re.split(r'\n[^\n]*\bx-[0-9]{4}', prefix, maxsplit=1)[0]
            description = ' '.join(description.split())
            kind, sep, name = description.partition(':')
            ref = re.search(r'\bRef ID:\s*([A-Z0-9]+)', block)
            currency, amount, fees, total = totals.groups()
            if minor(amount) + minor(fees) != minor(total):
                raise ValueError('Totali incoerenti nello statement PayPal.')
            events.append(dict(transaction_id=ids[0], date=day(date_text), time=None, timezone=None,
                name=name.strip() if sep else '', type=kind.strip(), status=None,
                currency=currency, amount_minor=minor(amount), fees_minor=minor(fees), total_minor=minor(total),
                reference_id=ref.group(1) if ref else '', funding=[' '.join(f.split()) for f in funding],
                source_page=page_number))
        expected = len(re.findall(r'(?<!Ref )\bID:\s*[A-Z0-9]+', body))
        if len(events) - first_event != expected:
            raise ValueError(f'Non tutte le operazioni sono leggibili a pagina {page_number}; nessun dato importato.')
    if not events:
        raise ValueError('Nessuna operazione leggibile: usa lo statement PDF testuale o il CSV attività.')
    return dict(format='PDF', account=next(iter(accounts)), events=events)

AMAZON_HEADERS = {'Order Date', 'Order ID', 'Charge Identifier', 'Title', 'ASIN'}

def parse_report(content):
    if len(content) > 25 * 1024 * 1024:
        raise ValueError('Amazon report exceeds 25 MB.')
    try:
        reader = csv.DictReader(io.StringIO(content.decode('utf-8-sig')), strict=True)
        headers = [h.strip() for h in (reader.fieldnames or [])]
        if len(headers) != len(set(headers)) or not AMAZON_HEADERS <= set(headers):
            raise ValueError('Usa il report Amazon Business con Order Date, Order ID, Charge Identifier, Title e ASIN.')
        reader.fieldnames = headers
        rows = []
        for line, raw in enumerate(reader, 2):
            if None in raw or any(v is None for v in raw.values()):
                raise ValueError(f'Riga Amazon {line}: numero di colonne errato.')
            row = {k: v.strip() for k, v in raw.items()}
            if not any(row.values()):
                continue
            code = row['Charge Identifier'].upper()
            if code in ('N/A', 'NA', 'NONE', 'NULL', '-'):
                code = ''
            # Blank codes are preserved: unpaid/not yet charged orders can be in an export.
            if code and not re.fullmatch(r'[A-Z0-9]+', code):
                raise ValueError(f'Riga Amazon {line}: Charge Identifier non valido.')
            if not row['Order ID'] or not row['Order Date'] or not row['Title']:
                raise ValueError(f'Riga Amazon {line}: manca ordine, data o titolo del prodotto.')
            rows.append(dict(line=line, charge=code, fields=row))
            if len(rows) > 50000:
                raise ValueError('Il report Amazon supera 50.000 righe.')
    except (UnicodeError, csv.Error) as exc:
        raise ValueError('CSV Amazon illeggibile.') from exc
    if not rows:
        raise ValueError('Il report Amazon non contiene prodotti.')
    return dict(columns=headers, rows=rows,
                charges=len({r['charge'] for r in rows if r['charge']}),
                without_code=sum(not r['charge'] for r in rows))

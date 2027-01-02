"""Convert searchable PDF guides to editable Training draft lessons. No OCR or publishing."""
import io
import re
from pathlib import Path
from pypdf import PdfReader

MAX_PAGES = 80
MAX_TEXT_CHARS = 800_000
MAX_FILE_BYTES = 25 * 1024 * 1024
HEADING = re.compile(r'^\s*(\d{1,2})\.\s+(.{3,150}?)\s*$')
PAGE_NO = re.compile(r'^\d{1,3}$')
HEADER = re.compile(r"^(?:ROME[’']?S FLAVOURS\s*/\s*MOUNT DORA|SERVER REFERENCE GUIDE|Internal training draft\s*•\s*December 2026)$", re.I)


def _clean_page(page_text):
    lines = []
    for line in page_text.splitlines():
        stripped = line.strip()
        if not stripped or PAGE_NO.fullmatch(stripped) or HEADER.fullmatch(stripped):
            if not stripped and lines and lines[-1] != '':
                lines.append('')
            continue
        lines.append(stripped)
    return '\n'.join(lines).strip()


def parse_pdf(file_bytes, filename='training.pdf'):
    """Pure parser: returns editable title/description/objective/lessons, without DB writes."""
    if not file_bytes or len(file_bytes) > MAX_FILE_BYTES or not file_bytes.startswith(b'%PDF-'):
        raise ValueError('Select a valid PDF no larger than 25 MB.')
    try:
        reader = PdfReader(io.BytesIO(file_bytes), strict=False)
        if reader.is_encrypted or not (1 <= len(reader.pages) <= MAX_PAGES):
            raise ValueError('Use an unencrypted PDF containing 1 to 80 pages.')
        raw_pages = [page.extract_text() or '' for page in reader.pages]
        pages = [_clean_page(text) for text in raw_pages]
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError('Unable to read this PDF. Check that the file is intact.') from exc
    if sum(len(p) for p in pages) > MAX_TEXT_CHARS:
        raise ValueError('This PDF contains too much text to import.')
    if sum(len(p) for p in pages) < 100:
        raise ValueError('No searchable text was found. Run an OCR conversion before importing.')
    filename_stem = Path(filename).stem.replace('_', ' ').strip() or 'Imported PDF course'
    is_reference = len(pages) >= 2 and 'SERVER REFERENCE' in raw_pages[0].upper() and 'MOUNT DORA' in raw_pages[0].upper()
    lessons = []
    if is_reference:
        title = 'Server Reference Guide — Mount Dora'
        first = pages[0]
        purpose = re.search(r'Purpose\s*\n(.+?)(?=\nCONTENTS\b|\nImportant:|\Z)', first, re.S | re.I)
        description = ' '.join(purpose.group(1).split()) if purpose else 'Rome’s Flavours guest questions and culinary identity.'
        warning = re.search(r'Important:\s*(.+)', first, re.S | re.I)
        objective = 'Training draft — internal review only. Do not publish until the kitchen validates recipes, ingredients, allergens and permitted changes.'
        if warning:
            objective += '\n\nSource warning: ' + ' '.join(warning.group(1).split())
        current = None
        for page in pages[1:]:
            for line in page.splitlines():
                match = HEADING.match(line)
                if match and 1 <= int(match.group(1)) <= 15 and (
                    (current is None and int(match.group(1)) == 1)
                    or (current is not None and int(match.group(1)) == len(lessons) + 2)
                ):
                    if current:
                        current['text'] = current['text'].strip()
                        lessons.append(current)
                    current = dict(title=match.group(2).strip(), kind='text', text='', url='', file_id='', filename='')
                elif current is not None:
                    current['text'] += line + '\n'
        if current:
            current['text'] = current['text'].strip()
            lessons.append(current)
        if len(lessons) != 15:
            raise ValueError(f'Expected 15 sections in the Mount Dora guide, found {len(lessons)}. Review the PDF formatting.')
    else:
        title = filename_stem[:255]
        description = f'Editable text imported from {Path(filename).name}. Review its accuracy before release.'
        objective = 'Review and approve all imported lessons before publishing.'
        lessons = [dict(title=f'Page {i+1}', kind='text', text=p, url='', file_id='', filename='')
                   for i, p in enumerate(pages) if p]
    if not lessons or len(lessons) > 29 or any(len(x['text']) > 50000 for x in lessons):
        raise ValueError('The PDF exceeds the limits of the editable Training lesson editor.')
    return dict(title=title, description=description, objective=objective, lessons=lessons)

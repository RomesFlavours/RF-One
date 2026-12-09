"""Check that a quote given by the AI really comes from the CV.

The CV text comes from PDFs and Word files: curly apostrophes, long dashes,
bullets, hyphenated line breaks and stray spaces before commas. When the AI
copies a sentence it often tidies those characters. The words are the CV's,
only the typography differs. These checks ignore typography, never words:
a quote is accepted only if the same words appear in the same order in the CV.
"""
import re
import unicodedata

_CHARS = {
    '‘': "'", '’': "'", '‚': "'", '‛': "'", '′': "'", '`': "'", '´': "'",
    '“': '"', '”': '"', '„': '"', '‟': '"', '″': '"', '«': '"', '»': '"',
    '‐': '-', '‑': '-', '‒': '-', '–': '-', '—': '-', '―': '-', '−': '-',
    '•': ' ', '·': ' ', '▪': ' ', '●': ' ', '◦': ' ', '‣': ' ', '': ' ',
    '…': '...', ' ': ' ', ' ': ' ', ' ': ' ',
}
_DROP = dict.fromkeys(map(ord, '­​‌‍﻿'))
_ELLIPSIS = re.compile(r'\s*(?:\.\s*){3,}\s*|\s*\[\s*\.\.\.\s*\]\s*')


def canon(text):
    """Same words, same order; typography and spacing removed from the comparison."""
    text = unicodedata.normalize('NFKC', text or '').translate(_DROP)
    text = ''.join(_CHARS.get(ch, ch) for ch in text)
    text = re.sub(r'(\w)-\s*\n\s*(\w)', r'\1\2', text)          # "manage-\nment"
    text = re.sub(r'\s+', ' ', text)
    text = re.sub(r'\s+([,.;:!?)\]%])', r'\1', text)            # "30 years , 17"
    text = re.sub(r'([(\[])\s+', r'\1', text)
    text = re.sub(r'\s*-\s*', '-', text)                         # "2015 - 2019" / "2015-2019"
    return text.strip().casefold()


def _words(text):
    """Letters and digits only: the last, still literal, comparison."""
    return ' '.join(re.findall(r'\w+', canon(text)))


def _strip(quote):
    return quote.strip().strip('"\'“”‘’«»').strip()


def found(quote, text):
    """True only if the quote's words are in the CV, in the same order."""
    if not isinstance(quote, str):
        return False
    quote = _strip(quote)
    if len(quote) < 3:
        return False
    cv, cv_words = canon(text), _words(text)
    pieces = [p for p in _ELLIPSIS.split(quote) if p.strip()]
    if not pieces:
        return False
    for piece in pieces:
        piece = _strip(piece).rstrip('.,;:')
        if len(piece) < 3:
            continue
        if canon(piece) in cv:
            continue
        words = _words(piece)
        if not words or len(words) < 3 or f' {words} ' not in f' {cv_words} ':
            return False
    return True


def split(quotes, text):
    """(quotes found in the CV, quotes not found)."""
    kept, dropped = [], []
    for q in quotes if isinstance(quotes, list) else []:
        (kept if found(q, text) else dropped).append(q.strip() if isinstance(q, str) else q)
    return kept, dropped

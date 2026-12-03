"""Small text helpers used across the pipeline."""

from __future__ import annotations

import re
import unicodedata

_OOXML_ESCAPE = re.compile(r"_x([0-9A-Fa-f]{4})_")
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"',
                         "–": "-", "—": "-", " ": " ", "­": ""})


def clean_cell_text(value: str) -> str:
    """Undo OOXML escapes such as 'top_x0002_ic' and collapse whitespace."""
    value = _OOXML_ESCAPE.sub(lambda m: "" if int(m.group(1), 16) < 32 else chr(int(m.group(1), 16)), value)
    return " ".join(value.split())


def normalize_for_match(text: str) -> str:
    """Normalisation used to compare model quotes with source text."""
    text = unicodedata.normalize("NFKC", text).translate(_QUOTES).casefold()
    text = re.sub(r"[^\w%./:-]+", " ", text)
    return " ".join(text.split())


def normalize_question(text: str) -> str:
    """Key used to de-duplicate batch questions and cache answers."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip("?. ")


_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*(?:%)?")


_NUMBER_WORDS = {w: str(i) for i, w in enumerate([
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
    "sixteen", "seventeen", "eighteen", "nineteen", "twenty",
])}
_NUMBER_WORDS.update({"thirty": "30", "forty": "40", "fifty": "50", "sixty": "60", "ninety": "90",
                      "hundred": "100"})


def numbers_in(text: str, include_words: bool = False) -> set[str]:
    """Digits in the text; optionally small spelled-out numbers too ("seven" -> "7")."""
    found = {m.group(0).replace(",", "").rstrip("%") for m in _NUMBER.finditer(text)}
    if include_words:
        found |= {_NUMBER_WORDS[w] for w in re.findall(r"[a-z]+", text.casefold()) if w in _NUMBER_WORDS}
    return found


def spreadsheet_safe(value):
    """Neutralise CSV/Excel formula injection in exported cells.

    Answers and excerpts are copied from untrusted vendor documents. A cell that
    starts with = + - @ (or tab/CR) can execute as a formula when a customer opens
    the export in Excel, so we prefix it with an apostrophe.
    """
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value

"""Control / clause identifier extraction and normalisation.

Compliance questions are full of identifiers: ISO 27001 "5.1" or "A.5.1",
SOC 2 "CC6.1", NIST "AC-2", internal "IR-02". Lexical retrieval treats
"5.1" and "5.10" as near-identical, so we pull identifiers out explicitly
and normalise the spellings people actually use:

    A.5.1  -> 5.1        (ISO 27001 Annex A prefix is optional in practice)
    AC-01  -> ac-1       (leading zeros are formatting, not meaning)
    CC6.1  -> cc6.1

Version numbers and dates ("TLS 1.3", "v2.0", "26.05.2023") are excluded.
"""

from __future__ import annotations

import re

# SOC 2 trust services criteria: CC6.1, A1.2, PI1.3, C1.1, P4.2
_SOC2 = re.compile(r"(?<![\w.])(CC|PI|A|C|P)(\d{1,2})\.(\d{1,2})(?![\w]|\.\d)", re.IGNORECASE)
# Dotted numbers with optional short letter prefix: 5.1, 8.12, 4.2.1, A.5.1, A 5.1
_DOTTED = re.compile(r"(?<![\w.])(?:([A-Z])[.\s])?(\d{1,2}(?:\.\d{1,3}){1,3})(?![\w]|\.\d)", re.IGNORECASE)
# Hyphenated family IDs: AC-2, AC-02, IR-02, SC-7(3), A-1 (2 to 4 letters)
_HYPHEN = re.compile(r"(?<![\w-])([A-Z]{2,4})-(\d{1,3})(?:\((\d{1,2})\))?(?![\w-])", re.IGNORECASE)

# Words that make a following dotted number a version, not a clause.
_VERSION_WORDS = re.compile(
    r"(?:tls|ssl|version|ver|v|release|python|java|node|http|iso\s*\d{4,5}:?)\s*$", re.IGNORECASE
)


def _is_versionish(text: str, start: int) -> bool:
    return bool(_VERSION_WORDS.search(text[max(0, start - 14) : start]))


def extract_identifiers(text: str) -> list[tuple[str, int]]:
    """Return (normalised_id, char_offset) pairs in order of appearance."""
    found: list[tuple[str, int]] = []
    taken: list[range] = []

    def overlaps(a: int, b: int) -> bool:
        return any(a < r.stop and b > r.start for r in taken)

    for m in _SOC2.finditer(text):
        found.append((f"{m.group(1).lower()}{int(m.group(2))}.{int(m.group(3))}", m.start()))
        taken.append(range(m.start(), m.end()))

    for m in _HYPHEN.finditer(text):
        if overlaps(m.start(), m.end()):
            continue
        ident = f"{m.group(1).lower()}-{int(m.group(2))}"
        if m.group(3):
            ident += f"({int(m.group(3))})"
        found.append((ident, m.start()))
        taken.append(range(m.start(), m.end()))

    for m in _DOTTED.finditer(text):
        if overlaps(m.start(), m.end()):
            continue
        number = m.group(2)
        parts = number.split(".")
        # Dates such as 26.05.2023 and long decimals are not identifiers.
        if any(len(p) == 4 for p in parts) or (len(parts) == 3 and len(parts[2]) > 2):
            continue
        prefix = m.group(1)
        if prefix and prefix.upper() != "A":
            continue  # "B.5.1" is not a known scheme; avoid guessing
        if not prefix and _is_versionish(text, m.start()):
            continue
        found.append((".".join(str(int(p)) for p in parts), m.start()))
        taken.append(range(m.start(), m.end()))

    found.sort(key=lambda pair: pair[1])
    return found


def identifier_set(text: str) -> set[str]:
    return {ident for ident, _ in extract_identifiers(text)}


_LABEL_WORDS = frozenset([
    "nr", "no", "num", "number", "control", "ctrl", "section", "sec", "clause", "annex",
    "id", "ref", "reference", "criteria", "criterion", "article", "art",
    "requirement", "req", "item", "a",
])


def leading_identifiers(text: str, window: int = 30) -> set[str]:
    """Identifiers that *label* this text, as opposed to cross-references.

    "Nr. (A): 5.1 | Topic ..." and "5.1 Password policy" are labelled 5.1;
    "Exceptions to 5.1 must be approved" only mentions it.
    """
    out = set()
    for ident, pos in extract_identifiers(text):
        if pos > window:
            break
        words = re.findall(r"[a-z]+", text[:pos].casefold())
        if all(word in _LABEL_WORDS for word in words):
            out.add(ident)
        else:
            break
    return out

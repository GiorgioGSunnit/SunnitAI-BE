"""9 Dec 2026 (A1): the article headings of a law's raw text, counted independently of the parser, and the ones the
parse left without a section of their own.

A heading is a line that opens with
  - «Art. N» / «Articolo N» (capitalised), the estensione optional («Art. 21-nonies», «Art. 21 novies»), followed by
    nothing, a full stop, a dash, a parenthesis or a capital -- never a reference («Art. 5, comma 2», «Art. 12 del»);
  - «Art.» alone on its line with «N[-ext].» opening the next non-empty line (the c.p. 2026 print of 518-duodecies);
  - the code's sigla before a lower-case «art.»: «c.p.c. art. 127-ter. Deposito …» (the c.p.c. 2026 print);
  - for an inserted article printed without «Art.», the bare number WITH its estensione and a full stop, then the
    rubrica in capitals or a parenthesis: «391-bis. Agevolazione delle comunicazioni …» -- only when its number is the
    article open at that point and that article has no bare comma «N.» line before it (c.p.p. numbers its inserted
    commas «1-bis.», «2-ter.»: those are commas of the article open, whose number differs, or follow a comma «N.»), and
    never after a line ending in a reference («… del citato art.» / «1-ter. Successivamente …»).
    A bare number without estensione is never a heading here: it is a comma («1. Chiunque …»).

"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from lex_package.parsing_utils.article_suffix import SUFFIX, canonical_suffix

_EXT = SUFFIX[3:-1]          # the estensioni, longest first (article_suffix.py's table)
_TAIL_OK = r"(?:\s*$|\s*[.\-–—(\[]|\s+[A-ZÀ-Ý«\"(]|\s+(?i:abrogat|soppress|omissis))"   # the last: the parser's
ART_HEADING = re.compile(
    r"^\s*(?:Art\.|ART\.|Articolo|ARTICOLO)\s*(?P<num>\d+)(?![\d/])"
    r"(?:[-\s]*(?P<ext>(?i:" + _EXT + r"))\b)?(?=" + _TAIL_OK + r")")
BARE_INSERTED_HEADING = re.compile(
    r"^\s*(?P<num>\d+)\s*-\s*(?P<ext>(?i:" + _EXT + r"))\s*\.\s+(?=[A-ZÀ-Ý«\"(])")
_SECTION_NUMBER = re.compile(r"^(?:[a-z]+\d*-)?(?P<num>\d+(?:-[a-z]+)?)(?:\.0\.0)?$")


_SPLIT_ART = re.compile(r"^\s*(?:Art\.|ART\.|Articolo|ARTICOLO)\s*$")
_SPLIT_NUMBER = re.compile(r"^\s*(?P<num>\d+)(?:[-\s]*(?P<ext>(?i:" + _EXT + r"))\b)?\s*\.")
_SIGLA_ART = re.compile(r"^\s*c\.\s?p\.(?:\s?[cp]\.)?\s+art\.\s*"
                        r"(?=\d+(?:[-\s]*(?i:" + _EXT + r")\b)?\s*\.\s+[A-ZÀ-Ý«\"(])")
_COMMA = re.compile(r"^\s*(?P<num>\d+)\s*[.)](?:\s|$)")     # «1.» alone on its line too (TU previdenza art. 1)
# a line ending so continues a reference on the next line («… del citato art.» / «1-ter. Successivamente …»)
REFERENCE_END = re.compile(r"(?:\bartt?\.|\barticol[oi]|\bn\.|\bnn\.|\bcomm[ai]|\bdel|\bdell'|\bdi|\be|,)\s*$",
                           re.IGNORECASE)


# 10 Dec 2026 (A3): an amending law quotes the articles it inserts as «Art. 2196-quater (Disposizioni transitorie
# …). - 1. …» (D.Lgs. 95/2017, its 50 «Art. N (» lines): the rubrica in parentheses closed by «). -». Text of the
# amending article, never a heading of the law (none of the 72 law PDFs of 9-10 Dec prints its own articles so)
_QUOTED_OPEN = re.compile(r"^\s*(?:Art\.|ART\.|Articolo|ARTICOLO)\s*\d+(?:[-\s]*[A-Za-z]+)?\s*\.?\s*\(")
_QUOTED_CLOSE = re.compile(r"\)\s*\.\s*[-\u2013]\s")
QUOTED_WINDOW_LINES, QUOTED_WINDOW_CHARS = 4, 300


def quoted_article(lines: Sequence[str], i: int) -> bool:
    """True when the heading at lines[i] is an article an amending law quotes: «Art. N (Rubrica). - 1. …»."""
    if not _QUOTED_OPEN.match(lines[i] or ""):
        return False
    window = [x.strip() for x in lines[i:i + 3 * QUOTED_WINDOW_LINES] if (x or "").strip()][:QUOTED_WINDOW_LINES]
    window = " ".join(window)[:QUOTED_WINDOW_CHARS]
    return bool(_QUOTED_CLOSE.search(window))


def _number(m) -> str:
    return m.group("num") + (f"-{canonical_suffix(m.group('ext'))}" if m.group("ext") else "")


def heading_number(line: str) -> str | None:
    """The canonical number («391-bis») an «Art.» heading line opens (the sigla form included), else None. The bare
    inserted form needs its context: raw_headings."""
    line = line or ""
    sigla = _SIGLA_ART.match(line)
    if sigla:
        line = "Art. " + line[sigla.end():]
    m = ART_HEADING.match(line)
    return _number(m) if m else None


def _lines(pages):
    for page in pages:
        yield from (page.splitlines() if isinstance(page, str) else page)


def raw_headings(pages: Iterable[Sequence[str] | str]) -> list[str]:
    """Every heading number in reading order (a page as its lines or its text); repeats kept."""
    out: list[str] = []
    lines = list(_lines(pages))
    current, commas = None, set()            # the article open (its base number) and its bare commas seen
    previous = ""                            # the last non-empty line
    i = 0
    while i < len(lines):
        line = lines[i] or ""
        number = None if quoted_article(lines, i) else heading_number(line)
        if number is None and _SPLIT_ART.match(line):
            j = i + 1
            while j < len(lines) and not (lines[j] or "").strip():
                j += 1
            m = _SPLIT_NUMBER.match(lines[j] or "") if j < len(lines) else None
            if m:
                number, i = _number(m), j
        if number is None:
            m = BARE_INSERTED_HEADING.match(line)
            if (m and current is not None and int(m.group("num")) == current and m.group("num") not in commas
                    and not REFERENCE_END.search(previous)):
                number = _number(m)
        if number is not None:
            out.append(number)
            current, commas = int(re.match(r"\d+", number).group()), set()
        else:
            comma = _COMMA.match(line)
            if comma:
                commas.add(comma.group("num"))
        if line.strip():
            previous = line
        i += 1
    return out


def section_numbers(names: Iterable[str]) -> set[str]:
    """The article numbers that have a section of their own: «N» or «N.0.0», any sequence prefix."""
    out = set()
    for name in names:
        m = _SECTION_NUMBER.match(str(name or ""))
        if m:
            out.add(m.group("num"))
    return out


@dataclass
class Census:
    headings: list[str]                      # distinct heading numbers, in reading order
    sections: int                            # the sections the parse produced
    missing: list[str] = field(default_factory=list)   # headings with no section of their own

    @property
    def ok(self) -> bool:
        return not self.missing


_PREFIXED = re.compile(r"^[a-z]+\d*-(?P<num>\d+(?:-[a-z]+)?)(?:\.0\.0)?$")


def census(pages: Iterable[Sequence[str] | str], names: Sequence[str]) -> Census:
    """The headings with no section. «Art. 01» (a testo unico's approving decree printed again with a zero, D.P.R.
    131/1986) is covered by its own «01» or by the decree's article in a numbering of its own («decreto-1»)."""
    found = list(dict.fromkeys(raw_headings(pages)))
    have = section_numbers(names)
    prefixed = {m.group("num") for m in (_PREFIXED.match(str(n or "")) for n in names) if m}

    def covered(number: str) -> bool:
        return number in have or (number.startswith("0") and number.lstrip("0") in prefixed)
    return Census(headings=found, sections=len(names), missing=[n for n in found if not covered(n)])

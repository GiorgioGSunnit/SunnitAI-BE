import contextlib
import contextvars
import hashlib
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence, TYPE_CHECKING

try:
    from lex_package.parsing_utils.parser_banca import identify_repeated_headers_footers
except ModuleNotFoundError:  # pragma: no cover - fallback for test environments without PyMuPDF
    def identify_repeated_headers_footers(*args, **kwargs):
        return []

if TYPE_CHECKING:
    import fitz  # pragma: no cover

logger = logging.getLogger(__name__)
from lex_package.utils.pdf_extract import extract_page_text, is_normattiva_print
from lex_package.parsing_utils.article_suffix import ORDINAL, SUFFIX, canonical_suffix
from lex_package.parsing_utils.article_census import quoted_article

# Ho riscritto il parser incapsulando gli stati in oggetti dedicati per eliminare
# i side effect sparsi e rendere più prevedibile l'aggiunta dei placeholder.


# Ogni grafia delle estensioni latine (nonies/novies, quaterdecies/quattuordecies,
# ...), la più lunga per prima: article_suffix.py, la stessa tabella che V2 usa
# per cercare gli articoli. L'identificativo scritto è sempre quello canonico.
ARTICLE_PATTERN = re.compile(
    r"^(?P<denominazione>ART\.|Articolo)\s*"
    r"(?P<identificativo>\d+)"
    r"(?:[-\s]*(?P<estensione>" + SUFFIX + r")\b)?\.?(?:\s*.+)?\s*$",
    re.IGNORECASE,
)
_ESTENSIONI = SUFFIX[3:-1]
# Una riga apre un articolo solo con la rubrica scritta "Art." / "ART." /
# "Articolo" con l'iniziale maiuscola: un rinvio dentro una nota ("art. 409,
# quinto comma, c.p.p. ...", c.p.p. 2026 p. 6) apriva un falso articolo 409, e
# l'ordine della numerazione scartava poi tutte le rubriche vere da 35 a 408.
_CAPITALISED_HEADING = re.compile(r"^(?:A[Rr][Tt]\.|A(?:RTICOLO|rticolo))\s*\d")
# Dopo il numero (e l'estensione) una rubrica ha un punto, un trattino, una
# parentesi, una maiuscola o niente; un rinvio continua con una virgola o una
# parola minuscola ("art. 5 c.p.p.", "Art. 3, comma 2", "Art. 12 del decreto").
_REFERENCE_TAIL = re.compile(r"^\s*(?:[,;:]|[a-zà-ÿ])")
# ...salvo le parole con cui una rubrica dice che l'articolo non c'è più.
_HEADING_TAIL_WORDS = re.compile(r"^\s*(?:abrogat|soppress|omissis)", re.IGNORECASE)


def article_heading_match(line: str | None) -> re.Match | None:
    """ARTICLE_PATTERN's match when the line is a real article heading: the
    capitalised "Art." / "Articolo", and after the number (and estensione)
    nothing that reads as a reference -- else None."""
    if not line or not _CAPITALISED_HEADING.match(line):
        return None
    match = ARTICLE_PATTERN.search(line)
    if not match:
        return None
    tail = line[match.end("estensione") if match.group("estensione") else match.end("identificativo"):]
    if tail.startswith("."):
        return match
    if _REFERENCE_TAIL.match(tail) and not _HEADING_TAIL_WORDS.match(tail):
        return None
    return match
# Rubrica inline: "Art. 5 Definizioni" -> "Definizioni". L'estensione è una
# delle forme latine note, non una parola qualsiasi (altrimenti "Art. 1
# Approvazione del codice" perdeva "Approvazione").
INLINE_TITLE_PATTERN = re.compile(
    r"^(?:ART\.|Articolo)\s*\d+(?:[-\s]*(?:" + _ESTENSIONI + r")\b)?\.?\s*(.+)$",
    re.IGNORECASE,
)
# Lo stesso, con il numero e l'estensione interi: su "Art. 18" il pattern sopra
# torna indietro e prende "8" come rubrica (su "Art. 8-bis" prende "-bis"), così
# la rubrica vera, sulla riga dopo, finiva nel testo. Sulle 21 stampe Normattiva
# del 26 Nov 2026: 869 rubriche fatte di una cifra del numero e 144 fatte
# dell'estensione, su 1484 intestazioni. Si usa solo su una stampa Normattiva
# (pdf_extract.is_normattiva_print): sentenze, dottrina e CCNL restano come sono.
INLINE_TITLE_WHOLE_NUMBER_PATTERN = re.compile(
    r"^(?:ART\.|Articolo)\s*\d+(?!\d)(?:[-\s]*(?:" + _ESTENSIONI + r")\b)?\.?\s*"
    r"(?![-\s]*(?:" + _ESTENSIONI + r")\b)(.+)$",
    re.IGNORECASE,
)
# Lo stesso pattern a numero intero vale per ogni documento senza etichetta (nessun
# [PENALE] / [CIVILE] / [SPECIAL] / [CCNL] nel nome: una legge, una circolare), anche
# fuori da Normattiva: sul "Art. 18" il pattern di main prendeva "8" come rubrica. Un
# documento etichettato legge come main (sentenze, dottrina, CCNL: i percorsi
# etichettati restano byte per byte quelli di main). Lo decide il primo che lo sa:
# batch_ingest dal nome del documento (che il sidecar può dare), altrimenti parse.parse
# dal nome che riceve (untagged_document); chi usa RegulationParser direttamente legge
# come main.
TAG_PATTERN = re.compile(r"^\s*\[(?:PENALE|CIVILE|SPECIAL|CCNL)\]", re.IGNORECASE)
_UNTAGGED = contextvars.ContextVar("untagged_document", default=None)    # None: not decided


def tagged_name(name: str | None) -> bool:
    """The document name carries one of the four tags (a BOM before it aside)."""
    return bool(TAG_PATTERN.match(str(name or "").lstrip("\ufeff")))


def is_untagged() -> bool:
    """True only while an untagged document is being parsed (untagged_document decided so)."""
    return bool(_UNTAGGED.get())


@contextlib.contextmanager
def untagged_document(name: str | None):
    """While parsing the document *name*: an untagged one reads its inline rubrica with
    the whole number (INLINE_TITLE_WHOLE_NUMBER_PATTERN), a tagged one as main. A decision
    already made holds (batch_ingest's, by the document's name: the file name parse later
    receives may not carry the sidecar's tag)."""
    if _UNTAGGED.get() is not None:
        yield
        return
    token = _UNTAGGED.set(not tagged_name(name))
    try:
        yield
    finally:
        _UNTAGGED.reset(token)


# Testi consolidati in cui il decreto approva un codice allegato (es. D.Lgs.
# 104/2010, codice del processo amministrativo = Allegato 1): le rubriche sono
# "Allegato 1 - Art. 112 ..." e la numerazione riparte in ogni allegato.
ALLEGATO_ARTICLE_PATTERN = re.compile(
    r"^Allegato\s+(?P<allegato>\d+)\s*[-\u2013\u2014]\s*(?P<articolo>(?:ART\.|Articolo)\s+\d+.*)$",
    re.IGNORECASE,
)
# Intestazione nuda di un allegato, eventualmente con note: "Allegato 2 [371]".
ALLEGATO_HEADING_PATTERN = re.compile(
    r"^Allegato\s+\d+(?:\s*\[\d+\])*\s*$", re.IGNORECASE
)
MIN_ALLEGATO_ARTICLES = 3
MAIN_ALLEGATO = 1

# Una seconda numerazione nello stesso PDF (preleggi e poi codice civile; codice
# e poi disposizioni di attuazione; decreto e poi allegato): un "Art. 1" senza
# estensione, dopo un numero più alto, apre una nuova sequenza se una delle
# righe non vuote che lo precedono è un'intestazione di struttura. Senza questo
# l'ordine della numerazione scartava ogni rubrica della seconda sequenza (c.c.
# 2026: gli artt. 1-31 del libro I finivano dentro l'art. 31 delle preleggi).
# La sequenza con più articoli resta senza prefisso; le altre lo prendono dalla
# loro intestazione (SEQUENCE_PREFIXES), così non collidono con il codice.
SEQUENCE_CONTEXT_LINES = 6
SEQUENCE_BOUNDARY_PATTERN = re.compile(
    r"^\s*(?:CODICE|LIBRO|PARTE|TITOLO|CAPO|SEZIONE|ALLEGATO|DISPOSIZIONI|NORME|REGOLAMENTO|PREAMBOLO)\b"
    r"|disposizioni (?:sulla legge|per l.attuazione|di attuazione|transitorie)|norme di attuazione"
    r"|regolamento per l.esecuzione",
    re.IGNORECASE,
)
SEQUENCE_PREFIXES = (
    (re.compile(r"disposizioni sulla legge in generale|preleggi", re.IGNORECASE), "prel"),
    (re.compile(r"attuazione", re.IGNORECASE), "att"),
    (re.compile(r"regolamento|esecuzione", re.IGNORECASE), "reg"),
    (re.compile(r"allegato", re.IGNORECASE), "all"),
)
# Every prefix an identificativo can carry (allegato mode's "allN-"/"decreto-"
# included); utils/flatten.py keeps it in the Section name.
SEQUENCE_PREFIX_RE = r"^((?:all\d+|decreto|prel\d*|att\d*|reg\d*|seq\d+)-)"

ARTICLE_CODE_PATTERN = re.compile(
    r"\b(?:n\.\s*)?(?P<codice>\d{3,4}/\d{4})\b", flags=re.IGNORECASE
)
DOC_CODE_PATTERN = re.compile(
    r"\b(?:n\.\s*)?(?P<codice>\d{3,4}/\d{4})\b", flags=re.IGNORECASE
)
# Pattern per derivare il codice documento dal nome file quando non è in prima pagina.
# Cerca nel nome del file un pattern tipo NNNNNRNNNN o NNNNNDNNNN (anno+tipo+numero UE) e lo normalizza in NNNNN/NNNN.
DOC_CODE_FROM_STEM_PATTERN = re.compile(
    r"(?P<a>\d{4,5})[RD](?P<b>\d{3,4})(?:_|$)", flags=re.IGNORECASE
)
MAX_HEADING_LENGTH = 100
# 1 Dec 2026 (rule B, Antonelo's ingest reply): the line after «Art. N» is a rubrica only if it reads as one -- not a
# comma's opening («1.», «1)», «a)», «1-bis.») and within MAX_HEADING_LENGTH; else the title is empty and the line stays
# in the content (a law printed without rubriche gave «1. Il datore …» as titolo_articolo and lost it from plain_text:
# 245 such headings since October). A rubrica printed on two lines is read whole (RUBRICA_CONTINUES).
COMMA_MARKER_PATTERN = re.compile(
    r"^\s*(?:\d+(?:[\s-]*(?:bis|ter|quater|quinquies|sexies|septies|octies|novies|nonies|decies))?\s*[.)]"
    r"|[a-z]{1,2}\))(?:\s|$)", re.IGNORECASE)


RUBRICA_MAX_LINES = 3            # a rubrica wrapped on more lines than this is read as its first three
RUBRICA_MAX_CHARS = 400


# 9 Dec 2026: a heading with nothing after the number (and estensione) but a full stop: «Art. 97», «Art. 97.».
BARE_HEADING_PATTERN = re.compile(
    r"^(?:ART\.|Articolo)\s*\d+(?:[-\s]*(?:" + _ESTENSIONI + r")\b)?\s*\.?\s*$", re.IGNORECASE)


# 9 Dec 2026 (A2): three headings an untagged law prints without a plain «Art. N» line, read as one --
#   «Art.» alone, the number on the next line («Art.» / «518-duodecies.», Codice Penale 2026): joined (join_split_headings);
#   the code's sigla before a lower-case «art.» («c.p.c. art. 127-ter. Deposito …», Codice di procedura civile 2026);
#   an inserted article with no «Art.» at all («391-bis. Agevolazione …», c.p. 2026; «234-bis.», «410-bis.» c.p.p.):
#   only when its number continues the article open now and that article has no comma of that number («3-bis.» after a
#   comma «3.» is a comma) -- bare_inserted_heading.
_SPLIT_ART = re.compile(r"^\s*(?:Art\.|ART\.|Articolo)\s*$")
_SPLIT_NUMBER = re.compile(r"^\s*\d+(?:[-\s]*(?:" + _ESTENSIONI + r")\b)?\s*\.", re.IGNORECASE)
_SIGLA_ART = re.compile(r"^\s*c\.\s?p\.(?:\s?[cp]\.)?\s+art\.\s*"
                        r"(?=\d+(?:[-\s]*(?i:" + _ESTENSIONI + r")\b)?\s*\.\s+[A-ZÀ-Ý«\"(])")
_BARE_INSERTED = re.compile(r"^\s*(?P<num>\d+)\s*-\s*(?P<ext>(?i:" + _ESTENSIONI + r"))\s*\.\s+(?=[A-ZÀ-Ý«\"(])")


def join_split_headings(lines: Sequence[str]) -> list[str]:
    """A page's lines with «Art.» alone and the number heading on the next non-empty line joined into one line, and
    the sigla's «c.p.c. art. N.» read as «Art. N.»."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if _SPLIT_ART.match(line):
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines) and _SPLIT_NUMBER.match(lines[j]):
                out.append(f"Art. {lines[j].strip()}")
                i = j + 1
                continue
        sigla = _SIGLA_ART.match(line)
        out.append(f"Art. {line[sigla.end():]}" if sigla else line)
        i += 1
    return out


# A line ending so continues a reference on the next line («… del citato art.» / «1-ter. Successivamente …»)
REFERENCE_END = re.compile(r"(?:\bartt?\.|\barticol[oi]|\bn\.|\bnn\.|\bcomm[ai]|\bdel|\bdell'|\bdi|\be|,)\s*$",
                           re.IGNORECASE)


def bare_inserted_heading(line: str, current_number: int, current_content: str) -> str | None:
    """«Art. 391-bis. …» for the bare «391-bis. …» when 391 is the article open now, its text has no comma «391.»
    and its last line does not end in a reference («art.», «comma», «del» ...): else None (a comma such as «3-bis.»,
    a reference broken across two lines)."""
    m = _BARE_INSERTED.match(line or "")
    if not m or int(m.group("num")) != current_number:
        return None
    last = next((x for x in reversed((current_content or "").splitlines()) if x.strip()), "")
    if REFERENCE_END.search(last):
        return None
    if re.search(rf"(?m)^\s*{m.group('num')}\s*[.)](?:\s|$)", current_content or ""):
        return None
    return f"Art. {line.strip()}"


def runs_on(text: str, lines: Sequence[str], start: int) -> bool:
    """*text* has no closing stop and the next non-empty line from *start* (same page) opens in lower case."""
    text = (text or "").rstrip()
    if not text or text[-1] in ".;:)]»\"":
        return False
    for line in lines[start:]:
        if line.strip():
            return line.strip()[0].islower()
    return False


# 10 Dec 2026 (A3): the note a repealed article is printed with («((ARTICOLO ABROGATO DAL D.LGS. 18 DICEMBRE 1997,
# n.473))», «(Abrogato)», «[Soppresso]») is its text, never its rubrica: read as the rubrica it left the article with no
# text, and no section (D.P.R. 131/1986 art. 70, L. 184/1983 art. 75, D.Lgs. 152/2006 artt. 37-47)
# 10 Dec 2026: a testo unico marks each article «(L)» (from a law) or «(R)» (from a regulation) on the line after the
# heading (D.P.R. 445/2000, 115/2002, 327/2001): it was read as the rubrica, the real rubrica went into the text
TU_MARKER = re.compile(r"^\((?:L|R|L-R|R-L)\)\s*$")
# «(1) Articolo abrogato dall'art. 44 della L 16 dicembre 1999, n. 479.»: the footnote's marker first (c.p.p. 564-567)
REPEAL_NOTE = re.compile(r"^[(\[\s]*(?:\d+\s*[)\]]\s*)?(?:articolo\s+|comma\s+)?(?:abrogat[oaie]|soppress[oaie])\b",
                         re.IGNORECASE)
# 10 Dec 2026: Normattiva's own note in capitals, «((IL D.LGS. 16 GENNAIO 2008, N.4 HA CONFERMATO L'ABROGAZIONE DEL
# PRESENTE ARTICOLO))» (D.Lgs. 152/2006 art. 49): no lower-case letter, and it speaks of the repeal
REPEAL_NOTE_CAPS = re.compile(r"^\(\((?=[^a-z]*$)[^a-z]*\b(?:ABROGA|SOPPRESS)")


def repeal_note(line: str) -> bool:
    return bool(REPEAL_NOTE.match(line) or REPEAL_NOTE_CAPS.match(line))


def rubrica_lines(lines: Sequence[str], start: int, max_length: int = MAX_HEADING_LENGTH) -> list[str]:
    """Rule B: the lines from `start` that are the article's rubrica -- [] when the line there is no rubrica.

    Never a comma's opening (COMMA_MARKER_PATTERN), a repealed article's note (REPEAL_NOTE) nor an empty line. The
    rubrica goes on to the next line (up to RUBRICA_MAX_LINES) while a parenthesis it opened is still open, or when it has no closing stop and the
    next line opens in lower case -- never into a comma's opening. Within max_length it is a rubrica. A first line
    longer than max_length is one only in Normattiva's parentheses («(…», «((…») or when a comma's opening follows
    it: on the 23 Normattiva PDFs of 1 Dec, rubriche and body lines alike ran 102-130 characters (the print's width);
    the length alone took 79 real rubriche out for 13 body lines (L. 604/1966, which has none)."""
    if start >= len(lines):
        return []
    first = lines[start].strip()
    if TU_MARKER.match(first):              # 10 Dec 2026: a testo unico's «(L)» / «(R)», then the rubrica
        return [first] + rubrica_lines(lines, start + 1, max_length) if start + 1 < len(lines) else [first]
    if not first or COMMA_MARKER_PATTERN.match(first) or repeal_note(first):
        return []
    take = [first]
    i = start + 1
    while i < len(lines) and len(take) < RUBRICA_MAX_LINES:
        nxt = lines[i].strip()
        if not nxt or COMMA_MARKER_PATTERN.match(nxt) or article_heading_match(nxt) is not None:
            break
        text = " ".join(take)
        open_paren = text.count("(") > text.count(")")
        goes_on = text[-1] not in ".;:)]" and nxt[0].islower()
        if not (open_paren or goes_on) or len(text) + 1 + len(nxt) > RUBRICA_MAX_CHARS:
            break
        if goes_on and not open_paren and len(first) <= max_length and len(text) + 1 + len(nxt) > max_length:
            break               # a short line and its continuation past a heading's length: a sentence, not a rubrica
        take.append(nxt)
        i += 1
    if len(first) > max_length:
        after = lines[i].strip() if i < len(lines) else ""
        if not first.startswith("(") and not COMMA_MARKER_PATTERN.match(after):
            return []
    if whole_text(take, lines, i):
        return []
    return take


# 10 Dec 2026 (V2 79.19.40.14, item 7): an article whose whole text is one sentence («Articolo 47» / «L'Unione ha
# personalità giuridica.» / «Articolo 48», TUE): read as the rubrica, it left the article with no text and no section.
# The line is the text when it reads as a sentence -- a capital or an elided article first, a full stop last, at least
# SENTENCE_MIN_WORDS words, never in parentheses -- and the next line on the page is already the next article's heading.
SENTENCE_MIN_WORDS = 4
_SENTENCE_START = re.compile(r"^(?:[A-ZÀ-Ý]|[A-Za-z]{1,3}['’][A-ZÀ-Ýa-zà-ý])")


def whole_text(take: Sequence[str], lines: Sequence[str], after: int) -> bool:
    """The rubrica read (*take*) is the article's whole text: a sentence (above) with the next article's heading as the
    next non-empty line from *after* on the same page."""
    text = " ".join(x.strip() for x in take).strip()
    if not text or text.startswith(("(", "[")) or not text.endswith(".") or len(text.split()) < SENTENCE_MIN_WORDS:
        return False
    if not _SENTENCE_START.match(text):
        return False
    nxt = next((x.strip() for x in lines[after:] if x.strip()), "")
    return bool(nxt) and article_heading_match(nxt) is not None


DEFAULT_MIN_REPEATS = 5

ESTENSIONE_MAP = {None: 1, **ORDINAL}


def _normalize_line(line):
    return line.replace(" ", "").replace("\t", "").replace("\n", "").strip()


def normalize_line(line):
    """Rimuove i numeri di pagina e normalizza spaziature"""
    return re.sub(r"\bpage\s*\d+\b", "", line, flags=re.IGNORECASE).strip().lower()


@dataclass
class SequenceCheck:
    is_valid: bool
    number: int
    extension_value: int


def _extension_cardinality(estensione: str | None) -> int:
    if not estensione:
        return ESTENSIONE_MAP[None]
    return ESTENSIONE_MAP.get(estensione.lower(), ESTENSIONE_MAP[None])


def validate_article_sequence(
    previous_number: int,
    previous_extension: int,
    identificativo: str,
    estensione: str | None,
) -> SequenceCheck:
    try:
        numero = int(identificativo)
    except (TypeError, ValueError):
        logger.debug("Identificativo non numerico: %s", identificativo)
        return SequenceCheck(False, previous_number, previous_extension)

    current_cardinality = _extension_cardinality(estensione)
    is_valid = False

    if previous_number == 0:
        is_valid = True
    elif numero > previous_number:
        is_valid = True  # any forward progression is valid
    elif (
        previous_number == numero
        and previous_extension is not None
        and previous_extension + 1 == current_cardinality
    ):
        is_valid = True
    elif (
        previous_number == numero
        and previous_extension is not None
        and previous_extension + 2 == current_cardinality
    ):
        is_valid = True

    return SequenceCheck(is_valid, numero, current_cardinality)


def clean_text(text, repeated_lines):
    cleaned_lines = []
    for line in text.split("\n"):
        norm_line = normalize_line(line)
        if norm_line not in repeated_lines:
            cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def nojunkchars(text):
    text = re.sub(r"▼\w+\d+", "", text)
    text = text.replace("\n", "").replace("\t", "")
    text = re.sub(r"<[^>]*>", "", text)
    text = re.sub(r"[^A-Za-z0-9]", "", text)
    return text.lower()


@dataclass
class ArticleBuilder:
    document_name: str
    document_code: str
    page: int
    identifier: str
    title: str
    article_code: str
    _raw_content: str = ""
    hash_value: str = ""
    sequence: int = 0
    bare_heading: bool = False    # opened by «Art. N» alone (an untagged document; see reopen_article)

    def add_line(self, line: str) -> None:
        self._raw_content += f"{line}\n"

    def _update_hash(self) -> None:
        # sha256, not Python's hash(): that is salted per process, so the same
        # article got a different hash (and node id) on every ingestion.
        if self._raw_content:
            self.hash_value = hashlib.sha256(nojunkchars(self._raw_content).encode("utf-8")).hexdigest()
        else:
            self.hash_value = ""

    def to_dict(self) -> dict:
        self._update_hash()
        return {
            "nomedocumento": self.document_name,
            "codicedocumento": self.document_code,
            "page": self.page,
            "identificativo": self.identifier,
            "titolo": self.title,
            "codicearticolo": self.article_code,
            "contenuto": self._raw_content,
            "hash": self.hash_value,
        }


@dataclass
class ArticleCollector:
    document_name: str
    document_code: str
    articles: list[dict] = field(default_factory=list)
    current: ArticleBuilder | None = None
    previous_number: int = 0
    previous_extension: int = ESTENSIONE_MAP[None]
    include_placeholders: bool = False
    allegato: int | None = None
    sequence: int = 0
    sequence_contexts: dict[int, str] = field(default_factory=dict)
    recent_lines: list[str] = field(default_factory=list)
    pending_line: str | None = None
    opened: list[int] = field(default_factory=list)     # 9 Dec 2026 (A2): the base numbers opened in this numbering
    named_sequences: dict[int, str] = field(default_factory=dict)   # 10 Dec 2026: {sequence: prefix} set by the parser

    def note_line(self, line: str) -> None:
        """The last few non-empty lines, for SEQUENCE_BOUNDARY_PATTERN."""
        if line.strip():
            self.recent_lines = (self.recent_lines + [line.strip()])[-SEQUENCE_CONTEXT_LINES:]

    def restarts_sequence(self, sequence: "SequenceCheck") -> bool:
        return (sequence.number == 1 and sequence.extension_value == ESTENSIONE_MAP[None]
                and self.previous_number > 1
                and any(SEQUENCE_BOUNDARY_PATTERN.search(line) for line in self.recent_lines))

    def enter_sequence(self) -> None:
        self.sequence += 1
        self.previous_number = 0
        self.previous_extension = ESTENSIONE_MAP[None]
        self.opened = []

    def enter_allegato(self, allegato: int) -> None:
        """Ogni allegato ha la propria numerazione: si riparte da capo."""
        self.allegato = allegato
        self.previous_number = 0
        self.previous_extension = ESTENSIONE_MAP[None]
        self.opened = []

    def approving_decree_ends(self, sequence: "SequenceCheck") -> bool:
        """10 Dec 2026 (A3): a plain «Art. 1» while the only article opened is a whole «Art. 1» -- a testo unico's
        approving decree (its one article, «È approvato l'unito testo unico ...»), then the code's own article 1
        (D.P.R. 131/1986, D.Lgs. 346/1990). Not a page's running header: the article open holds more than a few lines."""
        current = self.current
        return bool(
            current is not None and self.opened == [1] and sequence.number == 1
            and self.previous_extension == ESTENSIONE_MAP[None] and sequence.extension_value == ESTENSIONE_MAP[None]
            and len([line for line in current._raw_content.splitlines() if line.strip()]) > SEQUENCE_CONTEXT_LINES
        )

    def fills_gap(self, sequence: "SequenceCheck") -> bool:
        """9 Dec 2026 (A2): a plain heading going back into the gap between the last two articles opened, its number
        never opened -- a print out of order (Codice Penale 2026 p. 82: the repealed 545, 546, then 555, then 547-554),
        never a repeat of an article already opened."""
        return bool(
            sequence.extension_value == ESTENSIONE_MAP[None]
            and len(self.opened) >= 2
            and self.opened[-2] < sequence.number < self.opened[-1]
            and sequence.number not in self.opened
        )

    def start_article(
        self,
        *,
        sequence: SequenceCheck,
        page: int,
        identifier_line: str,
        title_line: str,
        article_code: str,
        bare_heading: bool = False,
    ) -> None:
        self._finalize_current()
        self.sequence_contexts.setdefault(self.sequence, " ".join(self.recent_lines))
        self._maybe_insert_placeholder(sequence.number, page)
        self.opened.append(sequence.number)
        self.previous_number = sequence.number
        self.previous_extension = sequence.extension_value
        self.current = ArticleBuilder(
            document_name=self.document_name,
            document_code=self.document_code,
            page=page,
            identifier=identifier_line,
            title=title_line,
            article_code=article_code,
            sequence=self.sequence,
            bare_heading=bare_heading,
        )

    def repeats_bare_heading(self, sequence: "SequenceCheck") -> bool:
        """The heading of the article open now, again, a few lines after the bare «Art. N» that opened it."""
        current = self.current
        return bool(
            current is not None and current.bare_heading
            and sequence.number == self.previous_number
            and sequence.extension_value == self.previous_extension
            and len([line for line in current._raw_content.splitlines() if line.strip()]) <= SEQUENCE_CONTEXT_LINES
        )

    def reopen_article(self, *, page: int, title_line: str) -> None:
        """9 Dec 2026: the article opens at its real heading, not at the page's running header «Art. N» a few
        lines above it (Costituzione 2026: every other page is headed by its first article, then the page number
        and a «Sezione» heading, then «Art. 97. Le pubbliche …»). The lines between go back to the article
        before, as a page number at the top of any other page does; with none before, they are front matter."""
        current = self.current
        moved, current._raw_content = current._raw_content, ""
        if moved.strip() and self.articles and isinstance(self.articles[-1].get("contenuto"), str):
            before = self.articles[-1]
            before["contenuto"] += moved
            before["hash"] = hashlib.sha256(nojunkchars(before["contenuto"]).encode("utf-8")).hexdigest()
        current.page = page
        current.title = title_line
        current.bare_heading = False

    def _maybe_insert_placeholder(self, current_number: int, page: int) -> None:
        # Flag per compatibilità: se attivo reinserisce i placeholder (articoli vuoti)
        # per coprire eventuali buchi di numerazione, così si può confrontare
        # facilmente con gli output pre-refactor senza toccare la logica di default.
        if (
            self.include_placeholders
            and self.previous_number
            and (self.previous_number + 1 != current_number)
        ):
            placeholder = {
                "nomedocumento": self.document_name,
                "codicedocumento": "",
                "page": page,
                "identificativo": self.previous_number + 1,
                "titolo": "",
                "codicearticolo": "",
                "contenuto": "",
                "hash": 0,
                "_sequence": self.sequence,
            }
            self.articles.append(placeholder)

    def add_content(self, line: str) -> None:
        if self.current:
            self.current.add_line(line)

    def _finalize_current(self) -> None:
        if self.current:
            self.articles.append({**self.current.to_dict(), "_sequence": self.current.sequence})
            self.current = None

    def finalize(self) -> list[dict]:
        self._finalize_current()
        prefixes = self._sequence_prefixes()
        for article in self.articles:
            prefix = prefixes.get(article.pop("_sequence", 0), "")
            if prefix:
                article["identificativo"] = f"{prefix}-{article['identificativo']}"
        return self.articles

    def _sequence_prefixes(self) -> dict[int, str]:
        """{sequence: prefix} for every sequence but the one with the most
        articles (the code itself, which keeps plain numbers)."""
        sizes: dict[int, int] = {}
        for article in self.articles:
            sizes[article.get("_sequence", 0)] = sizes.get(article.get("_sequence", 0), 0) + 1
        if len(sizes) < 2:
            return {}
        main = max(sizes, key=lambda seq: (sizes[seq], -seq))
        prefixes: dict[int, str] = {}
        for seq in sorted(sizes):
            if seq == main:
                continue
            context = self.sequence_contexts.get(seq, "")
            prefix = self.named_sequences.get(seq) or next(
                (p for pattern, p in SEQUENCE_PREFIXES if pattern.search(context)), "seq")
            if prefix == "all" or prefix in prefixes.values() or prefix == "seq":
                prefix = f"{prefix}{seq + 1}"
            prefixes[seq] = prefix
        logger.info("Numbering sequences: %s articles each, main %d, prefixes %s", sizes, main, prefixes)
        return prefixes


class RegulationParser:
    _inline_title = INLINE_TITLE_PATTERN      # parse_from_lines sets it per document
    _rubrica_rule = False                     # and this (rule B: rubrica_lines)

    def __init__(
        self,
        *,
        min_repeated_lines: int = DEFAULT_MIN_REPEATS,
        max_heading_length: int = MAX_HEADING_LENGTH,
        include_placeholders: bool = False,
    ) -> None:
        self.min_repeated_lines = min_repeated_lines
        self.max_heading_length = max_heading_length
        self.include_placeholders = include_placeholders

    def parse_file(self, pdf_path: str) -> list[dict]:
        import fitz  # Imported lazily to avoid forcing dependency in tests

        doc = fitz.open(pdf_path)
        try:
            repeated_lines = identify_repeated_headers_footers(
                doc, self.min_repeated_lines
            )
            document_stem = Path(pdf_path).stem
            document_code = self._extract_document_code(doc, document_stem=document_stem)
            pages = [
                extract_page_text(doc[page_index]).split("\n")
                for page_index in range(doc.page_count)
            ]
            normattiva_print = is_normattiva_print(doc)
        finally:
            doc.close()

        return self.parse_from_lines(
            pages,
            document_name=Path(pdf_path).name,
            document_code=document_code,
            repeated_lines=repeated_lines,
            normattiva_print=normattiva_print,
        )

    def parse_from_lines(
        self,
        pages: Sequence[Sequence[str]],
        *,
        document_name: str,
        document_code: str = "",
        repeated_lines: Sequence[str] | None = None,
        normattiva_print: bool = False,
    ) -> list[dict]:
        """*normattiva_print*, or an untagged document (untagged_document): the rubrica
        inline only with the article's number and estensione whole
        (INLINE_TITLE_WHOLE_NUMBER_PATTERN); a tagged one as main (INLINE_TITLE_PATTERN)."""
        self._inline_title = (
            INLINE_TITLE_WHOLE_NUMBER_PATTERN
            if normattiva_print or _UNTAGGED.get()
            else INLINE_TITLE_PATTERN
        )
        # 1 Dec 2026: rule B (rubrica_lines) for the same documents; a tagged one reads the next line as main
        self._rubrica_rule = bool(normattiva_print or _UNTAGGED.get())
        repeated_lookup = set(repeated_lines or [])
        if self._rubrica_rule:
            # 10 Dec 2026 (A3): an article heading is never a running header in an untagged document. A Normattiva
            # export without its «Normattiva - Export» footer (the prints of 9 Dec 2026: «Vigente al : 9-12-2026») is
            # not recognised (is_normattiva_print), so its «Art. 4» blocks opening or closing a page read «art.»
            # without their number, repeated on three pages, and were dropped: the article went into the one before
            # (L. 47/1948: 8 of 25). A page's real running head «Art. N» reopens the article (reopen_article).
            repeated_lookup = {line for line in repeated_lookup if not article_heading_match(line.strip())}
        collector = ArticleCollector(
            document_name=document_name,
            document_code=document_code,
            include_placeholders=self.include_placeholders,
        )

        allegato_mode = self._has_allegato_articles(pages)
        for page_num, lines in enumerate(pages, start=1):
            kept = [line for line in lines if line not in repeated_lookup]
            if self._rubrica_rule:          # 9 Dec 2026 (A2): an untagged document's split and sigla headings
                kept = join_split_headings(kept)
            self._process_page_lines(
                collector,
                kept,
                page_num,
                allegato_mode=allegato_mode,
            )

        return collector.finalize()

    @staticmethod
    def _has_allegato_articles(pages: Sequence[Sequence[str]]) -> bool:
        count = 0
        for lines in pages:
            for line in lines:
                if ALLEGATO_ARTICLE_PATTERN.match(line.strip()):
                    count += 1
                    if count >= MIN_ALLEGATO_ARTICLES:
                        return True
        return False

    @staticmethod
    def _canonical_identifier(match: re.Match) -> str:
        """"Art. 21-nonies" for the heading "Art. 21 novies Annullamento ...":
        the number and canonical estensione only, the title stays in "titolo".
        The raw line, spaces later stripped by consolida_analisi, let flatten
        read "Art. 52 Termini" as 52-ter."""
        identifier = f"Art. {match.group('identificativo')}"
        if match.group("estensione"):
            identifier += f"-{canonical_suffix(match.group('estensione'))}"
        return identifier

    @staticmethod
    def _allegato_identifier(match: re.Match, allegato: int | None) -> str:
        """Identificativo canonico in modalità allegati: gli articoli dell'allegato
        principale (il codice) sono "Art. N"; quelli degli altri allegati e del
        decreto hanno un prefisso, così non collidono con quelli del codice."""
        identifier = f"Art. {match.group('identificativo')}"
        if match.group("estensione"):
            identifier += f"-{canonical_suffix(match.group('estensione'))}"
        if allegato is None:
            return f"decreto-{identifier}"
        if allegato != MAIN_ALLEGATO:
            return f"all{allegato}-{identifier}"
        return identifier

    def _process_page_lines(
        self,
        collector: ArticleCollector,
        lines: list[str],
        page_num: int,
        allegato_mode: bool = False,
    ) -> None:
        title_pending = 0          # rule B: the rubrica's lines still to keep out of the content
        for idx, line in enumerate(lines):
            # One line late, across pages too: a heading is never its own context.
            if collector.pending_line is not None:
                collector.note_line(collector.pending_line)
            collector.pending_line = line
            header = line
            allegato = collector.allegato
            if allegato_mode:
                stripped = line.strip()
                allegato_match = ALLEGATO_ARTICLE_PATTERN.match(stripped)
                if allegato_match:
                    allegato = int(allegato_match.group("allegato"))
                    header = allegato_match.group("articolo")
                elif ALLEGATO_HEADING_PATTERN.match(stripped):
                    continue
                elif collector.allegato is not None:
                    # Dentro gli allegati solo "Allegato N - Art. X" apre un articolo.
                    header = None
            match = article_heading_match(header)
            if (match is None and self._rubrica_rule and not allegato_mode and collector.current is not None
                    and header):        # 9 Dec 2026 (A2): an inserted article printed with no «Art.»
                inserted = bare_inserted_heading(header, collector.previous_number,
                                                 collector.current._raw_content)
                if inserted:
                    header = inserted
                    match = article_heading_match(header)
            if match and self._rubrica_rule and not allegato_mode and quoted_article(lines, idx):
                match = None            # 10 Dec 2026 (A3): «Art. N (Rubrica). - 1.», quoted by an amending law
            if match and allegato != collector.allegato:
                collector.enter_allegato(allegato)
            if collector.current and not match:
                if title_pending:
                    title_pending -= 1
                else:
                    collector.add_content(line)

            if match and not allegato_mode and collector.current is not None:
                probe = SequenceCheck(True, int(match.group("identificativo")),
                                      _extension_cardinality(match.group("estensione")))
                if collector.restarts_sequence(probe):
                    collector.enter_sequence()
                elif self._rubrica_rule and collector.approving_decree_ends(probe):
                    collector.named_sequences[collector.sequence] = "decreto"      # 10 Dec 2026 (A3)
                    collector.enter_sequence()
            if match:
                sequence = validate_article_sequence(
                    collector.previous_number,
                    collector.previous_extension,
                    match.group("identificativo"),
                    match.group("estensione"),
                )
                # 10 Dec 2026 (A3), an untagged document: «Art. 01» (a testo unico's approving decree, D.P.R. 131/1986)
                # is no article 1 -- number 0, only where a numbering starts, so the code's own «Art. 1» follows it
                # (before, «Art. 1» was taken for «Art. 01» again and glued to it, or reopened it)
                ident = match.group("identificativo")
                if self._rubrica_rule and len(ident) > 1 and ident.startswith("0") and not allegato_mode:
                    sequence = SequenceCheck(not collector.opened, 0, _extension_cardinality(match.group("estensione")))

                # 9 Dec 2026, an untagged document: the same heading a few lines after a bare «Art. N» that
                # opened the article (a page's running header) opens it again here (reopen_article)
                reopen = (not sequence.is_valid and self._rubrica_rule
                          and collector.repeats_bare_heading(sequence))
                # 9 Dec 2026 (A2), an untagged document: a heading printed out of order into a gap opens its article
                gap = (not sequence.is_valid and not reopen and self._rubrica_rule and not allegato_mode
                       and collector.fills_gap(sequence))
                if sequence.is_valid or reopen or gap:
                    inline_title_match = self._inline_title.search(header)
                    # rule B: with no title inline, the next line(s) only if they read as a rubrica
                    rubrica = (
                        []
                        if inline_title_match
                        else rubrica_lines(lines, idx + 1, self.max_heading_length)
                        if self._rubrica_rule
                        else lines[idx + 1:idx + 2]           # a tagged document: main's next line
                    )
                    title_line = (
                        inline_title_match.group(1).strip()
                        if inline_title_match
                        else " ".join(x for x in rubrica if not TU_MARKER.match(x))     # never «(L)» / «(R)»
                    )
                    if self._rubrica_rule and not title_line.strip(" .;:,-\u2013\u2014"):
                        title_line = ""         # 10 Dec 2026: «Art. 1.» has no rubrica, never the title «.»
                    if reopen:
                        collector.reopen_article(page=page_num, title_line=title_line)
                    else:
                        codicearticolo = self._extract_article_code(
                            lines, idx + 1
                        )
                        collector.start_article(
                            sequence=sequence,
                            page=page_num,
                            identifier_line=(
                                self._allegato_identifier(match, allegato)
                                if allegato_mode
                                else self._canonical_identifier(match)
                            ),
                            title_line=title_line,
                            article_code=codicearticolo,
                            bare_heading=bool(self._rubrica_rule and BARE_HEADING_PATTERN.match(header.strip())),
                        )
                    # Only skip the next line(s) when they ARE the title (rule B: never a comma's
                    # opening nor an over-long line). When the title was found inline, the next line
                    # is real content and must not be skipped.
                    title_pending = len(rubrica)
                    # 9 Dec 2026, an untagged document: text on the heading line that runs on into the next
                    # line («Art. 1. L'Italia è una Repubblica democratica, fondata sul» / «lavoro.») is the
                    # article's first words: they stay in the content too (the title is kept as read).
                    if self._rubrica_rule and inline_title_match and runs_on(title_line, lines, idx + 1):
                        collector.add_content(title_line)
                else:
                    collector.add_content(line)
            elif len(line) > self.max_heading_length:
                continue

    def _extract_article_code(self, lines: Sequence[str], title_index: int) -> str:
        if 0 <= title_index < len(lines):
            match = ARTICLE_CODE_PATTERN.search(lines[title_index])
            if match:
                return match.group("codice")
        return ""

    def _extract_document_code(
        self, doc: "fitz.Document", *, document_stem: str = ""
    ) -> str:
        if not doc.page_count:
            return self._document_code_from_stem(document_stem) or "CODICE_NON_TROVATO"
        first_page_text = doc[0].get_text()
        match = DOC_CODE_PATTERN.search(first_page_text)
        if match:
            return match.group("codice")
        fallback = self._document_code_from_stem(document_stem)
        if fallback:
            logger.info(
                "Document code derived from filename stem '%s': %s",
                document_stem,
                fallback,
            )
            return fallback
        logger.warning(
            "Document code not found on the first page of '%s'.", doc.name
        )
        return "CODICE_NON_TROVATO"

    def _document_code_from_stem(self, stem: str) -> str:
        """Deriva il codice documento dal nome del file (pattern: cifre + R/D + cifre, es. 32017R0352 -> 32017/0352)."""
        if not stem:
            return ""
        match = DOC_CODE_FROM_STEM_PATTERN.search(stem)
        if match:
            a, b = match.group("a"), match.group("b")
            return f"{a}/{b.zfill(4)}" if len(b) < 4 else f"{a}/{b}"
        return ""


def parser(
    start_doc_name: str = "../data/8_schema.pdf",
    include_placeholders: bool = False,
) -> list[dict]:
    return RegulationParser(include_placeholders=include_placeholders).parse_file(
        start_doc_name
    )


if __name__ == "__main__":
    parser()

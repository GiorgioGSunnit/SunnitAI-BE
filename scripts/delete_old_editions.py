#!/usr/bin/env python3
"""
Old editions of statutes, before their new PDFs are ingested: for each file, the Document node(s)
the graph holds under the name the ingest gives that file, what they hold, and (--write) their delete.

DRY RUN BY DEFAULT: only MATCH / RETURN. --write detaches and deletes.

Usage (on be2, BE virtualenv; the .env is read from the folder above scripts/, as batch_ingest reads it):
    venv/bin/python scripts/delete_old_editions.py /root/new_pdfs
    venv/bin/python scripts/delete_old_editions.py --names names.txt
    venv/bin/python scripts/delete_old_editions.py /root/new_pdfs --write
    venv/bin/python scripts/delete_old_editions.py /root/new_pdfs --write --all-editions

  PATH            a folder (its PDFs, found as batch_ingest finds them in paco_upload: **/*.pdf) or one PDF
  --names FILE    one entry per line: an entry ending in .pdf is a file, named as batch_ingest names it
                  (its .name sidecar when the file is there); any other entry is an archive name, matched
                  as written. Blank lines and lines starting with # are skipped.
  --log FILE      ingest log to read load dates from (repeatable); default BATCH_LOG_FILE
                  (/var/log/sunnitai-ingest.log) with its rotations beside it (.1, .2.gz, -YYYYMMDD ...)
  --write         delete each matched Document with its sections and all their links, one transaction each
  --all-editions  also delete the Documents loaded after 16 Oct 2026 (refused otherwise)

Matching. A file's name is batch_ingest.doc_name_from_pdf, the function the ingest calls: the .name
sidecar, else the file stem («Codice Penale - 2026.pdf» -> «Codice Penale»). A Document matches when its
name is that name exactly: no lower-casing, no year or punctuation stripping. (The ingest's own dedup,
graph_writer.find_document_by_name, compares normalised titles; here it only reports the other editions
and never selects a Document to delete.) Nodes labelled Document, or LEGAL_DOC when an ingestion stopped
before the relabel.

Per Document: graph name, the file it was loaded from, load date, sections, articles, CITES in/out.
  load date  The graph keeps none: the ingest writes no date on a Document. It is the latest day the
             ingest log names the Document's hash (post_process logs «document_hash=<hash>» at every
             ingestion). Not in the log: unknown, and the section ids tell which code loaded it -- the
             Python-hash form («DOCUMENT_SECTION::<hash>::-8734629187346291873») is the code before
             15 Oct (06cd07d, deterministic ids), the 20-hex form the code since then (or a chunk).
  sections   its CONTAINS sections and the never-relabelled DOCUMENT_SECTION nodes of its hash: what
             graph_writer.delete_document_by_id deletes.
  articles   distinct article numbers among the section names (the name before its first «.», a
             trailing «_N» copy or chunk number dropped).
  CITES      in: edges into its sections (the rulings' citations, scripts/link_ruling_citations.py in V2);
             out: edges from its sections.
Per file: whether a second edition is in the graph -- two or more Documents with the name, or another
Document the ingest's dedup takes for the same title (another year in the name); rulings are not editions.
Listed with their load date, sections and what batch_ingest's dedup does to them at ingest, never deleted
here: the Documents of another name that the dedup takes for the same title, and those loaded from the same
file -- Document.file_name equal to the file's name with dashes, underscores, spaces and case ignored
(file_slug). Before 29 Nov (89d4e36) an untagged document took the title the model extracted, even with a
sidecar, so an old edition can sit under that title.

Never deleted, even with --all-editions: a Document loaded from a ruling's file (batch_ingest.is_ruling_file,
snpen@s10@a2025@n03342@tS), whatever its name -- batch_ingest's dedup spares it too.

Refused without --all-editions: a Document whose load date is after 16 Oct 2026, and one with no load
date whose sections are not in the pre-15-Oct id form (nothing shows it was loaded before 16 Oct).

Secrets: the .env is read, never printed; only the database host and name are.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import logging
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

_SCRIPT_DIR = Path(__file__).resolve().parent
_ROOT = _SCRIPT_DIR.parent
for _path in (_ROOT, _ROOT / "src" / "be" / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

try:
    # As batch_ingest: values already in the environment (the service's EnvironmentFile) win.
    from dotenv import load_dotenv
    load_dotenv(_ROOT / ".env", override=False)
except ImportError:
    pass

CUTOFF = date(2026, 10, 16)
DEFAULT_LOG = "/var/log/sunnitai-ingest.log"


def log(msg: str = "") -> None:
    print(msg, flush=True)


# ── the ingest's own functions ───────────────────────────────────────────────

_batch_ingest = None


def _ingest_module():
    """batch_ingest.py imported, for doc_name_from_pdf. Its import sets up logging to BATCH_LOG_FILE:
    pointed at os.devnull for the import, so this script never writes into the ingest log."""
    global _batch_ingest
    if _batch_ingest is None:
        saved = os.environ.get("BATCH_LOG_FILE")
        os.environ["BATCH_LOG_FILE"] = os.devnull
        try:
            import batch_ingest as module
        finally:
            if saved is None:
                os.environ.pop("BATCH_LOG_FILE", None)
            else:
                os.environ["BATCH_LOG_FILE"] = saved
        _batch_ingest = module
    return _batch_ingest


def ingest_name(pdf: Path) -> str:
    return _ingest_module().doc_name_from_pdf(pdf)


def dedup_title(name: str) -> str:
    """The title the ingest's dedup compares (graph_writer.find_document_by_name)."""
    from lex_package.utils.graph_writer import _normalize_title
    return _normalize_title(name or "")


def ruling_file(file_name: Optional[str]) -> bool:
    """batch_ingest.is_ruling_file: a Document loaded from a ruling's file, which the ingest's dedup never deletes."""
    ingest = _ingest_module()
    if not hasattr(ingest, "is_ruling_file"):
        raise SystemExit("batch_ingest.py beside this script has no is_ruling_file: copy the rule-b batch_ingest.py first")
    return ingest.is_ruling_file(file_name)


def file_slug(file_name: Optional[str]) -> str:
    """A file name with dashes, underscores and spaces dropped and case ignored:
    «Codice Alfa - 2026.pdf», «codice_alfa_2026.pdf» and «CodiceAlfa-2026.PDF» are one file."""
    return re.sub(r"[-_\s]+", "", file_name or "").lower()


# ── input ────────────────────────────────────────────────────────────────────

@dataclass
class Entry:
    label: str                 # what the user gave: the file (relative to its folder) or the line
    name: str                  # the archive name looked up
    how: str                   # "sidecar" / "file name" / "as written"
    sha256: Optional[str] = None
    file: Optional[str] = None  # the PDF's file name: Document.file_name of what the ingest loaded from it


def _file_entry(pdf: Path, label: str) -> Entry:
    name = ingest_name(pdf)
    how = "sidecar" if pdf.with_suffix(".name").exists() else "file name"
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest() if pdf.is_file() else None
    return Entry(label, name, how, sha, pdf.name)


def entries_from(paths: list[str], names_file: Optional[str]) -> tuple[list[Entry], list[str]]:
    """The entries to look up, and notes (files batch_ingest would not pick up either)."""
    entries: list[Entry] = []
    notes: list[str] = []
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            for pdf in sorted(path.rglob("*.pdf")):
                entries.append(_file_entry(pdf, str(pdf.relative_to(path))))
            other_case = sorted(p for p in path.rglob("*") if p.is_file()
                                and p.suffix.lower() == ".pdf" and p.suffix != ".pdf")
            if other_case:
                notes.append(f"{len(other_case)} file(s) in {path} end in another case of .pdf and are skipped, "
                             f"as batch_ingest skips them: " + ", ".join(p.name for p in other_case))
        elif path.is_file():
            entries.append(_file_entry(path, path.name))
        else:
            raise SystemExit(f"not a folder or a file: {raw}")
    if names_file:
        for line in Path(names_file).read_text(encoding="utf-8").splitlines():
            line = line.lstrip("﻿").strip()
            if not line or line.startswith("#"):
                continue
            if line.lower().endswith(".pdf"):
                entries.append(_file_entry(Path(line), line))
            else:
                entries.append(Entry(line, line, "as written"))
    return entries, notes


# ── load dates ───────────────────────────────────────────────────────────────

_DAY = re.compile(r"(\d{4}-\d{2}-\d{2})[ T]\d")
_HASH = re.compile(r"document_hash=([0-9a-f]{64})")


def log_files(explicit: list[str]) -> list[Path]:
    """The ingest logs to read: those given, else BATCH_LOG_FILE and its rotations beside it."""
    if explicit:
        return [Path(p) for p in explicit]
    main = Path(os.environ.get("BATCH_LOG_FILE") or DEFAULT_LOG)
    if not main.parent.is_dir():
        return [main]
    rotated = sorted(p for p in main.parent.glob(main.name + "*") if p != main and p.is_file())
    return [main] + rotated


@dataclass
class IngestLog:
    last_day: dict[str, date] = field(default_factory=dict)    # document hash -> latest day it is named
    first: Optional[date] = None
    last: Optional[date] = None
    read: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)


def read_ingest_log(paths: list[Path]) -> IngestLog:
    """The latest day each document hash appears in the ingest log («document_hash=<hash>», logged by
    post_process at every ingestion), and the days the files cover."""
    out = IngestLog()
    for path in paths:
        try:
            opener = gzip.open if path.suffix == ".gz" else open
            with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = _DAY.match(line)
                    if not m:
                        continue
                    try:
                        day = date.fromisoformat(m.group(1))
                    except ValueError:
                        continue
                    out.first = day if out.first is None or day < out.first else out.first
                    out.last = day if out.last is None or day > out.last else out.last
                    if "document_hash=" in line:
                        for h in _HASH.findall(line):
                            if h not in out.last_day or day > out.last_day[h]:
                                out.last_day[h] = day
            out.read.append(str(path))
        except (OSError, EOFError) as exc:
            out.unreadable.append(f"{path} ({exc.__class__.__name__})")
    return out


# ── sections ─────────────────────────────────────────────────────────────────

_PY_HASH_TAIL = re.compile(r"-\d+|\d{1,19}")
_HEX_TAIL = re.compile(r"[0-9a-f]{20}")


def id_form(section_id: Optional[str]) -> str:
    """«python-hash»: the tail of DOCUMENT_SECTION::<doc>::<tail> is Python's salted hash() (a signed
    integer of at most 19 digits), the code before 06cd07d (15 Oct); «hex»: 20 hex characters, the
    deterministic id since then (and the long-text chunks before it); «other» otherwise."""
    tail = (section_id or "").rsplit("::", 1)[-1]
    if _PY_HASH_TAIL.fullmatch(tail):
        return "python-hash"
    if _HEX_TAIL.fullmatch(tail):
        return "hex"
    return "other"


def article_key(section_name: Optional[str]) -> str:
    """«584» for 584, 584.1, 584.0.0, 584.1.a, 584_2; «all2-39» for all2-39_11; «10-bis» for 10-bis.0.0."""
    head = (section_name or "").strip().split(".", 1)[0]
    return re.sub(r"_\d+$", "", head)


def section_prefix(doc: dict) -> Optional[str]:
    """DOCUMENT_SECTION::<hash>:: for a LEGAL_DOC::<hash> Document, as delete_document_by_id builds it."""
    doc_id = doc.get("id") or ""
    if doc_id.startswith("LEGAL_DOC::"):
        return f"DOCUMENT_SECTION::{doc_id.split('::', 1)[1]}::"
    return None


@dataclass
class Holding:
    sections: int
    articles: int
    cites_in: int
    cites_out: int
    forms: dict[str, int]


def holding(sections: list[dict]) -> Holding:
    forms: dict[str, int] = defaultdict(int)
    for s in sections:
        forms[id_form(s.get("id"))] += 1
    articles = {article_key(s.get("name")) for s in sections} - {""}
    return Holding(len(sections), len(articles), sum(s.get("cites_in") or 0 for s in sections),
                   sum(s.get("cites_out") or 0 for s in sections), dict(forms))


# ── the rule ─────────────────────────────────────────────────────────────────

def doc_hash(doc: dict) -> str:
    return doc.get("hash") or ((doc.get("id") or "").split("::", 1)[1] if "::" in (doc.get("id") or "") else "")


def load_day(doc: dict, ingest: IngestLog) -> Optional[date]:
    return ingest.last_day.get(doc_hash(doc))


def decide(day: Optional[date], held: Holding, all_editions: bool, ruling: bool = False) -> tuple[bool, str]:
    """(deletable, why). Never a Document loaded from a ruling's file, as the ingest's dedup never deletes one.
    Deletable without --all-editions only with something showing it was loaded on or before 16 Oct: its load
    date, or, with none, sections in the pre-15-Oct id form."""
    if ruling:
        return False, "its source file is a ruling's: never deleted here (nor by batch_ingest's dedup), even with --all-editions"
    if all_editions:
        return True, "--all-editions"
    if day is not None:
        if day > CUTOFF:
            return False, f"loaded {day}, after 16 Oct (--all-editions deletes it)"
        return True, f"loaded {day}"
    if held.forms.get("python-hash"):
        return True, "no load date; its sections carry the pre-15-Oct ids"
    return False, ("no load date and no pre-15-Oct section ids: nothing shows it was loaded before 16 Oct "
                   "(--all-editions deletes it)")


# ── the graph ────────────────────────────────────────────────────────────────

DOCUMENTS = """
    MATCH (d:Document) WHERE d.name IS NOT NULL
    RETURN elementId(d) AS eid, d.id AS id, d.name AS name, d.hash AS hash, d.file_name AS file_name,
           'Document' AS label
    UNION ALL
    MATCH (d:LEGAL_DOC) WHERE d.name IS NOT NULL AND NOT d:Document
    RETURN elementId(d) AS eid, d.id AS id, d.name AS name, d.hash AS hash, d.file_name AS file_name,
           'LEGAL_DOC' AS label
"""


_SECTION_ROW = """
        RETURN elementId(s) AS eid, s.id AS id, s.name AS name,
               size([(s)-[:CITES]->() | 1]) AS cites_out,
               size([()-[:CITES]->(s) | 1]) AS cites_in"""


def sections_query(with_prefix: bool) -> str:
    """The Document's sections: CONTAINS, plus (LEGAL_DOC::<hash> ids) the never-relabelled
    DOCUMENT_SECTION nodes of its hash -- the two sets delete_document_by_id deletes. UNION drops a
    node found both ways (its rows are identical)."""
    query = "MATCH (d)-[:CONTAINS]->(s) WHERE elementId(d) = $eid" + _SECTION_ROW
    if with_prefix:
        query += "\n        UNION\n        MATCH (s:DOCUMENT_SECTION) WHERE s.id STARTS WITH $prefix" + _SECTION_ROW
    return query


SAME_DOCUMENT = "MATCH (d) WHERE elementId(d) = $eid AND d.name = $name RETURN count(d) AS found"
LINKS = """
    MATCH (x)-[r]-() WHERE elementId(x) IN $eids
    RETURN type(r) AS kind, count(DISTINCT r) AS links
"""
DELETE_SECTIONS = "MATCH (x) WHERE elementId(x) IN $eids DETACH DELETE x"
DELETE_DOCUMENT = "MATCH (d) WHERE elementId(d) = $eid DETACH DELETE d RETURN count(*) AS deleted"


class Neo4jGraph:
    """The three operations the script needs; the tests give a stand-in with the same methods."""

    def __init__(self, driver, database: str):
        self.driver = driver
        self.database = database

    def documents(self) -> list[dict]:
        with self.driver.session(database=self.database) as session:
            return [dict(r) for r in session.run(DOCUMENTS)]

    def sections(self, doc: dict) -> list[dict]:
        prefix = section_prefix(doc)
        with self.driver.session(database=self.database) as session:
            return [dict(r) for r in session.run(sections_query(prefix is not None), eid=doc["eid"], prefix=prefix)]

    def delete(self, doc: dict) -> Optional[dict]:
        """One transaction: the Document (checked still there under its name), its sections, and every
        relationship of either. None when the Document is gone or renamed since it was read."""
        prefix = section_prefix(doc)

        def work(tx):
            if tx.run(SAME_DOCUMENT, eid=doc["eid"], name=doc["name"]).single()["found"] != 1:
                return None
            sections = [r["eid"] for r in tx.run(sections_query(prefix is not None), eid=doc["eid"], prefix=prefix)]
            links = {r["kind"]: r["links"] for r in tx.run(LINKS, eids=sections + [doc["eid"]])}
            tx.run(DELETE_SECTIONS, eids=sections).consume()
            documents = tx.run(DELETE_DOCUMENT, eid=doc["eid"]).single()["deleted"]
            return {"documents": documents, "sections": len(sections), "links": links}

        with self.driver.session(database=self.database) as session:
            return session.execute_write(work)

    def close(self) -> None:
        self.driver.close()


def target(uri: str, database: str) -> str:
    """host:port and database -- never the user, the password or the rest of the URI."""
    try:
        parts = urlsplit(uri)
        host = parts.hostname or "?"
        return f"{host}:{parts.port}" if parts.port else host
    except ValueError:
        return "(NEO4J_URI set)"


def connect() -> tuple[Neo4jGraph, str]:
    from lex_package.utils import graph_writer
    if not graph_writer.is_configured():
        raise SystemExit(f"NEO4J_URI is not set (environment or {_ROOT / '.env'})")
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    logging.getLogger("neo4j").setLevel(logging.ERROR)   # the server's notices are not this script's output
    graph = Neo4jGraph(graph_writer._get_driver(), database)
    return graph, f"{target(os.environ['NEO4J_URI'], database)}, database {database}"


# ── report ───────────────────────────────────────────────────────────────────

def at_ingest(entry: Entry, doc: dict) -> str:
    """What batch_ingest does to this Document when it ingests the entry's file: it writes onto the one with
    the file's own hash; its dedup never deletes one loaded from a ruling's file; it deletes the others whose
    normalised title is the file's name's (find_document_by_name); a Document of another title stays."""
    if entry.sha256 and doc_hash(doc) == entry.sha256:
        return "it is this same PDF: the ingest writes onto it"
    if ruling_file(doc.get("file_name")):
        return "batch_ingest's dedup never deletes it: its source file is a ruling's"
    title = dedup_title(entry.name)
    if title and dedup_title(doc.get("name") or "") == title:
        return "batch_ingest's dedup deletes it when it ingests this file"
    return "batch_ingest's dedup does not take it (another title): after the ingest both stay in the graph"


def _forms(held: Holding) -> str:
    order = ("python-hash", "hex", "other")
    return ", ".join(f"{held.forms[k]} {k}" for k in order if held.forms.get(k))


def run(args, graph, where: str) -> int:
    entries, notes = entries_from(args.paths, args.names)
    if not entries:
        log("no PDF and no name to look up")
        return 2
    ingest = read_ingest_log(log_files(args.log or []))

    mode = "WRITE" if args.write else "DRY RUN (nothing is written)"
    log(f"graph: {where} -- {mode}{' -- all editions' if args.all_editions else ''}")
    if ingest.read:
        span = f"lines from {ingest.first} to {ingest.last}" if ingest.first else "no dated lines"
        log(f"ingest log: {', '.join(ingest.read)} -- {span}; {len(ingest.last_day)} document hashes named")
    if ingest.unreadable:
        log(f"ingest log not read: {', '.join(ingest.unreadable)}")
    if not ingest.read:
        log("ingest log: none read -- every load date is unknown")
    for note in notes:
        log(f"note: {note}")
    log(f"entries: {len(entries)}")

    documents = graph.documents()
    by_name: dict[str, list[dict]] = defaultdict(list)
    by_title: dict[str, list[dict]] = defaultdict(list)
    by_file: dict[str, list[dict]] = defaultdict(list)
    for d in documents:
        by_name[d["name"]].append(d)
        if file_slug(d.get("file_name")):
            by_file[file_slug(d.get("file_name"))].append(d)
        title = dedup_title(d["name"])
        if title:
            by_title[title].append(d)

    def details(doc: dict, indent: str) -> Holding:
        held = holding(graph.sections(doc))
        day = load_day(doc, ingest)
        loaded = f"{day} (ingest log)" if day else "unknown (not in the ingest log)"
        log(f"{indent}load date {loaded}; sections {held.sections}"
            f"{f' ({_forms(held)} ids)' if held.sections else ''}; articles {held.articles}; "
            f"CITES in {held.cites_in}, out {held.cites_out}")
        return held

    def related(entry: Entry) -> list[tuple[dict, list[str]]]:
        """Documents of another name: the same title for the ingest's dedup, or loaded from the same file
        (file_slug). Listed, never deleted here."""
        tags: dict[str, tuple[dict, list[str]]] = {}
        title = dedup_title(entry.name)
        for d in by_title.get(title, []) if title else []:
            if d["name"] != entry.name:
                tags.setdefault(d["eid"], (d, []))[1].append("same title for the ingest's dedup")
        for d in by_file.get(file_slug(entry.file), []) if entry.file else []:
            if d["name"] != entry.name:
                tags.setdefault(d["eid"], (d, []))[1].append("same file name")
        return sorted(tags.values(), key=lambda t: (t[0]["name"], t[0]["eid"]))

    def show_related(entry: Entry, rel: list[tuple[dict, list[str]]], indent: str) -> None:
        if not rel:
            return
        log(f"{indent}Documents of another name, not matched -- never deleted here: {len(rel)}")
        for d, why in rel:
            log(f"{indent}   «{d['name']}» [{'; '.join(why)}] file «{d.get('file_name') or '?'}» "
                f"hash {doc_hash(d)[:12] or '?'}")
            details(d, indent + "      ")
            log(f"{indent}      at ingest: {at_ingest(entry, d)}")

    plan: dict[str, tuple[dict, bool, str, Holding]] = {}
    new: list[tuple[Entry, list[tuple[dict, list[str]]]]] = []
    for i, entry in enumerate(entries, 1):
        matched = sorted(by_name.get(entry.name, []), key=lambda d: d["eid"])
        rel = related(entry)
        if not matched:
            new.append((entry, rel))
            continue
        log("")
        log(f"{i}. {entry.label} -> «{entry.name}» ({entry.how})")
        for k, doc in enumerate(matched, 1):
            same = "  -- this file" if entry.sha256 and doc_hash(doc) == entry.sha256 else ""
            log(f"   Document {k} of {len(matched)}: «{doc['name']}» [{doc.get('label')}] "
                f"file «{doc.get('file_name') or '?'}» hash {doc_hash(doc)[:12] or '?'}{same}")
            held = details(doc, "      ")
            ruling = ruling_file(doc.get("file_name"))
            ok, why = decide(load_day(doc, ingest), held, args.all_editions, ruling)
            plan.setdefault(doc["eid"], (doc, ok, why, held))
            log(f"      -> {'delete' if ok else 'kept'}: {why}"
                + ("" if ok or ruling else f"; {at_ingest(entry, doc)}"))
        editions = [d for d in matched if not ruling_file(d.get("file_name"))]
        other_editions = [d for d, why in rel if "same title for the ingest's dedup" in why
                          and not ruling_file(d.get("file_name"))]
        second = len(editions) > 1 or bool(other_editions)
        why = [f"{len(editions)} Documents with this name"] if len(editions) > 1 else []
        why += [f"«{d['name']}»" for d in other_editions]
        log(f"   second edition in the graph: {'yes -- ' + '; '.join(why) if second else 'no'}")
        show_related(entry, rel, "   ")

    log("")
    log(f"match nothing (new to the graph): {len(new)}")
    for entry, rel in new:
        log(f"   {entry.label} -> «{entry.name}» ({entry.how})")
        show_related(entry, rel, "      ")

    chosen = [p for p in plan.values() if p[1]]
    kept = [p for p in plan.values() if not p[1]]
    log("")
    log(f"matched: {len(entries) - len(new)} of {len(entries)} entries, {len(plan)} Documents; "
        f"{'deleting' if args.write else 'would delete'} {len(chosen)} "
        f"(sections {sum(p[3].sections for p in chosen)}, articles {sum(p[3].articles for p in chosen)}, "
        f"CITES in {sum(p[3].cites_in for p in chosen)}, out {sum(p[3].cites_out for p in chosen)}); "
        f"kept {len(kept)}")
    for doc, _, why, _ in kept:
        log(f"   kept «{doc['name']}» (hash {doc_hash(doc)[:12] or '?'}): {why}")

    if not args.write:
        return 0

    totals = {"documents": 0, "sections": 0}
    links: dict[str, int] = defaultdict(int)
    for doc, _, _, _ in chosen:
        try:
            removed = graph.delete(doc)
        except Exception as exc:
            log(f"FAILED deleting «{doc['name']}» (hash {doc_hash(doc)[:12]}): {exc.__class__.__name__}: {exc}")
            log(f"removed before the failure: Documents {totals['documents']}, sections {totals['sections']}, "
                f"links {sum(links.values())} {dict(links)}")
            return 1
        if removed is None:
            log(f"skipped «{doc['name']}» (hash {doc_hash(doc)[:12]}): no longer in the graph under this name")
            continue
        totals["documents"] += removed["documents"]
        totals["sections"] += removed["sections"]
        for kind, n in removed["links"].items():
            links[kind] += n
        detail = ", ".join(f"{kind} {n}" for kind, n in sorted(removed["links"].items()))
        log(f"deleted «{doc['name']}» (hash {doc_hash(doc)[:12]}): Documents {removed['documents']}, "
            f"sections {removed['sections']}, links {sum(removed['links'].values())} ({detail or 'none'})")
    detail = ", ".join(f"{kind} {n}" for kind, n in sorted(links.items()))
    log(f"removed: Documents {totals['documents']}, sections {totals['sections']}, "
        f"links {sum(links.values())} ({detail or 'none'})")
    if links.get("CITES"):
        log("the rulings' CITES edges to these articles went with them: re-link after the re-ingest "
            "(V2 scripts/link_ruling_citations.py)")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Old editions of statutes: find, report, delete (dry run by default).")
    p.add_argument("paths", nargs="*", help="a folder of PDFs, or PDF files")
    p.add_argument("--names", help="file with one PDF file name or archive name per line")
    p.add_argument("--log", action="append", help="ingest log to read load dates from (repeatable)")
    p.add_argument("--write", action="store_true", help="delete the matched Documents")
    p.add_argument("--all-editions", action="store_true", help="also delete the Documents loaded after 16 Oct")
    return p


def main(argv: Optional[list[str]] = None, graph=None, where: str = "") -> int:
    args = parser().parse_args(argv)
    if not args.paths and not args.names:
        parser().error("give a folder, PDF files, or --names")
    own = graph is None
    if own:
        graph, where = connect()
    try:
        return run(args, graph, where)
    finally:
        if own:
            graph.close()


if __name__ == "__main__":
    sys.exit(main())

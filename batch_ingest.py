#!/usr/bin/env python3
"""
Batch ingestion daemon — watches BATCH_UPLOAD_DIR (default /opt/sunnitai-be/paco_upload/)
for PDFs, ingests each one, deletes on success, moves to BATCH_FAILED_DIR (default
/opt/sunnitai-be/document_failed/) on failure. Runs continuously or as a one-shot pass
(--once flag).

Usage:
    python3 batch_ingest.py          # continuous watch mode
    python3 batch_ingest.py --once   # process current files and exit

Settings (environment or /opt/sunnitai-be/.env):
    BATCH_UPLOAD_DIR   folder watched for PDFs
    BATCH_FAILED_DIR   folder that receives the PDFs that failed
    BATCH_LOG_FILE     log file (default /var/log/sunnitai-ingest.log)

Document name is derived from filename stem, with common normalizations.
Override by placing a .name file alongside the PDF:
    "Codice Penale - 2026.pdf" + "Codice Penale - 2026.name" containing "Codice Penale 2026"
For an untagged document (primary law) the sidecar's name is the Document's name:
the title the metadata step extracts from the PDF is stored as extracted_title,
never as name. A [SPECIAL] / [PENALE] / [CIVILE] / [CCNL] sidecar is read as before.
"""
import asyncio
import hashlib
import logging
import logging.handlers
import os
import sys
import time
import argparse
import re
from pathlib import Path

sys.path.insert(0, '/opt/sunnitai-be/src/be/src')
sys.path.insert(0, '/opt/sunnitai-be/src/be/azure-durable-function')

try:
    # Values already in the environment (e.g. the service's EnvironmentFile) win.
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env", override=False)
except ImportError:
    pass

UPLOAD_DIR  = Path(os.environ.get("BATCH_UPLOAD_DIR", "/opt/sunnitai-be/paco_upload"))
FAILED_DIR  = Path(os.environ.get("BATCH_FAILED_DIR", "/opt/sunnitai-be/document_failed"))
LOG_FILE    = Path(os.environ.get("BATCH_LOG_FILE", "/var/log/sunnitai-ingest.log"))
POLL_INTERVAL = 30  # seconds between directory scans

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s — %(message)s",
    handlers=[
        logging.StreamHandler(),
        # Reopens the file when logrotate moves it, instead of writing to the deleted copy.
        logging.handlers.WatchedFileHandler(LOG_FILE),
    ],
)
logger = logging.getLogger("batch_ingest")


TAGS = ("[SPECIAL]", "[PENALE]", "[CIVILE]", "[CCNL]")


def is_tagged(name: str) -> bool:
    """True for a [SPECIAL] / [PENALE] / [CIVILE] / [CCNL] name (a leading BOM skipped,
    as the fast-path checks below skip it)."""
    return name.strip().lstrip('\ufeff').strip().upper().startswith(TAGS)


def sidecar_name(pdf_path: Path) -> str | None:
    """The name a .name sidecar gives an untagged document (primary law): its
    content without a leading BOM and surrounding whitespace. None when there is
    no sidecar, it is empty, or it is tagged -- a tagged sidecar is read exactly as
    before (doc_name_from_pdf), BOM included, since the routing reads it so."""
    name_file = pdf_path.with_suffix(".name")
    if not name_file.exists():
        return None
    name = name_file.read_text(encoding="utf-8").strip().lstrip('\ufeff').strip()
    if not name or is_tagged(name):
        return None
    return name


# A ruling's file as Italgiure names it: snpen@s10@a2025@n03342@tS.pdf (civ/pen, section, year, number,
# type S/O/D), «@» or «_» between the parts.
RULING_FILE = re.compile(r"sn(civ|pen)[@_]s..[@_]a\d{4}[@_]n\d+[@_]t[SOD]")


def is_ruling_file(file_name: str | None) -> bool:
    """True when the file a Document was loaded from is a ruling's (RULING_FILE, anywhere in the name)."""
    return bool(RULING_FILE.search(file_name or ""))


def dedup_copies(found: list[dict], new_doc_id: str) -> list[dict]:
    """The Documents the dedup deletes, of those find_document_by_name found: never the new one itself,
    and never one loaded from a ruling's file, whatever its name -- rulings were stored under a
    statute-like title (7 Dec 2026), and ingesting that statute deleted them."""
    for d in found:
        if d["id"] != new_doc_id and is_ruling_file(d.get("file_name")):
            logger.info("  dedup: keeping '%s' — its source file %s is a ruling's", d.get("name"), d.get("file_name"))
    return [d for d in found if d["id"] != new_doc_id and not is_ruling_file(d.get("file_name"))]


def doc_name_from_pdf(pdf_path: Path) -> str:
    """Derive document name from .name sidecar file or filename stem."""
    name = sidecar_name(pdf_path)
    if name:
        return name
    name_file = pdf_path.with_suffix(".name")
    if name_file.exists():
        return name_file.read_text().strip()
    stem = pdf_path.stem
    import re
    # Only strip trailing year when it's the ONLY suffix after the document name
    # e.g. "Codice Penale - 2026" → "Codice Penale"
    # but NOT "Codice Appalti - 2026-DEF pdf" — keep as-is since "-DEF pdf" is part of the name
    stem = re.sub(r'\s*-\s*20\d\d\s*$', '', stem, flags=re.IGNORECASE)
    stem = re.sub(r'\s*Edizione\s*20\d\d$', '', stem, flags=re.IGNORECASE)
    stem = stem.strip()
    return stem


def check_embeddings(doc_name: str, result: str) -> None:
    """Log an ERROR when the embedding step left sections without embedding_v2.

    The document stays ingested (DONE): its sections are in the graph, they just
    can't be found by vector search until the backfill embeds them.
    """
    try:
        from lex_package.utils.post_process import embedding_summary_ok
        complete = embedding_summary_ok(result)
    except Exception as exc:  # a broken check must never fail the ingestion
        logger.warning("  could not check the embedding result for '%s': %s", doc_name, exc)
        return
    if not complete:
        logger.error(
            "  EMBEDDINGS INCOMPLETE for '%s' — %s — run scripts/backfill_embeddings_v2.py to fill the gaps",
            doc_name, result,
        )


def ingest_one(pdf_path: Path) -> bool:
    """Full pipeline for a single PDF. Returns True on success."""
    doc_name  = doc_name_from_pdf(pdf_path)
    named_by_sidecar = sidecar_name(pdf_path) is not None
    file_name = pdf_path.name
    logger.info("START ▶ %s → '%s'", file_name, doc_name)
    t_start = time.perf_counter()

    try:
        file_content = pdf_path.read_bytes()
        doc_hash = hashlib.sha256(file_content).hexdigest()

        # ── [SPECIAL] fast path: raw chunks straight to the graph, no LLM ──────
        if doc_name.strip().lstrip('﻿').upper().startswith("[SPECIAL]"):
            logger.info("  [SPECIAL] fast path — skipping analisi_parallel/flatten")
            from lex_package.parse import parse
            from lex_package.utils.graph_writer import (
                write_graph_payload,
                find_document_by_name, delete_document_by_id,
            )
            from lex_package.utils.post_process import post_process_embeddings

            # 1. Parse
            t = time.perf_counter()
            articoli = parse(str(pdf_path), doc_name)
            logger.info("  [1/3] parse done %.1fs — %d chunk(s)", time.perf_counter() - t, len(articoli))

            # 2. Build minimal graph payload directly from articoli
            t = time.perf_counter()
            doc_node_id = f"LEGAL_DOC::{doc_hash}"
            nodes = [{
                "id": doc_node_id,
                "labels": ["LEGAL_DOC", "Document"],
                "properties": {
                    "id": doc_node_id,
                    "name": doc_name,
                    "file_name": file_name,
                    "hash": doc_hash,
                    "document_type": "special",
                },
            }]
            relationships = []
            for i, articolo in enumerate(articoli):
                section_id = f"DOCUMENT_SECTION::{doc_hash}::{i}"
                section_name = (articolo.get("titolo") or "")[:80] or f"{doc_hash[:8]}::{i}"
                nodes.append({
                    "id": section_id,
                    "labels": ["Section"],
                    "properties": {
                        "id": section_id,
                        "name": section_name,
                        "plain_text": articolo.get("contenuto") or "",
                        "abstract": (articolo.get("titolo") or "")[:200],
                        "type": "special_chunk",
                    },
                })
                relationships.append({
                    "type": "CONTAINS",
                    "source": doc_node_id,
                    "target": section_id,
                })
            payload = {"nodes": nodes, "relationships": relationships}
            logger.info("  [2/3] built graph payload %.1fs — %d section(s)", time.perf_counter() - t, len(articoli))

            # 2b. Deduplication
            dupes = dedup_copies(find_document_by_name(doc_name), doc_node_id)
            if dupes:
                logger.info("  dedup: removing %d existing copy/copies", len(dupes))
                for d in dupes:
                    delete_document_by_id(d["id"])

            # 3. Write with retry
            t = time.perf_counter()
            max_attempts, backoff = 4, 10
            for attempt in range(1, max_attempts + 1):
                try:
                    nodes_written, rels_written = write_graph_payload(payload)
                    logger.info(
                        "  [3/3] write done %.1fs — %d nodes, %d rels",
                        time.perf_counter() - t, nodes_written, rels_written,
                    )
                    break
                except Exception as exc:
                    transient = any(k in str(exc) for k in (
                        "DatabaseUnavailable", "TransientError",
                        "transaction has been terminated", "Retry your operation",
                    ))
                    if transient and attempt < max_attempts:
                        logger.warning("  Neo4j transient error, retry %d/%d in %ds", attempt, max_attempts, backoff)
                        time.sleep(backoff)
                        backoff *= 2
                    else:
                        raise

            # 4. Post-processing (embeddings)
            t = time.perf_counter()
            pp_result = post_process_embeddings(doc_hash)
            logger.info("  post-processing embeddings done %.1fs — %s", time.perf_counter() - t, pp_result)
            check_embeddings(doc_name, pp_result)

            elapsed = time.perf_counter() - t_start
            logger.info("DONE ✓ '%s' in %.1fs [SPECIAL fast path]", doc_name, elapsed)
            return True

        elif doc_name.strip().lstrip('﻿').upper().startswith("[CCNL]"):
            logger.info("  [CCNL] fast path — skipping analisi_parallel/flatten")
            import re
            from lex_package.parse import parse
            from lex_package.utils.graph_writer import (
                write_graph_payload,
                find_document_by_name, delete_document_by_id,
            )
            from lex_package.utils.post_process import post_process_embeddings

            # 1. Parse
            t = time.perf_counter()
            articoli = parse(str(pdf_path), doc_name)
            logger.info("  [1/3] parse done %.1fs — %d chunk(s)", time.perf_counter() - t, len(articoli))

            # 1b. Extract metadata from doc_name: "[CCNL] {sector} — {subtype} del {date}"
            _name_body = re.sub(r'^\[CCNL\]\s*', '', doc_name.strip().lstrip('﻿'), flags=re.IGNORECASE)
            if " — " in _name_body:
                sector, _rest = _name_body.split(" — ", 1)
            else:
                sector, _rest = _name_body, ""
            sector = sector.strip()
            if " del " in _rest:
                document_subtype, date_str = _rest.split(" del ", 1)
            else:
                document_subtype, date_str = _rest, ""
            document_subtype = document_subtype.strip()
            date_str = date_str.strip()
            macro_category = ""

            def _normalize_date(raw: str):
                raw = (raw or "").strip()
                # DD/MM/YYYY or DD.MM.YYYY
                m = re.match(r'^(\d{2})[./](\d{2})[./](\d{4})$', raw)
                if m:
                    dd, mm, yyyy = m.groups()
                    return f"{yyyy}-{mm}-{dd}"
                # DDMMYYYY (no separators — from filenames)
                m = re.match(r'^(\d{2})(\d{2})(\d{4})$', raw)
                if m:
                    dd, mm, yyyy = m.groups()
                    return f"{yyyy}-{mm}-{dd}"
                return None

            # 1c. Extract valid_from/valid_until from document content
            try:
                import pypdf
                _pdf_reader = pypdf.PdfReader(str(pdf_path))
                _raw_pages = " ".join(
                    _pdf_reader.pages[i].extract_text() or ""
                    for i in range(min(2, len(_pdf_reader.pages)))
                )
                content_blob = _raw_pages + " " + "".join(a.get("contenuto") or "" for a in articoli)[:2000]
            except Exception:
                content_blob = "".join(a.get("contenuto") or "" for a in articoli)[:3000]
            # Decorrenza — take plain "Decorrenza:" first, fallback to any variant
            _decorrenza = (
                re.search(r'Decorrenza\s*:\s*(\d{2}[./]\d{2}[./]\d{4})', content_blob, re.IGNORECASE)
                or re.search(r'Decorrenza[^:\n]*:\s*(\d{2}[./]\d{2}[./]\d{4})', content_blob, re.IGNORECASE)
            )

            # Scadenza — prefer "normativa" as it's the latest binding date, fallback to any variant
            _scadenza = (
                re.search(r'Scadenza\s+normativa\s*:\s*(\d{2}[./]\d{2}[./]\d{4})', content_blob, re.IGNORECASE)
                or re.search(r'Scadenza\s*:\s*(\d{2}[./]\d{2}[./]\d{4})', content_blob, re.IGNORECASE)
                or re.search(r'Scadenza[^:\n]*:\s*(\d{2}[./]\d{2}[./]\d{4})', content_blob, re.IGNORECASE)
            )
            valid_from = _normalize_date(_decorrenza.group(1)) if _decorrenza else _normalize_date(date_str)
            valid_until = _normalize_date(_scadenza.group(1)) if _scadenza else None

            # 2. Build minimal graph payload directly from articoli
            t = time.perf_counter()
            doc_node_id = f"LEGAL_DOC::{doc_hash}"
            nodes = [{
                "id": doc_node_id,
                "labels": ["LEGAL_DOC", "Document"],
                "properties": {
                    "id": doc_node_id,
                    "name": doc_name,
                    "file_name": file_name,
                    "hash": doc_hash,
                    "document_type": "ccnl",
                    "sector": sector,
                    "document_subtype": document_subtype,
                    "macro_category": macro_category,
                    "valid_from": valid_from,
                    "valid_until": valid_until,
                    "is_ccnl": True,
                },
            }]
            relationships = []
            for i, articolo in enumerate(articoli):
                section_id = f"DOCUMENT_SECTION::{doc_hash}::{i}"
                section_name = (articolo.get("titolo") or "")[:80] or f"{doc_hash[:8]}::{i}"
                nodes.append({
                    "id": section_id,
                    "labels": ["Section"],
                    "properties": {
                        "id": section_id,
                        "name": section_name,
                        "plain_text": articolo.get("contenuto") or "",
                        "abstract": (articolo.get("titolo") or "")[:200],
                        "type": "ccnl_chunk",
                    },
                })
                relationships.append({
                    "type": "CONTAINS",
                    "source": doc_node_id,
                    "target": section_id,
                })
            payload = {"nodes": nodes, "relationships": relationships}
            logger.info("  [2/3] built graph payload %.1fs — %d section(s)", time.perf_counter() - t, len(articoli))

            # 2b. Deduplication
            dupes = dedup_copies(find_document_by_name(doc_name), doc_node_id)
            if dupes:
                logger.info("  dedup: removing %d existing copy/copies", len(dupes))
                for d in dupes:
                    delete_document_by_id(d["id"])

            # 3. Write with retry
            t = time.perf_counter()
            max_attempts, backoff = 4, 10
            for attempt in range(1, max_attempts + 1):
                try:
                    nodes_written, rels_written = write_graph_payload(payload)
                    logger.info(
                        "  [3/3] write done %.1fs — %d nodes, %d rels",
                        time.perf_counter() - t, nodes_written, rels_written,
                    )
                    break
                except Exception as exc:
                    transient = any(k in str(exc) for k in (
                        "DatabaseUnavailable", "TransientError",
                        "transaction has been terminated", "Retry your operation",
                    ))
                    if transient and attempt < max_attempts:
                        logger.warning("  Neo4j transient error, retry %d/%d in %ds", attempt, max_attempts, backoff)
                        time.sleep(backoff)
                        backoff *= 2
                    else:
                        raise

            # 4. Post-processing (embeddings)
            t = time.perf_counter()
            pp_result = post_process_embeddings(doc_hash)
            logger.info("  post-processing embeddings done %.1fs — %s", time.perf_counter() - t, pp_result)
            check_embeddings(doc_name, pp_result)

            elapsed = time.perf_counter() - t_start
            logger.info("DONE ✓ '%s' in %.1fs [CCNL fast path]", doc_name, elapsed)
            return True

        # 1. Parse + LLM
        logger.info("  [1/4] parse + LLM analysis")
        from lex_package.analisi import analisi, consolida_analisi
        t = time.perf_counter()
        # the inline rubrica read by the document's name (its sidecar's tag), not the file name
        from lex_package.parsing_utils.parser_regolamento import untagged_document
        with untagged_document(doc_name):
            raw      = asyncio.run(analisi(str(pdf_path), file_name))
        consolidated = asyncio.run(consolida_analisi(raw))
        logger.info("  [1/4] done %.1fs", time.perf_counter() - t)

        # 2. Flatten
        logger.info("  [2/4] flatten")
        from lex_package.utils.flatten import flatten_analisi_invertito, build_neo4j_graph_payload
        t = time.perf_counter()
        flattened = flatten_analisi_invertito(consolidated)
        logger.info("  [2/4] done %.1fs", time.perf_counter() - t)

        # 3. Build payload
        logger.info("  [3/4] build graph payload")
        t = time.perf_counter()
        payload = build_neo4j_graph_payload(
            flattened,
            document_name=doc_name,
            document_hash=doc_hash,
            file_name=file_name,
            pdf_path=str(pdf_path),
            # The sidecar's name wins over the title extracted from the PDF.
            document_name_from_sidecar=named_by_sidecar,
        )
        logger.info("  [3/4] done %.1fs", time.perf_counter() - t)

        # 3b. Deduplication
        from lex_package.utils.graph_writer import (
            is_configured, write_graph_payload,
            find_document_by_name, delete_document_by_id,
        )
        new_doc_id = f"LEGAL_DOC::{doc_hash}"
        dupes = dedup_copies(find_document_by_name(doc_name), new_doc_id)
        if dupes:
            logger.info("  dedup: removing %d existing copy/copies", len(dupes))
            for d in dupes:
                delete_document_by_id(d["id"])

        # 4. Write with retry
        logger.info("  [4/4] write to Neo4j")
        t = time.perf_counter()
        max_attempts, backoff = 4, 10
        for attempt in range(1, max_attempts + 1):
            try:
                nodes, rels = write_graph_payload(payload)
                logger.info(
                    "  [4/4] done %.1fs — %d nodes, %d rels",
                    time.perf_counter() - t, nodes, rels,
                )
                break
            except Exception as exc:
                transient = any(k in str(exc) for k in (
                    "DatabaseUnavailable", "TransientError",
                    "transaction has been terminated", "Retry your operation",
                ))
                if transient and attempt < max_attempts:
                    logger.warning("  Neo4j transient error, retry %d/%d in %ds", attempt, max_attempts, backoff)
                    time.sleep(backoff)
                    backoff *= 2
                else:
                    raise

        # 5. Post-processing (relabel — fast steps only)
        from lex_package.utils.post_process import post_process_fast_steps, post_process_embeddings
        t = time.perf_counter()
        pp_result = post_process_fast_steps(doc_hash)
        logger.info("  [5/5] post-processing done %.1fs — %s", time.perf_counter() - t, pp_result)

        # 6. Generate embeddings (plain-text, dual-write embedding + embedding_v2)
        t = time.perf_counter()
        emb_result = post_process_embeddings(doc_hash)
        logger.info("  [6/6] embeddings done %.1fs — %s", time.perf_counter() - t, emb_result)
        check_embeddings(doc_name, emb_result)

        elapsed = time.perf_counter() - t_start
        logger.info("DONE ✓ '%s' in %.1fs", doc_name, elapsed)
        return True

    except Exception as exc:
        logger.error("FAILED ✗ '%s' — %s", doc_name, exc, exc_info=True)
        return False


_LOCK_TIMEOUT_SECONDS = 3600  # 1 hour — any lock older than this is stale

def _clear_stale_locks() -> None:
    """Remove lock files from crashed/killed previous runs."""
    import time
    for lock in UPLOAD_DIR.rglob("*.lock"):
        age = time.time() - lock.stat().st_mtime
        if age > _LOCK_TIMEOUT_SECONDS:
            logger.warning("Removing stale lock (%.0fs old): %s", age, lock.name)
            lock.unlink(missing_ok=True)


def process_directory() -> int:
    """Process all PDFs in UPLOAD_DIR. Returns count of successes."""
    _clear_stale_locks()
    pdfs = sorted(UPLOAD_DIR.rglob("*.pdf"))
    if not pdfs:
        return 0

    logger.info("Found %d PDF(s) to ingest", len(pdfs))
    successes = 0

    for pdf_path in pdfs:
        lock = pdf_path.with_suffix(".lock")
        if lock.exists():
            age = time.time() - lock.stat().st_mtime
            logger.info("SKIP (locked, %.0fs old): %s", age, pdf_path.name)
            continue

        # Claim the file
        lock.touch()
        try:
            success = ingest_one(pdf_path)
            sidecar = pdf_path.with_suffix(".name")

            if success:
                pdf_path.unlink()
                if sidecar.exists():
                    sidecar.unlink()
                successes += 1
            else:
                FAILED_DIR.mkdir(parents=True, exist_ok=True)
                dest = FAILED_DIR / pdf_path.name
                pdf_path.rename(dest)
                if sidecar.exists():
                    sidecar.rename(FAILED_DIR / sidecar.name)
                logger.warning("Moved to failed: %s", dest)
        finally:
            if lock.exists():
                lock.unlink()

        time.sleep(5)

    return successes


def main():
    parser = argparse.ArgumentParser(description="SunnitAI batch ingestion daemon")
    parser.add_argument("--once", action="store_true", help="Process current files and exit")
    args = parser.parse_args()

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    FAILED_DIR.mkdir(parents=True, exist_ok=True)

    logger.info("Batch ingest daemon starting — watching %s", UPLOAD_DIR)

    if args.once:
        process_directory()
        return

    while True:
        try:
            process_directory()
        except Exception as exc:
            logger.error("Unexpected error in main loop: %s", exc, exc_info=True)
        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()

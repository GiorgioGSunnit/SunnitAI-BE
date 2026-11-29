#!/usr/bin/env python3
"""
Offline check of how Normattiva PDFs are split into articles: for each PDF in a folder it
runs parse -> analisi -> consolida -> flatten -> graph payload as batch_ingest.py does, and
prints per document

  articles   article records the parser produced
  footer     articles whose text still has a line of Normattiva's running header or footer
             (print date, "Normattiva - Export", the esporta URL, "N/M"; also "Pagina N di M"
             and "- N -"): must be 0
  slugged    Section names with a Capitolo/Titolo slug in front of the number
             ("disposizioni_carattere.1"): must be 0 for primary law
  new / lost article numbers found / no longer found compared with a baseline parse
  titles     articles (by number, in both) whose rubrica differs from the baseline's

NO DATABASE, NO LLM, NO EMBEDDINGS: the LLM analysis, the metadata extraction, the graph
enrichment and the embedding calls are replaced by stubs that return nothing, and the
Neo4j / LLM settings are removed from the environment before anything is imported. Nothing
is written next to the PDFs; the document name is read from the .name sidecar, as
batch_ingest does.

The baseline is the same check run in a separate process on another checkout, e.g. a
worktree of main:
    git worktree add /tmp/be_main main
    venv/bin/python scripts/check_normattiva_parse.py "<folder>" --baseline-src /tmp/be_main/src/be/src
    git worktree remove /tmp/be_main

Usage (a virtualenv with PyMuPDF, pydantic, langchain-core, langchain-openai, openai):
    venv/bin/python scripts/check_normattiva_parse.py FOLDER [--baseline-src DIR | --baseline-json FILE] [--json OUT]

  --src           the lex_package root to import (default: this checkout's src/be/src)
  --baseline-src  the lex_package root of the baseline checkout; without it no new/lost
  --baseline-json the --json output of an earlier run, as the baseline (no second parse)
  --json          also write the per-document results (article numbers included) as JSON
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import io
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import types
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

# Before any import that could read them: nothing here may reach a database or a model.
for _var in ("NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD", "NEO4J_DATABASE",
             "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "LLM_BASE_URL_FALLBACK", "LLM_API_KEY_FALLBACK",
             "LLM_FALLBACK_MODEL", "LLM_EMBEDDING_BASE_URL", "LLM_EMBEDDING_API_KEY", "LLM_EMBEDDING_MODEL",
             "OPENAI_API_KEY", "OPENAI_BASE_URL"):
    os.environ.pop(_var, None)

# The forms Normattiva's browser print puts on every page (26 Nov 2026 exports), plus the
# two other forms of a page footer the brief named; whole lines only.
FOOTER_LINE = [
    re.compile(r"^\s*\d{2}/\d{2}/\d{2}, \d{2}:\d{2}\s*$", re.M),         # print date and time
    re.compile(r"^\s*Normattiva - Export\s*$", re.M),                    # page title
    re.compile(r"^\s*https?://(?:www\.)?normattiva\.it/esporta/\S*\s*$", re.M),
    re.compile(r"^\s*Pagina \d+ di \d+\s*$", re.M | re.I),
    re.compile(r"^\s*[—–-]\s*\d+\s*[—–-]\s*$", re.M),
]
# Anywhere in a text, for the Section texts flatten may have joined into one line.
FOOTER_ANYWHERE = re.compile(r"normattiva\.it/esporta|Normattiva - Export|\b\d{2}/\d{2}/\d{2}, \d{2}:\d{2}\b")
# A slug in front of an article number: a word, then ".<digit>" ("disposizioni_carattere.1").
SLUGGED = re.compile(r"^[^\W\d_]\w*\.\d")


def has_footer(text: str, page_count: int) -> bool:
    if any(p.search(text) for p in FOOTER_LINE):
        return True
    # "7/46": the page counter, over this document's page count
    return bool(re.search(rf"^\s*\d{{1,4}}/{page_count}\s*$", text, re.M))


def article_number(identificativo) -> str:
    """'Art. 18-bis' -> '18-bis', 'prel-Art. 1' -> 'prel-1', parser_generic's '006a' as is."""
    s = str(identificativo or "").strip()
    m = re.match(r"^(?:(\w+)-)?Art(?:icolo)?\.?\s*(.+)$", s, re.IGNORECASE)
    if m:
        return (f"{m.group(1).lower()}-" if m.group(1) else "") + m.group(2).strip()
    return s


def document_name(pdf: Path) -> str:
    """The .name sidecar's content (BOM and whitespace stripped), else the file stem."""
    sidecar = pdf.with_suffix(".name")
    if sidecar.exists():
        name = sidecar.read_text(encoding="utf-8").strip().lstrip("﻿").strip()
        if name:
            return name
    return pdf.stem


def install_stubs() -> None:
    """Replace every model, embedding and upload call of the pipeline with a no-op."""
    # First, so that every module importing them binds these: a call that the stubs
    # below miss fails here instead of reaching a model.
    from lex_package.llm import factory

    def _refuse(*_a, **_k):
        raise RuntimeError("check_normattiva_parse: no model calls")

    factory.build_chat_model = _refuse
    factory.build_embedding_model = _refuse

    from lex_package import analisi_parallel
    from lex_package.t.analisi_articolo import Analisi_Paragrafo
    from lex_package.utils import embeddings, graph_enrichment, metadata_extraction

    class _NoLLM:
        async def ainvoke(self, _messages):
            return Analisi_Paragrafo()

    analisi_parallel._get_structured_llm = lambda: _NoLLM()
    analisi_parallel._get_structured_llm_fallback = lambda: _NoLLM()
    analisi_parallel.embed_text = lambda _text: []
    embeddings.embeddings_enabled = lambda: False
    metadata_extraction.extract_document_metadata = lambda **_kw: None
    graph_enrichment.enrich_neo4j_graph_payload = lambda payload, **_kw: payload
    # analisi_parallel uploads its debug log through utils.blob_storage_client
    blob = types.ModuleType("utils.blob_storage_client")
    blob.upload_debug_log = lambda *_a, **_k: None
    utils_pkg = sys.modules.get("utils") or types.ModuleType("utils")
    utils_pkg.blob_storage_client = blob
    sys.modules.setdefault("utils", utils_pkg)
    sys.modules["utils.blob_storage_client"] = blob


def check_pdf(pdf: Path) -> dict:
    import fitz
    from lex_package.analisi import analisi, consolida_analisi
    from lex_package.utils.flatten import flatten_analisi_invertito, build_neo4j_graph_payload

    with fitz.open(str(pdf)) as doc:
        page_count = doc.page_count
    name = document_name(pdf)
    doc_hash = hashlib.sha256(pdf.read_bytes()).hexdigest()
    with contextlib.redirect_stdout(io.StringIO()):            # the parsers print a lot
        articoli = asyncio.run(analisi(str(pdf), pdf.name))
        footer_articles = [
            article_number(a.get("identificativo")) for a in articoli
            if has_footer(f"{a.get('titolo') or ''}\n{a.get('contenuto') or ''}", page_count)
        ]
        numbers = [article_number(a.get("identificativo")) for a in articoli]
        consolidated = asyncio.run(consolida_analisi(articoli))
        flattened = flatten_analisi_invertito(consolidated)
        payload = build_neo4j_graph_payload(
            flattened, document_name=name, document_hash=doc_hash, file_name=pdf.name, pdf_path=str(pdf),
        )
    sections = [n["properties"] for n in payload["nodes"] if "DOCUMENT_SECTION" in n["labels"]]
    document = next(n["properties"] for n in payload["nodes"] if "LEGAL_DOC" in n["labels"])
    return {
        "pdf": pdf.name,
        "name": name,
        "document_type": document.get("document_type"),
        "pages": page_count,
        "articles": len(articoli),
        "numbers": numbers,
        "titles": {article_number(a.get("identificativo")): (a.get("titolo") or "").strip() for a in articoli},
        "footer_articles": footer_articles,
        "sections": len(sections),
        "footer_sections": [s["name"] for s in sections if FOOTER_ANYWHERE.search(s.get("plain_text") or "")],
        "slugged": [s["name"] for s in sections if SLUGGED.match(s["name"] or "")],
    }


def run_checks(folder: Path, src: Path) -> list[dict]:
    sys.path.insert(0, str(src))
    logging.basicConfig(level=logging.ERROR)
    install_stubs()
    results = []
    for pdf in sorted(folder.glob("*.pdf")):                  # the folder only, not its subfolders
        results.append(check_pdf(pdf))
        print(f"  parsed {pdf.name}", file=sys.stderr, flush=True)
    return results


def baseline(folder: Path, baseline_src: Path) -> dict[str, dict]:
    """The same check, importing lex_package from *baseline_src*, in its own process."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "baseline.json"
        subprocess.run([sys.executable, __file__, str(folder), "--src", str(baseline_src),
                        "--json", str(out), "--quiet"], check=True)
        return {r["pdf"]: r for r in json.loads(out.read_text(encoding="utf-8"))}


def print_table(results: list[dict], base: dict[str, dict] | None) -> None:
    def pair(key, r, b, count=len):
        now = count(r[key]) if not isinstance(r[key], int) else r[key]
        if b is None:
            return str(now)
        before = count(b[key]) if not isinstance(b[key], int) else b[key]
        return f"{before}->{now}"

    head = (f"{'document':42} {'pages':>5} {'articles':>9} {'footer':>7} {'slugged':>8} {'new':>4} {'lost':>4} "
            f"{'titles':>6}  new article numbers")
    print(head)
    print("-" * len(head))
    totals = {"articles": 0, "footer": 0, "slugged": 0, "new": 0, "lost": 0, "base_articles": 0,
              "base_footer": 0, "base_slugged": 0, "footer_sections": 0, "base_footer_sections": 0, "titles": 0}
    for r in results:
        b = (base or {}).get(r["pdf"]) if base is not None else None
        new = sorted(set(r["numbers"]) - set(b["numbers"]), key=_order) if b else []
        lost = sorted(set(b["numbers"]) - set(r["numbers"]), key=_order) if b else []
        titles = (sum(1 for n, title in r.get("titles", {}).items()
                      if n in b.get("titles", {}) and b["titles"][n] != title) if b else 0)
        print(f"{r['pdf'][:42]:42} {r['pages']:5d} {pair('articles', r, b):>9} {pair('footer_articles', r, b):>7} "
              f"{pair('slugged', r, b):>8} {len(new) if b else '-':>4} {len(lost) if b else '-':>4} "
              f"{titles if b else '-':>6}  "
              f"{', '.join(new)}{'  LOST: ' + ', '.join(lost) if lost else ''}")
        totals["articles"] += r["articles"]
        totals["footer"] += len(r["footer_articles"])
        totals["slugged"] += len(r["slugged"])
        totals["footer_sections"] += len(r["footer_sections"])
        totals["new"] += len(new)
        totals["lost"] += len(lost)
        totals["titles"] += titles
        if b:
            totals["base_articles"] += b["articles"]
            totals["base_footer"] += len(b["footer_articles"])
            totals["base_slugged"] += len(b["slugged"])
            totals["base_footer_sections"] += len(b["footer_sections"])
    print("-" * len(head))
    if base is not None:
        print(f"{'TOTAL (' + str(len(results)) + ' documents)':42} {'':5} "
              f"{str(totals['base_articles']) + '->' + str(totals['articles']):>9} "
              f"{str(totals['base_footer']) + '->' + str(totals['footer']):>7} "
              f"{str(totals['base_slugged']) + '->' + str(totals['slugged']):>8} {totals['new']:>4} {totals['lost']:>4} "
              f"{totals['titles']:>6}")
        print(f"Sections with footer text anywhere: {totals['base_footer_sections']} -> {totals['footer_sections']}")
    else:
        print(f"{'TOTAL (' + str(len(results)) + ' documents)':42} {'':5} {totals['articles']:>9} "
              f"{totals['footer']:>7} {totals['slugged']:>8}")
        print(f"Sections with footer text anywhere: {totals['footer_sections']}")


def _order(number: str):
    m = re.match(r"^(?:(\w+)-)?(\d+)(.*)$", number)
    return (m.group(1) or "", int(m.group(2)), m.group(3)) if m else ("~", 0, number)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--src", type=Path, default=_ROOT / "src" / "be" / "src")
    ap.add_argument("--baseline-src", type=Path)
    ap.add_argument("--baseline-json", type=Path)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--quiet", action="store_true", help="no table (the baseline's own process)")
    args = ap.parse_args()

    base = baseline(args.folder, args.baseline_src) if args.baseline_src else None
    if args.baseline_json:
        base = {r["pdf"]: r for r in json.loads(args.baseline_json.read_text(encoding="utf-8"))}
    results = run_checks(args.folder, args.src)
    if args.json:
        args.json.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    if not args.quiet:
        print_table(results, base)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""9 Dec 2026 (A1): per law PDF, every article heading of its raw text must come out as a section of its own.

For each PDF: the headings found in the text (lex_package.parsing_utils.article_census: «Art. N», its estensioni, and
the bare «391-bis. Rubrica» of an inserted article), the sections the ingest pipeline produces (parse -> analisi ->
consolida -> flatten -> graph payload, as check_normattiva_parse.py runs it: no model, no graph, no embeddings), and
the headings with no section. Exit 1 when a law has one.

The parse can come from another checkout (--src: its lex_package root), so the same census reads the old parser and the
new one; the census itself is always this checkout's.

    venv/bin/python scripts/check_article_completeness.py PDF_OR_FOLDER ... [--src DIR] [--json OUT] [--name NAME]

  --name   the document name to parse under (default: the .name sidecar, else the file stem); a name with a tag
           ([PENALE] ...) parses as a tagged document
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import importlib.util
import io
import json
import logging
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))


def _census_module():
    spec = importlib.util.spec_from_file_location(
        "article_census_here", ROOT / "src" / "be" / "src" / "lex_package" / "parsing_utils" / "article_census.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module             # a dataclass reads its module from sys.modules
    spec.loader.exec_module(module)
    return module


def pdfs_of(paths) -> list[Path]:
    out = []
    for p in map(Path, paths):
        out += sorted(p.glob("*.pdf")) if p.is_dir() else [p]
    return out


def page_texts(pdf: Path) -> list[str]:
    import fitz
    from lex_package.utils.pdf_extract import extract_page_text
    with fitz.open(str(pdf)) as doc:
        return [extract_page_text(doc[i]) for i in range(doc.page_count)]


def section_names(pdf: Path, name: str) -> list[str]:
    from lex_package.analisi import analisi, consolida_analisi
    from lex_package.utils.flatten import build_neo4j_graph_payload, flatten_analisi_invertito
    with contextlib.redirect_stdout(io.StringIO()):
        articoli = asyncio.run(analisi(str(pdf), name if name.lower().endswith(".pdf") else pdf.name))
        flat = flatten_analisi_invertito(asyncio.run(consolida_analisi(articoli)))
        payload = build_neo4j_graph_payload(flat, document_name=name, document_hash=hashlib.sha256(
            pdf.read_bytes()).hexdigest(), file_name=pdf.name, pdf_path=str(pdf))
    return [n["properties"]["name"] for n in payload["nodes"] if "DOCUMENT_SECTION" in n["labels"]]


def check(pdf: Path, census, name: str | None = None) -> dict:
    import check_normattiva_parse as C
    name = name or C.document_name(pdf)
    try:
        from lex_package.parsing_utils.parser_regolamento import untagged_document
    except ImportError:                     # an old checkout: no such switch
        untagged_document = None
    with (untagged_document(name) if untagged_document else contextlib.nullcontext()):
        names = section_names(pdf, name)
    result = census.census(page_texts(pdf), names)
    out = {"pdf": pdf.name, "name": name, "headings": len(result.headings), "sections": result.sections,
           "missing": result.missing}
    if not result.headings:                 # nothing to compare: a print the census cannot read is no pass
        out["error"] = "no article heading found in the text (no «Art. N» line): not ingest-ready as printed"
    return out


def line_of(r: dict) -> str:
    """One PDF's report line."""
    if "headings" not in r:
        return f"{r['pdf']}: {r['error']}"
    missing = r["missing"]
    shown = f" ({', '.join(missing[:12])}{' …' if len(missing) > 12 else ''})" if missing else ""
    return (f"{r['pdf']}: " + (f"{r['error']}; " if r.get("error") else "")
            + f"{r['headings']} headings, {r['sections']} sections, {len(missing)} with no section{shown}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--src", default=str(ROOT / "src" / "be" / "src"))
    ap.add_argument("--json")
    ap.add_argument("--name")
    args = ap.parse_args(argv)
    sys.path.insert(0, args.src)
    logging.basicConfig(level=logging.ERROR)
    import check_normattiva_parse as C
    C.install_stubs()
    census = _census_module()
    rows = []
    for pdf in pdfs_of(args.paths):
        try:
            rows.append(check(pdf, census, args.name))
        except Exception as exc:            # noqa: BLE001 -- reported, never skipped
            rows.append({"pdf": pdf.name, "error": f"{type(exc).__name__}: {exc}"[:300]})
        print(line_of(rows[-1]), flush=True)
    if args.json:
        Path(args.json).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if any(r.get("missing") or r.get("error") for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())

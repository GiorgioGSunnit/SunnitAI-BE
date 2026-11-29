#!/usr/bin/env python3
"""
Offline proof that the [PENALE] / [CIVILE] / [SPECIAL] / [CCNL] ingestion paths are byte for
byte what they were: batch_ingest.ingest_one (the batch daemon) and watcher.process_pdf (the
sunnitai-watcher service) run on the synthetic fixtures of scripts/fixtures/tagged_paths (a
penal and a civil ruling, a dottrina book, a CCNL; for batch_ingest the tag in the sidecar,
with and without a BOM, or in the file name; for the watcher in the file name, the only name
it reads) and everything they would hand on is recorded per case:

  doc_name       the name doc_name_from_pdf gives
  parse          every articoli list lex_package.parse.parse returned
  llm_messages   every message the analysis would have sent to the model
  dedup          the names the dedup looked up, the ids it would have deleted
  payloads       every graph payload it would have written (meta.generated_at_utc blanked)
  post_process   the post-processing calls
  ok             ingest_one's / process_pdf's result

NO DATABASE, NO LLM, NO EMBEDDINGS: every model, Neo4j, embedding and upload call is a stub
(the model's answers are empty analyses, the metadata step returns a fixed title so that the
name resolution runs), the Neo4j / LLM settings are removed from the environment and the
checkout's .env is not read.

Usage: run it on two checkouts and compare the JSON files byte for byte, e.g. main:
    git worktree add /tmp/be_main main
    venv/bin/python scripts/check_tagged_paths.py --root /tmp/be_main --json /tmp/main.json
    venv/bin/python scripts/check_tagged_paths.py --root . --json /tmp/branch.json
    cmp /tmp/main.json /tmp/branch.json
scripts/fixtures/tagged_paths/main.json is main's output (9e937d7, 29 Nov 2026);
lex_package/utils/test_tagged_paths.py compares this checkout with it.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

_HERE = Path(__file__).resolve().parent
FIXTURES = _HERE / "fixtures" / "tagged_paths"
BOM = "﻿"

# (case, fixture PDF, file name it is ingested under, .name sidecar content or None)
CASES = (
    ("penale_sidecar", "ruling_penale.pdf", "cass_pen_1234_2025.pdf", "[PENALE] Cass. pen. Sez. IV n. 1234/2025\n"),
    ("penale_sidecar_bom", "ruling_penale.pdf", "cass_pen_1234_2025.pdf",
     BOM + "[PENALE] Cass. pen. Sez. IV n. 1234/2025\n"),
    ("civile_file_name", "ruling_civile.pdf", "[CIVILE] Cass. civ. Sez. III n. 5678 2025.pdf", None),
    ("civile_sidecar_bom", "ruling_civile.pdf", "cass_civ_5678.pdf", BOM + "[CIVILE] Cass. civ. Sez. III n. 5678/2025"),
    ("special_sidecar", "dottrina_special.pdf", "manuale.pdf", "[SPECIAL] Manuale di diritto penale 2024\n"),
    ("special_sidecar_bom", "dottrina_special.pdf", "manuale.pdf", BOM + "[SPECIAL] Manuale di diritto penale 2024\n"),
    ("ccnl_sidecar", "ccnl.pdf", "ccnl_commercio.pdf", "[CCNL] Commercio — Rinnovo del 22/03/2024\n"),
    ("ccnl_sidecar_bom", "ccnl.pdf", "ccnl_commercio.pdf", BOM + "[CCNL] Commercio — Rinnovo del 22/03/2024\n"),
)
# (case, fixture PDF, file name): watcher.process_pdf names the document by its file stem
WATCHER_CASES = (
    ("watcher_penale", "ruling_penale.pdf", "[PENALE] Cass. pen. Sez. IV n. 1234 2025.pdf"),
    ("watcher_civile", "ruling_civile.pdf", "[CIVILE] Cass. civ. Sez. III n. 5678 2025.pdf"),
    ("watcher_special", "dottrina_special.pdf", "[SPECIAL] Manuale di diritto penale 2024.pdf"),
    ("watcher_ccnl", "ccnl.pdf", "[CCNL] Commercio — Rinnovo del 22-03-2024.pdf"),
)
EXTRACTED_TITLE = "Titolo estratto dal PDF"

for _var in ("NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD", "NEO4J_DATABASE",
             "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "LLM_BASE_URL_FALLBACK", "LLM_API_KEY_FALLBACK",
             "LLM_FALLBACK_MODEL", "LLM_EMBEDDING_BASE_URL", "LLM_EMBEDDING_API_KEY", "LLM_EMBEDDING_MODEL",
             "OPENAI_API_KEY", "OPENAI_BASE_URL"):
    os.environ.pop(_var, None)


def _jsonable(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def install_stubs(record: dict) -> None:
    """Every model, database, embedding and upload call of the pipeline recorded or refused."""
    from lex_package.llm import factory

    def _refuse(*_a, **_k):
        raise RuntimeError("check_tagged_paths: no model calls")

    factory.build_chat_model = _refuse
    factory.build_embedding_model = _refuse

    from lex_package import analisi as analisi_module, analisi_parallel, parse as parse_module
    from lex_package.t.analisi_articolo import Analisi_Paragrafo
    from lex_package.t.document_metadata import DocumentMetadata
    from lex_package.utils import embeddings, graph_enrichment, graph_writer, metadata_extraction, post_process

    class _RecordingLLM:
        async def ainvoke(self, messages):
            record["llm_messages"].append([getattr(m, "content", str(m)) for m in messages])
            return Analisi_Paragrafo()

    analisi_parallel._get_structured_llm = lambda: _RecordingLLM()
    analisi_parallel._get_structured_llm_fallback = lambda: _RecordingLLM()
    analisi_parallel.embed_text = lambda _text: []
    embeddings.embeddings_enabled = lambda: False
    metadata_extraction.extract_document_metadata = lambda **_kw: DocumentMetadata(document_name=EXTRACTED_TITLE)
    graph_enrichment.enrich_neo4j_graph_payload = lambda payload, **_kw: payload

    real_parse = parse_module.parse

    def _parse(*args, **kwargs):
        articoli = real_parse(*args, **kwargs)
        record["parse"].append(_jsonable(articoli))
        return articoli

    parse_module.parse = _parse
    analisi_module.parse = _parse

    graph_writer.is_configured = lambda: True
    graph_writer.find_document_by_name = lambda name: record["dedup"].append(["find", name]) or []
    graph_writer.delete_document_by_id = lambda doc_id: record["dedup"].append(["delete", doc_id])

    def _write(payload):
        payload = _jsonable(payload)
        if isinstance(payload.get("meta"), dict) and "generated_at_utc" in payload["meta"]:
            payload["meta"]["generated_at_utc"] = "<generated_at_utc>"
        record["payloads"].append(payload)
        return len(payload.get("nodes") or []), len(payload.get("relationships") or [])

    graph_writer.write_graph_payload = _write
    post_process.post_process_fast_steps = lambda doc_hash: record["post_process"].append(["fast", doc_hash]) or "ok"
    post_process.post_process_embeddings = lambda doc_hash: record["post_process"].append(["emb", doc_hash]) or "ok"
    post_process.embedding_summary_ok = lambda _result: True

    blob = types.ModuleType("utils.blob_storage_client")
    blob.upload_debug_log = lambda *_a, **_k: None
    utils_pkg = sys.modules.get("utils") or types.ModuleType("utils")
    utils_pkg.blob_storage_client = blob
    sys.modules.setdefault("utils", utils_pkg)
    sys.modules["utils.blob_storage_client"] = blob


def load_batch_ingest(root: Path, log_file: Path):
    """root/batch_ingest.py as a module, its log in *log_file*, no .env read."""
    os.environ["BATCH_LOG_FILE"] = str(log_file)
    import dotenv
    dotenv.load_dotenv = lambda *_a, **_k: None
    spec = importlib.util.spec_from_file_location("batch_ingest_under_check", root / "batch_ingest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(root: Path) -> list[dict]:
    sys.path.insert(0, str(root / "src" / "be" / "src"))
    record: dict = {}
    install_stubs(record)
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        batch_ingest = load_batch_ingest(root, tmp_path / "ingest.log")
        for case, fixture, file_name, sidecar in CASES:
            folder = tmp_path / case
            folder.mkdir()
            pdf = folder / file_name
            shutil.copyfile(FIXTURES / fixture, pdf)
            if sidecar is not None:
                pdf.with_suffix(".name").write_text(sidecar, encoding="utf-8")
            record.clear()
            record.update({"parse": [], "llm_messages": [], "dedup": [], "payloads": [], "post_process": []})
            with contextlib.redirect_stdout(io.StringIO()):
                doc_name = batch_ingest.doc_name_from_pdf(pdf)
                ok = batch_ingest.ingest_one(pdf)
            result = {"case": case, "fixture": fixture, "file_name": file_name, "sidecar": sidecar,
                      "ok": ok, "doc_name": doc_name, **{k: list(v) for k, v in record.items()}}
            # the temporary folder is the only thing that differs between two runs
            results.append(json.loads(json.dumps(result, ensure_ascii=False).replace(str(folder), "<folder>")))
            print(f"  {case}: ok={ok} parse={len(record['parse'])} llm={len(record['llm_messages'])} "
                  f"payloads={len(record['payloads'])}", file=sys.stderr, flush=True)

        from lex_package import watcher      # after the stubs: it binds graph_writer's functions on import
        for case, fixture, file_name in WATCHER_CASES:
            folder = tmp_path / case
            folder.mkdir()
            pdf = folder / file_name
            shutil.copyfile(FIXTURES / fixture, pdf)
            record.clear()
            record.update({"parse": [], "llm_messages": [], "dedup": [], "payloads": [], "post_process": []})
            with contextlib.redirect_stdout(io.StringIO()):
                ok = asyncio.run(watcher.process_pdf(pdf, folder / "done", folder / "failed"))
            result = {"case": case, "fixture": fixture, "file_name": file_name, "sidecar": None,
                      "ok": ok, "doc_name": pdf.stem, **{k: list(v) for k, v in record.items()}}
            results.append(json.loads(json.dumps(result, ensure_ascii=False).replace(str(folder), "<folder>")))
            print(f"  {case}: ok={ok} parse={len(record['parse'])} llm={len(record['llm_messages'])} "
                  f"payloads={len(record['payloads'])}", file=sys.stderr, flush=True)
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=_HERE.parent, help="the checkout to run (default: this one)")
    ap.add_argument("--json", type=Path, required=True)
    args = ap.parse_args()
    results = run(args.root.resolve())
    import fitz
    out = {"pymupdf": fitz.VersionBind, "cases": results}       # the parse depends on PyMuPDF's version
    args.json.write_text(json.dumps(out, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    failed = [r["case"] for r in results if not r["ok"]]
    if failed:
        print(f"ingest_one failed on: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

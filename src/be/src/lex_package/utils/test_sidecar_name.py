"""The .name sidecar's name is the Document's name of an untagged document (batch_ingest.py):
the title the metadata step extracts from the PDF is stored as extracted_title, never as
name. A tagged sidecar ([SPECIAL] / [PENALE] / [CIVILE] / [CCNL]) is read as before.

batch_ingest.ingest_one runs end to end with every model, database and embedding call
replaced by a stub; the payload it would write is what is checked."""
import importlib.util
from pathlib import Path

import pytest

from lex_package.t.document_metadata import DocumentMetadata
from lex_package.utils.flatten import build_neo4j_graph_payload

_BATCH_INGEST = Path(__file__).resolve().parents[5] / "batch_ingest.py"
SIDECAR = "Depenalizzazione e Sanzioni Amministrative 2026"
EXTRACTED = "LEGGE 24 novembre 1981, n. 689 - Modifiche al sistema penale"
RECORD = {"Tipo": "Articolo", "Articolo": "Articolo18", "Titolo Articolo": "Ordinanza-ingiunzione",
          "Contenuto Articolo": "Entro il termine di trenta giorni dalla data della contestazione."}


@pytest.fixture
def batch_ingest(monkeypatch, tmp_path):
    """batch_ingest.py loaded as a module: its log file in tmp_path, no .env read."""
    monkeypatch.setenv("BATCH_LOG_FILE", str(tmp_path / "ingest.log"))
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: None)
    spec = importlib.util.spec_from_file_location("batch_ingest_under_test", _BATCH_INGEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def extracted_title(monkeypatch):
    from lex_package.utils import graph_enrichment, metadata_extraction
    monkeypatch.setattr(metadata_extraction, "extract_document_metadata",
                        lambda **_kw: DocumentMetadata(document_name=EXTRACTED))
    monkeypatch.setattr(graph_enrichment, "enrich_neo4j_graph_payload", lambda payload, **_kw: payload)


def _document(payload):
    return next(n["properties"] for n in payload["nodes"] if "LEGAL_DOC" in n["labels"])


def test_the_sidecar_name_is_bom_and_whitespace_stripped(batch_ingest, tmp_path):
    pdf = tmp_path / "l_ 689-1981.pdf"
    assert batch_ingest.sidecar_name(pdf) is None
    pdf.with_suffix(".name").write_text(f"﻿  {SIDECAR}\n", encoding="utf-8")
    assert batch_ingest.sidecar_name(pdf) == SIDECAR
    assert batch_ingest.doc_name_from_pdf(pdf) == SIDECAR
    pdf.with_suffix(".name").write_text("\n", encoding="utf-8")
    assert batch_ingest.sidecar_name(pdf) is None               # empty: as before, the content
    assert batch_ingest.doc_name_from_pdf(pdf) == ""


@pytest.mark.parametrize("content", ["﻿[CCNL] Commercio — Rinnovo del 22/03/2024\n",
                                     "﻿[SPECIAL] Manuale di diritto penale 2024\n",
                                     "[PENALE] Cass. pen. Sez. IV n. 1234/2025\n", "﻿[CIVILE] Cass. civ. n. 5678/2025"])
def test_a_tagged_sidecar_is_read_as_before_bom_included(batch_ingest, tmp_path, content):
    # The [SPECIAL] / [CCNL] fast paths and parse() route on this name, and the
    # dedup looks the Document up by it: byte for byte main's value.
    pdf = tmp_path / "doc.pdf"
    pdf.with_suffix(".name").write_text(content, encoding="utf-8")
    assert batch_ingest.sidecar_name(pdf) is None
    assert batch_ingest.doc_name_from_pdf(pdf) == content.strip()


def test_a_sidecar_and_a_different_extracted_title_give_the_sidecar_name(batch_ingest, extracted_title,
                                                                         monkeypatch, tmp_path):
    from lex_package import analisi as analisi_module
    from lex_package.utils import flatten, graph_writer, post_process

    async def _no_analysis(*_a, **_k):
        return []

    written = []
    monkeypatch.setattr(analisi_module, "analisi", _no_analysis)
    monkeypatch.setattr(analisi_module, "consolida_analisi", _no_analysis)
    monkeypatch.setattr(flatten, "flatten_analisi_invertito", lambda _consolidated: [dict(RECORD)])
    monkeypatch.setattr(graph_writer, "find_document_by_name", lambda _name: [])
    monkeypatch.setattr(graph_writer, "write_graph_payload", lambda payload: written.append(payload) or (1, 0))
    monkeypatch.setattr(post_process, "post_process_fast_steps", lambda _hash: {})
    monkeypatch.setattr(post_process, "post_process_embeddings", lambda _hash: "1 embeddings generated")

    pdf = tmp_path / "l_ 689-1981.pdf"
    pdf.write_bytes(b"%PDF-1.4 not parsed: the analysis is stubbed")
    pdf.with_suffix(".name").write_text(f"﻿{SIDECAR}\n", encoding="utf-8")
    assert batch_ingest.ingest_one(pdf) is True

    document = _document(written[0])
    assert document["name"] == SIDECAR
    assert document["extracted_title"] == EXTRACTED
    assert written[0]["meta"]["document_name"] == SIDECAR


def test_without_a_sidecar_the_extracted_title_is_still_the_name(extracted_title, tmp_path):
    # function_app / watcher pass a file-derived name: unchanged, the title wins.
    payload = build_neo4j_graph_payload([dict(RECORD)], document_name="l_ 689-1981", document_hash="h",
                                        file_name="l_ 689-1981.pdf", pdf_path=str(tmp_path / "x.pdf"))
    assert _document(payload)["name"] == EXTRACTED
    assert "extracted_title" not in _document(payload)          # the Document's properties as before

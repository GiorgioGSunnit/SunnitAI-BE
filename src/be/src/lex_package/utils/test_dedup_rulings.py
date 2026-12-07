"""batch_ingest's dedup never deletes a Document loaded from a ruling's file (Italgiure name, «@» or «_»),
whatever its name: rulings stored under a statute-like title went when that statute was ingested (7 Dec
2026). The other copies of the same title still go. Synthetic names, ids and files; every model, database
and embedding call stubbed, as in test_sidecar_name."""
import importlib.util
import re
from pathlib import Path

import pytest

from lex_package.t.document_metadata import DocumentMetadata

_BATCH_INGEST = Path(__file__).resolve().parents[5] / "batch_ingest.py"
TITLE = "Codice Alfa 2026"
RECORD = {"Tipo": "Articolo", "Articolo": "Articolo1", "Titolo Articolo": "Oggetto",
          "Contenuto Articolo": "Il presente codice disciplina la materia alfa."}


@pytest.fixture
def batch_ingest(monkeypatch, tmp_path):
    monkeypatch.setenv("BATCH_LOG_FILE", str(tmp_path / "ingest.log"))
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: None)
    spec = importlib.util.spec_from_file_location("batch_ingest_dedup_rulings", _BATCH_INGEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("file_name", ["snpen@s10@a2025@n03342@tS.pdf", "snciv_sU0_a2021_n12345_tO.clean.pdf",
                                       "archivio/snciv@sL0@a2019@n00001@tD.pdf", "x snpen_s70@a2024_n7_tS"])
def test_a_ruling_s_file(batch_ingest, file_name):
    assert batch_ingest.is_ruling_file(file_name)


@pytest.mark.parametrize("file_name", ["Codice Alfa - 2026.pdf", "snciv@s10@a2025@n03342@tI.pdf",
                                       "snciv@s10@a25@n03342@tS.pdf", "snamm@s10@a2025@n1@tS.pdf",
                                       "snciv-s10-a2025-n1-tS.pdf", "", None])
def test_not_a_ruling_s_file(batch_ingest, file_name):
    assert not batch_ingest.is_ruling_file(file_name)


def _found(new_id):
    return [{"id": new_id, "name": TITLE, "file_name": "Codice Alfa - 2026.pdf"},
            {"id": "LEGAL_DOC::old", "name": "Codice Alfa 2025", "file_name": "Codice Alfa - 2025.pdf"},
            {"id": "LEGAL_DOC::ruling1", "name": "Codice Alfa", "file_name": "snciv@s30@a2024@n01234@tO.pdf"},
            {"id": "LEGAL_DOC::ruling2", "name": "CODICE ALFA 2026", "file_name": "snpen_s10_a2025_n00042_tS.pdf"}]


def test_dedup_copies_keeps_the_rulings_and_the_new_document(batch_ingest):
    kept = batch_ingest.dedup_copies(_found("LEGAL_DOC::new"), "LEGAL_DOC::new")
    assert [d["id"] for d in kept] == ["LEGAL_DOC::old"]


def test_every_dedup_of_batch_ingest_goes_through_dedup_copies():
    source = _BATCH_INGEST.read_text(encoding="utf-8")
    assert len(re.findall(r"find_document_by_name\(doc_name\)", source)) == 3
    assert len(re.findall(r"dupes = dedup_copies\(find_document_by_name\(doc_name\), \w+\)", source)) == 3


def test_ingesting_a_statute_leaves_the_rulings_of_its_title(batch_ingest, monkeypatch, tmp_path):
    from lex_package import analisi as analisi_module
    from lex_package.utils import flatten, graph_enrichment, graph_writer, metadata_extraction, post_process

    async def _no_analysis(*_a, **_k):
        return []

    deleted, written = [], []
    pdf = tmp_path / "alfa.pdf"
    pdf.write_bytes(b"%PDF-1.4 not parsed: the analysis is stubbed")
    pdf.with_suffix(".name").write_text(TITLE, encoding="utf-8")
    import hashlib
    new_id = "LEGAL_DOC::" + hashlib.sha256(pdf.read_bytes()).hexdigest()

    monkeypatch.setattr(metadata_extraction, "extract_document_metadata",
                        lambda **_kw: DocumentMetadata(document_name="Titolo estratto"))
    monkeypatch.setattr(graph_enrichment, "enrich_neo4j_graph_payload", lambda payload, **_kw: payload)
    monkeypatch.setattr(analisi_module, "analisi", _no_analysis)
    monkeypatch.setattr(analisi_module, "consolida_analisi", _no_analysis)
    monkeypatch.setattr(flatten, "flatten_analisi_invertito", lambda _consolidated: [dict(RECORD)])
    monkeypatch.setattr(graph_writer, "find_document_by_name", lambda _name: _found(new_id))
    monkeypatch.setattr(graph_writer, "delete_document_by_id", lambda doc_id: deleted.append(doc_id))
    monkeypatch.setattr(graph_writer, "write_graph_payload", lambda payload: written.append(payload) or (1, 0))
    monkeypatch.setattr(post_process, "post_process_fast_steps", lambda _hash: {})
    monkeypatch.setattr(post_process, "post_process_embeddings", lambda _hash: "1 embeddings generated")

    assert batch_ingest.ingest_one(pdf) is True
    assert deleted == ["LEGAL_DOC::old"]
    assert written

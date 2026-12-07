"""scripts/delete_old_editions.py: a file's Documents are found by the name batch_ingest gives it, matched
exactly; load dates come from the ingest log, else the section id form; a Document loaded after 16 Oct is
kept unless --all-editions; the dry run writes nothing. Synthetic names, hashes and logs; the graph is a
stand-in with the script's three operations. The Cypher was run on Neo4j 5.26 (7 Dec 2026, a synthetic graph:
two editions, a LEGAL_DOC leftover, a never-relabelled DOCUMENT_SECTION, a ruling citing both editions): the
dry run left it unchanged, --write removed the old edition and the leftover with their sections and links and
kept the ruling, the newer edition and the shared source/editor nodes; --all-editions removed the newer one."""
import gzip
import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[5]
_SCRIPT = _ROOT / "scripts" / "delete_old_editions.py"
_BATCH_INGEST = _ROOT / "batch_ingest.py"

H_OLD, H_NEW, H_2025, H_ALFA, H_OTHER = ("a" * 64, "b" * 64, "c" * 64, "d" * 64, "e" * 64)


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module          # the script's dataclasses look their module up there
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def script(monkeypatch, tmp_path):
    """The script as a module: no .env read, its ingest log in tmp_path."""
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("BATCH_LOG_FILE", str(tmp_path / "logs" / "ingest.log"))
    return _load(_SCRIPT, "delete_old_editions_under_test")


def _section(doc_hash, tail, name, cites_in=0, cites_out=0):
    return {"eid": f"s-{doc_hash[:4]}-{tail}", "id": f"DOCUMENT_SECTION::{doc_hash}::{tail}", "name": name,
            "cites_in": cites_in, "cites_out": cites_out}


def _doc(h, name, file_name="x.pdf", label="Document"):
    return {"eid": f"e-{h[:4]}", "id": f"LEGAL_DOC::{h}", "name": name, "hash": h, "file_name": file_name,
            "label": label}


class FakeGraph:
    def __init__(self, docs, sections, fail=False):
        self.docs, self.secs, self.fail = docs, sections, fail
        self.deleted = []

    def documents(self):
        return [dict(d) for d in self.docs if d["eid"] not in self.deleted]

    def sections(self, doc):
        return self.secs.get(doc["eid"], [])

    def delete(self, doc):
        if self.fail:
            raise RuntimeError("connection lost")
        self.deleted.append(doc["eid"])
        n = len(self.secs.get(doc["eid"], []))
        return {"documents": 1, "sections": n, "links": {"CONTAINS": n, "CITES": 3}}


def _graph(**kw):
    docs = [_doc(H_OLD, "Legge Beta 2026", "beta_old.pdf"), _doc(H_NEW, "Legge Beta 2026", "beta_new.pdf"),
            _doc(H_2025, "Legge Beta 2025"), _doc(H_ALFA, "Codice Alfa"), _doc(H_OTHER, "Regolamento Delta 2026")]
    secs = {
        "e-aaaa": [_section(H_OLD, "-8734629187346291873", "1", cites_in=5),
                   _section(H_OLD, "873462918734629187", "1.1"),
                   _section(H_OLD, "0123456789abcdef0123", "2_1", cites_out=1)],
        "e-bbbb": [_section(H_NEW, "0123456789abcdef0124", "1"), _section(H_NEW, "0123456789abcdef0125", "2.0.0")],
        "e-dddd": [_section(H_ALFA, "0123456789abcdef0126", "10-bis.0.0")],
    }
    return FakeGraph(docs, secs, **kw)


def _inputs(tmp_path):
    folder = tmp_path / "pdfs"
    folder.mkdir()
    (folder / "beta.pdf").write_bytes(b"%PDF beta")
    (folder / "beta.name").write_text("Legge Beta 2026\n", encoding="utf-8")
    (folder / "Codice Alfa - 2026.pdf").write_bytes(b"%PDF alfa")
    (folder / "Nuova Legge 2026.pdf").write_bytes(b"%PDF nuova")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "ingest.log").write_text(
        f"2026-12-01 10:00:00,000 INFO — post_process_fast_steps START — document_hash={H_NEW}\n", encoding="utf-8")
    with gzip.open(logs / "ingest.log.2.gz", "wt", encoding="utf-8") as fh:
        fh.write(f"2026-10-03 09:00:00,000 INFO — post_process_fast_steps START — document_hash={H_OLD}\n"
                 "Traceback (most recent call last):\n")
    return folder


def test_a_file_is_named_as_batch_ingest_names_it(script, tmp_path, monkeypatch):
    folder = _inputs(tmp_path)
    (folder / "sub").mkdir()
    (folder / "sub" / "g.pdf").write_bytes(b"%PDF g")
    (folder / "sub" / "g.name").write_text("\ufeff[SPECIAL] Gamma", encoding="utf-8")
    (folder / "UPPER.PDF").write_bytes(b"%PDF upper")
    entries, notes = script.entries_from([str(folder)], None)
    monkeypatch.setenv("BATCH_LOG_FILE", str(tmp_path / "other.log"))
    batch_ingest = _load(_BATCH_INGEST, "batch_ingest_naming_check")
    for entry in entries:
        assert entry.name == batch_ingest.doc_name_from_pdf(folder / entry.label)
    assert [(e.label, e.name, e.how) for e in entries] == [
        ("Codice Alfa - 2026.pdf", "Codice Alfa", "file name"),
        ("Nuova Legge 2026.pdf", "Nuova Legge 2026", "file name"),
        ("beta.pdf", "Legge Beta 2026", "sidecar"),
        ("sub/g.pdf", "\ufeff[SPECIAL] Gamma", "sidecar"),
    ]
    assert entries[2].sha256 == hashlib.sha256(b"%PDF beta").hexdigest()
    assert len(notes) == 1 and "UPPER.PDF" in notes[0]


def test_names_file_lines_are_files_or_archive_names(script, tmp_path):
    names = tmp_path / "names.txt"
    names.write_text("\ufeff# old editions\n\nLegge Beta 2026\nCodice Alfa - 2026.pdf\n", encoding="utf-8")
    entries, _ = script.entries_from([], str(names))
    assert [(e.name, e.how, e.sha256) for e in entries] == [
        ("Legge Beta 2026", "as written", None), ("Codice Alfa", "file name", None)]


def test_section_id_forms_and_article_keys(script):
    form = script.id_form
    assert form("DOCUMENT_SECTION::h::-8734629187346291873") == "python-hash"
    assert form("DOCUMENT_SECTION::h::873462918734629187") == "python-hash"
    assert form("DOCUMENT_SECTION::h::0123456789abcdef0123") == "hex"
    assert form("DOCUMENT_SECTION::h::01234567890123456789") == "hex"   # 20 digits: no Python hash is that long
    assert form("DOCUMENT_SECTION::h::chunk") == "other"
    keys = [script.article_key(n) for n in ("584", "584.1", "584.0.0", "584_2", "all2-39_11", "10-bis.0.0", "")]
    assert keys == ["584", "584", "584", "584", "all2-39", "10-bis", ""]


def test_the_ingest_log_gives_each_hash_its_latest_day(script, tmp_path):
    _inputs(tmp_path)
    (tmp_path / "logs" / "ingest.log.1").write_text(
        f"2026-11-02 08:00:00,000 INFO — post_process_embeddings START — document_hash={H_OLD}\n", encoding="utf-8")
    files = script.log_files([])
    assert [f.name for f in files] == ["ingest.log", "ingest.log.1", "ingest.log.2.gz"]
    ingest = script.read_ingest_log(files)
    assert ingest.last_day == {H_NEW: script.date(2026, 12, 1), H_OLD: script.date(2026, 11, 2)}
    assert (ingest.first, ingest.last) == (script.date(2026, 10, 3), script.date(2026, 12, 1))
    missing = script.read_ingest_log([tmp_path / "nope.log"])
    assert missing.read == [] and "FileNotFoundError" in missing.unreadable[0]


def test_the_rule(script):
    py, hexa = script.Holding(2, 1, 0, 0, {"python-hash": 2}), script.Holding(2, 1, 0, 0, {"hex": 2})
    d = script.date
    assert script.decide(d(2026, 10, 16), hexa, False)[0] is True
    assert script.decide(d(2026, 10, 17), py, False)[0] is False          # the log date wins over the ids
    assert script.decide(None, py, False)[0] is True
    assert script.decide(None, hexa, False)[0] is False
    assert script.decide(d(2026, 12, 1), hexa, True)[0] is True


def test_the_dry_run_reports_and_writes_nothing(script, tmp_path, capsys):
    folder = _inputs(tmp_path)
    graph = _graph()
    assert script.main([str(folder)], graph=graph, where="db:7687, database neo4j") == 0
    out = capsys.readouterr().out
    assert graph.deleted == []
    assert "DRY RUN" in out
    assert "beta.pdf -> «Legge Beta 2026» (sidecar)" in out
    assert "load date 2026-10-03 (ingest log); sections 3 (2 python-hash, 1 hex ids); articles 2; CITES in 5, out 1" in out
    assert "-> delete: loaded 2026-10-03" in out
    assert ("-> kept: loaded 2026-12-01, after 16 Oct (--all-editions deletes it); "
            "batch_ingest's dedup deletes it when it ingests this file") in out
    assert "second edition in the graph: yes -- 2 Documents with this name; «Legge Beta 2025»" in out
    assert ("   Documents of another name, not matched -- never deleted here: 1\n"
            "      «Legge Beta 2025» [same title for the ingest's dedup] file «x.pdf» hash cccccccccccc\n"
            "         load date unknown (not in the ingest log); sections 0; articles 0; CITES in 0, out 0\n"
            "         at ingest: batch_ingest's dedup deletes it when it ingests this file") in out
    assert "Codice Alfa - 2026.pdf -> «Codice Alfa» (file name)" in out
    assert "-> kept: no load date and no pre-15-Oct section ids" in out
    assert "match nothing (new to the graph): 1\n   Nuova Legge 2026.pdf -> «Nuova Legge 2026» (file name)" in out
    assert "Regolamento Delta" not in out
    assert "would delete 1 (sections 3, articles 2, CITES in 5, out 1); kept 2" in out


def test_write_deletes_only_what_the_rule_allows(script, tmp_path, capsys):
    folder = _inputs(tmp_path)
    graph = _graph()
    assert script.main([str(folder), "--write"], graph=graph, where="db") == 0
    out = capsys.readouterr().out
    assert graph.deleted == ["e-aaaa"]
    assert "deleted «Legge Beta 2026» (hash aaaaaaaaaaaa): Documents 1, sections 3, links 6 (CITES 3, CONTAINS 3)" in out
    assert "removed: Documents 1, sections 3, links 6 (CITES 3, CONTAINS 3)" in out
    assert "re-link after the re-ingest" in out


def test_all_editions_deletes_every_exact_match_and_nothing_else(script, tmp_path, capsys):
    folder = _inputs(tmp_path)
    graph = _graph()
    assert script.main([str(folder), "--write", "--all-editions"], graph=graph, where="db") == 0
    assert sorted(graph.deleted) == ["e-aaaa", "e-bbbb", "e-dddd"]   # not «Legge Beta 2025», not Delta


def test_a_document_of_this_very_pdf_is_named_so(script, tmp_path, capsys):
    folder = _inputs(tmp_path)
    graph = _graph()
    graph.docs[1]["hash"] = hashlib.sha256(b"%PDF beta").hexdigest()
    graph.docs[1]["id"] = "LEGAL_DOC::" + graph.docs[1]["hash"]
    script.main([str(folder)], graph=graph, where="db")
    out = capsys.readouterr().out
    assert "-- this file" in out
    assert "it is this same PDF: the ingest writes onto it" in out


def test_a_document_loaded_from_the_same_file_under_another_title_is_listed_not_deleted(script, tmp_path, capsys):
    folder = _inputs(tmp_path)
    graph = _graph()
    graph.docs.append(_doc("9" * 64, "LEGGE 1 gennaio 2026, n. 1 - Disposizioni", "nuova_legge-2026.PDF"))
    graph.docs.append(_doc("8" * 64, "Codice Alfa (testo estratto)", "codice alfa 2026.pdf"))
    graph.secs["e-9999"] = [_section("9" * 64, "-1234567890123456789", "1", cites_in=2)]
    assert script.main([str(folder), "--write", "--all-editions"], graph=graph, where="db") == 0
    out = capsys.readouterr().out
    assert ("   Nuova Legge 2026.pdf -> «Nuova Legge 2026» (file name)\n"
            "      Documents of another name, not matched -- never deleted here: 1\n"
            "         «LEGGE 1 gennaio 2026, n. 1 - Disposizioni» [same file name] file «nuova_legge-2026.PDF» "
            "hash 999999999999\n"
            "            load date unknown (not in the ingest log); sections 1 (1 python-hash ids); articles 1; "
            "CITES in 2, out 0\n"
            "            at ingest: batch_ingest's dedup does not take it (another title): "
            "after the ingest both stay in the graph") in out
    assert "      «Codice Alfa (testo estratto)» [same file name] file «codice alfa 2026.pdf»" in out
    assert "e-9999" not in graph.deleted and "e-8888" not in graph.deleted


def test_file_names_are_compared_without_dashes_underscores_spaces_or_case(script):
    slug = script.file_slug
    assert slug("Codice Alfa - 2026.pdf") == slug("codice_alfa_2026.pdf") == slug("CodiceAlfa-2026.PDF")
    assert slug("Codice Alfa 2025.pdf") != slug("Codice Alfa 2026.pdf")
    assert slug(None) == ""


def test_a_document_loaded_from_a_ruling_s_file_is_never_deleted(script, tmp_path, capsys):
    folder = _inputs(tmp_path)
    graph = _graph()
    graph.docs.append(_doc("7" * 64, "Codice Alfa", "snciv@s30@a2024@n01234@tO.pdf"))      # misread, same name
    graph.docs.append(_doc("6" * 64, "Codice Alfa 2019", "snpen_s10_a2019_n00042_tS.pdf"))  # misread, same title
    assert script.main([str(folder), "--write", "--all-editions"], graph=graph, where="db") == 0
    out = capsys.readouterr().out
    assert "e-7777" not in graph.deleted and "e-6666" not in graph.deleted
    assert "e-dddd" in graph.deleted
    assert ("-> kept: its source file is a ruling's: never deleted here (nor by batch_ingest's dedup), "
            "even with --all-editions") in out
    assert ("«Codice Alfa 2019» [same title for the ingest's dedup] file «snpen_s10_a2019_n00042_tS.pdf»") in out
    assert "at ingest: batch_ingest's dedup never deletes it: its source file is a ruling's" in out
    alfa = out[out.index("Codice Alfa - 2026.pdf ->"):]
    assert "second edition in the graph: no" in alfa.split("\n\n")[0]           # rulings are not editions


def test_a_failed_delete_stops_loudly(script, tmp_path, capsys):
    folder = _inputs(tmp_path)
    assert script.main([str(folder), "--write"], graph=_graph(fail=True), where="db") == 1
    assert "FAILED deleting «Legge Beta 2026»" in capsys.readouterr().out


def test_the_target_never_shows_credentials(script):
    shown = script.target("bolt+s://neo4j:s3cret@db.example:7687/?x=1", "neo4j")
    assert shown == "db.example:7687" and "s3cret" not in shown


def test_importing_batch_ingest_leaves_its_log_setting_alone(script, tmp_path):
    log_file = tmp_path / "logs" / "ingest.log"
    script._ingest_module()
    import os
    assert os.environ["BATCH_LOG_FILE"] == str(log_file)
    assert not log_file.exists()

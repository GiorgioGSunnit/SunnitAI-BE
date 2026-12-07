"""scripts/rename_misread_rulings.py: a Document loaded from a ruling's file (batch_ingest.is_ruling_file) whose
name holds neither «Cass.» nor «n.» gets the name its file spells; the section-code table is printed; a code
not in it gets no name; --write keeps the old name in name_misread_7dec. Synthetic files and names; the graph
is a stand-in with the script's two operations."""
import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[5] / "scripts" / "rename_misread_rulings.py"


@pytest.fixture
def script(monkeypatch, tmp_path):
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("BATCH_LOG_FILE", str(tmp_path / "ingest.log"))
    spec = importlib.util.spec_from_file_location("rename_misread_rulings_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("file_name, name", [
    ("snpen@s10@a2025@n03342@tS.pdf", "Cass. pen. Sez. 1, sent. n. 3342/2025"),
    ("snciv_sL0_a2019_n00001_tO.pdf", "Cass. civ. Sez. Lavoro, ord. n. 1/2019"),
    ("[CIVILE] snciv@sU0@a2021@n12345@tD.clean.pdf", "Cass. civ. Sez. Unite, decr. n. 12345/2021"),
    ("snpen@s70@a2024@n00700@tO.pdf", "Cass. pen. Sez. 7, ord. n. 700/2024"),
])
def test_the_name_the_file_spells(script, file_name, name):
    assert script.proposed(file_name)[0] == name


@pytest.mark.parametrize("code", ["61", "Z0", "9X", "80"])
def test_a_section_code_not_in_the_table_gets_no_name(script, code):
    assert script.proposed(f"snciv@s{code}@a2020@n00001@tO.pdf") == (None, code)


@pytest.mark.parametrize("name, ruling", [
    ("Cass. pen. Sez. 1, sent. n. 3342/2025", True), ("Sentenza n. 12/2024", True), ("Ordinanza N.12", True),
    ("CASS. CIV. 2020", True), ("Codice Civile", False), ("Cod. pen. art. 640", False),
    ("Legge sul Procedimento Amministrativo 2026", False), ("", False), (None, False)])
def test_named_as_a_ruling(script, name, ruling):
    assert script.named_as_ruling(name) is ruling


class FakeRulings:
    def __init__(self, docs, renamed=None):
        self.docs, self.renamed, self.calls = docs, renamed, []

    def documents(self):
        return [dict(d) for d in self.docs]

    def rename(self, rows):
        self.calls.append(rows)
        return len(rows) if self.renamed is None else self.renamed


def _docs():
    def d(eid, name, file_name, kind="interpretation", saved=None):
        return {"eid": eid, "name": name, "file_name": file_name, "document_type": kind, "saved": saved}
    return [d("r1", "Codice Alfa", "snpen@s10@a2025@n03342@tS.pdf"),
            d("r2", "Codice Alfa", "snciv_s30_a2024_n01234_tO.pdf", kind="primary"),
            d("r3", "Legge Beta 2026", "snciv@sU0@a2021@n00007@tS.pdf"),
            d("r4", "Codice Alfa", "snciv@s61@a2020@n00099@tO.pdf"),
            d("ok", "Cass. pen. Sez. 2, sent. n. 5/2025", "snpen@s20@a2025@n00005@tS.pdf"),
            d("st", "Codice Alfa", "Codice Alfa - 2026.pdf", kind="primary"),
            d("ti", "Codice Alfa", "snciv@s10@a2025@n00001@tI.pdf")]


def test_the_dry_run_prints_the_table_the_files_and_the_counts(script, capsys):
    graph = FakeRulings(_docs())
    assert script.main([], graph=graph, where="db") == 0
    out = capsys.readouterr().out
    assert graph.calls == []
    assert ("section codes: s10 = Sez. 1, s20 = Sez. 2, s30 = Sez. 3, s40 = Sez. 4, s50 = Sez. 5, s60 = Sez. 6, "
            "s70 = Sez. 7, sL0 = Sez. Lavoro, sU0 = Sez. Unite; types: tS = sent., tO = ord., tD = decr.") in out
    assert ("Documents loaded from a ruling's file: 5; named as a ruling («Cass.» or «n.»): 1; "
            "statute-like name: 4") in out
    assert "   snpen@s10@a2025@n03342@tS.pdf -> «Codice Alfa» -> «Cass. pen. Sez. 1, sent. n. 3342/2025»" in out
    assert "   snciv_s30_a2024_n01234_tO.pdf -> «Codice Alfa» -> «Cass. civ. Sez. 3, ord. n. 1234/2024»" in out
    assert "   snciv@sU0@a2021@n00007@tS.pdf -> «Legge Beta 2026» -> «Cass. civ. Sez. Unite, sent. n. 7/2021»" in out
    assert "   snciv@s61@a2020@n00099@tO.pdf -> «Codice Alfa» -> (no name: section code s61 not in the table)" in out
    assert "by current name (4 Documents):\n       3  «Codice Alfa»\n       1  «Legge Beta 2026»" in out
    assert "section codes not in the table (not renamed): s61 1" in out
    assert "document_type of these: interpretation 3, primary 1" in out
    assert "would rename: 3" in out
    assert "Codice Alfa - 2026.pdf" not in out and "tI.pdf" not in out


def test_write_renames_and_keeps_the_old_name(script, capsys):
    graph = FakeRulings(_docs(), renamed=2)
    assert script.main(["--write"], graph=graph, where="db") == 0
    out = capsys.readouterr().out
    assert graph.calls == [[
        {"eid": "r2", "old": "Codice Alfa", "new": "Cass. civ. Sez. 3, ord. n. 1234/2024"},   # by name, then file
        {"eid": "r1", "old": "Codice Alfa", "new": "Cass. pen. Sez. 1, sent. n. 3342/2025"},
        {"eid": "r3", "old": "Legge Beta 2026", "new": "Cass. civ. Sez. Unite, sent. n. 7/2021"}]]
    assert "renamed: 2; left alone (name changed since read, or name_misread_7dec already set): 1" in out
    assert "SET d.name_misread_7dec = d.name, d.name = row.new" in script.RENAME
    assert "d.name = row.old AND d.name_misread_7dec IS NULL" in script.RENAME

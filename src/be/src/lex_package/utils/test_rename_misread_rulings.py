"""scripts/rename_misread_rulings.py: a Document loaded from a ruling's file (batch_ingest.is_ruling_file) whose
name holds neither «Cass.» nor «n.» gets the name V2 prints for its file (rulings.render_estremi without its date:
«Cass. pen., Sez. 6, n. 4252/2024»), the chambers read from the V2 section table given with --sections (no table
of its own); the table is printed; --write keeps the old name in name_misread_7dec, after the --undo file
{hash: {file_name, old_name, new_name}} is written; --restore puts the old names back from it. Synthetic files,
names and hashes; the table file has data/ruling_sections.json's shape; the graph is a stand-in with the script's
three operations."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[5] / "scripts" / "rename_misread_rulings.py"
CODES = {"U": "Sez. Un.", "1": "Sez. 1", "2": "Sez. 2", "3": "Sez. 3", "4": "Sez. 4", "5": "Sez. 5", "6": "Sez. 6",
         "7": "Sez. 7", "F": "Sez. fer.", "L": "Sez. L", "T": "Sez. T"}


@pytest.fixture
def script(monkeypatch, tmp_path):
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("BATCH_LOG_FILE", str(tmp_path / "ingest.log"))
    spec = importlib.util.spec_from_file_location("rename_misread_rulings_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _table_file(tmp_path, codes=None, confirmed=False, name="ruling_sections.json"):
    path = tmp_path / name
    path.write_text(json.dumps({"confirmed": confirmed, "sezioni_unite": ["U"], "codes": codes or CODES,
                                "acts": {"S": "sentenza", "O": "ordinanza"}}), encoding="utf-8")
    return path


@pytest.fixture
def table(script, tmp_path):
    return script.Table(_table_file(tmp_path))


@pytest.mark.parametrize("file_name, name", [
    ("snpen@s60@a2024@n04252@tS.pdf", "Cass. pen., Sez. 6, n. 4252/2024"),
    ("snciv_sL0_a2019_n00001_tO.pdf", "Cass. civ., Sez. L, n. 1/2019"),
    ("[CIVILE] snciv@sU0@a2021@n12345@tD.clean.pdf", "Cass. civ., Sez. Un., n. 12345/2021"),
    ("snciv@s61@a2020@n00099@tO.pdf", "Cass. civ., Sez. 6-1, n. 99/2020"),
    ("snciv@sF0@a2022@n00010@tS.pdf", "Cass. civ., Sez. fer., n. 10/2022"),
    ("snciv_sT0_a2023_n00020_tO.pdf", "Cass. civ., Sez. T, n. 20/2023"),
    ("snpen@s70@a2024@n00700@tO.pdf", "Cass. pen., Sez. 7, n. 700/2024"),
])
def test_the_name_v2_prints_for_the_file(script, table, file_name, name):
    assert script.proposed(file_name, table)[0] == name


def test_a_section_code_not_in_the_table_names_no_chamber(script, table):
    assert script.proposed("snciv@sZ0@a2020@n00001@tO.pdf", table) == ("Cass. civ., n. 1/2020", "Z0")


def test_a_file_name_v2_reads_no_estremi_from_gets_no_name(script, table):
    assert script.proposed("snciv@s10@a1899@n00001@tS.pdf", table) == (None, None)


def test_the_chambers_are_the_table_s_not_the_script_s(script, tmp_path):
    other = script.Table(_table_file(tmp_path, codes={"6": "Sez. VI", "U": "Sezioni Unite"}))
    assert script.proposed("snpen@s60@a2024@n04252@tS.pdf", other)[0] == "Cass. pen., Sez. VI, n. 4252/2024"
    assert script.proposed("snciv@sU0@a2021@n00007@tS.pdf", other)[0] == "Cass. civ., Sezioni Unite, n. 7/2021"
    assert script.proposed("snciv@sL0@a2019@n00001@tS.pdf", other)[0] == "Cass. civ., n. 1/2019"


@pytest.mark.parametrize("content", [None, "{not json", json.dumps({"codes": {}}), json.dumps(["U"])])
def test_a_table_unreadable_or_without_codes_stops_the_run_before_the_graph(script, monkeypatch, tmp_path, content):
    path = tmp_path / "sections.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(script, "connect", lambda: pytest.fail("connected with no usable table"))
    with pytest.raises(SystemExit) as stop:
        script.main(["--sections", str(path)])
    assert str(path) in str(stop.value)


def test_sections_is_required(script, capsys):
    with pytest.raises(SystemExit):
        script.main([], graph=FakeRulings([]), where="db")
    assert "--sections" in capsys.readouterr().err


@pytest.mark.parametrize("name, ruling", [
    ("Cass. pen., Sez. 6, n. 4252/2024", True), ("Cass. pen. Sez. 1, sent. n. 3342/2025", True),
    ("Sentenza n. 12/2024", True), ("Ordinanza N.12", True), ("CASS. CIV. 2020", True), ("Codice Civile", False),
    ("Cod. pen. art. 640", False), ("Legge sul Procedimento Amministrativo 2026", False), ("", False), (None, False)])
def test_named_as_a_ruling(script, name, ruling):
    assert script.named_as_ruling(name) is ruling


class FakeRulings:
    def __init__(self, docs, renamed=None, undo=None):
        self.docs, self.renamed, self.undo, self.calls, self.restored = docs, renamed, undo, [], []

    def documents(self):
        return [dict(d) for d in self.docs]

    def rename(self, rows):
        if self.undo is not None:               # the undo file is there before the first write
            assert self.undo.is_file()
        self.calls.append(rows)
        return len(rows) if self.renamed is None else self.renamed

    def restore(self, rows):
        self.restored.append(rows)
        return len(rows)


def _docs():
    def d(eid, name, file_name, kind="interpretation", saved=None):
        return {"eid": eid, "name": name, "file_name": file_name, "document_type": kind, "saved": saved,
                "hash": f"h-{eid}"}
    return [d("r1", "Codice Alfa", "snpen@s10@a2025@n03342@tS.pdf"),
            d("r2", "Codice Alfa", "snciv_s30_a2024_n01234_tO.pdf", kind="primary"),
            d("r3", "Legge Beta 2026", "snciv@sU0@a2021@n00007@tS.pdf"),
            d("r4", "Codice Alfa", "snciv@s61@a2020@n00099@tO.pdf"),
            d("r5", "Codice Alfa", "snciv@sZ0@a2020@n00005@tO.pdf"),
            d("r6", "Legge Beta 2026", "snciv@s10@a1899@n00001@tS.pdf"),
            d("ok", "Cass. pen. Sez. 2, sent. n. 5/2025", "snpen@s20@a2025@n00005@tS.pdf"),
            d("st", "Codice Alfa", "Codice Alfa - 2026.pdf", kind="primary"),
            d("ti", "Codice Alfa", "snciv@s10@a2025@n00001@tI.pdf")]


def test_the_dry_run_prints_the_table_the_files_and_the_counts(script, tmp_path, capsys):
    graph, path = FakeRulings(_docs()), _table_file(tmp_path)
    assert script.main(["--sections", str(path)], graph=graph, where="db") == 0
    out = capsys.readouterr().out
    assert graph.calls == []
    assert f"section table: {path} (sha256 {script.hashlib.sha256(path.read_bytes()).hexdigest()}; confirmed: False)" in out
    assert ("section codes: sU0 = Sez. Un., s10 = Sez. 1, s20 = Sez. 2, s30 = Sez. 3, s40 = Sez. 4, s50 = Sez. 5, "
            "s60 = Sez. 6, s70 = Sez. 7, sF0 = Sez. fer., sL0 = Sez. L, sT0 = Sez. T; s<C><n> with n not 0 = "
            "C's name-n (s61 = Sez. 6-1); a code not in the table: no chamber in the name; the act (t<…>) is not "
            "in the name") in out
    assert ("Documents loaded from a ruling's file: 7; named as a ruling («Cass.» or «n.»): 1; "
            "statute-like name: 6") in out
    assert "   snpen@s10@a2025@n03342@tS.pdf -> «Codice Alfa» -> «Cass. pen., Sez. 1, n. 3342/2025»" in out
    assert "   snciv_s30_a2024_n01234_tO.pdf -> «Codice Alfa» -> «Cass. civ., Sez. 3, n. 1234/2024»" in out
    assert "   snciv@sU0@a2021@n00007@tS.pdf -> «Legge Beta 2026» -> «Cass. civ., Sez. Un., n. 7/2021»" in out
    assert "   snciv@s61@a2020@n00099@tO.pdf -> «Codice Alfa» -> «Cass. civ., Sez. 6-1, n. 99/2020»" in out
    assert "   snciv@sZ0@a2020@n00005@tO.pdf -> «Codice Alfa» -> «Cass. civ., n. 5/2020»" in out
    assert ("   snciv@s10@a1899@n00001@tS.pdf -> «Legge Beta 2026» -> (no name: V2 reads no estremi from this "
            "file name)") in out
    assert "by current name (6 Documents):\n       4  «Codice Alfa»\n       2  «Legge Beta 2026»" in out
    assert "section codes not in the table (named without a chamber): sZ0 1" in out
    assert "file names V2 reads no estremi from (not renamed): 1" in out
    assert "document_type of these: interpretation 5, primary 1" in out
    assert "would rename: 5" in out
    assert "Codice Alfa - 2026.pdf" not in out and "tI.pdf" not in out


def test_write_renames_and_keeps_the_old_name(script, tmp_path, capsys):
    undo = tmp_path / "undo.json"
    graph = FakeRulings(_docs(), renamed=4, undo=undo)
    assert script.main(["--sections", str(_table_file(tmp_path)), "--write", "--undo", str(undo)], graph=graph,
                       where="db") == 0
    out = capsys.readouterr().out
    assert graph.calls == [[    # by name, then file
        {"eid": "r4", "old": "Codice Alfa", "new": "Cass. civ., Sez. 6-1, n. 99/2020"},
        {"eid": "r5", "old": "Codice Alfa", "new": "Cass. civ., n. 5/2020"},
        {"eid": "r2", "old": "Codice Alfa", "new": "Cass. civ., Sez. 3, n. 1234/2024"},
        {"eid": "r1", "old": "Codice Alfa", "new": "Cass. pen., Sez. 1, n. 3342/2025"},
        {"eid": "r3", "old": "Legge Beta 2026", "new": "Cass. civ., Sez. Un., n. 7/2021"}]]
    assert "renamed: 4; left alone (name changed since read, or name_misread_7dec already set): 1" in out
    assert "SET d.name_misread_7dec = d.name, d.name = row.new" in script.RENAME
    assert "d.name = row.old AND d.name_misread_7dec IS NULL" in script.RENAME


# --- the undo file and the restore -------------------------------------------------------------------------------------------

UNDO = {"h-r1": {"file_name": "snpen@s10@a2025@n03342@tS.pdf", "old_name": "Codice Alfa",
                 "new_name": "Cass. pen., Sez. 1, n. 3342/2025"},
        "h-r2": {"file_name": "snciv_s30_a2024_n01234_tO.pdf", "old_name": "Codice Alfa",
                 "new_name": "Cass. civ., Sez. 3, n. 1234/2024"},
        "h-r3": {"file_name": "snciv@sU0@a2021@n00007@tS.pdf", "old_name": "Legge Beta 2026",
                 "new_name": "Cass. civ., Sez. Un., n. 7/2021"},
        "h-r4": {"file_name": "snciv@s61@a2020@n00099@tO.pdf", "old_name": "Codice Alfa",
                 "new_name": "Cass. civ., Sez. 6-1, n. 99/2020"},
        "h-r5": {"file_name": "snciv@sZ0@a2020@n00005@tO.pdf", "old_name": "Codice Alfa",
                 "new_name": "Cass. civ., n. 5/2020"}}


def test_the_undo_file_holds_every_document_to_be_renamed_and_is_written_first(script, tmp_path, capsys):
    undo = tmp_path / "undo.json"
    graph = FakeRulings(_docs(), undo=undo)
    script.main(["--sections", str(_table_file(tmp_path)), "--write", "--undo", str(undo)], graph=graph, where="db")
    assert json.loads(undo.read_text(encoding="utf-8")) == UNDO
    assert not (tmp_path / "undo.json.tmp").exists()
    out = capsys.readouterr().out
    assert f"undo file: {undo} (5 entries; sha256 {script.hashlib.sha256(undo.read_bytes()).hexdigest()})" in out


def test_write_needs_a_new_undo_path_checked_before_the_graph(script, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(script, "connect", lambda: pytest.fail("connected"))
    table = str(_table_file(tmp_path))
    with pytest.raises(SystemExit):
        script.main(["--sections", table, "--write"])
    assert "--undo" in capsys.readouterr().err
    used = tmp_path / "used.json"
    used.write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit) as stop:
        script.main(["--sections", table, "--write", "--undo", str(used)])
    assert "never overwritten" in str(stop.value) and used.read_text(encoding="utf-8") == "{}"
    with pytest.raises(SystemExit) as stop:
        script.main(["--sections", table, "--write", "--undo", str(tmp_path / "no" / "undo.json")])
    assert "no folder" in str(stop.value)


def test_the_dry_run_writes_no_undo_file(script, tmp_path, capsys):
    undo = tmp_path / "undo.json"
    script.main(["--sections", str(_table_file(tmp_path)), "--undo", str(undo)], graph=FakeRulings(_docs()), where="db")
    assert not undo.exists() and "not written (dry run)" in capsys.readouterr().out


def test_a_document_without_a_key_is_not_renamed(script, tmp_path, capsys):
    docs = _docs()
    docs[0]["hash"] = None                                  # r1: no hash
    docs[2]["hash"] = docs[3]["hash"] = "h-same"            # r3, r4: one hash
    docs[4]["saved"] = "Codice Alfa"                        # r5: already renamed once -- left alone, not in the file
    undo = tmp_path / "undo.json"
    graph = FakeRulings(docs, undo=undo)
    script.main(["--sections", str(_table_file(tmp_path)), "--write", "--undo", str(undo)], graph=graph, where="db")
    assert [r["eid"] for r in graph.calls[0]] == ["r2"]
    assert list(json.loads(undo.read_text(encoding="utf-8"))) == ["h-r2"]
    out = capsys.readouterr().out
    assert "not renamed, no key for the undo file: hash shared 2, no hash 1" in out
    assert "already holding name_misread_7dec: 1 (left alone by --write)" in out


def _renamed_graph():
    """The graph after --write: r1-r4 renamed (r4 since named otherwise), r5 already back, one entry not in the graph."""
    docs = []
    for eid in ("r1", "r2", "r3", "r4"):
        e = UNDO[f"h-{eid}"]
        docs.append({"eid": eid, "name": e["new_name"], "file_name": e["file_name"], "saved": e["old_name"],
                     "hash": f"h-{eid}", "document_type": "interpretation"})
    docs[3]["name"] = "Nome scelto a mano"
    e = UNDO["h-r5"]
    docs.append({"eid": "r5", "name": e["old_name"], "file_name": e["file_name"], "saved": None, "hash": "h-r5"})
    docs.append({"eid": "x", "name": UNDO["h-r1"]["new_name"], "file_name": "altro.pdf", "saved": "Codice Alfa",
                 "hash": "h-r1"})                       # the same hash, another file: not the entry's Document
    return docs


def _undo_file(tmp_path, data=None):
    path = tmp_path / "undo.json"
    path.write_text(json.dumps({**UNDO, "h-gone": {"file_name": "snciv@s10@a2020@n00001@tS.pdf",
                                                           "old_name": "Codice Alfa", "new_name": "Cass. civ., n. 1/2020"}}
                                        if data is None else data), encoding="utf-8")
    return path


def test_restore_dry_run_counts_and_writes_nothing(script, tmp_path, capsys):
    graph = FakeRulings(_renamed_graph())
    assert script.main(["--restore", str(_undo_file(tmp_path))], graph=graph, where="db") == 0
    out = capsys.readouterr().out
    assert graph.restored == [] and graph.calls == []
    assert ("entries: 6; would restore: 3; already the old name: 1; named otherwise since: 1; not in the graph: 1"
            in out)
    assert "   snpen@s10@a2025@n03342@tS.pdf -> «Cass. pen., Sez. 1, n. 3342/2025» -> «Codice Alfa»" in out
    assert "   snciv@s61@a2020@n00099@tO.pdf -> «Nome scelto a mano» -> (left alone: not the name --write set)" in out


def test_restore_write_puts_back_only_the_names_write_set(script, tmp_path, capsys):
    graph = FakeRulings(_renamed_graph())
    assert script.main(["--restore", str(_undo_file(tmp_path)), "--write"], graph=graph, where="db") == 0
    assert graph.restored == [[
        {"eid": "r2", "new": "Cass. civ., Sez. 3, n. 1234/2024", "old": "Codice Alfa"},
        {"eid": "r1", "new": "Cass. pen., Sez. 1, n. 3342/2025", "old": "Codice Alfa"},
        {"eid": "r3", "new": "Cass. civ., Sez. Un., n. 7/2021", "old": "Legge Beta 2026"}]]
    assert "restored: 3; left alone (name changed since read): 0" in capsys.readouterr().out
    assert "d.name = row.new AND d.name_misread_7dec = row.old" in script.RESTORE
    assert "SET d.name = row.old REMOVE d.name_misread_7dec" in script.RESTORE


@pytest.mark.parametrize("content", ["{not json", "[]", '{"h": {"file_name": "f", "old_name": "a"}}',
                                     '{"h": {"file_name": "f", "old_name": "", "new_name": "b"}}'])
def test_an_undo_file_unreadable_or_malformed_stops_the_restore_before_the_graph(script, monkeypatch, tmp_path, content):
    path = tmp_path / "undo.json"
    path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(script, "connect", lambda: pytest.fail("connected"))
    with pytest.raises(SystemExit) as stop:
        script.main(["--restore", str(path), "--write"])
    assert str(path) in str(stop.value)


def test_restore_takes_no_sections_nor_undo(script, tmp_path, capsys):
    for extra in (["--sections", str(_table_file(tmp_path))], ["--undo", str(tmp_path / "u.json")]):
        with pytest.raises(SystemExit):
            script.main(["--restore", str(_undo_file(tmp_path))] + extra, graph=FakeRulings([]), where="db")
        assert "--restore takes neither" in capsys.readouterr().err

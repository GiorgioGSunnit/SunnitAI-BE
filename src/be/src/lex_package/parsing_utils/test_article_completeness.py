"""9 Dec 2026 (A1): every law must come out with one section per article heading of its text.

The law PDFs are not in the repository. Name their folder(s) in LAW_PDFS_DIR (separated by «:»): each PDF is one test,
run through scripts/check_article_completeness.py in its own process (the script stubs every model call), and fails
on any heading with no section of its own, on a PDF with no heading at all, and on any error.

    LAW_PDFS_DIR="$HOME/Desktop/OneDrive_1_26-06-2026:$HOME/Desktop/missing_uploads" venv/bin/python -m pytest \
        src/be/src/lex_package/parsing_utils/test_article_completeness.py

Without LAW_PDFS_DIR the test fails: the suite never passes on laws it did not read. LAW_PDFS_DIR=none says so on the
command line (the synthetic tests in test_inserted_headings.py still run).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[5]
SCRIPT = ROOT / "scripts" / "check_article_completeness.py"
ENV = "LAW_PDFS_DIR"


def _pdfs() -> list:
    value = os.environ.get(ENV, "").strip()
    if not value:
        return [pytest.param(None, id="LAW_PDFS_DIR-unset")]
    if value.lower() == "none":
        return []
    out = []
    for folder in value.split(":"):
        out += sorted(Path(folder).expanduser().glob("*.pdf"))
    return out or [pytest.param(None, id="LAW_PDFS_DIR-empty")]


def test_the_script_is_there():
    assert SCRIPT.is_file(), SCRIPT


@pytest.mark.parametrize("pdf", _pdfs(), ids=lambda p: p.name if isinstance(p, Path) else str(p))
def test_every_article_heading_of_a_law_has_its_own_section(pdf, tmp_path):
    if pdf is None:
        pytest.fail(f"{ENV} names no folder with law PDFs: set it to the folder(s), or to «none» to say they are not "
                    "read in this run")
    out = tmp_path / "result.json"
    run = subprocess.run([sys.executable, str(SCRIPT), str(pdf), "--json", str(out)], capture_output=True, text=True,
                         cwd=str(ROOT), timeout=3600)
    assert out.is_file(), run.stderr[-2000:]
    (row,) = json.loads(out.read_text(encoding="utf-8"))
    assert not row.get("error"), row["error"]
    assert row["headings"] > 0
    assert row["missing"] == [], f"{row['pdf']}: {len(row['missing'])} headings with no section: {row['missing'][:40]}"


def _files(root: Path) -> set:
    return {p.relative_to(root) for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts}


def test_the_check_writes_nothing_in_the_checkout_nor_where_it_runs(tmp_path):
    # 10 Dec 2026: out_parser/document_profile.json and the parsers' logs went into the checkout (on be2 the
    # root-owned /opt/sunnitai-be, shared with the running ingest). Now they go to a temporary copy, deleted after.
    import shutil
    import fitz
    src = tmp_path / "checkout"
    shutil.copytree(ROOT / "src" / "be" / "src" / "lex_package", src / "lex_package",
                    ignore=shutil.ignore_patterns("__pycache__", "out_*"))
    before = _files(src)
    pdf = tmp_path / "pdfs" / "legge_sintetica.pdf"
    pdf.parent.mkdir()
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Art. 1\nOggetto\n1. La presente legge disciplina la prova.\nArt. 2\nDefinizioni\n"
                               "1. Ai fini della presente legge si intende per prova la prova.", fontsize=10)
    doc.save(str(pdf))
    here = tmp_path / "cwd"
    here.mkdir()
    out = tmp_path / "result.json"
    work = tmp_path / "work"
    run = subprocess.run([sys.executable, str(SCRIPT), str(pdf), "--src", str(src), "--json", str(out),
                          "--work-dir", str(work)], capture_output=True, text=True, cwd=str(here), timeout=600)
    assert out.is_file(), run.stderr[-2000:]
    (row,) = json.loads(out.read_text(encoding="utf-8"))
    assert not row.get("error") and row["headings"] == 2 and row["missing"] == [], row
    assert _files(src) == before                    # nothing written next to the code
    assert list(here.iterdir()) == []               # nor where it was started
    assert not work.exists()                        # the working copy is deleted

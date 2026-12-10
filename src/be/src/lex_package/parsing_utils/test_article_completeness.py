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

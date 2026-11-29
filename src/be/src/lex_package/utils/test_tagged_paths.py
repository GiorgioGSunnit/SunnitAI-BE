"""The [PENALE] / [CIVILE] / [SPECIAL] / [CCNL] ingestion paths are byte for byte main's
(the watcher and the batch daemon ingest rulings continuously): scripts/check_tagged_paths.py
runs batch_ingest.ingest_one on the synthetic fixtures of scripts/fixtures/tagged_paths, every
model and database call stubbed, and its output must equal main's, recorded in
scripts/fixtures/tagged_paths/main.json (main 9e937d7, 29 Nov 2026). The parse depends on
PyMuPDF: with another version the comparison is not meaningful and the test says so."""
import json
import subprocess
import sys
from pathlib import Path

import fitz
import pytest

ROOT = Path(__file__).resolve().parents[5]
SCRIPT = ROOT / "scripts" / "check_tagged_paths.py"
MAIN = ROOT / "scripts" / "fixtures" / "tagged_paths" / "main.json"


def test_the_tagged_paths_are_byte_for_byte_mains(tmp_path):
    main = MAIN.read_text(encoding="utf-8")
    if json.loads(main)["pymupdf"] != fitz.VersionBind:
        pytest.skip(f"main.json was recorded with PyMuPDF {json.loads(main)['pymupdf']}, this is {fitz.VersionBind}")
    out = tmp_path / "branch.json"
    run = subprocess.run([sys.executable, str(SCRIPT), "--root", str(ROOT), "--json", str(out)],
                         capture_output=True, text=True, timeout=600)
    assert run.returncode == 0, run.stderr[-2000:]
    branch = out.read_text(encoding="utf-8")
    cases = {c["case"]: c for c in json.loads(branch)["cases"]}
    for case in json.loads(main)["cases"]:
        assert cases[case["case"]] == case, case["case"]
    assert branch == main

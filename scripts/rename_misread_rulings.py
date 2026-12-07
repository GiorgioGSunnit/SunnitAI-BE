#!/usr/bin/env python3
"""
Rulings stored under a statute-like name: the Documents loaded from a ruling's file (batch_ingest.RULING_FILE,
Italgiure's name: snpen@s10@a2025@n03342@tS, «@» or «_») whose name holds neither «Cass.» nor «n.» get the
name their file spells: «Cass. pen. Sez. 1, sent. n. 3342/2025».

DRY RUN BY DEFAULT: only MATCH / RETURN. --write renames.

Usage (on be2, BE virtualenv; the .env is read from the folder above scripts/, as batch_ingest reads it):
    venv/bin/python scripts/rename_misread_rulings.py
    venv/bin/python scripts/rename_misread_rulings.py --write

The name built from the file:  sn<civ|pen>  s<section>  a<year>  n<number>  t<type>
    civ / pen   «Cass. civ.» / «Cass. pen.»
    section     SECTIONS below (printed by every run, for Antonelo to confirm); a code not in it gets no name
                and is counted apart
    number      without its leading zeros (n03342 -> 3342)
    type        TYPES below: S sentenza, O ordinanza, D decreto
«Statute-like»: the name holds neither «Cass.» nor «n.» as a word (case ignored; «pen.» or «Cod. pen.» is not
«n.»). Printed: every file -> current name -> proposed name, the counts by current name, the section codes
not in the table, the document_type of the misread.

--write sets name to the proposed name and keeps the old one in name_misread_7dec, 500 Documents a
transaction; a Document whose name changed since it was read, or that already has name_misread_7dec, is
left alone and counted.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delete_old_editions as common  # noqa: E402  (the .env, the connection, batch_ingest imported)

SECTIONS = {f"{d}0": f"Sez. {d}" for d in "1234567"} | {"L0": "Sez. Lavoro", "U0": "Sez. Unite"}
TYPES = {"S": "sent.", "O": "ord.", "D": "decr."}
SAVED = "name_misread_7dec"
BATCH = 500

_PARTS = re.compile(r"sn(civ|pen)[@_]s(..)[@_]a(\d{4})[@_]n(\d+)[@_]t([SOD])")
_RULING_NAME = re.compile(r"cass\.|(?<!\w)n\.", re.IGNORECASE)

RULINGS = """
    MATCH (d:Document) WHERE d.file_name IS NOT NULL
    RETURN elementId(d) AS eid, d.name AS name, d.file_name AS file_name, d.document_type AS document_type,
           d.name_misread_7dec AS saved
    UNION ALL
    MATCH (d:LEGAL_DOC) WHERE d.file_name IS NOT NULL AND NOT d:Document
    RETURN elementId(d) AS eid, d.name AS name, d.file_name AS file_name, d.document_type AS document_type,
           d.name_misread_7dec AS saved
"""
RENAME = f"""
    UNWIND $rows AS row
    MATCH (d) WHERE elementId(d) = row.eid AND d.name = row.old AND d.{SAVED} IS NULL
    SET d.{SAVED} = d.name, d.name = row.new
    RETURN count(d) AS renamed
"""


def ruling_file(file_name: Optional[str]) -> bool:
    """batch_ingest's own test: the pattern the dedup spares is the pattern renamed here."""
    ingest = common._ingest_module()
    if not hasattr(ingest, "is_ruling_file"):
        raise SystemExit("batch_ingest.py beside this script has no is_ruling_file: copy the rule-b batch_ingest.py first")
    return ingest.is_ruling_file(file_name)


def named_as_ruling(name: Optional[str]) -> bool:
    return bool(_RULING_NAME.search(name or ""))


def proposed(file_name: str) -> tuple[Optional[str], str]:
    """(the name the file spells, its section code); None when the code is not in SECTIONS."""
    m = _PARTS.search(file_name)
    court, code, year, number, kind = m.groups()
    section = SECTIONS.get(code)
    if section is None:
        return None, code
    return f"Cass. {court}. {section}, {TYPES[kind]} n. {int(number)}/{year}", code


class Neo4jRulings:
    def __init__(self, driver, database: str):
        self.driver, self.database = driver, database

    def documents(self) -> list[dict]:
        with self.driver.session(database=self.database) as session:
            return [dict(r) for r in session.run(RULINGS)]

    def rename(self, rows: list[dict]) -> int:
        def work(tx):
            return tx.run(RENAME, rows=rows).single()["renamed"]

        with self.driver.session(database=self.database) as session:
            return session.execute_write(work)

    def close(self) -> None:
        self.driver.close()


def connect() -> tuple[Neo4jRulings, str]:
    graph, where = common.connect()
    return Neo4jRulings(graph.driver, graph.database), where


def run(args, graph, where: str) -> int:
    log = common.log
    log(f"graph: {where} -- {'WRITE' if args.write else 'DRY RUN (nothing is written)'}")
    log("section codes: " + ", ".join(f"s{code} = {name}" for code, name in SECTIONS.items())
        + "; types: " + ", ".join(f"t{k} = {v}" for k, v in TYPES.items()) + " -- any other code: no name proposed")

    rulings = [d for d in graph.documents() if ruling_file(d.get("file_name"))]
    misread = sorted((d for d in rulings if not named_as_ruling(d.get("name"))),
                     key=lambda d: (d.get("name") or "", d["file_name"]))
    log(f"Documents loaded from a ruling's file: {len(rulings)}; named as a ruling («Cass.» or «n.»): "
        f"{len(rulings) - len(misread)}; statute-like name: {len(misread)}")

    rows, unknown = [], Counter()
    log("")
    for d in misread:
        new, code = proposed(d["file_name"])
        if new is None:
            unknown[code] += 1
            log(f"   {d['file_name']} -> «{d.get('name')}» -> (no name: section code s{code} not in the table)")
            continue
        log(f"   {d['file_name']} -> «{d.get('name')}» -> «{new}»")
        rows.append({"eid": d["eid"], "old": d.get("name"), "new": new})

    log("")
    log(f"by current name ({len(misread)} Documents):")
    for name, n in sorted(Counter(d.get("name") for d in misread).items(), key=lambda kv: (-kv[1], kv[0] or "")):
        log(f"   {n:5d}  «{name}»")
    if unknown:
        log("section codes not in the table (not renamed): "
            + ", ".join(f"s{code} {n}" for code, n in sorted(unknown.items())))
    types = Counter(d.get("document_type") or "(none)" for d in misread)
    log("document_type of these: " + ", ".join(f"{t} {n}" for t, n in sorted(types.items())))
    shared = {name: n for name, n in Counter(r["new"] for r in rows).items() if n > 1}
    if shared:
        log(f"proposed names given to more than one Document: {len(shared)} ("
            + ", ".join(f"«{name}» {n}" for name, n in sorted(shared.items())[:10])
            + (" ..." if len(shared) > 10 else "") + ")")
    saved = sum(1 for d in misread if d.get("saved") is not None)
    if saved:
        log(f"already holding {SAVED}: {saved} (left alone by --write)")
    log(f"{'renaming' if args.write else 'would rename'}: {len(rows)}")

    if not args.write:
        return 0
    renamed = 0
    for i in range(0, len(rows), BATCH):
        renamed += graph.rename(rows[i:i + BATCH])
    log(f"renamed: {renamed}; left alone (name changed since read, or {SAVED} already set): {len(rows) - renamed}")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Rulings under a statute-like name: rename from the file (dry run by default).")
    p.add_argument("--write", action="store_true", help=f"set the names, the old ones kept in {SAVED}")
    return p


def main(argv: Optional[list[str]] = None, graph=None, where: str = "") -> int:
    args = parser().parse_args(argv)
    own = graph is None
    if own:
        graph, where = connect()
    try:
        return run(args, graph, where)
    finally:
        if own:
            graph.close()


if __name__ == "__main__":
    sys.exit(main())

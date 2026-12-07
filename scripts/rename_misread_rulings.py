#!/usr/bin/env python3
"""
Rulings stored under a statute-like name: the Documents loaded from a ruling's file (batch_ingest.RULING_FILE,
Italgiure's name: snpen@s60@a2024@n04252@tS, «@» or «_») whose name holds neither «Cass.» nor «n.» get the
name V2 prints for them (src/rag/rulings.py render_estremi, its date left out as V2 prints it):
«Cass. pen., Sez. 6, n. 4252/2024».

DRY RUN BY DEFAULT: only MATCH / RETURN. --write renames.

Usage (on be2, BE virtualenv; the .env is read from the folder above scripts/, as batch_ingest reads it):
    venv/bin/python scripts/rename_misread_rulings.py --sections <V2>/data/ruling_sections.json
    venv/bin/python scripts/rename_misread_rulings.py --sections <V2>/data/ruling_sections.json --write --undo UNDO.json
    venv/bin/python scripts/rename_misread_rulings.py --restore UNDO.json            # dry run: what it would put back
    venv/bin/python scripts/rename_misread_rulings.py --restore UNDO.json --write    # the old names back

The section table is V2's data/ruling_sections.json, read from the path given -- the one table V2 prints its
chambers from; this script holds none. Every run prints the file's sha256, its «confirmed» flag and its codes,
for Antonelo to confirm (compare the sha256 with `sha256sum data/ruling_sections.json` in the V2 tree).

The name, as V2 builds it (rulings.parse_estremi, chamber, render_estremi, undated):
    snpen / snciv     «Cass. pen.» / «Cass. civ.»
    s<C><S>           the chamber: the table's name for C, «-S» after it when S is not 0 (s61 -> «Sez. 6-1»);
                      no chamber when C is not in the table (the name is court, number and year), counted apart
    a<year> n<number> «n. 4252/2024» (the number without its leading zeros)
    t<act>            not in the name: render_estremi prints none
«Statute-like»: the name holds neither «Cass.» nor «n.» as a word (case ignored; «pen.» or «Cod. pen.» is not
«n.»). Printed: every file -> current name -> proposed name, the counts by current name, the section codes
not in the table, the document_type of the misread.

--write sets name to the proposed name and keeps the old one in name_misread_7dec, 500 Documents a
transaction; a Document whose name changed since it was read, or that already has name_misread_7dec, is
left alone and counted. A Document renamed is not renamed again by a later run (its name holds «Cass.»): run
--write once the table is confirmed.

--undo PATH (required with --write): before any write, the JSON file {hash: {file_name, old_name, new_name}} of every
Document to be renamed -- written whole, never over an existing file; the run stops before the graph if it cannot be
written. A Document with no hash, or whose hash another Document to be renamed shares, is not renamed (no key to
undo it by), and counted; one already holding name_misread_7dec is not in the file (--write leaves it alone).

--restore PATH: the old names back from an --undo file -- dry run by default, --write restores. Each entry is found by
its hash and file_name; only a Document still named the new name and holding the old one in name_misread_7dec (what
--write set) gets the old name back, name_misread_7dec removed. Counted apart: already the old name, named otherwise
since, not in the graph. --sections is not read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delete_old_editions as common  # noqa: E402  (the .env, the connection, batch_ingest imported)

SAVED = "name_misread_7dec"
BATCH = 500

# V2's src/rag/rulings.py _ITALGIURE_RE, as it reads the estremi from a file name
_ITALGIURE_RE = re.compile(r"(snpen|snciv)[@_ ]s(\w)(\w)[@_ ]a((?:19|20)\d{2})[@_ ]n0*(\d+)[@_ ]t([a-z])", re.I)
_RULING_NAME = re.compile(r"cass\.|(?<!\w)n\.", re.IGNORECASE)

RULINGS = """
    MATCH (d:Document) WHERE d.file_name IS NOT NULL
    RETURN elementId(d) AS eid, d.name AS name, d.file_name AS file_name, d.document_type AS document_type,
           d.name_misread_7dec AS saved, d.hash AS hash
    UNION ALL
    MATCH (d:LEGAL_DOC) WHERE d.file_name IS NOT NULL AND NOT d:Document
    RETURN elementId(d) AS eid, d.name AS name, d.file_name AS file_name, d.document_type AS document_type,
           d.name_misread_7dec AS saved, d.hash AS hash
"""
RENAME = f"""
    UNWIND $rows AS row
    MATCH (d) WHERE elementId(d) = row.eid AND d.name = row.old AND d.{SAVED} IS NULL
    SET d.{SAVED} = d.name, d.name = row.new
    RETURN count(d) AS renamed
"""
RESTORE = f"""
    UNWIND $rows AS row
    MATCH (d) WHERE elementId(d) = row.eid AND d.name = row.new AND d.{SAVED} = row.old
    SET d.name = row.old REMOVE d.{SAVED}
    RETURN count(d) AS restored
"""
UNDO_KEYS = ("file_name", "old_name", "new_name")


def ruling_file(file_name: Optional[str]) -> bool:
    """batch_ingest's own test: the pattern the dedup spares is the pattern renamed here."""
    ingest = common._ingest_module()
    if not hasattr(ingest, "is_ruling_file"):
        raise SystemExit("batch_ingest.py beside this script has no is_ruling_file: copy the rule-b batch_ingest.py first")
    return ingest.is_ruling_file(file_name)


def named_as_ruling(name: Optional[str]) -> bool:
    return bool(_RULING_NAME.search(name or ""))


class Table:
    """V2's data/ruling_sections.json: its «codes» (section code -> chamber), «confirmed», the file's sha256."""

    def __init__(self, path: Path):
        try:
            raw = Path(path).read_bytes()
            data = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError) as exc:
            raise SystemExit(f"--sections {path}: unreadable ({exc.__class__.__name__})")
        codes = data.get("codes") if isinstance(data, dict) else None
        if not isinstance(codes, dict) or not codes:
            raise SystemExit(f"--sections {path}: no «codes» map -- not V2's data/ruling_sections.json")
        self.path, self.codes = str(path), {str(k): str(v) for k, v in codes.items()}
        self.confirmed, self.sha256 = data.get("confirmed"), hashlib.sha256(raw).hexdigest()


def parse_estremi(file_name: Optional[str]) -> Optional[dict]:
    """V2's rulings.parse_estremi: {archive, section «60», year, number (int)}; None when the name holds none."""
    m = _ITALGIURE_RE.search(str(file_name or ""))
    if not m:
        return None
    archive, sec, sub, year, number, _act = m.groups()
    return {"archive": "penale" if archive.lower() == "snpen" else "civile", "section": (sec + sub).upper(),
            "year": year, "number": int(number)}


def chamber(p: dict, table: Table) -> str:
    """V2's rulings.chamber: «Sez. Un.», «Sez. 3», «Sez. 6-1»; "" for a code the table does not map."""
    code, sub = p["section"][:1], p["section"][1:]
    name = table.codes.get(code)
    if not name:
        return ""
    return f"{name}-{sub}" if sub and sub != "0" else name


def proposed(file_name: str, table: Table) -> tuple[Optional[str], Optional[str]]:
    """(the name V2 prints for the file -- render_estremi without its date --, its section code); (None, None)
    when the file name reads no estremi for V2."""
    p = parse_estremi(file_name)
    if p is None:
        return None, None
    court = "Cass. pen." if p["archive"] == "penale" else "Cass. civ."
    room = chamber(p, table)
    return f"{court}, " + (f"{room}, " if room else "") + f"n. {p['number']}/{p['year']}", p["section"]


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

    def restore(self, rows: list[dict]) -> int:
        def work(tx):
            return tx.run(RESTORE, rows=rows).single()["restored"]

        with self.driver.session(database=self.database) as session:
            return session.execute_write(work)

    def close(self) -> None:
        self.driver.close()


def connect() -> tuple[Neo4jRulings, str]:
    graph, where = common.connect()
    return Neo4jRulings(graph.driver, graph.database), where


def undo_target(path: Path) -> Path:
    """--undo's path, checked before the graph: never an existing file, its folder there."""
    path = Path(path)
    if path.exists():
        raise SystemExit(f"--undo {path}: exists -- never overwritten (an earlier run's undo file?); give a new path")
    if not path.parent.is_dir():
        raise SystemExit(f"--undo {path}: no folder {path.parent}")
    return path


def write_undo(path: Path, undo: dict) -> str:
    """The undo file, written whole (a .tmp beside it, then renamed) and read back; its sha256."""
    path = undo_target(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(undo, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
    if json.loads(path.read_text(encoding="utf-8")) != undo:
        raise SystemExit(f"--undo {path}: read back differs -- nothing renamed")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_undo(path: Path) -> dict:
    """An --undo file: {hash: {file_name, old_name, new_name}}, every value a string; SystemExit otherwise."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"--restore {path}: unreadable ({exc.__class__.__name__})")
    if not isinstance(data, dict):
        raise SystemExit(f"--restore {path}: not an --undo file (no {{hash: entry}} map)")
    for h, e in data.items():
        if not (isinstance(e, dict) and all(isinstance(e.get(k), str) and e.get(k) for k in UNDO_KEYS)):
            raise SystemExit(f"--restore {path}: entry {h!r} is not {{{', '.join(UNDO_KEYS)}}}")
    return data


def restore(args, graph, where: str, undo: dict) -> int:
    log = common.log
    log(f"graph: {where} -- {'WRITE' if args.write else 'DRY RUN (nothing is written)'}")
    log(f"undo file: {args.restore} ({len(undo)} entries; sha256 "
        f"{hashlib.sha256(Path(args.restore).read_bytes()).hexdigest()})")
    by_hash: dict[str, list[dict]] = {}
    for d in graph.documents():
        if d.get("hash"):
            by_hash.setdefault(d["hash"], []).append(d)
    rows, states = [], Counter()
    log("")
    for h, e in sorted(undo.items(), key=lambda kv: (kv[1]["old_name"], kv[1]["file_name"])):
        found = [d for d in by_hash.get(h, []) if d.get("file_name") == e["file_name"]]
        mine = [d for d in found if d.get("name") == e["new_name"] and d.get("saved") == e["old_name"]]
        if mine:
            states["restore"] += len(mine)
            rows += [{"eid": d["eid"], "new": e["new_name"], "old": e["old_name"]} for d in mine]
            log(f"   {e['file_name']} -> «{e['new_name']}» -> «{e['old_name']}»")
        elif not found:
            states["missing"] += 1
            log(f"   {e['file_name']} -> (no Document of this hash and file in the graph)")
        elif all(d.get("name") == e["old_name"] for d in found):
            states["already"] += 1
        else:
            states["other"] += 1
            log(f"   {e['file_name']} -> «{found[0].get('name')}» -> (left alone: not the name --write set)")
    log("")
    log(f"entries: {len(undo)}; {'restoring' if args.write else 'would restore'}: {states['restore']}; already the old "
        f"name: {states['already']}; named otherwise since: {states['other']}; not in the graph: {states['missing']}")
    if not args.write:
        return 0
    restored = 0
    for i in range(0, len(rows), BATCH):
        restored += graph.restore(rows[i:i + BATCH])
    log(f"restored: {restored}; left alone (name changed since read): {len(rows) - restored}")
    return 0


def run(args, graph, where: str, table: Table) -> int:
    log = common.log
    log(f"graph: {where} -- {'WRITE' if args.write else 'DRY RUN (nothing is written)'}")
    log(f"section table: {table.path} (sha256 {table.sha256}; confirmed: {table.confirmed})")
    example = f" (s61 = {table.codes['6']}-1)" if "6" in table.codes else ""
    log("section codes: " + ", ".join(f"s{code}0 = {name}" for code, name in table.codes.items())
        + f"; s<C><n> with n not 0 = C's name-n{example}; a code not in the table: no chamber in the name; "
        "the act (t<…>) is not in the name")

    rulings = [d for d in graph.documents() if ruling_file(d.get("file_name"))]
    misread = sorted((d for d in rulings if not named_as_ruling(d.get("name"))),
                     key=lambda d: (d.get("name") or "", d["file_name"]))
    log(f"Documents loaded from a ruling's file: {len(rulings)}; named as a ruling («Cass.» or «n.»): "
        f"{len(rulings) - len(misread)}; statute-like name: {len(misread)}")

    rows, undo, unknown, unread, unkeyed = [], {}, Counter(), 0, Counter()
    hashes = Counter(d.get("hash") for d in misread if d.get("hash") and d.get("saved") is None)
    log("")
    for d in misread:
        new, code = proposed(d["file_name"], table)
        if new is None:
            unread += 1
            log(f"   {d['file_name']} -> «{d.get('name')}» -> (no name: V2 reads no estremi from this file name)")
            continue
        if not d.get("hash") or hashes[d["hash"]] > 1:
            why = "no hash" if not d.get("hash") else "hash shared"
            unkeyed[why] += 1
            log(f"   {d['file_name']} -> «{d.get('name')}» -> (not renamed: {why}, no key to undo it by)")
            continue
        if code[:1] not in table.codes:
            unknown[code] += 1
        log(f"   {d['file_name']} -> «{d.get('name')}» -> «{new}»")
        if d.get("saved") is None:          # one holding name_misread_7dec: RENAME leaves it alone, never in the file
            rows.append({"eid": d["eid"], "old": d.get("name"), "new": new})
            undo[d["hash"]] = {"file_name": d["file_name"], "old_name": d.get("name"), "new_name": new}

    log("")
    log(f"by current name ({len(misread)} Documents):")
    for name, n in sorted(Counter(d.get("name") for d in misread).items(), key=lambda kv: (-kv[1], kv[0] or "")):
        log(f"   {n:5d}  «{name}»")
    if unknown:
        log("section codes not in the table (named without a chamber): "
            + ", ".join(f"s{code} {n}" for code, n in sorted(unknown.items())))
    if unread:
        log(f"file names V2 reads no estremi from (not renamed): {unread}")
    if unkeyed:
        log("not renamed, no key for the undo file: " + ", ".join(f"{why} {n}" for why, n in sorted(unkeyed.items())))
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
        if args.undo:
            log(f"--undo {args.undo}: not written (dry run) -- it is written with --write, before the first rename")
        return 0
    digest = write_undo(args.undo, undo)      # before any write: no undo file, no rename
    log(f"undo file: {args.undo} ({len(undo)} entries; sha256 {digest}) -- the old names back: --restore {args.undo}")
    renamed = 0
    for i in range(0, len(rows), BATCH):
        renamed += graph.rename(rows[i:i + BATCH])
    log(f"renamed: {renamed}; left alone (name changed since read, or {SAVED} already set): {len(rows) - renamed}")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Rulings under a statute-like name: rename from the file (dry run by default).")
    p.add_argument("--sections", type=Path,
                   help="V2's data/ruling_sections.json (the section table V2 prints its chambers from); required to rename")
    p.add_argument("--write", action="store_true", help=f"set the names, the old ones kept in {SAVED} (with --restore: "
                                                        "put the old names back)")
    p.add_argument("--undo", type=Path, help="with --write: the undo file written before any write (a new path)")
    p.add_argument("--restore", type=Path, help="an --undo file: the old names back from it (dry run without --write)")
    return p


def main(argv: Optional[list[str]] = None, graph=None, where: str = "") -> int:
    p = parser()
    args = p.parse_args(argv)
    undo, table = None, None              # every check before the graph: a wrong path stops the run before any connection
    if args.restore:
        if args.sections or args.undo:
            p.error("--restore takes neither --sections nor --undo")
        undo = read_undo(args.restore)
    else:
        if not args.sections:
            p.error("--sections is required (V2's data/ruling_sections.json)")
        if args.write and not args.undo:
            p.error("--write needs --undo PATH: the undo file is written before any rename")
        if args.write:
            undo_target(args.undo)
        table = Table(args.sections)
    own = graph is None
    if own:
        graph, where = connect()
    try:
        return restore(args, graph, where, undo) if args.restore else run(args, graph, where, table)
    finally:
        if own:
            graph.close()


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Read a RootsMagic 8-12 database (.rmtree, SQLite) into the same tree dict parse_gedcom produces.

    python3 scripts/parse_rmtree.py --input family.rmtree --max-generations 5 --output data/parsed_tree.json

Only the Python standard library (sqlite3). The file is opened read-only
(`file:...?mode=ro`, `PRAGMA query_only`, untrusted schema off) and only plain tables are
read, so a hostile upload can't run triggers, write, or reach the filesystem.

RootsMagic tables used:
  PersonTable (PersonID, Sex, Living)        NameTable (primary Given/Surname/Suffix)
  EventTable + FactTypeTable + PlaceTable    (birth/death/burial/cremation, dates, places)
  FamilyTable + ChildTable                   (parents; birth relationships preferred)
  FamilySearchTable                          (FamilySearch IDs -> "Fix on FamilySearch" links)
People get GEDCOM-style ids "@I<PersonID>@", the same ones RootsMagic's own GEDCOM export uses.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import parse_gedcom  # noqa: E402

SQLITE_MAGIC = b"SQLite format 3\x00"
REQUIRED_TABLES = {"PersonTable", "NameTable", "EventTable", "FamilyTable", "ChildTable", "PlaceTable"}
MAX_RMTREE_BYTES = 64 * 1024 * 1024  # CLI cap; the web server applies its own upload limit
MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
# RootsMagic date modifiers (2nd character) -> GEDCOM keywords
DATE_MODIFIERS = {"B": "BEF", "A": "AFT", "F": "FROM", "T": "TO", "Y": "BY", "U": "UNTIL", "S": "SINCE",
                  "R": "BET", "O": "OR", "E": "FROM"}
RANGE_MODIFIERS = {"R": "AND", "S": "TO", "O": "OR", "E": "TO"}  # second date's joining word
QUALIFIERS = {"?": "ABT", "A": "ABT", "C": "ABT", "E": "EST", "L": "CAL", "S": "ABT", "1": "ABT", "2": "ABT",
              "3": "ABT", "4": "ABT", "5": "ABT", "6": "ABT"}
BIRTH_TAGS = {"BIRT"}
DEATH_TAGS = {"DEAT"}
BURIAL_TAGS = {"BURI", "CREM"}
DEATH_EVIDENCE_TAGS = {"DEAT", "BURI", "CREM"}


class RmtreeError(ValueError):
    """Friendly, user-facing error for unusable .rmtree files."""


def is_sqlite(raw: bytes) -> bool:
    return raw[:16] == SQLITE_MAGIC


def _rmnocase(a: str | None, b: str | None) -> int:
    x, y = (a or "").casefold(), (b or "").casefold()
    return (x > y) - (x < y)


def connect_readonly(path: Path) -> sqlite3.Connection:
    """Open a RootsMagic database strictly read-only, registering RootsMagic's RMNOCASE collation."""
    with open(path, "rb") as fh:
        head = fh.read(16)
    if head != SQLITE_MAGIC:
        raise RmtreeError("That file isn't a RootsMagic database (.rmtree). Upload the .rmtree file RootsMagic "
                          "saved, or export a .ged file (File → Export Data → GEDCOM File).")
    uri = Path(path).resolve().as_uri() + "?mode=ro&immutable=1"
    try:
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    except sqlite3.Error as exc:
        raise RmtreeError("That .rmtree file couldn't be opened.") from exc
    conn.create_collation("RMNOCASE", _rmnocase)
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.execute("PRAGMA cell_size_check = ON")
        if hasattr(conn, "setlimit"):  # Python 3.11+: keep hostile files from building huge values
            conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 4 * 1024 * 1024)
        tables = {name for (name, kind) in conn.execute("SELECT name, type FROM sqlite_master") if kind == "table"}
    except sqlite3.DatabaseError as exc:
        conn.close()
        raise RmtreeError("That .rmtree file is damaged or isn't a RootsMagic database. Open it in RootsMagic, "
                          "or export a .ged file (File → Export Data → GEDCOM File).") from exc
    missing = REQUIRED_TABLES - tables
    if missing:
        conn.close()
        raise RmtreeError("That SQLite file doesn't look like a RootsMagic tree (missing "
                          + ", ".join(sorted(missing)) + "). Upload a RootsMagic .rmtree file or a .ged file.")
    conn.row_factory = sqlite3.Row
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info('{table}')")}


def parse_rm_date(value: str | None) -> tuple[str | None, int | None]:
    """RootsMagic sort-friendly date string -> (GEDCOM-style text, year).

    Format: [type][modifier][sign]YYYYMMDD[dbl][qualifier][sign]YYYYMMDD[dbl][qualifier]
    e.g. "D.+18450312..+00000000.." = 12 MAR 1845, "D.+18590000.A+00000000.." = ABT 1859,
    "DB+18800303..+00000000.." = BEF 3 MAR 1880, "DR+18361000..+18420000.." = BET OCT 1836 AND 1842,
    "TSome text" = a free-text date.
    """
    text = (value or "").strip()
    if not text or text == ".":
        return None, None
    if text[0] == "T":
        free = text[1:].strip() or None
        return free, parse_gedcom.extract_year(free)
    if text[0] != "D" or len(text) < 11:
        return None, parse_gedcom.extract_year(text)

    def one(chunk: str) -> tuple[str | None, int | None]:
        if len(chunk) < 9 or not chunk[1:9].isdigit():
            return None, None
        sign, year, month, day = chunk[0], int(chunk[1:5]), int(chunk[5:7]), int(chunk[7:9])
        if year == 0:
            return None, None
        if sign == "-":
            return f"{year} BC", None
        parts = []
        if 1 <= day <= 31 and 1 <= month <= 12:
            parts.append(str(day))
        if 1 <= month <= 12:
            parts.append(MONTHS[month - 1])
        parts.append(str(year))
        return " ".join(parts), year if 100 <= year <= 2100 else None

    modifier = text[1]
    d1, y1 = one(text[2:11])
    qual1 = QUALIFIERS.get(text[12], "") if len(text) > 12 else ""
    d2, y2 = one(text[13:22]) if len(text) >= 22 else (None, None)
    if d1 is None:
        return None, None
    if modifier in RANGE_MODIFIERS and d2:
        joined = f"{DATE_MODIFIERS[modifier]} {d1} {RANGE_MODIFIERS[modifier]} {d2}"
        year = (y1 + y2) // 2 if y1 and y2 else (y1 or y2)
        return joined, year
    prefix = DATE_MODIFIERS.get(modifier) or qual1
    return (f"{prefix} {d1}" if prefix else d1), y1


def _clean_place(name: str | None) -> str | None:
    if not name:
        return None
    text = " ".join(str(name).split()).strip(" ,")
    return text or None


def _scaled_coord(value: Any, limit: float) -> float | None:
    """RootsMagic stores PlaceTable Latitude/Longitude as degrees × 10,000,000."""
    try:
        v = int(value or 0)
    except (TypeError, ValueError):
        return None
    if v == 0:
        return None
    deg = v / 10_000_000
    return deg if -limit <= deg <= limit else None


def read_people(conn: sqlite3.Connection) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    """Return (people, families, info) in parse_gedcom.collect_people_and_families() shape."""
    pid = lambda n: f"@I{int(n)}@"  # noqa: E731
    person_cols = _columns(conn, "PersonTable")
    people: dict[str, dict[str, Any]] = {}
    living_col = "Living" if "Living" in person_cols else "0"
    sex_col = "Sex" if "Sex" in person_cols else "2"
    for row in conn.execute(f"SELECT PersonID, {sex_col} AS Sex, {living_col} AS Living FROM PersonTable"):
        sex = {0: "M", 1: "F"}.get(row["Sex"])
        people[pid(row["PersonID"])] = {
            "id": pid(row["PersonID"]), "fsftid": None, "name": "Unknown", "given": None, "surname": None,
            "sex": sex, "birth": None, "death": None, "burial": None, "fatherId": None, "motherId": None,
            "spouseIds": [], "childIds": [], "generation": None, "deathRecorded": False,
            # RootsMagic's Living box (set from FamilySearch on download) is trusted when ticked; unticked
            # just means "unknown", so the date-based heuristic still decides (privacy first).
            "livingFlag": True if row["Living"] == 1 else None,
        }

    # Names: the primary name (lowest NameID as a tie-break).
    for row in conn.execute("SELECT OwnerID, Given, Surname, Prefix, Suffix FROM NameTable "
                            "ORDER BY IsPrimary DESC, NameID"):
        p = people.get(pid(row["OwnerID"]))
        if not p or p["name"] != "Unknown":
            continue
        given = " ".join((row["Given"] or "").split()) or None
        surname = " ".join((row["Surname"] or "").split()) or None
        suffix = " ".join((row["Suffix"] or "").split()) or None
        p["given"], p["surname"] = given, surname
        p["name"] = " ".join(x for x in (given, surname, suffix) if x) or "Unknown"

    # FamilySearch IDs.
    tables = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    fs_count = 0
    if "FamilySearchTable" in tables:
        fs_cols = _columns(conn, "FamilySearchTable")
        where = " WHERE LinkType = 0" if "LinkType" in fs_cols else ""
        for row in conn.execute(f"SELECT rmID, fsID FROM FamilySearchTable{where} ORDER BY LinkID"):
            p = people.get(pid(row["rmID"])) if row["rmID"] else None
            fs = (row["fsID"] or "").strip().upper()
            if p and fs and not p["fsftid"]:
                p["fsftid"] = fs
                fs_count += 1

    # Places (+ any coordinates RootsMagic already holds).
    places: dict[int, str] = {}
    coords: dict[str, dict[str, float]] = {}
    for row in conn.execute("SELECT PlaceID, Name, Latitude, Longitude FROM PlaceTable"):
        name = _clean_place(row["Name"])
        if not name:
            continue
        places[row["PlaceID"]] = name
        lat, lon = _scaled_coord(row["Latitude"], 90), _scaled_coord(row["Longitude"], 180)
        if lat is not None and lon is not None:
            coords[name] = {"lat": lat, "lon": lon}

    # Fact types: map by GEDCOM tag so custom databases with renumbered facts still work.
    tags: dict[int, str] = {1: "BIRT", 2: "DEAT", 4: "BURI"}
    if "FactTypeTable" in tables:
        for row in conn.execute("SELECT FactTypeID, GedcomTag FROM FactTypeTable"):
            if row["GedcomTag"]:
                tags[row["FactTypeID"]] = str(row["GedcomTag"]).strip().upper()
    ev_cols = _columns(conn, "EventTable")
    primary = "IsPrimary DESC," if "IsPrimary" in ev_cols else ""
    used_places: set[str] = set()
    for row in conn.execute(f"SELECT OwnerID, EventType, PlaceID, Date FROM EventTable WHERE OwnerType = 0 "
                            f"ORDER BY {primary} EventID"):
        p = people.get(pid(row["OwnerID"]))
        tag = tags.get(row["EventType"])
        if not p or not tag:
            continue
        if tag in DEATH_EVIDENCE_TAGS:
            p["deathRecorded"] = True
        key = "birth" if tag in BIRTH_TAGS else "death" if tag in DEATH_TAGS else "burial" if tag in BURIAL_TAGS else None
        if not key:
            continue
        date, year = parse_rm_date(row["Date"])
        place = places.get(row["PlaceID"]) if row["PlaceID"] else None
        if not (date or place or year):
            continue
        current = p[key]
        if current is None:
            p[key] = {"date": date, "year": year, "place": place}
        else:  # a later (non-primary) event only fills gaps
            current["place"] = current["place"] or place
            if current["year"] is None and year is not None:
                current["date"], current["year"] = date, year
        if place:
            used_places.add(place)

    # Families: birth relationships (RelFather/RelMother = 0) win over adoptive/step ones.
    families: dict[str, dict[str, Any]] = {}
    for row in conn.execute("SELECT FamilyID, FatherID, MotherID FROM FamilyTable ORDER BY FamilyID"):
        families[f"@F{int(row['FamilyID'])}@"] = {
            "id": f"@F{int(row['FamilyID'])}@",
            "husb": pid(row["FatherID"]) if row["FatherID"] else None,
            "wife": pid(row["MotherID"]) if row["MotherID"] else None,
            "children": [],
        }
    child_cols = _columns(conn, "ChildTable")
    rel_order = "(RelFather != 0) + (RelMother != 0), " if {"RelFather", "RelMother"} <= child_cols else ""
    child_order = "ChildOrder, " if "ChildOrder" in child_cols else ""
    for row in conn.execute(f"SELECT ChildID, FamilyID FROM ChildTable ORDER BY {rel_order}{child_order}RecID"):
        fam = families.get(f"@F{int(row['FamilyID'])}@")
        if fam is not None and row["ChildID"]:
            fam["children"].append(pid(row["ChildID"]))
    for fam in families.values():
        husb = fam["husb"] if fam["husb"] in people else None
        wife = fam["wife"] if fam["wife"] in people else None
        if husb and wife:
            if wife not in people[husb]["spouseIds"]:
                people[husb]["spouseIds"].append(wife)
            if husb not in people[wife]["spouseIds"]:
                people[wife]["spouseIds"].append(husb)
        for child in fam["children"]:
            if child not in people:
                continue
            if husb:
                people[child]["fatherId"] = people[child]["fatherId"] or husb
                if child not in people[husb]["childIds"]:
                    people[husb]["childIds"].append(child)
            if wife:
                people[child]["motherId"] = people[child]["motherId"] or wife
                if child not in people[wife]["childIds"]:
                    people[wife]["childIds"].append(child)

    root_hint = None
    if "ConfigTable" in tables:
        try:
            for (blob,) in conn.execute("SELECT DataRec FROM ConfigTable WHERE RecType = 1 LIMIT 1"):
                raw = blob.decode("utf-8", "replace") if isinstance(blob, bytes) else str(blob or "")
                for tag in ("RootPerson", "StartPerson"):
                    start, end = raw.find(f"<{tag}>"), raw.find(f"</{tag}>")
                    if 0 <= start < end:
                        val = raw[start + len(tag) + 2:end].strip()
                        if val.isdigit() and int(val) > 0 and pid(val) in people:
                            root_hint = pid(val)
                            break
                if root_hint:
                    break
        except sqlite3.Error:
            pass
    info = {"familySearchIds": fs_count, "placeCoords": {k: v for k, v in coords.items() if k in used_places},
            "rootHint": root_hint}
    return people, families, info


def autodetect_rm_root(people: dict[str, dict[str, Any]], hint: str | None = None) -> str | None:
    """RootsMagic's root/start person if set; else person #1 (a FamilySearch download numbers the
    person you downloaded from - "Me" - as #1); else the GEDCOM heuristic."""
    if hint and hint in people:
        return hint
    if "@I1@" in people:
        return "@I1@"
    return parse_gedcom.autodetect_root(people)


def parse_rmtree(
    path: str | Path,
    root_id: str | None = None,
    max_generations: int | None = None,
    max_people: int | None = None,
    exclude_living_people: bool = True,
    include_root_birthplace: bool = True,
    source_name: str | None = None,
    keep_living_generations: int | None = None,
) -> dict[str, Any]:
    """Parse a .rmtree file into the parse_gedcom tree dict (meta, people, edges, candidates)."""
    people, families, info = read_rmtree_source(path)
    return tree_from_rmtree_source(people, families, info, source_name or Path(path).name, root_id=root_id,
                                   max_generations=max_generations, max_people=max_people,
                                   exclude_living_people=exclude_living_people,
                                   include_root_birthplace=include_root_birthplace,
                                   keep_living_generations=keep_living_generations)


def read_rmtree_source(path: str | Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    """Read every person/family out of a .rmtree file (the file can be deleted right after)."""
    path = Path(path)
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise RmtreeError(f"RootsMagic file not found: {path.name}") from exc
    if size > MAX_RMTREE_BYTES:
        raise RmtreeError(f"That .rmtree file is larger than {MAX_RMTREE_BYTES // (1024 * 1024)} MB.")
    conn = connect_readonly(path)
    try:
        people, families, info = read_people(conn)
    except sqlite3.DatabaseError as exc:
        raise RmtreeError("That .rmtree file is damaged or isn't a RootsMagic database. Open it in RootsMagic, "
                          "or export a .ged file (File → Export Data → GEDCOM File).") from exc
    finally:
        conn.close()
    if not people:
        raise RmtreeError("No people were found in that RootsMagic file.")
    return people, families, info


def tree_from_rmtree_source(
    people: dict[str, dict[str, Any]],
    families: dict[str, dict[str, Any]],
    info: dict[str, Any],
    source_name: str,
    root_id: str | None = None,
    max_generations: int | None = None,
    max_people: int | None = None,
    exclude_living_people: bool = True,
    include_root_birthplace: bool = True,
    keep_living_generations: int | None = None,
) -> dict[str, Any]:
    """Build the mapped tree from already-read .rmtree records (see read_rmtree_source)."""
    tree = parse_gedcom.tree_from_people(
        people, families, source_name, root_id, max_generations, max_people,
        exclude_living_people, include_root_birthplace,
        autodetect=lambda ppl: autodetect_rm_root(ppl, info["rootHint"]),
        keep_living_generations=keep_living_generations,
    )
    tree["meta"]["sourceFormat"] = "rmtree"
    tree["meta"]["familySearchIdCount"] = info["familySearchIds"]
    kept = {ev.get("place") for p in tree["people"] for ev in (p.get("birth"), p.get("death"), p.get("burial")) if ev}
    pc = {k: v for k, v in info["placeCoords"].items() if k in kept}
    if pc:
        tree["placeCoords"] = pc  # geocode_places seeds its lookup with these
    return tree


def parse_rmtree_bytes(raw: bytes, **kwargs: Any) -> dict[str, Any]:
    """Parse uploaded .rmtree bytes via a private 0600 temp file (deleted right after)."""
    if not is_sqlite(raw):
        raise RmtreeError("That file isn't a RootsMagic database (.rmtree).")
    fd, tmp = tempfile.mkstemp(prefix="lc-rmtree-", suffix=".rmtree")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.chmod(tmp, 0o600)
        return parse_rmtree(tmp, **kwargs)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Parse a RootsMagic .rmtree database into data/parsed_tree.json.")
    ap.add_argument("--input", "-i", type=Path, required=True, help="Path to the .rmtree file.")
    ap.add_argument("--output", "-o", type=Path, default=SCRIPT_DIR.parent / "data" / "parsed_tree.json")
    ap.add_argument("--root-id", dest="root_id", default=None,
                    help="Starting person: @I<PersonID>@ or a FamilySearch ID. Default: RootsMagic's root person / #1.")
    ap.add_argument("--max-generations", dest="max_generations", type=int, default=None,
                    help="Generations back from the starting person (0 = starting person only).")
    ap.add_argument("--include-living", action="store_true", help="Also map living people (private use only).")
    ap.add_argument("--no-root-birthplace", action="store_true",
                    help="Leave a living starting person's birthplace off too.")
    args = ap.parse_args(argv)
    try:
        tree = parse_rmtree(args.input, root_id=args.root_id, max_generations=args.max_generations,
                            exclude_living_people=not args.include_living,
                            include_root_birthplace=not args.no_root_birthplace)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(tree, indent=2, ensure_ascii=False), encoding="utf-8")
    m = tree["meta"]
    print(f"Parsed {m['totalPeopleInFile']} people; mapped {m['personCount']} from {m['rootNames'][0]} "
          f"({m.get('livingExcludedCount', 0)} living excluded) -> {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

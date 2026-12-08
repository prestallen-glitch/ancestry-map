#!/usr/bin/env python3
"""Parse a GEDCOM 5.5 / 5.5.1 / 7 file into a lineage JSON tree.

Stdlib only. Run from the project root:

    python3 scripts/parse_gedcom.py
    python3 scripts/parse_gedcom.py --input data/my_family.ged --root-id @I1@ --max-generations 8
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LINE_RE = re.compile(r"^(\d+)\s+(?:(@[^@]+@)\s+)?([A-Za-z0-9_/+-]+)(?:\s(.*))?$")
YEAR_TOKEN_RE = re.compile(r"\b([1-9]\d{2,3})\b")
ISO_DATE_RE = re.compile(r"^(\d{4})(?:-\d{2}(?:-\d{2})?)?(?:[T ].*)?$")
NAME_SURNAME_RE = re.compile(r"/([^/]*)/")


def read_text(path: Path) -> str:
    return decode_gedcom_bytes(path.read_bytes())


def decode_gedcom_bytes(raw: bytes) -> str:
    """Decode GEDCOM bytes: UTF-8 (with/without BOM), UTF-16 (BOM), else cp1252/latin-1."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    for encoding in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_lines(text: str) -> list[dict[str, Any]]:
    """Parse GEDCOM text into a flat list of records, merging CONC/CONT."""
    records: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        # Some files indent with leading whitespace; strip only the left pad.
        line = line.lstrip("\ufeff")
        match = LINE_RE.match(line)
        if not match:
            # Tolerate soft-wrapped values by appending to the previous record.
            if records and records[-1]["tag"] not in {"HEAD", "TRLR", "INDI", "FAM"}:
                records[-1]["value"] = f"{records[-1].get('value') or ''}{line.strip()}"
            continue
        level = int(match.group(1))
        xref = match.group(2)
        tag = match.group(3).upper()
        value = match.group(4) if match.group(4) is not None else ""
        if value.endswith("\r"):
            value = value[:-1]
        records.append(
            {
                "level": level,
                "xref": xref,
                "tag": tag,
                "value": value,
                "children": [],
            }
        )

    # Merge CONC/CONT into the preceding record's value, then drop them.
    merged: list[dict[str, Any]] = []
    for rec in records:
        if rec["tag"] in {"CONC", "CONT"} and merged:
            parent = merged[-1]
            # CONT/CONC may be nested under the tag they continue; walk back
            # to the nearest record at a shallower level if needed later.
            if rec["tag"] == "CONT":
                parent["value"] = f"{parent.get('value') or ''}\n{rec.get('value') or ''}"
            else:
                parent["value"] = f"{parent.get('value') or ''}{rec.get('value') or ''}"
            continue
        merged.append(rec)
    return merged


def build_tree(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Nest flat GEDCOM records by level into a forest of top-level records."""
    roots: list[dict[str, Any]] = []
    stack: list[dict[str, Any]] = []
    for rec in records:
        while stack and stack[-1]["level"] >= rec["level"]:
            stack.pop()
        if stack:
            stack[-1]["children"].append(rec)
        else:
            roots.append(rec)
        stack.append(rec)
    return roots


def child_values(record: dict[str, Any], tag: str) -> list[str]:
    return [c.get("value") or "" for c in record.get("children", []) if c["tag"] == tag]


def first_child(record: dict[str, Any], tag: str) -> dict[str, Any] | None:
    for c in record.get("children", []):
        if c["tag"] == tag:
            return c
    return None


def first_value(record: dict[str, Any], tag: str) -> str | None:
    child = first_child(record, tag)
    if child is None:
        return None
    value = (child.get("value") or "").strip()
    return value or None


def extract_year(date_str: str | None) -> int | None:
    """Best-effort integer year from flexible GEDCOM date strings."""
    if not date_str:
        return None
    text = date_str.strip()
    if not text:
        return None

    iso = ISO_DATE_RE.match(text)
    if iso:
        year = int(iso.group(1))
        return year if 100 <= year <= 2100 else None

    # Strip parenthetical comments often added by exporters.
    cleaned = re.sub(r"\([^)]*\)", " ", text)
    years = [int(y) for y in YEAR_TOKEN_RE.findall(cleaned) if 100 <= int(y) <= 2100]
    if not years:
        return None

    upper = cleaned.upper()
    ranged = (
        upper.startswith("BET")
        or " BET " in f" {upper} "
        or upper.startswith("FROM")
        or " FROM " in f" {upper} "
        or (len(years) >= 2 and (" AND " in upper or " TO " in upper or "–" in text or "-" in text[4:]))
    )
    if ranged and len(years) >= 2:
        return (years[0] + years[1]) // 2
    return years[0]


def event_from(record: dict[str, Any], tag: str) -> dict[str, Any] | None:
    ev = first_child(record, tag)
    if ev is None:
        return None
    value = (ev.get("value") or "").strip()
    if value.upper() in ("Y", "YES"):  # "1 DEAT Y" = died, date unknown (not a date)
        value = ""
    date = first_value(ev, "DATE") or value or None
    place = first_value(ev, "PLAC")
    if place:
        place = re.sub(r"\s+", " ", place).strip(" ,")
    year = extract_year(date)
    if not date and not place and year is None:
        return None
    return {"date": date, "year": year, "place": place}


def parse_name(indi: dict[str, Any]) -> tuple[str, str | None, str | None]:
    raw = first_value(indi, "NAME") or ""
    given = first_value(indi, "GIVN")
    surname = first_value(indi, "SURN")
    # NAME may itself have GIVN/SURN children.
    name_rec = first_child(indi, "NAME")
    if name_rec is not None:
        given = first_value(name_rec, "GIVN") or given
        surname = first_value(name_rec, "SURN") or surname
    if not surname:
        match = NAME_SURNAME_RE.search(raw)
        if match:
            surname = match.group(1).strip() or None
    if not given:
        given_part = NAME_SURNAME_RE.sub(" ", raw)
        given = re.sub(r"\s+", " ", given_part).strip() or None
    display = re.sub(r"/", "", raw)
    display = re.sub(r"\s+", " ", display).strip()
    if not display:
        parts = [p for p in (given, surname) if p]
        display = " ".join(parts) if parts else "Unknown"
    return display, given, surname


def normalize_xref(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    if text.startswith("@") and text.endswith("@"):
        return text
    return text


DEATH_TAGS = {"DEAT", "BURI", "CREM", "_DEAT", "_BURI"}
PRIVATE_NAMES = {"living", "private", "living person", "private person", "[living]", "[private]"}
LIVING_YEARS = 110  # FamilySearch's convention: no death info and born within 110 years = living
PARENT_GAP = 25  # rough years between a parent's and a child's birth, for estimates


def living_flag_from_record(rec: dict[str, Any]) -> bool | None:
    """Explicit living markers some exporters write (_LIVING Y / _PRIV ...)."""
    for c in rec.get("children", []):
        if c["tag"] in {"_LIVING", "LIVING"}:
            value = (c.get("value") or "").strip().upper()
            return value in {"", "Y", "YES", "TRUE", "1"}
    return None


def annotate_living(
    people: dict[str, dict[str, Any]],
    current_year: int | None = None,
    root_id: str | None = None,
) -> int:
    """Set person["living"] (bool) and person["livingReason"] for every person.

    Conservative rules, privacy first but never dropping someone with any death evidence:
      1. explicit flag (FamilySearch `living`, GEDCOM _LIVING) wins;
      2. any death/burial/cremation tag or year -> deceased;
      3. known birth year within LIVING_YEARS -> living, older -> deceased;
      4. no birth year: estimate it from parents/children/spouses (propagated a few steps);
      5. nothing at all to go on: the starting person (generation 0) or a privatized
         "Living"/"Private" name counts as living; anyone else is treated as deceased.
    Returns how many people are living.
    """
    year_now = current_year or datetime.now().year

    def birth_year(p: dict[str, Any]) -> int | None:
        ev = p.get("birth")
        return ev.get("year") if ev and ev.get("year") is not None else None

    def died(p: dict[str, Any]) -> bool:
        if p.get("deathRecorded"):
            return True
        for key in ("death", "burial"):
            ev = p.get(key)
            if ev and (ev.get("date") or ev.get("place") or ev.get("year") is not None):
                return True
        return False

    estimates: dict[str, float] = {}
    for pid, p in people.items():
        y = birth_year(p)
        if y is not None:
            estimates[pid] = float(y)
    for _ in range(4):  # propagate estimates a few generations up/down the tree
        changed = False
        for pid, p in people.items():
            if pid in estimates:
                continue
            guesses: list[float] = []
            for parent_id in (p.get("fatherId"), p.get("motherId")):
                if parent_id in estimates:
                    guesses.append(estimates[parent_id] + PARENT_GAP)
            for child_id in p.get("childIds") or []:
                if child_id in estimates:
                    guesses.append(estimates[child_id] - PARENT_GAP)
            for spouse_id in p.get("spouseIds") or []:
                if spouse_id in estimates and birth_year(people[spouse_id]) is not None:
                    guesses.append(estimates[spouse_id])
            if guesses:
                # The latest (youngest) guess is the privacy-safe one.
                estimates[pid] = max(guesses)
                changed = True
        if not changed:
            break

    living_count = 0
    for pid, p in people.items():
        explicit = p.get("livingFlag")
        if explicit is None and isinstance(p.get("living"), bool) and p.get("livingSource") == "familysearch":
            explicit = p["living"]
        if explicit is not None:
            living, reason = bool(explicit), "flag"
        elif died(p):
            living, reason = False, "death recorded"
        elif (p.get("name") or "").strip().lower() in PRIVATE_NAMES:
            living, reason = True, "privatized name"
        elif birth_year(p) is not None:
            living = year_now - int(birth_year(p)) <= LIVING_YEARS
            reason = "born within %d years" % LIVING_YEARS if living else "born over %d years ago" % LIVING_YEARS
        elif pid in estimates:
            living = year_now - estimates[pid] <= LIVING_YEARS
            reason = "estimated from relatives"
        elif pid == root_id or p.get("generation") == 0:
            living, reason = True, "starting person with no dates"
        else:
            living, reason = False, "no evidence of living"
        p["living"] = living
        p["livingReason"] = reason
        living_count += living
    return living_count


ROOT_ANCHOR_NAME = "You"


def _anchor_birth(person: dict[str, Any]) -> dict[str, Any] | None:
    ev = person.get("birth") or {}
    if not (ev.get("place") or "").strip():
        return None
    return {"place": ev["place"], "year": ev.get("year"), "date": None, "kind": "birth"}


def exclude_living(tree: dict[str, Any], keep_root_birthplace: bool = False,
                   keep_living_generations: int | None = None) -> dict[str, Any]:
    """Drop living people (and every marker/line that would reveal their places) from a tree.

    Their deceased ancestors stay: the walk already went through them. Sets
    meta.livingExcludedCount and meta.rootIsLiving.

    keep_root_birthplace: when the (single) starting person is living and has a birth place,
    keep a stripped "You" anchor for them: birth place + year only (no name, date, death,
    spouse or child links). Every OTHER living person is still removed. If the starting
    person's parents are living, the anchor is linked straight to the nearest deceased
    ancestors ("bridged" lines) so nothing about the living parents is revealed.
    Family-line (branch) tags are computed first, while links through living parents
    are still known.

    keep_living_generations (PRIVATE uploaded sessions only, never public/frozen maps): living
    DIRECT ancestors up to this generation (3 = you, parents, grandparents, great-grandparents)
    are kept in full and flagged livingPrivate, so the visitor's own tree connects unbroken.
    Their birthplace may then be added or corrected in the session. The starting person is only
    kept when keep_root_birthplace is on. meta.privateSession marks such a tree.
    """
    people = tree.get("people") or []
    meta = tree.setdefault("meta", {})
    roots = meta.get("rootIds") or ([meta["rootId"]] if meta.get("rootId") else [])
    from lineage_branches import tag_branches  # local import: keeps this module importable alone

    meta["branchDefs"] = tag_branches(people, roots)
    by_id = {p["id"]: p for p in people}
    living_ids = {p["id"] for p in people if p.get("living")}
    meta["rootIsLiving"] = any(r in living_ids for r in roots)
    kept_living: set[str] = set()
    if keep_living_generations is not None:
        meta["privateSession"] = True
        for p in people:
            gen = p.get("generation")
            if p["id"] in living_ids and isinstance(gen, int) and 0 <= gen <= keep_living_generations:
                if gen == 0 and not keep_root_birthplace:
                    continue
                kept_living.add(p["id"])
        for p in people:
            if p["id"] in kept_living:
                p["livingPrivate"] = True
                if p.get("generation") == 0:
                    p["isRootAnchor"] = True  # the gold "You" star (private session: real record kept)
        living_ids -= kept_living
    meta["livingShownPrivately"] = len(kept_living)
    anchor_id = None
    if keep_root_birthplace and len(roots) == 1 and roots[0] in living_ids and _anchor_birth(by_id.get(roots[0], {})):
        anchor_id = roots[0]
    meta["rootAnchor"] = bool(anchor_id)
    meta["livingExcludedCount"] = len(living_ids) - (1 if anchor_id else 0)
    if not living_ids:
        meta["personCount"] = len([p for p in people if not p.get("isRootAnchor")])
        return tree
    kept = []
    for p in people:
        if p["id"] == anchor_id:
            kept.append({
                "id": p["id"], "fsftid": None, "name": ROOT_ANCHOR_NAME, "given": None, "surname": None, "sex": None,
                "birth": _anchor_birth(p), "death": None, "burial": None,
                "fatherId": p.get("fatherId") if p.get("fatherId") not in living_ids else None,
                "motherId": p.get("motherId") if p.get("motherId") not in living_ids else None,
                "spouseIds": [], "childIds": [], "generation": 0,
                "living": False, "isRootAnchor": True, "livingReason": "starting person: birthplace only",
                "side": "root", "branchId": "root", "branchIds": ["root"], "branchLabel": "You",
            })
            continue
        if p["id"] in living_ids:
            continue
        p = dict(p)
        for key in ("childIds", "spouseIds"):
            p[key] = [i for i in (p.get(key) or []) if i not in living_ids or i == anchor_id]
        for key in ("fatherId", "motherId"):
            if p.get(key) in living_ids:
                p[key] = None
        kept.append(p)
    tree["people"] = kept
    tree["life_edges"] = [e for e in tree.get("life_edges") or [] if e.get("personId") not in living_ids]
    lineage = []
    for e in tree.get("lineage_edges") or []:
        if e.get("parentId") in living_ids:
            continue
        if e.get("childId") == anchor_id:
            birth = _anchor_birth(by_id[anchor_id])
            e = dict(e, **{"from": dict(birth, personId=anchor_id)})
        elif e.get("childId") in living_ids:
            continue
        lineage.append(e)
    if anchor_id:
        # Bridge over living parents (and living grandparents...) to the nearest deceased ancestors.
        birth = _anchor_birth(by_id[anchor_id])
        have = {(e["childId"], e["parentId"]) for e in lineage}
        frontier = [(by_id[anchor_id].get(k), 1, role) for k, role in (("fatherId", "father"), ("motherId", "mother"))]
        seen: set[str] = set()
        while frontier:
            pid, depth, first_role = frontier.pop(0)
            if not pid or pid not in by_id or pid in seen or depth > 12:
                continue
            seen.add(pid)
            if pid not in living_ids:
                if depth > 1 and (anchor_id, pid) not in have:
                    end = place_event_fallback(by_id[pid], prefer="birth")
                    if end:
                        lineage.append({
                            "childId": anchor_id, "parentId": pid, "relationship": "ancestor", "bridged": True,
                            "parentRole": first_role, "line": "paternal" if first_role == "father" else "maternal",
                            "from": dict(birth, personId=anchor_id),
                            "to": {"kind": end["kind"], "place": end["place"], "year": end.get("year"),
                                   "date": end.get("date"), "personId": pid},
                        })
                        have.add((anchor_id, pid))
                continue
            for k in ("fatherId", "motherId"):
                frontier.append((by_id[pid].get(k), depth + 1, first_role))
    tree["lineage_edges"] = lineage
    if meta.get("rootNames"):
        meta["rootNames"] = [
            ("you (living: birthplace only)" if r == anchor_id else "a living person (private)") if r in living_ids else n
            for r, n in zip(roots, meta["rootNames"])
        ] if len(roots) == len(meta["rootNames"]) else meta["rootNames"]
    meta["personCount"] = len([p for p in kept if not p.get("isRootAnchor")])
    years = [
        int(ev["year"]) for p in kept for ev in (p.get("birth"), p.get("death"), p.get("burial"))
        if ev and ev.get("year") is not None
    ]
    meta["yearMin"] = min(years) if years else None
    meta["yearMax"] = max(years) if years else None
    return tree


def collect_people_and_families(
    roots: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    people: dict[str, dict[str, Any]] = {}
    families: dict[str, dict[str, Any]] = {}

    for rec in roots:
        tag = rec["tag"]
        xref = rec.get("xref")
        if tag == "INDI" and xref:
            display, given, surname = parse_name(rec)
            sex = (first_value(rec, "SEX") or "").strip().upper() or None
            fsftid = first_value(rec, "_FSFTID") or first_value(rec, "EXID")
            if fsftid:
                fsftid = fsftid.strip().upper()
            tags = {c["tag"] for c in rec.get("children", [])}
            people[xref] = {
                "id": xref,
                "fsftid": fsftid,
                "name": display,
                "given": given,
                "surname": surname,
                "sex": sex,
                "birth": event_from(rec, "BIRT"),
                "death": event_from(rec, "DEAT"),
                "burial": event_from(rec, "BURI"),
                "fatherId": None,
                "motherId": None,
                "spouseIds": [],
                "childIds": [],
                "generation": None,
                # Any DEAT/BURI/CREM tag (even an empty "1 DEAT Y") means the person died.
                "deathRecorded": bool(tags & DEATH_TAGS),
                "livingFlag": living_flag_from_record(rec),
            }
        elif tag == "FAM" and xref:
            families[xref] = {
                "id": xref,
                "husb": normalize_xref(first_value(rec, "HUSB")),
                "wife": normalize_xref(first_value(rec, "WIFE")),
                "children": [normalize_xref(v) for v in child_values(rec, "CHIL") if normalize_xref(v)],
            }

    for fam in families.values():
        husb = fam["husb"] if fam["husb"] in people else None
        wife = fam["wife"] if fam["wife"] in people else None
        if husb and wife:
            if wife not in people[husb]["spouseIds"]:
                people[husb]["spouseIds"].append(wife)
            if husb not in people[wife]["spouseIds"]:
                people[wife]["spouseIds"].append(husb)
        for child_id in fam["children"]:
            if child_id not in people:
                continue
            if husb:
                people[child_id]["fatherId"] = people[child_id]["fatherId"] or husb
                if child_id not in people[husb]["childIds"]:
                    people[husb]["childIds"].append(child_id)
            if wife:
                people[child_id]["motherId"] = people[child_id]["motherId"] or wife
                if child_id not in people[wife]["childIds"]:
                    people[wife]["childIds"].append(child_id)

    return people, families


def find_person(people: dict[str, dict[str, Any]], root_id: str | None) -> str | None:
    if not root_id:
        return None
    needle = root_id.strip()
    variants = {needle, needle.strip("@")}
    if not needle.startswith("@"):
        variants.add(f"@{needle}@")
    for person in people.values():
        if person["id"] in variants or person["id"].strip("@") in variants:
            return person["id"]
        fsftid = person.get("fsftid") or ""
        if fsftid and fsftid in variants:
            return person["id"]
    return None


def person_sort_year(person: dict[str, Any]) -> int:
    for ev in (person.get("death"), person.get("burial"), person.get("birth")):
        if ev and ev.get("year") is not None:
            return int(ev["year"])
    return -1


def autodetect_root(people: dict[str, dict[str, Any]]) -> str | None:
    if not people:
        return None
    # Prefer a person who has no children in this file (youngest generation)
    # and the latest known year, so exports starting at "me" just work.
    childless = [p for p in people.values() if not p["childIds"]]
    pool = childless or list(people.values())
    pool.sort(key=lambda p: (person_sort_year(p), p["id"]), reverse=True)
    return pool[0]["id"]


def assign_generations(
    people: dict[str, dict[str, Any]],
    root_id: str,
    max_generations: int | None,
) -> set[str]:
    """Walk parents backward from root. Returns ids included in the ancestor cone."""
    included: set[str] = set()
    people[root_id]["generation"] = 0
    included.add(root_id)
    queue: deque[str] = deque([root_id])
    while queue:
        current_id = queue.popleft()
        current = people[current_id]
        next_gen = (current["generation"] or 0) + 1
        if max_generations is not None and next_gen > max_generations:
            continue
        for parent_id in (current.get("fatherId"), current.get("motherId")):
            if not parent_id or parent_id not in people:
                continue
            if parent_id in included:
                continue
            people[parent_id]["generation"] = next_gen
            included.add(parent_id)
            queue.append(parent_id)
    return included


def place_event_fallback(person: dict[str, Any], prefer: str = "birth") -> dict[str, Any] | None:
    """Pick a located event, preferring birth then death then burial (or the reverse)."""
    order = ("birth", "death", "burial") if prefer == "birth" else ("burial", "death", "birth")
    for key in order:
        ev = person.get(key)
        if ev and ev.get("place"):
            return {"kind": key, "place": ev["place"], "year": ev.get("year"), "date": ev.get("date")}
    return None


def build_edges(people: dict[str, dict[str, Any]], included: set[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    life_edges: list[dict[str, Any]] = []
    lineage_edges: list[dict[str, Any]] = []

    for person_id in included:
        person = people[person_id]
        origin = place_event_fallback(person, prefer="burial")
        birth = place_event_fallback(person, prefer="birth")
        # Life path is burial/death -> birth. Require both ends and a birth place
        # so the line actually represents a life path, not a degenerate fallback.
        birth_ev = person.get("birth") if person.get("birth") and person["birth"].get("place") else None
        end = origin
        start = birth_ev
        if end and start and end.get("place"):
            # Prefer burial, then death, as the "from" end.
            from_kind = end["kind"] if end["kind"] in {"burial", "death"} else None
            if from_kind:
                life_edges.append(
                    {
                        "personId": person_id,
                        "from": {
                            "kind": from_kind,
                            "place": end["place"],
                            "year": end.get("year"),
                            "date": end.get("date"),
                        },
                        "to": {
                            "kind": "birth",
                            "place": birth_ev["place"],
                            "year": birth_ev.get("year"),
                            "date": birth_ev.get("date"),
                        },
                    }
                )

        child_end = place_event_fallback(person, prefer="birth")
        if not child_end:
            continue
        for parent_key, parent_id in (("fatherId", person.get("fatherId")), ("motherId", person.get("motherId"))):
            if not parent_id or parent_id not in included:
                continue
            parent = people[parent_id]
            parent_end = place_event_fallback(parent, prefer="birth")
            if not parent_end:
                continue
            lineage_edges.append(
                {
                    "childId": person_id,
                    "parentId": parent_id,
                    "relationship": "father" if parent_key == "fatherId" else "mother",
                    "from": {
                        "kind": child_end["kind"],
                        "place": child_end["place"],
                        "year": child_end.get("year"),
                        "date": child_end.get("date"),
                        "personId": person_id,
                    },
                    "to": {
                        "kind": parent_end["kind"],
                        "place": parent_end["place"],
                        "year": parent_end.get("year"),
                        "date": parent_end.get("date"),
                        "personId": parent_id,
                    },
                }
            )

    return life_edges, lineage_edges


def default_input_path() -> Path:
    data_dir = PROJECT_ROOT / "data"
    ged_files = sorted(p for p in data_dir.glob("*.ged") if p.is_file())
    non_sample = [p for p in ged_files if p.name.lower() != "sample_ancestry.ged"]
    if non_sample:
        return non_sample[0]
    sample = data_dir / "sample_ancestry.ged"
    if sample.exists():
        return sample
    if ged_files:
        return ged_files[0]
    return sample


def parse_gedcom(
    input_path: Path,
    root_id: str | None = None,
    max_generations: int | None = None,
    exclude_living_people: bool = True,
    include_root_birthplace: bool = True,
) -> dict[str, Any]:
    tree = parse_gedcom_text(read_text(input_path), input_path.name, root_id, max_generations,
                             exclude_living_people=exclude_living_people,
                             include_root_birthplace=include_root_birthplace)
    tree["meta"]["source"] = str(input_path)
    tree.pop("candidates", None)
    return tree


def candidate_roots(people: dict[str, dict[str, Any]], limit: int = 5000) -> list[dict[str, Any]]:
    """People a visitor might want to start from: youngest generation first."""
    def year(p: dict[str, Any], key: str) -> int | None:
        ev = p.get(key)
        return ev.get("year") if ev else None

    pool = sorted(
        people.values(),
        key=lambda p: (bool(p["childIds"]), -(person_sort_year(p) if person_sort_year(p) >= 0 else -9999), p["name"] or ""),
    )
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "birthYear": year(p, "birth"),
            "deathYear": year(p, "death") or year(p, "burial"),
            "hasParents": bool(p.get("fatherId") or p.get("motherId")),
            "living": bool(p.get("living")),
        }
        for p in pool[:limit]
    ]


def parse_gedcom_text(
    text: str,
    source_name: str = "upload.ged",
    root_id: str | None = None,
    max_generations: int | None = None,
    max_people: int | None = None,
    exclude_living_people: bool = True,
    include_root_birthplace: bool = True,
    keep_living_generations: int | None = None,
) -> dict[str, Any]:
    """Parse GEDCOM text in memory (no files touched).

    include_root_birthplace (default True): a living starting person keeps a stripped
    "You" birthplace anchor (see exclude_living); every other living person is removed.

    exclude_living_people (default True): living people are left out of the mapped
    people, markers and lines (their deceased ancestors are still traced).

    max_generations: 0 = root only, N = root plus N generations of ancestors.
    max_people: if the ancestor cone is larger, drop whole generations until it fits.
    Raises ValueError for unusable input (no individuals / unknown root).
    """
    people, families = read_gedcom_source(text)
    return tree_from_people(people, families, source_name, root_id, max_generations, max_people,
                            exclude_living_people, include_root_birthplace,
                            keep_living_generations=keep_living_generations)


def read_gedcom_source(text: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Every person/family record in GEDCOM text (in memory; nothing written)."""
    people, families = collect_people_and_families(build_tree(parse_lines(text)))
    if not people:
        raise ValueError("No individuals (INDI records) were found. Is this a GEDCOM .ged file?")
    return people, families


def tree_from_people(
    people: dict[str, dict[str, Any]],
    families: dict[str, dict[str, Any]],
    source_name: str,
    root_id: str | None = None,
    max_generations: int | None = None,
    max_people: int | None = None,
    exclude_living_people: bool = True,
    include_root_birthplace: bool = True,
    autodetect: Any = None,
    keep_living_generations: int | None = None,
) -> dict[str, Any]:
    """Shared back half of every importer (GEDCOM text, RootsMagic .rmtree): people/families
    dicts in collect_people_and_families() shape -> generations, living filter, edges, meta."""
    resolved_root = find_person(people, root_id) if root_id else (autodetect or autodetect_root)(people)
    if root_id and not resolved_root:
        raise ValueError(f"Could not find person {root_id!r} in this file.")

    truncated = False
    included = assign_generations(people, resolved_root, max_generations)
    if max_people and len(included) > max_people:
        gens = max((people[i]["generation"] or 0) for i in included)
        while len(included) > max_people and gens > 0:
            gens -= 1
            for p in people.values():
                p["generation"] = None
            included = assign_generations(people, resolved_root, gens)
        truncated = True
        max_generations = gens

    annotate_living(people, root_id=resolved_root)
    life_edges, lineage_edges = build_edges(people, included)
    people_out = [people[pid] for pid in sorted(included, key=lambda i: (people[i]["generation"] is None, people[i]["generation"] or 0, i))]

    years = []
    for person in people_out:
        for ev in (person.get("birth"), person.get("death"), person.get("burial")):
            if ev and ev.get("year") is not None:
                years.append(int(ev["year"]))

    result: dict[str, Any] = {
        "meta": {
            "source": source_name,
            "sourceName": source_name,
            "rootId": resolved_root,
            "rootIds": [resolved_root],
            "rootNames": [people[resolved_root]["name"]],
            "requestedRootId": root_id,
            "maxGenerations": max_generations,
            "generationsRequested": (max_generations + 1) if max_generations is not None else None,
            "truncatedToMaxPeople": max_people if truncated else None,
            "personCount": len(people_out),
            "totalPeopleInFile": len(people),
            "familyCount": len(families),
            "yearMin": min(years) if years else None,
            "yearMax": max(years) if years else None,
            "isExampleSource": source_name.lower() == "sample_ancestry.ged",
            "generationScheme": "starting_person",
            "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "people": people_out,
        "life_edges": life_edges,
        "lineage_edges": lineage_edges,
        "candidates": candidate_roots(people),
    }
    if exclude_living_people:
        exclude_living(result, keep_root_birthplace=include_root_birthplace,
                       keep_living_generations=keep_living_generations)
    else:
        result["meta"]["livingExcludedCount"] = 0
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Parse a GEDCOM file into data/parsed_tree.json for the ancestry map."
    )
    parser.add_argument(
        "--input",
        "-i",
        type=Path,
        default=None,
        help="Path to a .ged file. Defaults to the first non-sample file in data/, else sample_ancestry.ged.",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=PROJECT_ROOT / "data" / "parsed_tree.json",
        help="Output JSON path (default: data/parsed_tree.json).",
    )
    parser.add_argument(
        "--root-id",
        dest="root_id",
        default=None,
        help="Starting person xref (@I1@) or FamilySearch _FSFTID. Auto-detected if omitted.",
    )
    parser.add_argument(
        "--max-generations",
        dest="max_generations",
        type=int,
        default=None,
        help="Include only this many generations backward from the starting person (0 = starting person only).",
    )
    parser.add_argument(
        "--include-living",
        action="store_true",
        help="Also map living people (off by default for privacy; never use for shared/hosted maps).",
    )
    parser.add_argument(
        "--no-root-birthplace",
        action="store_true",
        help="Leave a living starting person's birthplace off the map too (by default it is kept as a 'You' anchor).",
    )
    args = parser.parse_args(argv)

    input_path = (args.input or default_input_path()).expanduser()
    if not input_path.is_absolute():
        candidate = (Path.cwd() / input_path).resolve()
        if not candidate.exists():
            candidate = (PROJECT_ROOT / input_path).resolve()
        input_path = candidate
    if not input_path.exists():
        raise SystemExit(f"GEDCOM file not found: {input_path}")

    output_path = args.output.expanduser()
    if not output_path.is_absolute():
        output_path = (Path.cwd() / output_path).resolve()
        if not output_path.parent.exists():
            output_path = (PROJECT_ROOT / args.output).resolve()

    try:
        tree = parse_gedcom(input_path, root_id=args.root_id, max_generations=args.max_generations,
                            exclude_living_people=not args.include_living,
                            include_root_birthplace=not args.no_root_birthplace)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(tree, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    meta = tree["meta"]
    print(f"Parsed {meta['personCount']} people from {input_path.name}")
    print(f"Root: {meta['rootId'] or '(none)'}")
    if meta.get("livingExcludedCount"):
        print(f"Living people excluded for privacy: {meta['livingExcludedCount']}")
    print(f"Life edges (burial/death → birth): {len(tree['life_edges'])}")
    print(f"Lineage edges (child → parent): {len(tree['lineage_edges'])}")
    if meta["yearMin"] is not None:
        print(f"Year range: {meta['yearMin']}–{meta['yearMax']}")
    print(f"Wrote {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

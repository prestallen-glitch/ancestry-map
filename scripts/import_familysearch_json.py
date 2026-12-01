#!/usr/bin/env python3
"""Convert FamilySearch extracted JSON into parsed_tree.json.

Reads the ancestor records saved from FamilySearch (generation 0 =
grandparents) and writes the same schema as parse_gedcom.py, so
geocode_places.py can build the Leaflet dataset.

Stdlib only. Run from the project root:

    python3 scripts/import_familysearch_json.py
    python3 scripts/import_familysearch_json.py --input data/familysearch_extracted.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from parse_gedcom import build_edges, extract_year  # noqa: E402

NAME_SUFFIXES = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv"}


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def clean_place(place: str | None) -> str | None:
    """Collapse whitespace and insert missing spaces after commas.

    A leading comma in a FamilySearch place (unknown town, known county)
    is rewritten to an explicit County, e.g. ", Schuyler, Missouri, United States"
    → "Schuyler County, Missouri, United States".
    """
    if not place:
        return None
    raw = str(place)
    leading_comma = raw.lstrip().startswith(",")
    text = re.sub(r"\s*,\s*", ", ", raw)
    text = " ".join(text.split()).strip(" ,")
    if not text:
        return None
    if leading_comma:
        parts = [p.strip() for p in text.split(",") if p.strip()]
        if parts and not re.search(r"\b(county|parish|shire)\b", parts[0], flags=re.IGNORECASE):
            parts[0] = f"{parts[0]} County"
        text = ", ".join(parts)
    return text or None


def clean_date(date_str: str | None) -> str | None:
    if not date_str:
        return None
    text = " ".join(str(date_str).split()).strip()
    return text or None


def make_event(date_str: str | None, place: str | None) -> dict[str, Any] | None:
    date = clean_date(date_str)
    place_text = clean_place(place)
    year = extract_year(date)
    if not date and not place_text and year is None:
        return None
    return {"date": date, "year": year, "place": place_text}


def make_birth_event(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Build a birth event, falling back to christening place/date when needed."""
    birth_date = clean_date(raw.get("birth_date"))
    birth_place = clean_place(raw.get("birth_place"))
    chr_date = clean_date(raw.get("christening_date"))
    chr_place = clean_place(raw.get("christening_place"))

    date = birth_date
    place = birth_place
    used_christening_place = False
    used_christening_date = False
    if not place and chr_place:
        place = chr_place
        used_christening_place = True
    if not date and chr_date:
        date = chr_date
        used_christening_date = True
    year = extract_year(date)
    if not date and not place and year is None:
        return None
    event: dict[str, Any] = {"date": date, "year": year, "place": place}
    if used_christening_place or used_christening_date:
        event["placeSource"] = "christening"
        if chr_place:
            event["christeningPlace"] = chr_place
        if chr_date:
            event["christeningDate"] = chr_date
    return event


def split_display_name(name: str | None) -> tuple[str, str | None, str | None]:
    display = " ".join((name or "").split()).strip() or "Unknown"
    tokens = display.split()
    if len(tokens) >= 3 and tokens[-1].rstrip(".").lower() in NAME_SUFFIXES:
        tokens = tokens[:-1]
    surname = tokens[-1] if tokens else None
    given = " ".join(tokens[:-1]) if len(tokens) > 1 else None
    if not given and tokens:
        given = tokens[0]
        if len(tokens) == 1:
            surname = tokens[0]
    return display, given, surname


def link_relationships(people: dict[str, dict[str, Any]]) -> None:
    """Fill spouseIds / childIds from parent pointers and same-side couples."""
    for person in people.values():
        father_id = person.get("fatherId")
        mother_id = person.get("motherId")
        if father_id and father_id in people:
            if person["id"] not in people[father_id]["childIds"]:
                people[father_id]["childIds"].append(person["id"])
        if mother_id and mother_id in people:
            if person["id"] not in people[mother_id]["childIds"]:
                people[mother_id]["childIds"].append(person["id"])
        if father_id in people and mother_id in people:
            father = people[father_id]
            mother = people[mother_id]
            if mother_id not in father["spouseIds"]:
                father["spouseIds"].append(mother_id)
            if father_id not in mother["spouseIds"]:
                mother["spouseIds"].append(father_id)

    # Grandparents (and any other generation) who share a side but have no
    # child in this extract still form a couple — one male and one female.
    buckets: dict[tuple[Any, Any], list[str]] = {}
    for person in people.values():
        key = (person.get("generation"), person.get("side"))
        if key[0] is None or not key[1]:
            continue
        buckets.setdefault(key, []).append(person["id"])
    for ids in buckets.values():
        males = [i for i in ids if (people[i].get("sex") or "") == "M"]
        females = [i for i in ids if (people[i].get("sex") or "") == "F"]
        if len(males) == 1 and len(females) == 1:
            husb, wife = males[0], females[0]
            if wife not in people[husb]["spouseIds"]:
                people[husb]["spouseIds"].append(wife)
            if husb not in people[wife]["spouseIds"]:
                people[wife]["spouseIds"].append(husb)


def import_familysearch(
    records: list[dict[str, Any]],
    source_path: Path,
) -> dict[str, Any]:
    people: dict[str, dict[str, Any]] = {}
    for raw in records:
        person_id = (raw.get("id") or "").strip()
        if not person_id:
            continue
        display, given, surname = split_display_name(raw.get("name"))
        sex = (raw.get("sex") or "").strip().upper() or None
        father_id = (raw.get("father_id") or "").strip() or None
        mother_id = (raw.get("mother_id") or "").strip() or None
        people[person_id] = {
            "id": person_id,
            "fsftid": person_id,
            "name": display,
            "given": given,
            "surname": surname,
            "sex": sex,
            "birth": make_birth_event(raw),
            "death": make_event(raw.get("death_date"), raw.get("death_place")),
            "burial": make_event(raw.get("burial_date"), raw.get("burial_place")),
            "fatherId": father_id,
            "motherId": mother_id,
            "spouseIds": [],
            "childIds": [],
            "generation": raw.get("generation"),
            "side": raw.get("side") or None,
            "deathRecorded": bool(raw.get("death_recorded")),
            # FamilySearch's explicit living flag (True/False) when the API gave one.
            "livingFlag": raw.get("living") if isinstance(raw.get("living"), bool) else None,
        }
        for key in ("birth", "death", "burial"):
            ev = people[person_id][key]
            std = raw.get(f"{key}_place_standardized")
            if ev and ev.get("place") and isinstance(std, bool) and ev.get("placeSource") != "christening":
                ev["standardized"] = std

    # Only keep parent pointers that resolve inside this extract, matching
    # parse_gedcom.py (which never points at people missing from the file).
    for person in people.values():
        if person["fatherId"] not in people:
            person["fatherId"] = None
        if person["motherId"] not in people:
            person["motherId"] = None

    link_relationships(people)

    included = set(people)
    life_edges, lineage_edges = build_edges(people, included)
    people_out = [
        people[pid]
        for pid in sorted(
            included,
            key=lambda i: (
                people[i]["generation"] is None,
                people[i]["generation"] or 0,
                i,
            ),
        )
    ]

    years: list[int] = []
    for person in people_out:
        for ev in (person.get("birth"), person.get("death"), person.get("burial")):
            if ev and ev.get("year") is not None:
                years.append(int(ev["year"]))

    root_ids = [p["id"] for p in people_out if p.get("generation") == 0]
    parent_pairs = {
        tuple(sorted((p["fatherId"], p["motherId"])))
        for p in people_out
        if p.get("fatherId") and p.get("motherId")
    }
    couple_pairs = {
        tuple(sorted((p["id"], spouse_id)))
        for p in people_out
        for spouse_id in p.get("spouseIds") or []
        if p["id"] < spouse_id
    }

    return {
        "meta": {
            "source": str(source_path),
            "sourceName": source_path.name,
            "rootId": root_ids[0] if len(root_ids) == 1 else None,
            "rootIds": root_ids,
            "requestedRootId": None,
            "maxGenerations": None,
            "personCount": len(people_out),
            "familyCount": len(parent_pairs or couple_pairs),
            "yearMin": min(years) if years else None,
            "yearMax": max(years) if years else None,
            "isExampleSource": False,
            "generationScheme": "grandparents",
            "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "people": people_out,
        "life_edges": life_edges,
        "lineage_edges": lineage_edges,
    }


def resolve_path(path: Path) -> Path:
    path = path.expanduser()
    if path.is_absolute():
        return path
    cwd_candidate = (Path.cwd() / path).resolve()
    if cwd_candidate.exists() or cwd_candidate.parent.exists():
        return cwd_candidate
    return (PROJECT_ROOT / path).resolve()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Convert data/familysearch_extracted.json into data/parsed_tree.json "
            "for scripts/geocode_places.py."
        )
    )
    parser.add_argument(
        "--input",
        "-i",
        type=Path,
        default=PROJECT_ROOT / "data" / "familysearch_extracted.json",
        help="FamilySearch extract JSON (default: data/familysearch_extracted.json).",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=PROJECT_ROOT / "data" / "parsed_tree.json",
        help="Output JSON path (default: data/parsed_tree.json).",
    )
    args = parser.parse_args(argv)

    input_path = resolve_path(args.input)
    if not input_path.exists():
        raise SystemExit(f"FamilySearch extract not found: {input_path}")
    output_path = resolve_path(args.output)

    raw = load_json(input_path)
    if not isinstance(raw, list):
        raise SystemExit(f"Expected a JSON array of people in {input_path}")

    tree = import_familysearch(raw, input_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(tree, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    meta = tree["meta"]
    print(f"Imported {meta['personCount']} people from {input_path.name}")
    print(f"Roots (generation 0): {', '.join(meta['rootIds']) or '(none)'}")
    print(f"Life edges (burial/death → birth): {len(tree['life_edges'])}")
    print(f"Lineage edges (child → parent): {len(tree['lineage_edges'])}")
    if meta["yearMin"] is not None:
        print(f"Year range: {meta['yearMin']}–{meta['yearMax']}")
    print(f"Generation scheme: {meta['generationScheme']}")
    print(f"Wrote {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

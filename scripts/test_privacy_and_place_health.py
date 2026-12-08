#!/usr/bin/env python3
"""Unit tests: living-person heuristic, living exclusion, Place Health classification,
geocoder provider registry + fallback, legal-page Markdown rendering.

    python3 scripts/test_privacy_and_place_health.py

No network: geocoder providers are pointed at a local mock HTTP server.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
os.environ["ANCESTRY_MAP_GEOCODE_THROTTLE"] = str(Path(os.environ.get("TMPDIR") or "/tmp") / "ancestry-map-unit-test.lock")

import geocode_places as gp  # noqa: E402
import md_render  # noqa: E402
import parse_gedcom as pg  # noqa: E402
import lineage_branches as lb  # noqa: E402
import parse_rmtree as prm  # noqa: E402
import rmtree_fixture  # noqa: E402
import place_health as ph  # noqa: E402

RESULTS: list[bool] = []
YEAR = 2026


def check(cond: bool, label: str) -> None:
    RESULTS.append(bool(cond))
    print(("  PASS  " if cond else "  FAIL  ") + label, flush=True)


def person(pid, birth=None, death=None, burial=None, name="X", father=None, mother=None, children=(), spouses=(),
           death_tag=False, flag=None, generation=None):
    ev = lambda y, p=None: {"date": str(y) if y else None, "year": y, "place": p} if (y or p) else None  # noqa: E731
    return {"id": pid, "name": name, "birth": ev(birth), "death": ev(death), "burial": ev(burial),
            "fatherId": father, "motherId": mother, "childIds": list(children), "spouseIds": list(spouses),
            "deathRecorded": death_tag, "livingFlag": flag, "generation": generation}


def living_of(people):
    pg.annotate_living(people, current_year=YEAR, root_id="r" if "r" in people else None)
    return {pid for pid, p in people.items() if p["living"]}


def test_living() -> None:
    print("\n[1] living-person heuristic", flush=True)
    people = {
        "r": person("r", birth=1990, father="f", mother="m", generation=0),
        "f": person("f", birth=1960, children=["r"], generation=1),                 # born < 110 y, no death -> living
        "m": person("m", birth=1962, death_tag=True, children=["r"], generation=1),  # "1 DEAT Y" -> deceased
        "gf": person("gf", birth=1900, children=["f"], generation=2),               # born > 110 y -> deceased
        "old": person("old", birth=1916, generation=3),                            # exactly 110 y -> living (FS rule)
        "older": person("older", birth=1915, generation=3),
    }
    people["f"]["fatherId"] = "gf"
    people["gf"]["childIds"] = ["f"]
    living = living_of(people)
    check(living == {"r", "f", "old"}, f"birth-year rule + death tag ({sorted(living)})")
    check(people["m"]["livingReason"] == "death recorded", "empty DEAT tag counts as deceased")

    people = {
        "r": person("r", father="f", generation=0),
        "f": person("f", children=["r"], father="g", generation=1),
        "g": person("g", birth=1850, children=["f"], generation=2),
    }
    living = living_of(people)
    check(living == set(), f"no dates but ancestors born 1850 -> estimates say deceased ({sorted(living)})")
    people = {
        "r": person("r", birth=1995, father="f", mother="m", generation=0),
        "f": person("f", children=["r"], generation=1),
        "m": person("m", children=["r"], death=2010, generation=1),
    }
    living = living_of(people)
    check(living == {"r", "f"} and people["f"]["livingReason"] == "estimated from relatives",
          "undated parent of a 1995-born child is estimated living; parent with a death year is not")
    people = {"r": person("r", generation=0), "a": person("a", generation=1), "p": person("p", name="Living")}
    living = living_of(people)
    check(living == {"r", "p"}, f"no evidence: starting person + privatized 'Living' name are living, others kept ({sorted(living)})")
    people = {"x": person("x", birth=1700, flag=True), "y": person("y", birth=1999, flag=False)}
    living = living_of(people)
    check(living == {"x"}, "explicit FamilySearch/_LIVING flag wins over dates")
    people = {"g": person("g", generation=2, burial=1920)}
    check(living_of(people) == set(), "a burial alone proves death")


def test_exclusion() -> None:
    print("\n[2] living exclusion in GEDCOM parsing", flush=True)
    ged = "\n".join([
        "0 HEAD", "0 @I1@ INDI", "1 NAME Kid /Now/", "1 _FSFTID kwzx-abc", "1 BIRT", "2 DATE 2001", "2 PLAC Provo, Utah",
        "0 @I2@ INDI", "1 NAME Dad /Old/", "1 BIRT", "2 DATE 1901", "2 PLAC Ogden, Weber, Utah, United States",
        "1 DEAT", "2 DATE 1980", "2 PLAC Ogden, Weber, Utah, United States",
        "0 @I3@ INDI", "1 NAME Mom /Old/", "1 _LIVING Y", "1 BIRT", "2 DATE 1905",
        "0 @F1@ FAM", "1 HUSB @I2@", "1 WIFE @I3@", "1 CHIL @I1@", "0 TRLR", ""])
    tree = pg.parse_gedcom_text(ged, "t.ged", "@I1@", 3, include_root_birthplace=False)
    ids = {p["id"] for p in tree["people"]}
    check(ids == {"@I2@"} and tree["meta"]["livingExcludedCount"] == 2 and tree["meta"]["rootIsLiving"],
          f"living root (b. 2001) and _LIVING Y mother excluded; deceased father kept ({sorted(ids)})")
    check(not tree["life_edges"] or all(e["personId"] == "@I2@" for e in tree["life_edges"]), "life lines only for the deceased")
    check(not tree["lineage_edges"], "no parent line from the living child's birthplace")
    check(any(c["id"] == "@I1@" and c["living"] for c in tree["candidates"]), "living root is still a pickable candidate")
    full = pg.parse_gedcom_text(ged, "t.ged", "@I1@", 3, exclude_living_people=False)
    check(len(full["people"]) == 3 and full["meta"]["livingExcludedCount"] == 0, "exclude_living_people=False keeps everyone (CLI --include-living)")
    check(next(p for p in full["people"] if p["id"] == "@I1@")["fsftid"] == "KWZX-ABC", "_FSFTID preserved (normalized upper-case)")
    data = gp.build_map_data({"meta": {}, "people": full["people"], "life_edges": full["life_edges"],
                              "lineage_edges": full["lineage_edges"]}, {}, [], False)
    check(all(p["id"] == "@I2@" for p in data["people"]) and data["meta"]["livingExcludedCount"] == 2,
          "build_map_data drops living people even if an unfiltered tree slips through (defense in depth)")


ANCHOR_GED = "\n".join([
    "0 HEAD",
    "0 @I1@ INDI", "1 NAME Rosa /Livingroot/", "1 SEX F", "1 _FSFTID KWZX-AAA", "1 BIRT", "2 DATE 12 MAR 1990",
    "2 PLAC Provo, Utah, United States",
    "0 @I2@ INDI", "1 NAME Paul /Livingdad/", "1 SEX M", "1 BIRT", "2 DATE 1958", "2 PLAC Orem, Utah, United States",
    "0 @I3@ INDI", "1 NAME Martha /Deceasedmom/", "1 SEX F", "1 BIRT", "2 DATE 1930", "2 PLAC Ogden, Utah", "1 DEAT Y",
    "0 @I4@ INDI", "1 NAME George /Grandpa/", "1 SEX M", "1 BIRT", "2 DATE 1880", "2 PLAC Salt Lake City, Utah",
    "1 DEAT", "2 DATE 1950",
    "0 @I5@ INDI", "1 NAME Hilda /Grandma/", "1 SEX F", "1 BIRT", "2 DATE 1885", "2 PLAC Bergen, Norway", "1 DEAT", "2 DATE 1970",
    "0 @I6@ INDI", "1 NAME Lars /Moms/", "1 SEX M", "1 BIRT", "2 DATE 1900", "2 PLAC Oslo, Norway", "1 DEAT", "2 DATE 1975",
    "0 @I7@ INDI", "1 NAME Anna /Momsmom/", "1 SEX F", "1 BIRT", "2 DATE 1902", "2 PLAC Cardiff, Wales", "1 DEAT", "2 DATE 1980",
    "0 @F1@ FAM", "1 HUSB @I2@", "1 WIFE @I3@", "1 CHIL @I1@",
    "0 @F2@ FAM", "1 HUSB @I4@", "1 WIFE @I5@", "1 CHIL @I2@",
    "0 @F3@ FAM", "1 HUSB @I6@", "1 WIFE @I7@", "1 CHIL @I3@",
    "0 TRLR", ""])


def test_root_anchor_and_branches() -> None:
    print("\n[2b] 'You (birthplace)' anchor + family-line tagging", flush=True)
    on = pg.parse_gedcom_text(ANCHOR_GED, "a.ged", "@I1@", 4)  # default: include_root_birthplace=True
    off = pg.parse_gedcom_text(ANCHOR_GED, "a.ged", "@I1@", 4, include_root_birthplace=False)
    anc = [p for p in on["people"] if p.get("isRootAnchor")]
    check(len(anc) == 1 and anc[0]["id"] == "@I1@" and anc[0]["name"] == "You" and anc[0]["living"] is False
          and anc[0]["birth"]["place"] == "Provo, Utah, United States" and anc[0]["birth"]["year"] == 1990
          and anc[0]["birth"].get("date") is None and anc[0].get("fsftid") is None and anc[0].get("death") is None,
          "include_root_birthplace=True (default): root kept only as 'You' + birthplace + year (no name/date/ID)")
    check(on["meta"]["rootAnchor"] is True and on["meta"]["livingExcludedCount"] == 1 and on["meta"]["personCount"] == 5,
          f"anchor counted apart: 1 living relative excluded, 5 ancestors ({on['meta']['livingExcludedCount']}, {on['meta']['personCount']})")
    check(not [p for p in off["people"] if p.get("isRootAnchor") or p["id"] == "@I1@"] and off["meta"]["rootAnchor"] is False
          and off["meta"]["livingExcludedCount"] == 2, "include_root_birthplace=False: starting person fully hidden")
    txt = json.dumps({k: v for k, v in on.items() if k != "candidates"})  # candidates = uploader's own root picker
    check(all(s not in txt for s in ("Rosa", "Livingroot", "Livingdad", "Paul", "Orem", "KWZX-AAA", "12 MAR")),
          "no other living person (living dad), living names, IDs or full birth date leak into the tree")
    check(anc[0].get("fatherId") is None and anc[0].get("motherId") == "@I3@",
          "anchor's link to a living parent is dropped; deceased parent kept")
    lin = {(e["childId"], e["parentId"]): e for e in on["lineage_edges"]}
    check(set(lin) == {("@I1@", "@I3@"), ("@I1@", "@I4@"), ("@I1@", "@I5@"), ("@I3@", "@I6@"), ("@I3@", "@I7@")}
          and lin[("@I1@", "@I4@")].get("bridged") and lin[("@I1@", "@I5@")].get("bridged")
          and not lin[("@I1@", "@I3@")].get("bridged") and all("@I2@" not in k for k in lin),
          "living parent handled: anchor bridges straight to his deceased parents, no line through him")
    check(all(e["from"]["place"] == "Provo, Utah, United States" for k, e in lin.items() if k[0] == "@I1@"),
          "anchor lines start at the starting person's birthplace")
    check(not any(e["personId"] == "@I1@" for e in on["life_edges"]), "anchor gets no life path (no death/burial)")
    import copy
    two = copy.deepcopy(off)
    tree2 = pg.parse_gedcom_text(ANCHOR_GED, "a.ged", "@I1@", 4, exclude_living_people=False)
    tree2["meta"]["rootIds"] = ["@I1@", "@I2@"]
    pg.exclude_living(tree2, keep_root_birthplace=True)
    check(not any(p.get("isRootAnchor") for p in tree2["people"]) and two["meta"]["rootAnchor"] is False,
          "several living starting people -> no anchor (only a single 'you' is ever plotted)")

    by_id = {p["id"]: p for p in on["people"]}
    check(by_id["@I1@"]["side"] == "root" and by_id["@I1@"]["branchIds"] == ["root"],
          "root/anchor tagged side=root")
    check(by_id["@I4@"]["side"] == "paternal" and by_id["@I4@"]["branchId"] == "FF"
          and by_id["@I5@"]["branchId"] == "FM" and by_id["@I6@"]["branchId"] == "MF" and by_id["@I7@"]["branchId"] == "MM"
          and by_id["@I3@"]["side"] == "maternal" and set(by_id["@I3@"]["branchIds"]) == {"MF", "MM"},
          "grandparent lines FF/FM/MF/MM tagged; parents carry every line above them")
    data = gp.build_map_data({"meta": dict(on["meta"]), "people": on["people"], "life_edges": on["life_edges"],
                              "lineage_edges": on["lineage_edges"]}, {}, [], False)
    br = {b["id"]: b for b in data["branches"]}
    check(set(br) == {"FF", "FM", "MF", "MM"} and all(set(b) >= {"id", "label", "side", "surname", "color", "count"}
                                                      for b in br.values())
          and br["MF"]["count"] == 2 and br["FF"]["count"] == 1 and br["MF"]["side"] == "maternal",
          f"branches summary [{{id,label,side,surname,color,count}}] (anchor not counted): {[(k, b['count']) for k, b in br.items()]}")
    check(all("Livingdad" not in (b["label"] + (b["surname"] or "")) for b in br.values())
          and br["MF"]["surname"] == "Moms" and br["FF"]["surname"] == "Grandpa",
          f"line labels use deceased ancestors' surnames only ({[b['label'] for b in br.values()]})")
    check("branchDefs" not in data["meta"], "internal branchDefs not shipped to the browser")
    check(all(e.get("branchIds") for e in data["edges"]), "edges carry branchIds for line filtering")
    # Multiple starting people -> one line per starting person.
    people = {
        "a": person("a", 1900, 1970, name="Ann Smith", father="af", generation=1), "af": person("af", 1870, 1940, name="Al Smith", children=["a"], generation=2),
        "b": person("b", 1902, 1972, name="Bo Jones", mother="bm", generation=1), "bm": person("bm", 1875, 1950, name="Bea Jones", children=["b"], generation=2),
    }
    for pid, p in people.items():
        p["surname"] = p["name"].split()[-1]
        p["given"] = p["name"].split()[0]
        p["living"] = False
    defs = lb.tag_branches(list(people.values()), ["a", "b"])
    check({d["id"] for d in defs} == {"line1", "line2"} and people["af"]["branchId"] == "line1"
          and people["bm"]["branchId"] == "line2" and any("Ann Smith" in d["label"] for d in defs),
          f"several starting people -> one line each ({[d['label'] for d in defs]})")


def test_rmtree() -> None:
    print("\n[2c] RootsMagic .rmtree import (synthetic SQLite fixture)", flush=True)
    import hashlib
    import sqlite3
    import tempfile
    cases = {
        "D.+18450312..+00000000..": ("12 MAR 1845", 1845), "D.+18590000.A+00000000..": ("ABT 1859", 1859),
        "DB+18800303..+00000000..": ("BEF 3 MAR 1880", 1880), "DA+18770825..+00000000..": ("AFT 25 AUG 1877", 1877),
        "DR+18361000..+18420000..": ("BET OCT 1836 AND 1842", 1839), "D.+19300700..+00000000..": ("JUL 1930", 1930),
        ".": (None, None), "": (None, None), "TAbout 1918, during the war": ("About 1918, during the war", 1918),
    }
    got = {k: prm.parse_rm_date(k) for k in cases}
    check(got == cases, f"RootsMagic date encodings -> GEDCOM text + year ({ {k: v for k, v in got.items() if v != cases[k]} })")
    tmp = Path(tempfile.mkdtemp(prefix="lc-rmtree-unit-"))
    fx = rmtree_fixture.make_rmtree(tmp / "family.rmtree")
    before = hashlib.sha256(fx.read_bytes()).hexdigest()
    tree = prm.parse_rmtree(fx, max_generations=3)  # defaults: exclude living + root birthplace star
    by = {p["id"]: p for p in tree["people"]}
    meta = tree["meta"]
    check(meta["rootId"] == "@I1@" and meta["totalPeopleInFile"] == 9 and meta["sourceFormat"] == "rmtree",
          "root = RootsMagic person #1 (the FamilySearch download's 'Me'); all 9 people read")
    check(set(by) == {"@I1@", "@I3@", "@I4@", "@I5@", "@I6@", "@I7@"} and meta["personCount"] == 5
          and meta["livingExcludedCount"] == 1 and meta["rootAnchor"] is True,
          f"living father (Living box) excluded, 5 deceased ancestors + 'You' star ({sorted(by)})")
    anc = by["@I1@"]
    check(anc["isRootAnchor"] and anc["name"] == "You" and anc["birth"]["place"] == "Provo, Utah, Utah, United States"
          and anc["birth"]["year"] == 1990 and anc["birth"]["date"] is None and anc["fsftid"] is None,
          "root birthplace star keeps only place + year (no name, full date or FamilySearch ID)")
    txt = json.dumps({k: v for k, v in tree.items() if k != "candidates"})
    check("Rowan" not in txt and "Livingdad" not in txt and "Orem" not in txt and "KWZX-AAA" not in txt,
          "no living names, IDs or living relatives' places in the tree")
    g, h, l, a, m = by["@I4@"], by["@I5@"], by["@I6@"], by["@I7@"], by["@I3@"]
    check(g["name"] == "George Example" and g["given"] == "George" and g["surname"] == "Example",
          "primary NameTable name wins over an alternate name")
    check(g["birth"] == {"date": "12 MAR 1880", "year": 1880, "place": "Salt Lake City, Salt Lake, Utah, United States"}
          and h["birth"]["date"] == "ABT 1885" and h["death"]["date"] == "BEF 1970" and l["birth"]["year"] == 1900
          and l["burial"]["date"] == "Spring 1976",
          "birth/death/burial events with dates (about/before/range/text) and places")
    check(m["burial"]["place"].startswith("Logan City Cemetery") and l["birth"]["place"] == "Oslo, Norway",
          "burial places kept; place names whitespace-cleaned")
    check(a["deathRecorded"] and a["living"] is False and a.get("burial") is None,
          "a dateless cremation still counts as death evidence")
    check(m["fatherId"] == "@I6@" and m["motherId"] == "@I7@",
          "birth parents (ChildTable RelFather/RelMother = 0) win over an adoptive family")
    check(g["fsftid"] == "KWZW-BBB" and m["fsftid"] == "LZ7Q-CCC",
          "FamilySearchTable IDs -> fsftid (normalized upper-case)")
    check(tree.get("placeCoords") == {"Bergen, Hordaland, Norway": {"lat": 60.3913, "lon": 5.3221}},
          "PlaceTable Latitude/Longitude (degrees x 10^7) passed on as pre-seeded coordinates")
    cands = {c["id"]: c for c in tree["candidates"]}
    check(len(cands) == 9 and cands["@I8@"]["living"] is True and cands["@I2@"]["living"] is True,
          "candidates list everyone; unticked Living box + b. 1992 still counts as living (heuristic)")
    off = prm.parse_rmtree(fx, max_generations=3, include_root_birthplace=False)
    check(not any(p["id"] == "@I1@" for p in off["people"]) and off["meta"]["livingExcludedCount"] == 2,
          "include_root_birthplace=False hides the starting person")
    re_root = prm.parse_rmtree(fx, root_id="@I3@", max_generations=1)
    check(re_root["meta"]["rootId"] == "@I3@" and {p["id"] for p in re_root["people"]} == {"@I3@", "@I6@", "@I7@"},
          "re-root by @I<PersonID>@ works")
    check(prm.parse_rmtree(fx, root_id="KWZW-BBB", max_generations=0)["meta"]["rootId"] == "@I4@",
          "re-root by FamilySearch ID works")
    data = gp.build_map_data({k: tree[k] for k in ("meta", "people", "life_edges", "lineage_edges")},
                             {gp.normalize_place(k): v for k, v in tree["placeCoords"].items()}, [], False)
    check({b["id"] for b in data["branches"]} == {"FF", "FM", "MF", "MM"}
          and any("KWZW-DDD" in (i.get("editUrl") or "") for i in data["placeHealth"]["issues"]),
          "family lines + Place Health 'Fix on FamilySearch' links work from .rmtree data")
    check(hashlib.sha256(fx.read_bytes()).hexdigest() == before and not list(tmp.glob("*-journal")) and not list(tmp.glob("*-wal")),
          "the .rmtree file is never modified (read-only open, no journal/WAL)")
    conn = prm.connect_readonly(fx)
    try:
        conn.execute("SELECT Surname FROM NameTable ORDER BY Surname COLLATE RMNOCASE").fetchall()
        rm_ok = True
    except sqlite3.Error:
        rm_ok = False
    try:
        conn.execute("DELETE FROM PersonTable")
        write_blocked = False
    except sqlite3.Error:
        write_blocked = True
    conn.close()
    check(rm_ok, "RMNOCASE collation registered (no 'no such collation sequence')")
    check(write_blocked, "writes are refused on the read-only connection")
    bad_text = tmp / "x.rmtree"
    bad_text.write_bytes(b"0 HEAD\n1 CHAR UTF-8\n")
    corrupt = tmp / "corrupt.rmtree"
    corrupt.write_bytes(b"SQLite format 3\x00" + b"\x13\x37" * 600)
    other = tmp / "other.sqlite"
    oc = sqlite3.connect(str(other))
    oc.execute("CREATE TABLE notes (id INTEGER, body TEXT)")
    oc.commit()
    oc.close()
    msgs = {}
    for name, path in (("text", bad_text), ("corrupt", corrupt), ("other", other)):
        try:
            prm.parse_rmtree(path)
            msgs[name] = None
        except prm.RmtreeError as exc:
            msgs[name] = str(exc)
    check(all(msgs.values()) and "isn't a RootsMagic database" in msgs["text"] and "damaged" in msgs["corrupt"]
          and "doesn't look like a RootsMagic tree" in msgs["other"],
          f"non-SQLite, corrupt and non-RootsMagic SQLite files -> friendly errors ({list(msgs.values())})")
    big = prm.MAX_RMTREE_BYTES
    prm.MAX_RMTREE_BYTES = 1024
    try:
        prm.parse_rmtree(fx)
        capped = False
    except prm.RmtreeError as exc:
        capped = "larger than" in str(exc)
    finally:
        prm.MAX_RMTREE_BYTES = big
    check(capped, "file size cap enforced")
    t2 = prm.parse_rmtree_bytes(fx.read_bytes(), max_generations=2)
    check(t2["meta"]["rootId"] == "@I1@" and not list(Path(tempfile.gettempdir()).glob("lc-rmtree-*.rmtree")),
          "parse_rmtree_bytes uses a private temp file and deletes it")
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)


def test_place_health() -> None:
    print("\n[3] Place Health classification", flush=True)
    cases = {
        "Provo": "one level",
        "Provo, UT": "state abbreviation",
        "Boston, Suffolk, Massachusetts, USA": "country",
        "Sanpete Co., Utah, United States": "abbreviation",
        "near Omby, Utah Territory, United States": "uncertain",
        "of Bristol, England": "uncertain",
        "prob. Ephraim, Sanpete, Utah, United States": "uncertain",
        "Fairview, Sanpete Twp, Utah, United States": "abbreviation",
        "Provo, Utah": "No country",
    }
    for place, want in cases.items():
        reason = ph.unstandardized_reason(place) or ""
        check(want.lower() in reason.lower(), f"{place!r} -> unstandardized ({reason[:45]}…)")
    for good in ("Salt Lake City, Salt Lake, Utah, United States", "St. Louis, Missouri, United States", "England",
                 "Copenhagen, Denmark"):
        check(ph.unstandardized_reason(good) is None, f"{good!r} looks standard")
    check(ph.fs_person_url("kwzx-dpl") == "https://www.familysearch.org/tree/person/details/KWZX-DPL"
          and ph.fs_person_url("@I1@") is None and ph.fs_person_url("12345") is None, "deep links only for real FamilySearch IDs")

    loc = lambda place, lat=40.0: {"place": place, "year": 1900, "date": "1900", "lat": lat, "lon": -111.0}  # noqa: E731
    people = [
        {"id": "a", "name": "A", "fsftid": "KWZX-DPL", "generation": 1, "birth": loc("Provo, UT"),
         "death": loc("Atlantis Nowhereville", None), "burial": None},
        {"id": "b", "name": "B", "fsftid": None, "generation": 2, "birth": None,
         "death": loc("Ogden, Weber, Utah, United States"), "burial": {"place": None, "year": 1950, "date": "1950"}},
        {"id": "c", "name": "C", "fsftid": "KWZW-543", "generation": 2,
         "birth": {**loc("Fairview, Sanpete, Utah, United States"), "standardized": False},
         "death": loc("Fairview, Sanpete, Utah, United States"), "burial": None},
        {"id": "d", "name": "D", "generation": 3, "birth": loc("Fairview, Sanpete, Utah, United States"),
         "death": None, "burial": None},
        {"id": "e", "name": "E", "generation": 3, "living": True, "birth": None, "death": None, "burial": None},
    ]
    lookup = {
        "Fairview, Sanpete, Utah, United States": {"lat": 1, "lon": 1, "resolved_query": "Utah, United States", "source": "nominatim"},
        "Ogden, Weber, Utah, United States": {"lat": 1, "lon": 1, "resolved_query": "Ogden, Weber, Utah, United States", "source": "nominatim"},
    }
    res = ph.audit(people, lookup, mapped_ids={"a", "b", "c", "d"})
    by = lambda pid: [(i["category"], i["eventType"]) for i in res["issues"] if i["personId"] == pid]  # noqa: E731
    check(("unstandardized", "birth") in by("a") and ("ambiguous", "death") in by("a"), f"A: abbreviation + unlocated {by('a')}")
    check(("missing", "birth") in by("b") and ("missing", "burial") in by("b"), f"B: missing birth + burial place {by('b')}")
    check(("ambiguous", "birth") in by("c"), f"C: approximate match (locality dropped) wins over FS-unstandardized {by('c')}")
    check(("missing", "death") in by("d"), f"D: no death/burial place {by('d')}")
    check(not by("e") and res["peopleAudited"] == 4, "living people are never audited")
    a_issue = next(i for i in res["issues"] if i["personId"] == "a")
    check(a_issue["editUrl"].endswith("/KWZX-DPL") and a_issue["fsId"] == "KWZX-DPL" and a_issue["mapped"] is True,
          "issue carries fsId, editUrl and mapped flag")
    b_issue = next(i for i in res["issues"] if i["personId"] == "b")
    check(b_issue["editUrl"] is None and "genealogy software" in b_issue["fixHint"], "no FS ID -> fix-in-your-software hint")
    c = res["counts"]
    check(c["total"] == len(res["issues"]) == c["missing"] + c["unstandardized"] + c["ambiguous"], f"counts add up {c}")
    std = ph.audit([{"id": "s", "name": "S", "birth": {**loc("Mantua, Box Elder, Utah, United States"), "standardized": False},
                     "death": loc("Mantua, Box Elder, Utah, United States"), "burial": None}], {})
    check([(i["category"], i["eventType"]) for i in std["issues"]] == [("unstandardized", "birth")]
          and "FamilySearch has no standardized place" in std["issues"][0]["hint"],
          "FamilySearch place without place.normalized -> unstandardized")


class GeoMock(BaseHTTPRequestHandler):
    fail_primary = 0
    calls: list[str] = []

    def log_message(self, *a):  # noqa: D401
        pass

    def _json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        GeoMock.calls.append(u.path)
        GeoMock.last_ua = self.headers.get("User-Agent")
        if u.path == "/nominatim":
            if GeoMock.fail_primary > 0:
                GeoMock.fail_primary -= 1
                return self._json({"error": "blocked"}, 429)
            return self._json([{"lat": "40.2", "lon": "-111.6", "display_name": "Provo, Utah County, Utah, United States"}])
        if u.path == "/locationiq":
            if q.get("key") != "LIQ-KEY":
                return self._json({"error": "Invalid key"}, 401)
            if "Nowhere" in q.get("q", ""):
                return self._json({"error": "Unable to geocode"}, 404)
            return self._json([{"lat": "51.5", "lon": "-0.12", "display_name": "London, England, United Kingdom"}])
        if u.path == "/mapbox":
            ok = q.get("access_token") == "MB-TOKEN" and q.get("permanent") == "true"
            return self._json({"features": [{"geometry": {"coordinates": [12.57, 55.68]},
                                             "properties": {"full_address": "Copenhagen, Denmark"}}]} if ok else {"features": []})
        if u.path == "/geoapify":
            return self._json({"results": [{"lat": 59.33, "lon": 18.07, "formatted": "Stockholm, Sweden"}]}
                              if q.get("apiKey") == "GA-KEY" else {"results": []})
        if u.path == "/openmeteo":
            return self._json({"results": [
                {"name": "Provo", "latitude": 40.23, "longitude": -111.66, "admin1": "Utah", "country": "United States"},
                {"name": "Provo", "latitude": 1.0, "longitude": 1.0, "admin1": "Elsewhere", "country": "Nowhere"}]})
        return self._json({}, 404)


def test_geocoders() -> None:
    print("\n[4] swappable geocoder providers", flush=True)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), GeoMock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        check({"nominatim", "open-meteo", "locationiq", "mapbox", "geoapify"} <= set(gp.PROVIDERS), "registry lists all providers")
        try:
            gp.create_provider("bogus")
            check(False, "unknown provider rejected")
        except ValueError as exc:
            check("Unknown geocode provider" in str(exc), "unknown provider rejected with the list of choices")
        try:
            os.environ.pop("MAPBOX_ACCESS_TOKEN", None)
            gp.create_provider("mapbox")
            check(False, "mapbox without token rejected")
        except ValueError as exc:
            check("MAPBOX_ACCESS_TOKEN" in str(exc), "commercial provider without its API key -> clear config error")
        check(gp.create_provider("none") is None and gp.create_provider("") is None, "'none' disables a slot")

        p, f = gp.providers_from_env({})
        check(isinstance(p, gp.NominatimProvider) and isinstance(f, gp.OpenMeteoProvider), "default: Nominatim -> Open-Meteo fallback")
        p, f = gp.providers_from_env({"GEOCODE_PROVIDER": "geoapify", "GEOAPIFY_API_KEY": "x", "GEOCODE_FALLBACK_PROVIDER": "none"})
        check(isinstance(p, gp.GeoapifyProvider) and f is None, "GEOCODE_PROVIDER=geoapify, fallback none")
        p, f = gp.providers_from_env({"ANCESTRY_MAP_GEOCODE_FALLBACK": "0"})
        check(isinstance(p, gp.NominatimProvider) and f is None, "ANCESTRY_MAP_GEOCODE_FALLBACK=0 still disables the fallback")
        old = os.environ.pop("LOCATIONIQ_API_KEY", None)
        p, f = gp.providers_from_env({"GEOCODE_PROVIDER": "locationiq"})
        check(isinstance(p, gp.OpenMeteoProvider) and f is None, "misconfigured primary is skipped; the fallback keeps maps working")
        if old:
            os.environ["LOCATIONIQ_API_KEY"] = old
        check(gp.OpenMeteoProvider.commercial_ok is False and gp.MapboxProvider.commercial_ok, "Open-Meteo marked non-commercial")

        nom = gp.NominatimProvider(url=base + "/nominatim", user_agent="AncestryMap/1.0 (+https://example.test; ops@example.test)")
        nom.min_interval = 0
        r = nom.search("Provo, Utah, United States")
        check(r and r["source"] == "nominatim" and abs(r["lat"] - 40.2) < 1e-6 and GeoMock.last_ua.startswith("AncestryMap/1.0 (+"),
              "Nominatim adapter parses results and sends the identifying User-Agent")
        liq = gp.LocationIQProvider(api_key="LIQ-KEY", url=base + "/locationiq")
        liq.min_interval = 0
        check((liq.search("London, England") or {}).get("source") == "locationiq", "LocationIQ adapter (Nominatim-compatible)")
        check(liq.search("Nowhere Land") is None, "LocationIQ 404 = no result (not an error)")
        mb = gp.MapboxProvider(api_key="MB-TOKEN", url=base + "/mapbox")
        r = mb.search("Copenhagen, Denmark")
        check(r and abs(r["lat"] - 55.68) < 1e-6 and abs(r["lon"] - 12.57) < 1e-6, "Mapbox v6 adapter (lon/lat order, permanent=true)")
        ga = gp.GeoapifyProvider(api_key="GA-KEY", url=base + "/geoapify")
        check((ga.search("Stockholm, Sweden") or {}).get("display_name") == "Stockholm, Sweden", "Geoapify adapter")
        # Geoapify free plan: ~4 req/s throttle (shared across processes) + daily credit guard
        import tempfile, time as _time
        check(ga.min_interval >= 0.25 and ga.shared_throttle, "Geoapify throttled to <= 4 requests/second, machine-wide")
        t0 = _time.monotonic(); [ga._throttle() for _ in range(3)]; dt = _time.monotonic() - t0
        check(dt >= 0.45, f"3 Geoapify requests are spaced >= 0.5 s ({dt:.2f} s)")
        usage = Path(tempfile.mkdtemp(prefix="lc-geo-")) / "usage.json"
        guard = gp.DailyCreditGuard(usage, cap=2)
        first = [guard.try_consume() for _ in range(3)]
        again = gp.DailyCreditGuard(usage, cap=2)
        check(first == [True, True, False] and not again.try_consume() and again.used_today() == 2,
              "daily credit guard: allows up to the cap, then refuses; persisted across instances")
        usage.write_text(json.dumps({"date": "2000-01-01", "count": 999}))
        check(gp.DailyCreditGuard(usage, cap=2).try_consume(), "daily credit guard resets on a new UTC day")
        os.environ["GEOAPIFY_DAILY_CAP"] = "7"
        check(gp.DailyCreditGuard(usage).cap == 7, "GEOAPIFY_DAILY_CAP configures the cap")
        os.environ.pop("GEOAPIFY_DAILY_CAP", None)
        check(gp.DailyCreditGuard(usage).cap == 2850, "default daily cap 2,850 (margin under the 3,000-credit free plan)")
        gb = gp.GeoapifyProvider(api_key="GA-KEY", url=base + "/geoapify")
        gb.daily = gp.DailyCreditGuard(usage, cap=0)
        try:
            gb.search("Stockholm, Sweden")
            check(False, "capped Geoapify raises")
        except gp.ProviderError as exc:
            check("daily" in str(exc) and "GA-KEY" not in str(exc), "at the daily cap Geoapify raises a key-free error (-> fallback geocoder)")
        capped = gp.GeocoderClient(True, primary=gb, fallback=gp.OpenMeteoProvider(url=base + "/openmeteo"), use_env=False)
        r = capped.search("Provo, Utah, United States")
        check(r and r["source"] == "open-meteo", "daily cap reached -> fallback provider answers")
        p2, f2 = gp.providers_from_env({"GEOCODE_PROVIDER": "geoapify", "GEOAPIFY_API_KEY": "x"})
        check(isinstance(p2, gp.GeoapifyProvider) and isinstance(f2, gp.OpenMeteoProvider), "GEOCODE_PROVIDER=geoapify -> Geoapify primary, Open-Meteo fallback")
        cache_src = (Path(__file__).resolve().parent / "geocode_places.py").read_text(encoding="utf-8")
        hit_body = cache_src[cache_src.index("def cache_hit"):cache_src.index("def cache_hit") + 900]
        check(not any(w in hit_body for w in ("ttl", "expires", "max_age")), "place cache has no TTL: cached geocodes (incl. Geoapify) never expire")
        # attribution
        tiles_js = (Path(__file__).resolve().parent.parent / "web" / "tiles.js").read_text(encoding="utf-8")
        app_js = (Path(__file__).resolve().parent.parent / "web" / "app.js").read_text(encoding="utf-8")
        check("GEOCODE_ATTRIBUTION" in tiles_js and 'https://www.geoapify.com/' in tiles_js and 'https://openmaptiles.org/' in tiles_js
              and 'https://www.openstreetmap.org/copyright' in tiles_js and "Powered by <a" in tiles_js,
              "tiles.js carries 'Powered by Geoapify | © OpenMapTiles © OpenStreetMap contributors' with the three links")
        css = (Path(__file__).resolve().parent.parent / "web" / "styles.css").read_text(encoding="utf-8")
        check("addGeocodeAttribution" in app_js and "attributionControl.addAttribution" in app_js
              and 'span.id = "geocode-credit"' in app_js and ".geocode-credit { display: inline; }" in css,
              "app.js adds the Geoapify geocoding credit to Leaflet's attribution control (desktop) and the footer legal line (phones)")
        import build_ancestry_map as bam
        ro = bam.render_standalone({"people": [], "markers": [], "edges": [], "meta": {}, "yearBounds": {"min": 1900, "max": 2000}}, read_only=True)
        check("GEOCODE_ATTRIBUTION" in ro and "openmaptiles.org" in ro and "addGeocodeAttribution" in ro,
              "frozen/standalone read-only builder embeds the Geoapify attribution going forward")
        om = gp.OpenMeteoProvider(url=base + "/openmeteo")
        r = om.search("Provo, Utah, United States")
        check(r and abs(r["lat"] - 40.23) < 1e-6 and r["source"] == "open-meteo", "Open-Meteo adapter picks the region that matches")
        bad = gp.LocationIQProvider(api_key="WRONG", url=base + "/locationiq")
        bad.min_interval = 0
        try:
            bad.search("London")
            check(False, "auth error raised")
        except gp.ProviderError as exc:
            check("WRONG" not in str(exc) and "401" in str(exc), f"provider errors never echo the API key ({exc})")

        GeoMock.fail_primary = 5
        GeoMock.calls.clear()
        client = gp.GeocoderClient(True, primary=nom, fallback=om, use_env=False)
        results = [client.search("Provo, Utah, United States") for _ in range(4)]
        check(all(r and r["source"] == "open-meteo" for r in results), "primary failing -> fallback answers")
        check(GeoMock.calls.count("/nominatim") == 2, f"after 2 consecutive errors the primary is skipped ({GeoMock.calls.count('/nominatim')} primary calls)")
        GeoMock.fail_primary = 0
        client2 = gp.GeocoderClient(True, primary=nom, fallback=om, use_env=False)
        check((client2.search("Provo, Utah, United States") or {}).get("source") == "nominatim", "healthy primary is used first")
        check("OpenStreetMap Nominatim" in client2.label and "Open-Meteo" in client2.label, f"client label: {client2.label}")
        check(gp.GeocoderClient(False).search("x") is None and gp.NominatimClient is gp.GeocoderClient, "offline mode + backwards-compatible name")
        ua = gp.default_user_agent()
        check(ua == "LineageCompass/1.0 (+https://lineagecompass.com; support@lineagecompass.com)" or bool(os.environ.get("NOMINATIM_USER_AGENT")),
              f"default User-Agent identifies Lineage Compass with a contact ({ua})")
    finally:
        srv.shutdown()


def test_markdown() -> None:
    print("\n[5] legal page Markdown rendering", flush=True)
    md = "# Title\n\n> **DRAFT** note\n\n| A | B |\n|---|---|\n| 1 | <b>x</b> |\n\n- one **bold**\n- two [link](https://example.com)\n\n**[ENG]** internal\n\nText [ENG: secret] end.\n\n---\n### Open items (delete before publishing)\n1. hidden\n"
    out = md_render.legal_page("T", md)
    check("<h1" in out and "<table>" in out and "<ul>" in out and "<blockquote>" in out, "headings, tables, lists, quotes")
    check("&lt;b&gt;x&lt;/b&gt;" in out and "<b>x</b>" not in out, "raw HTML in the Markdown is escaped")
    check('href="https://example.com"' in out and "noopener" in out, "links open safely in a new tab")
    check("internal" not in out and "secret" not in out and "hidden" not in out and "Text end." in out,
          "[ENG] notes and the 'delete before publishing' section are stripped")
    check('href="/privacy"' in out and 'href="/terms"' in out and 'href="/"' in out, "page links back to the app and both policies")


def test_partial_maps() -> None:
    print("\n[4b] progressive (partial) maps while places are located", flush=True)
    import contextlib
    import io
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="lc-partial-"))
    fx = rmtree_fixture.make_deep_rmtree(tmp / "deep.rmtree")
    tree = prm.parse_rmtree(fx, max_generations=6)
    # keep this test offline: the tree's own coordinates are ignored so every place goes through the fake client
    tree.pop("placeCoords", None)
    parsed = tmp / "parsed.json"
    parsed.write_text(json.dumps(tree), encoding="utf-8")
    order = gp.prioritize_places(tree, gp.collect_places(tree))
    gens = {}
    for person in tree["people"]:
        for key in ("birth", "death", "burial"):
            place = gp.normalize_place((person.get(key) or {}).get("place"))
            if place:
                gens[place] = min(gens.get(place, 99), person.get("generation") if isinstance(person.get("generation"), int) else 99)
    check([gens[x] for x in order] == sorted(gens[x] for x in order), "places are geocoded nearest generation first")

    class FakeClient:
        enabled = True
        label = "fake"
        queries = 0

        def __init__(self, *a, **k) -> None:
            pass

        def search(self, query: str):
            FakeClient.queries += 1
            return {"lat": 40.0 + len(query) % 7, "lon": -111.0, "display_name": query, "source": "fake"}

    real_client, real_interval = gp.GeocoderClient, gp.PARTIAL_INTERVAL_SECONDS
    gp.GeocoderClient, gp.PARTIAL_INTERVAL_SECONDS = FakeClient, 0
    out, partial = tmp / "map.json", tmp / "partial.json"
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            code = gp.main(["--input", str(parsed), "--output", str(out), "--cache", str(tmp / "cache.json"),
                            "--sample-cache", str(tmp / "none.json"), "--partial-output", str(partial)])
    finally:
        gp.GeocoderClient, gp.PARTIAL_INTERVAL_SECONDS = real_client, real_interval
    final = json.loads(out.read_text(encoding="utf-8"))
    part = json.loads(partial.read_text(encoding="utf-8"))
    check(code == 0 and "PARTIAL: 1" in buf.getvalue(), "geocode_places announces PARTIAL checkpoints on stdout")
    check(part["meta"].get("partial") is True and 0 < part["meta"]["partialPlacesDone"] < part["meta"]["partialPlacesTotal"],
          f"partial map is marked partial ({part['meta'].get('partialPlacesDone')}/{part['meta'].get('partialPlacesTotal')})")
    check(0 < len(part["markers"]) < len(final["markers"]) and not final["meta"].get("partial"),
          f"partial map holds fewer markers than the final one ({len(part['markers'])} < {len(final['markers'])})")
    check((tmp / "cache.json").exists(), "lookups are saved to the shared cache at each checkpoint and at the end")
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    test_living()
    test_exclusion()
    test_root_anchor_and_branches()
    test_rmtree()
    test_place_health()
    test_geocoders()
    test_partial_maps()
    test_markdown()
    passed = sum(RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())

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
    tree = pg.parse_gedcom_text(ged, "t.ged", "@I1@", 3)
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


def main() -> int:
    test_living()
    test_exclusion()
    test_place_health()
    test_geocoders()
    test_markdown()
    passed = sum(RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())

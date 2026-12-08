#!/usr/bin/env python3
"""Build the interactive ancestry map for ANY FamilySearch person ID(s).

    python3 scripts/build_ancestry_map.py --ids KWZX-DPL
    python3 scripts/build_ancestry_map.py --ids KWZX-DPL,KWZX-DP5,KWZW-543,KWZW-547 --standalone
    python3 scripts/build_ancestry_map.py --ids K2V7-DV3 --generations 2 --refresh

Pipeline
  1. Walk the ancestry of each starting person. Person records come from the
     persistent cache data/person_cache.json (pre-seeded from
     data/familysearch_extracted.json); anything not cached is fetched live
     from FamilySearch through the already signed-in Chromium on this box
     (Chrome DevTools Protocol - see familysearch_live.py / cdp_client.py).
     No passwords or cookies are read, printed or stored.
  2. Geocode places with scripts/geocode_places.py (data/geocode_cache.json,
     OpenStreetMap Nominatim for new places, FamilySearch coordinates as a
     last-resort fallback).
  3. Write web/data/ancestry_map_data.json (same schema the map UI loads) and,
     with --standalone, ancestry_map_standalone.html.

--source auto|oauth|browser
                   oauth   = official FamilySearch API with the signed-in user's own
                             OAuth token (connect in the map UI); private per-user
                             cache data/cache_<hash>.json.
                   browser = this machine's signed-in Chromium (developer fallback);
                             cache data/person_cache.json.
                   auto    = oauth when signed in, otherwise browser if available.

--generations N  = N generations in total, counting the starting person(s) as
                   Gen 0:  Gen 0 .. Gen N-1.   (default 6 = Gen 0..5: you, parents,
                   grandparents, great-, 2nd great- and 3rd great-grandparents,
                   i.e. five ancestor generations above you. The web UI says
                   "5 ancestor gens (to 3rd great-grandparents)" for N=6.)
                   Starting from the four grandparents with N=4 gives their
                   Gen 0..3 = 4 + 8 + 16 + 32 = 60 ancestors.

Generation labels (--scheme auto|starting|grandparents)
  starting     Gen 0 Starting person, 1 Parents, 2 Grandparents,
               3 Great-grandparents, 4 2x Great-grandparents, 5 3x ...
  grandparents Gen 0 Grandparents, 1 Great-grandparents,
               2 2x Great-grandparents, 3 3x Great-grandparents ...
  auto         (default) 'grandparents' only when --ids is exactly the four
               grandparent IDs KWZX-DPL, KWZX-DP5, KWZW-543, KWZW-547;
               otherwise 'starting'.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import geocode_places  # noqa: E402
import brand  # noqa: E402
from import_familysearch_json import clean_place, import_familysearch  # noqa: E402
from parse_gedcom import annotate_living, exclude_living  # noqa: E402

GRANDPARENT_IDS = ["KWZX-DPL", "KWZX-DP5", "KWZW-543", "KWZW-547"]
ID_RE = re.compile(r"^[A-Z0-9]{4}-[A-Z0-9]{3,4}$")
MAX_GENERATIONS = 10
BATCH_SIZE = 12

import os  # noqa: E402

# Paths can be redirected with env vars (used by the automated tests so they never
# touch the real caches or the map that is currently loaded).
DATA_DIR = Path(os.environ.get("ANCESTRY_MAP_DATA_DIR") or PROJECT_ROOT / "data")
SEED_PATH = PROJECT_ROOT / "data" / "familysearch_extracted.json"
CACHE_PATH = DATA_DIR / "person_cache.json"  # browser-mode cache (seeded)
GEOCODE_CACHE_PATH = Path(os.environ.get("ANCESTRY_MAP_GEOCODE_CACHE") or PROJECT_ROOT / "data" / "geocode_cache.json")
PARSED_PATH = DATA_DIR / "parsed_tree.json"
DEFAULT_OUTPUT = Path(os.environ.get("ANCESTRY_MAP_OUTPUT") or PROJECT_ROOT / "web" / "data" / "ancestry_map_data.json")
STANDALONE_PATH = Path(os.environ.get("ANCESTRY_MAP_STANDALONE") or PROJECT_ROOT / "ancestry_map_standalone.html")
EXIT_AUTH = 3  # exit code when the OAuth token is missing/expired


def user_cache_path(cache_key: str) -> Path:
    """Private OAuth person cache per FamilySearch user (data/cache_<hash>.json)."""
    safe = re.sub(r"[^a-f0-9]", "", cache_key.lower())[:32] or "anonymous"
    return DATA_DIR / f"cache_{safe}.json"


def log(message: str) -> None:
    print(message, flush=True)


def progress(message: str) -> None:
    """Progress lines are shown live by the map UI (scripts/serve_map.py)."""
    print(f"PROGRESS: {message}", flush=True)


# --------------------------------------------------------------------------- ids


def parse_ids(value: str | list[str]) -> list[str]:
    parts = value if isinstance(value, list) else re.split(r"[,\s;]+", value or "")
    ids: list[str] = []
    for part in parts:
        pid = str(part).strip().upper()
        if not pid:
            continue
        if not ID_RE.match(pid):
            raise ValueError(
                f"'{part}' is not a valid FamilySearch person ID "
                "(expected something like KWZX-DPL: 4 letters/digits, a hyphen, 3-4 letters/digits)."
            )
        if pid not in ids:
            ids.append(pid)
    if not ids:
        raise ValueError("Enter at least one FamilySearch person ID.")
    return ids


def resolve_scheme(scheme: str, ids: list[str]) -> str:
    scheme = (scheme or "auto").lower()
    if scheme in {"grandparent", "grandparents"}:
        return "grandparents"
    if scheme in {"starting", "starting_person", "start"}:
        return "starting_person"
    return "grandparents" if set(ids) == set(GRANDPARENT_IDS) else "starting_person"


# ------------------------------------------------------------------------- cache


def load_json(path: Path, default: Any) -> Any:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return default


def load_person_cache(path: Path | None = None, seed: bool = True) -> dict[str, dict[str, Any]]:
    """Load a person cache. The browser-mode cache is seeded from familysearch_extracted.json;
    per-user OAuth caches are never seeded or shared."""
    path = path or CACHE_PATH
    cache = load_json(path, {}).get("people", {}) if path.exists() else {}
    seeded = 0
    if seed and SEED_PATH.exists():
        for raw in load_json(SEED_PATH, []):
            pid = (raw.get("id") or "").strip()
            if pid and pid not in cache:
                record = {k: raw.get(k) for k in (
                    "id", "name", "sex", "birth_date", "birth_place", "christening_date",
                    "christening_place", "death_date", "death_place", "burial_date",
                    "burial_place", "father_name", "father_id", "mother_name", "mother_id")}
                record["source"] = "seed"
                record["seedSide"] = raw.get("side")
                cache[pid] = record
                seeded += 1
    if seeded:
        save_person_cache(cache, path)
        log(f"Seeded person cache with {seeded} people from {SEED_PATH.name}")
    return cache


def save_person_cache(cache: dict[str, dict[str, Any]], path: Path | None = None) -> None:
    path = path or CACHE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "people": dict(sorted(cache.items())),
    }
    tmp = path.with_suffix(".json.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, indent=1, ensure_ascii=False) + "\n")
    tmp.replace(path)


# -------------------------------------------------------------------------- walk


def walk_ancestry(
    start_ids: list[str],
    generations: int,
    refresh: bool,
    cache: dict[str, dict[str, Any]],
    port: int | None = None,
    oauth: dict[str, Any] | None = None,
    cache_path: Path | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """Breadth-first walk. Returns ({id: record + generation/side}, stats).

    oauth = {"token": ..., "api_base": ...} selects the official FamilySearch API
    (one /platform/tree/ancestry call returns many generations at once); otherwise
    the local signed-in browser fetcher is used.
    """
    stats = {"live": 0, "cached": 0}
    fetcher = None
    fetched_this_run: set[str] = set()
    single_root = len(start_ids) == 1
    grandparent_sides = {
        pid: (cache.get(pid) or {}).get("seedSide") for pid in start_ids
    } if set(start_ids) == set(GRANDPARENT_IDS) else {}

    included: dict[str, dict[str, Any]] = {}
    level: list[tuple[str, str | None]] = [(pid, grandparent_sides.get(pid)) for pid in start_ids]

    try:
        for depth in range(generations):
            level = [(pid, side) for pid, side in level if pid not in included]
            if not level:
                break
            need = [
                pid for pid, _ in level
                if pid not in cache
                or (refresh and pid not in fetched_this_run)
                or (cache[pid].get("parentsKnown") is False and depth + 1 < generations
                    and pid not in fetched_this_run)
            ]
            need = list(dict.fromkeys(need))
            if need:
                if fetcher is None and oauth:
                    from familysearch_oauth import OAuthFetcher

                    progress("Reading from the FamilySearch API with your signed-in account…")
                    fetcher = OAuthFetcher(oauth["token"], oauth["api_base"], log=progress)
                elif fetcher is None:
                    from familysearch_live import LiveFetcher

                    progress("Connecting to the signed-in FamilySearch browser session…")
                    fetcher = LiveFetcher(port=port)
                    fetcher.__enter__()
                if oauth:
                    records = fetcher.fetch(need, generations - depth)
                    for pid, record in records.items():
                        if pid in fetched_this_run and cache.get(pid, {}).get("parentsKnown") and not record.get("parentsKnown"):
                            continue
                        cache[pid] = record
                        fetched_this_run.add(pid)
                    stats["live"] = len(fetched_this_run)
                    save_person_cache(cache, cache_path)
                    missing = [pid for pid in need if pid not in cache]
                    if missing:
                        raise RuntimeError(f"FamilySearch returned no data for {', '.join(missing)}")
                    need = []
                for i in range(0, len(need), BATCH_SIZE):
                    batch = need[i : i + BATCH_SIZE]
                    progress(
                        f"Fetching generation {depth} from FamilySearch "
                        f"({min(i + len(batch), len(need))}/{len(need)})…"
                    )
                    records = fetcher.fetch(batch)
                    for pid, record in records.items():
                        previous = cache.get(pid) or {}
                        if previous.get("seedSide"):
                            record["seedSide"] = previous["seedSide"]
                        cache[pid] = record
                        fetched_this_run.add(pid)
                        stats["live"] += 1
                    save_person_cache(cache, cache_path)
            else:
                progress(f"Generation {depth}: {len(level)} people from cache")
            next_level: list[tuple[str, str | None]] = []
            for pid, side in level:
                record = dict(cache[pid])
                record["generation"] = depth
                record["side"] = side
                included[pid] = record
                if pid not in fetched_this_run:
                    stats["cached"] += 1
                if depth + 1 >= generations:
                    continue
                for key, parent_side in (("father_id", "paternal"), ("mother_id", "maternal")):
                    parent_id = (record.get(key) or "").strip()
                    if not parent_id or parent_id in included:
                        continue
                    if single_root and depth == 0:
                        next_level.append((parent_id, parent_side))
                    else:
                        next_level.append((parent_id, side))
            level = next_level
    finally:
        if fetcher is not None:
            fetcher.__exit__(None, None, None)
    return included, stats


# ------------------------------------------------------------------------- build


def fs_geo_fallback(records: dict[str, dict[str, Any]], ungeocoded: list[str]) -> int:
    """Add FamilySearch's own coordinates to the geocode cache for places Nominatim missed."""
    lookup: dict[str, list[float]] = {}
    for record in records.values():
        for place, coords in (record.get("geo") or {}).items():
            cleaned = clean_place(place)
            if cleaned and cleaned not in lookup:
                lookup[cleaned] = coords
    cache: dict[str, Any] = {}
    added = 0
    for place in ungeocoded:
        coords = lookup.get(place)
        if coords:
            cache[place] = {
                "lat": coords[0], "lon": coords[1],
                "display_name": place, "resolved_query": place, "source": "familysearch",
            }
            added += 1
    if added:
        geocode_places.save_cache_merged(GEOCODE_CACHE_PATH, cache)
    return added


class AuthRequired(RuntimeError):
    """No usable FamilySearch OAuth session (or it expired)."""


def resolve_source(source: str, port: int | None = None) -> tuple[str, dict[str, Any] | None]:
    """Pick 'oauth' or 'browser'.

    oauth token: $FAMILYSEARCH_ACCESS_TOKEN (set by serve_map.py, never on the command
    line) or the saved session in ~/.ancestry-map/session.json.
    """
    source = (source or "auto").lower()
    oauth = None
    if source in ("auto", "oauth"):
        import familysearch_oauth as fso

        token = os.environ.get("FAMILYSEARCH_ACCESS_TOKEN")
        session = None if token else fso.load_saved_session()
        if token or session:
            cfg = fso.load_config()
            api_base = (os.environ.get("FAMILYSEARCH_API_BASE") or (session or {}).get("api_base") or cfg["api_base"])
            env = (session or {}).get("env") or cfg["env"]
            cache_key = os.environ.get("ANCESTRY_MAP_USER_KEY") or (session or {}).get("cacheKey")
            token = token or session["access_token"]
            if not cache_key:
                try:
                    user = fso.fetch_current_user(token, api_base)
                except fso.AuthExpiredError as exc:
                    raise AuthRequired(str(exc)) from exc
                cache_key = fso.user_cache_key(env, user["id"] or user.get("personId") or "")
            oauth = {"token": token, "api_base": api_base, "env": env, "cache_key": cache_key}
            return "oauth", oauth
        if source == "oauth":
            raise AuthRequired(
                "Not signed in to FamilySearch. Start python3 scripts/serve_map.py and click "
                "'Connect FamilySearch Account' (or use --source browser on a machine with a signed-in browser)."
            )
    from cdp_client import browser_available

    if browser_available(port):
        return "browser", None
    if source == "browser":
        raise RuntimeError("No signed-in Chromium with remote debugging was found for --source browser.")
    raise AuthRequired(
        "Not signed in to FamilySearch. Click 'Connect FamilySearch Account' in the map "
        "(python3 scripts/serve_map.py), then build again."
    )


def build(
    ids: list[str],
    generations: int,
    refresh: bool = False,
    output: Path = DEFAULT_OUTPUT,
    standalone: bool = False,
    scheme: str = "auto",
    port: int | None = None,
    no_network_geocode: bool = False,
    source: str = "auto",
    exclude_living_people: bool = True,
    include_root_birthplace: bool = True,
) -> dict[str, Any]:
    started = time.time()
    scheme_resolved = resolve_scheme(scheme, ids)
    mode, oauth = resolve_source(source, port)
    if mode == "oauth":
        cache_path = user_cache_path(oauth["cache_key"])
        progress(f"Using your FamilySearch account ({oauth['env']}) for {', '.join(ids)}…")
        cache = load_person_cache(cache_path, seed=False)
    else:
        cache_path = CACHE_PATH
        progress(f"Using the local signed-in browser session for {', '.join(ids)}…")
        cache = load_person_cache(cache_path, seed=True)
    included, stats = walk_ancestry(
        ids, generations, refresh, cache, port,
        oauth=oauth if mode == "oauth" else None, cache_path=cache_path,
    )
    missing_roots = [pid for pid in ids if pid not in included]
    if missing_roots:
        raise RuntimeError(f"Could not load starting person(s): {', '.join(missing_roots)}")
    progress(f"Collected {len(included)} people ({stats['live']} fetched live, {stats['cached']} from cache)")

    tree = import_familysearch(list(included.values()), cache_path)
    root_names = [included[pid]["name"] for pid in ids]
    # Privacy: decide who is living (FamilySearch flag first, then the shared heuristic).
    people_by_id = {p["id"]: p for p in tree["people"]}
    annotate_living(people_by_id, root_id=ids[0] if len(ids) == 1 else None)
    meta = tree["meta"]
    meta.update(
        {
            "source": "FamilySearch API (OAuth)" if mode == "oauth" else "FamilySearch (local browser session)",
            "dataSource": mode,
            "familySearchEnv": oauth["env"] if mode == "oauth" else "production",
            "sourceName": "FamilySearch",
            "rootId": ids[0] if len(ids) == 1 else None,
            "rootIds": ids,
            "startIds": ids,
            "rootNames": root_names,
            "requestedRootId": ids[0] if len(ids) == 1 else None,
            "maxGenerations": generations,
            "generationsRequested": generations,
            "generationScheme": scheme_resolved,
            "generationRange": f"Gen 0..{generations - 1}",
            "refresh": bool(refresh),
            "liveFetchedCount": stats["live"],
            "cachedCount": stats["cached"],
        }
    )
    if exclude_living_people:
        exclude_living(tree, keep_root_birthplace=include_root_birthplace)
        if meta.get("livingExcludedCount"):
            progress(f"Leaving out {meta['livingExcludedCount']} living people for privacy…")
    else:
        meta["livingExcludedCount"] = 0
    PARSED_PATH.parent.mkdir(parents=True, exist_ok=True)
    PARSED_PATH.write_text(json.dumps(tree, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    output = Path(output)
    if not output.is_absolute():
        output = (Path.cwd() / output).resolve()
    geo_args = [
        "--input", str(PARSED_PATH), "--output", str(output), "--cache", str(GEOCODE_CACHE_PATH),
    ]
    if no_network_geocode or os.environ.get("ANCESTRY_MAP_GEOCODE_OFFLINE") == "1":
        geo_args.append("--no-network")
    progress("Geocoding places (new places use OpenStreetMap Nominatim, 1 per second)…")
    geocode_places.main(geo_args)
    data = json.loads(output.read_text(encoding="utf-8"))
    ungeocoded = data["meta"].get("ungeocodedPlaces") or []
    if ungeocoded and fs_geo_fallback(included, ungeocoded):
        progress("Using FamilySearch coordinates for places Nominatim could not find…")
        geocode_places.main(geo_args)
        data = json.loads(output.read_text(encoding="utf-8"))
    data["meta"]["buildSeconds"] = round(time.time() - started, 1)
    output.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if standalone:
        progress("Writing ancestry_map_standalone.html…")
        write_standalone(data)

    meta = data["meta"]
    summary = (
        f"Built map for {', '.join(ids)} ({', '.join(root_names)}): {meta['personCount']} ancestors, "
        f"{meta['placeCount']} places ({meta['geocodedPlaceCount']} geocoded), "
        f"{meta['markerCount']} markers, {meta['edgeCount']} lines."
    )
    progress(summary)
    return data


def write_standalone(data: dict[str, Any], path: Path = STANDALONE_PATH) -> Path:
    """Inline CSS, JS and map JSON into one HTML file that works from file://."""
    path.write_text(render_standalone(data), encoding="utf-8")
    return path


def render_standalone(data: dict[str, Any], read_only: bool = False) -> str:
    """One self-contained HTML page for a map.

    read_only=True builds the frozen, shareable snapshot instead: just the map, the "You
    (birthplace)" star, birthplace pins, curved arcs, the reversed timeline, the Show lines
    switch and the legend. No upload, controls drawer, starting-person picker, Poster Studio,
    Place Health, download or clear-data UI (their markup, code and CSS are left out, which
    also keeps the page small), and it is marked noindex.
    """
    web = PROJECT_ROOT / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    css = (web / "styles.css").read_text(encoding="utf-8")
    js = (web / "app.js").read_text(encoding="utf-8")
    tiles_js = (web / "tiles.js").read_text(encoding="utf-8")
    if read_only:
        return _render_read_only(html, css, js, tiles_js, data)
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = html.replace("<head>", "<head>\n  <!-- " + brand.BRAND_NAME + " standalone map export (works offline from file://) -->", 1)
    html = html.replace("<title>{{BRAND}}", "<title>{{BRAND}} · Saved Map", 1)
    # The landing flow, funnel events and tracking hooks are for the website only, never a saved file.
    html = re.sub(r'\s*<script src="landing(?:-land)?\.js"[^>]*></script>', "", html)
    html = html.replace("<!-- @lc-tracking -->", "")
    html = html.replace('<link rel="stylesheet" href="styles.css">', "<style>\n" + css + "\n</style>")
    inline = (
        "<script>window.__ANCESTRY_MAP_DATA__ = " + payload + ";</script>\n"
        "<script>\n" + js.replace("</script", "<\\/script") + "\n</script>"
    )
    html = html.replace('<script src="tiles.js"></script>',
                        "<script>\n" + tiles_js.replace("</script", "<\\/script") + "\n</script>")
    html = html.replace('<script src="app.js"></script>', inline)
    html = html.replace("<!-- @brand-js -->", brand.brand_js(), 1)
    return brand.apply_brand(html)


# ---- read-only (frozen snapshot) support

RO_BLOCK = re.compile(r"(?:/\* @ro-skip-start \*/|<!-- @ro-skip-start -->).*?(?:/\* @ro-skip-end \*/|<!-- @ro-skip-end -->)", re.S)
READ_ONLY_TITLE = f"{brand.BRAND_NAME} · Family Map"
READ_ONLY_ROBOTS = '<meta name="robots" content="noindex, nofollow, noarchive">'


FS_ID_OK = re.compile(r"^[A-Z0-9]{4}-[A-Z0-9]{3,4}$")


def missing_info_audit(people: list[dict[str, Any]], pinned: set[str]) -> list[dict[str, Any]]:
    """Every (deceased) ancestor missing a plotted birthplace or a vital detail, birthplaces first.

    Each entry: {"personId", "name", "relationship", "generation", "missing": [...]} where missing holds
    "birth_place" (no located birthplace), "death_place", "death_date", "birth_date" in that priority order.
    The "You" star (a living person) is never audited."""
    order = {"birth_place": 0, "death_place": 1, "death_date": 2, "birth_date": 3}
    out = []
    for p in people:
        if p.get("isRootAnchor") or p.get("living"):
            continue
        birth = p.get("birth") or {}
        missing = []
        if p["id"] not in pinned:
            missing.append("birth_place")
        if not (p.get("death_place") or "").strip():
            missing.append("death_place")
        if not (p.get("death_date") or p.get("death_year")):
            missing.append("death_date")
        if not (birth.get("date") or birth.get("year")):
            missing.append("birth_date")
        if missing:
            out.append({"personId": p["id"], "name": p.get("name"), "relationship": p.get("relationship"),
                        "generation": p.get("generation"), "missing": missing})
    out.sort(key=lambda e: (min(order[m] for m in e["missing"]), e.get("generation") if e.get("generation") is not None else 99,
                            e.get("name") or ""))
    return out


def read_only_payload(data: dict[str, Any]) -> dict[str, Any]:
    """The few fields the read-only page draws, with neutral ids (no source-file ids). A deceased
    ancestor keeps their FamilySearch ID (the card links to their public record); living people never do."""
    people = [p for p in data.get("people") or [] if not p.get("living")]
    ids = {p["id"]: f"p{i}" for i, p in enumerate(people)}
    r4 = lambda v: round(float(v), 4)  # noqa: E731
    def birth(ev: dict[str, Any] | None) -> dict[str, Any] | None:
        if not ev:
            return None
        return {k: ev[k] for k in ("place", "year", "date") if ev.get(k) is not None}
    out_people = []
    for p in people:
        death = p.get("death") or {}
        q = {"id": ids[p["id"]], "name": p.get("name"), "generation": p.get("generation"),
             "generationLabel": p.get("generationLabel"), "birth": birth(p.get("birth")),
             "relationship": p.get("relationship"), "line": p.get("line"),
             "death_date": p.get("death_date", death.get("date")), "death_year": p.get("death_year", death.get("year")),
             "death_place": p.get("death_place", death.get("place")),
             "father_id": ids.get(p.get("father_id") or p.get("fatherId")),
             "mother_id": ids.get(p.get("mother_id") or p.get("motherId"))}
        if p.get("isRootAnchor"):
            q["isRootAnchor"] = True
        else:
            fs = str(p.get("fsftid") or "").strip().upper()
            if FS_ID_OK.match(fs):
                q["fsftid"] = fs
        out_people.append({k: v for k, v in q.items() if v is not None})
    markers = []
    for m in data.get("markers") or []:
        if m.get("personId") not in ids or (m.get("kind") or "birth") != "birth":
            continue
        q = {"id": "b:" + ids[m["personId"]], "personId": ids[m["personId"]], "kind": "birth",
             "lat": r4(m["lat"]), "lon": r4(m["lon"]), "place": m.get("place"), "year": m.get("year"),
             "name": m.get("name"), "generation": m.get("generation"), "generationLabel": m.get("generationLabel"),
             "relationship": m.get("relationship"), "line": m.get("line")}
        if m.get("anchor"):
            q["anchor"] = True
        markers.append({k: v for k, v in q.items() if v is not None})
    edges = []
    for e in data.get("edges") or []:
        if e.get("kind") == "life" or e.get("childId") not in ids or e.get("parentId") not in ids:
            continue
        q = {"id": f"l:{ids[e['childId']]}:{ids[e['parentId']]}", "kind": "lineage",
             "childId": ids[e["childId"]], "parentId": ids[e["parentId"]], "generation": e.get("generation"),
             "childName": e.get("childName"), "parentName": e.get("parentName"),
             "relationship": e.get("relationship"), "parent_role": e.get("parent_role"), "line": e.get("line"),
             "from": {"lat": r4(e["from"]["lat"]), "lon": r4(e["from"]["lon"])},
             "to": {"lat": r4(e["to"]["lat"]), "lon": r4(e["to"]["lon"])}}
        if e.get("bridged"):
            q["bridged"] = True
        if e.get("samePlace"):
            q["samePlace"] = True
        edges.append({k: v for k, v in q.items() if v is not None})
    meta = data.get("meta") or {}
    ancestors = [p for p in people if not p.get("isRootAnchor")]
    bounds = dict(data.get("yearBounds") or {})
    if markers and not any(m.get("anchor") for m in markers):
        # No "You" star (the starting person has no recorded birthplace): the slider's left end is the
        # latest plotted birth year rather than today, so the map never opens or replays empty.
        years = [m["year"] for m in markers if isinstance(m.get("year"), int)]
        if years:
            bounds["max"] = max(years)
    return {
        "isExampleData": False,
        "meta": {"generationScheme": meta.get("generationScheme") or "starting_person", "personCount": len(ancestors),
                 "livingExcludedCount": int(meta.get("livingExcludedCount") or 0), "rootAnchor": bool(meta.get("rootAnchor"))},
        "yearBounds": bounds, "generations": data.get("generations"),
        "people": out_people, "markers": markers, "edges": edges,
        "missingInfo": missing_info_audit(out_people, {m["personId"] for m in markers if not m.get("anchor")}),
    }


def _prune_css(css: str, kept_text: str, removed_html: str) -> str:
    """Drop CSS selectors that only style markup the read-only page no longer has; minify whitespace."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    names = lambda text: set(re.findall(r"(?<![\w-])(?:class|id)=\"([^\"]+)\"", text))  # noqa: E731
    removed = set()
    for grp in names(removed_html):
        removed.update(grp.split())
    word = lambda t: re.search(r"(?<![\w-])" + re.escape(t) + r"(?![\w-])", kept_text) is not None  # noqa: E731
    dead = {t for t in removed if not word(t)}

    def selector_dead(sel: str) -> bool:
        return any(re.search(r"[.#]" + re.escape(t) + r"(?![\w-])", sel) for t in dead)

    def walk(text: str) -> str:
        out, i, n = [], 0, len(text)
        while i < n:
            j = text.find("{", i)
            if j < 0:
                out.append(text[i:])
                break
            prelude, depth, k = text[i:j].strip(), 1, j + 1
            while k < n and depth:
                depth += (text[k] == "{") - (text[k] == "}")
                k += 1
            body = text[j + 1:k - 1]
            if prelude.startswith("@media") or prelude.startswith("@supports"):
                inner = walk(body)
                if inner.strip():
                    out.append(prelude + "{" + inner + "}")
            elif prelude.startswith("@"):
                out.append(prelude + "{" + body + "}")
            else:
                sels = [x.strip() for x in prelude.split(",") if x.strip()]
                live = [x for x in sels if not selector_dead(x)]
                if live:
                    out.append(",".join(live) + "{" + body + "}")
            i = k
        return "".join(out)

    css = walk(css)
    css = re.sub(r"\s+", " ", css)
    return re.sub(r"\s*([{};,])\s*", r"\1", css).strip()


def _strip_js(js: str) -> str:
    js = RO_BLOCK.sub("", js)
    lines, in_comment = [], False
    for line in js.splitlines():
        t = line.strip()
        if in_comment:  # a /* ... */ block whose lines each start the comment or a " *" continuation
            in_comment = "*/" not in t
            continue
        if t.startswith("/*"):
            in_comment = "*/" not in t
            continue
        if not t or t.startswith("//"):
            continue
        lines.append(t)
    return "\n".join(lines)


def _render_read_only(html: str, css: str, js: str, tiles_js: str, data: dict[str, Any]) -> str:
    removed_html = "\n".join(m.group(0) for m in RO_BLOCK.finditer(html))
    html = RO_BLOCK.sub("", html)
    html = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    html = re.sub(r'<link rel="icon"[^>]*>\s*', "", html)
    html = re.sub(r"<title>.*?</title>", "<title>" + READ_ONLY_TITLE + "</title>", html, count=1, flags=re.S)
    html = re.sub(r'<meta name="description"[^>]*>', READ_ONLY_ROBOTS, html, count=1)
    html = html.replace(READ_ONLY_ROBOTS, READ_ONLY_ROBOTS + '\n  <meta name="referrer" content="strict-origin-when-cross-origin">'
                        '\n  <link rel="icon" href="data:,">', 1)
    js_ro = _strip_js(js)
    tiles_ro = _strip_js(tiles_js)
    css_ro = _prune_css(css, html + "\n" + js_ro, removed_html)
    html = html.replace('<link rel="stylesheet" href="styles.css">', "<style>" + css_ro + "</style>")
    payload = json.dumps(read_only_payload(data), ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = html.replace('<script src="tiles.js"></script>', "<script>" + tiles_ro.replace("</script", "<\\/script") + "</script>")
    inline = ("<script>window.__LC_READ_ONLY__=true;window.__ANCESTRY_MAP_DATA__=" + payload + ";</script>\n"
              "<script>" + js_ro.replace("</script", "<\\/script") + "</script>")
    html = html.replace('<script src="app.js"></script>', inline)
    html = html.replace("<!-- @brand-js -->", brand.brand_js(), 1)
    return brand.apply_brand(re.sub(r"\n\s*\n+", "\n", html))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the interactive ancestry map for any FamilySearch person ID(s).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--ids", required=True, help="One or more comma-separated FamilySearch person IDs, e.g. KWZX-DPL or KWZX-DPL,KWZX-DP5")
    parser.add_argument("--generations", type=int, default=6, help="Total levels including the starting person: Gen 0..N-1 (default 6 = Gen 0..5: five ancestor generations, through 3rd great-grandparents).")
    parser.add_argument("--refresh", action="store_true", help="Re-fetch every person from FamilySearch instead of using the cache.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Output map JSON (default web/data/ancestry_map_data.json).")
    parser.add_argument("--standalone", action="store_true", help="Also regenerate ancestry_map_standalone.html.")
    parser.add_argument("--scheme", choices=["auto", "starting", "grandparents"], default="auto", help="Generation labels (default auto).")
    parser.add_argument("--cdp-port", type=int, default=None, help="Chromium remote-debugging port (default: auto-detect, or $CHROME_CDP_PORT).")
    parser.add_argument("--include-living", action="store_true",
                        help="Also map living people (off by default for privacy).")
    parser.add_argument("--no-root-birthplace", action="store_true",
                        help="Leave a living starting person's birthplace off too (kept as a 'You' anchor by default).")
    parser.add_argument("--no-network-geocode", action="store_true", help="Geocode from caches only; never call Nominatim.")
    parser.add_argument(
        "--source", choices=["auto", "oauth", "browser"], default="auto",
        help="Where to read FamilySearch data: oauth (your signed-in account via the official API), "
        "browser (this machine's signed-in Chromium), auto (oauth if signed in, else browser).",
    )
    args = parser.parse_args(argv)

    try:
        ids = parse_ids(args.ids)
    except ValueError as exc:
        parser.error(str(exc))
    if not 1 <= args.generations <= MAX_GENERATIONS:
        parser.error(f"--generations must be between 1 and {MAX_GENERATIONS}")

    try:
        build(
            ids, args.generations, refresh=args.refresh, output=args.output,
            standalone=args.standalone, scheme=args.scheme, port=args.cdp_port,
            no_network_geocode=args.no_network_geocode, source=args.source,
            exclude_living_people=not args.include_living,
            include_root_birthplace=not args.no_root_birthplace,
        )
    except AuthRequired as exc:
        print(f"ERROR: AUTH_REQUIRED: {exc}", file=sys.stderr, flush=True)
        return EXIT_AUTH
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ == "AuthExpiredError":
            print(f"ERROR: AUTH_REQUIRED: {exc}", file=sys.stderr, flush=True)
            return EXIT_AUTH
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

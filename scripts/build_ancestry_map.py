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


def render_standalone(data: dict[str, Any]) -> str:
    web = PROJECT_ROOT / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    css = (web / "styles.css").read_text(encoding="utf-8")
    js = (web / "app.js").read_text(encoding="utf-8")
    tiles_js = (web / "tiles.js").read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = html.replace("<head>", "<head>\n  <!-- Lineage Compass standalone map export (works offline from file://) -->", 1)
    html = html.replace("<title>Lineage Compass", "<title>Lineage Compass · Saved Map", 1)
    html = html.replace('<link rel="stylesheet" href="styles.css">', "<style>\n" + css + "\n</style>")
    inline = (
        "<script>window.__ANCESTRY_MAP_DATA__ = " + payload + ";</script>\n"
        "<script>\n" + js.replace("</script", "<\\/script") + "\n</script>"
    )
    html = html.replace('<script src="tiles.js"></script>',
                        "<script>\n" + tiles_js.replace("</script", "<\\/script") + "\n</script>")
    return html.replace('<script src="app.js"></script>', inline)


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

#!/usr/bin/env python3
"""Geocode places from parsed_tree.json and write the Leaflet map dataset.

Stdlib only. Honors OpenStreetMap Nominatim's 1 request/second policy.

    python3 scripts/geocode_places.py --no-network
    python3 scripts/geocode_places.py
"""

from __future__ import annotations

import argparse
import re
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


import os  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from place_health import audit as audit_place_health  # noqa: E402
import lineage_branches  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from brand import DEFAULT_USER_AGENT, SITE_URL  # noqa: E402
# Hosted deployments should point NOMINATIM_URL at their own / a commercial
# Nominatim-compatible endpoint, and set NOMINATIM_USER_AGENT with a contact.
NOMINATIM_URL = os.environ.get("NOMINATIM_URL") or "https://nominatim.openstreetmap.org/search"
FALLBACK_URL = os.environ.get("GEOCODE_FALLBACK_URL") or "https://geocoding-api.open-meteo.com/v1/search"
# Nominatim's usage policy requires a User-Agent that identifies the application (stock
# library agents are refused); a contact URL/email is strongly recommended. Hosted sites set
# NOMINATIM_USER_AGENT to override the default
# "LineageCompass/1.0 (+https://lineagecompass.com; support@lineagecompass.com)";
# GEOCODE_CONTACT_EMAIL swaps just the contact address.
def default_user_agent() -> str:
    explicit = (os.environ.get("NOMINATIM_USER_AGENT") or "").strip()
    if explicit:
        return explicit
    contact = (os.environ.get("GEOCODE_CONTACT_EMAIL") or "").strip()
    if contact:
        return f"LineageCompass/1.0 (+{SITE_URL}; {contact})"
    return DEFAULT_USER_AGENT


USER_AGENT = default_user_agent()
# Cap on live geocoding requests per run (0 = unlimited). Hosted mode sets this.
MAX_QUERIES = int(os.environ.get("ANCESTRY_MAP_MAX_GEOCODE_QUERIES") or 0)
# Shared lock/timestamp file so *all* processes on this machine together stay
# within Nominatim's 1 request/second policy.
THROTTLE_FILE = Path(os.environ.get("ANCESTRY_MAP_GEOCODE_THROTTLE") or (Path(os.environ.get("TMPDIR") or "/tmp") / "ancestry-map-nominatim.lock"))
MIN_REQUEST_INTERVAL = 1.05  # seconds; stay safely under 1 req/sec
DROP_PREFIX_WORDS = (
    "cemetery",
    "graveyard",
    "memorial",
    "churchyard",
    "church",
    "township",
    "twp",
    "parish",
    "ward",
    "precinct",
    "burial",
    "grounds",
)
SITE_TOKENS = {
    "cemetery",
    "cemetary",
    "graveyard",
    "memorial",
    "churchyard",
    "church",
    "park",
    "township",
    "twp",
    "parish",
    "ward",
    "precinct",
    "burial",
    "grounds",
}
COUNTRY_SYNONYMS = {
    "usa": "United States",
    "u.s.": "United States",
    "u.s.a.": "United States",
    "us": "United States",
    "united states of america": "United States",
    "united states": "United States",
    "uk": "United Kingdom",
    "u.k.": "United Kingdom",
    "great britain": "United Kingdom",
    "estados unidos": "United States",  # RootsMagic/FamilySearch downloads in Spanish-language settings
    "estados unidos de america": "United States",
    "sverige": "Sweden",
    "danmark": "Denmark",
    "dnmr": "Denmark",
    "wls": "Wales",
    "norge": "Norway",
    "deutschland": "Germany",
    "south wales": "Wales",
    "cymru": "Wales",
    "wales": "Wales",
    "england": "England",
    "scotland": "Scotland",
}
# Typo / historic spellings applied to individual place segments.
LOCALITY_ALIASES = {
    "sabinah": "Sabinal",
    "aberamman": "Aberaman",
    "omby": "Ombey",
    "malmöhus": "Skåne",
    "malmohus": "Skåne",
    "rönneberg": "Rönneberga",
    "ronneberg": "Rönneberga",
}
# Full-string aliases for places that need a modern or corrected locality.
PLACE_ALIASES = {
    "florence nebraska, united states": "Florence, Omaha, Nebraska, United States",
    "florence, nebraska, united states": "Florence, Omaha, Nebraska, United States",
    "florence, nebraska": "Florence, Omaha, Nebraska, United States",
    "near omby, utah territory, united states": "Ombey, Box Elder County, Utah, United States",
    "near omby, utah territory": "Ombey, Box Elder County, Utah, United States",
    "near omby, utah, united states": "Ombey, Box Elder County, Utah, United States",
    "omby, utah territory, united states": "Ombey, Box Elder County, Utah, United States",
    "omby, utah, united states": "Ombey, Box Elder County, Utah, United States",
    "ombey, utah, united states": "Ombey, Box Elder County, Utah, United States",
    "ombey, utah territory, united states": "Ombey, Box Elder County, Utah, United States",
    "aberamman, glamorgan, south wales": "Aberaman, Wales, United Kingdom",
    "aberaman, glamorgan, south wales": "Aberaman, Wales, United Kingdom",
    "aberaman, glamorgan, wales": "Aberaman, Wales, United Kingdom",
    "aberamman, glamorgan, wales": "Aberaman, Wales, United Kingdom",
    "aberaman, glamorgan, wales, united kingdom": "Aberaman, Wales, United Kingdom",
    "aberamman, glamorgan, wales, united kingdom": "Aberaman, Wales, United Kingdom",
}
# Extra candidates to try after a primary alias (e.g. a vanished hamlet).
PLACE_ALIAS_FALLBACKS = {
    "ombey, box elder county, utah, united states": [
        "Box Elder County, Utah, United States",
    ],
}
US_STATE_ABBREV = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}
US_STATE_NAMES = {name.lower() for name in US_STATE_ABBREV.values()}
US_STATE_NAMES.update(code.lower() for code in US_STATE_ABBREV)
COARSE_ADMIN_NAMES = US_STATE_NAMES | {
    "united states",
    "usa",
    "denmark",
    "england",
    "united kingdom",
    "scotland",
    "wales",
    "ireland",
    "sweden",
    "norway",
    "germany",
    "canada",
    "mexico",
    "france",
    "italy",
    "spain",
    "australia",
    "new zealand",
}


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: Any) -> None:
    """Atomic write (temp file + rename) so concurrent readers never see half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


class _FileLock:
    """Best-effort inter-process lock (fcntl on Unix; no-op elsewhere)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.fh = None

    def __enter__(self) -> "_FileLock":
        try:
            import fcntl

            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.fh = open(self.path, "a+")
            fcntl.flock(self.fh, fcntl.LOCK_EX)
        except (ImportError, OSError):
            self.fh = None
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.fh:
            try:
                import fcntl

                fcntl.flock(self.fh, fcntl.LOCK_UN)
            finally:
                self.fh.close()


def save_cache_merged(path: Path, cache: dict[str, Any]) -> None:
    """Merge successful place->coordinate hits into the shared cache file.

    Several builds may run at once (hosted mode): re-read the file under a lock
    and add our hits instead of overwriting entries other processes just wrote.
    The cache only ever holds public place names and coordinates.
    """
    with _FileLock(path.with_name(path.name + ".lock")):
        current: dict[str, Any] = {}
        if path.exists():
            try:
                data = load_json(path)
                current = data.get("places", data) if isinstance(data, dict) else {}
            except (OSError, json.JSONDecodeError):
                current = {}
        for key, value in cache.items():
            if cache_hit(value) and not cache_hit(current.get(key)):
                current[key] = value
        save_json(path, current)


def normalize_place(place: str | None) -> str | None:
    if not place:
        return None
    text = " ".join(place.split()).strip(" ,")
    return text or None


def split_place_parts(place: str) -> list[str]:
    return [p.strip() for p in re.sub(r"\s*,\s*", ",", place).split(",") if p.strip()]


def alias_key(place: str) -> str:
    text = re.sub(r"\s*,\s*", ", ", " ".join(place.split())).strip(" ,").lower()
    return text


def lookup_place_alias(place: str | None) -> str | None:
    if not place:
        return None
    return PLACE_ALIASES.get(alias_key(place))


NEAR_PREFIX_RE = re.compile(r"^(?:near|nr\.?|just\s+near)\s+", re.IGNORECASE)
DASH_SITE_RE = re.compile(r"^(?P<town>.+?)\s+[-–—]\s+(?P<site>.+)$")
UK_COUNTRY_NAMES = {"england", "scotland", "wales", "northern ireland"}


def admin_names_for_split() -> list[str]:
    names = set(US_STATE_ABBREV.values())
    names.update(COUNTRY_SYNONYMS.values())
    names.update({"United Kingdom", "England", "Scotland", "Wales", "Sweden", "Denmark", "Norway"})
    return sorted(names, key=len, reverse=True)


def split_stuck_admin(part: str) -> list[str]:
    """Split 'Florence Nebraska' or 'Utah United States' into separate parts."""
    text = " ".join(part.split()).strip()
    if not text or "," in text:
        return [text] if text else []
    for admin in admin_names_for_split():
        match = re.match(
            rf"^(?P<head>.+?)\s+(?P<admin>{re.escape(admin)})$",
            text,
            flags=re.IGNORECASE,
        )
        if not match:
            continue
        head = match.group("head").strip()
        if not head or head.lower() in {"county", "parish", "state", "city"}:
            continue
        return [head, match.group("admin")]
    return [text]


def rewrite_part(part: str) -> str:
    text = " ".join(part.split()).strip(" ,")
    text = NEAR_PREFIX_RE.sub("", text).strip()
    text = re.sub(r"\bcemetary\b", "Cemetery", text, flags=re.IGNORECASE)
    text = re.sub(r"\bCo\.?$", "County", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+Territory$", "", text, flags=re.IGNORECASE).strip()
    lowered = text.lower().rstrip(".")
    if lowered in LOCALITY_ALIASES:
        text = LOCALITY_ALIASES[lowered]
        lowered = text.lower().rstrip(".")
    if lowered in COUNTRY_SYNONYMS:
        return COUNTRY_SYNONYMS[lowered]
    if text.isalpha() and len(text) == 2 and text.upper() in US_STATE_ABBREV:
        return US_STATE_ABBREV[text.upper()]
    return text


def rewrite_place(place: str) -> str | None:
    """Fix historic / abbreviated / typo-ridden genealogy place strings for search."""
    direct = lookup_place_alias(place)
    if direct:
        return direct

    leading_comma = bool(place) and place.lstrip().startswith(",")
    raw_parts: list[str] = []
    for part in re.sub(r"\s*,\s*", ",", place).split(","):
        raw_parts.extend(split_stuck_admin(part.strip()))
    parts = [p for p in raw_parts if p]

    if parts:
        dashed = DASH_SITE_RE.match(parts[0])
        if dashed:
            site = dashed.group("site").strip()
            town = dashed.group("town").strip()
            if re.search(r"cemetery|cemetary|graveyard|memorial|churchyard", site, flags=re.IGNORECASE):
                parts = [site, town] + parts[1:]

    parts = [rewrite_part(p) for p in parts]
    parts = [p for p in parts if p]

    if leading_comma and parts and not re.search(r"\b(county|parish|shire)\b", parts[0], flags=re.IGNORECASE):
        parts[0] = f"{parts[0]} County"

    deduped: list[str] = []
    for part in parts:
        if not deduped or deduped[-1].lower() != part.lower():
            deduped.append(part)
    parts = deduped
    if parts:
        last = parts[-1].lower()
        has_us_state = any(p.lower() in US_STATE_NAMES for p in parts)
        if has_us_state and last not in {"united states", "canada", "mexico"}:
            parts.append("United States")
        elif last in UK_COUNTRY_NAMES:
            parts.append("United Kingdom")
    text = ", ".join(parts).strip(" ,")
    aliased = lookup_place_alias(text)
    if aliased:
        return aliased
    return text or None


def is_coarse_admin(place: str) -> bool:
    parts = [rewrite_part(p).lower() for p in split_place_parts(place)]
    parts = [p for p in parts if p]
    if not parts:
        return True
    # "Utah, United States" or "Utah Territory, United States" is too vague to plot.
    if all(p in COARSE_ADMIN_NAMES for p in parts):
        return True
    return False


def segment_is_site_prefix(segment: str) -> bool:
    tokens = re.findall(r"[a-z0-9]+", segment.lower())
    return any(token in SITE_TOKENS or token in DROP_PREFIX_WORDS for token in tokens)


def strip_site_tokens(segment: str) -> str | None:
    """Turn 'Chesterfield Cemetery' or 'Wasatch Lawn Memorial Park' into a locality."""
    kept = []
    for token in segment.split():
        key = re.sub(r"[^a-z0-9]", "", token.lower())
        if key and key not in SITE_TOKENS and key not in DROP_PREFIX_WORDS:
            kept.append(token)
    text = " ".join(kept).strip(" ,")
    return text or None


ENGLISH_TOPONYM_SECONDS = {
    "bank",
    "green",
    "heath",
    "cross",
    "end",
    "hill",
    "common",
    "dale",
    "moor",
    "bridge",
    "ford",
    "wood",
}


def first_segment_spelling_variants(segment: str) -> list[str]:
    """Try common English village spellings: Alsager Bank → Alsagers Bank."""
    variants = [segment]
    tokens = segment.split()
    if (
        len(tokens) >= 2
        and tokens[1].lower().rstrip(".") in ENGLISH_TOPONYM_SECONDS
        and not tokens[0].endswith("s")
        and not tokens[0].endswith("'s")
    ):
        tail = " ".join(tokens[1:])
        variants.append(f"{tokens[0]}s {tail}")
        variants.append(f"{tokens[0]}'s {tail}")
    return variants


def normalize_match_text(text: str) -> str:
    lowered = text.lower().replace("saint ", "st ").replace("st. ", "st ")
    lowered = re.sub(r"[^a-z0-9\s]", " ", lowered)
    return " ".join(lowered.split())


def result_matches_query(query: str, display_name: str | None) -> bool:
    """Reject a Nominatim hit that ignored the locality we actually asked for."""
    if not display_name:
        return True
    parts = split_place_parts(query)
    if not parts:
        return True
    first = normalize_match_text(parts[0])
    tokens = [t for t in first.split() if t not in {"the", "of", "and", "city"}]
    generic = SITE_TOKENS | set(DROP_PREFIX_WORDS)
    distinctive = [t for t in tokens if t not in generic] or tokens
    haystack_tokens = set(normalize_match_text(display_name).split())
    return all(token in haystack_tokens for token in distinctive)


def collect_places(tree: dict[str, Any]) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()

    def add(place: str | None) -> None:
        text = normalize_place(place)
        if text and text not in seen:
            seen.add(text)
            found.append(text)

    for person in tree.get("people", []):
        for key in ("birth", "death", "burial"):
            ev = person.get(key) or {}
            add(ev.get("place"))
    for edge in tree.get("life_edges", []) + tree.get("lineage_edges", []):
        add((edge.get("from") or {}).get("place"))
        add((edge.get("to") or {}).get("place"))
    return found


PARTIAL_INTERVAL_SECONDS = float(os.environ.get("ANCESTRY_MAP_PARTIAL_SECONDS") or 6)


def prioritize_places(tree: dict[str, Any], places: list[str]) -> list[str]:
    """Order places so partial maps show the nearest kin's *birthplaces* first (stable).

    The interactive map plots birthplaces only, so birth places sort ahead of death/burial
    places (which are still located for Place Health, just later).
    """
    best: dict[str, int] = {}
    for person in tree.get("people", []):
        gen = person.get("generation")
        gen = gen if isinstance(gen, int) else 99
        for key in ("birth", "death", "burial"):
            text = normalize_place((person.get(key) or {}).get("place"))
            rank = gen if key == "birth" else 100 + gen
            if text and rank < best.get(text, 1000):
                best[text] = rank
    order = {place: i for i, place in enumerate(places)}
    return sorted(places, key=lambda place: (best.get(place, 1000), order[place]))


def place_candidates(place: str) -> list[str]:
    """Progressively simplify a place, with historic and typo-aware rewrites."""
    candidates: list[str] = []
    seen: set[str] = set()

    def push(text: str | None, allow_coarse: bool = False) -> None:
        if not text:
            return
        text = " ".join(text.split()).strip(" ,")
        if not text or text in seen:
            return
        if not allow_coarse and is_coarse_admin(text):
            return
        seen.add(text)
        candidates.append(text)

    original = normalize_place(place) or place
    # Keep the pre-strip original so a leading comma can be detected.
    rewritten = rewrite_place(place) or rewrite_place(original)
    # State-level queries are allowed only when the input itself is state-level
    # ("Utah Territory, United States", "Louisiana, United States"), never as a
    # fallback from a more specific town or cemetery string.
    original_is_coarse = is_coarse_admin(rewritten or original) and is_coarse_admin(original)
    # "Utah Territory, United States" rewrites to "Utah, United States" — still coarse.
    if rewritten and is_coarse_admin(rewritten) and is_coarse_admin(
        re.sub(r"\bTerritory\b", "", original, flags=re.IGNORECASE) if original else original
    ):
        original_is_coarse = True
    # If rewrite added a town (Florence, Omaha, ...) it is no longer coarse.
    if rewritten and not is_coarse_admin(rewritten):
        original_is_coarse = False
    push(original, allow_coarse=original_is_coarse)
    push(rewritten, allow_coarse=original_is_coarse)
    if rewritten:
        for fallback in PLACE_ALIAS_FALLBACKS.get(alias_key(rewritten), []):
            push(fallback)

    for source in (rewritten, original):
        if not source:
            continue
        parts = split_place_parts(source)
        if not parts:
            continue
        # Spelling variants on the locality ("Alsager Bank" → "Alsagers Bank").
        for variant in first_segment_spelling_variants(parts[0])[1:]:
            push(", ".join([variant] + parts[1:]))
            if len(parts) >= 3:
                push(", ".join([variant] + parts[-2:]))

        # Keep cemetery/park names in the query before falling back to the town.
        # "Inkom Cemetery, Idaho, United States" succeeds when the full string does not.
        if len(parts) >= 4:
            push(", ".join([parts[0]] + parts[-2:]))
        if len(parts) >= 5:
            push(", ".join([parts[0], parts[1]] + parts[-2:]))
        if segment_is_site_prefix(parts[0]) and len(parts) >= 3:
            push(", ".join([parts[0]] + parts[-2:]))

        # "Chesterfield Cemetery" / "Coffey Cemetery, Downing, ...":
        # try the host town before treating the cemetery's name as a city
        # (otherwise "Coffey, Missouri" can resolve to a different town).
        if segment_is_site_prefix(parts[0]):
            if len(parts) > 1:
                push(", ".join(parts[1:]))
                if len(parts) >= 3:
                    push(", ".join(parts[1:2] + parts[-2:]))
            locality = strip_site_tokens(parts[0])
            if locality:
                push(", ".join([locality] + parts[1:]))
                if len(parts) >= 3:
                    push(", ".join([locality] + parts[-2:]))
        # Drop leading site / sub-locality segments, but keep a city-level remainder.
        start = 1 if segment_is_site_prefix(parts[0]) else 0
        for i in range(start, max(len(parts) - 2, start)):
            push(", ".join(parts[i:]))
        if len(parts) >= 3:
            push(", ".join(parts[-3:]))
        # Last two parts only when the first of them is a locality, not a state.
        if len(parts) >= 2:
            locality = rewrite_part(parts[-2]).lower()
            push(", ".join(parts[-2:]), allow_coarse=locality not in COARSE_ADMIN_NAMES)
    return candidates


def load_cache(paths: list[Path]) -> dict[str, Any]:
    cache: dict[str, Any] = {}
    for path in paths:
        if not path.exists():
            continue
        try:
            data = load_json(path)
        except json.JSONDecodeError as exc:
            print(f"Warning: could not read cache {path}: {exc}", file=sys.stderr)
            continue
        if isinstance(data, dict) and "places" in data and isinstance(data["places"], dict):
            data = data["places"]
        if not isinstance(data, dict):
            continue
        for key, value in data.items():
            place_key = normalize_place(str(key))
            if not place_key or not isinstance(value, dict):
                continue
            # Later files do not overwrite an existing successful hit.
            existing = cache.get(place_key)
            if existing and existing.get("lat") is not None:
                continue
            cache[place_key] = value
    return cache


def cache_hit(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    if not entry:
        return None
    try:
        lat = float(entry["lat"])
        lon = float(entry["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    return {
        "lat": lat,
        "lon": lon,
        "display_name": entry.get("display_name") or entry.get("displayName"),
        "resolved_query": entry.get("resolved_query") or entry.get("resolvedQuery") or entry.get("query"),
        "source": entry.get("source") or "cache",
    }


# ----------------------------------------------------------------- providers
#
# Geocoding goes through a small provider/adapter interface so the service can be swapped
# with environment variables only (no code change):
#
#   GEOCODE_PROVIDER           primary provider   (default: nominatim)
#   GEOCODE_FALLBACK_PROVIDER  used when the primary keeps failing (default: open-meteo;
#                              "none" disables; ANCESTRY_MAP_GEOCODE_FALLBACK=0 also disables)
#
# Providers: nominatim, open-meteo, locationiq (LOCATIONIQ_API_KEY), mapbox
# (MAPBOX_ACCESS_TOKEN), geoapify (GEOAPIFY_API_KEY). Open-Meteo's free API and the public
# Nominatim server are for non-commercial / light use: switch to a commercial provider
# (or your own Nominatim) before charging for the site.


class ProviderError(RuntimeError):
    """Transport/HTTP failure (as opposed to 'no result'). Never contains API keys."""


class GeocodeProvider:
    """Base adapter. Subclasses implement _search(query) -> result dict or None."""

    name = "base"
    label = "Geocoder"
    key_env: str | None = None  # env var holding the API key, if one is required
    min_interval = 0.2  # seconds between requests from this process
    shared_throttle = False  # also space requests across processes (file lock)
    commercial_ok = True

    def __init__(self, api_key: str | None = None, url: str | None = None, user_agent: str | None = None) -> None:
        self.api_key = api_key if api_key is not None else (os.environ.get(self.key_env) if self.key_env else None)
        if self.key_env and not self.api_key:
            raise ValueError(f"GEOCODE provider '{self.name}' needs {self.key_env} to be set.")
        self.url = url or self.default_url()
        self.user_agent = user_agent or USER_AGENT
        self._last = 0.0

    def default_url(self) -> str:
        return ""

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        if self.shared_throttle:
            # Machine-wide spacing across concurrent processes (hosted mode).
            lock_path = THROTTLE_FILE if self.name == "nominatim" else THROTTLE_FILE.with_name(f"ancestry-map-{self.name}.lock")
            with _FileLock(lock_path):
                stamp = lock_path.with_suffix(".stamp")
                try:
                    last = float(stamp.read_text() or 0)
                except (OSError, ValueError):
                    last = 0.0
                wait = last + self.min_interval - time.time()
                if wait > 0:
                    time.sleep(wait)
                try:
                    stamp.write_text(str(time.time()))
                except OSError:
                    pass
        self._last = time.monotonic()

    def _get_json(self, params: dict[str, str], url: str | None = None, timeout: int = 25) -> Any:
        full = f"{url or self.url}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(full, headers={"User-Agent": self.user_agent, "Accept": "application/json"})
        self._throttle()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise ProviderError(f"HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ProviderError(type(exc).__name__ + (f": {reason}" if not self.api_key else "")) from None
        except json.JSONDecodeError:
            raise ProviderError("invalid JSON") from None

    def search(self, query: str) -> dict[str, Any] | None:
        result = self._search(query)
        if result:
            result.setdefault("resolved_query", query)
            result["source"] = self.name
        return result

    def _search(self, query: str) -> dict[str, Any] | None:  # pragma: no cover - interface
        raise NotImplementedError

    @staticmethod
    def _hit(lat: Any, lon: Any, display: Any, query: str) -> dict[str, Any] | None:
        try:
            return {"lat": float(lat), "lon": float(lon), "display_name": display, "resolved_query": query}
        except (TypeError, ValueError):
            return None


class NominatimProvider(GeocodeProvider):
    """OpenStreetMap Nominatim (public server or any Nominatim-compatible URL)."""

    name, label = "nominatim", "OpenStreetMap Nominatim"
    min_interval = MIN_REQUEST_INTERVAL  # public policy: max 1 request/second
    shared_throttle = True

    def default_url(self) -> str:
        return NOMINATIM_URL

    def _search(self, query: str) -> dict[str, Any] | None:
        payload = self._get_json({
            "q": query, "format": "jsonv2", "limit": "1", "addressdetails": "0",
            "accept-language": "en",  # English names so "Copenhagen" matches the result for København
        })
        if not payload:
            return None
        hit = payload[0]
        return self._hit(hit.get("lat"), hit.get("lon"), hit.get("display_name"), query)


class LocationIQProvider(NominatimProvider):
    """LocationIQ (commercial, Nominatim-compatible API). Needs LOCATIONIQ_API_KEY."""

    name, label = "locationiq", "LocationIQ"
    key_env = "LOCATIONIQ_API_KEY"
    min_interval = float(os.environ.get("LOCATIONIQ_MIN_INTERVAL") or 0.55)  # free plan: 2 req/s

    def default_url(self) -> str:
        return os.environ.get("LOCATIONIQ_URL") or "https://us1.locationiq.com/v1/search"

    def _search(self, query: str) -> dict[str, Any] | None:
        try:
            payload = self._get_json({"key": self.api_key or "", "q": query, "format": "json", "limit": "1",
                                      "accept-language": "en"})
        except ProviderError as exc:
            if str(exc) == "HTTP 404":  # LocationIQ answers 404 for "no result"
                return None
            raise
        if not payload:
            return None
        hit = payload[0]
        return self._hit(hit.get("lat"), hit.get("lon"), hit.get("display_name"), query)


class MapboxProvider(GeocodeProvider):
    """Mapbox Geocoding v6. Needs MAPBOX_ACCESS_TOKEN.

    Results are cached, so this sends permanent=true (Mapbox's storage-permitted mode, billed
    separately); set MAPBOX_PERMANENT=false only if you also stop caching.
    """

    name, label = "mapbox", "Mapbox"
    key_env = "MAPBOX_ACCESS_TOKEN"
    min_interval = 0.1

    def default_url(self) -> str:
        return os.environ.get("MAPBOX_URL") or "https://api.mapbox.com/search/geocode/v6/forward"

    def _search(self, query: str) -> dict[str, Any] | None:
        params = {"q": query, "limit": "1", "language": "en", "access_token": self.api_key or ""}
        if (os.environ.get("MAPBOX_PERMANENT") or "true").lower() != "false":
            params["permanent"] = "true"
        features = (self._get_json(params) or {}).get("features") or []
        if not features:
            return None
        feat = features[0]
        coords = (feat.get("geometry") or {}).get("coordinates") or [None, None]
        props = feat.get("properties") or {}
        return self._hit(coords[1], coords[0], props.get("full_address") or props.get("place_formatted") or props.get("name"), query)


class GeoapifyProvider(GeocodeProvider):
    """Geoapify Geocoding API. Needs GEOAPIFY_API_KEY."""

    name, label = "geoapify", "Geoapify"
    key_env = "GEOAPIFY_API_KEY"
    min_interval = 0.2

    def default_url(self) -> str:
        return os.environ.get("GEOAPIFY_URL") or "https://api.geoapify.com/v1/geocode/search"

    def _search(self, query: str) -> dict[str, Any] | None:
        results = (self._get_json({"text": query, "limit": "1", "lang": "en", "format": "json",
                                   "apiKey": self.api_key or ""}) or {}).get("results") or []
        if not results:
            return None
        hit = results[0]
        return self._hit(hit.get("lat"), hit.get("lon"), hit.get("formatted"), query)


class OpenMeteoProvider(GeocodeProvider):
    """Open-Meteo's free geocoder (town-level, non-commercial use only).

    Searches the first part of the place and keeps the result whose region/country best
    matches the rest of the string. Used as the default fallback because some cloud hosts'
    IP ranges are refused by the public Nominatim server.
    """

    name, label = "open-meteo", "Open-Meteo"
    commercial_ok = False
    min_interval = 0.2

    def default_url(self) -> str:
        return FALLBACK_URL

    def _search(self, query: str) -> dict[str, Any] | None:
        parts = split_place_parts(query)
        if not parts:
            return None
        results = (self._get_json({"name": parts[0], "count": "10", "language": "en", "format": "json"}, timeout=20)
                   or {}).get("results") or []
        rest = {t for part in parts[1:] for t in normalize_match_text(part).split() if t not in {"the", "of", "and"}}
        best, best_score = None, -1
        for hit in results:
            where = " ".join(str(hit.get(k) or "") for k in ("admin1", "admin2", "admin3", "country", "country_code"))
            score = len(rest & set(normalize_match_text(where).split()))
            if score > best_score:  # results arrive most-populated first, so ties keep the larger place
                best, best_score = hit, score
        if best is None or (rest and best_score == 0 and len(results) > 1):
            return None
        names = [str(best.get(k)) for k in ("name", "admin2", "admin1", "country") if best.get(k)]
        return self._hit(best.get("latitude"), best.get("longitude"), ", ".join(dict.fromkeys(names)), query)


PROVIDERS: dict[str, type[GeocodeProvider]] = {
    "nominatim": NominatimProvider,
    "open-meteo": OpenMeteoProvider,
    "openmeteo": OpenMeteoProvider,
    "locationiq": LocationIQProvider,
    "mapbox": MapboxProvider,
    "geoapify": GeoapifyProvider,
}


def create_provider(name: str | None, env: dict[str, str] | None = None, **kwargs: Any) -> GeocodeProvider | None:
    """Build a provider by registry name. None/'' /'none'/'off' -> None. Unknown names raise ValueError."""
    key = (name or "").strip().lower()
    if key in {"", "none", "off", "disabled", "0"}:
        return None
    cls = PROVIDERS.get(key)
    if cls is None:
        raise ValueError(f"Unknown geocode provider {name!r}. Choose one of: {', '.join(sorted(set(PROVIDERS) - {'openmeteo'}))}.")
    if env is not None and cls.key_env and "api_key" not in kwargs:
        kwargs["api_key"] = env.get(cls.key_env) or ""
    return cls(**kwargs)


def providers_from_env(env: dict[str, str] | None = None) -> tuple[GeocodeProvider | None, GeocodeProvider | None]:
    """(primary, fallback) from GEOCODE_PROVIDER / GEOCODE_FALLBACK_PROVIDER.

    A misconfigured provider (unknown name, missing API key) is reported on stderr and skipped
    so maps keep working with whatever else is configured.
    """
    env = os.environ if env is None else env
    primary_name = env.get("GEOCODE_PROVIDER") or "nominatim"
    fallback_name = env.get("GEOCODE_FALLBACK_PROVIDER")
    if fallback_name is None:
        fallback_name = "open-meteo"
    if env.get("ANCESTRY_MAP_GEOCODE_FALLBACK", "1") == "0":
        fallback_name = "none"
    built: list[GeocodeProvider | None] = []
    for role, name in (("GEOCODE_PROVIDER", primary_name), ("GEOCODE_FALLBACK_PROVIDER", fallback_name)):
        try:
            built.append(create_provider(name, env=env))
        except ValueError as exc:
            print(f"  Geocoder config error ({role}): {exc}", file=sys.stderr, flush=True)
            built.append(None)
    primary, fallback = built
    if primary is None and fallback is not None:
        primary, fallback = fallback, None
    if primary is not None and fallback is not None and fallback.name == primary.name:
        fallback = None
    return primary, fallback


class GeocoderClient:
    """Primary provider with automatic fallback, a per-run query cap and error tracking."""

    def __init__(self, enabled: bool, primary: GeocodeProvider | None = None,
                 fallback: GeocodeProvider | None = None, use_env: bool = True) -> None:
        self.enabled = enabled
        if use_env and primary is None and fallback is None and enabled:
            primary, fallback = providers_from_env()
        self.primary = primary
        self.fallback = fallback
        self.queries = 0
        self._errors = 0  # consecutive primary failures

    @property
    def primary_down(self) -> bool:
        return self._errors >= 2

    nominatim_down = primary_down  # backwards-compatible name

    @property
    def label(self) -> str:
        if not self.enabled or not self.primary:
            return "offline cache only"
        return self.primary.label + (f" → {self.fallback.label} fallback" if self.fallback else "")

    def _use(self, provider: GeocodeProvider | None, query: str) -> dict[str, Any] | None:
        if provider is None:
            return None
        self.queries += 1
        try:
            return provider.search(query)
        except ProviderError as exc:
            print(f"  Geocoder error [{provider.name}] for {query!r}: {exc}", file=sys.stderr, flush=True)
            raise

    def search(self, query: str) -> dict[str, Any] | None:
        if not self.enabled or self.primary is None:
            return None
        if MAX_QUERIES and self.queries >= MAX_QUERIES:
            if self.queries == MAX_QUERIES:
                print(f"  Geocoding cap of {MAX_QUERIES} lookups reached for this map.", file=sys.stderr)
                self.queries += 1
            return None
        if not self.primary_down:
            try:
                result = self._use(self.primary, query)
                self._errors = 0
                return result
            except ProviderError:
                self._errors += 1
        try:
            return self._use(self.fallback, query)
        except ProviderError:
            return None


NominatimClient = GeocoderClient  # backwards-compatible name


def geocode_place(
    place: str,
    cache: dict[str, Any],
    client: GeocoderClient,
) -> dict[str, Any] | None:
    direct = cache_hit(cache.get(place))
    if direct:
        return direct

    for candidate in place_candidates(place):
        cached = cache_hit(cache.get(candidate))
        if cached:
            # Remember the original place string so later runs skip lookups.
            cache[place] = {
                "lat": cached["lat"],
                "lon": cached["lon"],
                "display_name": cached.get("display_name"),
                "resolved_query": cached.get("resolved_query") or candidate,
                "source": cached.get("source") or "cache",
            }
            return cache_hit(cache[place])
        if not client.enabled:
            continue
        print(f"  Querying geocoder: {candidate}")
        result = client.search(candidate)
        if result and not result_matches_query(candidate, result.get("display_name")):
            print(
                f"    Skipping mismatched hit for {candidate!r}: {result.get('display_name')!r}",
                file=sys.stderr,
            )
            result = None
        if result:
            cache[place] = result
            if candidate != place and candidate not in cache:
                cache[candidate] = result
            return result
        # Remember failed candidate lookups as empty so we do not re-query
        # the same missing locality within this run; do not persist misses
        # as coordinates.
    return None


def attach_coords(event: dict[str, Any] | None, lookup: dict[str, dict[str, Any] | None]) -> dict[str, Any] | None:
    if not event:
        return None
    out = dict(event)
    place = normalize_place(event.get("place"))
    hit = lookup.get(place) if place else None
    if hit:
        out["lat"] = hit["lat"]
        out["lon"] = hit["lon"]
        out["displayName"] = hit.get("display_name")
    else:
        out["lat"] = None
        out["lon"] = None
    return out


def has_coords(event: dict[str, Any] | None) -> bool:
    return bool(event) and event.get("lat") is not None and event.get("lon") is not None


def generation_label(generation: int | None, scheme: str | None = None) -> str | None:
    if generation is None:
        return None
    scheme = (scheme or "starting_person").strip().lower()
    if scheme in {"grandparents", "grandparent"}:
        # Generation 0 is the four grandparents, not a single starting person.
        if generation <= 0:
            return "Grandparents"
        if generation == 1:
            return "Great-Grandparents"
        return f"{generation}x Great-Grandparents"
    labels = {
        0: "Starting person",
        1: "Parents",
        2: "Grandparents",
        3: "Great-grandparents",
    }
    if generation in labels:
        return labels[generation]
    # 4 -> 2x Great-grandparents, 5 -> 3x Great-grandparents, ...
    return f"{generation - 2}x Great-grandparents"


# Version of the map JSON layout: 2 = birthplaces only + one curved parent link per pair (no burial pins / life paths).
MAP_SCHEMA = 2


def birth_lineage_edges(
    tree: dict[str, Any],
    person_index: dict[str, dict[str, Any]],
    living_ids: set[Any],
) -> list[dict[str, Any]]:
    """Child birthplace -> parent birthplace links (one per child/parent pair).

    A parent with no located birthplace (or an excluded living parent) is skipped: the
    link runs straight to the nearest ancestor above them that has one. Links whose two
    ends are the same spot are dropped (nothing to draw).
    """
    parents_of: dict[str, list[tuple[str, Any]]] = {}
    for lin in tree.get("lineage_edges", []):
        c, p = lin.get("childId"), lin.get("parentId")
        if c in living_ids and not (person_index.get(c) or {}).get("isRootAnchor"):
            continue
        if p in living_ids:
            continue
        parents_of.setdefault(c, []).append((p, lin.get("relationship")))

    def located(pid: str) -> bool:
        person = person_index.get(pid)
        return bool(person) and has_coords(person.get("birth"))

    def reach(pid: str, rel: Any, depth: int = 0) -> list[tuple[str, Any, bool]]:
        if pid not in person_index or depth > 12:
            return []
        if located(pid):
            return [(pid, rel, depth > 0)]
        found: list[tuple[str, Any, bool]] = []
        for up, _r in parents_of.get(pid, []):
            found.extend((a, rel, True) for a, _x, _y in reach(up, rel, depth + 1))
        return found

    edges: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for child_id, ups in parents_of.items():
        if not located(child_id):
            continue
        child = person_index[child_id]
        for parent_id, rel in ups:
            for target, relationship, skipped in reach(parent_id, rel):
                key = (child_id, target)
                if key in seen or target == child_id:
                    continue
                seen.add(key)
                parent = person_index[target]
                frm, to = child["birth"], parent["birth"]
                if (frm["lat"], frm["lon"]) == (to["lat"], to["lon"]):
                    continue
                bridged = skipped or any(lin.get("bridged") and lin.get("childId") == child_id and lin.get("parentId") == target
                                         for lin in tree.get("lineage_edges", []))
                edges.append(
                    {
                        "id": f"lineage:{child_id}:{target}",
                        "kind": "lineage",
                        "childId": child_id,
                        "parentId": target,
                        "relationship": relationship,
                        **({"bridged": True} if bridged else {}),
                        "childName": child.get("name"),
                        "parentName": parent.get("name"),
                        "generation": parent.get("generation"),
                        "from": {"lat": frm["lat"], "lon": frm["lon"], "place": frm.get("place"),
                                 "year": frm.get("year"), "kind": "birth", "personId": child_id},
                        "to": {"lat": to["lat"], "lon": to["lon"], "place": to.get("place"),
                               "year": to.get("year"), "kind": "birth", "personId": target},
                    }
                )
    return edges


def build_map_data(
    tree: dict[str, Any],
    lookup: dict[str, dict[str, Any] | None],
    ungeocoded: list[str],
    is_example: bool,
) -> dict[str, Any]:
    people_out: list[dict[str, Any]] = []
    markers: list[dict[str, Any]] = []
    person_index: dict[str, dict[str, Any]] = {}
    scheme = (tree.get("meta") or {}).get("generationScheme") or "starting_person"

    living_ids = {p.get("id") for p in tree.get("people", []) if p.get("living")}
    for person in tree.get("people", []):
        if person.get("id") in living_ids:
            continue  # defense in depth: living people never become markers or lines
        enriched = dict(person)
        enriched["birth"] = attach_coords(person.get("birth"), lookup)
        enriched["death"] = attach_coords(person.get("death"), lookup)
        enriched["burial"] = attach_coords(person.get("burial"), lookup)
        enriched["generationLabel"] = generation_label(person.get("generation"), scheme)
        people_out.append(enriched)
        person_index[person["id"]] = enriched

        # The interactive map plots BIRTHPLACES only: one pin per mapped ancestor (plus the
        # starting person's gold star). Death/burial stay in the person record for Place
        # Health and living-person detection but are never plotted.
        ev = enriched.get("birth")
        if not has_coords(ev):
            continue
        markers.append(
            {
                "id": f"birth:{person['id']}",
                "personId": person["id"],
                "kind": "birth",
                "lat": ev["lat"],
                "lon": ev["lon"],
                "place": ev.get("place"),
                "displayName": ev.get("displayName"),
                "year": ev.get("year"),
                "date": ev.get("date"),
                "name": person.get("name"),
                "generation": person.get("generation"),
                "generationLabel": enriched.get("generationLabel"),
                **({"anchor": True, "anchorLabel": "You (birthplace)"} if person.get("isRootAnchor") else {}),
            }
        )

    edges = birth_lineage_edges(tree, person_index, living_ids)

    years: list[int] = []
    for person in people_out:
        ev = person.get("birth")  # the timeline is the birth years of the plotted birthplaces
        if ev and has_coords(ev) and ev.get("year") is not None:
            years.append(int(ev["year"]))
    year_min = min(years) if years else 1800
    # The slider runs from the current year (left: just you) back to the earliest birth year
    # (right: every ancestor), so the latest year is always at least this year.
    current_year = datetime.now().year
    year_max = max(years + [current_year]) if years else current_year

    generations = [p.get("generation") for p in people_out if p.get("generation") is not None]
    meta = dict(tree.get("meta") or {})
    meta["livingExcludedCount"] = int(meta.get("livingExcludedCount") or 0) + len(living_ids)
    mapped_ids = {m["personId"] for m in markers}
    place_health = audit_place_health([p for p in people_out if not p.get("isRootAnchor")], lookup, normalize_place, mapped_ids)
    meta.update(
        {
            "geocodedPlaceCount": sum(1 for place in lookup.values() if place),
            "placeCount": len(lookup),
            "ungeocodedPlaces": ungeocoded,
            "mapSchema": MAP_SCHEMA,
            "markerCount": len(markers),
            "edgeCount": len(edges),
            "mapGeneratedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    )

    return lineage_branches.apply_to_map({
        "isExampleData": is_example,
        "meta": meta,
        "yearBounds": {"min": year_min, "max": year_max},
        "generations": {
            "min": min(generations) if generations else 0,
            "max": max(generations) if generations else 0,
        },
        "people": people_out,
        "markers": markers,
        "edges": edges,
        "placeHealth": place_health,
    })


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
        description="Geocode places in parsed_tree.json and write web/data/ancestry_map_data.json."
    )
    parser.add_argument(
        "--input",
        "-i",
        type=Path,
        default=PROJECT_ROOT / "data" / "parsed_tree.json",
        help="Parsed tree JSON (default: data/parsed_tree.json).",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=PROJECT_ROOT / "web" / "data" / "ancestry_map_data.json",
        help="Map dataset JSON (default: web/data/ancestry_map_data.json).",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        default=PROJECT_ROOT / "data" / "geocode_cache.json",
        help="Writable geocode cache (default: data/geocode_cache.json).",
    )
    parser.add_argument(
        "--sample-cache",
        dest="sample_cache",
        type=Path,
        default=PROJECT_ROOT / "data" / "sample_geocode_cache.json",
        help="Read-only fallback cache used for the example dataset and --no-network runs.",
    )
    parser.add_argument(
        "--no-network",
        action="store_true",
        help="Do not query Nominatim; use only cached / pre-seeded coordinates.",
    )
    parser.add_argument(
        "--partial-output",
        dest="partial_output",
        type=Path,
        default=None,
        help="While geocoding, periodically write a partial map here and print 'PARTIAL: n' so the "
             "caller can show it before every place is located.",
    )
    parser.add_argument(
        "--example",
        action="store_true",
        help="Force isExampleData=true in the map dataset.",
    )
    args = parser.parse_args(argv)

    input_path = resolve_path(args.input)
    output_path = resolve_path(args.output)
    cache_path = resolve_path(args.cache)
    sample_cache_path = resolve_path(args.sample_cache)

    if not input_path.exists():
        raise SystemExit(f"Parsed tree not found: {input_path}\nRun scripts/parse_gedcom.py first.")

    tree = load_json(input_path)
    places = collect_places(tree)
    # Seed from the sample cache first, then the writable cache (which wins on conflict
    # only if the sample did not already have coordinates — load_cache keeps first hit).
    # We want the writable cache to override sample coords when the user has rerun
    # Nominatim, so load sample first, then let a second pass apply cache overrides.
    cache = load_cache([sample_cache_path])
    writable = load_cache([cache_path])
    for key, value in writable.items():
        hit = cache_hit(value)
        if hit:
            cache[key] = value

    client = GeocoderClient(enabled=not args.no_network)
    lookup: dict[str, dict[str, Any] | None] = {}
    ungeocoded: list[str] = []
    cached_hits = 0

    print(f"Geocoding {len(places)} unique places ({client.label})")
    total_places = len(places)
    # Coordinates the source already holds (RootsMagic PlaceTable Latitude/Longitude) win.
    seeded = {normalize_place(k): v for k, v in (tree.get("placeCoords") or {}).items()
              if isinstance(v, dict) and v.get("lat") is not None and v.get("lon") is not None}
    places = prioritize_places(tree, places)  # closest generations first, so a partial map is meaningful
    partial_path = resolve_path(args.partial_output) if args.partial_output else None
    last_partial = time.monotonic()
    partial_count = 0
    for index, place in enumerate(places, start=1):
        print(f"PROGRESS: Mapping places ({index} / {total_places})…", flush=True)
        if partial_path and index > 1 and time.monotonic() - last_partial >= PARTIAL_INTERVAL_SECONDS:
            partial_count += 1
            snapshot = build_map_data(tree, dict(lookup), list(ungeocoded), bool(args.example))
            snapshot.setdefault("meta", {}).update(partial=True, partialPlacesDone=index - 1,
                                                   partialPlacesTotal=total_places)
            save_json(partial_path, snapshot)
            save_cache_merged(cache_path, cache)  # a stopped job still leaves its lookups behind
            print(f"PARTIAL: {partial_count}", flush=True)
            last_partial = time.monotonic()
        if place in seeded:
            lookup[place] = {"lat": float(seeded[place]["lat"]), "lon": float(seeded[place]["lon"]),
                             "display_name": place, "source": "rootsmagic"}
            cached_hits += 1
            continue
        result = geocode_place(place, cache, client)
        lookup[place] = result
        if result:
            if result.get("source") in {"cache", "manual"} or place in writable or place in load_cache([sample_cache_path]):
                cached_hits += 1
        else:
            ungeocoded.append(place)
            print(f"  Ungeocoded: {place}")

    # Persist the writable cache (coordinates only; includes newly queried results).
    save_cache_merged(cache_path, cache)

    is_example = bool(args.example or (tree.get("meta") or {}).get("isExampleSource"))
    map_data = build_map_data(tree, lookup, ungeocoded, is_example)
    save_json(output_path, map_data)

    print(
        f"Places: {len(places)} unique, "
        f"{sum(1 for v in lookup.values() if v)} geocoded, "
        f"{client.queries} geocoder queries, "
        f"{len(ungeocoded)} failed"
    )
    print(f"Markers: {len(map_data['markers'])}  Edges: {len(map_data['edges'])}")
    print(
        f"Year bounds: {map_data['yearBounds']['min']}–{map_data['yearBounds']['max']}  "
        f"example data: {str(is_example).lower()}"
    )
    print(f"Wrote {output_path}")
    if args.no_network and ungeocoded:
        print(
            "Some places were missing from the cache. Re-run without --no-network "
            "to query OpenStreetMap Nominatim (1 request/second).",
            file=sys.stderr,
        )
    return 0  # a partial map is still a map: places that couldn't be found are listed in meta


if __name__ == "__main__":
    sys.exit(main())

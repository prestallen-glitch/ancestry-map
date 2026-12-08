#!/usr/bin/env python3
"""Brand web app (repo: ancestry-map): map UI + build API + FamilySearch sign-in + GEDCOM upload.

Two modes, one file, pure Python 3 standard library:

  Local mode (default)       python3 scripts/serve_map.py --open
      Binds 127.0.0.1.  One user (you): sign-in is remembered in
      ~/.ancestry-map/session.json, the map lives in web/data/ancestry_map_data.json,
      and the signed-in-Chromium developer fallback / App Key form are available.

  Hosted mode                HOSTED_MODE=true PUBLIC_BASE_URL=https://example.com python3 scripts/serve_map.py
      Binds 0.0.0.0:$PORT.  Every visitor gets a random 256-bit `ancestry_session`
      cookie (HttpOnly, SameSite=Lax, Secure on https).  Each visitor's sign-in,
      build progress and generated map are kept server-side in memory, keyed by that
      cookie, so visitors never see each other's maps or living relatives.  Idle
      sessions expire after SESSION_TTL_HOURS (default 4).  The App Key comes only
      from FAMILYSEARCH_CLIENT_ID; the config form and browser fallback are off.

Environment
    HOSTED_MODE              true/false (default false)
    PORT                     listen port (default 8000; ANCESTRY_MAP_PORT also works)
    HOST                     bind address (default 0.0.0.0 hosted, 127.0.0.1 local)
    PUBLIC_BASE_URL          e.g. https://ancestry.example.com (OAuth redirect + Host check)
    ALLOWED_HOSTS            extra comma-separated Host values (e.g. the *.onrender.com name)
    FAMILYSEARCH_CLIENT_ID   App Key; FAMILYSEARCH_ENV = production | beta | integration
    SESSION_TTL_HOURS        idle session lifetime (default 4)
    MAX_SESSIONS             cap on concurrent visitor sessions (default 2000)
    MAX_CONCURRENT_JOBS      builds/geocodes running at once (default 2)
    ANCESTRY_MAP_MAX_PEOPLE  ancestor cap per uploaded/built map (default 120)
    MAX_UPLOAD_MB            GEDCOM size limit (default 10)

API
    GET  /api/health             {"ok": true, "mode": "hosted"|"local"}
    GET  /api/status             this visitor's build state + dataset summary
    GET  /api/map-data           this visitor's map JSON (sample map until they make one)
    GET  /view/<token>           a frozen, read-only map snapshot from FROZEN_VIEW_<SLOT>_* env vars (noindex)
    GET  /api/map-standalone     this visitor's map as one self-contained HTML download
    POST /api/geocode-place      {"place": "City, State"} only -> {"found", "lat", "lon"} (frozen pages' "Add missing info";
                                 no session, no person data; rate-limited per IP)
    POST /api/event              anonymous funnel event (allow-listed fields only; no cookie, no IP kept) -> stdout
                                 JSON line + in-memory counters (+ Meta CAPI when META_PIXEL_ID + META_CAPI_ACCESS_TOKEN)
    GET  /stats                  funnel tables, HTTP Basic auth with EVENT_STATS_KEY (404 when unset; noindex)
    GET  /api/event-stats        same as JSON (X-Stats-Key header or ?key=)
    POST /api/build              {"ids": [...], "generations": 6, "refresh": false, "source": "auto|oauth|browser"}
    POST /api/upload-gedcom      raw body (Content-Type: application/octet-stream + X-Filename header)
                                 or JSON {"filename", "content", "maxGenerations"}; optional ?generations=N
    GET  /api/gedcom             uploaded file summary + candidate starting people
    POST /api/gedcom/root        {"rootId": "@I12@", "generations": 6}  re-map the uploaded file
    POST /api/sample             show the sample map again (hosted mode)
    POST /api/session/living-ancestors {"ancestors": [{"id", "birth_place", "birth_year"}]} private upload only:
                                 add/change living direct ancestors' birthplaces (geocoded, map rebuilt)
    GET  /api/auth/status        {hostedMode, configured, authenticated, user, tileConfig, ...}
    GET  /api/config             {brand, tileConfig, poster}  public client configuration
    GET  /api/poster/status      price, sizes, themes, checkout mode, entitlement for this session's map
    POST /api/poster/preview     {size, theme, title, subtitle} -> watermarked SVG (free)
    POST /api/poster/checkout    start checkout (Stripe/Paddle) or "coming soon" when unconfigured
    POST /api/poster/unlock      {"code": "..."} test unlock (POSTER_PREVIEW_UNLOCK_CODE, or local mode)
    POST /api/poster/export      {format: svg|png|pdf, size, theme, title, subtitle} -> 402 unless entitled
    GET  /api/poster/checkout/return   provider redirect target; verifies payment, then back to /
    POST /api/auth/config        local mode only (403 when hosted)
    GET  /api/auth/login | /api/auth/callback   OAuth 2.0 Authorization Code + PKCE
    POST /api/auth/logout        {"forgetData": true} also deletes that user's cached records

Access tokens never leave this process except as the Authorization header to
FamilySearch and as an environment variable for the build subprocess.
"""

from __future__ import annotations

import argparse
import base64
import copy
import hmac
import gzip
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zlib
import webbrowser
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_DIR = Path(__file__).resolve().parent
WEB_DIR = PROJECT_ROOT / "web"
sys.path.insert(0, str(SCRIPT_DIR))

import familysearch_oauth as fso  # noqa: E402
import parse_gedcom
import parse_rmtree  # noqa: E402
import lineage_branches  # noqa: E402
import geocode_places  # noqa: E402
from md_render import legal_page, refund_markdown  # noqa: E402
import brand  # noqa: E402
import poster_entitlement as pe  # noqa: E402
import poster_renderer  # noqa: E402
import lc_events  # noqa: E402
from build_ancestry_map import (  # noqa: E402
    DATA_DIR, DEFAULT_OUTPUT, EXIT_AUTH, GEOCODE_CACHE_PATH, MAX_GENERATIONS,
    parse_ids, render_standalone, user_cache_path, write_standalone,
)
from cdp_client import browser_available  # noqa: E402


def _env_bool(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


DATA_PATH = DEFAULT_OUTPUT  # local mode map file
EXAMPLE_MAP_PATH = Path(os.environ.get("ANCESTRY_MAP_EXAMPLE_MAP") or DATA_DIR / "example_map.json")
COOKIE_NAME = "ancestry_session"
SID_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # secrets.token_urlsafe(32) = 256 bits

SERVER: dict[str, Any] = {
    "hosted": False,
    "port": 8000,
    "host": "127.0.0.1",
    "public_base": "",
    "session_ttl": 4 * 3600,
    "max_sessions": 2000,
    "max_people": 120,
    "max_upload": 10 * 1024 * 1024,
    "geocode_cap": 150,
}
JOB_SLOTS = threading.BoundedSemaphore(2)
_browser_cache: dict[str, Any] = {"value": None, "checked": 0.0}
_example_cache: dict[str, Any] = {"data": None}
POSTERS = pe.PosterEntitlementStore()
_checkout: dict[str, Any] = {"provider": None}
GEOAPIFY_ATTRIBUTION = ('Powered by <a href="https://www.geoapify.com/" target="_blank" rel="noopener">Geoapify</a> | '
                        '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors')
TILE_STYLE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")


def tile_config() -> dict[str, Any]:
    """Public Leaflet tile settings. Only GEOAPIFY_TILE_KEY (a browser-visible key meant for
    tiles) is ever exposed; the server-side GEOAPIFY_API_KEY used for geocoding never is."""
    key = (os.environ.get("GEOAPIFY_TILE_KEY") or "").strip()
    style = (os.environ.get("GEOAPIFY_TILE_STYLE") or "osm-bright-smooth").strip().lower()
    if not TILE_STYLE_RE.match(style):
        style = "osm-bright-smooth"
    if not key or not re.match(r"^[A-Za-z0-9_-]{8,128}$", key):
        return {"provider": "default"}
    base = f"https://maps.geoapify.com/v1/tile/{style}/{{z}}/{{x}}/{{y}}"
    q = "?apiKey=" + urllib.parse.quote(key, safe="")
    return {"provider": "geoapify", "style": style, "tileUrl": base + ".png" + q, "retinaUrl": base + "@2x.png" + q,
            "attribution": GEOAPIFY_ATTRIBUTION, "maxZoom": 20}


def checkout_provider() -> pe.CheckoutProvider:
    if _checkout["provider"] is None:
        _checkout["provider"] = pe.checkout_provider_from_env()
    return _checkout["provider"]


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hosted() -> bool:
    return bool(SERVER["hosted"])


def browser_fallback() -> bool:
    if hosted():
        return False
    if time.time() - _browser_cache["checked"] > 15:
        _browser_cache["value"] = browser_available()
        _browser_cache["checked"] = time.time()
    return bool(_browser_cache["value"])


# ---------------------------------------------------------------- visitors


def _idle_job() -> dict[str, Any]:
    return {
        "state": "idle", "message": "Ready.", "kind": None, "ids": [], "generations": None,
        "refresh": False, "source": None, "authRequired": False, "updatedAt": None,
        "startedAt": None, "progress": [], "partialVersion": 0,
    }


class Visitor:
    """Everything that belongs to one browser: sign-in, job, map, uploaded GEDCOM."""

    def __init__(self, sid: str, persist_auth: bool = False) -> None:
        self.id = sid
        self.created = self.last_seen = time.time()
        self.lock = threading.RLock()
        self.pending = fso.PendingLogins()
        self.auth = fso.SessionStore(persist=persist_auth)
        self.job = _idle_job()
        self.map_data: dict[str, Any] | None = None  # hosted mode only
        # {"source", "filename", "rootId", "candidates", ...}; "source" = the records read from the visitor's
        # upload, held ONLY in this process's memory (the uploaded file itself is deleted right after reading).
        self.gedcom: dict[str, Any] | None = None
        self.workdir: Path | None = None
        # Private uploaded session only: the parsed tree behind the current map (so living relatives'
        # birthplaces can be added without re-uploading) and the visitor's own edits to them.
        self.tree: dict[str, Any] | None = None
        self.living_overrides: dict[str, dict[str, Any]] = {}

    def touch(self) -> None:
        self.last_seen = time.time()

    def busy(self) -> bool:
        return self.job["state"] == "running"

    def ensure_workdir(self) -> Path:
        with self.lock:
            if not self.workdir or not self.workdir.exists():
                self.workdir = Path(tempfile.mkdtemp(prefix="ancestry-visitor-"))
            return self.workdir

    def set_job(self, **changes: Any) -> None:
        with self.lock:
            self.job.update(changes)
            self.job["updatedAt"] = now()

    def add_progress(self, text: str) -> None:
        with self.lock:
            self.job["progress"].append(text)
            self.job["progress"] = self.job["progress"][-40:]
            self.job["message"] = text
            self.job["updatedAt"] = now()

    def forget_gedcom(self) -> None:
        with self.lock:
            self.gedcom = None
            self.tree = None
            self.living_overrides = {}

    def destroy(self) -> None:
        POSTERS.revoke_session(self.id)
        with self.lock:
            self.auth.clear()
            self.map_data = None
            self.gedcom = None
            self.tree = None
            self.living_overrides = {}
            if self.workdir:
                shutil.rmtree(self.workdir, ignore_errors=True)
                self.workdir = None


class VisitorStore:
    """Thread-safe server-side session store keyed by the random cookie value."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, Visitor] = {}
        self._last_sweep = 0.0

    def get(self, sid: str | None) -> Visitor | None:
        if not sid or not SID_RE.match(sid):
            return None
        with self._lock:
            v = self._items.get(sid)
            if v and time.time() - v.last_seen > SERVER["session_ttl"] and not v.busy():
                self._items.pop(sid, None)
                v.destroy()
                return None
            if v:
                v.touch()
            return v

    def create(self) -> Visitor:
        self.sweep()
        v = Visitor(secrets.token_urlsafe(32))
        evicted: list[Visitor] = []
        with self._lock:
            while len(self._items) >= SERVER["max_sessions"]:
                idle = [x for x in self._items.values() if not x.busy()] or list(self._items.values())
                oldest = min(idle, key=lambda x: x.last_seen)
                evicted.append(self._items.pop(oldest.id))
            self._items[v.id] = v
        for old in evicted:
            old.destroy()
        return v

    def sweep(self, force: bool = False) -> int:
        if not force and time.time() - self._last_sweep < 60:
            return 0
        self._last_sweep = time.time()
        cutoff = time.time() - SERVER["session_ttl"]
        with self._lock:
            dead = [v for v in self._items.values() if v.last_seen < cutoff and not v.busy()]
            for v in dead:
                self._items.pop(v.id, None)
        for v in dead:
            v.destroy()
        return len(dead)

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


VISITORS = VisitorStore()
LOCAL: Visitor | None = None  # the single local-mode visitor


def _sweeper() -> None:
    while True:
        time.sleep(300)
        try:
            VISITORS.sweep(force=True)
            POSTERS.sweep()
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------- maps


MAX_SAMPLE_JSON_BYTES = 8 * 1024 * 1024  # decompressed cap for DEFAULT_SAMPLE_JSON_GZ_B64


# ------------------------------------------------------------ frozen read-only snapshots (/view/<token>)
#
# A snapshot is one complete standalone HTML page (build_ancestry_map.render_standalone(read_only=True))
# kept in the host's environment, never in git:
#   FROZEN_VIEW_<SLOT>_TOKEN                  unguessable URL token (>= 16 chars of A-Z a-z 0-9 _ -)
#   FROZEN_VIEW_<SLOT>_HTML_GZ_B64            gzip-compressed, base64-encoded HTML
#   FROZEN_VIEW_<SLOT>_HTML_GZ_B64_1, _2, ... optional chunks, appended in order after the base value
# Because the HTML is frozen, later redesigns of web/ never change a shared link; removing the
# token variable (or the HTML) revokes it on the next restart.

FROZEN_TOKEN_ENV = re.compile(r"^FROZEN_VIEW_(.+)_TOKEN$")
FROZEN_TOKEN_OK = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
MAX_FROZEN_HTML_BYTES = 16 * 1024 * 1024
_frozen: dict[str, Any] = {"slots": None}


def load_frozen_views(environ: dict[str, str] | None = None) -> list[tuple[bytes, bytes, bytes]]:
    """[(token, gzip_bytes, html_bytes)] for every valid FROZEN_VIEW_<SLOT>_* slot in the environment."""
    env = os.environ if environ is None else environ
    slots: list[tuple[bytes, bytes, bytes]] = []
    for key in sorted(env):
        m = FROZEN_TOKEN_ENV.match(key)
        if not m:
            continue
        slot, token = m.group(1), (env.get(key) or "").strip()
        base = f"FROZEN_VIEW_{slot}_HTML_GZ_B64"
        parts = [env.get(base) or ""]
        i = 1
        while env.get(f"{base}_{i}") is not None:
            parts.append(env[f"{base}_{i}"])
            i += 1
        text = "".join("".join(part.split()) for part in parts)
        try:
            if not FROZEN_TOKEN_OK.match(token):
                raise ValueError("token is too short or has unsupported characters")
            raw = base64.b64decode(text, validate=True)
            unpacker = zlib.decompressobj(16 + zlib.MAX_WBITS)
            body = unpacker.decompress(raw, MAX_FROZEN_HTML_BYTES + 1)
            if not body or len(body) > MAX_FROZEN_HTML_BYTES or unpacker.unconsumed_tail:
                raise ValueError("HTML is empty or too large")
        except (ValueError, zlib.error) as exc:
            print(f"Frozen view slot {slot!r} ignored: {exc}", file=sys.stderr, flush=True)  # never prints the token
            continue
        slots.append((token.encode("ascii"), raw, body))
    return slots


def frozen_view(token: str) -> tuple[bytes, bytes] | None:
    """(gzip_bytes, html_bytes) for a token, compared in constant time across every configured slot."""
    if _frozen["slots"] is None:
        _frozen["slots"] = load_frozen_views()
    candidate = token.encode("utf-8", "ignore")
    found = None
    for tok, gz, body in _frozen["slots"]:
        if hmac.compare_digest(candidate, tok):
            found = (gz, body)
    return found


def decode_sample_json(encoded: str) -> dict[str, Any] | None:
    """Decode a gzip-compressed, base64-encoded map JSON (DEFAULT_SAMPLE_JSON_GZ_B64).

    Returns None (so the built-in "Example Family" is used) when the text is empty, is not
    valid base64/gzip/JSON, is too large once unpacked, or is not a map (no markers list).
    """
    text = "".join((encoded or "").split())
    if not text:
        return None
    try:
        raw = base64.b64decode(text, validate=True)
        unpacker = zlib.decompressobj(16 + zlib.MAX_WBITS)
        body = unpacker.decompress(raw, MAX_SAMPLE_JSON_BYTES + 1)
        if len(body) > MAX_SAMPLE_JSON_BYTES or unpacker.unconsumed_tail:
            return None
        data = json.loads(body.decode("utf-8"))
    except (ValueError, zlib.error, OSError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("markers"), list) or not isinstance(data.get("yearBounds"), dict):
        return None
    data["isExampleData"] = True  # always presented as the example, never as the visitor's own map
    return data


def example_map() -> dict[str, Any] | None:
    """The map every visitor sees until they upload their own.

    If the DEFAULT_SAMPLE_JSON_GZ_B64 environment variable holds a valid map it is used;
    otherwise (unset, empty or unreadable) the built-in "Example Family" from
    data/sample_ancestry.ged is. Remove the variable to flip back, no code change needed.
    """
    if _example_cache["data"] is None:
        override = decode_sample_json(os.environ.get("DEFAULT_SAMPLE_JSON_GZ_B64") or "")
        if override is not None:
            _example_cache["data"] = override
            return override
        try:
            _example_cache["data"] = json.loads(EXAMPLE_MAP_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    return _example_cache["data"]


def _with_branches(data: dict[str, Any] | None) -> dict[str, Any] | None:
    """Maps built before family-line filtering get their branch tags on the fly, and maps built
    before mapSchema 3 (e.g. a DEFAULT_SAMPLE_JSON_GZ_B64 override) get the ancestor-card fields
    (birth/death, relationship, father_id/mother_id, line/parent_role)."""
    if data is not None and "branches" not in data:
        try:
            lineage_branches.apply_to_map(data)
        except Exception:  # noqa: BLE001 - a map without filters is still a map
            pass
    if data is not None and (data.get("meta") or {}).get("mapFields") != 3:
        try:
            geocode_places.enrich_map_fields(data)
        except Exception:  # noqa: BLE001 - an older map still draws without the extra fields
            pass
    return data


def get_map(v: Visitor) -> dict[str, Any] | None:
    if hosted():
        return _with_branches(v.map_data or example_map())
    try:
        return _with_branches(json.loads(DATA_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return _with_branches(example_map())


def store_map(v: Visitor, data: dict[str, Any]) -> None:
    if hosted():
        with v.lock:
            v.map_data = data
        return
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA_PATH.with_name(DATA_PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, DATA_PATH)
    try:
        write_standalone(data)
    except OSError:
        pass


def dataset_summary(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if not data:
        return None
    meta = data.get("meta", {})
    return {
        "startIds": meta.get("startIds") or meta.get("rootIds") or [],
        "rootNames": meta.get("rootNames") or [],
        "generations": meta.get("generationsRequested") or meta.get("maxGenerations"),
        "personCount": meta.get("personCount"),
        "generationScheme": meta.get("generationScheme"),
        "dataSource": meta.get("dataSource") or ("gedcom" if meta.get("sourceName") else None),
        "sourceName": meta.get("sourceName"),
        "isExampleData": bool(data.get("isExampleData")),
        "builtAt": meta.get("mapGeneratedAt"),
        "livingExcludedCount": meta.get("livingExcludedCount") or 0,
        "placeIssues": ((data.get("placeHealth") or {}).get("counts") or {}).get("total"),
    }


def private_living(data: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]] | None:
    """The living-relatives report of a visitor's OWN uploaded map (None for the public example)."""
    if not data or data.get("isExampleData") or not (data.get("meta") or {}).get("privateSession"):
        return None
    report = data.get("livingAncestors") or {}
    return {"editable": list(report.get("editable") or []), "missing": list(report.get("missing") or [])}


def living_note(data: dict[str, Any] | None) -> str:
    n = int(((data or {}).get("meta") or {}).get("livingExcludedCount") or 0)
    return f"; {n} living {'person' if n == 1 else 'people'} excluded for privacy" if n else ""


def snapshot(v: Visitor) -> dict[str, Any]:
    with v.lock:
        out = dict(v.job)
        out["progress"] = list(v.job["progress"])[-12:]
        gedcom = dict(v.gedcom) if v.gedcom else None
    data = get_map(v)
    out["dataset"] = dataset_summary(data)
    out["hostedMode"] = hosted()
    living = private_living(data)
    out["privateSession"] = living is not None
    if living is not None:
        out["editable_living_ancestors"] = living["editable"]
        out["missing_living_ancestors"] = living["missing"]
    out["gedcom"] = {k: gedcom.get(k) for k in ("filename", "rootId", "totalPeople", "generations", "rootBirthplace")} if gedcom else None
    return out


# -------------------------------------------------------------------- jobs


def redact_places(line: str) -> str:
    """Geocoder diagnostics quote the place they looked up; keep only the provider + error."""
    return re.sub(r"""for (['"]).*?\1""", "for [place]", line)


JOB_TIMEOUT_S = int(os.environ.get("ANCESTRY_MAP_JOB_TIMEOUT") or 1800)


def run_job(v: Visitor, cmd: list[str], env: dict[str, str], on_success: Callable[[], str],
            cleanup: Callable[[], None] | None = None, oauth: bool = False,
            on_partial: Callable[[], None] | None = None) -> None:
    """Run a build/geocode subprocess for one visitor, streaming progress into its state."""
    error_lines: list[str] = []
    code = -1
    try:
        if not JOB_SLOTS.acquire(blocking=False):
            v.add_progress("Waiting for a free slot (other maps are being built)…")
            JOB_SLOTS.acquire()
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(PROJECT_ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, env=env,
            )
            assert proc.stdout is not None
            # A hung build is killed so its private scratch files are still cleaned up (finally below).
            watchdog = threading.Timer(JOB_TIMEOUT_S, proc.kill)
            watchdog.daemon = True
            watchdog.start()
            for raw in proc.stdout:
                line = raw.rstrip()
                if not line:
                    continue
                if line.startswith("PROGRESS: "):
                    v.add_progress(line[len("PROGRESS: "):])
                elif line.startswith("PARTIAL: ") and on_partial:
                    try:
                        on_partial()
                    except Exception as exc:  # noqa: BLE001 - a bad partial must never fail the build
                        print(f"[partial] skipped: {type(exc).__name__}", file=sys.stderr, flush=True)
                elif line.startswith(("  Geocoder error", "  Geocoder config error", "  Geocoding cap")):
                    # Operator diagnostics (visible in the host's logs), with the place text redacted.
                    print(f"[geocode] {redact_places(line.strip())}", file=sys.stderr, flush=True)
                elif line.startswith("ERROR") or "Traceback" in line or "Error" in line:
                    error_lines.append(line)
            code = proc.wait()
            watchdog.cancel()
        finally:
            JOB_SLOTS.release()
        if code == 0:
            message = on_success()
            v.set_job(state="done", authRequired=False, message=message)
            return
        detail = error_lines[-1] if error_lines else f"build exited with code {code}"
        detail = detail.replace("ERROR: ", "").replace("AUTH_REQUIRED: ", "")
        if code == EXIT_AUTH:
            if oauth:
                v.auth.clear()  # token rejected: sign in again
            v.set_job(state="error", authRequired=True, message=detail)
        else:
            v.set_job(state="error", message=detail)
    except Exception as exc:  # noqa: BLE001
        v.set_job(state="error", message=f"Map build failed: {exc}")
    finally:
        if cleanup:
            cleanup()


def child_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in ("FAMILYSEARCH_ACCESS_TOKEN", "ANCESTRY_MAP_USER_KEY"):
        env.pop(key, None)
    if hosted():
        env["ANCESTRY_MAP_DISABLE_BROWSER"] = "1"
        env["ANCESTRY_MAP_GEOCODE_CACHE"] = str(GEOCODE_CACHE_PATH)  # shared, public place names only
        env.setdefault("ANCESTRY_MAP_MAX_GEOCODE_QUERIES", str(SERVER["geocode_cap"]))
    return env


def try_start(v: Visitor, **job: Any) -> bool:
    with v.lock:
        if v.busy():
            return False
        v.job = _idle_job()
        v.job.update(state="running", startedAt=now(), updatedAt=now(), **job)
        return True


def start_build(v: Visitor, ids: list[str], generations: int, refresh: bool, mode: str,
                session: dict[str, Any] | None, root_birthplace: bool = True) -> None:
    cmd = [sys.executable, "-u", str(SCRIPT_DIR / "build_ancestry_map.py"),
           "--ids", ",".join(ids), "--generations", str(generations), "--source", mode]
    if refresh:
        cmd.append("--refresh")
    if not root_birthplace:
        cmd.append("--no-root-birthplace")
    env = child_env()
    if mode == "oauth" and session:
        # Token goes to the child through its environment only - never argv, logs or files.
        env["FAMILYSEARCH_ACCESS_TOKEN"] = session["access_token"]
        env["ANCESTRY_MAP_USER_KEY"] = session["cacheKey"]
        env["FAMILYSEARCH_API_BASE"] = session["api_base"]

    if hosted():
        # Private per-build scratch dir: person cache + output vanish when the build ends.
        tmp = Path(tempfile.mkdtemp(prefix="ancestry-build-"))
        out = tmp / "map.json"
        env.update(ANCESTRY_MAP_DATA_DIR=str(tmp), ANCESTRY_MAP_OUTPUT=str(out),
                   ANCESTRY_MAP_STANDALONE=str(tmp / "standalone.html"))

        def ok() -> str:
            data = json.loads(out.read_text(encoding="utf-8"))
            store_map(v, data)
            return f"Map ready: {data.get('meta', {}).get('personCount', '?')} ancestors{living_note(data)}."

        def cleanup() -> None:
            shutil.rmtree(tmp, ignore_errors=True)
    else:
        cmd.append("--standalone")

        def ok() -> str:
            info = dataset_summary(get_map(v)) or {}
            return (f"Map ready: {info.get('personCount', '?')} ancestors for {', '.join(info.get('rootNames') or ids)}"
                    f"{living_note(get_map(v))}.")

        cleanup = None  # type: ignore[assignment]

    threading.Thread(target=run_job, args=(v, cmd, env, ok, cleanup, mode == "oauth"), daemon=True).start()


def start_gedcom_map(v: Visitor, tree: dict[str, Any]) -> None:
    """Geocode a parsed GEDCOM tree in the background and store the map for this visitor."""
    tmp = Path(tempfile.mkdtemp(prefix="ancestry-gedcom-"))
    parsed, out = tmp / "parsed.json", tmp / "map.json"
    tree = {k: val for k, val in tree.items() if k != "candidates"}
    with v.lock:
        v.tree = tree  # private, in memory; dropped on a new upload, Clear my data or session expiry
    try:
        write_private(parsed, json.dumps(tree, ensure_ascii=False))  # handed to the geocoder subprocess only
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    cmd = [sys.executable, "-u", str(SCRIPT_DIR / "geocode_places.py"),
           "--input", str(parsed), "--output", str(out), "--cache", str(GEOCODE_CACHE_PATH)]
    if _env_bool("ANCESTRY_MAP_GEOCODE_OFFLINE"):
        cmd.append("--no-network")
    elif hosted():
        cmd += ["--partial-output", str(tmp / "partial.json")]

    partial_out = tmp / "partial.json"
    partial_n = [0]

    def decorate(data: dict[str, Any]) -> dict[str, Any]:
        data["isExampleData"] = False
        meta = data.setdefault("meta", {})
        for key in ("rootIds", "rootNames", "generationsRequested", "generationScheme", "sourceName",
                    "truncatedToMaxPeople", "totalPeopleInFile", "livingExcludedCount", "rootIsLiving", "rootAnchor",
                    "privateSession", "livingShownPrivately"):
            if tree["meta"].get(key) is not None:
                meta[key] = tree["meta"][key]
        meta["startIds"] = tree["meta"].get("rootIds") or []
        meta["dataSource"] = "gedcom"
        meta["mapGeneratedAt"] = now()
        return data

    def partial() -> None:
        """Hosted only: show what's located so far while the rest geocodes (the map stays private to this visitor)."""
        if not hosted() or not partial_out.exists():
            return
        data = decorate(json.loads(partial_out.read_text(encoding="utf-8")))
        partial_n[0] += 1
        store_map(v, data)
        v.set_job(partialVersion=partial_n[0])

    def ok() -> str:
        data = decorate(json.loads(out.read_text(encoding="utf-8")))
        meta = data["meta"]
        store_map(v, data)
        note = ""
        if meta.get("truncatedToMaxPeople"):
            note = f" (limited to {meta['truncatedToMaxPeople']} people)"
        living = int(meta.get("livingExcludedCount") or 0)
        if living:
            note += f"; {living} living {'person' if living == 1 else 'people'} excluded for privacy"
        shown = int(meta.get("livingShownPrivately") or 0)
        if shown:
            note += f"; {shown} living direct {'ancestor' if shown == 1 else 'ancestors'} shown privately (only you can see them)"
        missing = len(meta.get("ungeocodedPlaces") or [])
        if missing:
            note += f"; {missing} place{'s' if missing != 1 else ''} couldn't be located"
        return f"Map ready: {meta.get('personCount', len(data.get('people', [])))} people from {meta.get('sourceName')}{note}."

    env = child_env()
    threading.Thread(
        target=run_job, args=(v, cmd, env, ok, lambda: shutil.rmtree(tmp, ignore_errors=True)),
        kwargs={"on_partial": partial}, daemon=True,
    ).start()


def _flag(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("0", "false", "no", "off")


# Default depth: 6 levels counting the starting person = Gen 0..5 = five ancestor generations above
# you (parents, grandparents, great-, 2nd great-, 3rd great-grandparents). The UI words this as
# "5 ancestor gens (to 3rd great-grandparents)". A deeper file isn't cut to ~10 people when parents
# and grandparents are living. ANCESTRY_MAP_MAX_PEOPLE still caps the size.
DEFAULT_MAP_GENERATIONS = 6

TREE_EXTS = (".ged", ".gedcom", ".rmtree")


def unzip_tree(raw: bytes, limit: int) -> tuple[str, bytes]:
    """Take the family-tree file out of a .zip (Ancestry's GEDCOM download, or a zipped
    RootsMagic .rmtree): the first .ged/.gedcom/.rmtree member, size-capped (zip-bomb safe)."""
    import io
    import zipfile

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ValueError("That .zip file couldn't be opened. Unzip it and upload the .ged or .rmtree file inside.") from exc
    members = [i for i in zf.infolist() if not i.is_dir() and i.filename.lower().endswith(TREE_EXTS)
               and "__macosx" not in i.filename.lower()]
    if not members:
        raise ValueError("No .ged or .rmtree file was found inside that .zip. Unzip it and upload the file inside.")
    info = members[0]
    too_big = f"The file inside that .zip is larger than {limit // (1024 * 1024)} MB."
    if info.file_size > limit:
        raise ValueError(too_big)
    with zf.open(info) as fh:
        data = fh.read(limit + 1)  # never trust the header size (zip bombs)
    if len(data) > limit:
        raise ValueError(too_big)
    return os.path.basename(info.filename), data


def unzip_gedcom(raw: bytes, limit: int) -> bytes:
    """Backwards-compatible wrapper: the tree file's bytes from a .zip."""
    return unzip_tree(raw, limit)[1]


def sniff_upload(raw: bytes, filename: str) -> tuple[str, Any, str]:
    """Uploaded bytes -> ("rmtree", bytes, filename) or ("gedcom", text, filename).

    Accepts a GEDCOM .ged, a RootsMagic .rmtree (SQLite), or a .zip holding either."""
    if raw[:4] == b"PK\x03\x04":
        member, raw = unzip_tree(raw, max(SERVER.get("max_upload") or 0, 1) * 2)
        filename = clean_filename(member) if member else filename
    if parse_rmtree.is_sqlite(raw):
        if not filename.lower().endswith(".rmtree"):
            filename = os.path.splitext(filename)[0] + ".rmtree"
        return "rmtree", raw, filename
    if filename.lower().endswith(".rmtree"):
        raise ValueError("That .rmtree file isn't a RootsMagic database (it may be damaged). Open it in RootsMagic, "
                         "or export a .ged file (File → Export Data → GEDCOM File).")
    if filename.lower().endswith(".zip"):
        filename = filename[:-4] + ".ged"
    return "gedcom", decode_upload(raw), filename


def decode_upload(raw: bytes) -> str:
    if raw[:4] == b"PK\x03\x04":
        raw = unzip_gedcom(raw, max(SERVER.get("max_upload") or 0, 1) * 2)
    text = parse_gedcom.decode_gedcom_bytes(raw)
    if "0 HEAD" not in text[:2000] and " INDI" not in text:
        raise ValueError("That doesn't look like a GEDCOM file. Upload a .ged file (from FamilySearch, Ancestry, "
                         "MyHeritage, Gramps or similar) or a RootsMagic .rmtree file.")
    return text


UPLOAD_TMP_PREFIX = "lc-upload-"


def write_private(path: Path, data: bytes | str) -> None:
    """Write an uploaded tree file with 0600 permissions (a private temp dir, deleted right after reading)."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data.encode("utf-8") if isinstance(data, str) else data)


def read_upload_source(fmt: str, content: Any) -> dict[str, Any]:
    """Read every person/family record out of a visitor's uploaded tree.

    GEDCOM text is parsed in memory. A RootsMagic .rmtree is a SQLite database, which can only be
    read from a file: it is written to a private 0600 temp dir and that dir is deleted in `finally`
    the moment reading ends - on success, on a parse error, and on any other exception. The returned
    records live only in this process's memory (the visitor's session), never on disk."""
    if fmt == "rmtree":
        tmpdir = Path(tempfile.mkdtemp(prefix=UPLOAD_TMP_PREFIX))
        try:
            path = tmpdir / "upload.rmtree"
            write_private(path, content)
            people, families, info = parse_rmtree.read_rmtree_source(path)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        return {"format": "rmtree", "people": people, "families": families, "info": info}
    people, families = parse_gedcom.read_gedcom_source(content)
    return {"format": "gedcom", "people": people, "families": families, "info": None}


def tree_from_source(src: dict[str, Any], filename: str, root_id: str | None, generations: int,
                     include_root_birthplace: bool,
                     overrides: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Build a visitor's OWN map tree from their in-memory upload records. Uploads are private sessions:
    living direct ancestors (you .. great-grandparents) stay in so the tree connects; everyone else
    living is excluded. The public example map and frozen /view pages never go through here."""
    keep = geocode_places.PRIVATE_LIVING_GENERATIONS
    people, families = copy.deepcopy(src["people"]), copy.deepcopy(src["families"])
    if src["format"] == "rmtree":
        tree = parse_rmtree.tree_from_rmtree_source(
            people, families, copy.deepcopy(src["info"]), filename, root_id=root_id, max_generations=generations - 1,
            max_people=SERVER["max_people"], include_root_birthplace=include_root_birthplace,
            keep_living_generations=keep)
    else:
        tree = parse_gedcom.tree_from_people(people, families, filename, root_id, generations - 1, SERVER["max_people"],
                                             True, include_root_birthplace, keep_living_generations=keep)
    geocode_places.ensure_direct_ancestor_slots(tree)
    apply_living_overrides(tree, overrides or {})
    return tree


MAX_LIVING_EDITS = 15


def apply_living_overrides(tree: dict[str, Any], overrides: dict[str, dict[str, Any]]) -> int:
    """Put the visitor's own edits on living direct ancestors (private session): birthplace / birth year,
    "they are deceased" (+ death date / place), and a replacement FamilySearch ID."""
    changed = 0
    for p in tree.get("people") or []:
        o = overrides.get(p.get("id"))
        if not o or not p.get("livingPrivate"):
            continue
        birth = dict(p.get("birth") or {})
        if o.get("place"):
            birth["place"] = o["place"]
        if "year" in o:
            birth["year"] = o["year"]
            if o.get("date") and o["year"] is not None:
                birth["date"] = o["date"]
            elif o["year"] is None or str(o["year"]) not in str(birth.get("date") or ""):
                birth["date"] = str(o["year"]) if o["year"] else None
        p["birth"] = birth if (birth.get("place") or birth.get("year")) else None
        if o.get("deceased"):
            death = dict(p.get("death") or {})
            if o.get("death_place"):
                death["place"] = o["death_place"]
            if o.get("death_year") is not None:
                death["year"] = o["death_year"]
                death["date"] = o.get("death_date") or str(o["death_year"])
            p["death"] = death if (death.get("place") or death.get("year") or death.get("date")) else None
            p["deathRecorded"] = True
            p["markedDeceased"] = True
            p["living"] = False
            p["livingReason"] = "marked deceased by you"
        if o.get("fs_id"):
            p["fsftid"] = o["fs_id"]
            p["fsIdReplaced"] = True
        changed += 1
    return changed


def _lookup_from_map(data: dict[str, Any]) -> dict[str, dict[str, Any] | None]:
    """Every place -> coordinates a built map already holds (no geocoder calls needed to rebuild it)."""
    lookup: dict[str, dict[str, Any] | None] = {}
    for p in data.get("people") or []:
        for key in ("birth", "death", "burial"):
            ev = p.get(key) or {}
            place = geocode_places.normalize_place(ev.get("place"))
            if place and ev.get("lat") is not None and ev.get("lon") is not None:
                lookup[place] = {"lat": ev["lat"], "lon": ev["lon"], "display_name": ev.get("displayName")}
    for place in (data.get("meta") or {}).get("ungeocodedPlaces") or []:
        lookup.setdefault(place, None)
    return lookup


def public_safe_map(v: Visitor, data: dict[str, Any]) -> dict[str, Any]:
    """A private session's map with the usual strict living-person exclusion re-applied, for
    anything that leaves the browser session (the downloadable standalone HTML). The starting
    person becomes the anonymous "You (birthplace)" anchor; other living relatives vanish."""
    if not (data.get("meta") or {}).get("privateSession"):
        return data
    with v.lock:
        tree = json.loads(json.dumps(v.tree)) if v.tree else None
    if tree is None:  # no tree to re-derive from: drop the living people outright
        data = json.loads(json.dumps(data))
        gone = {p["id"] for p in data.get("people") or [] if p.get("living")}
        data["people"] = [p for p in data.get("people") or [] if p["id"] not in gone]
        data["markers"] = [m for m in data.get("markers") or [] if m.get("personId") not in gone]
        data["edges"] = [e for e in data.get("edges") or [] if not gone & {e.get("childId"), e.get("parentId")}]
        data.pop("livingAncestors", None)
        data["meta"].pop("privateSession", None)
        return data
    meta = tree.setdefault("meta", {})
    meta.pop("privateSession", None)
    for p in tree.get("people") or []:
        if p.pop("livingPrivate", None):
            p.pop("isRootAnchor", None)
    parse_gedcom.exclude_living(tree, keep_root_birthplace=bool((v.gedcom or {}).get("rootBirthplace", True)))
    still_used = set(geocode_places.collect_places(tree))
    lookup = {k: val for k, val in _lookup_from_map(data).items() if k in still_used}
    ungeocoded = [p for p in (data.get("meta") or {}).get("ungeocodedPlaces") or [] if p in still_used]
    safe = geocode_places.build_map_data(tree, lookup, ungeocoded, False)
    safe["isExampleData"] = False
    return safe


def rebuild_private_map(v: Visitor, data: dict[str, Any], new_places: list[str]) -> tuple[dict[str, Any], dict[str, bool]]:
    """Rebuild a private map in-process after living-relative edits: reuse every coordinate the
    current map already holds, geocode only the newly typed places (shared place-name cache)."""
    lookup = _lookup_from_map(data)
    offline = _env_bool("ANCESTRY_MAP_GEOCODE_OFFLINE")
    cache = geocode_places.load_cache([PROJECT_ROOT / "data" / "sample_geocode_cache.json"])
    for key, value in geocode_places.load_cache([GEOCODE_CACHE_PATH]).items():
        if geocode_places.cache_hit(value):
            cache[key] = value
    client = geocode_places.GeocoderClient(enabled=not offline)
    found: dict[str, bool] = {}
    for raw in new_places:
        place = geocode_places.normalize_place(raw)
        if not place:
            continue
        hit = lookup.get(place) or geocode_places.geocode_place(place, cache, client)
        lookup[place] = hit
        found[place] = bool(hit)
    if client.queries:
        geocode_places.save_cache_merged(GEOCODE_CACHE_PATH, cache)  # place names + coordinates only
    with v.lock:
        tree = v.tree
    ungeocoded = sorted(p for p, hit in lookup.items() if not hit)
    rebuilt = geocode_places.build_map_data(tree, lookup, ungeocoded, False)
    rebuilt["isExampleData"] = False
    meta = rebuilt.setdefault("meta", {})
    for key in ("startIds", "dataSource", "sourceName", "rootNames", "generationsRequested", "totalPeopleInFile",
                "truncatedToMaxPeople"):
        if (data.get("meta") or {}).get(key) is not None:
            meta[key] = data["meta"][key]
    meta["livingEditedAt"] = now()
    return rebuilt, found


GEOCODE_PLACE_MAX = 120
GEOCODE_SOURCE_NAMES = {"geoapify", "nominatim", "open-meteo", "locationiq", "mapbox", "cache"}
GEOCODE_RATE = {"window": 60.0, "max": 30}
_geocode_hits: dict[str, list[float]] = {}
_geocode_lock = threading.Lock()


def _geocode_rate_ok(ip: str) -> bool:
    """At most GEOCODE_RATE["max"] place lookups per client IP per minute (in memory)."""
    now_t = time.monotonic()
    with _geocode_lock:
        recent = [t for t in _geocode_hits.get(ip, []) if now_t - t < GEOCODE_RATE["window"]]
        if len(recent) >= GEOCODE_RATE["max"]:
            _geocode_hits[ip] = recent
            return False
        recent.append(now_t)
        _geocode_hits[ip] = recent
        if len(_geocode_hits) > 5000:
            _geocode_hits.clear()
        return True


def lookup_place_only(place: str) -> dict[str, Any] | None:
    """Place name -> coordinates from the shared place cache, falling back to the configured geocoder.
    Only the place-name cache is written (place names + coordinates, never people)."""
    offline = _env_bool("ANCESTRY_MAP_GEOCODE_OFFLINE")
    cache = geocode_places.load_cache([PROJECT_ROOT / "data" / "sample_geocode_cache.json"])
    for key, value in geocode_places.load_cache([GEOCODE_CACHE_PATH]).items():
        if geocode_places.cache_hit(value):
            cache[key] = value
    client = geocode_places.GeocoderClient(enabled=not offline)
    hit = geocode_places.geocode_place(place, cache, client)
    if client.queries:
        geocode_places.save_cache_merged(GEOCODE_CACHE_PATH, cache)
    return hit


def clean_filename(name: str) -> str:
    base = os.path.basename(urllib.parse.unquote(name or "")).strip() or "family-tree.ged"
    base = re.sub(r"[^\w.\- ()]+", "_", base)[:80]
    return base


# ------------------------------------------------------------------ helpers


# Legal pages are rendered from the Markdown drafts (bundled in the Docker image via COPY . /app).
LEGAL_PAGES = {
    "/privacy": ("Privacy Policy", PROJECT_ROOT / "docs" / "ops" / "privacy-policy-draft.md"),
    "/terms": ("Terms of Service", PROJECT_ROOT / "docs" / "ops" / "terms-of-service-draft.md"),
    # Generated from the Terms' §8.1 price + §8.4 refund terms (see md_render.refund_markdown).
    "/refund": ("Refund Policy", PROJECT_ROOT / "docs" / "ops" / "terms-of-service-draft.md"),
}


def page(title: str, body: str) -> bytes:
    return (
        "<!doctype html><meta charset='utf-8'><title>" + html.escape(title) + "</title>"
        "<body style='font-family:system-ui;background:#12100e;color:#f3ead8;padding:40px'>"
        "<h2>" + html.escape(title) + "</h2><p>" + body + "</p></body>"
    ).encode()


LOOPBACK = ("127.0.0.1", "localhost", "::1")
COMPRESSIBLE_TYPES = {"application/json", "text/html", "text/css", "application/javascript", "text/javascript",
                      "image/svg+xml", "text/plain"}
STATIC_ASSETS = {"index.html": "text/html; charset=utf-8", "app.js": "application/javascript; charset=utf-8",
                 "tiles.js": "application/javascript; charset=utf-8", "styles.css": "text/css; charset=utf-8",
                 "landing.js": "application/javascript; charset=utf-8",
                 "landing-land.js": "application/javascript; charset=utf-8"}
_static_cache: dict[str, tuple[Any, str, bytes, bytes]] = {}
TRACKING_MARKER = "<!-- @lc-tracking -->"
BRAND_JS_MARKER = "<!-- @brand-js -->"
# Anonymous funnel events (POST /api/event): stdout JSON lines + in-memory counters; optional Meta CAPI.
EVENTS = lc_events.EventRecorder()
_stats_fail: list[float] = []


class Handler(SimpleHTTPRequestHandler):
    server_version = f"{brand.BRAND_CAMEL}/3"
    sys_version = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._cookie_out: str | None = None
        self._visitor: Visitor | None = None
        super().__init__(*args, directory=str(WEB_DIR), **kwargs)

    # ---- low level
    def end_headers(self) -> None:
        self.send_header("Cache-Control", getattr(self, "_cache_control", "no-store"))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")  # OSM tiles need a Referer
        self.send_header("X-Frame-Options", "DENY")
        if self._cookie_out:
            self.send_header("Set-Cookie", self._cookie_out)
            self._cookie_out = None
        super().end_headers()

    def log_message(self, fmt: str, *args: Any) -> None:
        msg = fmt % args
        if "/api/auth/callback" in msg:  # never log the one-time code
            msg = msg.split("?", 1)[0] + " [redacted]"
        msg = re.sub(r"/view/[^\s?\"]*", "/view/[redacted]", msg)  # nor a share token
        msg = re.sub(r"([?&]key=)[^\s&\"]*", r"\1[redacted]", msg)  # nor the stats password
        # No client IP addresses in our logs (the request line, status and time are enough).
        sys.stderr.write("- - %s\n" % msg)

    def _wants_gzip(self) -> bool:
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _compressible(self, body: bytes, ctype: str) -> bool:
        return len(body) > 1024 and ctype.split(";")[0].strip() in COMPRESSIBLE_TYPES and self._wants_gzip()

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        ctype = "application/json; charset=utf-8"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if self._compressible(body, ctype):  # a 6-generation map is ~200 KB of JSON -> ~30 KB
            body = gzip.compress(body, 5)
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _static(self, path: str) -> bool:
        """Serve the app shell with ETag revalidation (304s) and gzip. False -> not one of ours."""
        name = "index.html" if path in ("/", "/index.html") else path.lstrip("/")
        ctype = STATIC_ASSETS.get(name)
        if not ctype:
            return False
        file = WEB_DIR / name
        try:
            mtime = file.stat().st_mtime_ns
        except OSError:
            return False
        tracking = lc_events.tracking_head_html() if name == "index.html" else ""
        stamp = (mtime, tracking)
        cached = _static_cache.get(name)
        if not cached or cached[0] != stamp:
            raw = file.read_bytes()
            if name == "index.html":
                raw = raw.replace(TRACKING_MARKER.encode(), tracking.encode(), 1)
                raw = raw.replace(BRAND_JS_MARKER.encode(), brand.brand_js().encode("utf-8"), 1)
            if name.endswith((".html", ".js")):
                raw = brand.apply_brand(raw.decode("utf-8")).encode("utf-8")  # {{BRAND}} -> brand.BRAND_NAME
            cached = (stamp, '"%s"' % hashlib.sha1(raw).hexdigest()[:20], raw, gzip.compress(raw, 9))
            _static_cache[name] = cached
        _, etag, raw, gz = cached
        self._cache_control = "no-cache"  # always revalidate (cheap 304) so a deploy is never served stale
        if etag in (self.headers.get("If-None-Match") or ""):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.end_headers()
            return True
        body = gz if self._wants_gzip() else raw
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("ETag", etag)
        self.send_header("Vary", "Accept-Encoding")
        if body is gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return True

    def _send_bytes(self, body: bytes, ctype: str, status: int = 200, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if self._compressible(body, ctype):
            body = gzip.compress(body, 5)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        for k, val in (extra or {}).items():
            self.send_header(k, val)
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---- origin / scheme
    def _https(self) -> bool:
        if SERVER["public_base"].startswith("https://"):
            return True
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        return proto == "https"

    def _public_base(self) -> str:
        if SERVER["public_base"]:
            return SERVER["public_base"]
        if hosted():
            host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or f"localhost:{SERVER['port']}"
            return f"{'https' if self._https() else 'http'}://{host.split(',')[0].strip()}"
        return ""

    def _allowed_hosts(self) -> set[str]:
        port = SERVER["port"]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        if SERVER["public_base"]:
            netloc = urllib.parse.urlparse(SERVER["public_base"]).netloc
            hosts.add(netloc)
            hosts.add(netloc.split(":")[0] if not netloc.startswith("[") else netloc)
        for extra in (os.environ.get("ALLOWED_HOSTS") or "").split(","):
            if extra.strip():
                hosts.add(extra.strip().lower())
        return hosts

    def _host_ok(self) -> bool:
        """DNS-rebinding guard: loopback binds and PUBLIC_BASE_URL deployments pin the Host."""
        host = (self.headers.get("Host") or "")
        if SERVER["public_base"] or (SERVER["host"] in LOOPBACK and not hosted()):
            return host in self._allowed_hosts()
        return True  # hosted behind a proxy without PUBLIC_BASE_URL: any Host

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True  # same-origin fetch from older browsers / curl; CSRF also blocked by content type
        netloc = urllib.parse.urlparse(origin).netloc
        return netloc == (self.headers.get("Host") or "") or netloc in self._allowed_hosts()

    def _cfg(self) -> dict[str, Any]:
        cfg = fso.load_config(SERVER["port"], use_file=not hosted())
        if hosted() and not os.environ.get("FAMILYSEARCH_REDIRECT_URI"):
            cfg["redirect_uri"] = self._public_base() + "/api/auth/callback"
        return cfg

    # ---- sessions
    def _cookie_sid(self) -> str | None:
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE_NAME:
                return value.strip()
        return None

    def visitor(self) -> Visitor:
        if self._visitor:
            return self._visitor
        if not hosted():
            assert LOCAL is not None
            self._visitor = LOCAL
            return LOCAL
        v = VISITORS.get(self._cookie_sid())
        if v is None:
            v = VISITORS.create()
        attrs = [f"{COOKIE_NAME}={v.id}", "Path=/", "HttpOnly", "SameSite=Lax",
                 f"Max-Age={int(SERVER['session_ttl'])}"]
        if self._https():
            attrs.append("Secure")
        self._cookie_out = "; ".join(attrs)  # (re)sent each API call -> sliding expiry
        self._visitor = v
        return v

    def auth_status(self) -> dict[str, Any]:
        v = self.visitor()
        cfg = self._cfg()
        public = v.auth.public()
        out = {
            "hostedMode": hosted(),
            "configured": bool(cfg["client_id"]),
            "signInAvailable": bool(cfg["client_id"]),
            "env": cfg["env"],
            "authenticated": bool(public),
            "user": {"displayName": public["displayName"], "personId": public["personId"]} if public else None,
            "sessionEnv": public["env"] if public else None,
            "browserFallbackAvailable": browser_fallback(),
            "redirectUri": cfg["redirect_uri"],
            "maxUploadMb": SERVER["max_upload"] // (1024 * 1024),
            "maxPeople": SERVER["max_people"],
            "tileConfig": tile_config(),
        }
        if not hosted():
            out["clientIdSource"] = cfg["client_id_source"]
        return out

    # ---- frozen snapshots
    def _view(self, path: str, head: bool) -> None:
        """GET/HEAD /view/<token>: a frozen read-only snapshot, or a plain 404 that reveals nothing."""
        token = path[len("/view/"):]
        hit = frozen_view(token) if FROZEN_TOKEN_OK.match(token) else frozen_view("")
        noindex = "noindex, nofollow, noarchive"
        if not hit or not FROZEN_TOKEN_OK.match(token):
            body = b'{"ok": false, "error": "Not found"}'
            self.send_response(404)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("X-Robots-Tag", noindex)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not head:
                self.wfile.write(body)
            return
        gz, raw = hit
        use_gzip = self._wants_gzip()
        body = gz if use_gzip else raw
        self._cache_control = "private, max-age=300"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("X-Robots-Tag", noindex)
        self.send_header("Vary", "Accept-Encoding")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def do_HEAD(self) -> None:  # noqa: N802
        self._cache_control = "no-store"
        path = self.path.partition("?")[0]
        if path.startswith("/view/"):
            if not self._host_ok():
                self._send_json({"ok": False, "error": "Unexpected Host header."}, 421)
                return
            self._view(path, head=True)
            return
        super().do_HEAD()

    # ---- GET
    def do_GET(self) -> None:  # noqa: N802
        self._cache_control = "no-store"
        path, _, query = self.path.partition("?")
        if path == "/api/health":
            self._send_json({"ok": True, "mode": "hosted" if hosted() else "local"})
            return
        if not self._host_ok():
            self._send_json({"ok": False, "error": "Unexpected Host header."}, 421)
            return
        if path.startswith("/view/"):
            self._view(path, head=False)  # no session cookie, no visitor state
            return
        if path in ("/stats", "/stats/"):
            self._stats_page()
            return
        if path == "/api/event-stats":
            self._stats_json(urllib.parse.parse_qs(query))
            return
        if path == "/api/status":
            self._send_json(snapshot(self.visitor()))
        elif path == "/api/map-data" or (path == "/data/ancestry_map_data.json" and hosted()):
            data = get_map(self.visitor())
            if data is None:
                self._send_json({"ok": False, "error": "No map yet."}, 404)
            else:
                self._send_json(data)
        elif path == "/api/map-standalone":
            data = get_map(self.visitor())
            if data is None:
                self._send_json({"ok": False, "error": "No map yet."}, 404)
                return
            # A download can be shared: living relatives are left out again even in a private session.
            self._send_bytes(render_standalone(public_safe_map(self.visitor(), data)).encode("utf-8"), "text/html; charset=utf-8",
                             extra={"Content-Disposition": f'attachment; filename="{brand.STANDALONE_FILENAME}"'})
        elif path == "/api/gedcom":
            v = self.visitor()
            with v.lock:
                g = dict(v.gedcom) if v.gedcom else None
            if not g:
                self._send_json({"ok": False, "error": "No GEDCOM uploaded in this session."}, 404)
            else:
                g.pop("source", None)
                self._send_json({"ok": True, **g})
        elif path == "/api/auth/status":
            self._send_json(self.auth_status())
        elif path == "/api/config":
            self._send_json({"ok": True, "brand": {"name": brand.BRAND_NAME, "tagline": brand.TAGLINE,
                                                   "domain": brand.DOMAIN, "supportEmail": brand.SUPPORT_EMAIL},
                             "hostedMode": hosted(), "tileConfig": tile_config(), "poster": self._poster_status()})
        elif path == "/api/poster/status":
            self._send_json({"ok": True, **self._poster_status()})
        elif path == "/api/poster/checkout/return":
            self._poster_checkout_return(urllib.parse.parse_qs(query))
        elif path == "/api/auth/login":
            self._auth_login()
        elif path == "/api/auth/callback":
            self._auth_callback(urllib.parse.parse_qs(query))
        elif path.rstrip("/") in LEGAL_PAGES:
            self._legal_page(path.rstrip("/"))
        elif path.startswith("/api/"):
            self._send_json({"ok": False, "error": "Not found"}, 404)
        elif path == "/data/ancestry_map_data.json":
            data = get_map(self.visitor())
            if data is None:
                self.send_error(404)
            else:
                self._send_bytes(json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        elif path.startswith("/data/"):
            self.send_error(404)  # only the map JSON route above is public
        elif not self._static(path):
            super().do_GET()

    def _legal_page(self, path: str) -> None:
        title, doc = LEGAL_PAGES[path]
        try:
            text = brand.apply_brand(doc.read_text(encoding="utf-8"))  # {{BRAND}} / {{LEGAL_ENTITY}} from brand.py
        except OSError:
            self._send_bytes(page(title, "This page is not available yet."), "text/html; charset=utf-8", 404)
            return
        if path == "/refund":
            try:
                text = refund_markdown(text)
            except ValueError:
                self._send_bytes(page(title, "This page is not available yet."), "text/html; charset=utf-8", 404)
                return
        self._send_bytes(legal_page(title, text).encode("utf-8"), "text/html; charset=utf-8")

    def _auth_login(self) -> None:
        v = self.visitor()
        cfg = self._cfg()
        if not cfg["client_id"]:
            msg = ("FamilySearch sign-in isn't available on this site yet." if hosted()
                   else "Add your FamilySearch App Key first (App Key Setup).")
            self._redirect("/?auth_error=" + urllib.parse.quote(msg))
            return
        with v.lock:
            url, _state = v.pending.create(cfg)
        self._redirect(url)

    def _auth_callback(self, params: dict[str, list[str]]) -> None:
        v = self.visitor()
        get = lambda k: (params.get(k) or [None])[0]  # noqa: E731
        with v.lock:
            pending = v.pending.pop(get("state"))
        if get("error"):
            reason = get("error_description") or get("error")
            self._redirect("/?auth_error=" + urllib.parse.quote(f"FamilySearch sign-in was not completed: {reason}"))
            return
        if not pending:
            self._redirect("/?auth_error=" + urllib.parse.quote(
                "Sign-in expired or the security check failed (cookies must be enabled). Please try again."))
            return
        code = get("code")
        if not code:
            self._redirect("/?auth_error=" + urllib.parse.quote("FamilySearch did not return an authorization code."))
            return
        cfg = pending["cfg"]
        try:
            tokens = fso.exchange_code(cfg, code, pending["verifier"])
            user = fso.fetch_current_user(tokens["access_token"], cfg["api_base"])
        except fso.FamilySearchAPIError as exc:
            self._redirect("/?auth_error=" + urllib.parse.quote(str(exc)))
            return
        with v.lock:
            v.auth.set(tokens["access_token"], user, cfg)
        self._redirect("/?auth=ok")

    # ---- POST
    def do_POST(self) -> None:  # noqa: N802
        if not self._host_ok():
            self._send_json({"ok": False, "error": "Unexpected Host header."}, 421)
            return
        if not self._origin_ok():
            self._send_json({"ok": False, "error": "Cross-origin request rejected."}, 403)
            return
        path, _, query = self.path.partition("?")
        if path == "/api/upload-gedcom":
            self._upload_gedcom(urllib.parse.parse_qs(query))
            return
        if path == "/api/event" and int(self.headers.get("Content-Length") or 0) > lc_events.MAX_BODY:
            self._send_json({"ok": False, "error": "Event body is too large."}, 413)
            return
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._send_json({"ok": False, "error": "POST requests must use Content-Type: application/json."}, 403)
            return
        try:
            payload = self._json_body(64 * 1024)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return
        if path == "/api/geocode-place":
            self._geocode_place(payload)  # place text only: no session, no person data
            return
        if path == "/api/event":
            self._event(payload)  # anonymous funnel event: no session cookie, no visitor state
            return
        v = self.visitor()
        if path == "/api/build":
            self._build(v, payload)
        elif path == "/api/gedcom/root":
            self._gedcom_root(v, payload)
        elif path == "/api/session/living-ancestors":
            self._living_ancestors(v, payload)
        elif path == "/api/sample":
            if not hosted():
                self._send_json({"ok": False, "error": "The sample map is only offered in hosted mode."}, 400)
                return
            if v.busy():
                self._send_json({"ok": False, "error": "Wait for the current map to finish."}, 409)
                return
            with v.lock:
                v.map_data = None
                v.tree = None
                v.job = _idle_job()
            self._send_json({"ok": True, **snapshot(v)})
        elif path == "/api/auth/config":
            if hosted():
                self._send_json({"ok": False, "error": "The App Key is set by the site operator "
                                 "(FAMILYSEARCH_CLIENT_ID) in hosted mode."}, 403)
                return
            try:
                fso.save_config(str(payload.get("client_id") or ""), str(payload.get("env") or "beta"))
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
                return
            current = v.auth.get()
            if current and current.get("env") != self._cfg()["env"]:
                v.auth.clear()
            self._send_json({"ok": True, **self.auth_status()})
        elif path == "/api/poster/preview":
            self._poster_preview(v, payload)
        elif path == "/api/poster/export":
            self._poster_export(v, payload)
        elif path == "/api/poster/unlock":
            self._poster_unlock(v, payload)
        elif path == "/api/poster/checkout":
            self._poster_checkout(v, payload)
        elif path == "/api/session/clear" and hosted():
            # "Clear my data" for visitors who only uploaded a file (no FamilySearch sign-in).
            v.auth.clear()
            with v.lock:
                v.map_data = None
                v.forget_gedcom()
                if not v.busy():
                    v.job = _idle_job()
            self._send_json({"ok": True, "cleared": True, **snapshot(v)})
        elif path == "/api/auth/logout":
            session = v.auth.get()
            forgot = False
            if payload.get("forgetData") and session and not hosted():
                try:
                    user_cache_path(session["cacheKey"]).unlink()
                    forgot = True
                except FileNotFoundError:
                    pass
            v.auth.clear()
            if hosted():
                # Signing out on a shared computer should leave nothing private behind.
                with v.lock:
                    v.map_data = None
                    v.forget_gedcom()
                    if not v.busy():
                        v.job = _idle_job()
                forgot = True
            self._send_json({"ok": True, "forgotData": forgot, **self.auth_status()})
        else:
            self._send_json({"ok": False, "error": "Not found"}, 404)

    # ---- posters
    def _poster_map(self, v: Visitor) -> tuple[dict[str, Any] | None, str]:
        data = get_map(v)
        return data, pe.map_fingerprint(data)

    def _unlock_modes(self) -> dict[str, bool]:
        return {"code": bool(pe.unlock_code()), "local": not hosted()}

    def _poster_status(self) -> dict[str, Any]:
        v = self.visitor()
        data, key = self._poster_map(v)
        ent = POSTERS.active(v.id, key) if data else None
        modes = self._unlock_modes()
        cat = poster_renderer.catalog()
        return {
            **cat,
            "valueSummary": "$19 one-time · Instant high-res SVG, PNG & print-ready PDF · No subscription",
            "checkout": checkout_provider().public_config(),
            "entitled": bool(ent), "entitlement": ent.public() if ent else None,
            "unlock": {**modes, "available": modes["code"] or modes["local"]},
            "hasMap": bool(data), "isExampleData": bool((data or {}).get("isExampleData")),
            "defaultTitle": poster_renderer.default_title(data) if data else poster_renderer.DEFAULT_TITLE,
        }

    def _poster_options(self, payload: dict[str, Any], data: dict[str, Any]) -> dict[str, Any] | None:
        try:
            return poster_renderer.normalize_options(data, payload)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return None

    def _poster_preview(self, v: Visitor, payload: dict[str, Any]) -> None:
        data, _key = self._poster_map(v)
        if not data:
            self._send_json({"ok": False, "error": "Make a map first."}, 404)
            return
        opts = self._poster_options(payload, data)
        if opts is None:
            return
        svg = poster_renderer.render_svg(data, opts, watermarked=True)
        self._send_bytes(svg.encode("utf-8"), "image/svg+xml; charset=utf-8",
                         extra={"Content-Disposition": f'inline; filename="{brand.BRAND_SLUG}-preview-{opts["size"]}.svg"',
                                "X-Poster-Watermarked": "true"})

    def _poster_export(self, v: Visitor, payload: dict[str, Any]) -> None:
        data, key = self._poster_map(v)
        if not data:
            self._send_json({"ok": False, "error": "Make a map first."}, 404)
            return
        fmt = str(payload.get("format") or "pdf").lower()
        if fmt not in poster_renderer.FORMATS:
            self._send_json({"ok": False, "error": "format must be svg, png or pdf."}, 400)
            return
        entitled = POSTERS.active(v.id, key) or POSTERS.verify_token(payload.get("token"), v.id, key)
        if not entitled:
            self._send_json({"ok": False, "paymentRequired": True, "priceCents": poster_renderer.PRICE_CENTS,
                             "error": "Unlock the full-resolution poster ($19) to download it."}, 402)
            return
        opts = self._poster_options(payload, data)
        if opts is None:
            return
        try:
            body, ctype, filename = poster_renderer.export(data, opts, fmt, watermarked=False)
        except RuntimeError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 503)
            return
        except subprocess.TimeoutExpired:
            self._send_json({"ok": False, "error": "The poster took too long to render. Please try again."}, 503)
            return
        self._send_bytes(body, ctype, extra={"Content-Disposition": f'attachment; filename="{filename}"'})

    def _poster_unlock(self, v: Visitor, payload: dict[str, Any]) -> None:
        data, key = self._poster_map(v)
        if not data:
            self._send_json({"ok": False, "error": "Make a map first."}, 404)
            return
        expected = pe.unlock_code()
        if hosted() and not expected:
            self._send_json({"ok": False, "error": "Preview codes aren't enabled on this site."}, 403)
            return
        if not POSTERS.allow_attempt(v.id):
            self._send_json({"ok": False, "error": "Too many attempts. Try again in a few minutes."}, 429)
            return
        if expected and not pe.check_unlock_code(payload.get("code"), expected) and hosted():
            self._send_json({"ok": False, "error": "That preview code isn't valid."}, 403)
            return
        if expected and not hosted() and payload.get("code") and not pe.check_unlock_code(payload.get("code"), expected):
            self._send_json({"ok": False, "error": "That preview code isn't valid."}, 403)
            return
        source = "test-unlock" if expected and payload.get("code") else "local"
        ent = POSTERS.grant(v.id, key, source, ttl=int(SERVER["session_ttl"]))
        self._send_json({"ok": True, "entitled": True, "entitlement": ent.public(),
                         "token": POSTERS.issue_token(v.id, key)})

    def _poster_checkout(self, v: Visitor, payload: dict[str, Any]) -> None:
        data, key = self._poster_map(v)
        if not data:
            self._send_json({"ok": False, "error": "Make a map first."}, 404)
            return
        provider = checkout_provider()
        if POSTERS.active(v.id, key):
            self._send_json({"ok": True, "status": "already_unlocked", "provider": provider.name})
            return
        try:
            res = provider.create_checkout(session_ref=POSTERS.session_ref(v.id), map_key=key,
                                           base_url=self._public_base() or f"http://127.0.0.1:{SERVER['port']}",
                                           price_cents=poster_renderer.PRICE_CENTS,
                                           description=f"{brand.BRAND_NAME} high-resolution digital poster")
        except pe.CheckoutError as exc:
            self._send_json({"ok": False, "status": "error", "provider": provider.name, "error": str(exc)}, 502)
            return
        self._send_json(res, 200)

    def _poster_checkout_return(self, params: dict[str, list[str]]) -> None:
        v = self.visitor()
        provider = checkout_provider()
        flat = {k: (vals or [""])[0] for k, vals in params.items()}
        try:
            confirmed = provider.verify_return(flat, POSTERS.session_ref(v.id))
        except pe.CheckoutError:
            confirmed = None
        _data, key = self._poster_map(v)
        if confirmed and confirmed.get("mapKey") == key:
            POSTERS.grant(v.id, key, provider.name, order_ref=confirmed.get("orderRef"), ttl=int(SERVER["session_ttl"]))
            self._redirect("/?poster=unlocked")
        else:
            self._redirect("/?poster=unconfirmed")

    # ---- anonymous funnel events
    def _client_ip(self) -> str:
        """Used only in flight: hashed for rate limiting, and (if Meta CAPI is enabled) forwarded to Meta.
        Never written to our logs or counters."""
        if hosted():
            fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            if fwd:
                return fwd
        return self.client_address[0] if self.client_address else ""

    def _event(self, payload: dict[str, Any]) -> None:
        ip = self._client_ip()
        if not EVENTS.limiter.allow(ip):
            self._send_json({"ok": False, "error": "Too many events."}, 429)
            return
        try:
            EVENTS.record(payload, user_agent=self.headers.get("User-Agent") or "", client_ip=ip,
                          base_url=self._public_base())
        except lc_events.EventError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return
        self._send_json({"ok": True})

    def _stats_key(self) -> str:
        return (os.environ.get("EVENT_STATS_KEY") or "").strip()

    def _stats_throttled(self) -> bool:
        now_t = time.monotonic()
        _stats_fail[:] = [t for t in _stats_fail if now_t - t < 60]
        return len(_stats_fail) >= 20

    def _stats_denied(self, basic: bool) -> None:
        _stats_fail.append(time.monotonic())
        body = b"Password required."
        self.send_response(401)
        if basic:
            self.send_header("WWW-Authenticate", f'Basic realm="{brand.BRAND_NAME} stats", charset="UTF-8"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _stats_page(self) -> None:
        """GET /stats: funnel tables behind HTTP Basic auth (any user name; password = EVENT_STATS_KEY).
        Disabled (plain 404) when EVENT_STATS_KEY is unset."""
        expected = self._stats_key()
        if not expected:
            self.send_error(404)
            return
        if self._stats_throttled():
            self._send_json({"ok": False, "error": "Too many attempts; wait a minute."}, 429)
            return
        given = ""
        auth_h = self.headers.get("Authorization") or ""
        if auth_h.lower().startswith("basic "):
            try:
                given = base64.b64decode(auth_h[6:].strip()).decode("utf-8", "replace").partition(":")[2]
            except ValueError:
                given = ""
        if not lc_events.check_key(given, expected):
            self._stats_denied(basic=True)
            return
        self._send_bytes(lc_events.stats_html(EVENTS.stats.snapshot()).encode("utf-8"), "text/html; charset=utf-8",
                         extra={"X-Robots-Tag": "noindex, nofollow, noarchive"})

    def _stats_json(self, params: dict[str, list[str]]) -> None:
        """GET /api/event-stats with header X-Stats-Key (or ?key=) = EVENT_STATS_KEY. 404 when unset."""
        expected = self._stats_key()
        if not expected:
            self._send_json({"ok": False, "error": "Not found"}, 404)
            return
        if self._stats_throttled():
            self._send_json({"ok": False, "error": "Too many attempts; wait a minute."}, 429)
            return
        given = self.headers.get("X-Stats-Key") or (params.get("key") or [""])[0]
        if not lc_events.check_key(given, expected):
            self._stats_denied(basic=False)
            return
        self._send_json({"ok": True, **EVENTS.stats.snapshot()})

    def _geocode_place(self, payload: dict[str, Any]) -> None:
        """POST /api/geocode-place {"place": "Boise, Idaho"} -> {"ok", "found", "lat", "lon", "displayName"}.

        Used by frozen /view pages to locate a birthplace a visitor typed (saved only in their own
        browser). Accepts ONLY a place string - any other key is rejected - and stores nothing but the
        shared place-name -> coordinates cache. No session cookie is set."""
        if set(payload) != {"place"} or not isinstance(payload.get("place"), str):
            self._send_json({"ok": False, "error": 'Send only {"place": "City, State"}.'}, 400)
            return
        place = geocode_places.normalize_place(" ".join(payload["place"].split()))
        if not place or len(place) < 2 or len(payload["place"]) > GEOCODE_PLACE_MAX:
            self._send_json({"ok": False, "error": f"Place must be 2 to {GEOCODE_PLACE_MAX} characters."}, 400)
            return
        if not _geocode_rate_ok(self.client_address[0] if self.client_address else ""):
            self._send_json({"ok": False, "error": "Too many place lookups; try again in a minute."}, 429)
            return
        try:
            hit = lookup_place_only(place)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"ok": False, "error": f"Couldn't look that place up: {str(exc)[:120]}"}, 502)
            return
        if not hit:
            self._send_json({"ok": True, "found": False, "place": place})
            return
        source = str(hit.get("source") or "cache")
        self._send_json({"ok": True, "found": True, "place": place, "lat": round(float(hit["lat"]), 5),
                         "lon": round(float(hit["lon"]), 5), "displayName": hit.get("display_name") or place,
                         "source": source if source in GEOCODE_SOURCE_NAMES else "cache"})

    def _json_body(self, limit: int) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise ValueError("Request body is too large.")
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError as exc:
            raise ValueError('Request body must be valid JSON, e.g. {"ids": ["KWZX-DPL"], "generations": 4}.') from exc
        if not isinstance(payload, dict):
            raise ValueError("Request body must be a JSON object.")
        return payload

    def _build(self, v: Visitor, payload: dict[str, Any]) -> None:
        try:
            ids = parse_ids(payload.get("ids") if payload.get("ids") is not None else payload.get("id", ""))
            generations = int(payload.get("generations") or DEFAULT_MAP_GENERATIONS)
            if not 1 <= generations <= MAX_GENERATIONS:
                raise ValueError(f"generations must be between 1 and {MAX_GENERATIONS}.")
            if hosted() and len(ids) > 4:
                raise ValueError("Enter up to 4 FamilySearch IDs at a time.")
            refresh = bool(payload.get("refresh", False))
            root_birthplace = _flag(payload.get("includeRootBirthplace"), True)
            source = str(payload.get("source") or "auto").lower()
            if source not in ("auto", "oauth", "browser"):
                raise ValueError("source must be auto, oauth or browser.")
        except (ValueError, TypeError) as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return
        session = v.auth.get()
        if hosted() and source == "browser":
            self._send_json({"ok": False, "error": "Browser mode isn't available on the hosted site."}, 400)
            return
        if source == "oauth" or (source == "auto" and session) or hosted():
            if not session:
                self._send_json({"ok": False, "authRequired": True,
                                 "error": "Connect your FamilySearch account first (or upload a GEDCOM file)."}, 401)
                return
            mode = "oauth"
        elif source == "browser" or browser_fallback():
            if not browser_fallback():
                self._send_json({"ok": False, "error": "Local browser mode isn't available on this computer."}, 400)
                return
            mode = "browser"
        else:
            self._send_json({"ok": False, "authRequired": True,
                             "error": "Not signed in. Click 'Connect FamilySearch Account' to use your FamilySearch account."}, 401)
            return
        if not try_start(v, kind="build", message="Starting build…", ids=ids, generations=generations,
                         refresh=refresh, source=mode):
            self._send_json({"ok": False, "error": "A build is already running.", **snapshot(v)}, 409)
            return
        start_build(v, ids, generations, refresh, mode, session, root_birthplace)
        self._send_json({"ok": True, **snapshot(v)}, 202)

    # ---- GEDCOM
    def _upload_gedcom(self, query: dict[str, list[str]]) -> None:
        limit = SERVER["max_upload"]
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            self._send_json({"ok": False, "error": "Choose a .ged, .zip or .rmtree file to upload."}, 400)
            return
        json_limit = limit * 2 + 64 * 1024  # JSON-escaped text can be larger than the file
        if length > (json_limit if ctype == "application/json" else limit):
            self.close_connection = True
            self._send_json({"ok": False, "error": f"That file is larger than {limit // (1024 * 1024)} MB."}, 413)
            return
        generations_q = (query.get("generations") or [None])[0]
        root_id = (query.get("rootId") or [None])[0]
        root_birthplace = _flag((query.get("rootBirthplace") or [None])[0], True)
        if ctype == "application/json":
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload, dict) or not isinstance(payload.get("content"), str):
                    raise ValueError
            except ValueError:
                self._send_json({"ok": False, "error": 'Send JSON like {"filename": "tree.ged", "content": "0 HEAD…"}.'}, 400)
                return
            raw = payload["content"].encode("utf-8")
            if len(raw) > limit:
                self._send_json({"ok": False, "error": f"That file is larger than {limit // (1024 * 1024)} MB."}, 413)
                return
            filename = clean_filename(str(payload.get("filename") or ""))
            generations_q = payload.get("maxGenerations") or payload.get("generations") or generations_q
            root_id = payload.get("rootId") or root_id
            if "includeRootBirthplace" in payload:
                root_birthplace = _flag(payload.get("includeRootBirthplace"), True)
        elif ctype in ("application/octet-stream", "text/plain", "application/x-gedcom", "text/x-gedcom",
                       "application/zip", "application/x-zip-compressed"):
            if not self.headers.get("X-Filename"):
                # A custom header can't be sent cross-site without a CORS preflight (CSRF guard).
                self._send_json({"ok": False, "error": "Raw uploads need an X-Filename header."}, 400)
                return
            raw = self.rfile.read(length)
            filename = clean_filename(self.headers.get("X-Filename") or "")
        else:
            self._send_json({"ok": False, "error": "Upload the file as application/octet-stream (with X-Filename) or JSON."}, 415)
            return
        v = self.visitor()
        try:
            generations = int(generations_q or DEFAULT_MAP_GENERATIONS)
            if not 1 <= generations <= MAX_GENERATIONS:
                raise ValueError(f"generations must be between 1 and {MAX_GENERATIONS}.")
            fmt, content, filename = sniff_upload(raw, filename)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return
        if v.busy():
            self._send_json({"ok": False, "error": "A map is already being built - try again in a moment."}, 409)
            return
        # The file is processed, then deleted immediately (read_upload_source deletes any temp copy in a
        # `finally`); only the records read from it stay, in this visitor's in-memory session (dropped after
        # 4 h idle, on Clear my data / sign-out, on a new upload, or at restart) so they can pick another
        # starting person without re-uploading.
        try:
            src = read_upload_source(fmt, content)
            tree = tree_from_source(src, filename, root_id or None, generations, root_birthplace)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return
        except Exception as exc:  # noqa: BLE001 - never echo file contents; log the error type only
            print(f"[upload] unreadable {fmt} file: {type(exc).__name__}", file=sys.stderr, flush=True)
            self._send_json({"ok": False, "error": "That file couldn't be read. Try exporting a fresh .ged file."}, 400)
            return
        finally:
            content = raw = None  # drop the upload bytes now
        if not try_start(v, kind="gedcom", message="Reading family tree…", generations=generations, source="gedcom"):
            self._send_json({"ok": False, "error": "A map is already being built - try again in a moment."}, 409)
            return
        v.forget_gedcom()  # drop the previous upload's records
        meta = tree["meta"]
        with v.lock:
            v.gedcom = {
                "source": src, "format": fmt, "filename": filename, "rootId": meta["rootId"],
                "rootName": (meta.get("rootNames") or [None])[0], "totalPeople": meta["totalPeopleInFile"],
                "generations": generations, "candidates": tree["candidates"], "rootBirthplace": root_birthplace,
            }
        v.add_progress(f"Found {meta['totalPeopleInFile']} people. Mapping {meta['personCount']} starting from "
                       f"{(meta.get('rootNames') or ['?'])[0]}…")
        start_gedcom_map(v, tree)
        self._send_json({
            "ok": True, "filename": filename, "rootId": meta["rootId"],
            "rootName": (meta.get("rootNames") or [None])[0], "personCount": meta["personCount"],
            "totalPeople": meta["totalPeopleInFile"], "truncatedToMaxPeople": meta.get("truncatedToMaxPeople"),
            "generations": generations, "candidates": tree["candidates"], "rootBirthplace": root_birthplace,
            **snapshot(v),
        }, 202)

    def _fs_lookup_note(self, v: Visitor, fs_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """Try a live FamilySearch lookup of a replacement ID. Anonymous requests are refused by FamilySearch
        (HTTP 401/403); the Platform API needs an approved App Key and the visitor's own sign-in. Returns
        (note, facts) - facts only when a signed-in session actually fetched the person."""
        session = v.auth.get()
        if not session or not session.get("access_token"):
            return ({"attempted": False, "ok": False,
                     "note": "Saved your replacement FamilySearch ID. Automatic lookup needs a FamilySearch sign-in "
                             "(the FamilySearch API requires an approved App Key and your own login), so "
                             "nothing was fetched - the details you typed were used."}, {})
        try:
            rec = fso.fetch_person(fs_id, session["access_token"], (session.get("config") or {}).get("api_base"))
        except Exception as exc:  # noqa: BLE001
            return ({"attempted": True, "ok": False,
                     "note": f"FamilySearch lookup of {fs_id} failed ({str(exc)[:120]}); saved the ID and your typed details."}, {})
        facts = {k: rec.get(k) for k in ("birth_place", "birth_date", "death_place", "death_date", "death_recorded")}
        return ({"attempted": True, "ok": True, "note": f"Looked up {fs_id} on FamilySearch."}, facts)

    def _living_ancestors(self, v: Visitor, payload: dict[str, Any]) -> None:
        """Private session: add or change living direct ancestors' details.

        Body: {"ancestors": [{"id", "birth_place", "birth_year" | "birth_date", "is_deceased", "death_date",
        "death_place", "replacement_fs_id"}, ...]}. Only people the map lists as editable (living direct
        ancestors, generations 0..3 of the visitor's own upload) can be changed; nothing is stored beyond
        this browser session."""
        data = get_map(v)
        living = private_living(data)
        with v.lock:
            has_tree = v.tree is not None
        if living is None or not has_tree:
            self._send_json({"ok": False, "error": "Upload your own family tree file first. Living relatives can only "
                             "be added to your private uploaded map."}, 404)
            return
        if v.busy():
            self._send_json({"ok": False, "error": "Wait for the current map to finish."}, 409)
            return
        items = payload.get("ancestors")
        if not isinstance(items, list) or not items or len(items) > MAX_LIVING_EDITS:
            self._send_json({"ok": False, "error": f'Send {{"ancestors": [{{"id", "birth_place", "birth_year"}}]}} '
                             f"(1 to {MAX_LIVING_EDITS} people)."}, 400)
            return
        editable = {e["id"]: e for e in living["editable"]}
        year_now = datetime.now().year
        edits: dict[str, dict[str, Any]] = {}
        lookups: dict[str, dict[str, Any]] = {}

        def bad(msg: str) -> None:
            self._send_json({"ok": False, "error": msg}, 400)

        def year_of(raw: Any) -> int | None:
            m = re.search(r"(?<!\d)(1[5-9]\d\d|20\d\d)(?!\d)", str(raw or ""))
            return int(m.group(1)) if m else None

        for item in items:
            if not isinstance(item, dict) or item.get("id") not in editable:
                bad("Only living direct ancestors in your own map can be edited.")
                return
            before = editable[item["id"]]
            place = " ".join(str(item.get("birth_place") or "").split())[:120]
            raw_year = item.get("birth_year")
            birth_date = " ".join(str(item.get("birth_date") or "").split())[:40]
            year: int | None = None
            if raw_year in (None, "") and birth_date:
                raw_year = year_of(birth_date)
                if raw_year is None:
                    bad("Couldn't read a year in that birth date.")
                    return
            if raw_year not in (None, ""):
                try:
                    year = int(str(raw_year).strip())
                except ValueError:
                    year = -1
                if not 1850 <= year <= year_now:
                    bad(f"Birth year must be between 1850 and {year_now}.")
                    return
            edit: dict[str, Any] = {}
            if place:
                edit["place"] = place
            if raw_year not in (None, ""):
                edit["year"] = year
                if birth_date and year_of(birth_date) == year:
                    edit["date"] = birth_date
            deceased = _flag(item.get("is_deceased"), False)
            death_place = " ".join(str(item.get("death_place") or "").split())[:120]
            death_date = " ".join(str(item.get("death_date") or "").split())[:40]
            if (death_place or death_date) and not deceased:
                bad("Mark them as deceased to add a death date or place.")
                return
            if deceased:
                edit["deceased"] = True
                death_year = None
                if death_date:
                    death_year = year_of(death_date)
                    if death_year is None:
                        bad("Couldn't read a year in that death date (try 12 Mar 1990 or 1990).")
                        return
                    if not 1800 <= death_year <= year_now:
                        bad(f"Death year must be between 1800 and {year_now}.")
                        return
                    bys = edit.get("year", before.get("birth_year"))
                    if bys is not None and death_year < int(bys):
                        bad("Death year can't be before the birth year.")
                        return
                    edit["death_year"] = death_year
                    edit["death_date"] = death_date
                if death_place:
                    edit["death_place"] = death_place
            raw_fs = str(item.get("replacement_fs_id") or "").strip().upper()
            if raw_fs:
                if not geocode_places.FS_ID_RE.match(raw_fs):
                    bad("A FamilySearch ID looks like ABCD-123 (4 letters/digits, a dash, then 3-4).")
                    return
                edit["fs_id"] = raw_fs
                note, facts = self._fs_lookup_note(v, raw_fs)
                lookups[item["id"]] = note
                if facts.get("birth_place") and "place" not in edit and not before.get("birth_place"):
                    edit["place"] = " ".join(str(facts["birth_place"]).split())[:120]
                if deceased and facts.get("death_place") and "death_place" not in edit:
                    edit["death_place"] = " ".join(str(facts["death_place"]).split())[:120]
            if edit:
                edits[item["id"]] = edit
        if not edits:
            self._send_json({"ok": True, "changed": 0, "geocoded": {}, **snapshot(v)})
            return
        with v.lock:
            for pid, edit in edits.items():
                v.living_overrides[pid] = {**v.living_overrides.get(pid, {}), **edit}
            apply_living_overrides(v.tree, v.living_overrides)
        new_places = [e[k] for e in edits.values() for k in ("place", "death_place") if e.get(k)]
        try:
            rebuilt, found = rebuild_private_map(v, data, new_places)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"ok": False, "error": f"Couldn't update the map: {exc}"}, 500)
            return
        store_map(v, rebuilt)
        n_found = sum(1 for ok in found.values() if ok)
        n_dec = sum(1 for e in edits.values() if e.get("deceased"))
        msg = (f"Updated {len(edits)} relative{'s' if len(edits) != 1 else ''}"
               + (f" ({n_dec} marked deceased)" if n_dec else "")
               + (f"; located {n_found} of {len(found)} place{'s' if len(found) != 1 else ''}" if found else "") + ".")
        v.set_job(message=msg)
        self._send_json({"ok": True, "changed": len(edits), "geocoded": found, "message": msg,
                         "fs_lookup": lookups, **snapshot(v)})

    def _gedcom_root(self, v: Visitor, payload: dict[str, Any]) -> None:
        with v.lock:
            g = dict(v.gedcom) if v.gedcom else None
        if not g:
            self._send_json({"ok": False, "error": "Upload a family tree file (.ged, .zip or .rmtree) first."}, 404)
            return
        try:
            generations = int(payload.get("generations") or g.get("generations") or DEFAULT_MAP_GENERATIONS)
            if not 1 <= generations <= MAX_GENERATIONS:
                raise ValueError(f"generations must be between 1 and {MAX_GENERATIONS}.")
            root_birthplace = _flag(payload.get("includeRootBirthplace"), g.get("rootBirthplace", True))
            with v.lock:
                overrides = dict(v.living_overrides)
            tree = tree_from_source(g["source"], g["filename"],
                                    str(payload.get("rootId") or "") or None, generations, root_birthplace, overrides)
        except (ValueError, OSError) as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return
        if not try_start(v, kind="gedcom", message="Reading family tree…", generations=generations, source="gedcom"):
            self._send_json({"ok": False, "error": "A map is already being built."}, 409)
            return
        meta = tree["meta"]
        with v.lock:
            if v.gedcom:
                v.gedcom.update(rootId=meta["rootId"], rootName=(meta.get("rootNames") or [None])[0],
                                generations=generations, rootBirthplace=root_birthplace)
        start_gedcom_map(v, tree)
        self._send_json({"ok": True, "rootId": meta["rootId"], "personCount": meta["personCount"],
                         "rootBirthplace": root_birthplace,
                         "truncatedToMaxPeople": meta.get("truncatedToMaxPeople"), **snapshot(v)}, 202)


# ---------------------------------------------------------------- startup


def ensure_example_map() -> None:
    """Build the bundled sample map (data/sample_ancestry.ged, offline geocodes) once."""
    if EXAMPLE_MAP_PATH.exists():
        try:  # rebuild maps made before Place Health / the living-person filter existed
            current = json.loads(EXAMPLE_MAP_PATH.read_text(encoding="utf-8"))
            if ("placeHealth" in current and "livingExcludedCount" in current.get("meta", {}) and "branches" in current
                    and int(current.get("meta", {}).get("mapSchema") or 0) >= geocode_places.MAP_SCHEMA):
                return
        except (OSError, ValueError):
            pass
        _example_cache["data"] = None
    print("Building the sample map…", flush=True)
    EXAMPLE_MAP_PATH.parent.mkdir(parents=True, exist_ok=True)
    parsed = EXAMPLE_MAP_PATH.with_name("parsed_example.json")
    subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "parse_gedcom.py"),
         "--input", str(PROJECT_ROOT / "data" / "sample_ancestry.ged"), "--output", str(parsed), "--no-root-birthplace"],
        cwd=str(PROJECT_ROOT), check=False, stdout=subprocess.DEVNULL,
    )
    subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "geocode_places.py"), "--no-network", "--input", str(parsed),
         "--output", str(EXAMPLE_MAP_PATH), "--cache", str(EXAMPLE_MAP_PATH.with_name("example_geocode_cache.json"))],
        cwd=str(PROJECT_ROOT), check=False, stdout=subprocess.DEVNULL,
    )


def ensure_local_dataset() -> None:
    """Fresh downloads ship without personal data: start local mode on the sample map."""
    if DATA_PATH.exists() or not EXAMPLE_MAP_PATH.exists():
        return
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(EXAMPLE_MAP_PATH, DATA_PATH)


def main() -> int:
    global LOCAL, JOB_SLOTS
    is_hosted = _env_bool("HOSTED_MODE")
    parser = argparse.ArgumentParser(description=f"{brand.BRAND_NAME} web app (local or hosted).")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("PORT") or os.environ.get("ANCESTRY_MAP_PORT") or 8000))
    parser.add_argument("--host", default=os.environ.get("HOST") or ("0.0.0.0" if is_hosted else "127.0.0.1"),
                        help="Bind address (default 127.0.0.1 local, 0.0.0.0 hosted).")
    parser.add_argument("--hosted", action="store_true", help="Same as HOSTED_MODE=true.")
    parser.add_argument("--open", action="store_true", help="Open the map in your default browser.")
    parser.add_argument("--no-session-file", action="store_true",
                        help="Local mode: keep the FamilySearch sign-in in memory only.")
    args = parser.parse_args()
    if args.hosted and not is_hosted:
        is_hosted = True
        if not os.environ.get("HOST") and args.host == "127.0.0.1":
            args.host = "0.0.0.0"

    SERVER.update(
        hosted=is_hosted, port=args.port, host=args.host,
        public_base=(os.environ.get("PUBLIC_BASE_URL") or "").strip().rstrip("/"),
        session_ttl=float(os.environ.get("SESSION_TTL_HOURS") or 4) * 3600,
        max_sessions=_env_int("MAX_SESSIONS", 2000),
        max_people=_env_int("ANCESTRY_MAP_MAX_PEOPLE", 120),
        max_upload=_env_int("MAX_UPLOAD_MB", 10) * 1024 * 1024,
        geocode_cap=_env_int("ANCESTRY_MAP_MAX_GEOCODE_QUERIES", 150),
    )
    JOB_SLOTS = threading.BoundedSemaphore(max(1, _env_int("MAX_CONCURRENT_JOBS", 2)))
    POSTERS.ttl = int(SERVER["session_ttl"])
    ensure_example_map()
    if is_hosted:
        threading.Thread(target=_sweeper, daemon=True).start()
    else:
        persist = not args.no_session_file and fso.load_config(args.port)["remember_session"]
        LOCAL = Visitor("local", persist_auth=persist)
        ensure_local_dataset()

    ThreadingHTTPServer.daemon_threads = True
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    if is_hosted:
        where = SERVER["public_base"] or f"http://{args.host}:{args.port}"
        print(f"{brand.BRAND_NAME} (hosted mode) listening on {args.host}:{args.port} - public URL {where}", flush=True)
        if not os.environ.get("FAMILYSEARCH_CLIENT_ID"):
            print("  FAMILYSEARCH_CLIENT_ID not set: GEDCOM upload works; the FamilySearch sign-in button stays hidden until it is set.", flush=True)
    else:
        url = f"http://127.0.0.1:{args.port}" if args.host in ("127.0.0.1", "0.0.0.0", "localhost") else f"http://{args.host}:{args.port}"
        print(f"{brand.BRAND_NAME} running at {url}  (Ctrl+C to stop)", flush=True)
        if args.open:
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

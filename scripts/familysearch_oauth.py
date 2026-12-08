#!/usr/bin/env python3
"""FamilySearch OAuth 2.0 (Authorization Code + PKCE) and Platform API client.

Pure Python 3 standard library - no pip installs.

Verified against developers.familysearch.org (Dec 2026):

  Authorization  https://ident.familysearch.org/cis-web/oauth2/v3/authorization       (production)
                 https://identbeta.familysearch.org/cis-web/oauth2/v3/authorization   (beta)
  Token          https://ident.familysearch.org/cis-web/oauth2/v3/token               (production)
                 https://identbeta.familysearch.org/cis-web/oauth2/v3/token           (beta)
  Platform API   https://api.familysearch.org  /  https://apibeta.familysearch.org

  * response_type=code, client_id=<App Key>, redirect_uri (must be pre-registered
    with FamilySearch), state, scope=openid (optional), code_challenge +
    code_challenge_method=S256 (PKCE: required for native apps, recommended for web).
  * Token request: form POST grant_type=authorization_code, client_id, code,
    redirect_uri, code_verifier.  Codes are single-use and expire after 5 minutes.
  * Access tokens expire after inactivity, max life 24 hours.  Refresh tokens are
    "not available for general use", so the user simply signs in again.
  * GET /platform/users/current                     -> users[0].{id, displayName, personId}
  * GET /platform/tree/ancestry?person=&generations=1..8&personDetails=true
        -> GEDCOM X "persons"; each has display.ascendancyNumber (Ahnentafel:
           1 = person, 2n = father of n, 2n+1 = mother of n).
  * GET /platform/tree/persons/{id}

Configuration (environment variables win over config.json):

  FAMILYSEARCH_CLIENT_ID     App Key
  FAMILYSEARCH_ENV           production | beta       (default beta)
  FAMILYSEARCH_REDIRECT_URI  default http://127.0.0.1:<port>/api/auth/callback
  FAMILYSEARCH_AUTH_BASE     override identity host (tests / mock servers)
  FAMILYSEARCH_API_BASE      override platform API host (tests / mock servers)
  ANCESTRY_MAP_CONFIG        path of config.json   (default <project>/config.json)
  ANCESTRY_MAP_HOME          session dir           (default ~/.ancestry-map)

Tokens are only ever kept in memory and (optionally) in ~/.ancestry-map/session.json
with 0600 permissions.  They are never printed, logged, or written under web/.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import brand  # noqa: E402

ENVIRONMENTS: dict[str, dict[str, str]] = {
    "production": {
        "auth_base": "https://ident.familysearch.org",
        "api_base": "https://api.familysearch.org",
    },
    "beta": {
        "auth_base": "https://identbeta.familysearch.org",
        "api_base": "https://apibeta.familysearch.org",
    },
    # FamilySearch's internal integration environment (not for external developers).
    "integration": {
        "auth_base": "https://identint.familysearch.org",
        "api_base": "https://api-integ.familysearch.org",
    },
}
AUTHORIZE_PATH = "/cis-web/oauth2/v3/authorization"
TOKEN_PATH = "/cis-web/oauth2/v3/token"
ACCEPT = "application/x-fs-v1+json"
USER_AGENT = f"{brand.BRAND_CAMEL}/2.0 (genealogy map; +{brand.SITE_URL}; python-urllib)"
MAX_ANCESTRY_GENERATIONS = 8  # FamilySearch limit per ancestry request
TOKEN_MAX_AGE = 24 * 3600
PENDING_TTL = 10 * 60
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9\-_.]{6,128}$")


class FamilySearchAPIError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class AuthExpiredError(FamilySearchAPIError):
    """The access token was rejected (expired or revoked) - sign in again."""


# ---------------------------------------------------------------- file helpers


def _write_private(path: Path, data: dict[str, Any]) -> None:
    """Write JSON readable/writable by the owner only (0600)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700) if path.parent.name == ".ancestry-map" else None
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def config_path() -> Path:
    return Path(os.environ.get("ANCESTRY_MAP_CONFIG") or PROJECT_ROOT / "config.json")


def session_dir() -> Path:
    return Path(os.environ.get("ANCESTRY_MAP_HOME") or Path.home() / ".ancestry-map")


def session_path() -> Path:
    return session_dir() / "session.json"


# ---------------------------------------------------------------------- config


def load_config(port: int = 8000, use_file: bool = True) -> dict[str, Any]:
    """Merged configuration: env vars > config.json > defaults.

    Hosted mode passes use_file=False: the App Key comes only from the server's
    FAMILYSEARCH_CLIENT_ID environment variable.
    """
    file_cfg = _read_json(config_path()) if use_file else {}
    env = (os.environ.get("FAMILYSEARCH_ENV") or file_cfg.get("env") or "beta").strip().lower()
    if env not in ENVIRONMENTS:
        env = "beta"
    client_id = (os.environ.get("FAMILYSEARCH_CLIENT_ID") or file_cfg.get("client_id") or "").strip()
    redirect = (
        os.environ.get("FAMILYSEARCH_REDIRECT_URI")
        or file_cfg.get("redirect_uri")
        or f"http://127.0.0.1:{port}/api/auth/callback"
    )
    auth_base = (os.environ.get("FAMILYSEARCH_AUTH_BASE") or file_cfg.get("auth_base") or ENVIRONMENTS[env]["auth_base"]).rstrip("/")
    api_base = (os.environ.get("FAMILYSEARCH_API_BASE") or file_cfg.get("api_base") or ENVIRONMENTS[env]["api_base"]).rstrip("/")
    return {
        "client_id": client_id,
        "env": env,
        "redirect_uri": redirect,
        "auth_base": auth_base,
        "api_base": api_base,
        "scope": file_cfg.get("scope") or "openid",
        "remember_session": bool(file_cfg.get("remember_session", True))
        and os.environ.get("ANCESTRY_MAP_NO_SESSION_FILE") not in {"1", "true", "yes"},
        "client_id_source": "env" if os.environ.get("FAMILYSEARCH_CLIENT_ID") else ("config.json" if file_cfg.get("client_id") else None),
    }


def save_config(client_id: str, env: str, redirect_uri: str | None = None) -> dict[str, Any]:
    client_id = (client_id or "").strip()
    env = (env or "beta").strip().lower()
    if not CLIENT_ID_RE.match(client_id):
        raise ValueError("That doesn't look like a FamilySearch App Key (letters, digits and dashes).")
    if env not in ("beta", "production"):
        raise ValueError("env must be 'beta' or 'production'.")
    cfg = _read_json(config_path())
    cfg.update({"client_id": client_id, "env": env})
    if redirect_uri:
        cfg["redirect_uri"] = redirect_uri
    _write_private(config_path(), cfg)
    return cfg


# ------------------------------------------------------------------------ PKCE


def make_code_verifier(length: int = 64) -> str:
    """RFC 7636 code verifier: 43-128 chars of [A-Za-z0-9-._~]."""
    length = max(43, min(128, length))
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def code_challenge_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class PendingLogins:
    """In-memory map of OAuth `state` -> PKCE verifier (single use, 10-minute TTL)."""

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}

    def create(self, cfg: dict[str, Any]) -> tuple[str, str]:
        """Return (authorization_url, state)."""
        self._purge()
        state = secrets.token_urlsafe(24)
        verifier = make_code_verifier()
        self._items[state] = {"verifier": verifier, "created": time.time(), "cfg": dict(cfg)}
        params = {
            "response_type": "code",
            "client_id": cfg["client_id"],
            "redirect_uri": cfg["redirect_uri"],
            "state": state,
            "code_challenge": code_challenge_s256(verifier),
            "code_challenge_method": "S256",
        }
        if cfg.get("scope"):
            params["scope"] = cfg["scope"]
        return f"{cfg['auth_base']}{AUTHORIZE_PATH}?{urllib.parse.urlencode(params)}", state

    def pop(self, state: str | None) -> dict[str, Any] | None:
        self._purge()
        if not state:
            return None
        return self._items.pop(state, None)

    def _purge(self) -> None:
        cutoff = time.time() - PENDING_TTL
        for key in [k for k, v in self._items.items() if v["created"] < cutoff]:
            self._items.pop(key, None)


# ------------------------------------------------------------------------ HTTP


def _request(
    url: str,
    *,
    method: str = "GET",
    token: str | None = None,
    form: dict[str, str] | None = None,
    accept: str = ACCEPT,
    retries: int = 2,
) -> tuple[int, Any]:
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    headers = {"Accept": accept, "User-Agent": USER_AGENT}
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = resp.read().decode("utf-8") or "{}"
                return resp.status, json.loads(body) if body.strip() else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            if exc.code == 429 and attempt < retries:
                wait = float(exc.headers.get("Retry-After") or 2)
                time.sleep(min(wait, 30))
                continue
            try:
                payload: Any = json.loads(body)
            except ValueError:
                payload = {"raw": body[:300]}
            return exc.code, payload
        except urllib.error.URLError as exc:
            if attempt < retries:
                time.sleep(1.5)
                continue
            raise FamilySearchAPIError(f"Could not reach {urllib.parse.urlparse(url).netloc}: {exc.reason}") from exc
    raise FamilySearchAPIError("FamilySearch request failed")


def _error_text(payload: Any) -> str:
    if isinstance(payload, dict):
        if payload.get("error_description") or payload.get("error"):
            return str(payload.get("error_description") or payload.get("error"))
        errors = payload.get("errors")
        if isinstance(errors, list) and errors:
            return str(errors[0].get("message") or errors[0].get("label") or errors[0])
    return str(payload)[:200]


def exchange_code(cfg: dict[str, Any], code: str, verifier: str) -> dict[str, Any]:
    """Exchange an authorization code (+ PKCE verifier) for tokens."""
    status, payload = _request(
        cfg["auth_base"] + TOKEN_PATH,
        method="POST",
        accept="application/json",
        form={
            "grant_type": "authorization_code",
            "client_id": cfg["client_id"],
            "code": code,
            "redirect_uri": cfg["redirect_uri"],
            "code_verifier": verifier,
        },
        retries=0,
    )
    if status != 200 or not isinstance(payload, dict) or not payload.get("access_token"):
        raise FamilySearchAPIError(f"Token exchange failed (HTTP {status}): {_error_text(payload)}", status)
    return payload


def api_get(cfg_or_base: dict[str, Any] | str, path: str, token: str) -> Any:
    base = cfg_or_base if isinstance(cfg_or_base, str) else cfg_or_base["api_base"]
    status, payload = _request(base.rstrip("/") + path, token=token)
    if status == 401:
        raise AuthExpiredError("FamilySearch rejected the access token (expired or signed out). Sign in again.", 401)
    if status == 403:
        raise FamilySearchAPIError(f"FamilySearch denied access: {_error_text(payload)}", 403)
    if status == 404:
        raise FamilySearchAPIError(f"Not found on FamilySearch: {path}", 404)
    if status == 410:
        raise FamilySearchAPIError(f"That person was deleted on FamilySearch: {path}", 410)
    if status not in (200, 203):
        raise FamilySearchAPIError(f"FamilySearch API error (HTTP {status}): {_error_text(payload)}", status)
    return payload


def fetch_current_user(access_token: str, api_base: str | None = None) -> dict[str, Any]:
    """GET /platform/users/current -> {id, displayName, personId}."""
    base = api_base or load_config()["api_base"]
    payload = api_get(base, "/platform/users/current", access_token)
    users = payload.get("users") if isinstance(payload, dict) else None
    if not users:
        raise FamilySearchAPIError("FamilySearch returned no current user.")
    user = users[0]
    return {
        "id": user.get("id") or user.get("treeUserId") or "",
        "displayName": user.get("displayName") or user.get("contactName") or "FamilySearch user",
        "personId": user.get("personId"),
    }


def user_cache_key(env: str, user_id: str) -> str:
    """Stable, non-reversible key used to name a user's private person cache."""
    return hashlib.sha256(f"{env}:{user_id}".encode()).hexdigest()[:16]


# ------------------------------------------------------------------- sessions


class SessionStore:
    """Holds the signed-in user's token in memory (+ optional 0600 session file)."""

    def __init__(self, persist: bool = True) -> None:
        self.persist = persist
        self._session: dict[str, Any] | None = None
        if persist:
            self._session = self._load()

    def _load(self) -> dict[str, Any] | None:
        data = _read_json(session_path())
        if not data.get("access_token"):
            return None
        if time.time() - float(data.get("createdAt") or 0) > TOKEN_MAX_AGE:
            self.clear()
            return None
        return data

    def get(self) -> dict[str, Any] | None:
        if self._session and time.time() - float(self._session.get("createdAt") or 0) > TOKEN_MAX_AGE:
            self.clear()
        return self._session

    def set(self, token: str, user: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
        self._session = {
            "access_token": token,
            "user": user,
            "env": cfg["env"],
            "api_base": cfg["api_base"],
            "cacheKey": user_cache_key(cfg["env"], user.get("id") or user.get("personId") or ""),
            "createdAt": time.time(),
        }
        if self.persist:
            _write_private(session_path(), self._session)
        return self._session

    def clear(self) -> None:
        self._session = None
        if not self.persist:
            return  # memory-only store (hosted visitors): never touch the shared file
        try:
            session_path().unlink()
        except FileNotFoundError:
            pass

    def public(self) -> dict[str, Any] | None:
        """Session info that is safe to send to the browser (no token)."""
        s = self.get()
        if not s:
            return None
        user = s.get("user") or {}
        return {"displayName": user.get("displayName"), "personId": user.get("personId"), "env": s.get("env")}


def load_saved_session() -> dict[str, Any] | None:
    """Read ~/.ancestry-map/session.json (for the CLI)."""
    return SessionStore(persist=True).get()


# --------------------------------------------------------------- GEDCOM X parse

GX = "http://gedcomx.org/"
FACT_KEYS = {
    "Birth": "birth",
    "Christening": "christening",
    "Baptism": "christening",
    "Death": "death",
    "Burial": "burial",
}


def _fact_kind(fact_type: str | None) -> str | None:
    if not fact_type:
        return None
    short = fact_type.rsplit("/", 1)[-1]
    return FACT_KEYS.get(short)


def _fact_date(fact: dict[str, Any]) -> str | None:
    date = fact.get("date") or {}
    normalized = date.get("normalized") or []
    if normalized and isinstance(normalized, list) and isinstance(normalized[0], dict) and normalized[0].get("value"):
        return normalized[0]["value"]
    return date.get("original") or None


def _fact_place(fact: dict[str, Any]) -> str | None:
    place = fact.get("place") or {}
    if place.get("original"):
        return place["original"]
    normalized = place.get("normalized") or []
    if normalized and isinstance(normalized[0], dict):
        return normalized[0].get("value")
    return None


def _place_standardized(fact: dict[str, Any]) -> bool:
    """True when FamilySearch returned a normalized value or a place-description link."""
    place = fact.get("place") or {}
    normalized = place.get("normalized") or []
    has_norm = any(isinstance(n, dict) and n.get("value") for n in normalized)
    return bool(has_norm or place.get("description") or place.get("id"))


def _person_name(person: dict[str, Any]) -> str:
    display = person.get("display") or {}
    if display.get("name"):
        return display["name"]
    for name in person.get("names") or []:
        for form in name.get("nameForms") or []:
            if form.get("fullText"):
                return form["fullText"]
    return "Unknown"


def _person_sex(person: dict[str, Any]) -> str | None:
    gtype = ((person.get("gender") or {}).get("type") or (person.get("display") or {}).get("gender") or "")
    gtype = gtype.rsplit("/", 1)[-1].lower()
    return {"male": "M", "female": "F"}.get(gtype)


def gedcomx_person_record(person: dict[str, Any]) -> dict[str, Any]:
    """One GEDCOM X person -> normalized record (same keys as familysearch_extracted.json)."""
    chosen: dict[str, dict[str, Any]] = {}
    for fact in person.get("facts") or []:
        kind = _fact_kind(fact.get("type"))
        if not kind:
            continue
        current = chosen.get(kind)
        if current is None or (fact.get("primary") and not current.get("primary")):
            chosen[kind] = fact
    display = person.get("display") or {}
    record: dict[str, Any] = {
        "id": person.get("id"),
        "name": _person_name(person),
        "sex": _person_sex(person),
        # FamilySearch's own flag. Kept as None when absent so the shared heuristic
        # (parse_gedcom.annotate_living) decides instead of assuming "deceased".
        "living": person["living"] if isinstance(person.get("living"), bool) else None,
        "death_recorded": False,
    }
    for kind in ("birth", "christening", "death", "burial"):
        fact = chosen.get(kind)
        record[f"{kind}_date"] = _fact_date(fact) if fact else None
        record[f"{kind}_place"] = _fact_place(fact) if fact else None
        # Place Health: was this place standardized against the FamilySearch place authority?
        record[f"{kind}_place_standardized"] = _place_standardized(fact) if fact and _fact_place(fact) else None
        if fact and kind in ("death", "burial"):
            record["death_recorded"] = True
    # display properties as a fallback when personDetails facts are missing
    record["birth_date"] = record["birth_date"] or display.get("birthDate")
    record["birth_place"] = record["birth_place"] or display.get("birthPlace")
    record["death_date"] = record["death_date"] or display.get("deathDate")
    record["death_place"] = record["death_place"] or display.get("deathPlace")
    return record


def parse_ancestry(payload: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, int], int]:
    """Parse an ancestry response.

    Returns ({id: record}, {id: depth relative to the requested person}, max depth).
    Parent links come from Ahnentafel numbers (2n father, 2n+1 mother) and are
    cross-checked with any GEDCOM X `relationships` / `childAndParentsRelationships`.
    """
    persons = payload.get("persons") or []
    records: dict[str, dict[str, Any]] = {}
    by_ahnen: dict[int, str] = {}
    depth: dict[str, int] = {}
    for person in persons:
        pid = person.get("id")
        if not pid:
            continue
        record = gedcomx_person_record(person)
        record["father_id"] = record["mother_id"] = None
        record["father_name"] = record["mother_name"] = None
        records[pid] = record
        number = (person.get("display") or {}).get("ascendancyNumber")
        try:
            n = int(str(number).strip())
        except (TypeError, ValueError):
            continue
        if n >= 1 and n not in by_ahnen:
            by_ahnen[n] = pid
            depth[pid] = n.bit_length() - 1

    for n, pid in by_ahnen.items():
        father, mother = by_ahnen.get(2 * n), by_ahnen.get(2 * n + 1)
        if father:
            records[pid]["father_id"] = father
        if mother:
            records[pid]["mother_id"] = mother

    def ref(obj: Any) -> str | None:
        if not isinstance(obj, dict):
            return None
        rid = obj.get("resourceId")
        if rid:
            return rid
        resource = obj.get("resource") or ""
        return resource.rsplit("/", 1)[-1].lstrip("#") or None

    for rel in payload.get("relationships") or []:
        if (rel.get("type") or "").rsplit("/", 1)[-1] != "ParentChild":
            continue
        parent, child = ref(rel.get("person1")), ref(rel.get("person2"))
        if parent in records and child in records:
            key = "mother_id" if records[parent].get("sex") == "F" else "father_id"
            records[child][key] = records[child][key] or parent
    for rel in payload.get("childAndParentsRelationships") or []:
        child = ref(rel.get("child"))
        if child not in records:
            continue
        for slot in ("father", "parent1", "mother", "parent2"):
            parent = ref(rel.get(slot))
            if parent not in records:
                continue
            is_mother = slot == "mother" or (slot.startswith("parent") and records[parent].get("sex") == "F")
            key = "mother_id" if is_mother else "father_id"
            records[child][key] = records[child][key] or parent

    for record in records.values():
        for key in ("father", "mother"):
            pid = record.get(f"{key}_id")
            if pid and pid in records:
                record[f"{key}_name"] = records[pid]["name"]
    max_depth = max(depth.values()) if depth else 0
    return records, depth, max_depth


def fetch_ancestry_gedcomx(
    ids: list[str],
    generations: int,
    access_token: str,
    api_base: str | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, dict[str, Any]]:
    """Fetch Gen 0..generations-1 for each starting ID via /platform/tree/ancestry.

    FamilySearch returns at most 8 generations per request, so deeper pedigrees
    are stitched together by re-querying from the people on the last fetched level.
    Each record gets `parentsKnown`: False for people on a fetch frontier whose
    parents were not requested (so caches know they may be incomplete).
    """
    base = api_base or load_config()["api_base"]
    out: dict[str, dict[str, Any]] = {}
    queue: list[tuple[str, int]] = [(pid, 0) for pid in ids]  # (person, absolute depth)
    seen_queries: set[str] = set()
    while queue:
        pid, offset = queue.pop(0)
        remaining = generations - offset  # levels still wanted, counting pid itself
        if remaining <= 0 or pid in seen_queries:
            continue
        seen_queries.add(pid)
        request_gens = max(1, min(MAX_ANCESTRY_GENERATIONS, remaining))
        if log:
            log(f"Reading ancestry of {pid} from FamilySearch ({request_gens} generations)…")
        path = (
            "/platform/tree/ancestry?"
            + urllib.parse.urlencode({"person": pid, "generations": request_gens, "personDetails": "true"})
        )
        payload = api_get(base, path, access_token)
        records, depths, _ = parse_ancestry(payload)
        if pid not in records:
            raise FamilySearchAPIError(f"FamilySearch returned no data for {pid}.")
        for rid, record in records.items():
            rel_depth = depths.get(rid)
            if rel_depth is None:
                continue
            abs_depth = offset + rel_depth
            if abs_depth > generations - 1:
                continue
            # People on the last level of this request may have unrequested parents.
            frontier = rel_depth >= request_gens - 1
            record["parentsKnown"] = not frontier or bool(record.get("father_id") or record.get("mother_id"))
            if frontier and abs_depth < generations - 1:
                # Need to go deeper than one request allows: stitch from here.
                queue.append((rid, abs_depth))
            previous = out.get(rid)
            if previous and previous.get("parentsKnown") and not record["parentsKnown"]:
                continue
            record["source"] = "oauth"
            record["fetchedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            out[rid] = record
        # Parent links to people beyond this request's frontier are filled in by stitched queries.
    return out


def fetch_person(pid: str, access_token: str, api_base: str | None = None) -> dict[str, Any]:
    """GET /platform/tree/persons/{id} -> normalized record (no parent links)."""
    base = api_base or load_config()["api_base"]
    payload = api_get(base, f"/platform/tree/persons/{urllib.parse.quote(pid)}", access_token)
    persons = payload.get("persons") or []
    match = next((p for p in persons if p.get("id") == pid), persons[0] if persons else None)
    if not match:
        raise FamilySearchAPIError(f"FamilySearch returned no person for {pid}.")
    return gedcomx_person_record(match)


class OAuthFetcher:
    """Fetcher used by build_ancestry_map.walk_ancestry in --source oauth mode."""

    def __init__(self, access_token: str, api_base: str, log: Callable[[str], None] | None = None) -> None:
        self.token = access_token
        self.api_base = api_base
        self.log = log

    def __enter__(self) -> "OAuthFetcher":
        return self

    def __exit__(self, *exc: Any) -> None:
        pass

    def fetch(self, ids: list[str], generations: int = 1) -> dict[str, dict[str, Any]]:
        return fetch_ancestry_gedcomx(ids, generations, self.token, self.api_base, self.log)

#!/usr/bin/env python3
"""Hosted (multi-user) mode tests for serve_map.py - no network, no real FamilySearch.

    python3 scripts/test_hosted_mode.py

Runs a mock FamilySearch (reused from test_oauth_and_gedcomx.py) and three app servers:
  A  HOSTED_MODE=true with an App Key, plain http on 127.0.0.1 (behind a pretend proxy)
  B  HOSTED_MODE=true, PUBLIC_BASE_URL=https://ancestry.example.com, no App Key, tiny TTL + session cap
  C  local mode (default) - must keep working exactly as before
Each simulated visitor keeps its own cookie jar.
"""

from __future__ import annotations

import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

import geocode_places
import parse_gedcom  # noqa: E402
import serve_map  # noqa: E402
from test_oauth_and_gedcomx import CLIENT_ID, USERS, Mock, MockHandler, OPENER, free_port  # noqa: E402

SAMPLE_GED = PROJECT_ROOT / "data" / "sample_ancestry.ged"
RESULTS: list[tuple[bool, str]] = []


def check(cond: bool, label: str) -> None:
    RESULTS.append((bool(cond), label))
    print(("  PASS  " if cond else "  FAIL  ") + label, flush=True)


class Client:
    """A browser: its own cookie jar (only ancestry_session matters)."""

    def __init__(self, base: str, name: str) -> None:
        self.base = base
        self.name = name
        self.cookie: str | None = None
        self.last_set_cookie: str | None = None

    def req(self, method: str, path: str, body=None, headers=None, raw: bytes | None = None):
        url = path if path.startswith("http") else self.base + path
        hdrs = dict(headers or {})
        data = raw
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        if self.cookie and url.startswith(self.base):
            hdrs["Cookie"] = f"ancestry_session={self.cookie}"
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            resp = OPENER.open(req, timeout=60)
            status, rheaders, payload = resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            status, rheaders, payload = exc.code, exc.headers, exc.read()
        sc = rheaders.get("Set-Cookie")
        self.last_set_cookie = sc
        if sc and sc.startswith("ancestry_session=") and url.startswith(self.base):
            self.cookie = sc.split(";", 1)[0].split("=", 1)[1]
        try:
            parsed = json.loads(payload or b"{}")
        except ValueError:
            parsed = payload.decode("utf-8", "replace")
        return status, rheaders, parsed

    def get(self, path: str, **kw):
        return self.req("GET", path, **kw)

    def post(self, path: str, body=None, **kw):
        return self.req("POST", path, body if body is not None else {}, **kw)

    def wait(self, timeout: float = 120) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            _, _, st = self.get("/api/status")
            if st.get("state") in ("done", "error"):
                return st
            time.sleep(0.3)
        raise TimeoutError(f"{self.name}: job did not finish")

    def login_start(self) -> str:
        """/api/auth/login -> FamilySearch authorize URL."""
        _, h, _ = self.get("/api/auth/login")
        return h.get("Location", "")


def authorize(auth_url: str, user: str) -> str:
    """Pretend the user signs in on FamilySearch; returns our callback URL."""
    Mock.next_login = user
    _, h, _ = Client("http://x", "fs").get(auth_url)
    return h.get("Location", "")


def start_server(env_extra: dict[str, str], tmp: Path, name: str, mock_base: str) -> tuple[subprocess.Popen, str, Path]:
    port = free_port()
    (tmp / "data").mkdir(parents=True, exist_ok=True)
    shutil.copy(PROJECT_ROOT / "data" / "geocode_cache.json", tmp / "geocode_cache.json")
    env = dict(os.environ)
    for key in ("FAMILYSEARCH_CLIENT_ID", "FAMILYSEARCH_ACCESS_TOKEN", "FAMILYSEARCH_ENV", "FAMILYSEARCH_REDIRECT_URI",
                "HOSTED_MODE", "PUBLIC_BASE_URL", "PORT", "HOST", "SESSION_TTL_HOURS", "MAX_SESSIONS",
                "ANCESTRY_MAP_MAX_PEOPLE", "ALLOWED_HOSTS"):
        env.pop(key, None)
    env.update({
        "FAMILYSEARCH_AUTH_BASE": mock_base,
        "FAMILYSEARCH_API_BASE": mock_base,
        "ANCESTRY_MAP_CONFIG": str(tmp / "config.json"),
        "ANCESTRY_MAP_HOME": str(tmp / "home"),
        "ANCESTRY_MAP_DATA_DIR": str(tmp / "data"),
        "ANCESTRY_MAP_OUTPUT": str(tmp / "out" / "ancestry_map_data.json"),
        "ANCESTRY_MAP_STANDALONE": str(tmp / "out" / "standalone.html"),
        "ANCESTRY_MAP_GEOCODE_CACHE": str(tmp / "geocode_cache.json"),
        "ANCESTRY_MAP_GEOCODE_OFFLINE": "1",
        "ANCESTRY_MAP_DISABLE_BROWSER": "1",
        "PORT": str(port),
        "HOST": "127.0.0.1",
    })
    env.update(env_extra)
    log = tmp / "server.log"
    proc = subprocess.Popen([sys.executable, str(SCRIPT_DIR / "serve_map.py")], cwd=str(PROJECT_ROOT), env=env,
                            stdout=open(log, "w"), stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    for _ in range(150):
        try:
            urllib.request.urlopen(base + "/api/health", timeout=2)
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.1)
    return proc, base, log


def big_gedcom(n: int = 500) -> bytes:
    """A synthetic n-person GEDCOM (a deep binary pedigree plus unrelated people) with unusual place names."""
    places = ["Salt Lake City, Utah, United States", "Copenhagen, Denmark", "Atlantis Nowhereville"]
    lines = ["0 HEAD", "1 CHAR UTF-8"]
    fams: list[tuple[int, int, int]] = []
    nxt = [1]

    def person(sex: str, birth: int) -> int:
        i = nxt[0]
        nxt[0] += 1
        surname = ["Christensen", "Allen", "Pendleton"][i % 3]
        lines.extend([f"0 @I{i}@ INDI", f"1 NAME Given{i} /{surname}/", f"1 SEX {sex}", "1 BIRT",
                      f"2 DATE {birth}", f"2 PLAC {places[i % 3]}"])
        return i

    def grow(child: int, birth: int, depth: int) -> None:
        if depth == 0 or nxt[0] > n - 3:
            return
        f, m = person("M", birth - 28), person("F", birth - 26)
        fams.append((f, m, child))
        grow(f, birth - 28, depth - 1)
        grow(m, birth - 26, depth - 1)

    root = person("F", 1985)
    grow(root, 1985, 8)
    while nxt[0] <= n:
        person("M", 1900)
    for k, (f, m, c) in enumerate(fams):
        lines.extend([f"0 @F{k}@ FAM", f"1 HUSB @I{f}@", f"1 WIFE @I{m}@", f"1 CHIL @I{c}@"])
    lines.append("0 TRLR")
    return ("\n".join(lines) + "\n").encode()


def ids_in(data: dict) -> set[str]:
    return {p.get("id") for p in data.get("people", [])}


def ancestor_ids(data: dict) -> set[str]:
    """Mapped people minus the 'You (birthplace)' anchor of a living starting person."""
    return {p.get("id") for p in data.get("people", []) if not p.get("isRootAnchor")}


def anchors_in(data: dict) -> list[dict]:
    return [p for p in data.get("people", []) if p.get("isRootAnchor")]


def deceased_ids(data: dict) -> set[str]:
    """Mapped people who are neither living nor the starting person."""
    return {p["id"] for p in data.get("people", []) if not p.get("living") and not p.get("isRootAnchor")}


def cookie_flags(sc: str | None) -> set[str]:
    return {part.strip().split("=")[0].lower() for part in (sc or "").split(";")[1:]}


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="ancestry-hosted-test-"))
    mock_port = free_port()
    mock = ThreadingHTTPServer(("127.0.0.1", mock_port), MockHandler)
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    mock_base = f"http://127.0.0.1:{mock_port}"
    procs: list[subprocess.Popen] = []
    try:
        A, base_a, log_a = start_server(
            {"HOSTED_MODE": "true", "FAMILYSEARCH_CLIENT_ID": CLIENT_ID, "FAMILYSEARCH_ENV": "beta",
             "ANCESTRY_MAP_MAX_PEOPLE": "20", "MAX_CONCURRENT_JOBS": "2"},
            root / "A", "A", mock_base)
        procs.append(A)

        # ------------------------------------------------------------------
        print("\n[1] health, cookies, hosted guards", flush=True)
        s, _, h = Client(base_a, "probe").get("/api/health", headers={"Host": "evil.example"})
        check(s == 200 and h == {"ok": True, "mode": "hosted"}, f"GET /api/health -> 200 {h}")

        alice, bob, carol, dave = (Client(base_a, n) for n in ("alice", "bob", "carol", "dave"))
        _, _, st_a = alice.get("/api/auth/status")
        sc_alice = alice.last_set_cookie
        bob.get("/api/auth/status")
        sc_bob = bob.last_set_cookie
        check(bool(alice.cookie) and bool(bob.cookie) and alice.cookie != bob.cookie,
              "Alice and Bob get distinct ancestry_session cookies")
        check(len(alice.cookie or "") == 43, "session id is 256-bit (43 url-safe chars)")
        flags = cookie_flags(sc_alice)
        check({"httponly", "path", "samesite"} <= flags and "samesite=lax" in sc_alice.lower(),
              f"cookie is HttpOnly; SameSite=Lax ({sc_alice.split(';', 1)[1].strip()})")
        check("secure" not in flags, "no Secure flag on plain http without X-Forwarded-Proto")
        check(st_a.get("hostedMode") is True and st_a.get("configured") is True, "auth/status: hostedMode + configured")
        check(st_a.get("browserFallbackAvailable") is False, "browser fallback hidden in hosted mode")
        check("clientIdSource" not in st_a, "hosted auth/status doesn't reveal config internals")
        forged = Client(base_a, "forger")
        forged.cookie = "A" * 43
        forged.get("/api/status")
        check(forged.cookie != "A" * 43, "unknown/forged session id is replaced with a fresh one")

        s, _, r = alice.post("/api/auth/config", {"client_id": "a02EVIL0000000000", "env": "production"})
        check(s == 403, f"POST /api/auth/config -> 403 in hosted mode ({r.get('error', '')[:50]}…)")
        check(not (root / "A" / "config.json").exists(), "config.json not written")
        s, _, r = alice.post("/api/build", {"ids": ["KWZX-DPL"], "generations": 3, "source": "browser"})
        check(s == 400, "browser source refused in hosted mode")
        s, _, r = alice.post("/api/build", {"ids": ["KWZX-DPL"], "generations": 3})
        check(s == 401 and r.get("authRequired"), "build before sign-in -> 401 authRequired")
        s, _, r = alice.post("/api/build", {"ids": ["KWZX-DPL"]}, headers={"Origin": "https://evil.example"})
        check(s == 403, "cross-origin POST rejected")
        s, _, r = alice.req("POST", "/api/build", raw=b"ids=KWZX-DPL",
                            headers={"Content-Type": "application/x-www-form-urlencoded"})
        check(s == 403, "form-encoded (CSRF-able) POST rejected")
        s, _, r = carol.get("/data/ancestry_map_data.json")
        check(s == 200 and r.get("isExampleData") is True, "/data/ancestry_map_data.json = sample map (never the box owner's map)")
        s, _, r = carol.get("/data/familysearch_extracted.json")
        check(s == 404, "other /data/ files are not served")

        # ------------------------------------------------------------------
        print("\n[2] isolated OAuth (interleaved sign-ins)", flush=True)
        url_a = alice.login_start()
        url_b = bob.login_start()
        q_a = urllib.parse.parse_qs(urllib.parse.urlparse(url_a).query)
        check(q_a.get("redirect_uri", [""])[0] == base_a + "/api/auth/callback",
              f"redirect_uri derived from request host: {q_a.get('redirect_uri', [''])[0]}")
        cb_a = authorize(url_a, "alice")
        cb_b = authorize(url_b, "bob")
        # Carol tries to complete Alice's sign-in with Alice's callback URL: state isn't in her session.
        s, h, _ = carol.get(cb_a)
        check("auth_error" in h.get("Location", ""), "another visitor can't complete Alice's sign-in (state is per-session)")
        s, h, _ = bob.get(cb_b)
        check(h.get("Location") == "/?auth=ok", "Bob completes sign-in first")
        s, h, _ = alice.get(cb_a)
        check(h.get("Location") == "/?auth=ok", "Alice completes her sign-in afterwards")
        _, _, sa = alice.get("/api/auth/status")
        _, _, sb = bob.get("/api/auth/status")
        _, _, scarol = carol.get("/api/auth/status")
        check(sa["authenticated"] and sa["user"]["displayName"] == USERS["alice"]["displayName"], "Alice sees Alice")
        check(sb["authenticated"] and sb["user"]["displayName"] == USERS["bob"]["displayName"], "Bob sees Bob")
        check(not scarol["authenticated"], "Carol is still signed out")
        check(not (root / "A" / "home" / "session.json").exists(), "no session.json written in hosted mode")

        # ------------------------------------------------------------------
        print("\n[3] concurrent builds, isolated maps", flush=True)
        results: dict[str, tuple[int, dict]] = {}

        def build(c: Client, pid: str) -> None:
            s, _, r = c.post("/api/build", {"ids": [pid], "generations": 4})
            results[c.name] = (s, r)

        ts = [threading.Thread(target=build, args=(alice, USERS["alice"]["personId"])),
              threading.Thread(target=build, args=(bob, USERS["bob"]["personId"]))]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        check(results["alice"][0] == 202 and results["bob"][0] == 202, "both builds accepted at the same time")
        _, _, st_c = carol.get("/api/status")
        check(st_c["state"] == "idle", "Carol's build state is untouched (idle)")
        fa, fb = alice.wait(), bob.wait()
        check(fa["state"] == "done" and fb["state"] == "done", f"both done: '{fa['message']}' / '{fb['message']}'")
        _, _, ma = alice.get("/api/map-data")
        _, _, mb = bob.get("/api/map-data")
        _, _, mc = carol.get("/api/map-data")
        ia, ib = ancestor_ids(ma), ancestor_ids(mb)
        check(len(anchors_in(ma)) == 1 and anchors_in(ma)[0]["name"] == "You"
              and USERS["alice"]["displayName"] not in json.dumps(ma),
              "Alice's living starting person appears only as an anonymous 'You (birthplace)' anchor")
        check(len(ia) == 14 and all(i.startswith("A") for i in ia), f"Alice's map: 14 of her own deceased ancestors ({len(ia)})")
        check(len(ib) == 14 and all(i.startswith("B") for i in ib), f"Bob's map: 14 of his own deceased ancestors ({len(ib)})")
        check(not (ia & ib), "no person appears in both maps")
        check(USERS["alice"]["personId"] not in ib, "Bob never sees Alice's living starting person")
        check(mc.get("isExampleData") is True, "Carol still sees the sample map")
        _, _, sta = alice.get("/api/status")
        check(sta["dataset"]["startIds"] != mb["meta"].get("startIds") and sta["dataset"]["livingExcludedCount"] == 0,
              "status dataset is per-visitor (living root shown as birthplace anchor, nobody else excluded)")
        s, h, html = bob.get("/api/map-standalone")
        check(s == 200 and "attachment" in (h.get("Content-Disposition") or "") and "Bob" in html and "Alice" not in html,
              "standalone download contains only Bob's map")
        leftovers = sorted(p.name for p in (root / "A" / "data").glob("*") if p.name.startswith(("cache_", "person_cache")))
        check(not leftovers, f"no per-user person caches left on disk ({leftovers})")
        tmp_builds = [p for p in Path(tempfile.gettempdir()).glob("ancestry-build-*")]
        check(not tmp_builds, "build scratch directories cleaned up")

        # ------------------------------------------------------------------
        print("\n[4] GEDCOM upload (no login) is private to the uploader", flush=True)
        raw = SAMPLE_GED.read_bytes()
        s, _, r = carol.req("POST", "/api/upload-gedcom?generations=6", raw=raw,
                            headers={"Content-Type": "application/octet-stream", "X-Filename": "my%20tree.ged"})
        check(s == 202 and r.get("ok"), f"raw upload accepted (202): {r.get('totalPeople')} people in file")
        check(len(r.get("candidates") or []) == 31 and r.get("rootId") == "@I1@", "returns candidate roots + auto-selected root")
        check(r.get("truncatedToMaxPeople") == 20 and r.get("personCount", 99) <= 20,
              f"ancestor cap applied (ANCESTRY_MAP_MAX_PEOPLE=20 -> {r.get('personCount')})")
        fc = carol.wait()
        check(fc["state"] == "done", f"geocode job done: {fc['message']}")
        _, _, mc = carol.get("/api/map-data")
        check(mc.get("isExampleData") is False and mc["meta"].get("dataSource") == "gedcom"
              and mc["meta"].get("sourceName") == "my tree.ged", "Carol's map now comes from her file")
        check(len(mc.get("markers", [])) > 0, f"places geocoded from the shared cache ({len(mc.get('markers', []))} markers)")
        _, _, ma2 = alice.get("/api/map-data")
        _, _, md = dave.get("/api/map-data")
        check(ancestor_ids(ma2) == ia, "Alice's map unchanged by Carol's upload")
        check(md.get("isExampleData") is True, "Dave (new visitor) still sees the sample")
        s, _, _ = bob.get("/api/gedcom")
        check(s == 404, "Bob can't read Carol's uploaded file summary")
        s, _, g = carol.get("/api/gedcom")
        check(s == 200 and "path" not in g and len(g["candidates"]) == 31, "Carol can (server path hidden)")
        s, _, r = carol.post("/api/gedcom/root", {"rootId": "@I2@", "generations": 3})
        fc = carol.wait()
        _, _, mc2 = carol.get("/api/map-data")
        check(s == 202 and fc["state"] == "done" and mc2["meta"]["rootIds"] == ["@I2@"],
              f"re-root to @I2@: {mc2['meta'].get('rootNames')}")
        s, _, r = dave.post("/api/upload-gedcom", {"filename": "dave.ged", "content": raw.decode("utf-8"), "maxGenerations": 2})
        fd = dave.wait()
        _, _, md = dave.get("/api/map-data")
        check(s == 202 and fd["state"] == "done" and len(deceased_ids(md)) == 1 and md["meta"].get("livingExcludedCount") == 0
              and md["meta"].get("livingShownPrivately") == 2 and md["meta"].get("privateSession") is True and len(anchors_in(md)) == 1,
              f"JSON upload (private session), 2 generations -> 1 deceased parent + living mother shown privately + 'You' star ({md['meta'].get('personCount')}, {md['meta'].get('livingShownPrivately')})")
        anchor_markers = [m for m in md.get("markers", []) if m.get("anchor")]
        check(len(anchor_markers) == 1 and anchor_markers[0].get("anchorLabel") == "You (birthplace)"
              and anchor_markers[0].get("kind") == "birth",
              "anchor gets exactly one 'You (birthplace)' birth marker (default includeRootBirthplace=true)")
        s, _, r = dave.post("/api/gedcom/root", {"rootId": "@I1@", "generations": 2, "includeRootBirthplace": False})
        dave.wait()
        _, _, md_off = dave.get("/api/map-data")
        check(s == 202 and not anchors_in(md_off) and not any(m.get("anchor") for m in md_off.get("markers", []))
              and md_off["meta"].get("livingExcludedCount") == 1 and md_off["meta"].get("livingShownPrivately") == 1,
              "includeRootBirthplace=false hides the starting person (excluded); the living mother stays (private session)")
        s, _, g_off = dave.get("/api/gedcom")
        check(s == 200 and g_off.get("rootBirthplace") is False, "the birthplace choice is remembered for the upload")
        s, _, r = dave.req("POST", "/api/upload-gedcom", raw=raw, headers={"Content-Type": "application/octet-stream"})
        check(s == 400, "raw upload without X-Filename rejected (CSRF guard)")
        s, _, r = dave.req("POST", "/api/upload-gedcom", raw=raw, headers={"Content-Type": "text/html", "X-Filename": "x.ged"})
        check(s == 415, "unexpected content type -> 415")
        s, _, r = dave.req("POST", "/api/upload-gedcom", raw=b"hello world, not a tree",
                           headers={"Content-Type": "application/octet-stream", "X-Filename": "x.ged"})
        check(s == 400 and "GEDCOM" in r.get("error", ""), "non-GEDCOM file -> friendly 400")
        big = b"0 HEAD\n" + b"1 NOTE " + b"x" * (10 * 1024 * 1024) + b"\n"
        try:
            s, _, r = dave.req("POST", "/api/upload-gedcom", raw=big,
                               headers={"Content-Type": "application/octet-stream", "X-Filename": "big.ged"})
        except (ConnectionError, urllib.error.URLError):
            s = 413  # server may close before reading the body
        check(s == 413, "files over 10 MB -> 413")
        s, _, r = carol.req("POST", "/api/upload-gedcom", raw=raw,
                            headers={"Content-Type": "application/octet-stream", "X-Filename": "x.ged",
                                     "Origin": "https://evil.example"})
        check(s == 403, "cross-origin upload rejected")
        # a 500-person file: every person is searchable, friendly progress, partial geocoding is fine
        erin = Client(base_a, "erin")
        s, _, r = erin.req("POST", "/api/upload-gedcom?generations=6", raw=big_gedcom(500),
                           headers={"Content-Type": "application/octet-stream", "X-Filename": "big.ged"})
        check(s == 202 and r["totalPeople"] == 500 and len(r["candidates"]) == 500,
              f"500-person file: all {len(r.get('candidates', []))} people offered as starting points")
        names = [c["name"] for c in r["candidates"]]
        check(sum("Christensen" in n for n in names) > 100 and all("birthYear" in c for c in r["candidates"]),
              "candidates carry names + birth years (client-side name search)")
        fe = erin.wait()
        check(fe["state"] == "done", f"500-person map done despite unlocatable places: {fe['message']}")
        check(any(p.startswith("Mapping places (") for p in fe["progress"]), "progress includes 'Mapping places (n / total)…'")
        check(any(p.startswith("Found 500 people") for p in fe["progress"]), "progress includes 'Found 500 people…'")
        check("couldn't be located" in fe["message"], "done message reports places that couldn't be located")
        s, _, r = erin.post("/api/gedcom/root", {"rootId": r["candidates"][5]["id"], "generations": 8})
        fe = erin.wait()
        check(s == 202 and fe["state"] == "done", f"Update Map with another person + 8 generations: {fe['message']}")
        s, _, r = erin.post("/api/gedcom/root", {"rootId": "@NOPE@", "generations": 4})
        check(s == 400, "unknown starting person -> 400")
        s, _, _ = carol.post("/api/sample")
        _, _, mc3 = carol.get("/api/map-data")
        check(s == 200 and mc3.get("isExampleData") is True, "POST /api/sample -> back to the sample map")

        # ------------------------------------------------------------------
        print("\n[5] sign-out clears only that visitor", flush=True)
        s, _, r = alice.post("/api/auth/logout", {})
        _, _, ma3 = alice.get("/api/map-data")
        _, _, sb2 = bob.get("/api/auth/status")
        _, _, mb2 = bob.get("/api/map-data")
        check(s == 200 and not r["authenticated"] and ma3.get("isExampleData") is True,
              "Alice signs out -> her map is cleared")
        check(sb2["authenticated"] and ancestor_ids(mb2) == ib, "Bob stays signed in with his map")

        print("\n[6] https: Secure cookie + https redirect_uri (X-Forwarded-Proto)", flush=True)
        eve = Client(base_a, "eve")
        eve.get("/api/auth/status", headers={"X-Forwarded-Proto": "https", "Host": "family.example.org"})
        check("secure" in cookie_flags(eve.last_set_cookie), "X-Forwarded-Proto: https -> Secure cookie")
        _, h, _ = eve.get("/api/auth/login", headers={"X-Forwarded-Proto": "https", "Host": "family.example.org"})
        ru = urllib.parse.parse_qs(urllib.parse.urlparse(h.get("Location", "")).query).get("redirect_uri", [""])[0]
        check(ru == "https://family.example.org/api/auth/callback", f"redirect_uri = {ru}")

        log = log_a.read_text()
        tokens = list(Mock.tokens)
        check(tokens and not any(t in log for t in tokens), "no access token in the hosted server log")
        check("code=" not in log, "OAuth codes redacted from the log")

        # ------------------------------------------------------------------
        print("\n[7] PUBLIC_BASE_URL=https://…, no App Key, TTL + session cap", flush=True)
        B, base_b, _ = start_server(
            {"HOSTED_MODE": "true", "PUBLIC_BASE_URL": "https://ancestry.example.com",
             "SESSION_TTL_HOURS": "0.0005", "MAX_SESSIONS": "3"},
            root / "B", "B", mock_base)
        procs.append(B)
        good = {"Host": "ancestry.example.com"}
        frank = Client(base_b, "frank")
        s, _, st = frank.get("/api/auth/status", headers=good)
        check(s == 200 and "secure" in cookie_flags(frank.last_set_cookie), "https PUBLIC_BASE_URL -> Secure cookie even on plain hop")
        check(st["configured"] is False and st["signInAvailable"] is False, "no App Key -> sign-in 'coming soon'")
        check(st["redirectUri"] == "https://ancestry.example.com/api/auth/callback", f"redirectUri = {st['redirectUri']}")
        _, h, _ = frank.get("/api/auth/login", headers=good)
        check("auth_error" in h.get("Location", ""), "login without App Key -> friendly redirect")
        s, _, _ = frank.get("/api/status", headers={"Host": "evil.example"})
        check(s == 421, "unknown Host header -> 421 (DNS-rebinding guard)")
        s, _, _ = frank.get("/api/health", headers={"Host": "evil.example"})
        check(s == 200, "/api/health works for any Host (load balancer checks)")
        s, _, r = frank.req("POST", "/api/upload-gedcom?generations=3", raw=raw,
                            headers={"Content-Type": "application/octet-stream", "X-Filename": "f.ged", **good,
                                     "Origin": "https://ancestry.example.com"})
        check(s == 202 and frank.wait()["state"] == "done", "GEDCOM upload works with no App Key configured")
        old = frank.cookie
        time.sleep(2.2)
        frank.get("/api/status", headers=good)
        check(frank.cookie != old, "idle session expires after SESSION_TTL_HOURS (new id issued)")
        _, _, mf = frank.get("/api/map-data", headers=good)
        check(mf.get("isExampleData") is True, "expired session's map is gone")
        clients = [Client(base_b, f"v{i}") for i in range(4)]
        for c in clients:
            c.get("/api/status", headers=good)
        first = clients[0].cookie
        clients[0].get("/api/status", headers=good)
        check(clients[0].cookie != first, "MAX_SESSIONS cap evicts the least-recently-used session")

        # ------------------------------------------------------------------
        print("\n[8] privacy: /privacy + /terms, living-person filter, Place Health, clear my data", flush=True)
        gina = Client(base_a, "gina")
        for path, title in (("/privacy", "Privacy Policy"), ("/terms", "Terms of Service")):
            s, h, body = gina.get(path)
            check(s == 200 and (h.get("Content-Type") or "").startswith("text/html") and isinstance(body, str)
                  and "<h1" in body and title in body and "<table>" in body if path == "/privacy" else
                  s == 200 and (h.get("Content-Type") or "").startswith("text/html") and title in body and "<h2" in body,
                  f"GET {path} -> 200 styled HTML rendered from docs/ops ({len(body) if isinstance(body, str) else 0} bytes)")
            check("[ENG" not in body and "delete before publishing" not in body.lower() and "<script" not in body.lower(),
                  f"{path}: internal [ENG]/open-item notes stripped, no scripts")
        s, _, body = gina.get("/privacy/")
        check(s == 200 and "Privacy Policy" in body, "/privacy/ (trailing slash) works too")
        s, _, home = gina.get("/")
        check(s == 200 and 'href="/privacy"' in home and 'href="/terms"' in home and "Privacy Policy" in home
              and "Terms of Service" in home, "home page has Privacy Policy + Terms of Service footer links")
        check("deleted when you leave" not in home and "4 hours of inactivity" in home,
              "upload privacy copy is accurate (4 h inactivity / clear / restart), no 'deleted when you leave'")
        check('id="ph-pill"' in home and 'id="ph-drawer"' in home and 'data-filter="ambiguous"' in home,
              "Place Health pill + drawer with filter tabs are in the page")
        # Export guides, verified against the official help pages (Dec 2026).
        check(all(s in home for s in ("RootsMagic 12 Essentials", "Create a New RootsMagic file", "Download from an Online Tree",
                                      "The FamilySearch person with this ID", "Export Data", "GEDCOM File",
                                      "rootsmagic.com/familysearch/download-tree",
                                      "4 generations of ancestors", "0 descendants",
                                      "RootsMagic also downloads every ancestor", "700–1,000+",
                                      "filters down to your direct ancestors")),
              "FamilySearch guide: verified RootsMagic 12 Essentials steps + 4-generation recommendation and sibling-download note")
        labels = [(3, "2 ancestor gens (to grandparents)"), (4, "3 ancestor gens (to great-grandparents)"),
                  (5, "4 ancestor gens (to 2nd great-grandparents)"), (6, "5 ancestor gens (to 3rd great-grandparents)"),
                  (7, "6 ancestor gens (to 4th great-grandparents)"), (8, "7 ancestor gens (to 5th great-grandparents)")]
        def select_block(sel_id):
            m = re.search(r'<select id="%s".*?</select>' % sel_id, home, re.S)
            return m.group(0) if m else ""
        ok_sel = True
        for sel_id in ("start-generations", "gedcom-generations"):
            block = select_block(sel_id)
            for value, label in labels:
                sel = " selected" if value == 6 else ""
                ok_sel = ok_sel and f'<option value="{value}"{sel}>{label}</option>' in block
            ok_sel = ok_sel and block.count("selected") == 1
        check(ok_sel, "both generation selectors list 2-7 'ancestor gens (to …)' labels; DEFAULT = 5 ancestor gens (to 3rd great-grandparents) = 6 levels")
        check('id="opt-birthplace"' in home and "Show my birthplace" in home, "'Show my birthplace' toggle is in the page")
        check('id="year-slider"' in home and home.count('type="range"') == 1 and 'id="year-start"' not in home
              and 'id="year-end"' not in home and 'range-dual' not in home and ">Reset</button>" in home
              and 'id="btn-play"' in home and 'id="speed-select"' in home and 'id="current-year"' in home,
              "timeline is ONE single range slider (+ Play, Reset, Speed, year readout); no dual handles")
        check(not any(s in home for s in ("lines-section", "line-pill", "lines-toggle", "Filter lines",
                                          "line-chips", "quick-pick", "Rolland", "Eula")),
              "no Filter lines / Lines button / quick picks anywhere in the page")
        node = shutil.which("node")
        if node:
            r_js = subprocess.run([node, "--check", str(PROJECT_ROOT / "web" / "app.js"), str(PROJECT_ROOT / "web" / "tiles.js")],
                                  capture_output=True, text=True)
            check(r_js.returncode == 0, f"node --check web/app.js web/tiles.js {r_js.stderr.strip()[:200]}")
        app_js = (PROJECT_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        check(all(s in app_js for s in ("state.cutoff", "function markerVisible", "function curvePoints", "year-slider",
                                        "function nudgeYear", "function ancestorGensLabel")),
              "app.js filters pins/arcs by the single timeline year and words depth as ancestor gens")
        check(all(s in app_js for s in ("status.partialVersion", "keepView", "still locating places", "meta.partial")),
              "app.js shows the partial map while places are located (no re-fit jump, Place Health held back)")
        check(not any(s in app_js for s in ("lineSide", "personVisible", "setLineSelection", "year-start", "year-end", "range-dual",
                                            "playMode", "quick-pick", "lines-section")),
              "app.js has no line-filter, dual-slider or quick-pick code left")
        if node:
            snippet = ("const src = require('fs').readFileSync(process.argv[1], 'utf8');"
                       "const m = src.match(/function ordinal[\\s\\S]*?function yearBounds/)[0].replace('function yearBounds','');"
                       "eval(m + ';console.log(JSON.stringify([3,4,5,6,7,8].map(ancestorGensLabel)))');")
            r_lab = subprocess.run([node, "-e", snippet, str(PROJECT_ROOT / "web" / "app.js")], capture_output=True, text=True)
            try:
                got_labels = json.loads(r_lab.stdout)
            except ValueError:
                got_labels = r_lab.stdout + r_lab.stderr
            check(got_labels == [l for _, l in labels],
                  f"summary-pill wording matches the dropdown exactly (6 levels -> {got_labels[3] if isinstance(got_labels, list) else got_labels})")
        sys.path.insert(0, str(SCRIPT_DIR))
        from build_ancestry_map import render_standalone
        saved = render_standalone({"people": [], "markers": [], "edges": [], "meta": {}})
        check('id="year-slider"' in saved and saved.count('type="range"') == 1 and "lineSide" not in saved
              and "line-pill" not in saved and "year-start" not in saved and "ancestorGensLabel" in saved
              and 'src="app.js"' not in saved and 'src="tiles.js"' not in saved,
              "standalone HTML export carries the single slider, no line filter, and the new depth wording")
        build_src = (PROJECT_ROOT / "scripts" / "build_ancestry_map.py").read_text(encoding="utf-8")
        check("DEFAULT_MAP_GENERATIONS = 6" in (PROJECT_ROOT / "scripts" / "serve_map.py").read_text(encoding="utf-8")
              and "default=6" in build_src, "server + CLI default depth = 6 levels = Gen 0..5 (3rd great-grandparents)")

        import io, zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("__MACOSX/._junk", b"x")
            zf.writestr("Ancestry Tree/My Family.ged", SAMPLE_GED.read_bytes())
        ivy = Client(base_a, "ivy")
        s, _, r = ivy.req("POST", "/api/upload-gedcom?generations=4", raw=buf.getvalue(),
                          headers={"Content-Type": "application/zip", "X-Filename": "Ancestry%20Export.zip"})
        fi = ivy.wait()
        _, _, mi = ivy.get("/api/map-data")
        check(s == 202 and r.get("ok") and fi["state"] == "done" and mi["meta"].get("dataSource") == "gedcom"
              and len(mi.get("markers", [])) > 0,
              f"Ancestry .zip export accepted and unpacked ({s}, {fi.get('message')})")
        br = mi.get("branches") or []
        check({b["id"] for b in br} <= {"FF", "FM", "MF", "MM", "paternal", "maternal"} and len(br) >= 2
              and all(set(b) >= {"id", "label", "side", "surname", "color", "count"} for b in br),
              f"uploaded map carries a branches summary ({[(b['id'], b['count']) for b in br]})")
        people_i = [p for p in mi.get("people", []) if not p.get("isRootAnchor")]
        check(people_i and all(p.get("side") in ("paternal", "maternal", "both") and p.get("branchIds") for p in people_i),
              "every ancestor is tagged with side + branchIds")
        check(all(m.get("side") and m.get("branchIds") for m in mi.get("markers", [])),
              "markers carry side/branchIds for the Filter lines UI")
        s, _, r = ivy.req("POST", "/api/upload-gedcom", raw=b"PK\x03\x04 not really a zip",
                          headers={"Content-Type": "application/zip", "X-Filename": "broken.zip"})
        check(s == 400, f"corrupt .zip -> friendly 400 ({s})")
        ivy.post("/api/session/clear", {})

        # Native RootsMagic .rmtree upload (synthetic SQLite fixture - fictional people only).
        import rmtree_fixture
        rm_tmp = Path(tempfile.mkdtemp(prefix="lc-rmtree-hosted-"))
        rm_bytes = rmtree_fixture.make_rmtree(rm_tmp / "Testroot Family.rmtree").read_bytes()
        jude = Client(base_a, "jude")
        def upload_leftovers() -> set[Path]:
            tmpd = Path(tempfile.gettempdir())
            return (set(tmpd.glob("lc-upload-*")) | set(tmpd.glob("lc-upload-*/*")) | set(tmpd.glob("ancestry-visitor-*/upload*"))
                    | set(tmpd.glob("ancestry-gedcom-*")) | set(tmpd.glob("lc-rmtree-*.rmtree")))
        before_dirs = upload_leftovers()
        s, _, r = jude.req("POST", "/api/upload-gedcom?generations=4", raw=rm_bytes,
                           headers={"Content-Type": "application/octet-stream", "X-Filename": "Testroot%20Family.rmtree"})
        fj = jude.wait()
        _, _, mj = jude.get("/api/map-data")
        cands = {c["id"]: c for c in r.get("candidates") or []}
        check(s == 202 and r.get("ok") and r.get("rootId") == "@I1@" and r.get("filename") == "Testroot Family.rmtree"
              and len(cands) == 9 and cands["@I2@"]["living"] is True,
              f".rmtree upload accepted: 9 candidates, root = RootsMagic person #1 ({s}, {r.get('error')})")
        check(fj["state"] == "done" and mj["meta"].get("dataSource") == "gedcom" and len(anchors_in(mj)) == 1
              and deceased_ids(mj) == {"@I3@", "@I4@", "@I5@", "@I6@", "@I7@"} and mj["meta"].get("livingExcludedCount") == 0
              and mj["meta"].get("livingShownPrivately") == 2
              and any(p["id"] == "@I2@" and p.get("is_living") and p.get("relationship") == "Father" for p in mj["people"]),
              f".rmtree map (private session): 5 deceased ancestors + 'You' star + living father shown privately ({fj.get('message')})")
        s_dl, _, mj_dl = jude.get("/api/map-standalone")
        check(s_dl == 200 and "Rowan" not in mj_dl and "Livingdad" not in mj_dl and "Orem" not in mj_dl
              and any(m.get("anchor") and m["place"].startswith("Provo") for m in mj.get("markers", [])),
              ".rmtree download (shareable HTML): living names and places left out again; birthplace star kept")
        check({b["id"] for b in mj.get("branches") or []} == {"FF", "FM", "MF", "MM"}
              and any("KWZW-DDD" in (i.get("editUrl") or "") for i in (mj.get("placeHealth") or {}).get("issues", []))
              and any(m.get("place", "").startswith("Bergen") for m in mj.get("markers", [])),
              ".rmtree map: family lines, Fix-on-FamilySearch links, RootsMagic coordinates used")
        rm_dead = [p for p in mj["people"] if not p.get("is_living") and p.get("generation")]
        check(rm_dead and any(p.get("death_place") for p in rm_dead)
              and all(("death_place" in p and "death_date" in p and "death_year" in p) for p in rm_dead)
              and not any(m.get("kind") == "death" for m in mj.get("markers", [])),
              f".rmtree map: death_place/death_date/death_year emitted for deceased ancestors, pins stay birthplaces only ({sum(1 for p in rm_dead if p.get('death_place'))}/{len(rm_dead)} with a death place)")
        # An older map (e.g. the DEFAULT_SAMPLE override) that only has people[].death.place is backfilled.
        old_map = {"people": [{"id": "A", "name": "Anna", "generation": 1, "birth": {"place": "Oslo", "year": 1900},
                               "death": {"date": "5 MAY 1960", "year": 1960, "place": "Bergen, Norway"}}],
                   "markers": [{"personId": "A", "place": "Oslo", "year": 1900, "lat": 59.9, "lon": 10.7, "generation": 1}], "edges": [], "meta": {"mapSchema": 2}}
        up = geocode_places.enrich_map_fields(old_map)
        check(up["people"][0]["death_place"] == "Bergen, Norway" and up["people"][0]["death_year"] == 1960
              and up["people"][0]["death_date"] == "5 MAY 1960" and up["markers"][0]["place"] == "Oslo",
              "older-schema map backfilled: death_place/date/year come from people[].death; the marker stays the birthplace")
        import build_ancestry_map as _bam_ro
        ro_payload = _bam_ro.read_only_payload(up)
        check("Bergen, Norway" in json.dumps(ro_payload), "read-only payload keeps death_place for deceased ancestors")
        new_files = upload_leftovers() - before_dirs
        check(not new_files, f"successful .rmtree upload: the temp file is deleted right after reading ({sorted(map(str, new_files))})")
        s, _, gj = jude.get("/api/gedcom")
        check(s == 200 and "path" not in gj and "source" not in gj and gj.get("format") == "rmtree",
              "GET /api/gedcom: format rmtree, in-memory records never sent back")
        s, _, r = jude.post("/api/gedcom/root", {"rootId": "@I3@", "generations": 2})
        fj = jude.wait()
        _, _, mj2 = jude.get("/api/map-data")
        check(s == 202 and fj["state"] == "done" and mj2["meta"]["rootIds"] == ["@I3@"]
              and ids_in(mj2) == {"@I3@", "@I6@", "@I7@"} and not anchors_in(mj2),
              f"re-root a .rmtree upload via /api/gedcom/root ({mj2['meta'].get('rootNames')})")
        s, _, r = jude.post("/api/gedcom/root", {"rootId": "@I1@", "generations": 4, "includeRootBirthplace": False})
        jude.wait()
        _, _, mj3 = jude.get("/api/map-data")
        check(s == 202 and not anchors_in(mj3) and mj3["meta"].get("livingExcludedCount") == 1
              and "@I1@" not in ids_in(mj3) and "@I2@" in ids_in(mj3),
              ".rmtree + includeRootBirthplace=false: starting person fully hidden (living father still shown privately)")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("Testroot Family.rmtree", rm_bytes)
        s, _, r = jude.req("POST", "/api/upload-gedcom?generations=3", raw=buf.getvalue(),
                           headers={"Content-Type": "application/zip", "X-Filename": "rootsmagic.zip"})
        fj = jude.wait()
        check(s == 202 and r.get("filename") == "Testroot Family.rmtree" and fj["state"] == "done",
              f"a .zip holding a .rmtree is unpacked and mapped ({s}, {r.get('error')})")
        s, _, r = jude.req("POST", "/api/upload-gedcom", raw=b"SQLite format 3\x00" + b"\x00\xff" * 2000,
                           headers={"Content-Type": "application/octet-stream", "X-Filename": "broken.rmtree"})
        check(s == 400 and "damaged" in (r.get("error") or ""), f"corrupt .rmtree -> friendly 400 ({r.get('error')})")
        other_db = rm_tmp / "notes.sqlite"
        import sqlite3 as _sq
        oc = _sq.connect(str(other_db))
        oc.execute("CREATE TABLE notes (id INTEGER)")
        oc.commit()
        oc.close()
        s, _, r = jude.req("POST", "/api/upload-gedcom", raw=other_db.read_bytes(),
                           headers={"Content-Type": "application/octet-stream", "X-Filename": "notes.rmtree"})
        check(s == 400 and "RootsMagic" in (r.get("error") or ""), f"non-RootsMagic SQLite -> friendly 400 ({r.get('error')})")
        s, _, r = jude.req("POST", "/api/upload-gedcom", raw=b"just some text, not a tree",
                           headers={"Content-Type": "application/octet-stream", "X-Filename": "fake.rmtree"})
        check(s == 400 and "RootsMagic" in (r.get("error") or ""), "text renamed to .rmtree -> friendly 400")
        time.sleep(0.3)
        left = upload_leftovers() - before_dirs
        check(not left, f"failed uploads (corrupt / non-RootsMagic / fake .rmtree) leave no temp files ({sorted(map(str, left))})")
        _, _, mj4 = jude.get("/api/map-data")
        check(mj4["meta"].get("sourceName") == "Testroot Family.rmtree", "a rejected upload keeps the previous map")
        s, _, r = jude.post("/api/session/clear", {})
        check(s == 200 and not (upload_leftovers() - before_dirs), "Clear my data: still no upload files anywhere")
        shutil.rmtree(rm_tmp, ignore_errors=True)

        fam = "\n".join([
            "0 HEAD", "1 CHAR UTF-8",
            "0 @I1@ INDI", "1 NAME Rosa /Livingroot/", "1 SEX F", "1 _FSFTID KWZX-AAA", "1 BIRT", "2 DATE 1990",
            "2 PLAC Provo, Utah, Utah, United States",
            "0 @I2@ INDI", "1 NAME Paul /Livingdad/", "1 SEX M", "1 BIRT", "2 DATE 1958", "2 PLAC Orem, Utah, Utah, United States",
            "0 @I3@ INDI", "1 NAME Martha /Deceasedmom/", "1 SEX F", "1 BIRT", "2 DATE 1960", "2 PLAC Ogden, UT", "1 DEAT Y",
            "0 @I4@ INDI", "1 NAME George /Grandpa/", "1 SEX M", "1 _FSFTID KWZW-BBB", "1 BIRT", "2 DATE 1880",
            "2 PLAC Salt Lake City, UT", "1 DEAT", "2 DATE 1950", "2 PLAC Salt Lake City, Salt Lake, Utah, United States",
            "0 @I5@ INDI", "1 NAME Hilda /Grandma/", "1 SEX F", "1 BIRT", "2 PLAC Atlantis Nowhereville", "1 DEAT", "2 DATE 1970",
            "0 @I6@ INDI", "1 NAME Ernest /Estimatedliving/", "1 SEX M",
            "0 @I7@ INDI", "1 NAME Living", "1 SEX F",
            "0 @F1@ FAM", "1 HUSB @I2@", "1 WIFE @I3@", "1 CHIL @I1@",
            "0 @F2@ FAM", "1 HUSB @I4@", "1 WIFE @I5@", "1 CHIL @I2@",
            "0 @F3@ FAM", "1 HUSB @I6@", "1 WIFE @I7@", "1 CHIL @I3@",
            "0 TRLR", ""])
        s, _, r = gina.req("POST", "/api/upload-gedcom?generations=3&rootId=@I1@", raw=fam.encode(),
                           headers={"Content-Type": "application/octet-stream", "X-Filename": "living.ged"})
        cands = {c["id"]: c for c in r.get("candidates") or []}
        check(s == 202 and cands.get("@I1@", {}).get("living") is True and cands.get("@I4@", {}).get("living") is False,
              "living starting person can still be picked (candidates carry a living flag)")
        fg = gina.wait()
        _, _, mg = gina.get("/api/map-data")
        meta = mg.get("meta", {})
        mapped = ids_in(mg)
        living = {"@I2@", "@I6@", "@I7@"}  # living direct ancestors (shown ONLY in this private session)
        check(fg["state"] == "done" and "4 living direct ancestors shown privately" in fg.get("message", ""),
              f"build message says living direct ancestors are shown privately: {fg.get('message')}")
        check(mapped == {"@I1@", "@I2@", "@I3@", "@I4@", "@I5@", "@I6@", "@I7@"} and deceased_ids(mg) == {"@I3@", "@I4@", "@I5@"}
              and meta.get("livingExcludedCount") == 0 and meta.get("livingShownPrivately") == 4 and meta.get("privateSession") is True,
              f"private upload keeps living direct ancestors (gens 0..3) so the tree connects: {sorted(mapped)}")
        rels = {p["id"]: p.get("relationship") for p in mg["people"]}
        check(rels.get("@I1@") == "You" and rels.get("@I2@") == "Father" and rels.get("@I3@") == "Mother"
              and rels.get("@I4@") == "Paternal grandfather" and rels.get("@I7@") == "Maternal grandmother"
              and all(p.get("is_living") is (p["id"] in living | {"@I1@"}) for p in mg["people"]),
              f"relationship + is_living on every person ({rels})")
        by = {p["id"]: p for p in mg["people"]}
        check(by["@I2@"]["father_id"] == "@I4@" and by["@I2@"]["mother_id"] == "@I5@" and by["@I1@"]["father_id"] == "@I2@"
              and by["@I4@"]["death_year"] == 1950 and by["@I4@"]["death_place"].startswith("Salt Lake City")
              and by["@I4@"]["birth_year"] == 1880 and by["@I4@"]["birth_place"] == "Salt Lake City, UT"
              and "death_date" in by["@I3@"] and by["@I3@"]["death_date"] is None,
              "father_id/mother_id + flat birth_*/death_* fields (missing ones are null)")
        st = gina.get("/api/status")[2]
        miss = {e["id"] for e in st.get("missing_living_ancestors") or []}
        edit = {e["id"]: e for e in st.get("editable_living_ancestors") or []}
        check(st.get("privateSession") is True and set(edit) == {"@I1@", "@I2@", "@I6@", "@I7@"}
              and {"@I2@", "@I6@", "@I7@"} <= miss and "@I1@" not in miss
              and all(set(e) >= {"id", "name", "relationship", "generation", "birth_place", "birth_year", "has_coords"} for e in edit.values())
              and edit["@I2@"]["birth_place"].startswith("Orem") and edit["@I2@"]["birth_year"] == 1958,
              f"status lists editable + missing-birthplace living direct ancestors ({sorted(miss)})")
        check(not any(i["personId"] in living | {"@I1@"} for i in (mg.get("placeHealth") or {}).get("issues", [])),
              "Place Health never lists living people")
        s, _, r = gina.post("/api/session/living-ancestors", {"ancestors": [
            {"id": "@I2@", "birth_place": "Bergen, Norway", "birth_year": 1958},
            {"id": "@I6@", "birth_place": "Salt Lake City, Salt Lake, Utah, United States", "birth_year": "1932"}]})
        _, _, mg_ed = gina.get("/api/map-data")
        pairs_ed = {(e["childId"], e["parentId"]): e for e in mg_ed.get("edges", [])}
        miss2 = {e["id"] for e in r.get("missing_living_ancestors") or []}
        check(s == 200 and r.get("changed") == 2 and r["geocoded"].get("Bergen, Norway") is True
              and any(m["personId"] == "@I2@" and m["place"] == "Bergen, Norway" and m["year"] == 1958 for m in mg_ed["markers"])
              and miss2 == {"@I7@"},
              f"POST /api/session/living-ancestors geocodes the typed birthplaces and updates the private map ({s}, {r.get('error') or r.get('message')})")
        check(("@I1@", "@I2@") in pairs_ed and pairs_ed[("@I1@", "@I2@")]["parent_role"] == "father"
              and pairs_ed[("@I1@", "@I2@")]["line"] == "paternal"
              and ("@I1@", "@I6@") in pairs_ed and pairs_ed[("@I1@", "@I6@")].get("bridged")
              and pairs_ed[("@I1@", "@I6@")]["line"] == "maternal",
              "You -> Father arc is drawn (paternal), and You -> maternal grandfather bridges the mother with no located birthplace")
        s, _, r = gina.post("/api/session/living-ancestors", {"ancestors": [{"id": "@I4@", "birth_place": "Bergen, Norway"}]})
        s2, _, r2 = gina.post("/api/session/living-ancestors", {"ancestors": [{"id": "@I7@", "birth_place": "Bergen, Norway", "birth_year": 1700}]})
        s3, _, r3 = Client(base_a, "nobody").post("/api/session/living-ancestors", {"ancestors": [{"id": "@I2@", "birth_place": "Oslo"}]})
        check(s == 400 and s2 == 400 and s3 == 404,
              "living-ancestor edits: deceased/unknown ids 400, impossible years 400, the public example map 404")
        s, _, html_ed = gina.get("/api/map-standalone")
        check(s == 200 and "Livingdad" not in html_ed and "Estimatedliving" not in html_ed and "Livingroot" not in html_ed
              and "1932" not in html_ed, "the downloadable HTML still leaves out living relatives after edits")
        # ---- living-duplicate stubs: living + no vitals + FamilySearch ID -> callout, mark deceased, replacement ID
        print("\n[8d] suspected living-duplicate ancestors", flush=True)
        dup_ged = "\n".join([
            "0 HEAD", "1 CHAR UTF-8",
            "0 @I1@ INDI", "1 NAME Rosa /Dupeone/", "1 SEX F", "1 BIRT", "2 DATE 1990", "2 PLAC Provo, Utah, Utah, United States",
            "0 @I2@ INDI", "1 NAME Paul /Dupeone/", "1 SEX M", "1 BIRT", "2 DATE 1958", "2 PLAC Salt Lake City, Salt Lake, Utah, United States",
            "0 @I3@ INDI", "1 NAME Martha /Dupemom/", "1 SEX F", "1 BIRT", "2 DATE 1960", "2 PLAC Ogden, UT", "1 DEAT Y",
            "0 @I4@ INDI", "1 NAME Gramp /Stubdad/", "1 SEX M", "1 _FSFTID XXXX-111",
            "0 @I5@ INDI", "1 NAME Gran /Stubmom/", "1 SEX F",
            "0 @F1@ FAM", "1 HUSB @I2@", "1 WIFE @I3@", "1 CHIL @I1@",
            "0 @F2@ FAM", "1 HUSB @I4@", "1 WIFE @I5@", "1 CHIL @I2@",
            "0 TRLR", ""])
        dupli = Client(base_a, "dupli")
        s, _, r = dupli.req("POST", "/api/upload-gedcom?generations=4&rootId=@I1@", raw=dup_ged.encode(),
                            headers={"Content-Type": "application/octet-stream", "X-Filename": "dupes.ged"})
        fd = dupli.wait()
        st = dupli.get("/api/status")[2]
        ed = {e["id"]: e for e in st.get("editable_living_ancestors") or []}
        miss_d = {e["id"] for e in st.get("missing_living_ancestors") or []}
        check(s == 202 and fd["state"] == "done" and ed["@I4@"]["suspected_living_duplicate"] is True
              and ed["@I4@"]["fs_id"] == "XXXX-111"
              and ed["@I4@"]["fs_url"] == "https://www.familysearch.org/tree/person/details/XXXX-111"
              and ed["@I5@"]["suspected_living_duplicate"] is True and ed["@I5@"]["fs_id"] is None and ed["@I5@"]["fs_url"] is None
              and not ed["@I2@"]["suspected_living_duplicate"] and not ed["@I1@"]["suspected_living_duplicate"]
              and {"@I4@", "@I5@"} <= miss_d,
              f"GEDCOM: living + no vitals + _FSFTID (or a grandparent with no vitals) is a suspected duplicate ({s}, {sorted(ed)})")
        for bad_payload in ({"id": "@I4@", "death_place": "Bergen, Norway"},                    # death info without is_deceased
                            {"id": "@I4@", "is_deceased": True, "replacement_fs_id": "not an id"},
                            {"id": "@I2@", "is_deceased": True, "death_date": "1900"},         # dies before birth (1958)
                            {"id": "@I4@", "is_deceased": True, "death_date": "someday"}):
            sb, _, rb = dupli.post("/api/session/living-ancestors", {"ancestors": [bad_payload]})
            check(sb == 400, f"invalid duplicate-edit payload rejected: {sorted(bad_payload)} ({sb}, {rb.get('error')})")
        s, _, r = dupli.post("/api/session/living-ancestors", {"ancestors": [
            {"id": "@I4@", "birth_place": "Bergen, Norway", "birth_date": "3 Mar 1929",
             "is_deceased": True, "death_date": "16 Dec 2023", "death_place": "Salt Lake City, Salt Lake, Utah, United States", "replacement_fs_id": "zzzz-543"}]})
        _, _, md = dupli.get("/api/map-data")
        pd = {p["id"]: p for p in md["people"]}
        pairs_d = {(e["childId"], e["parentId"]) for e in md.get("edges", [])}
        ed2 = {e["id"]: e for e in r.get("editable_living_ancestors") or []}
        check(s == 200 and r.get("changed") == 1 and r["geocoded"].get("Bergen, Norway") is True and len(r["geocoded"]) == 2
              and r["fs_lookup"]["@I4@"]["attempted"] is False and "sign-in" in r["fs_lookup"]["@I4@"]["note"]
              and pd["@I4@"]["is_living"] is False and pd["@I4@"].get("fsftid") == "ZZZZ-543"
              and pd["@I4@"]["death_year"] == 2023 and pd["@I4@"]["death_place"].startswith("Salt Lake City")
              and pd["@I4@"]["birth_year"] == 1929 and pd["@I4@"]["birth_place"] == "Bergen, Norway"
              and any(m["personId"] == "@I4@" and m["year"] == 1929 for m in md["markers"])
              and ("@I2@", "@I4@") in pairs_d and ("@I1@", "@I2@") in pairs_d
              and ed2["@I4@"]["is_deceased"] is True and ed2["@I4@"]["fs_id"] == "ZZZZ-543"
              and ed2["@I4@"]["suspected_living_duplicate"] is False
              and "@I4@" not in {e["id"] for e in r.get("missing_living_ancestors") or []}
              and "@I5@" in {e["id"] for e in r.get("missing_living_ancestors") or []},
              f"marking the stub deceased + replacement FamilySearch ID promotes them: death/birth/arcs/fs_id updated ({s}, {sorted(pairs_d)}, {ed2.get('@I4@')}, {pd['@I4@'].get('is_living')})")
        sb, _, rb = dupli.post("/api/session/living-ancestors", {"ancestors": [{"id": "@I1@", "is_deceased": False, "replacement_fs_id": "ZZZZ-5470"}]})
        check(sb == 200 and rb["fs_lookup"]["@I1@"]["attempted"] is False, "a 4-char FamilySearch ID suffix is accepted; no sign-in -> honest 'not looked up' note")
        s, _, other = Client(base_a, "dupli-stranger").post("/api/session/living-ancestors", {"ancestors": [{"id": "@I4@", "is_deceased": True}]})
        check(s == 404, "another visitor's session can't edit this private map (404)")
        sj, _, _ = dupli.post("/api/session/clear", {})
        # .rmtree: Living=1 + no events + FamilySearchTable row = the same stub
        import sqlite3 as _sq2
        stub_tmp = Path(tempfile.mkdtemp(prefix="stubtree-"))
        stub_path = rmtree_fixture.make_deep_rmtree(stub_tmp / "stub.rmtree", generations=4)
        sc = _sq2.connect(str(stub_path))
        sc.execute("DELETE FROM EventTable WHERE OwnerID = 4")
        sc.execute("INSERT INTO FamilySearchTable VALUES (99,0,4,'XXXX-222',0,0)")
        sc.commit()
        sc.close()
        import parse_rmtree as _prm
        stree = _prm.parse_rmtree(stub_path, root_id="@I1@", max_generations=3, keep_living_generations=3)
        rep = {e["id"]: e for e in geocode_places.living_ancestor_report(stree["people"])["editable"]}
        check(rep["@I4@"]["suspected_living_duplicate"] is True and rep["@I4@"]["fs_id"] == "XXXX-222"
              and rep["@I4@"]["fs_url"].endswith("/XXXX-222") and not rep["@I2@"]["suspected_living_duplicate"]
              and not rep["@I1@"]["suspected_living_duplicate"],
              ".rmtree: Living=1 + no events + FamilySearch ID is flagged; living parent with dates is not")
        shutil.rmtree(stub_tmp, ignore_errors=True)
        app_js_d = (PROJECT_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        check(all(x in app_js_d for x in ("suspected_living_duplicate", "is_deceased", "replacement_fs_id", "death_place",
                                          "living-duplicate record", "Open their FamilySearch record")),
              "UI: duplicate callout with FamilySearch link, deceased toggle, death fields and replacement ID")
        check("@I4@" in mapped and all(m["kind"] == "birth" for m in mg.get("markers", []))
              and not any(m["personId"] == "@I4@" for m in mg.get("markers", [])),
              "deceased grandparent of the living root is in the map's people; only birthplaces are ever plotted (his burial place is not a pin)")
        ph = mg.get("placeHealth") or {}
        issues = ph.get("issues") or []
        g_issues = [i for i in issues if i["personId"] == "@I4@"]
        m_issues = [i for i in issues if i["personId"] == "@I3@"]
        h_issues = [i for i in issues if i["personId"] == "@I5@"]
        check(set(ph.get("counts", {})) == {"total", "missing", "unstandardized", "ambiguous"}
              and ph["counts"]["total"] == len(issues) > 0, f"placeHealth counts {ph.get('counts')}")
        check(g_issues and all(i["editUrl"] == "https://www.familysearch.org/tree/person/details/KWZW-BBB"
                               and i["fsId"] == "KWZW-BBB" for i in g_issues),
              "GEDCOM _FSFTID -> 'Fix on FamilySearch' deep link")
        check(any(i["category"] == "missing" and i["eventType"] == "death" for i in m_issues)
              and any(i["rawPlace"] == "Ogden, UT" and i["category"] in ("unstandardized", "ambiguous") for i in m_issues)
              and all(i["editUrl"] is None and "genealogy software" in i["fixHint"] for i in m_issues),
              "no FamilySearch ID -> missing/unstandardized issues with a 'fix in your software' hint")
        check(any(i["category"] == "ambiguous" and i["rawPlace"] == "Atlantis Nowhereville" for i in h_issues),
              "unlocatable place -> ambiguous/unlocated")
        s, _, html_dl = gina.get("/api/map-standalone")
        check(s == 200 and "Livingroot" not in html_dl and "Livingdad" not in html_dl and "Estimatedliving" not in html_dl
              and "Orem" not in html_dl and "Provo, Utah" in html_dl and "isRootAnchor" in html_dl
              and "Grandpa" in html_dl and "placeHealth" in html_dl,
              "standalone HTML (anchor on) shows only 'You (birthplace)', no living names or relatives' places")
        s, _, r = gina.req("POST", "/api/upload-gedcom?generations=3&rootId=@I1@&rootBirthplace=0", raw=fam.encode(),
                           headers={"Content-Type": "application/octet-stream", "X-Filename": "living.ged"})
        fg = gina.wait()
        _, _, mg_off = gina.get("/api/map-data")
        check(s == 202 and r.get("rootBirthplace") is False and "1 living person excluded for privacy" in fg.get("message", "")
              and ids_in(mg_off) == {"@I2@", "@I3@", "@I4@", "@I5@", "@I6@", "@I7@"} and mg_off["meta"].get("rootNames") == ["a living person (private)"],
              f"rootBirthplace=0 upload: starting person fully hidden ({fg.get('message')})")
        s, _, html_off = gina.get("/api/map-standalone")
        check(s == 200 and "Provo, Utah" not in html_off and "Livingroot" not in html_off and not anchors_in(mg_off)
              and "Grandpa" in html_off, "standalone HTML (anchor off) leaves out the living starting person's birthplace")
        s, _, r = gina.post("/api/session/clear", {})
        _, _, mg2 = gina.get("/api/map-data")
        s2, _, _ = gina.get("/api/gedcom")
        check(s == 200 and r.get("cleared") and mg2.get("isExampleData") is True and s2 == 404,
              "Clear my data deletes the upload + map without a FamilySearch sign-in")
        _, _, sample = Client(base_a, "henry").get("/api/map-data")
        check("placeHealth" in sample and sample["meta"].get("livingExcludedCount") == 2,
              "sample map also excludes its living people and has a Place Health block")

        # ------------------------------------------------------------------
        print("\n[8b] default 6-generation display, instant rebuild, auto-collapsed panel", flush=True)
        D, base_d, _ = start_server(
            {"HOSTED_MODE": "true", "FAMILYSEARCH_CLIENT_ID": CLIENT_ID, "FAMILYSEARCH_ENV": "beta"},
            root / "D", "D", mock_base)
        procs.append(D)
        deep_tmp = Path(tempfile.mkdtemp(prefix="lc-rmtree-deep-"))
        deep_bytes = rmtree_fixture.make_deep_rmtree(deep_tmp / "Deep Family.rmtree").read_bytes()
        shutil.rmtree(deep_tmp, ignore_errors=True)
        dee = Client(base_d, "dee")
        s, _, r = dee.req("POST", "/api/upload-gedcom", raw=deep_bytes,
                          headers={"Content-Type": "application/octet-stream", "X-Filename": "Deep%20Family.rmtree"})
        fj = dee.wait()
        _, _, mj = dee.get("/api/map-data")
        _, _, gj = dee.get("/api/gedcom")
        ancestors = mj["meta"].get("personCount")
        check(s == 202 and gj.get("generations") == 6 and fj["state"] == "done",
              f"upload with no generations param defaults to a 6-generation display ({gj.get('generations')})")
        n_living = mj["meta"].get("livingExcludedCount", 0) + mj["meta"].get("livingShownPrivately", 0) - 1
        check(len(deceased_ids(mj)) == 58 and n_living == 4 and not mj["meta"].get("truncatedToMaxPeople"),
              f"6 generations of the deep fixture plot 58 deceased ancestors; 4 living relatives (the starting person aside) ({ancestors}, {n_living})")
        s, _, r = dee.post("/api/gedcom/root", {"rootId": gj["rootId"], "generations": 4})
        dee.wait()
        _, _, m4 = dee.get("/api/map-data")
        check(s == 202 and len(deceased_ids(m4)) == 10,
              f"re-rooting at 4 generations plots just the 10 deceased ancestors ({len(deceased_ids(m4))})")
        s, _, r = dee.post("/api/gedcom/root", {"rootId": gj["rootId"]})
        dee.wait()
        _, _, mdef = dee.get("/api/map-data")
        _, _, gdef = dee.get("/api/gedcom")
        check(s == 202 and gdef.get("generations") == 4 and len(deceased_ids(mdef)) == 10,
              "re-root without a generations value keeps the visitor's last choice")
        s, _, r = dee.post("/api/gedcom/root", {"rootId": gj["rootId"], "generations": 6})
        dee.wait()
        _, _, mdef = dee.get("/api/map-data")
        check(s == 202 and len(deceased_ids(mdef)) == 58, "6 generations restores the full 58 deceased ancestors")
        s, _, r = dee.post("/api/gedcom/root", {"rootId": gj["rootId"], "generations": 8})
        dee.wait()
        _, _, m8 = dee.get("/api/map-data")
        check(s == 202 and m8["meta"].get("truncatedToMaxPeople") == 120 and len(deceased_ids(m8)) == 58,
              f"8 generations hits the 120-person cap and keeps whole generations ({len(deceased_ids(m8))})")
        # compression + revalidation of the app shell and map JSON
        import gzip
        def raw_get(path, headers=None):
            rq = urllib.request.Request(base_d + path, headers=headers or {})
            try:
                with urllib.request.urlopen(rq, timeout=20) as resp:
                    return resp.status, dict(resp.headers), resp.read()
            except urllib.error.HTTPError as exc:
                return exc.code, dict(exc.headers), exc.read()
        web_dir = PROJECT_ROOT / "web"
        s, hd, body = raw_get("/app.js", {"Accept-Encoding": "gzip"})
        expected_app = serve_map.brand.apply_brand((web_dir / "app.js").read_text(encoding="utf-8")).encode("utf-8")
        check(s == 200 and hd.get("Content-Encoding") == "gzip" and gzip.decompress(body) == expected_app
              and len(body) < (web_dir / "app.js").stat().st_size * 0.5, f"app.js is gzipped ({len(body)} bytes)")
        etag = hd.get("ETag")
        s2, hd2, body2 = raw_get("/app.js", {"Accept-Encoding": "gzip", "If-None-Match": etag or ""})
        check(etag and s2 == 304 and not body2 and hd2.get("Cache-Control") == "no-cache",
              "static assets revalidate with ETag -> 304 (no-cache so deploys are never stale)")
        s, hd, body = raw_get("/", {})
        expected_index = (web_dir / "index.html").read_bytes().replace(
            b"<!-- @lc-tracking -->", serve_map.lc_events.tracking_head_html().encode(), 1).replace(
            b"<!-- @brand-js -->", serve_map.brand.brand_js().encode(), 1)
        expected_index = serve_map.brand.apply_brand(expected_index.decode()).encode()
        check(s == 200 and "Content-Encoding" not in hd and body == expected_index,
              "no Accept-Encoding -> identity body = web/index.html (+ the inactive tracking config)")
        s, hd, body = raw_get("/api/map-data", {"Accept-Encoding": "gzip", "Cookie": f"ancestry_session={dee.cookie}"})
        parsed_map = json.loads(gzip.decompress(body)) if hd.get("Content-Encoding") == "gzip" else {}
        check(s == 200 and parsed_map.get("markers") and hd.get("Cache-Control") == "no-store"
              and len(body) < 0.4 * len(json.dumps(parsed_map)), f"map JSON is gzipped but never cached ({len(body)} bytes)")
        s, _, r = dee.post("/api/session/clear", {})
        check(s == 200 and r.get("cleared"), "deep-fixture session cleared")
        js = Path(__file__).resolve().parent.parent.joinpath("web", "app.js").read_text(encoding="utf-8")
        check(all(k in js for k in ("function scheduleRemap", "function selectionChanged", "function setPanelCollapsed",
                                    "function renderMapSummary", "function showToast"))
              and 'addEventListener("change"' in js and "gedcom-generations" in js,
              "app.js rebuilds the map on a generations/person change and collapses the panel")
        check("selectedRoot() ||" not in js and 'value || gedcom.rootId' in js
              and "matches.unshift(matches.splice(rootAt, 1)[0])" in js,
              "starting person stays selectable even when the 200-name picker cut-off hides them")
        check("/Android/i.test(navigator.userAgent" in js and "input.accept" in js,
              "file picker drops the extension filter on Android Chrome (it greys out .rmtree)")
        check('id="start-panel"' in home and re.search(r'id="start-panel"[^>]*is-collapsed', home)
              and 'id="gedcom-file"' in home and not re.search(r'id="gedcom-file"[^>]*accept=', home)
              and 'id="gedcom-root-go"' not in home and "Update Map" not in home
              and all(i in home for i in ('id="map-summary"', 'id="map-toast"', 'id="gedcom-busy"')),
              "markup: panel starts collapsed, no hidden Update Map step, summary pill + toast + busy line present")


        # ------------------------------------------------------------------
        print("\n[8c] simple-v1: reversed slider, birthplaces only, curved arcs, one Show lines switch", flush=True)
        check(all(x not in home for x in ("Layers", "toggle-burial", "toggle-birth", "toggle-life", "toggle-lineage",
                                          "Life paths", "Parent lines", "Burial places", "swatch-")),
              "no 4-checkbox Layers panel, burial/life/parent-line toggles or swatches in the page")
        check(home.count('id="toggle-lines"') == 1 and home.count("Show lines") >= 1 and 'role="switch"' in home
              and re.search(r'id="toggle-lines"[^>]*\bchecked\b', home) is not None,
              "exactly ONE 'Show lines' switch, checked (ON) by default")
        check(re.search(r'<span id="label-start"[^>]*>[^<]*</span>\s*<input type="range" id="year-slider"[^>]*min="0"', home) is not None
              and home.index('id="label-start"') < home.index('id="year-slider"') < home.index('id="label-end"'),
              "reversed slider markup: range starts at 0 (latest year) with the left label before and the earliest-year label after it")
        check("Showing</p>" in home and "burial" not in home.split('id="start-panel"')[0].lower()
              and "burial" not in home.split('<footer class="timeline"')[1].lower(),
              "page header and timeline no longer talk about burial places")
        check(all(x in app_js for x in ("function setCutoff", "function cutoffFromSlider", "state.cutoff - rate * elapsed",
                                        "setCutoff(yearBounds().max)", "y >= state.cutoff", "marker.anchor) return true",
                                        "\\u2192 ")),
              "app.js: cutoff year T runs backward; pins show when year >= T (star always); Play rewinds left then sweeps right")
        check(all(x in app_js for x in ("function curvePoints", "mercY", "ARC_STEPS = 22", "ARC_LIFT = 0.085", "dashArray: null",
                                        "visibleIds.has(item.meta.childId) && visibleIds.has(item.meta.parentId)",
                                        "state.showLines", 'getElementById("toggle-lines")')),
              "app.js: one solid curved arc per parent link, drawn only when both ends are visible, gated by Show lines")
        check(all(x in app_js for x in ('LINE_COLORS = { paternal: "#d97706", maternal: "#0284c7" }', "function arcStyle",
                                        "LINE_COLORS[edge.line]", "function computeCone", "f.side.get(edge.childId)",
                                        "function roleSide", 'edge.parent_role === "mother"')),
              "app.js: arcs coloured paternal amber / maternal blue; focus mode re-splits the selected ancestor's cone")
        check(all(x in app_js for x in (".toFixed(4)", "function townIcon", "item.members.filter(markerVisible)",
                                        "vis.length > 1 ? townIcon(", "function townCardHtml", "ga - gb", "function personCardHtml",
                                        '"Died"', '"Born"', "function exitFocus", 'map.on("click"', 'getElementById("focus-exit")')),
              "app.js: numbered town pins follow the slider; town card sorted by generation; card shows birth + death; empty map / pill exit focus")
        check(all(x in home for x in ('id="focus-exit"', "Show full tree", 'id="person-card"', 'id="living-editor"',
                                      "Skip &amp; view map now", "You can add or change living relatives’ info anytime.",
                                      'id="edit-living"', ">Edit living relatives<", "stays private to your browser session",
                                      'class="ln ln-pat"', "Paternal", "Maternal")),
              "page: Show full tree pill, ancestor card, skippable living-relatives prompt, Edit living relatives, line key")
        check(all(x in app_js for x in ("/api/session/living-ancestors", "function maybePromptLiving", "missing_living_ancestors",
                                        "editable_living_ancestors", "maybePromptLiving(status)", "setPanelCollapsed(true, false)")),
              "app.js: after an upload finishes, missing living birthplaces open the non-blocking prompt; saving calls the session endpoint")
        check(all(x in home for x in ('id="start-close"', 'id="start-backdrop"', 'id="start-header"', "start-handle"))
              and all(x in app_js for x in ("function bindPanelDismiss", "touchend", "start-backdrop", "start-close"))
              and "history.pushState" not in app_js
              and "history." not in app_js[app_js.index("function bindPanelDismiss"):app_js.index("function bindPanelDismiss")+1600]
              and "z-index: 730" in (PROJECT_ROOT / "web" / "styles.css").read_text(encoding="utf-8")
              and "z-index: 740" in (PROJECT_ROOT / "web" / "styles.css").read_text(encoding="utf-8"),
              "page: Upload/Controls drawer has a Close button, dimmed backdrop, swipe handle; dismiss does not touch history")
        check("event.dataTransfer && event.dataTransfer.files" in app_js and "uploadGedcom(files[0])" in app_js
              and "input.addEventListener(\"change\"" in app_js and "function uploadGedcom(file)" in app_js,
              "app.js: drag-and-drop and the file picker both call the same uploadGedcom path")
        page_html = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        check(all(x in page_html for x in ('id="filter-panel"', 'id="filter-toggle"', 'id="filter-gens"', 'id="filter-sides"',
                                           'data-side="paternal"', 'data-side="maternal"', "Father&rsquo;s side", "Mother&rsquo;s side",
                                           'id="filter-reset"', 'aria-expanded="false"'))
              and page_html.index('id="filter-panel"') > page_html.index("@ro-skip-end"),
              "page: collapsible Filters panel (generation chips, All / Father's side / Mother's side, Reset) kept in read-only copies")
        check(all(x in app_js for x in ("function filterPass", "function applyFilters", "function setFilterCollapsed", "function tuckAwayPanels",
                                        "pc-townpill", "Town list", "backCount", "state.filters.gens", "markerLine(marker) === f.side",
                                        "pc-sep")),
              "app.js: generation multi-select + side filter feed markerVisible; town list pill; panels tuck away on select; death place beside date")
        check(not any(x in app_js for x in ("burialIcon", "toggle-burial", "toggle-life", "toggle-lineage", "layersEnabled",
                                            "lineSegment", "setRange(", "rangeEnd", "isLife")),
              "app.js has no burial icon, layer toggles, life paths, dashed lines or the old forward-in-time range code")
        if node:
            src = app_js[app_js.index("  function mercY"):app_js.index("  function setOnMap")]
            probe = ("const out=(function(){" + src + "\nconst a=[40.76,-111.89],b=[55.68,12.57];"
                     "const pts=curvePoints(a,b,22,0.085);"
                     "const dx=mercY(b[0])-mercY(a[0]),dy2=b[1]-a[1];const len=Math.hypot(dx,dy2);"
                     "let peak=0;for(const p of pts){const ux=p[1]-a[1],uy=mercY(p[0])-mercY(a[0]);"
                     "const cross=Math.abs(ux*dx-uy*dy2)/len;if(cross>peak)peak=cross;}"
                     "return JSON.stringify({n:pts.length,first:pts[0],last:pts[pts.length-1],peakFrac:peak/len,"
                     "same:curvePoints([1,2],[1,2],22,0.085).length});})();console.log(out);")
            r_c = subprocess.run([node, "-e", probe], capture_output=True, text=True)
            try:
                cv = json.loads(r_c.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                cv = {}
            check(cv.get("n") == 23 and abs(cv["first"][0] - 40.76) < 1e-6 and abs(cv["last"][1] - 12.57) < 1e-6
                  and 0.075 < cv["peakFrac"] < 0.095 and cv.get("same") == 2,
                  f"curvePoints: 23 points (22 segments), exact ends, ~8.5% perpendicular lift ({cv})")

        # Birthplaces only + one curved link per parent pair, skipping parents that are not shown
        place = lambda name, lat, lon: {"lat": lat, "lon": lon, "display_name": name}
        lookup = {"Provo": place("Provo", 40.23, -111.66), "Bergen": place("Bergen", 60.39, 5.32), "Oslo": place("Oslo", 59.91, 10.75),
                  "Cork": place("Cork", 51.9, -8.47), "Salt Lake": place("Salt Lake", 40.76, -111.89)}

        def person(pid, name, gen, birth=None, death=None, burial=None, **extra):
            ev = lambda pl, y: {"place": pl, "year": y} if pl else None
            return {"id": pid, "name": name, "generation": gen, "living": False, "birth": ev(*birth) if birth else None,
                    "death": ev(*death) if death else None, "burial": ev(*burial) if burial else None, **extra}

        tree = {"meta": {}, "people": [
            person("R", "You", 0, ("Provo", 1990), isRootAnchor=True),
            person("P", "Pa Testfather", 1, ("Salt Lake", 1960), ("Provo", 2020), ("Provo", 2020)),
            person("GP", "Gran Testfather", 2, None, ("Bergen", 1990), ("Bergen", 1990)),  # no birthplace: skipped over
            person("GGP", "Great Testfather", 3, ("Bergen", 1880), ("Oslo", 1950), ("Oslo", 1950)),
            person("M", "Ma Testmother", 1, ("Cork", 1962), ("Cork", 2019), ("Oslo", 2019)),
            person("L", "Living Person", 1, ("Oslo", 1970), living=True)],
            "life_edges": [{"personId": "P", "from": {"kind": "burial", "place": "Provo"}, "to": {"kind": "birth", "place": "Salt Lake"}}],
            "lineage_edges": [
                {"childId": "R", "parentId": "P", "relationship": "father"},
                {"childId": "R", "parentId": "M", "relationship": "mother"},
                {"childId": "R", "parentId": "L", "relationship": "mother"},
                {"childId": "P", "parentId": "GP", "relationship": "father"},
                {"childId": "GP", "parentId": "GGP", "relationship": "father"}]}
        md = geocode_places.build_map_data(tree, lookup, [], False)
        check(md["markers"] and all(m["kind"] == "birth" for m in md["markers"])
              and {m["personId"] for m in md["markers"]} == {"R", "P", "GGP", "M", "L"} - {"L"}
              and len(md["markers"]) == len({m["personId"] for m in md["markers"]}),
              "build_map_data plots ONE birthplace pin per located ancestor and nothing for burial/death or a living parent")
        check(not any(e["kind"] == "life" for e in md["edges"]) and all(e["kind"] == "lineage" for e in md["edges"]),
              "no life-path edges in the map data")
        pairs = {(e["childId"], e["parentId"]) for e in md["edges"]}
        check(pairs == {("R", "P"), ("R", "M"), ("P", "GGP")} and ("R", "L") not in pairs,
              f"parent links join birthplaces, skip past a parent with no birthplace (P -> GGP) and never touch a living parent ({sorted(pairs)})")
        check(all(e["from"]["kind"] == "birth" and e["to"]["kind"] == "birth" for e in md["edges"]),
              "every arc runs birthplace -> birthplace")
        years = md["yearBounds"]
        check(years["min"] == 1880 and years["max"] >= 2026,
              f"yearBounds: earliest BIRTH year (1880, not a death/burial year) .. current year ({years})")
        check(md["meta"].get("mapSchema") == geocode_places.MAP_SCHEMA == 3
              and next(p for p in md["people"] if p["id"] == "P")["burial"]["place"] == "Provo",
              "death/burial stay in the person records (Place Health) but are never plotted")

        # Ancestor-card fields, father/mother roles, paternal/maternal lines (mapSchema 3)
        def kin(pid, name, gen, sex, birth=None, death=None, father=None, mother=None, **extra):
            ev = lambda pl, y, d=None: {"place": pl, "year": y, "date": d} if (pl or y) else None
            return {"id": pid, "name": name, "generation": gen, "sex": sex, "living": False,
                    "birth": ev(*birth) if birth else None, "death": ev(*death) if death else None, "burial": None,
                    "fatherId": father, "motherId": mother, **extra}
        tree2 = {"meta": {"rootIds": ["K0"], "rootId": "K0"}, "people": [
            kin("K0", "Kid Testroot", 0, "F", ("Provo", 1950), ("Oslo", 2001, "3 MAR 2001"), "KF", "KM"),
            kin("KF", "Dad Testfather", 1, "M", None, ("Cork", 1990), "KFF", "KFM"),  # no birthplace: arcs bridge him
            kin("KM", "Mom Testmother", 1, "F", ("Cork", 1925, "12 JAN 1925"), None, "KMF", None),
            kin("KFF", "Granddad Testfather", 2, "M", ("Bergen", 1890), ("Bergen", 1960)),
            kin("KFM", "Grandma Testfather", 2, "F", ("Salt Lake", 1895)),
            kin("KMF", "Granddad Testmother", 2, "M", ("Oslo", 1899))], "lineage_edges": []}
        md2 = geocode_places.build_map_data(tree2, lookup, [], False)
        p2 = {p["id"]: p for p in md2["people"]}
        e2 = {(e["childId"], e["parentId"]): e for e in md2["edges"]}
        check(p2["K0"]["death_date"] == "3 MAR 2001" and p2["K0"]["death_place"] == "Oslo" and p2["K0"]["death_year"] == 2001
              and p2["KM"]["birth_date"] == "12 JAN 1925" and p2["KM"]["death_place"] is None and p2["KFM"]["death_year"] is None
              and all(k in p for p in md2["people"] for k in ("birth_date", "birth_year", "birth_place", "death_date", "death_year",
                                                              "death_place", "relationship", "generation", "is_living", "father_id", "mother_id")),
              "every person carries birth_* AND death_* fields, relationship, generation, is_living, father_id, mother_id")
        check(p2["K0"]["relationship"] == "You" and p2["KF"]["relationship"] == "Father" and p2["KM"]["relationship"] == "Mother"
              and p2["KFF"]["relationship"] == "Paternal grandfather" and p2["KMF"]["relationship"] == "Maternal grandfather"
              and p2["KF"]["father_id"] == "KFF" and p2["KM"]["mother_id"] is None
              and p2["KFF"]["line"] == "paternal" and p2["KMF"]["line"] == "maternal",
              "relationships and paternal/maternal lines are relative to the map's root")
        check(set(e2) == {("K0", "KM"), ("K0", "KFF"), ("K0", "KFM"), ("KM", "KMF")}
              and e2[("K0", "KFF")]["parent_role"] == "father" and e2[("K0", "KFF")].get("bridged") and e2[("K0", "KFF")]["line"] == "paternal"
              and e2[("K0", "KM")]["parent_role"] == "mother" and e2[("K0", "KM")]["line"] == "maternal"
              and e2[("KM", "KMF")]["parent_role"] == "father" and e2[("KM", "KMF")]["line"] == "maternal",
              f"arcs: parent_role = first step (father/mother), line vs. root; a parent with no birthplace is bridged ({sorted(e2)})")
        check(all(m["kind"] == "birth" for m in md2["markers"]) and {m["personId"] for m in md2["markers"]} == {"K0", "KM", "KFF", "KFM", "KMF"},
              "pins stay birthplaces only (no death pins)")
        old_map = json.loads(json.dumps(md2))
        for p in old_map["people"]:
            for k in ("birth_date", "birth_year", "birth_place", "death_date", "death_year", "death_place", "relationship",
                      "is_living", "father_id", "mother_id", "line"):
                p.pop(k, None)
        for e in old_map["edges"]:
            e.pop("parent_role", None); e.pop("line", None)
        old_map["meta"].pop("mapFields", None)
        up = geocode_places.enrich_map_fields(old_map)
        pu = {p["id"]: p for p in up["people"]}
        check(pu["KF"]["father_id"] == "KFF" and pu["K0"]["death_place"] == "Oslo" and pu["KFF"]["relationship"]
              and all(e.get("parent_role") in ("father", "mother") for e in up["edges"]),
              "enrich_map_fields upgrades an older (schema 2) map, e.g. a DEFAULT_SAMPLE_JSON_GZ_B64 override")

        # Private session (uploads) vs. strict exclusion (public example, frozen /view pages)
        ged_priv = "\n".join(["0 HEAD", "0 @A@ INDI", "1 NAME Ann /Privroot/", "1 SEX F", "1 BIRT", "2 DATE 1995",
                               "0 @B@ INDI", "1 NAME Bob /Privdad/", "1 SEX M", "1 BIRT", "2 DATE 1965",
                               "0 @C@ INDI", "1 NAME Cy /Oldgrand/", "1 SEX M", "1 BIRT", "2 DATE 1900", "2 PLAC Bergen, Norway", "1 DEAT Y",
                               "0 @D@ INDI", "1 NAME Di /Livingcousin/", "1 SEX F", "1 BIRT", "2 DATE 1990",
                               "0 @F1@ FAM", "1 HUSB @B@", "1 CHIL @A@", "0 @F2@ FAM", "1 HUSB @C@", "1 CHIL @B@", "1 CHIL @D@", "0 TRLR"])
        t_pub = parse_gedcom.parse_gedcom_text(ged_priv, "p.ged", "@A@", 3, None)
        t_prv = parse_gedcom.parse_gedcom_text(ged_priv, "p.ged", "@A@", 3, None, keep_living_generations=3)
        m_pub = geocode_places.build_map_data(t_pub, {}, [], False)
        m_prv = geocode_places.build_map_data(t_prv, {}, [], False)
        check("Privdad" not in json.dumps(m_pub) and "Privroot" not in json.dumps(m_pub) and "livingAncestors" not in m_pub
              and not m_pub["meta"].get("privateSession"),
              "default (public) parsing keeps living relatives strictly excluded")
        check({p["id"] for p in m_prv["people"]} == {"@A@", "@B@", "@C@"} and "Livingcousin" not in json.dumps(m_prv)
              and [e["id"] for e in m_prv["livingAncestors"]["missing"]] == ["@A@", "@B@"],
              "private parsing keeps living DIRECT ancestors only (not a living aunt) and reports their missing birthplaces")
        flagged = json.loads(json.dumps(m_prv)); flagged["meta"].pop("privateSession")
        t_flag = json.loads(json.dumps(t_prv)); t_flag["meta"].pop("privateSession")
        check("Privdad" not in json.dumps(geocode_places.build_map_data(t_flag, {}, [], False))
              and "Privdad" not in json.dumps(geocode_places.build_map_data(t_prv, {}, [], True)),
              "living people are dropped again whenever the tree isn't a private session (or is the example map)")
        import build_ancestry_map as _bam
        check("Privdad" not in _bam.render_standalone(m_prv, read_only=True) and "Privroot" not in _bam.render_standalone(m_prv, read_only=True),
              "a read-only (frozen /view) page never includes living people, even if built from private data")


        # Missing living slots (omitted Father/Mother) + privacy-safe public Father/Mother injection
        slot_tree = {"meta": {"privateSession": True, "rootId": "@I1@"}, "people": [
            {"id": "@I1@", "name": "Testy Livingyou", "sex": "M", "generation": 0, "living": True, "livingPrivate": True,
             "fatherId": None, "motherId": "@I3@", "birth": None, "death": None},
            {"id": "@I11@", "name": "Grandpa Dead", "sex": "M", "living": False, "fatherId": None, "motherId": None,
             "childIds": ["@I3@"], "birth": {"place": "Bergen, Norway", "year": 1920}, "death": {"place": "Oslo", "year": 1998, "date": "1 JAN 1998"}},
            {"id": "@I10@", "name": "Granny Dead", "sex": "F", "living": False, "fatherId": None, "motherId": None,
             "childIds": ["@I3@"], "birth": {"place": "Boise, Idaho", "year": 1926}, "death": {"place": "Boise, Idaho", "year": 1999}},
        ]}
        n_slots = geocode_places.ensure_direct_ancestor_slots(slot_tree)
        sb = {p["id"]: p for p in slot_tree["people"]}
        check(n_slots == 2 and sb["@I1@"]["fatherId"] == "@LC-SLOT-F@" and sb["@I1@"]["motherId"] == "@LC-SLOT-M@"
              and sb["@LC-SLOT-F@"]["isPlaceholder"] and sb["@LC-SLOT-F@"]["name"] == "Father" and sb["@LC-SLOT-F@"]["livingPrivate"]
              and sb["@LC-SLOT-M@"]["name"] == "Mother" and sb["@LC-SLOT-M@"]["fatherId"] == "@I11@" and sb["@LC-SLOT-M@"]["motherId"] == "@I10@",
              "omitted Father + omitted Mother (grandparents already in the file) become fillable living slots; Mother links to the grandparents")
        check(geocode_places.ensure_direct_ancestor_slots(slot_tree) == 0, "ensure_direct_ancestor_slots is idempotent")
        check(geocode_places.ensure_direct_ancestor_slots({"meta": {"rootId": "X"}, "people": []}) == 0,
              "slots are not added to a public (non-privateSession) tree")
        slot_map = geocode_places.build_map_data(slot_tree, lookup, [], False)
        la = slot_map.get("livingAncestors") or {}
        miss_ids = {e["id"] for e in la.get("missing") or []}
        check("@LC-SLOT-F@" in miss_ids and "@LC-SLOT-M@" in miss_ids and "@I1@" in miss_ids
              and all(e.get("placeholder") for e in la["missing"] if e["id"].startswith("@LC-SLOT-")),
              "living_ancestor_report lists omitted Father/Mother slots as missing (placeholder=true)")
        check(all((p.get("death") or {}).get("place") != "Oslo" or p["id"] == "@I11@" for p in slot_map["people"])
              and next(p for p in slot_map["people"] if p["id"] == "@I11@")["death_place"] == "Oslo",
              "deceased grandparents keep their death_place after slots are inserted")

        secret_tree = {"meta": {"rootId": "@I1@", "rootIds": ["@I1@"], "rootNames": ["Secret Kid"]}, "people": [
            {"id": "@I1@", "name": "Secret Kid", "sex": "M", "generation": 0, "living": True,
             "fatherId": "@I6@", "motherId": "@I7@", "birth": {"place": "Provo", "year": 1988}, "given": "Secret", "surname": "Kid"},
            {"id": "@I6@", "name": "Secret Dad", "sex": "M", "generation": 1, "living": True,
             "fatherId": "@I9@", "motherId": "@I8@", "given": "Secret", "surname": "Dad", "childIds": ["@I1@"]},
            {"id": "@I7@", "name": "Secret Mom", "sex": "F", "generation": 1, "living": True,
             "fatherId": "@I11@", "motherId": "@I10@", "given": "Secret", "surname": "Mom", "childIds": ["@I1@"]},
            {"id": "@I9@", "name": "Secret PGF", "sex": "M", "generation": 2, "living": True,
             "fatherId": "@I20@", "motherId": "@I21@", "childIds": ["@I6@"]},
            {"id": "@I8@", "name": "Secret PGM", "sex": "F", "generation": 2, "living": True, "childIds": ["@I6@"]},
            {"id": "@I20@", "name": "Great Grandpa Dead", "sex": "M", "generation": 3, "living": False,
             "birth": {"place": "Bergen, Norway", "year": 1890}, "death": {"place": "Oslo", "year": 1960}, "childIds": ["@I9@"]},
            {"id": "@I21@", "name": "Great Grandma Dead", "sex": "F", "generation": 3, "living": False,
             "birth": {"place": "Boise, Idaho", "year": 1892}, "death": {"place": "Boise, Idaho", "year": 1965}, "childIds": ["@I9@"]},
            {"id": "@I11@", "name": "Grandpa Dead", "sex": "M", "generation": 2, "living": False,
             "birth": {"place": "Bergen, Norway", "year": 1920},
             "death": {"place": "Oslo", "year": 1998, "date": "1 JAN 1998"}, "childIds": ["@I7@"]},
            {"id": "@I10@", "name": "Granny Dead", "sex": "F", "generation": 2, "living": False,
             "birth": {"place": "Boise, Idaho", "year": 1926},
             "death": {"place": "Boise, Idaho", "year": 1999}, "childIds": ["@I7@"]},
        ]}
        pub = geocode_places.prepare_public_example_parents(secret_tree, "Ogden, Utah", 1957, "Grace, Idaho", 1956)
        dumped = json.dumps(pub)
        pb = {p["id"]: p for p in pub["people"]}
        check(pb["@I6@"]["name"] == "Father" and pb["@I6@"]["living"] is False and (pb["@I6@"].get("birth") or {}).get("year") == 1957
              and (pb["@I6@"].get("birth") or {}).get("place") == "Ogden, Utah"
              and pb["@I7@"]["name"] == "Mother" and (pb["@I7@"].get("birth") or {}).get("year") == 1956
              and (pb["@I7@"].get("birth") or {}).get("place") == "Grace, Idaho"
              and pb["@I7@"]["fatherId"] == "@I11@" and pb["@I7@"]["motherId"] == "@I10@"
              and pb["@I1@"].get("isRootAnchor") and pb["@I1@"]["name"] == "You"
              and "@I9@" not in pb and "@I8@" not in pb,
              "prepare_public_example_parents: Father/Mother labels + years/places, You star, living paternal grandparents dropped, maternal grandparents kept")
        check("Secret Dad" not in dumped and "Secret Mom" not in dumped and "Secret Kid" not in dumped
              and "Secret PGF" not in dumped and "Secret PGM" not in dumped
              and next(p for p in pub["people"] if p["id"] == "@I11@")["death"]["place"] == "Oslo",
              "public example payload has zero real living names; deceased death_place is intact")
        pub_lookup = {**lookup,
                      "Ogden, Utah": {"lat": 41.223, "lon": -111.974, "display_name": "Ogden, Utah"},
                      "Grace, Idaho": {"lat": 42.576, "lon": -111.73, "display_name": "Grace, Idaho"},
                      "Bergen, Norway": lookup["Bergen"], "Boise, Idaho": place("Boise, Idaho", 43.62, -116.21)}
        pub_map = geocode_places.build_map_data(pub, pub_lookup, [], True)
        e_pub = {(e["childId"], e["parentId"]): e for e in pub_map["edges"]}
        pins = {m["personId"]: m for m in pub_map["markers"]}
        check(("@I1@", "@I6@") in e_pub and e_pub[("@I1@", "@I6@")]["line"] == "paternal"
              and ("@I1@", "@I7@") in e_pub and e_pub[("@I1@", "@I7@")]["line"] == "maternal"
              and ("@I7@", "@I11@") in e_pub and ("@I7@", "@I10@") in e_pub
              and ("@I6@", "@I20@") in e_pub and e_pub[("@I6@", "@I20@")].get("bridged")
              and ("@I6@", "@I21@") in e_pub
              and "@I6@" in pins and pins["@I6@"]["year"] == 1957 and "Ogden" in (pins["@I6@"].get("place") or "")
              and "@I7@" in pins and pins["@I7@"]["year"] == 1956 and "Grace" in (pins["@I7@"].get("place") or "")
              and pub_map.get("isExampleData") is True
              and "Secret" not in json.dumps(pub_map),
              "example map: You -> Father (Ogden, 1957) / Mother (Grace, 1956) -> grandparents, curved line metadata, no secret names")

        same_tree = {"meta": {"rootId": "@C@"}, "people": [
            {"id": "@C@", "name": "Child", "generation": 0, "fatherId": "@P@", "motherId": None, "living": False,
             "birth": {"place": "Boise, Idaho", "year": 1990, "lat": 43.62, "lon": -116.21}},
            {"id": "@P@", "name": "Parent", "generation": 1, "living": False,
             "birth": {"place": "Boise, Idaho", "year": 1960, "lat": 43.62, "lon": -116.21}},
        ]}
        same_edges = geocode_places.birth_lineage_edges(
            same_tree, {p["id"]: p for p in same_tree["people"]}, set(), {"@C@": "", "@P@": "F"})
        check(len(same_edges) == 1 and same_edges[0].get("samePlace") is True
              and same_edges[0]["childId"] == "@C@" and same_edges[0]["parentId"] == "@P@",
              "a parent born in the same town still gets a lineage edge (samePlace)")


        # ------------------------------------------------------------------
        print("\n[8d] DEFAULT_SAMPLE_JSON_GZ_B64: operator-supplied default map, built-in Example Family fallback", flush=True)
        import base64, gzip
        demo = {"isExampleData": False, "meta": {"personCount": 1, "generationScheme": "starting_person", "mapSchema": 2},
                "yearBounds": {"min": 1900, "max": 2026}, "generations": {"min": 0, "max": 1}, "people": [],
                "markers": [{"id": "birth:Z1", "personId": "Z1", "kind": "birth", "lat": 40.0, "lon": -100.0, "place": "Demoville",
                             "year": 1900, "name": "Zed Demo", "generation": 1}], "edges": [], "placeHealth": {"counts": {"total": 0}, "issues": []}}
        blob = base64.b64encode(gzip.compress(json.dumps(demo).encode(), 9)).decode()
        check(serve_map.decode_sample_json(blob)["markers"][0]["name"] == "Zed Demo"
              and serve_map.decode_sample_json(blob)["isExampleData"] is True
              and serve_map.decode_sample_json("") is None and serve_map.decode_sample_json("   ") is None
              and serve_map.decode_sample_json("not base64!!") is None
              and serve_map.decode_sample_json(base64.b64encode(b"plain, not gzip").decode()) is None
              and serve_map.decode_sample_json(base64.b64encode(gzip.compress(b"[1,2]")).decode()) is None
              and serve_map.decode_sample_json(base64.b64encode(gzip.compress(b'{"no":"markers"}')).decode()) is None,
              "decode_sample_json accepts a gzip+base64 map (forced to isExampleData) and rejects empty/garbage/non-map input")
        E, base_e, _ = start_server({"HOSTED_MODE": "true", "DEFAULT_SAMPLE_JSON_GZ_B64": blob}, root / "E", "E", mock_base)
        procs.append(E)
        ez = Client(base_e, "ez")
        _, _, me = ez.get("/api/map-data")
        check(me.get("markers", [{}])[0].get("name") == "Zed Demo" and me.get("isExampleData") is True,
              "hosted default map comes from DEFAULT_SAMPLE_JSON_GZ_B64 when it is set")
        s, _, r = ez.post("/api/sample", {})
        _, _, me2 = ez.get("/api/map-data")
        check(s == 200 and me2.get("markers", [{}])[0].get("name") == "Zed Demo",
              "POST /api/sample (Try sample map) also serves the env-var map")
        s, _, r = ez.get("/data/ancestry_map_data.json")
        check(s == 200 and r.get("markers", [{}])[0].get("name") == "Zed Demo", "/data/ancestry_map_data.json (hosted) = the same default map")
        F, base_f, _ = start_server({"HOSTED_MODE": "true", "DEFAULT_SAMPLE_JSON_GZ_B64": "###corrupt###"}, root / "F", "F", mock_base)
        procs.append(F)
        _, _, mf = Client(base_f, "ef").get("/api/map-data")
        G, base_g, _ = start_server({"HOSTED_MODE": "true"}, root / "G", "G", mock_base)
        procs.append(G)
        _, _, mg0 = Client(base_g, "eg").get("/api/map-data")
        names_g = {m.get("name") for m in mg0.get("markers", [])}
        check(mf.get("markers") and "Zed Demo" not in {m.get("name") for m in mf["markers"]}
              and mf.get("isExampleData") is True and {m.get("name") for m in mf["markers"]} == names_g,
              "a corrupt DEFAULT_SAMPLE_JSON_GZ_B64 falls back to the built-in Example Family")
        check(mg0.get("isExampleData") is True and mg0.get("markers") and all(m["kind"] == "birth" for m in mg0["markers"])
              and not any(e.get("kind") == "life" for e in mg0.get("edges", [])) and mg0["meta"].get("mapSchema") == 3,
              "unset: the Example Family from data/sample_ancestry.ged (birthplaces only, schema 3)")
        H0, base_h0, _ = start_server({"HOSTED_MODE": "true", "DEFAULT_SAMPLE_JSON_GZ_B64": ""}, root / "H0", "H0", mock_base)
        procs.append(H0)
        h0 = Client(base_h0, "h0")
        _, _, mh0 = h0.get("/api/map-data")
        s_st, _, st0 = h0.get("/api/status")
        check({m.get("name") for m in mh0["markers"]} == names_g and mh0.get("isExampleData") is True and s_st == 200,
              "DEFAULT_SAMPLE_JSON_GZ_B64 present but empty (env var emptied in merge mode) -> built-in Example Family")


        # ------------------------------------------------------------------
        print("\n[8e] frozen read-only snapshots: /view/<token>, chunked env vars, read_only standalone HTML", flush=True)
        import base64, gzip, secrets
        import build_ancestry_map
        ro_html = build_ancestry_map.render_standalone(md, read_only=True)  # md = synthetic map from [8c]
        full_html = build_ancestry_map.render_standalone(md)
        banned_ids = ("start-panel", "start-toggle", "start-close", "start-backdrop", "poster-btn", "poster-studio", "ph-pill", "ph-drawer", "gedcom-file",
                      "gedcom-drop", "download-map", "clear-data", "gedcom-generations", "start-generations", "sample-btn",
                      "map-toast", "example-banner")
        check(all(f'id="{i}"' not in ro_html for i in banned_ids) and all(f'id="{i}"' in full_html for i in banned_ids[:6]),
              "read_only HTML drops the upload, controls drawer, picker, Generations, Poster Studio, Place Health, download, clear-data and toast markup (the normal export keeps them)")
        check('id="year-slider"' in ro_html and 'id="toggle-lines"' in ro_html and "Show lines" in ro_html
              and 'id="btn-play"' in ro_html and 'id="btn-reset"' in ro_html and 'id="speed-select"' in ro_html
              and 'id="fit-visible"' in ro_html and 'id="generation-legend"' in ro_html and 'href="/privacy"' in ro_html,
              "read_only HTML keeps the reversed slider, Play/Reset/Speed, Show lines, legend + Fit, Privacy/Terms")
        check('<meta name="robots" content="noindex, nofollow, noarchive">' in ro_html and "window.__LC_READ_ONLY__=true" in ro_html
              and "<title>Globe Roots · Family Map</title>" in ro_html and ro_html.count('rel="icon"') == 1 and '<link rel="icon" href="data:,">' in ro_html,
              "read_only HTML is marked noindex and flagged read-only; generic title; empty data-URI favicon (no /favicon.ico 404)")
        fs_spots = [m.start() for m in re.finditer("FamilySearch", ro_html)]
        check(not any(x in ro_html for x in ("Poster Studio", "Place Health", "Upload your tree", "gedcom-upload", "posterDataChanged(){", "function bindPoster",
                                             "Sign in with FamilySearch", "FamilySearch ID", "Example Family", "showExampleBanner(d", "function bindStartPanel",
                                             "function bindLivingEditor"))
              and set(re.findall(r"/api/[\w-]+", ro_html)) == {"/api/geocode-place"}
              and fs_spots and all("pc-fs" in ro_html[max(0, i - 40):i] for i in fs_spots),
              "read_only HTML has no poster / place-health / upload / sign-in / Example banner code; its only API call is the place-only /api/geocode-place and FamilySearch appears only in the deceased-card link")
        check(all(x in ro_html for x in ("function personCardHtml", "function townCardHtml", "pc-townpill", "\\u2190 Town list", 'id="filter-panel"',
                                         'id="filter-gens"', 'data-side="paternal"', "LINE_COLORS", "samePlace", "function fsLinkHtml",
                                         "function miOpen", "Skip &amp; view map", "Saved privately on this device", "lc-missing:", "Add missing info (",
                                         "Edit missing info", "function miRebuildEdges", "eventRow(\"Died\"")),
              "read_only HTML embeds the latest UX: town list card + back pill, Birth/Death rows, FamilySearch links, filters (generation + side), arcs by side, samePlace, missing-info prompt")
        ro_syn = {"isExampleData": False, "meta": {"generationScheme": "starting_person", "rootAnchor": True}, "yearBounds": {"min": 1800, "max": 2026},
                  "people": [{"id": "@A@", "name": "You", "isRootAnchor": True, "living": False, "generation": 0, "birth": {"place": "Cityone, Idaho", "year": 1956},
                              "fatherId": "@B@", "motherId": "@C@", "fsftid": "ZZZZ-001"},
                             {"id": "@B@", "name": "Dadname Testfam", "generation": 1, "fsftid": "ZZZZ-002", "relationship": "Father", "line": "paternal",
                              "birth": {"place": "Citytwo, Utah", "year": 1929, "date": "3 MAR 1929"}, "death": {"date": "16 DEC 2023", "year": 2023, "place": "Citythree, Utah"}},
                             {"id": "@C@", "name": "Momname Testfam", "generation": 1, "fsftid": "not-an-id", "relationship": "Mother", "line": "maternal",
                              "birth": {"place": "Cityfour, Utah", "year": 1929}, "death": {"date": "2017", "year": 2017}},
                             {"id": "@D@", "name": "Gmaname Old", "generation": 2, "relationship": "Grandmother", "line": "maternal", "birth": None, "death": None},
                             {"id": "@E@", "name": "Livingname Kid", "living": True, "generation": 1, "fsftid": "ZZZZ-009"}],
                  "markers": [{"personId": "@A@", "kind": "birth", "lat": 42.5, "lon": -111.7, "place": "Cityone, Idaho", "year": 1956, "anchor": True, "name": "You"},
                              {"personId": "@B@", "kind": "birth", "lat": 40.7, "lon": -111.9, "place": "Citytwo, Utah", "year": 1929},
                              {"personId": "@C@", "kind": "birth", "lat": 41.2, "lon": -111.97, "place": "Cityfour, Utah", "year": 1929},
                              {"personId": "@B@", "kind": "death", "lat": 40.4, "lon": -111.8, "place": "Citythree, Utah", "year": 2023}],
                  "edges": [{"childId": "@A@", "parentId": "@B@", "kind": "lineage", "line": "paternal", "from": {"lat": 42.5, "lon": -111.7}, "to": {"lat": 40.7, "lon": -111.9}},
                            {"childId": "@A@", "parentId": "@C@", "kind": "lineage", "line": "maternal", "samePlace": True, "from": {"lat": 41.2, "lon": -111.97}, "to": {"lat": 41.2, "lon": -111.97}}]}
        rp = build_ancestry_map.read_only_payload(ro_syn)
        rp_by = {p["name"]: p for p in rp["people"]}
        check(rp_by["Dadname Testfam"].get("fsftid") == "ZZZZ-002" and "fsftid" not in rp_by["Momname Testfam"] and "fsftid" not in rp_by["You"]
              and "Livingname Kid" not in json.dumps(rp) and "ZZZZ-009" not in json.dumps(rp) and "ZZZZ-001" not in json.dumps(rp),
              "read_only payload keeps a valid FamilySearch ID on deceased ancestors only (never the You star, never living people)")
        check(rp_by["Dadname Testfam"].get("death_date") == "16 DEC 2023" and rp_by["Dadname Testfam"].get("death_place") == "Citythree, Utah"
              and rp_by["Dadname Testfam"]["birth"] == {"place": "Citytwo, Utah", "year": 1929, "date": "3 MAR 1929"}
              and all(m["kind"] == "birth" for m in rp["markers"]) and any(e.get("samePlace") for e in rp["edges"]),
              "read_only payload carries birth AND death date/place for cards, birth pins only, samePlace edges kept")
        mi_by = {e["name"]: e for e in rp["missingInfo"]}
        check([e["name"] for e in rp["missingInfo"]] == ["Gmaname Old", "Momname Testfam"]
              and mi_by["Gmaname Old"]["missing"] == ["birth_place", "death_place", "death_date", "birth_date"]
              and mi_by["Momname Testfam"]["missing"] == ["death_place"] and "Dadname Testfam" not in mi_by and "You" not in mi_by
              and all(set(e) == {"personId", "name", "relationship", "generation", "missing"} and e["personId"].startswith("p") for e in rp["missingInfo"]),
              "read_only payload has a missing-info audit (birthplaces first; death place, death date, birth date), never auditing the You star")
        check('id="person-card"' in ro_html and 'id="focus-exit"' in ro_html and "function computeCone" in ro_html
              and "function townIcon" in ro_html and 'id="living-editor"' not in ro_html and 'id="edit-living"' not in ro_html
              and "maybePromptLiving" not in ro_html,
              "read_only HTML keeps town pins, the ancestor card and focus mode, but no living-relatives editor")
        check(len(ro_html) < len(full_html) * 0.6, f"read_only HTML is much smaller than the normal export ({len(ro_html)} vs {len(full_html)} bytes)")
        ro_payload = json.loads(re.search(r"__ANCESTRY_MAP_DATA__=(\{.*?\});</script>", ro_html, re.S).group(1).replace("<\\/", "</"))
        check(all(p["id"].startswith("p") and "@" not in p["id"] for p in ro_payload["people"])
              and all(m["kind"] == "birth" for m in ro_payload["markers"]) and ro_payload["edges"]
              and not any(k in json.dumps(ro_payload) for k in ('"living"', "placeHealth", '"burial"', '"death"', "Living Person"))
              and all(not p.get("fsftid") for p in ro_payload["people"] if p.get("isRootAnchor")),
              "read_only payload: neutral ids, birth pins only, no living flags/people, burial/death objects, Place Health or star FamilySearch ID")
        if node:
            scripts_js = re.findall(r"<script>(.*?)</script>", ro_html, re.S)
            tmp_js = Path(tempfile.mkdtemp(prefix="lc-ro-")) / "ro.js"
            tmp_js.write_text("\n".join(scripts_js[1:]), encoding="utf-8")
            r_ro = subprocess.run([node, "--check", str(tmp_js)], capture_output=True, text=True)
            shutil.rmtree(tmp_js.parent, ignore_errors=True)
            check(r_ro.returncode == 0, f"read_only inline JS passes node --check {r_ro.stderr.strip()[:160]}")

        snap_a, snap_b = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
        gz_html = gzip.compress(ro_html.encode("utf-8"), 9)
        b64_html = base64.b64encode(gz_html).decode()
        third = len(b64_html) // 3
        chunk_env = {"FROZEN_VIEW_2_HTML_GZ_B64": b64_html[:third], "FROZEN_VIEW_2_HTML_GZ_B64_1": b64_html[third:2 * third],
                     "FROZEN_VIEW_2_HTML_GZ_B64_2": b64_html[2 * third:]}
        other_html = "<!doctype html><title>second snapshot</title><meta name='robots' content='noindex, nofollow'>SECOND-SNAPSHOT"
        env_h = {"HOSTED_MODE": "true", "FROZEN_VIEW_1_TOKEN": snap_a, "FROZEN_VIEW_1_HTML_GZ_B64": b64_html,
                 "FROZEN_VIEW_2_TOKEN": snap_b, **chunk_env,
                 "FROZEN_VIEW_3_TOKEN": "tooshort", "FROZEN_VIEW_3_HTML_GZ_B64": base64.b64encode(gzip.compress(b"x")).decode(),
                 "FROZEN_VIEW_4_TOKEN": secrets.token_urlsafe(16), "FROZEN_VIEW_4_HTML_GZ_B64": "###corrupt###"}
        # chunk 2's text differs from slot 1 on purpose: make it a different page to prove slots are independent
        env_h["FROZEN_VIEW_2_HTML_GZ_B64"], env_h["FROZEN_VIEW_2_HTML_GZ_B64_1"], env_h["FROZEN_VIEW_2_HTML_GZ_B64_2"] = (
            lambda t: (t[:40], t[40:80], t[80:]))(base64.b64encode(gzip.compress(other_html.encode())).decode())
        H, base_h, log_h = start_server(env_h, root / "H", "H", mock_base)
        procs.append(H)
        vc = Client(base_h, "viewer")
        s, h, body = vc.req("GET", f"/view/{snap_a}")
        check(s == 200 and h.get("Content-Type") == "text/html; charset=utf-8" and h.get("X-Robots-Tag") == "noindex, nofollow, noarchive"
              and h.get("Cache-Control") == "private, max-age=300" and isinstance(body, str) and body == ro_html
              and "noindex, nofollow" in body and vc.cookie is None and h.get("Set-Cookie") is None,
              "GET /view/<valid token> -> 200 frozen HTML, noindex headers, private 5-minute cache, no session cookie")
        req = urllib.request.Request(base_h + f"/view/{snap_a}", headers={"Accept-Encoding": "gzip"})
        resp = urllib.request.build_opener().open(req, timeout=30)
        raw_gz = resp.read()
        check(resp.headers.get("Content-Encoding") == "gzip" and gzip.decompress(raw_gz).decode("utf-8") == ro_html
              and len(raw_gz) < len(ro_html.encode()) // 2 and "Accept-Encoding" in (resp.headers.get("Vary") or ""),
              f"gzip is served as-is when the client accepts it ({len(raw_gz)} bytes vs {len(ro_html.encode())})")
        req = urllib.request.Request(base_h + f"/view/{snap_a}", method="HEAD")
        resp = urllib.request.build_opener().open(req, timeout=30)
        check(resp.status == 200 and resp.read() == b"" and resp.headers.get("X-Robots-Tag") == "noindex, nofollow, noarchive"
              and resp.headers.get("Content-Type") == "text/html; charset=utf-8",
              "HEAD /view/<valid token> -> 200 with the same headers and no body")
        s2, _, body2 = vc.req("GET", f"/view/{snap_b}")
        check(s2 == 200 and body2 == other_html, "chunked env vars (_HTML_GZ_B64 + _1 + _2) concatenate into the second snapshot")
        # place-only geocoder used by frozen pages' "Add missing info" prompt
        gc = Client(base_h, "geocoder")
        cache_before = (root / "H" / "geocode_cache.json").read_text()
        sg, hg, bg = gc.req("POST", "/api/geocode-place", {"place": "Ogden, Weber, Utah, United States"})
        check(sg == 200 and bg.get("ok") and bg.get("found") and abs(bg["lat"] - 41.2) < 0.2 and abs(bg["lon"] + 111.97) < 0.2
              and gc.cookie is None and hg.get("Set-Cookie") is None,
              "POST /api/geocode-place {place} -> coordinates from the shared place cache, no session cookie")
        sg, _, bg = gc.req("POST", "/api/geocode-place", {"place": "Nowhereville Qzx, Atlantis"})
        check(sg == 200 and bg.get("ok") and bg.get("found") is False, "an unknown place -> found: false (no error)")
        bad_bodies = [{"place": ""}, {"place": "   "}, {"place": "x" * 121}, {"place": 42}, {},
                      {"place": "Ogden, Utah", "name": "Some Person"}, {"place": "Ogden, Utah", "personId": "p1"}]
        bad_status = [gc.req("POST", "/api/geocode-place", b)[0] for b in bad_bodies]
        check(bad_status == [400] * len(bad_bodies), f"/api/geocode-place rejects empty, oversized, non-text or extra (person) fields {bad_status}")
        sx, _, _ = gc.req("POST", "/api/geocode-place", {"place": "Ogden, Utah"}, headers={"Origin": "https://evil.example"})
        sy, _, _ = gc.req("POST", "/api/geocode-place", raw=b"place=Ogden", headers={"Content-Type": "application/x-www-form-urlencoded"})
        check(sx == 403 and sy == 403, "/api/geocode-place rejects cross-origin and non-JSON posts")
        cache_after = (root / "H" / "geocode_cache.json").read_text()
        check("Some Person" not in cache_after and '"p1"' not in cache_after and len(cache_after) >= len(cache_before)
              and not list((root / "H" / "data").glob("**/*geocode*person*")),
              "/api/geocode-place stores no person data (only the shared place-name cache)")
        limited = [gc.req("POST", "/api/geocode-place", {"place": "Provo, Utah, Utah, United States"})[0] for _ in range(32)]
        check(limited.count(429) >= 1 and limited[0] == 200, "/api/geocode-place is rate-limited per client (429 after 30 a minute)")
        not_found = []
        for bad in ("nope", "A" * 22, snap_a[:-1], snap_a + "x", snap_a.swapcase(), "", "tooshort", "../api/health"):
            sb, hb, bb = vc.req("GET", "/view/" + bad)
            not_found.append((sb, json.dumps(bb) if not isinstance(bb, str) else bb, hb.get("X-Robots-Tag")))
        slot3 = vc.req("GET", "/view/tooshort")[0]
        slot4 = vc.req("GET", "/view/" + env_h["FROZEN_VIEW_4_TOKEN"])[0]
        check(all(n[0] == 404 for n in not_found) and slot3 == 404 and slot4 == 404 and len({n[1] for n in not_found}) == 1
              and not any(x in not_found[0][1] for x in ("FROZEN", "slot", snap_a, snap_b)),
              "unknown, near-miss, too-short, corrupt-slot and traversal tokens all get the same bare 404 (no slot names or tokens leak)")
        s, _, _ = vc.req("HEAD", "/view/nope")
        check(s == 404 and vc.req("GET", "/view")[0] == 404 and vc.req("GET", "/view/")[0] == 404, "HEAD with a bad token, /view and /view/ -> 404")
        log_text = log_h.read_text(errors="replace")
        check(snap_a not in log_text and snap_b not in log_text and "/view/[redacted]" in log_text and "tooshort" not in log_text.replace("'3'", ""),
              "tokens never appear in the server log (paths are redacted); a bad slot is reported by name only")
        s, _, r = vc.req("GET", "/api/health")
        check(s == 200 and r.get("mode") == "hosted", "the app still serves normally next to the frozen routes")
        G2, base_g2, _ = start_server({"HOSTED_MODE": "true"}, root / "G2", "G2", mock_base)
        procs.append(G2)
        check(Client(base_g2, "nofrozen").req("GET", f"/view/{snap_a}")[0] == 404,
              "with no FROZEN_VIEW_* variables set, every /view/<token> is a 404 (removing the variable revokes the link)")

        # ------------------------------------------------------------------
        print("\n[9] local mode unchanged", flush=True)
        C, base_c, _ = start_server({}, root / "C", "C", mock_base)
        procs.append(C)
        loc = Client(base_c, "local")
        s, _, h = loc.get("/api/health")
        check(s == 200 and h == {"ok": True, "mode": "local"}, f"local /api/health -> {h}")
        s, _, st = loc.get("/api/auth/status")
        check(st["hostedMode"] is False and loc.cookie is None, "local mode: hostedMode false, no session cookie")
        s, _, r = loc.post("/api/auth/config", {"client_id": CLIENT_ID, "env": "beta"})
        check(s == 200 and r["configured"], "local App Key form still works")
        s, _, md = loc.get("/api/map-data")
        s2, _, md2 = loc.get("/data/ancestry_map_data.json")
        check(s == 200 and s2 == 200 and md == md2, "/api/map-data == data/ancestry_map_data.json in local mode")
        s, _, body = loc.get("/terms")
        check(s == 200 and "Terms of Service" in body, "/terms works in local mode too")
        s, _, r = loc.post("/api/session/clear", {})
        check(s == 404, "session clear is hosted-only (local map is the owner's)")
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        mock.shutdown()
        shutil.rmtree(root, ignore_errors=True)

    passed = sum(1 for ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())

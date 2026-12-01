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
        ia, ib = ids_in(ma), ids_in(mb)
        check(len(ia) == 15 and all(i.startswith("A") for i in ia), f"Alice's map: 15 of her own people ({len(ia)})")
        check(len(ib) == 15 and all(i.startswith("B") for i in ib), f"Bob's map: 15 of his own people ({len(ib)})")
        check(not (ia & ib), "no person appears in both maps")
        check(USERS["alice"]["personId"] not in ib, "Bob never sees Alice's living starting person")
        check(mc.get("isExampleData") is True, "Carol still sees the sample map")
        _, _, sta = alice.get("/api/status")
        check(sta["dataset"]["rootNames"] != mb["meta"].get("rootNames"), "status dataset is per-visitor")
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
        check(ids_in(ma2) == ia, "Alice's map unchanged by Carol's upload")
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
        check(s == 202 and fd["state"] == "done" and md["meta"]["personCount"] == 3, f"JSON upload, 2 generations -> 3 people ({md['meta'].get('personCount')})")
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
        check(sb2["authenticated"] and ids_in(mb2) == ib, "Bob stays signed in with his map")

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
        print("\n[8] local mode unchanged", flush=True)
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

#!/usr/bin/env python3
"""End-to-end test: mock FamilySearch OAuth + GEDCOM X API  <->  serve_map.py.

    python3 scripts/test_oauth_and_gedcomx.py

Pure stdlib.  Spins up
  * a mock FamilySearch server (authorization page, token endpoint with PKCE S256
    verification, /platform/users/current, /platform/tree/ancestry, /platform/tree/persons)
  * scripts/serve_map.py on a spare port, pointed at the mock with env overrides and
    a temporary data directory (the real caches and loaded map are never touched),
and checks PKCE, state/CSRF validation, login -> callback -> status, GEDCOM X parsing,
POST /api/build map generation, >8-generation stitching, per-user cache isolation,
token-expiry handling and logout cleanup.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import os
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

import familysearch_oauth as fso  # noqa: E402

CLIENT_ID = "a02TEST000MOCKKEY"
PLACES = [
    "Salt Lake City, Salt Lake, Utah, United States",
    "Provo, Utah, Utah, United States",
    "Ogden, Weber, Utah, United States",
    "Des Moines, Polk, Iowa, United States",
    "Chicago, Cook, Illinois, United States",
    "Philadelphia, Philadelphia, Pennsylvania, United States",
    "Manchester, Lancashire, England",
    "Oslo, Norway",
    "Stockholm, Sweden",
    "Dublin, Ireland",
]
BURIALS = [
    "Salt Lake City Cemetery, Salt Lake City, Salt Lake, Utah, United States",
    "Provo City Cemetery, Provo, Utah, United States",
    "Ogden City Cemetery, Ogden, Weber, Utah, United States",
    "Woodland Cemetery, Des Moines, Polk, Iowa, United States",
]


def b36(n: int) -> str:
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    out = ""
    while True:
        n, r = divmod(n, 36)
        out = chars[r] + out
        if n == 0:
            return out


def pid_for(prefix: str, n: int) -> str:
    return f"{prefix}{b36(n).rjust(3, '0')}-TST"


def make_tree(prefix: str, generations: int, given: str) -> dict[str, dict]:
    """Ahnentafel tree: n=1 is the (living) user, 2n father, 2n+1 mother."""
    tree = {}
    for n in range(1, 2 ** generations):
        depth = n.bit_length() - 1
        living = n == 1
        birth = 1990 - 28 * depth + (n % 5)
        person = {
            "n": n,
            "id": pid_for(prefix, n),
            "name": f"{given} {prefix}{n}" if n > 1 else f"{given} Root",
            "sex": "F" if (n % 2 and n > 1) else "M",
            "living": living,
            "birth": (f"{3 + n % 20} March {birth}", PLACES[n % len(PLACES)]),
        }
        if not living:
            person["death"] = (f"1{n % 9} June {birth + 70}", PLACES[(n + 3) % len(PLACES)])
            person["burial"] = (f"2{n % 7} June {birth + 70}", BURIALS[n % len(BURIALS)])
        tree[person["id"]] = person
    return tree


TREES = {
    "alice": make_tree("A", 10, "Alice"),  # 10 generations: exercises stitching
    "bob": make_tree("B", 4, "Bob"),
}
USERS = {
    "alice": {"id": "cis.user.MOCK-ALICE", "displayName": "Alice Example", "personId": pid_for("A", 1)},
    "bob": {"id": "cis.user.MOCK-BOB", "displayName": "Bob Example", "personId": pid_for("B", 1)},
}
ALL_PEOPLE = {pid: p for tree in TREES.values() for pid, p in tree.items()}


class Mock:
    next_login = "alice"
    codes: dict[str, dict] = {}
    tokens: dict[str, str] = {}
    ancestry_calls = 0
    token_requests: list[dict] = []
    authorize_requests: list[dict] = []


def gx_person(p: dict, ahnen: int | None) -> dict:
    facts = []
    for kind, uri in (("birth", "Birth"), ("death", "Death"), ("burial", "Burial")):
        if p.get(kind):
            date, place = p[kind]
            facts.append({
                "type": f"http://gedcomx.org/{uri}",
                "date": {"original": date, "normalized": [{"value": date}]},
                # Every third person's places were never standardized (Place Health test data).
                "place": {"original": place, **({"normalized": [{"value": place}]} if p["n"] % 3 else {})},
                "primary": True,
            })
    out = {
        "id": p["id"],
        "living": p["living"],
        "gender": {"type": "http://gedcomx.org/" + ("Male" if p["sex"] == "M" else "Female")},
        "names": [{"nameForms": [{"fullText": p["name"]}]}],
        "facts": facts,
        "display": {"name": p["name"], "gender": "Male" if p["sex"] == "M" else "Female"},
    }
    if ahnen is not None:
        out["display"]["ascendancyNumber"] = str(ahnen)
    return out


def visible(user: str, pid: str) -> bool:
    p = ALL_PEOPLE.get(pid)
    if not p:
        return False
    if p["living"]:
        return pid in TREES[user]  # living people are private to their own tree
    return True


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence
        pass

    def _json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/x-fs-v1+json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _user(self):
        auth = self.headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            return None
        return Mock.tokens.get(auth[7:])

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        if url.path == fso.AUTHORIZE_PATH:
            Mock.authorize_requests.append(q)
            problems = []
            if q.get("client_id") != CLIENT_ID:
                problems.append("client_id")
            if q.get("response_type") != "code":
                problems.append("response_type")
            if q.get("code_challenge_method") != "S256" or len(q.get("code_challenge", "")) != 43:
                problems.append("pkce")
            if not q.get("state"):
                problems.append("state")
            if not q.get("redirect_uri", "").endswith("/api/auth/callback"):
                problems.append("redirect_uri")
            if problems:
                self._json({"error": "invalid_request", "problems": problems}, 400)
                return
            code = secrets.token_hex(8)
            Mock.codes[code] = {
                "user": Mock.next_login, "challenge": q["code_challenge"],
                "redirect_uri": q["redirect_uri"], "used": False, "created": time.time(),
            }
            target = q["redirect_uri"] + "?" + urllib.parse.urlencode({"code": code, "state": q["state"]})
            self.send_response(302)
            self.send_header("Location", target)
            self.end_headers()
            return
        user = self._user()
        if url.path.startswith("/platform/") and not user:
            self._json({"errors": [{"code": 401, "message": "Unauthorized"}]}, 401)
            return
        if url.path == "/platform/users/current":
            self._json({"users": [USERS[user]]})
        elif url.path == "/platform/tree/ancestry":
            Mock.ancestry_calls += 1
            root = q.get("person")
            gens = int(q.get("generations", 3))
            if gens < 1 or gens > 8:
                self._json({"errors": [{"message": "generations must be 1-8"}]}, 400)
                return
            if not visible(user, root):
                self._json({"errors": [{"code": 403, "message": "Forbidden"}]}, 403)
                return
            persons = []
            start = ALL_PEOPLE[root]
            prefix = root[0]
            tree = next(t for t in TREES.values() if root in t)
            for rel in range(1, 2 ** gens):
                depth = rel.bit_length() - 1
                absolute = (start["n"] << depth) + (rel - (1 << depth))
                pid = pid_for(prefix, absolute)
                if pid in tree and visible(user, pid):
                    persons.append(gx_person(tree[pid], rel))
            self._json({"persons": persons})
        elif url.path.startswith("/platform/tree/persons/"):
            pid = url.path.rsplit("/", 1)[-1]
            if not visible(user, pid):
                self._json({"errors": [{"message": "Not found"}]}, 404)
                return
            self._json({"persons": [gx_person(ALL_PEOPLE[pid], None)]})
        else:
            self._json({"errors": [{"message": "unknown"}]}, 404)

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        form = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(length).decode()).items()}
        if url.path != fso.TOKEN_PATH:
            self._json({"error": "not_found"}, 404)
            return
        Mock.token_requests.append({k: ("<present>" if k in ("code", "code_verifier") else v) for k, v in form.items()})
        entry = Mock.codes.get(form.get("code", ""))
        verifier = form.get("code_verifier", "")
        if (
            form.get("grant_type") != "authorization_code" or form.get("client_id") != CLIENT_ID
            or not entry or entry["used"] or entry["redirect_uri"] != form.get("redirect_uri")
        ):
            self._json({"error": "invalid_grant", "error_description": "bad code/client/redirect"}, 400)
            return
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        if challenge != entry["challenge"]:
            self._json({"error": "invalid_grant", "error_description": "PKCE verification failed"}, 400)
            return
        entry["used"] = True
        token = "tok_" + entry["user"] + "_" + secrets.token_hex(12)
        Mock.tokens[token] = entry["user"]
        self._json({"access_token": token, "token_type": "Bearer", "id_token": "mock.jwt.token"})


# --------------------------------------------------------------------- client


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def http(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    hdrs = {"Content-Type": "application/json"} if isinstance(body, (dict, list)) else {}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        resp = OPENER.open(req, timeout=60)
        status, rheaders, raw = resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        status, rheaders, raw = exc.code, exc.headers, exc.read()
    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        payload = raw.decode("utf-8", "replace")
    return status, rheaders, payload


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


RESULTS: list[tuple[bool, str]] = []


def check(cond: bool, label: str) -> None:
    RESULTS.append((bool(cond), label))
    print(("  PASS  " if cond else "  FAIL  ") + label, flush=True)


def wait_build(base: str, timeout: float = 120) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        _, _, st = http("GET", base + "/api/status")
        if st["state"] in ("done", "error"):
            return st
        time.sleep(0.4)
    raise TimeoutError("build did not finish")


def login(base: str, user: str) -> tuple[int, str]:
    Mock.next_login = user
    status, headers, _ = http("GET", base + "/api/auth/login")
    auth_url = headers.get("Location", "")
    status2, headers2, _ = http("GET", auth_url)
    callback = headers2.get("Location", "")
    status3, headers3, _ = http("GET", callback)
    return status3, headers3.get("Location", "")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="ancestry-map-test-"))
    mock_port, app_port = free_port(), free_port()
    mock = ThreadingHTTPServer(("127.0.0.1", mock_port), MockHandler)
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    mock_base = f"http://127.0.0.1:{mock_port}"
    base = f"http://127.0.0.1:{app_port}"

    (tmp / "data").mkdir()
    shutil.copy(PROJECT_ROOT / "data" / "geocode_cache.json", tmp / "geocode_cache.json")
    env = dict(os.environ)
    for key in ("FAMILYSEARCH_CLIENT_ID", "FAMILYSEARCH_ACCESS_TOKEN", "FAMILYSEARCH_ENV", "FAMILYSEARCH_REDIRECT_URI"):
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
    })
    log_path = tmp / "server.log"
    server = subprocess.Popen(
        [sys.executable, str(SCRIPT_DIR / "serve_map.py"), "--port", str(app_port)],
        cwd=str(PROJECT_ROOT), env=env, stdout=open(log_path, "w"), stderr=subprocess.STDOUT,
    )
    issued_tokens: list[str] = []
    try:
        for _ in range(100):
            try:
                http("GET", base + "/api/status")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.1)

        print("\n[1] PKCE S256 + state", flush=True)
        verifier = fso.make_code_verifier()
        check(43 <= len(verifier) <= 128 and set(verifier) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"),
              "code_verifier is 43-128 chars of the RFC 7636 alphabet")
        check(fso.code_challenge_s256("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
              "S256 challenge matches the RFC 7636 Appendix B test vector")
        pending = fso.PendingLogins()
        cfg = {"client_id": CLIENT_ID, "redirect_uri": "http://127.0.0.1:1/api/auth/callback",
               "auth_base": mock_base, "api_base": mock_base, "scope": "openid", "env": "beta"}
        url, state = pending.create(cfg)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        check(q["code_challenge_method"] == "S256" and q["state"] == state and q["response_type"] == "code"
              and q["scope"] == "openid", "authorization URL carries S256 challenge, state, response_type=code, scope=openid")
        check(pending.pop("forged-state") is None, "unknown state is rejected")
        entry = pending.pop(state)
        check(entry is not None and fso.code_challenge_s256(entry["verifier"]) == q["code_challenge"],
              "state maps to the verifier whose S256 hash was sent")
        check(pending.pop(state) is None, "state is single-use")

        print("\n[2] login -> callback -> status", flush=True)
        _, _, st = http("GET", base + "/api/auth/status")
        check(st["configured"] is False and st["authenticated"] is False and st["browserFallbackAvailable"] is False,
              "fresh install: not configured, not signed in, no browser fallback")
        check(st["redirectUri"] == f"http://127.0.0.1:{app_port}/api/auth/callback", "default redirect URI uses 127.0.0.1")
        s, h, _ = http("GET", base + "/api/auth/login")
        check(s == 302 and "auth_error" in h.get("Location", ""), "login without an App Key redirects back with a setup hint")
        s, _, r = http("POST", base + "/api/auth/config", b'{"client_id":"x"}', {"Content-Type": "text/plain"})
        check(s == 403, "POST without application/json is rejected (CSRF guard)")
        s, _, r = http("POST", base + "/api/auth/config", {"client_id": CLIENT_ID, "env": "beta"},
                       {"Origin": "https://evil.example"})
        check(s == 403, "cross-origin POST is rejected")
        s, _, r = http("GET", base + "/api/auth/status", headers={"Host": "evil.example:80"})
        check(s == 421, "unexpected Host header is rejected (DNS-rebinding guard)")
        s, _, r = http("POST", base + "/api/auth/config", {"client_id": "bad key!", "env": "beta"})
        check(s == 400, "invalid App Key is rejected")
        s, _, r = http("POST", base + "/api/auth/config", {"client_id": CLIENT_ID, "env": "beta"})
        check(s == 200 and r["configured"] and r["env"] == "beta", "POST /api/auth/config saves the App Key")
        mode = stat.S_IMODE(os.stat(tmp / "config.json").st_mode)
        check(mode == 0o600, f"config.json permissions are 0600 (got {oct(mode)})")

        s, h, _ = http("GET", base + "/api/auth/login")
        loc = h.get("Location", "")
        aq = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(loc).query).items()}
        check(s == 302 and loc.startswith(mock_base + fso.AUTHORIZE_PATH), "GET /api/auth/login redirects to the FamilySearch authorization endpoint")
        check(aq.get("client_id") == CLIENT_ID and aq.get("code_challenge_method") == "S256" and aq.get("state"),
              "redirect has client_id, S256 code_challenge and state")
        # forged state on the callback
        s, h, _ = http("GET", base + "/api/auth/callback?" + urllib.parse.urlencode({"code": "abc", "state": "forged"}))
        check(s == 302 and "auth_error" in h.get("Location", ""), "callback with a forged state is refused")
        s, h, _ = http("GET", base + "/api/auth/callback?error=access_denied&error_description=User+declined")
        check("auth_error" in h.get("Location", "") and "declined" in urllib.parse.unquote(h.get("Location", "")),
              "user-declined consent is reported")
        # complete the real flow started above
        Mock.next_login = "alice"
        s2, h2, _ = http("GET", loc)
        callback = h2.get("Location", "")
        s3, h3, _ = http("GET", callback)
        check(s3 == 302 and h3.get("Location") == "/?auth=ok", "callback exchanges code + verifier and redirects to /?auth=ok")
        last_token_req = Mock.token_requests[-1]
        check(last_token_req.get("code_verifier") == "<present>" and last_token_req.get("grant_type") == "authorization_code",
              "token request sent grant_type=authorization_code with code_verifier")
        s4, h4, _ = http("GET", callback)
        check("auth_error" in h4.get("Location", ""), "replaying the same callback (code/state) fails")
        _, _, st = http("GET", base + "/api/auth/status")
        check(st["authenticated"] and st["user"]["displayName"] == "Alice Example" and st["user"]["personId"] == pid_for("A", 1),
              "status shows the signed-in user and their own personId")
        check("access_token" not in json.dumps(st) and not any(t in json.dumps(st) for t in Mock.tokens),
              "status never exposes the token")
        sess_file = tmp / "home" / "session.json"
        check(sess_file.exists() and stat.S_IMODE(os.stat(sess_file).st_mode) == 0o600, "session.json saved with 0600 permissions")
        issued_tokens = list(Mock.tokens)

        print("\n[3] GEDCOM X parsing + POST /api/build", flush=True)
        token = next(t for t, u in Mock.tokens.items() if u == "alice")
        records = fso.fetch_ancestry_gedcomx([pid_for("A", 1)], 3, token, mock_base)
        root = records[pid_for("A", 1)]
        check(len(records) == 7, f"ancestry(generations=3) -> 7 people (got {len(records)})")
        check(root["father_id"] == pid_for("A", 2) and root["mother_id"] == pid_for("A", 3)
              and root["father_name"] == "Alice A2", "Ahnentafel numbers become father/mother links")
        gp = records[pid_for("A", 4)]
        check(gp["birth_place"] == PLACES[4 % len(PLACES)] and gp["death_date"] and gp["burial_place"] == BURIALS[0] and gp["sex"] == "M",
              "birth / death / burial facts parsed")
        check(root["living"] is True and root["death_date"] is None, "living starting person has no death facts")
        check(records[pid_for("A", 6)]["parentsKnown"] is False and root["parentsKnown"] is True,
              "frontier people are marked parentsKnown=False")
        rel_payload = {
            "persons": [gx_person(ALL_PEOPLE[pid_for("B", 1)], None), gx_person(ALL_PEOPLE[pid_for("B", 2)], None),
                        gx_person(ALL_PEOPLE[pid_for("B", 3)], None)],
            "childAndParentsRelationships": [{"parent1": {"resourceId": pid_for("B", 2)},
                                              "parent2": {"resourceId": pid_for("B", 3)},
                                              "child": {"resourceId": pid_for("B", 1)}}],
        }
        recs, _, _ = fso.parse_ancestry(rel_payload)
        check(recs[pid_for("B", 1)]["father_id"] == pid_for("B", 2) and recs[pid_for("B", 1)]["mother_id"] == pid_for("B", 3),
              "childAndParentsRelationships also produce parent links")
        Mock.ancestry_calls = 0
        deep = fso.fetch_ancestry_gedcomx([pid_for("A", 1)], 10, token, mock_base)
        check(len(deep) == 1023, f"10 generations stitched from 8-generation requests -> 1023 people (got {len(deep)})")
        check(Mock.ancestry_calls == 1 + 128, f"stitching used 1 + 128 frontier requests (got {Mock.ancestry_calls})")
        p128 = deep[pid_for("A", 128)]
        check(p128["father_id"] == pid_for("A", 256) and p128["parentsKnown"], "links across the 8-generation boundary are filled in")

        s, _, r = http("POST", base + "/api/build", {"ids": [pid_for("A", 1)], "generations": 4})
        check(s == 202 and r["source"] == "oauth", "POST /api/build (signed in) starts an OAuth build")
        st = wait_build(base)
        out_on = json.loads((tmp / "out" / "ancestry_map_data.json").read_text())
        anc = [p for p in out_on["people"] if p.get("isRootAnchor")]
        anc_m = [m for m in out_on["markers"] if m.get("anchor")]
        check(st["state"] == "done" and len(anc) == 1 and anc[0]["name"] == "You" and anc[0].get("fsftid") is None
              and len(anc_m) == 1 and anc_m[0]["kind"] == "birth" and out_on["meta"].get("rootAnchor") is True
              and out_on["meta"]["livingExcludedCount"] == 0 and out_on["meta"]["personCount"] == 14
              and "Alice Root" not in json.dumps(out_on),
              "default FamilySearch build: living root shown only as the 'You (birthplace)' star (no name, ID or death)")
        check(out_on.get("branches") and all(p.get("branchIds") for p in out_on["people"]),
              f"FamilySearch map is tagged with family lines ({[(b['id'], b['count']) for b in out_on.get('branches') or []]})")
        s, _, r = http("POST", base + "/api/build", {"ids": [pid_for("A", 1)], "generations": 4, "includeRootBirthplace": False})
        check(s == 202, "includeRootBirthplace=false build starts")
        st = wait_build(base)
        check(st["state"] == "done", f"build finished: {st['message']}")
        out = json.loads((tmp / "out" / "ancestry_map_data.json").read_text())
        meta = out["meta"]
        check(meta["personCount"] == 14 and meta["dataSource"] == "oauth" and out["isExampleData"] is False,
              f"map JSON: 14 deceased ancestors (living root left out), dataSource=oauth (got {meta['personCount']}, {meta.get('dataSource')})")
        root_pid = pid_for("A", 1)
        check(meta.get("livingExcludedCount") == 1 and meta.get("rootIsLiving") is True
              and meta["rootNames"] == ["a living person (private)"] and meta["generationScheme"] == "starting_person",
              "FamilySearch living=true root excluded: livingExcludedCount=1, name hidden")
        check(all(p["id"] != root_pid for p in out["people"])
              and all(m["personId"] != root_pid for m in out["markers"])
              and all(root_pid not in (e.get("personId"), e.get("childId"), e.get("parentId")) for e in out["edges"]),
              "living root has no person record, marker or line (birthplace stays private)")
        check(any(p["id"] == pid_for("A", 2) for p in out["people"]) and any(m["personId"] == pid_for("A", 4) for m in out["markers"]),
              "the living root's deceased parents and grandparents are still mapped")
        kinds = {(m["kind"]) for m in out["markers"]}
        check(len(out["markers"]) >= 14 and kinds == {"birth"}, f"birthplace markers only, no burial/death pins ({len(out['markers'])})")
        ph = out.get("placeHealth") or {}
        fs_unstd = [i for i in ph.get("issues", []) if i["category"] == "unstandardized"]
        check(fs_unstd and all(i["editUrl"] == f"https://www.familysearch.org/tree/person/details/{i['fsId']}" for i in fs_unstd)
              and any("FamilySearch has no standardized place" in i["hint"] for i in fs_unstd)
              and ph["counts"]["total"] == len(ph["issues"]),
              f"placeHealth flags places without place.normalized, with Fix on FamilySearch links ({ph.get('counts')})")
        standalone = (tmp / "out" / "standalone.html").read_text()
        leaks = [m.start() for m in re.finditer("Alice Root", standalone)]
        check(not leaks and f'"personId": "{root_pid}"' not in standalone and f'"id": "{root_pid}"' not in standalone,
              f"standalone HTML export never contains the living root's name or records ({len(leaks)} name hits)")
        check(any(e["kind"] == "lineage" for e in out["edges"]) and not any(e["kind"] == "life" for e in out["edges"]),
              "parent lines generated, no life paths")
        labels = {p["generationLabel"] for p in out["people"]}
        check(labels == {"Parents", "Grandparents", "Great-grandparents"}, f"generation labels {sorted(labels)}")
        check((tmp / "out" / "standalone.html").exists(), "standalone HTML regenerated")
        alice_key = fso.user_cache_key("beta", USERS["alice"]["id"])
        alice_cache = tmp / "data" / f"cache_{alice_key}.json"
        check(alice_cache.exists() and stat.S_IMODE(os.stat(alice_cache).st_mode) == 0o600,
              "Alice's private cache data/cache_<hash>.json exists (0600)")
        check(not (tmp / "data" / "person_cache.json").exists(), "OAuth builds never write the shared browser cache")
        # cached rebuild deeper than cache -> fetches frontier only
        Mock.ancestry_calls = 0
        http("POST", base + "/api/build", {"ids": [pid_for("A", 1)], "generations": 4})
        st = wait_build(base)
        check(st["state"] == "done" and Mock.ancestry_calls == 0, "rebuilding the same map is served from Alice's cache (0 API calls)")
        http("POST", base + "/api/build", {"ids": [pid_for("A", 1)], "generations": 5})
        st = wait_build(base)
        out5 = json.loads((tmp / "out" / "ancestry_map_data.json").read_text())
        check(st["state"] == "done" and out5["meta"]["personCount"] == 30, f"deeper build (5 gens) -> 30 deceased people (got {out5['meta']['personCount']})")

        print("\n[4] per-user isolation, expiry and logout", flush=True)
        s, _, r = http("POST", base + "/api/auth/logout", {})
        check(s == 200 and r["authenticated"] is False and not sess_file.exists(), "logout clears the session and deletes session.json")
        s, _, r = http("POST", base + "/api/build", {"ids": [pid_for("A", 1)], "generations": 2})
        check(s == 401 and r.get("authRequired"), "build while signed out (no browser fallback) -> 401 authRequired")
        s, loc = login(base, "bob")
        _, _, st = http("GET", base + "/api/auth/status")
        check(loc == "/?auth=ok" and st["user"]["displayName"] == "Bob Example", "second user (Bob) signs in")
        http("POST", base + "/api/build", {"ids": [pid_for("B", 1)], "generations": 3})
        st = wait_build(base)
        bob_key = fso.user_cache_key("beta", USERS["bob"]["id"])
        bob_cache = tmp / "data" / f"cache_{bob_key}.json"
        bob_people = json.loads(bob_cache.read_text())["people"] if bob_cache.exists() else {}
        check(st["state"] == "done" and bob_key != alice_key and bob_cache.exists(), "Bob gets his own cache file")
        check(pid_for("A", 1) not in bob_people and all(k.startswith("B") for k in bob_people),
              "Bob's cache holds none of Alice's records")
        http("POST", base + "/api/build", {"ids": [pid_for("A", 1)], "generations": 2})
        st = wait_build(base)
        check(st["state"] == "error" and "denied" in st["message"].lower(),
              f"Bob cannot read Alice's living (private) person, even though Alice's cache has it: {st['message']}")
        # token revoked server-side -> build reports authRequired and the session is dropped
        for t, u in list(Mock.tokens.items()):
            if u == "bob":
                del Mock.tokens[t]
        http("POST", base + "/api/build", {"ids": [pid_for("B", 2)], "generations": 2, "refresh": True})
        st = wait_build(base)
        _, _, ast = http("GET", base + "/api/auth/status")
        check(st["state"] == "error" and st["authRequired"] and ast["authenticated"] is False,
              "expired/revoked token -> authRequired and session cleared")
        login(base, "bob")
        s, _, r = http("POST", base + "/api/auth/logout", {"forgetData": True})
        check(r.get("forgotData") and not bob_cache.exists() and alice_cache.exists(),
              "logout with forgetData deletes only that user's cache")

        print("\n[5] secrets hygiene", flush=True)
        all_tokens = list(Mock.tokens) + issued_tokens
        files = [log_path, tmp / "config.json", tmp / "out" / "ancestry_map_data.json", tmp / "out" / "standalone.html",
                 alice_cache]
        leaked = [str(f) for f in files if f.exists() and any(t in f.read_text(errors="ignore") for t in all_tokens)]
        check(not leaked, f"no access token in server log, config, map JSON, standalone HTML or caches {leaked or ''}")
        check("code=" not in log_path.read_text(), "server log redacts OAuth callback codes")
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
        mock.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Launch funnel tests: landing page, anonymous events, stats page, Meta Pixel/CAPI gating,
UTM capture, mobile hand-off, checkout fallback, no $39, privacy text.

    python3 scripts/test_launch_funnel.py

No network: Meta's API is mocked, servers run on 127.0.0.1 with temporary data dirs.
"""
from __future__ import annotations

import base64
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

import build_ancestry_map as bam  # noqa: E402
import lc_events as ev  # noqa: E402
import rmtree_fixture  # noqa: E402
import serve_map  # noqa: E402
from test_hosted_mode import Client, start_server  # noqa: E402

RESULTS: list[tuple[bool, str]] = []
ISOLATE = {"POSTER_PREVIEW_UNLOCK_CODE": "", "POSTER_CHECKOUT_PROVIDER": "", "STRIPE_SECRET_KEY": "",
           "STRIPE_PRICE_ID": "", "PADDLE_API_KEY": "", "PADDLE_PRICE_ID": "", "META_PIXEL_ID": "",
           "META_CAPI_ACCESS_TOKEN": "", "GOATCOUNTER_CODE": "", "PLAUSIBLE_DOMAIN": "", "EVENT_STATS_KEY": "",
           "GEOAPIFY_API_KEY": "", "GEOAPIFY_TILE_KEY": ""}
SID = "a1b2c3d4e5f6a1b2c3d4e5f6"
CLAIM = "Your file is processed, then deleted immediately; we never keep a copy."


def upload_leftovers() -> set[Path]:
    tmpd = Path(tempfile.gettempdir())
    return (set(tmpd.glob("lc-upload-*")) | set(tmpd.glob("ancestry-visitor-*/upload*")) | set(tmpd.glob("ancestry-gedcom-*"))
            | set(tmpd.glob("lc-rmtree-*.rmtree")))


def check(ok: bool, label: str) -> None:
    RESULTS.append((bool(ok), label))
    print(("  PASS  " if ok else "  FAIL  ") + label, flush=True)


def rejects(payload: object) -> bool:
    try:
        ev.validate(payload)
    except ev.EventError:
        return True
    return False


def test_validation() -> None:
    print("\n[1] event allow-list and PII rejection", flush=True)
    good = ev.validate({"event": "yes_tap", "sid": SID, "eid": "e" * 24, "page": "/", "ref": "Facebook.com",
                        "utm": {"utm_source": "facebook", "utm_campaign": "where-born_v1", "fbclid": "IwAR0abc_DEF-1"}})
    check(good["event"] == "yes_tap" and good["ref"] == "facebook.com" and good["utm"]["fbclid"] == "IwAR0abc_DEF-1",
          "valid event with UTM + fbclid + referrer host is accepted")
    check(all(ev.validate({"event": e, "sid": SID})["event"] == e for e in ev.ALLOWED_EVENTS),
          "every allow-listed event is accepted: " + ", ".join(ev.ALLOWED_EVENTS))
    check(set(ev.ALLOWED_EVENTS) == {"landing_view", "yes_tap", "sample_played", "upload_started", "upload_completed",
                                     "poster_preview", "poster_19_click", "purchase", "handoff_email_click"},
          "allow-list is exactly the launch funnel + handoff_email_click")
    check(rejects({"event": "page_view", "sid": SID}) and rejects({"event": "purchase_39", "sid": SID}), "unknown events rejected")
    for field in ("name", "email", "place", "birthPlace", "date", "ip", "person", "tree", "phone", "userAgent"):
        check(rejects({"event": "yes_tap", "sid": SID, field: "x"}), f"extra field '{field}' rejected")
    check(rejects({"event": "yes_tap", "sid": SID, "utm": {"utm_source": "a@b.com"}}), "email-looking UTM value rejected")
    check(rejects({"event": "yes_tap", "sid": SID, "utm": {"name": "Jane"}}), "non-UTM key inside utm rejected")
    check(rejects({"event": "yes_tap", "sid": SID, "utm": {"utm_source": {"x": 1}}}), "nested UTM value rejected")
    check(rejects({"event": "yes_tap", "sid": SID, "ref": "https://facebook.com/some/path?x=1"}), "full referrer URL rejected (host only)")
    check(rejects({"event": "yes_tap", "sid": "short"}) and rejects({"event": "yes_tap"}), "sid must be a random id")
    check(rejects({"event": "upload_completed", "sid": SID, "count": 37}) and
          ev.validate({"event": "upload_completed", "sid": SID, "count": "25-49"})["count"] == "25-49",
          "count only as a coarse bucket")
    check(ev.validate({"event": "landing_view", "sid": SID, "page": "/view/abcDEF123456789"})["page"] == "/view",
          "share tokens never recorded in page")
    check(rejects({"event": "yes_tap", "sid": SID, "page": "/?q=Jane Doe"}), "page with a query string rejected")
    check(rejects(["yes_tap"]) and rejects("yes_tap"), "non-object bodies rejected")
    check([ev.count_bucket(n) for n in (3, 30, 60, 300)] == ["1-24", "25-49", "50-99", "100+"], "count buckets")
    ua = {"iphone": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148",
          "android": "Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36",
          "tablet": "Mozilla/5.0 (Linux; Android 13; SM-X200) AppleWebKit/537.36 Chrome/120 Safari/537.36",
          "ipad": "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X)",
          "desk": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120 Safari/537.36"}
    check([ev.device_from_ua(ua[k]) for k in ("iphone", "android", "tablet", "ipad", "desk")]
          == ["mobile", "mobile", "tablet", "tablet", "desktop"] and ev.device_from_ua(None) == "desktop",
          "device bucket from User-Agent (mobile/tablet/desktop)")


def test_limiter_stats_and_recorder() -> None:
    print("\n[2] rate limit (no IPs kept), counters, stdout lines", flush=True)
    rl = ev.RateLimiter(per_client=3, global_cap=100)
    seq = [rl.allow("203.0.113.9", now=1.0 + i * 0.1) for i in range(5)]
    check(seq == [True, True, True, False, False] and rl.allow("198.51.100.1", now=2.0), "per-client limit, other clients unaffected")
    check(rl.allow("203.0.113.9", now=70.0), "window slides after a minute")
    check("203.0.113.9" not in repr(rl._hits) and all(len(k) == 16 for k in rl._hits), "limiter keeps salted hashes, never raw IPs")

    out = io.StringIO()
    sent: list = []
    rec = ev.EventRecorder(env={}, out=out, sender=lambda b, c: sent.append(b), threaded=False)
    line = rec.record({"event": "landing_view", "sid": SID, "utm": {"utm_source": "facebook", "utm_campaign": "c1"}},
                      user_agent="Mozilla/5.0 (iPhone) Mobile", client_ip="203.0.113.9", base_url="https://x.example")
    rec.record({"event": "yes_tap", "sid": SID}, user_agent="Mozilla/5.0 (Windows NT 10.0)", client_ip="203.0.113.9")
    logged = [json.loads(x) for x in out.getvalue().splitlines()]
    check(len(logged) == 2 and logged[0]["type"] == "lc_event" and logged[0]["device"] == "mobile"
          and logged[0]["utm"]["utm_campaign"] == "c1" and line["event"] == "landing_view", "one structured JSON line per event")
    check("203.0.113.9" not in out.getvalue() and "iPhone" not in out.getvalue() and "Windows" not in out.getvalue(),
          "stdout lines contain no IP address and no raw User-Agent")
    check(not sent, "no Meta CAPI call when META_* env is unset")
    snap = rec.stats.snapshot()
    check(snap["daily"][0]["landing_view"] == 1 and snap["daily"][0]["yes_tap"] == 1
          and any(r["source_campaign"] == "facebook / c1" and r["landing_view"] == 1 for r in snap["bySourceCampaign"])
          and {r["device"] for r in snap["byDevice"]} == {"mobile", "desktop"}, "daily totals + source/campaign + device breakdowns")
    page = ev.stats_html(snap)
    check(all(lbl in page for lbl in ("Daily totals", "By source / campaign", "By device", "$19 click", "Email handoff", "noindex"))
          and page.index("Landing") < page.index("Yes tap") < page.index("Sample played") < page.index("Upload started")
          < page.index("Upload done") < page.index("Poster preview") < page.index("$19 click") < page.index("Purchase"),
          "stats page: funnel columns in order + breakdown tables, noindex")
    check(ev.check_key("s3cret", "s3cret") and not ev.check_key("nope", "s3cret") and not ev.check_key("", ""),
          "stats key: constant-time compare, disabled when unset")


def test_meta() -> None:
    print("\n[3] Meta Pixel / Conversions API gating", flush=True)
    off = ev.tracking_head_html({})
    check("connect.facebook.net" not in off and '"pixel":null' in off and "goatcounter" in off,
          "no Pixel script when META_PIXEL_ID is unset (config only)")
    check("connect.facebook.net" not in ev.tracking_head_html({"META_PIXEL_ID": "123');alert(1);//"}),
          "malformed Pixel ID is ignored (no script injection)")
    on = ev.tracking_head_html({"META_PIXEL_ID": "1234567890123"})
    check("connect.facebook.net/en_US/fbevents.js" in on and "fbq('init','1234567890123')" in on and "PageView" not in on,
          "Pixel base code injected only when META_PIXEL_ID is set (events fire with shared eventIDs)")
    g = ev.tracking_head_html({"GOATCOUNTER_CODE": "lineagecompass", "PLAUSIBLE_DOMAIN": "lineagecompass.com"})
    check("lineagecompass.goatcounter.com/count" in g and 'data-domain="lineagecompass.com"' in g, "GoatCounter / Plausible opt-in via env")
    check("gc.zgo.at" not in ev.tracking_head_html({"GOATCOUNTER_CODE": "<x>"}), "bad GoatCounter code ignored")
    check(not ev.MetaConfig({"META_PIXEL_ID": "1234567890"}).capi_enabled
          and not ev.MetaConfig({"META_CAPI_ACCESS_TOKEN": "tok"}).capi_enabled
          and ev.MetaConfig({"META_PIXEL_ID": "1234567890", "META_CAPI_ACCESS_TOKEN": "tok"}).capi_enabled,
          "CAPI needs BOTH META_PIXEL_ID and META_CAPI_ACCESS_TOKEN")

    clean = ev.validate({"event": "purchase", "sid": SID, "eid": "evt12345abcd", "page": "/",
                         "utm": {"utm_source": "fb", "utm_campaign": "c1", "fbclid": "IwAR0x"}})
    body = ev.capi_payload(clean, base_url="https://lineagecompass.com", client_ip="203.0.113.9",
                           user_agent="UA/1.0", now=1700000000)
    item = body["data"][0]
    check(item["event_name"] == "Purchase" and item["event_id"] == "evt12345abcd" and item["event_time"] == 1700000000
          and item["action_source"] == "website" and item["custom_data"] == {"value": 19.0, "currency": "USD"},
          "CAPI event: name, shared event_id, time, action_source=website, $19 value")
    check(item["event_source_url"] == "https://lineagecompass.com/?utm_source=fb&utm_campaign=c1",
          "event_source_url keeps only UTM params (fbclid and everything else stripped)")
    check(set(item["user_data"]) == {"client_ip_address", "client_user_agent"}
          and not any(k in json.dumps(body) for k in ('"em"', '"ph"', '"fn"', '"ln"', "sid")),
          "user_data is IP + UA only (no hashed email/phone/name, no session id)")

    calls: list = []

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout=0):
        calls.append((req.full_url, urllib.parse.parse_qs(req.data.decode())))
        return Resp()

    cfg = ev.MetaConfig({"META_PIXEL_ID": "1234567890", "META_CAPI_ACCESS_TOKEN": "tok_abc"})
    ok = ev.post_capi(body, cfg, opener=opener)
    url, form = calls[0]
    check(ok and url == "https://graph.facebook.com/v21.0/1234567890/events" and form["access_token"] == ["tok_abc"]
          and json.loads(form["data"][0])[0]["event_name"] == "Purchase", "CAPI POST to the Graph API (mocked)")
    check(not ev.post_capi(body, ev.MetaConfig({}), opener=opener) and len(calls) == 1, "post_capi is a no-op when inactive")

    out = io.StringIO()
    sent: list = []
    rec = ev.EventRecorder(env={"META_PIXEL_ID": "1234567890", "META_CAPI_ACCESS_TOKEN": "tok_abc"}, out=out,
                           sender=lambda b, c: sent.append(b), threaded=False)
    rec.record({"event": "yes_tap", "sid": SID, "eid": "evt12345abcd"}, user_agent="UA", client_ip="203.0.113.9",
               base_url="https://lineagecompass.com")
    check(len(sent) == 1 and sent[0]["data"][0]["event_name"] == "YesTap" and sent[0]["data"][0]["event_id"] == "evt12345abcd"
          and "203.0.113.9" not in out.getvalue() and "tok_abc" not in out.getvalue(),
          "recorder forwards to CAPI when configured; IP/token never logged")


def test_static_and_renders() -> None:
    print("\n[4] landing markup, UTM plumbing, renders", flush=True)
    html = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
    js = (PROJECT_ROOT / "web" / "landing.js").read_text(encoding="utf-8")
    app = (PROJECT_ROOT / "web" / "app.js").read_text(encoding="utf-8")
    check('id="landing"' in html and "Every family should know where they came from." in html
          and "Do you know where your great-great-grandparents were born?" in html
          and "Should every family know where they came from?" in html and 'id="landing-yes"' in html
          and 'id="landing-skip"' in html and "Now see yours" in html, "landing copy, Yes + skip, 'Now see yours'")
    check("<!-- @lc-tracking -->" in html and 'src="landing.js"' in html, "tracking marker + landing script in index.html")
    check("Email me a link to finish on my computer" in html and "data-handoff-copy" in html and "data-handoff-share" in html,
          "mobile hand-off: email / copy / share")
    check("prefers-reduced-motion" in js and "requestAnimationFrame" in js and "Every" not in js.split("POINTS")[1][:20],
          "globe respects prefers-reduced-motion")
    check('credentials: "omit"' in js and "document.cookie" not in js and "sessionStorage" in js and "localStorage" not in js,
          "events: no cookies, sessionStorage only")
    for name in ("upload_started", "upload_completed", "poster_preview", "poster_19_click", "purchase", "sample_played"):
        check(f'lcTrack("{name}"' in app or f"track(\"{name}\"" in js, f"app fires {name}")
    check('track("yes_tap")' in js and 'track("landing_view")' in js and 'track("handoff_email_click")' in js,
          "landing fires landing_view / yes_tap / handoff_email_click")
    check("Checkout opens soon" in app and 'dataset.checkout = checkout.live ? "live" : "soon"' in app,
          "$19 button shows 'Checkout opens soon' while checkout is unconfigured")
    land = (PROJECT_ROOT / "web" / "landing-land.js").read_text(encoding="utf-8")
    check(len(land) < 40_000 and "window.__LC_LAND__=" in land, f"globe outline is small ({len(land) // 1024} KB)")

    sample = {"people": [], "markers": [], "edges": [], "meta": {}, "yearBounds": {"min": 1900, "max": 2000}}
    standalone = bam.render_standalone(sample)
    check('src="landing' not in standalone and "@lc-tracking" not in standalone and "window.__LC_LAND__" not in standalone,
          "standalone download has no landing scripts or tracking hook")
    ro = bam.render_standalone(sample, read_only=True)
    check('id="landing"' not in ro and 'src="landing' not in ro and "lcTrack(" in ro and "window.lcApp" not in ro,
          "frozen read-only render drops landing markup + API (lcTrack stub is a no-op there)")

    node = shutil.which("node")
    if not node:
        check(True, "node not installed: skipped the UTM/track harness")
        return
    harness = r"""
const vm = require('vm'), fs = require('fs');
const store = {}; const posted = [];
const ss = { getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } };
const loc = { pathname: '/', search: '?utm_source=facebook&utm_campaign=where_born&utm_medium=paid&fbclid=IwAR0ab_c&name=Jane', protocol: 'https:', host: 'site.example', origin: 'https://site.example' };
const win = { location: loc, sessionStorage: ss, crypto: require('crypto').webcrypto, matchMedia: () => ({ matches: true }), addEventListener() {} };
const doc = { readyState: 'complete', referrer: 'https://l.facebook.com/l.php?u=secret', getElementById: () => null, querySelectorAll: () => [], addEventListener() {}, body: { classList: { add() {}, remove() {} } } };
const ctx = { window: win, document: doc, navigator: {}, URL, URLSearchParams, Uint8Array, JSON, Math, Date, setTimeout, clearTimeout,
  fetch: (u, o) => { posted.push({ u, o }); return Promise.resolve({}); } };
win.fetch = ctx.fetch;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
win.lcTrack('yes_tap');
loc.search = '';
win.lcTrack('upload_completed', { count: '25-49', name: 'Jane' });
console.log(JSON.stringify({ posted: posted.map(p => ({ u: p.u, cred: p.o.credentials, body: JSON.parse(p.o.body) })), store }));
"""
    res = subprocess.run([node, "-e", harness, str(PROJECT_ROOT / "web" / "landing.js")], capture_output=True, text=True, timeout=30)
    try:
        data = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        check(False, "node UTM harness ran: " + res.stderr[-300:])
        return
    bodies = [p["body"] for p in data["posted"]]
    first = bodies[0] if bodies else {}
    check(len(bodies) == 3 and bodies[0]["event"] == "landing_view" and all(p["u"] == "/api/event" and p["cred"] == "omit" for p in data["posted"]),
          "landing_view on load, then events POST to /api/event without cookies")
    check(first.get("utm") == {"utm_source": "facebook", "utm_campaign": "where_born", "utm_medium": "paid", "fbclid": "IwAR0ab_c"},
          "UTM tags + fbclid captured from the URL (other params ignored)")
    check(first.get("ref") == "l.facebook.com", "referrer reduced to host only")
    check(bodies[-1]["utm"] == first["utm"] and bodies[-1]["count"] == "25-49" and "name" not in bodies[-1],
          "UTMs persist in sessionStorage for later events; only allowed extras sent")
    check(all(set(b) <= ev.ALLOWED_FIELDS for b in bodies) and all(ev.validate(b) for b in bodies),
          "every browser event body passes the server allow-list")
    check(re.fullmatch(r"[0-9a-f]{24}", data["store"].get("lc-sid", "")) is not None, "anonymous random session id in sessionStorage")


def test_upload_temp_files() -> None:
    print("\n[6] uploads: processed, then deleted immediately (every path)", flush=True)
    work = Path(tempfile.mkdtemp(prefix="lc-funnel-fixture-"))
    try:
        rm_bytes = rmtree_fixture.make_rmtree(work / "Testroot Family.rmtree").read_bytes()
        before = upload_leftovers()
        src = serve_map.read_upload_source("rmtree", rm_bytes)
        tree = serve_map.tree_from_source(src, "Testroot Family.rmtree", None, 4, True)
        check(len(src["people"]) >= 9 and tree["meta"]["rootId"] == "@I1@" and not (upload_leftovers() - before),
              "successful .rmtree read: temp copy deleted, records kept in memory only")
        again = serve_map.tree_from_source(src, "Testroot Family.rmtree", "@I3@", 2, True)
        check(again["meta"]["rootId"] == "@I3@" and tree["meta"]["rootId"] == "@I1@",
              "re-rooting works from the in-memory records (no file needed)")
        for label, blob in (("corrupt SQLite", b"SQLite format 3\x00" + b"\x00\xff" * 2000), ("not RootsMagic", b"x" * 100)):
            try:
                serve_map.read_upload_source("rmtree", blob)
                raised = False
            except ValueError:
                raised = True
            check(raised and not (upload_leftovers() - before), f"failed .rmtree read ({label}): temp copy deleted")
        real = serve_map.parse_rmtree.read_rmtree_source

        def boom(path):
            assert Path(path).exists()
            raise RuntimeError("simulated crash / timeout")
        serve_map.parse_rmtree.read_rmtree_source = boom
        try:
            serve_map.read_upload_source("rmtree", rm_bytes)
        except RuntimeError:
            pass
        finally:
            serve_map.parse_rmtree.read_rmtree_source = real
        check(not (upload_leftovers() - before), "unexpected exception mid-read: temp copy still deleted (finally)")
        g = serve_map.read_upload_source("gedcom", "0 HEAD\n0 @I1@ INDI\n1 NAME A /B/\n0 TRLR\n")
        check(g["format"] == "gedcom" and not (upload_leftovers() - before), "GEDCOM parsed in memory (no file written)")
        line = "  Geocoder error [geoapify] for 'Springfield, Illinois': HTTP 503"
        check(serve_map.redact_places(line) == "  Geocoder error [geoapify] for [place]: HTTP 503",
              "geocoder diagnostics in logs have the place text redacted")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def basic(pw: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"x:{pw}".encode()).decode()}


def test_server(tmp: Path) -> None:
    print("\n[5] hosted server: /, /api/event, /stats, privacy, no $39, checkout fallback", flush=True)
    procs = []
    try:
        A, base, log = start_server({**ISOLATE, "HOSTED_MODE": "true", "EVENT_STATS_KEY": "launch-test-key"},
                                    tmp / "A", "A", "http://127.0.0.1:9")
        procs.append(A)
        c = Client(base, "visitor")
        s, h, page = c.get("/")
        page = str(page)
        check(s == 200 and 'id="landing"' in page and "Every family should know where they came from." in page,
              "GET / renders the landing flow")
        check("connect.facebook.net" not in page and '"pixel":null' in page and "@lc-tracking" not in page,
              "Pixel NOT loaded without META_PIXEL_ID")
        for path in ("/landing.js", "/landing-land.js"):
            s2, _, _ = c.get(path)
            check(s2 == 200, f"{path} served")
        served = page
        for path in ("/app.js", "/landing.js", "/privacy", "/terms", "/api/poster/status", "/api/config"):
            _, _, body = c.get(path)
            served += json.dumps(body) if isinstance(body, (dict, list)) else str(body)
        check("$39" not in served and "39 bundle" not in served.lower(), "no $39 anywhere in served pages")

        e = Client(base, "events")
        s, h, body = e.req("POST", "/api/event", {"event": "yes_tap", "sid": SID, "utm": {"utm_source": "facebook", "utm_campaign": "t1"}},
                           headers={"User-Agent": "Mozilla/5.0 (iPhone) Mobile", "X-Forwarded-For": "203.0.113.77"})
        check(s == 200 and body.get("ok") and not h.get("Set-Cookie"), "POST /api/event ok and sets no cookie")
        s, _, body = e.req("POST", "/api/event", {"event": "yes_tap", "sid": SID, "name": "Jane Doe"})
        check(s == 400 and "Unknown field" in body.get("error", ""), "event with a name field rejected (400)")
        s, _, _ = e.req("POST", "/api/event", {"event": "export_tree", "sid": SID})
        check(s == 400, "unknown event rejected (400)")
        s, _, _ = e.req("POST", "/api/event", raw=b"event=yes_tap", headers={"Content-Type": "application/x-www-form-urlencoded"})
        check(s == 403, "non-JSON content type rejected")
        s, _, _ = e.req("POST", "/api/event", raw=json.dumps({"event": "yes_tap", "sid": SID, "utm": {"utm_term": "x" * 3000}}).encode(),
                        headers={"Content-Type": "application/json"})
        check(s == 413, "oversized event body rejected (413)")
        codes = [e.req("POST", "/api/event", {"event": "landing_view", "sid": SID})[0] for _ in range(65)]
        check(429 in codes, "event endpoint is rate limited")
        time.sleep(0.5)
        text = log.read_text(encoding="utf-8", errors="replace")
        lines = [json.loads(x) for x in text.splitlines() if x.startswith('{"type":"lc_event"')]
        check(any(x["event"] == "yes_tap" and x["device"] == "mobile" and x["utm"]["utm_campaign"] == "t1" for x in lines),
              "events written to stdout as JSON lines (device + UTM)")
        check("203.0.113.77" not in text and "127.0.0.1 -" not in text and "Jane Doe" not in text,
              "no IP addresses (or rejected names) in server logs")

        s, h, _ = c.get("/stats")
        check(s == 401 and "Basic" in (h.get("WWW-Authenticate") or ""), "/stats asks for a password")
        s, _, _ = c.req("GET", "/stats", headers=basic("wrong"))
        check(s == 401, "/stats wrong password -> 401")
        s, h, body = c.req("GET", "/stats", headers=basic("launch-test-key"))
        body = str(body)
        check(s == 200 and "Daily totals" in body and "facebook / t1" in body and "mobile" in body
              and "noindex" in (h.get("X-Robots-Tag") or ""), "/stats with the password shows funnel tables (noindex)")
        s, _, js = c.req("GET", "/api/event-stats", headers={"X-Stats-Key": "launch-test-key"})
        check(s == 200 and js.get("daily") and js["daily"][0]["yes_tap"] >= 1, "/api/event-stats JSON with key")
        time.sleep(0.2)
        check("launch-test-key" not in log.read_text(encoding="utf-8", errors="replace"), "stats password never logged")

        _, _, st = c.get("/api/poster/status")
        check(st.get("checkout", {}).get("live") is False and st.get("priceLabel") == "$19", "$19 poster, checkout not live without env")
        s, _, co = c.req("POST", "/api/poster/checkout", {})
        check(co.get("status") == "coming_soon" and "opening soon" in co.get("message", "").lower(),
              "checkout falls back to 'opening soon' (nothing charged)")

        for path in ("/terms", "/refund"):
            s2, h2, body2 = c.get(path)
            body2 = str(body2)
            check(s2 == 200 and "$39" not in body2 and "bundle" not in body2.lower() and "ATTORNEY/" not in body2
                  and "[ATTORNEY:" not in body2 and "href=\"/refund\"" in body2, f"{path}: 200, no $39/bundle/personal name/internal notes")
        _, _, refund = c.get("/refund")
        check("$19 USD one-time" in str(refund) and "14 days" in str(refund) and "Refund Policy" in str(refund),
              "/refund shows the $19 price and the §8.4 refund terms")
        check('href="/refund"' in page and 'href="/terms"' in page and 'href="/privacy"' in page
              and page.count('href="/refund"') >= 2, "Terms / Privacy / Refunds linked in the footer and on the landing page")
        check(CLAIM in page, "landing + upload copy: processed, then deleted immediately")

        up = Client(base, "uploader")
        before = upload_leftovers()
        ged = "\n".join(["0 HEAD", "1 CHAR UTF-8", "0 @I1@ INDI", "1 NAME Zed /Testperson/", "1 BIRT", "2 DATE 1900",
                         "2 PLAC Oslo, Norway", "1 DEAT Y", "0 TRLR"])
        s, _, r = up.req("POST", "/api/upload-gedcom?generations=2", raw=ged.encode(),
                         headers={"Content-Type": "application/octet-stream", "X-Filename": "t.ged"})
        done = up.wait()
        time.sleep(0.5)
        check(s == 202 and (done or {}).get("state") == "done" and not (upload_leftovers() - before),
              "GEDCOM upload over HTTP: map built, no temp files left")
        s, _, r = up.req("POST", "/api/upload-gedcom", raw=b"SQLite format 3\x00" + b"\x00" * 300,
                         headers={"Content-Type": "application/octet-stream", "X-Filename": "bad.rmtree"})
        time.sleep(0.3)
        check(s == 400 and not (upload_leftovers() - before), "failed .rmtree upload over HTTP: 400, no temp files left")
        logtext = log.read_text(encoding="utf-8", errors="replace")
        check("Testperson" not in logtext and "Oslo" not in logtext, "no names or places from uploads in server logs")

        _, _, priv = c.get("/privacy")
        priv = str(priv)
        check(CLAIM in priv and "4 hours of inactivity" in priv and "server memory" in priv,
              "/privacy: file deleted immediately; in-memory session + its 4-hour TTL stated")
        check("random session ID" in priv and "UTM" in priv, "/privacy: anonymous session ID + UTM capture line")
        check(all(x in priv for x in ("anonymous usage events", "UTM", "Meta Pixel", "Conversions API", "never stored",
                                      "sessionStorage", "Open-Meteo")), "/privacy describes events, UTM, Pixel/CAPI, never-stored trees")
        geo = priv[priv.find("Geocoding"):priv.find("Map tiles")]
        check("Open-Meteo" in geo and "Nominatim" not in geo, "/privacy geocoding fallbacks list Open-Meteo only")
        check("IP address" in priv and "never stored by us" in priv, "/privacy: IP/UA forwarded to Meta only in flight, never stored")

        B, base_b, _ = start_server({**ISOLATE, "HOSTED_MODE": "true", "META_PIXEL_ID": "1234567890123"}, tmp / "B", "B", "http://127.0.0.1:9")
        procs.append(B)
        b = Client(base_b, "pixel")
        _, _, page_b = b.get("/")
        check("connect.facebook.net/en_US/fbevents.js" in str(page_b) and '"pixel":"1234567890123"' in str(page_b),
              "Pixel loaded when META_PIXEL_ID is set")
        s, _, _ = b.get("/stats")
        check(s == 404, "/stats disabled (404) without EVENT_STATS_KEY")
        s, _, _ = b.get("/api/event-stats?key=x")
        check(s == 404, "/api/event-stats disabled without EVENT_STATS_KEY")
    finally:
        for p in procs:
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="lc-funnel-test-"))
    try:
        test_validation()
        test_limiter_stats_and_recorder()
        test_meta()
        test_static_and_renders()
        test_upload_temp_files()
        test_server(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    passed = sum(1 for ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    for ok, label in RESULTS:
        if not ok:
            print("  FAILED:", label)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())

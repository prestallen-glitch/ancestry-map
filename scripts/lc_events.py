"""Anonymous, first-party funnel events (stdlib only).

POST /api/event accepts a tiny allow-listed JSON body and:
  * writes ONE structured JSON line to stdout (so history survives in the host's logs),
  * bumps in-memory daily counters (reset on restart/deploy - there is no persistent disk),
  * optionally forwards the event to Meta's Conversions API, only when BOTH META_PIXEL_ID and
    META_CAPI_ACCESS_TOKEN are set.

What an event may carry (anything else is rejected with 400): the event name, an anonymous
random session id made in the browser (sessionStorage, never a cookie), an event id (to dedupe
Pixel + CAPI), the page path, the referring site's host name only, UTM tags + fbclid, and a
coarse ancestor-count bucket. The device type (mobile/tablet/desktop) is derived on the
server from the User-Agent; the User-Agent itself is not kept.

Never stored or logged: IP addresses (rate limiting uses a salted, per-process hash held in
memory for one minute), names, places, dates, or any family-tree data.
"""
from __future__ import annotations

import collections
import datetime as dt
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping
import brand  # noqa: E402

FUNNEL = ("landing_view", "yes_tap", "sample_played", "upload_started", "upload_completed",
          "poster_preview", "poster_19_click", "purchase")
ALLOWED_EVENTS = FUNNEL + ("handoff_email_click",)
UTM_KEYS = ("utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term")
ATTRIBUTION_KEYS = UTM_KEYS + ("fbclid",)
COUNT_BUCKETS = ("1-24", "25-49", "50-99", "100+")
ALLOWED_FIELDS = frozenset({"event", "sid", "eid", "page", "ref", "utm", "count"})
DEVICES = ("mobile", "tablet", "desktop")
MAX_BODY = 2048

# Meta standard events where one fits; custom events otherwise. Purchase/checkout carry the price only.
META_EVENT_NAMES = {
    "landing_view": "PageView", "yes_tap": "YesTap", "sample_played": "ViewContent",
    "upload_started": "UploadStarted", "upload_completed": "CompleteRegistration",
    "poster_preview": "PosterPreview", "poster_19_click": "InitiateCheckout", "purchase": "Purchase",
    "handoff_email_click": "HandoffEmail",
}
META_STANDARD = {"PageView", "ViewContent", "CompleteRegistration", "InitiateCheckout", "Purchase"}
PRICE = {"value": 19.0, "currency": "USD"}

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_PAGE_RE = re.compile(r"^/[A-Za-z0-9/_.-]{0,60}$")
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,62}\.)*[a-z0-9-]{1,63}(:\d{1,5})?$")
_UTM_RE = re.compile(r"^[\w .\-~+%:|/{}()]{1,150}$", re.UNICODE)
_FBCLID_RE = re.compile(r"^[A-Za-z0-9_-]{1,500}$")
_PIXEL_RE = re.compile(r"^\d{5,20}$")
_GOAT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,62}\.)+[a-z]{2,24}$")


class EventError(ValueError):
    """The event body was rejected (message is safe to return)."""


# ------------------------------------------------------------------ validation


def clean_page(page: str) -> str:
    if page.startswith("/view/") or page == "/view":
        return "/view"  # never record a share token
    return page


def validate(payload: Any) -> dict[str, Any]:
    """Return a cleaned event or raise EventError. Unknown keys, nested junk, PII-looking values -> reject."""
    if not isinstance(payload, dict):
        raise EventError("Body must be a JSON object.")
    extra = set(payload) - ALLOWED_FIELDS
    if extra:
        raise EventError("Unknown field(s): " + ", ".join(sorted(str(k)[:30] for k in extra)))
    name = payload.get("event")
    if name not in ALLOWED_EVENTS:
        raise EventError("Unknown event.")
    out: dict[str, Any] = {"event": name}
    sid = payload.get("sid")
    if not isinstance(sid, str) or not _ID_RE.match(sid):
        raise EventError("sid must be an anonymous random id.")
    out["sid"] = sid
    eid = payload.get("eid")
    if eid is not None:
        if not isinstance(eid, str) or not _ID_RE.match(eid):
            raise EventError("eid must be a random id.")
        out["eid"] = eid
    page = payload.get("page")
    if page is not None:
        if not isinstance(page, str) or not _PAGE_RE.match(page):
            raise EventError("page must be a plain path.")
        out["page"] = clean_page(page)
    ref = payload.get("ref")
    if ref not in (None, ""):
        if not isinstance(ref, str) or not _HOST_RE.match(ref.lower()):
            raise EventError("ref must be a host name only.")
        out["ref"] = ref.lower()
    utm = payload.get("utm")
    if utm not in (None, {}):
        if not isinstance(utm, dict) or set(utm) - set(ATTRIBUTION_KEYS):
            raise EventError("utm may only hold utm_source/medium/campaign/content/term and fbclid.")
        clean: dict[str, str] = {}
        for k, val in utm.items():
            if val in (None, ""):
                continue
            if not isinstance(val, str):
                raise EventError(f"{k} must be text.")
            ok = _FBCLID_RE.match(val) if k == "fbclid" else _UTM_RE.match(val)
            if not ok or "@" in val:
                raise EventError(f"{k} has characters that aren't allowed.")
            clean[k] = val
        if clean:
            out["utm"] = clean
    count = payload.get("count")
    if count is not None:
        if count not in COUNT_BUCKETS:
            raise EventError("count must be a bucket like 25-49.")
        out["count"] = count
    return out


def count_bucket(n: int) -> str:
    return "1-24" if n < 25 else "25-49" if n < 50 else "50-99" if n < 100 else "100+"


def device_from_ua(ua: str | None) -> str:
    ua = ua or ""
    if re.search(r"iPad|Tablet|PlayBook|Silk|Kindle", ua) or (re.search(r"Android", ua) and not re.search(r"Mobile", ua)):
        return "tablet"
    if re.search(r"Mobi|iPhone|iPod|Android|Windows Phone", ua):
        return "mobile"
    return "desktop"


# ------------------------------------------------------------------ rate limit (no IPs kept)


class RateLimiter:
    """Sliding one-minute window keyed by a salted per-process hash of the client address.

    The raw address is never stored; the salt is random per process, so hashes can't be
    reversed or linked across restarts, and entries are dropped after a minute."""

    def __init__(self, per_client: int = 60, global_cap: int = 6000, window: float = 60.0) -> None:
        self.per_client, self.global_cap, self.window = per_client, global_cap, window
        self._salt = secrets.token_bytes(16)
        self._hits: dict[str, collections.deque[float]] = {}
        self._all: collections.deque[float] = collections.deque()
        self._lock = threading.Lock()

    def key(self, addr: str) -> str:
        return hmac.new(self._salt, (addr or "-").encode(), hashlib.sha256).hexdigest()[:16]

    def allow(self, addr: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        k = self.key(addr)
        with self._lock:
            cutoff = now - self.window
            while self._all and self._all[0] < cutoff:
                self._all.popleft()
            if len(self._hits) > 5000:
                for kk in [kk for kk, q in self._hits.items() if not q or q[-1] < cutoff]:
                    del self._hits[kk]
            q = self._hits.setdefault(k, collections.deque())
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.per_client or len(self._all) >= self.global_cap:
                return False
            q.append(now)
            self._all.append(now)
            return True


# ------------------------------------------------------------------ counters


class EventStats:
    """In-memory daily totals (UTC days). Resets on restart; stdout lines are the durable history."""

    MAX_DAYS = 60
    MAX_KEYS = 5000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.daily: dict[str, collections.Counter[str]] = {}
        self.by_source: collections.Counter[tuple[str, str, str, str]] = collections.Counter()
        self.by_device: collections.Counter[tuple[str, str, str]] = collections.Counter()
        self.started = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()

    @staticmethod
    def _label(v: str | None) -> str:
        return (v or "(none)")[:60]

    def add(self, ev: Mapping[str, Any], device: str, day: str) -> None:
        utm = ev.get("utm") or {}
        src, camp = self._label(utm.get("utm_source")), self._label(utm.get("utm_campaign"))
        with self._lock:
            self.daily.setdefault(day, collections.Counter())[ev["event"]] += 1
            key = (day, ev["event"], src, camp)
            if key not in self.by_source and len(self.by_source) >= self.MAX_KEYS:
                key = (day, ev["event"], "(other)", "(other)")
            self.by_source[key] += 1
            self.by_device[(day, ev["event"], device)] += 1
            if len(self.daily) > self.MAX_DAYS:
                drop = sorted(self.daily)[: len(self.daily) - self.MAX_DAYS]
                for d in drop:
                    del self.daily[d]
                for c in (self.by_source, self.by_device):
                    for k in [k for k in c if k[0] in drop]:
                        del c[k]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            days = sorted(self.daily, reverse=True)
            src: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
            for (_d, e, s, c), n in self.by_source.items():
                src[f"{s} / {c}"][e] += n
            dev: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
            for (_d, e, d), n in self.by_device.items():
                dev[d][e] += n
            return {
                "since": self.started,
                "events": list(ALLOWED_EVENTS),
                "daily": [{"day": d, **{e: self.daily[d].get(e, 0) for e in ALLOWED_EVENTS}} for d in days],
                "bySourceCampaign": [{"source_campaign": k, **{e: v.get(e, 0) for e in ALLOWED_EVENTS}}
                                     for k, v in sorted(src.items(), key=lambda kv: -sum(kv[1].values()))],
                "byDevice": [{"device": k, **{e: v.get(e, 0) for e in ALLOWED_EVENTS}}
                             for k, v in sorted(dev.items(), key=lambda kv: -sum(kv[1].values()))],
            }


def stats_html(snap: Mapping[str, Any]) -> str:
    evs = list(snap["events"])
    short = {"landing_view": "Landing", "yes_tap": "Yes tap", "sample_played": "Sample played",
             "upload_started": "Upload started", "upload_completed": "Upload done", "poster_preview": "Poster preview",
             "poster_19_click": "$19 click", "purchase": "Purchase", "handoff_email_click": "Email handoff"}

    def table(title: str, key: str, rows: list[dict[str, Any]], label: str) -> str:
        head = "".join(f"<th>{html.escape(short[e])}</th>" for e in evs)
        body = "".join("<tr><td>" + html.escape(str(r[key])) + "</td>" + "".join(f"<td>{r[e]}</td>" for e in evs) + "</tr>"
                       for r in rows) or f"<tr><td colspan='{len(evs) + 1}'>No events yet.</td></tr>"
        return f"<h2>{html.escape(title)}</h2><table><tr><th>{html.escape(label)}</th>{head}</tr>{body}</table>"

    return ("<!doctype html><html lang='en'><meta charset='utf-8'><meta name='robots' content='noindex, nofollow, noarchive'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'><title>" + html.escape(brand.BRAND_NAME) + " · Funnel stats</title>"
            "<style>body{font-family:system-ui;background:#12100e;color:#f3ead8;padding:24px;max-width:1200px;margin:auto}"
            "table{border-collapse:collapse;width:100%;margin:8px 0 28px;font-size:14px}"
            "th,td{border:1px solid rgba(239,230,212,.18);padding:6px 8px;text-align:right}"
            "th:first-child,td:first-child{text-align:left}th{background:#1f1a15}h1{font-size:22px}h2{font-size:17px;color:#d4b26a}"
            "p{color:#bfb39c;font-size:13px}</style><h1>Funnel stats</h1>"
            f"<p>In-memory counts since the server last started ({html.escape(snap['since'])} UTC). Days are UTC. "
            "Full history: the <code>lc_event</code> JSON lines in the Render logs. No IP addresses, names, places or tree data are recorded.</p>"
            + table("Daily totals", "day", snap["daily"], "Day (UTC)")
            + table("By source / campaign (all days kept)", "source_campaign", snap["bySourceCampaign"], "utm_source / utm_campaign")
            + table("By device", "device", snap["byDevice"], "Device")
            + "</html>")


def check_key(given: str | None, expected: str | None) -> bool:
    if not expected:
        return False
    return hmac.compare_digest((given or "").encode(), expected.encode())


# ------------------------------------------------------------------ Meta Pixel / Conversions API


class MetaConfig:
    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        env = os.environ if env is None else env
        pid = (env.get("META_PIXEL_ID") or "").strip()
        self.pixel_id = pid if _PIXEL_RE.match(pid) else ""
        self.token = (env.get("META_CAPI_ACCESS_TOKEN") or "").strip()
        self.version = (env.get("META_GRAPH_VERSION") or "v21.0").strip()
        if not re.match(r"^v\d{1,2}\.\d$", self.version):
            self.version = "v21.0"
        self.test_code = (env.get("META_TEST_EVENT_CODE") or "").strip()[:40]

    @property
    def pixel_enabled(self) -> bool:
        return bool(self.pixel_id)

    @property
    def capi_enabled(self) -> bool:
        return bool(self.pixel_id and self.token)


def source_url(base: str, ev: Mapping[str, Any]) -> str:
    """The page URL Meta sees: our origin + path + UTM tags only (every other query param stripped)."""
    page = ev.get("page") or "/"
    utm = {k: v for k, v in (ev.get("utm") or {}).items() if k in UTM_KEYS}
    return base.rstrip("/") + page + ("?" + urllib.parse.urlencode(utm) if utm else "")


def capi_payload(ev: Mapping[str, Any], *, base_url: str, client_ip: str, user_agent: str,
                 now: float | None = None, test_code: str = "") -> dict[str, Any]:
    """One Conversions API event. No email/phone/name (hashed or not). IP + UA are only
    included because Meta requires them for website events; they are forwarded, never stored."""
    item: dict[str, Any] = {
        "event_name": META_EVENT_NAMES[ev["event"]],
        "event_time": int(now if now is not None else time.time()),
        "action_source": "website",
        "event_source_url": source_url(base_url, ev),
        "user_data": {"client_ip_address": client_ip or None, "client_user_agent": (user_agent or "")[:400] or None},
    }
    item["user_data"] = {k: v for k, v in item["user_data"].items() if v}
    if ev.get("eid"):
        item["event_id"] = ev["eid"]
    if ev["event"] in ("purchase", "poster_19_click"):
        item["custom_data"] = dict(PRICE)
    body: dict[str, Any] = {"data": [item]}
    if test_code:
        body["test_event_code"] = test_code
    return body


def post_capi(body: Mapping[str, Any], cfg: MetaConfig,
              opener: Callable[..., Any] | None = None, timeout: float = 8.0) -> bool:
    if not cfg.capi_enabled:
        return False
    url = f"https://graph.facebook.com/{cfg.version}/{cfg.pixel_id}/events"
    data = urllib.parse.urlencode({"data": json.dumps(body["data"], separators=(",", ":")),
                                   "access_token": cfg.token,
                                   **({"test_event_code": body["test_event_code"]} if body.get("test_event_code") else {})}).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except (urllib.error.URLError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "")
        print(json.dumps({"type": "lc_capi_error", "status": code or type(exc).__name__}), flush=True)
        return False


# ------------------------------------------------------------------ tracking snippet for index.html


def tracking_config(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    env = os.environ if env is None else env
    meta = MetaConfig(env)
    goat = (env.get("GOATCOUNTER_CODE") or "").strip().lower()
    plaus = (env.get("PLAUSIBLE_DOMAIN") or "").strip().lower()
    return {"pixel": meta.pixel_id or None,
            "goatcounter": goat if _GOAT_RE.match(goat) else None,
            "plausible": plaus if _DOMAIN_RE.match(plaus) else None}


def tracking_head_html(env: Mapping[str, str] | None = None) -> str:
    """Injected into index.html in place of <!-- @lc-tracking -->. Third-party scripts appear ONLY
    when their env var is set (and passes a strict format check, so nothing can be injected)."""
    cfg = tracking_config(env)
    parts = ["<script>window.__LC_TRACK__=" + json.dumps(cfg, separators=(",", ":")) + ";</script>"]
    if cfg["pixel"]:
        parts.append(
            "<script>!function(f,b,e,v,n,t,s){if(f.fbq)return;n=f.fbq=function(){n.callMethod?"
            "n.callMethod.apply(n,arguments):n.queue.push(arguments)};if(!f._fbq)f._fbq=n;n.push=n;n.loaded=!0;"
            "n.version='2.0';n.queue=[];t=b.createElement(e);t.async=!0;t.src=v;s=b.getElementsByTagName(e)[0];"
            "s.parentNode.insertBefore(t,s)}(window,document,'script','https://connect.facebook.net/en_US/fbevents.js');"
            f"fbq('init','{cfg['pixel']}');</script>")
    if cfg["goatcounter"]:
        parts.append(f'<script data-goatcounter="https://{cfg["goatcounter"]}.goatcounter.com/count" '
                     'data-goatcounter-settings=\'{"no_onload":false}\' async src="https://gc.zgo.at/count.js"></script>')
    if cfg["plausible"]:
        parts.append(f'<script defer data-domain="{cfg["plausible"]}" src="https://plausible.io/js/script.js"></script>'
                     "<script>window.plausible=window.plausible||function(){(window.plausible.q=window.plausible.q||[]).push(arguments)}</script>")
    return "\n  ".join(parts)


# ------------------------------------------------------------------ the recorder


class EventRecorder:
    def __init__(self, env: Mapping[str, str] | None = None, out: Any = None,
                 sender: Callable[[Mapping[str, Any], MetaConfig], Any] | None = None, threaded: bool = True) -> None:
        self.env = env
        self.stats = EventStats()
        self.limiter = RateLimiter()
        self.out = out
        self.sender = sender or post_capi
        self.threaded = threaded

    def meta(self) -> MetaConfig:
        return MetaConfig(self.env)

    def record(self, payload: Any, *, user_agent: str = "", client_ip: str = "", base_url: str = "") -> dict[str, Any]:
        ev = validate(payload)
        device = device_from_ua(user_agent)
        now = dt.datetime.now(dt.timezone.utc)
        line = {"type": "lc_event", "ts": now.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                **ev, "device": device}
        print(json.dumps(line, ensure_ascii=False, separators=(",", ":")), file=self.out or sys.stdout, flush=True)
        self.stats.add(ev, device, now.date().isoformat())
        cfg = self.meta()
        if cfg.capi_enabled and base_url:
            body = capi_payload(ev, base_url=base_url, client_ip=client_ip, user_agent=user_agent, test_code=cfg.test_code)
            if self.threaded:
                threading.Thread(target=self.sender, args=(body, cfg), daemon=True).start()
            else:
                self.sender(body, cfg)
        return line

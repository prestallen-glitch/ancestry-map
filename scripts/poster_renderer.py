#!/usr/bin/env python3
"""Lineage Compass printable poster renderer (stdlib only; PNG/PDF via rsvg-convert).

Draws a portrait print poster (18x24 or 24x36 inches) as SVG straight from a map JSON
(the same living-excluded data the web map uses):

  * public-domain Natural Earth land / lakes / borders (data/natural_earth_land.geojson),
    no third-party raster tiles, so there is no print-rights question;
  * auto-framed Mercator view with graticule, generation-colored migration arcs
    (great-circle for long hops, gentle Bezier for short ones), birth/burial pins and
    collision-free place callouts;
  * title block, date span, summary line, generation legend, register of places,
    compass-rose emblem and a small Lineage Compass maker mark;
  * optional diagonal "LINEAGE COMPASS · PREVIEW" watermark for the free preview.

Exports: svg (text converted to outlines by rsvg-convert, so it's font-independent),
png (DPI capped by POSTER_PNG_MAX_PIXELS so Render's 512 MB tier never runs out of
memory) and pdf (vector). Nothing is written to disk except a private temp dir that is
deleted right after the conversion.

CLI:  python3 scripts/poster_renderer.py data/example_map.json out.svg --size 18x24 --theme heirloom
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brand  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BASEMAP_PATH = ROOT / "data" / "natural_earth_land.geojson"
FONTS_DIR = ROOT / "assets" / "fonts"
FONTCONFIG_FILE = FONTS_DIR / "fonts.conf"

UNITS_PER_INCH = 72  # SVG user units are points
SIZES: dict[str, tuple[int, int]] = {"18x24": (18, 24), "24x36": (24, 36)}
DEFAULT_SIZE = "18x24"
FORMATS = ("svg", "png", "pdf")
PRICE_CENTS = 1900
DEFAULT_TITLE = "Our Family Lineage"

SERIF = "'Cormorant Garamond', 'EB Garamond', Georgia, 'Times New Roman', serif"
SANS = "Outfit, 'Helvetica Neue', Arial, sans-serif"

THEMES: dict[str, dict[str, Any]] = {
    "heirloom": {
        "label": "Heirloom Parchment",
        "paper": "#f2e8d3", "paper2": "#ead9b8", "ink": "#3a2a1b", "muted": "#7a6248", "accent": "#a67c3d",
        "ocean": "#e9dfc6", "land": "#dccaa3", "coast": "#80663d", "waterline": "#b9a57e",
        "border": "#8f7552", "state": "#b29b74", "grat": "#b8a37d", "lake": "#e6dbbf",
        "gens": ["#5b3a21", "#8c2f1c", "#b6772a", "#4f6b3a", "#2f5f7a", "#6b3f62", "#b35a33", "#2f6f6a",
                 "#7a5a3a", "#8a3a4a"],
    },
    "midnight": {
        "label": "Midnight Navy",
        "paper": "#101b2d", "paper2": "#0b1422", "ink": "#efe4cb", "muted": "#a9b4c4", "accent": "#d2ac62",
        "ocean": "#13223a", "land": "#1f3352", "coast": "#5b789f", "waterline": "#2c4568",
        "border": "#6f87a8", "state": "#3f5878", "grat": "#2b4061", "lake": "#152641",
        "gens": ["#f6e3b4", "#f2c46d", "#e8935f", "#e46f6a", "#8fc6dc", "#9fd3a4", "#c9a0dc", "#f0d98a",
                 "#79b8ad", "#f2a9c0"],
    },
    "ivory": {
        "label": "Gallery Ivory",
        "paper": "#fbf8f1", "paper2": "#f3eee2", "ink": "#1f1f1f", "muted": "#6d675d", "accent": "#9a7b4f",
        "ocean": "#f6f3ec", "land": "#e2ddd0", "coast": "#857e6f", "waterline": "#d3cdbf",
        "border": "#7d7667", "state": "#aea795", "grat": "#d8d2c4", "lake": "#f3efe6",
        "gens": ["#2b2b2b", "#1f3a5f", "#b5523b", "#c49a3a", "#4d7c64", "#7a5c8e", "#2f7f86", "#8c6b4f",
                 "#a33d5c", "#55606e"],
    },
    "botanical-sage": {
        "label": "Botanical Sage",
        "paper": "#e9eee0", "paper2": "#d9e3cf", "ink": "#1d382c", "muted": "#506a5a", "accent": "#b06a38",
        "ocean": "#bccfbc", "land": "#f4eedd", "coast": "#4f7261", "waterline": "#9db99f",
        "border": "#3f6150", "state": "#8aa387", "grat": "#a3bba5", "lake": "#c9dac8",
        "gens": ["#1d4a38", "#b04e2a", "#c27b35", "#6b8a34", "#2a6a70", "#8a3f4c", "#7b5a36", "#2f7a55",
                 "#a55f3a", "#4d6b2a"],
    },
}
DEFAULT_THEME = "heirloom"
# Friendly long ids (and a couple of shorthands) all resolve to the canonical keys above.
THEME_ALIASES = {
    "heirloom-parchment": "heirloom", "parchment": "heirloom",
    "midnight-navy": "midnight", "navy": "midnight",
    "gallery-ivory": "ivory",
    "sage": "botanical-sage", "botanical": "botanical-sage", "botanical_sage": "botanical-sage",
}

_basemap_lock = threading.Lock()
_basemap: list[tuple[str, str, list[Any], tuple[float, float, float, float]]] | None = None
_convert_lock = threading.Semaphore(1)  # one raster/PDF conversion at a time (memory)


# --------------------------------------------------------------------- helpers


def _f(v: float) -> str:
    s = f"{v:.1f}"
    if s.endswith(".0"):
        s = s[:-2]
    return "0" if s == "-0" else s


def _x(text: Any) -> str:
    return escape(str(text), {'"': "&quot;"})


def clean_text(value: Any, limit: int) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or "")).strip()
    text = re.sub(r"\s+", " ", text)
    return text[:limit].strip()


def merc_y(lat: float) -> float:
    lat = max(-85.0, min(85.0, lat))
    return math.degrees(math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)))


def text_width(text: str, size: float, family: str = "sans", tracking: float = 0.0) -> float:
    """Rough advance-width estimate (good enough for layout/collision boxes)."""
    per = 0.56 if family == "sans" else 0.47
    wide = sum(1 for c in text if c.isupper() or c in "MW@") * 0.12
    return (len(text) * per + wide) * size + max(len(text) - 1, 0) * tracking


def generation_label(gen: int | None, scheme: str = "starting_person") -> str:
    if gen is None:
        return "Ancestors"
    if scheme in ("grandparents", "grandparent"):
        if gen <= 0:
            return "Grandparents"
        if gen == 1:
            return "Great-grandparents"
        return f"{gen}× Great-grandparents"
    labels = {0: "Starting person", 1: "Parents", 2: "Grandparents", 3: "Great-grandparents"}
    return labels.get(gen, f"{gen - 2}× Great-grandparents")


def short_place(display: str | None, raw: str | None) -> str:
    text = (display or raw or "").strip()
    parts = [p.strip() for p in text.split(",") if p.strip()]
    parts = [p for p in parts if not re.search(r"\b(county|cemetery|township|parish|municipality)\b", p, re.I)] or parts
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    country = parts[-1]
    if country in ("United States", "United States of America", "USA") and len(parts) >= 3:
        return f"{parts[0]}, {parts[-2]}"
    if country in ("United States", "United States of America", "USA"):
        return parts[0] if len(parts) == 2 and parts[0] != parts[-1] else parts[0]
    return f"{parts[0]}, {country}"


def country_of(display: str | None, raw: str | None) -> str:
    parts = [p.strip() for p in (display or raw or "").split(",") if p.strip()]
    return parts[-1] if parts else ""


def tools_available() -> dict[str, bool]:
    rsvg = shutil.which("rsvg-convert") is not None
    return {"svg": rsvg, "png": rsvg, "pdf": rsvg, "previewSvg": True}


# --------------------------------------------------------------------- basemap


def _bbox(coords: Any) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []

    def walk(c: Any) -> None:
        if c and isinstance(c[0], (int, float)):
            xs.append(c[0])
            ys.append(c[1])
        else:
            for x in c:
                walk(x)

    walk(coords)
    return (min(xs), min(ys), max(xs), max(ys)) if xs else (0, 0, 0, 0)


def load_basemap() -> list[tuple[str, str, list[Any], tuple[float, float, float, float]]]:
    global _basemap
    with _basemap_lock:
        if _basemap is None:
            items = []
            try:
                data = json.loads(BASEMAP_PATH.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {"features": []}
            for feat in data.get("features", []):
                g = feat.get("geometry") or {}
                layer = (feat.get("properties") or {}).get("layer", "land")
                coords = g.get("coordinates") or []
                if g.get("type") == "MultiPolygon":
                    for poly in coords:
                        items.append((layer, "poly", poly, _bbox(poly)))
                elif g.get("type") == "MultiLineString":
                    for line in coords:
                        items.append((layer, "line", line, _bbox(line)))
            _basemap = items
        return _basemap


# --------------------------------------------------------------------- data prep


def prepare(data: dict[str, Any]) -> dict[str, Any]:
    """Defensive privacy filter + the facts the poster needs."""
    everyone = [p for p in (data.get("people") or []) if not p.get("living")]
    ids = {p.get("id") for p in everyone}
    anchor_ids = {p.get("id") for p in everyone if p.get("isRootAnchor")}
    people = [p for p in everyone if not p.get("isRootAnchor")]  # "ancestors" never counts the user
    markers = [m for m in (data.get("markers") or [])
               if m.get("personId") in ids and isinstance(m.get("lat"), (int, float)) and isinstance(m.get("lon"), (int, float))
               and (m.get("personId") not in anchor_ids or m.get("kind") == "birth")]
    edges = []
    for e in data.get("edges") or []:
        if e.get("kind") == "life" and e.get("personId") not in ids:
            continue
        if e.get("kind") == "lineage" and (e.get("childId") not in ids or e.get("parentId") not in ids):
            continue
        f, t = e.get("from") or {}, e.get("to") or {}
        if all(isinstance(v, (int, float)) for v in (f.get("lat"), f.get("lon"), t.get("lat"), t.get("lon"))):
            edges.append(e)
    years = [m.get("year") for m in markers if isinstance(m.get("year"), int)]
    for p in people:
        for k in ("birth", "death", "burial"):
            y = (p.get(k) or {}).get("year")
            if isinstance(y, int):
                years.append(y)
    gens = sorted({m.get("generation") for m in markers
                   if isinstance(m.get("generation"), int) and m.get("personId") not in anchor_ids})
    anchor = next((m for m in markers if m.get("personId") in anchor_ids), None)
    places: dict[Any, dict[str, Any]] = {}
    for m in markers:
        name = short_place(m.get("displayName"), m.get("place"))
        key = name.lower() if name else (round(m["lat"], 2), round(m["lon"], 2))
        rec = places.setdefault(key, {"lat": m["lat"], "lon": m["lon"], "name": name,
                                      "country": country_of(m.get("displayName"), m.get("place")),
                                      "count": 0, "years": [], "gens": set(), "people": set()})
        rec["count"] += 1
        rec["hasAnchor"] = rec.get("hasAnchor") or m is anchor
        rec["people"].add(m.get("personId"))
        if isinstance(m.get("year"), int):
            rec["years"].append(m["year"])
        if isinstance(m.get("generation"), int):
            rec["gens"].add(m["generation"])
    meta = data.get("meta") or {}
    return {
        "people": people, "markers": markers, "edges": edges, "years": years, "gens": gens, "anchor": anchor,
        "places": list(places.values()), "scheme": str(meta.get("generationScheme") or "starting_person").lower(),
        "countries": sorted({p["country"] for p in places.values() if p["country"]}),
    }


def default_title(data: dict[str, Any]) -> str:
    """'The <Surname> Family' from the starting person (if not living) or the parents' line."""
    people = [p for p in (data.get("people") or []) if not p.get("living")]
    meta = data.get("meta") or {}
    by_id = {p.get("id"): p for p in people}
    root = by_id.get(meta.get("rootId"))
    surname = (root or {}).get("surname") if root and not meta.get("rootIsLiving") else None
    if not surname:
        markers = data.get("markers") or []
        gen_of = {m.get("personId"): m.get("generation") for m in markers}
        for gen in (1, 2, 0):
            cands = [p for p in people if gen_of.get(p.get("id")) == gen and p.get("surname")]
            males = [p for p in cands if (p.get("sex") or "").upper() == "M"]
            pick = males or cands
            if pick:
                surname = Counter(p["surname"] for p in pick).most_common(1)[0][0]
                break
    if not surname:
        names = [p.get("surname") for p in people if p.get("surname")]
        surname = Counter(names).most_common(1)[0][0] if names else None
    surname = clean_text(surname, 40)
    if not surname or surname.lower() in ("living", "private", "unknown"):
        return DEFAULT_TITLE
    return f"The {surname} Family"


def date_span(prep: dict[str, Any]) -> str:
    ys = prep["years"]
    if not ys:
        return ""
    return f"{min(ys)} – {max(ys)}" if min(ys) != max(ys) else str(ys[0])


# --------------------------------------------------------------------- projection


class View:
    def __init__(self, x: float, y: float, w: float, h: float, cx: float, cy: float, k: float) -> None:
        self.x, self.y, self.w, self.h, self.cx, self.cy, self.k = x, y, w, h, cx, cy, k

    def p(self, lon: float, lat: float) -> tuple[float, float]:
        return (self.x + self.w / 2 + (lon - self.cx) * self.k,
                self.y + self.h / 2 - (merc_y(lat) - self.cy) * self.k)

    def lon_range(self) -> tuple[float, float]:
        half = self.w / 2 / self.k
        return self.cx - half, self.cx + half

    def lat_range(self) -> tuple[float, float]:
        half = self.h / 2 / self.k
        inv = lambda y: math.degrees(2 * math.atan(math.exp(math.radians(y))) - math.pi / 2)  # noqa: E731
        return inv(self.cy - half), inv(self.cy + half)


MIN_FRAME_SPAN = 6.0  # degrees: never zoom tighter than roughly one state, so state lines + neighbours stay in view


def frame_pad(span: float) -> float:
    """Padding (fraction of the points' span, each side) that tightens as the tree gets wider.

    ~14% for a regional tree, ~11% at continental scale (50 deg), ~8% for worldwide trees.
    """
    if span <= 5:
        return 0.14
    if span <= 50:
        return 0.14 - 0.03 * (span - 5) / 45
    return max(0.08, 0.11 - 0.03 * (span - 50) / 70)


def frame_bounds(prep: dict[str, Any]) -> tuple[float, float, float, float]:
    """(lon_min, lon_max, mercY_min, mercY_max): tight, span-adaptive framing around the points."""
    pts = [(m["lon"], m["lat"]) for m in prep["markers"]]
    if not pts:
        return -170.0, 190.0, merc_y(-56), merc_y(76)
    lons = [p[0] for p in pts]
    ys = [merc_y(p[1]) for p in pts]
    x0, x1, y0, y1 = min(lons), max(lons), min(ys), max(ys)
    if x1 - x0 > 250:
        return -180.0, 180.0, merc_y(-56), merc_y(78)
    span = max(x1 - x0, y1 - y0)
    pad = span * frame_pad(span)
    bx0, bx1, by0, by1 = x0 - pad, x1 + pad, y0 - pad * 0.85, y1 + pad * 0.85
    # A single-state / tight regional tree keeps a sensible minimum window (with state-line context).
    for lo, hi, setter in ((bx0, bx1, "x"), (by0, by1, "y")):
        if hi - lo < MIN_FRAME_SPAN:
            mid = (lo + hi) / 2
            lo, hi = mid - MIN_FRAME_SPAN / 2, mid + MIN_FRAME_SPAN / 2
            if setter == "x":
                bx0, bx1 = lo, hi
            else:
                by0, by1 = lo, hi
    return bx0, bx1, by0, by1


def fit_view(bounds: tuple[float, float, float, float], x: float, y: float, w: float, h: float) -> View:
    x0, x1, y0, y1 = bounds
    k = min(w / (x1 - x0), h / (y1 - y0))
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    # Keep the view inside sensible Mercator latitudes.
    top, bottom = merc_y(84), merc_y(-78)
    half = h / 2 / k
    if cy + half > top:
        cy = top - half
    if cy - half < bottom:
        cy = max(bottom + half, (top + bottom) / 2) if 2 * half < top - bottom else (top + bottom) / 2
    return View(x, y, w, h, cx, cy, k)


# --------------------------------------------------------------------- drawing


def _ring_path(view: View, ring: list[list[float]], tol: float, close: bool) -> str:
    out = []
    last = None
    for lon, lat in ring:
        px, py = view.p(lon, lat)
        if last is not None and abs(px - last[0]) < tol and abs(py - last[1]) < tol:
            continue
        out.append((px, py))
        last = (px, py)
    if len(out) < (3 if close else 2):
        return ""
    d = "M" + "L".join(f"{_f(a)} {_f(b)}" for a, b in out)
    return d + ("Z" if close else "")


def draw_basemap(view: View, th: dict[str, Any], s: float) -> list[str]:
    lon0, lon1 = view.lon_range()
    lat0, lat1 = view.lat_range()
    mlon = (lon1 - lon0) * 0.08
    mlat = (lat1 - lat0) * 0.08
    tol = 0.45 * s
    land, lakes, borders, states = [], [], [], []
    for layer, kind, geom, (bx0, by0, bx1, by1) in load_basemap():
        if bx1 < lon0 - mlon or bx0 > lon1 + mlon or by1 < lat0 - mlat or by0 > lat1 + mlat:
            continue
        if kind == "poly":
            d = "".join(_ring_path(view, ring, tol, True) for ring in geom)
            if not d:
                continue
            (land if layer == "land" else lakes).append(d)
        else:
            d = _ring_path(view, geom, tol, False)
            if d:
                (borders if layer == "border" else states).append(d)
    land_d = "".join(land)
    out = []
    if land_d:
        # Engraved-style water lines hugging the coast, then the land itself.
        for width, op in ((14, 0.16), (8, 0.22), (3.5, 0.32)):
            out.append(f'<path d="{land_d}" fill="none" stroke="{th["waterline"]}" stroke-width="{_f(width * s)}" '
                       f'stroke-opacity="{op}" stroke-linejoin="round"/>')
        out.append(f'<path d="{land_d}" fill="{th["land"]}" stroke="{th["coast"]}" stroke-width="{_f(0.7 * s)}" '
                   f'stroke-linejoin="round" fill-rule="evenodd"/>')
    if lakes:
        out.append(f'<path d="{"".join(lakes)}" fill="{th["lake"]}" stroke="{th["coast"]}" stroke-width="{_f(0.45 * s)}"/>')
    if states and (lon1 - lon0) < 75:
        zoomed = (lon1 - lon0) < 25
        out.append(f'<path d="{"".join(states)}" fill="none" stroke="{th["border"] if zoomed else th["state"]}" '
                   f'stroke-width="{_f((1.0 if zoomed else 0.45) * s)}" stroke-dasharray="{_f(1.2 * s)} {_f(1.8 * s)}" '
                   f'stroke-linecap="round"/>')
    if borders:
        out.append(f'<path d="{"".join(borders)}" fill="none" stroke="{th["border"]}" stroke-width="{_f(0.7 * s)}" '
                   f'stroke-dasharray="{_f(4 * s)} {_f(2 * s)} {_f(1 * s)} {_f(2 * s)}"/>')
    return out


def draw_graticule(view: View, th: dict[str, Any], s: float) -> list[str]:
    lon0, lon1 = view.lon_range()
    lat0, lat1 = view.lat_range()
    span = max(lon1 - lon0, 1)
    step = next((st for st in (1, 2, 5, 10, 15, 20, 30, 45) if span / st <= 9), 60)
    out = []
    d = []
    labels = []
    fs = 6.2 * s
    lon = math.ceil(lon0 / step) * step
    while lon <= lon1:
        px, _ = view.p(lon, 0)
        d.append(f"M{_f(px)} {_f(view.y)}V{_f(view.y + view.h)}")
        lab = f"{abs(int(lon)) if lon == int(lon) else abs(lon)}°{'W' if lon < 0 else 'E' if lon > 0 else ''}"
        labels.append(f'<text x="{_f(px)}" y="{_f(view.y + view.h - 4 * s)}" text-anchor="middle">{lab}</text>')
        lon += step
    lat = math.ceil(lat0 / step) * step
    while lat <= lat1:
        if -84 < lat < 84:
            _, py = view.p(0, lat)
            d.append(f"M{_f(view.x)} {_f(py)}H{_f(view.x + view.w)}")
            lab = f"{abs(int(lat))}°{'S' if lat < 0 else 'N' if lat > 0 else ''}"
            labels.append(f'<text x="{_f(view.x + 4 * s)}" y="{_f(py - 2.5 * s)}">{lab}</text>')
        lat += step
    out.append(f'<path d="{"".join(d)}" fill="none" stroke="{th["grat"]}" stroke-width="{_f(0.45 * s)}" stroke-opacity="0.75"/>')
    out.append(f'<g font-family="{_x(SANS)}" font-size="{_f(fs)}" fill="{th["muted"]}" fill-opacity="0.8" '
               f'letter-spacing="{_f(0.4 * s)}">{"".join(labels)}</g>')
    return out


ARC_LIFT_RATIO = 0.075  # quadratic-Bezier control-point lift as a share of the chord length
ARC_LIFT_MAX = 56.0     # soft cap (points at 1296-wide scale): long hops still bow gracefully
ARC_LIFT_MIN = 2.4      # ... and short hops still show a delicate curve


def arc_lift(length: float, s: float) -> float:
    """Control-point lift in page units for a chord of `length` page units."""
    return min(max(length * ARC_LIFT_RATIO, ARC_LIFT_MIN * s), ARC_LIFT_MAX * s)


def arc_geom(view: View, f: dict[str, Any], t: dict[str, Any], s: float = 1.0) -> tuple[float, float, float, float, float, float] | None:
    """(x1, y1, cx, cy, x2, y2) of the quadratic arc, or None for a (near) zero-length hop."""
    (x1, y1), (x2, y2) = view.p(f["lon"], f["lat"]), view.p(t["lon"], t["lat"])
    length = math.hypot(x2 - x1, y2 - y1)
    if length < 2.0:
        return None
    nx, ny = -(y2 - y1) / length, (x2 - x1) / length
    if ny > 0:  # bow toward the top of the page
        nx, ny = -nx, -ny
    bend = arc_lift(length, s) * 2  # the curve's apex sits at half the control-point offset
    return x1, y1, (x1 + x2) / 2 + nx * bend, (y1 + y2) / 2 + ny * bend, x2, y2


def arc_path(view: View, f: dict[str, Any], t: dict[str, Any], s: float = 1.0) -> tuple[str, tuple[float, float]] | None:
    """Gentle quadratic arc between two places: bows toward the top of the page; long hops keep a graceful curve."""
    g = arc_geom(view, f, t, s)
    if not g:
        return None
    x1, y1, cx, cy, x2, y2 = g
    return f"M{_f(x1)} {_f(y1)}Q{_f(cx)} {_f(cy)} {_f(x2)} {_f(y2)}", ((x1 + 2 * cx + x2) / 4, (y1 + 2 * cy + y2) / 4)


def route_samples(view: View, prep: dict[str, Any], s: float, step: float = 7.0) -> list[tuple[float, float]]:
    """Points along every arc (about one per `step*s` page units) so labels can steer clear of lines."""
    pts: list[tuple[float, float]] = []
    for e in prep["edges"]:
        g = arc_geom(view, e["from"], e["to"], s)
        if not g:
            continue
        x1, y1, cx, cy, x2, y2 = g
        n = max(4, int(math.hypot(x2 - x1, y2 - y1) / (step * s)))
        for i in range(n + 1):
            u = i / n
            pts.append(((1 - u) ** 2 * x1 + 2 * (1 - u) * u * cx + u * u * x2,
                        (1 - u) ** 2 * y1 + 2 * (1 - u) * u * cy + u * u * y2))
    return pts


def gen_color(th: dict[str, Any], gen: int | None) -> str:
    gens = th["gens"]
    return gens[(gen if isinstance(gen, int) and gen >= 0 else 0) % len(gens)]


def draw_routes(view: View, prep: dict[str, Any], th: dict[str, Any], s: float) -> list[str]:
    """Delicate migration arcs: soft halo, fine coloured line, tiny direction chevrons. Drawn before the pins."""
    out_halo, out_line, out_chev = [], [], []
    edges = sorted(prep["edges"], key=lambda e: (-(e.get("generation") or 0), e.get("kind") != "life"))
    for e in edges:
        res = arc_path(view, e["from"], e["to"], s)
        if not res:
            continue
        d, mid = res
        col = gen_color(th, e.get("generation"))
        if e.get("kind") == "life":
            out_line.append(f'<path d="{d}" fill="none" stroke="{col}" stroke-width="{_f(0.95 * s)}" stroke-opacity="0.8" '
                            f'stroke-dasharray="{_f(2.8 * s)} {_f(2.4 * s)}" stroke-linecap="round"/>')
        else:
            out_halo.append(f'<path d="{d}"/>')
            out_line.append(f'<path d="{d}" fill="none" stroke="{col}" stroke-width="{_f(1.55 * s)}" stroke-opacity="0.92" '
                            f'stroke-linecap="round"/>')
            # parent place -> child place is the direction the family moved
            (fx, fy), (tx, ty) = view.p(e["from"]["lon"], e["from"]["lat"]), view.p(e["to"]["lon"], e["to"]["lat"])
            ln = math.hypot(tx - fx, ty - fy)
            if ln > 70 * s:
                ux, uy = (fx - tx) / ln, (fy - ty) / ln
                px_, py_ = -uy, ux
                r = 3.0 * s
                bx, by = mid[0] - ux * r, mid[1] - uy * r
                out_chev.append(f'<path d="M{_f(bx + px_ * r * 0.8)} {_f(by + py_ * r * 0.8)}L{_f(mid[0] + ux * r * 0.6)} {_f(mid[1] + uy * r * 0.6)}'
                                f'L{_f(bx - px_ * r * 0.8)} {_f(by - py_ * r * 0.8)}"/>')
    out = []
    if out_halo:
        out.append(f'<g fill="none" stroke="{th["paper"]}" stroke-width="{_f(3.4 * s)}" stroke-opacity="0.5" '
                   f'stroke-linecap="round">{"".join(out_halo)}</g>')
    out.extend(out_line)
    if out_chev:
        out.append(f'<g fill="none" stroke="{th["ink"]}" stroke-opacity="0.55" stroke-width="{_f(0.9 * s)}" '
                   f'stroke-linecap="round" stroke-linejoin="round">{"".join(out_chev)}</g>')
    return out


def draw_pins(view: View, prep: dict[str, Any], th: dict[str, Any], s: float) -> tuple[list[str], list[tuple[float, float, float]]]:
    groups: dict[tuple[float, float, str], dict[str, Any]] = {}
    anchor = prep.get("anchor")
    for m in prep["markers"]:
        if m is anchor:
            continue
        key = (round(m["lat"], 3), round(m["lon"], 3), m.get("kind") or "birth")
        g = groups.setdefault(key, {"lat": m["lat"], "lon": m["lon"], "kind": key[2], "n": 0, "gen": m.get("generation")})
        g["n"] += 1
        if isinstance(m.get("generation"), int) and (g["gen"] is None or m["generation"] > g["gen"]):
            g["gen"] = m["generation"]
    out, boxes = [], []
    for g in sorted(groups.values(), key=lambda g: (g["kind"] != "burial", -g["n"])):
        px, py = view.p(g["lon"], g["lat"])
        r = (3.1 + 1.1 * math.log2(g["n"])) * s
        col = gen_color(th, g["gen"])
        if g["kind"] == "burial":
            rr = r * 1.15
            out.append(f'<path d="M{_f(px)} {_f(py - rr)}L{_f(px + rr)} {_f(py)}L{_f(px)} {_f(py + rr)}L{_f(px - rr)} {_f(py)}Z" '
                       f'fill="{th["paper"]}" stroke="{col}" stroke-width="{_f(1.3 * s)}" stroke-linejoin="round"/>')
            out.append(f'<circle cx="{_f(px)}" cy="{_f(py)}" r="{_f(rr * 0.32)}" fill="{col}"/>')
        else:
            out.append(f'<circle cx="{_f(px)}" cy="{_f(py)}" r="{_f(r)}" fill="{col}" stroke="{th["paper"]}" stroke-width="{_f(1.1 * s)}"/>')
        boxes.append((px, py, r * 1.3))
    if anchor:
        px, py = view.p(anchor["lon"], anchor["lat"])
        out.append(star_pin(px, py, 7.2 * s, th, s))
        boxes.append((px, py, 9.5 * s))
    return out, boxes


def star_pin(cx: float, cy: float, r: float, th: dict[str, Any], s: float) -> str:
    """'You (birthplace)' anchor: a five-point star in a fine ring."""
    pts = []
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5
        rr = r if i % 2 == 0 else r * 0.45
        pts.append(f"{_f(cx + rr * math.cos(ang))} {_f(cy + rr * math.sin(ang))}")
    return (f'<g class="lc-anchor"><circle cx="{_f(cx)}" cy="{_f(cy)}" r="{_f(r * 1.32)}" fill="{th["paper"]}" '
            f'stroke="{th["accent"]}" stroke-width="{_f(1.1 * s)}"/>'
            f'<path d="M{"L".join(pts)}Z" fill="{th["accent"]}" stroke="{th["ink"]}" stroke-width="{_f(0.6 * s)}" '
            f'stroke-linejoin="round"/></g>')


def _overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 0) -> bool:
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


def draw_labels(view: View, prep: dict[str, Any], th: dict[str, Any], s: float, pins: list[tuple[float, float, float]],
                max_labels: int, route_pts: list[tuple[float, float]] | None = None) -> tuple[list[str], int]:
    places = [p for p in prep["places"] if p["name"]]
    if not places:
        return [], 0
    oldest = min(places, key=lambda p: min(p["years"]) if p["years"] else 9999)
    for p in places:
        p["score"] = (p["count"] + len(p["people"]) * 1.5 + (3 if p is oldest else 0) + len(p["gens"]) * 0.3
                      + (50 if p.get("hasAnchor") else 0))
    places.sort(key=lambda p: -p["score"])
    fs, fs2 = 8.6 * s, 6.8 * s
    occupied = [(x - r, y - r, x + r, y + r) for x, y, r in pins]
    inner = (view.x + 8 * s, view.y + 8 * s, view.x + view.w - 8 * s, view.y + view.h - 16 * s)
    out, placed = [], 0
    track = 0.5 * s
    for p in places:
        if placed >= max_labels:
            break
        px, py = view.p(p["lon"], p["lat"])
        if not (inner[0] <= px <= inner[2] and inner[1] <= py <= inner[3]):
            continue
        name = p["name"].upper()
        yrs = sorted(p["years"])
        sub = (f"{yrs[0]}–{yrs[-1]}" if yrs and yrs[0] != yrs[-1] else str(yrs[0]) if yrs else "")
        w = max(text_width(name, fs, "sans", track), text_width(sub, fs2 * 1.15, "serif"))
        h = fs + fs2 + 2 * s
        gap = 6 * s
        cands = []
        for dist, leader in ((gap, False), (gap + 16 * s, True), (gap + 32 * s, True), (gap + 50 * s, True)):
            for ang in (0, 180, -40, 40, 220, 140, -90, 90, -20, 200, 20, 160):
                dx, dy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
                ax = px + dx * dist
                ay = py + dy * dist
                if dx > 0.3:
                    x0 = ax
                elif dx < -0.3:
                    x0 = ax - w
                else:
                    x0 = ax - w / 2
                if dy > 0.3:
                    y0 = ay
                elif dy < -0.3:
                    y0 = ay - h
                else:
                    y0 = ay - h / 2
                cands.append(((x0, y0, x0 + w, y0 + h), leader, (ax, ay), dist))
        best = None
        for box, leader, anchor, dist in cands:
            if box[0] < inner[0] or box[2] > inner[2] or box[1] < inner[1] or box[3] > inner[3]:
                continue
            if any(_overlap(box, o, 1.5 * s) for o in occupied):
                continue
            cross = sum(1 for qx, qy in route_pts or () if box[0] - s <= qx <= box[2] + s and box[1] - s <= qy <= box[3] + s)
            cost = cross + (dist - gap) / (6 * s) * 0.7  # a clear, close spot beats a far one; a far clear one beats a crossed one
            if best is None or cost < best[0]:
                best = (cost, box, leader, anchor)
            if cross == 0 and dist == gap:
                break
        if best is not None:
            _c, box, leader, anchor = best
            occupied.append(box)
            anchor_x = "start" if box[0] >= px - 0.5 else "end" if box[2] <= px + 0.5 else "middle"
            tx = box[0] if anchor_x == "start" else box[2] if anchor_x == "end" else (box[0] + box[2]) / 2
            if leader:
                lx = min(max(px, box[0]), box[2])
                ly = box[1] if py < box[1] else box[3] if py > box[3] else (box[1] + box[3]) / 2
                out.append(f'<path d="M{_f(px)} {_f(py)}L{_f(lx)} {_f(ly)}" stroke="{th["muted"]}" stroke-width="{_f(0.5 * s)}" fill="none"/>')
            out.append(f'<text x="{_f(tx)}" y="{_f(box[1] + fs * 0.85)}" text-anchor="{anchor_x}" font-family="{_x(SANS)}" '
                       f'font-weight="500" font-size="{_f(fs)}" letter-spacing="{_f(track)}" fill="{th["ink"]}" '
                       f'stroke="{th["paper"]}" stroke-width="{_f(2.4 * s)}" stroke-linejoin="round" paint-order="stroke">{_x(name)}</text>')
            if sub:
                out.append(f'<text x="{_f(tx)}" y="{_f(box[1] + fs + fs2 * 0.95)}" text-anchor="{anchor_x}" font-family="{_x(SERIF)}" '
                           f'font-style="italic" font-weight="600" font-size="{_f(fs2 * 1.15)}" fill="{th["muted"]}" '
                           f'stroke="{th["paper"]}" stroke-width="{_f(2 * s)}" stroke-linejoin="round" paint-order="stroke">{_x(sub)}</text>')
            placed += 1
    return out, placed


def watermark(W: float, H: float, th: dict[str, Any], s: float) -> str:
    text = f"{brand.BRAND_NAME.upper()} · PREVIEW"
    fs = 26 * s
    tw = text_width(text, fs, "sans", 6 * s) + 90 * s
    th_ = 150 * s
    return (f'<defs><pattern id="lc-wm" patternUnits="userSpaceOnUse" width="{_f(tw)}" height="{_f(th_)}" '
            f'patternTransform="rotate(-30)"><text x="0" y="{_f(th_ / 2)}" font-family="{_x(SANS)}" font-weight="600" '
            f'font-size="{_f(fs)}" letter-spacing="{_f(6 * s)}" fill="{th["ink"]}">{_x(text)}</text>'
            f'<text x="{_f(tw / 2)}" y="{_f(th_)}" font-family="{_x(SANS)}" font-weight="600" font-size="{_f(fs)}" '
            f'letter-spacing="{_f(6 * s)}" fill="{th["ink"]}">{_x(text)}</text></pattern></defs>'
            f'<rect class="lc-watermark" x="0" y="0" width="{_f(W)}" height="{_f(H)}" fill="url(#lc-wm)" fill-opacity="0.16"/>')


# --------------------------------------------------------------------- poster


def normalize_options(data: dict[str, Any], opts: dict[str, Any] | None) -> dict[str, Any]:
    opts = opts or {}
    size = str(opts.get("size") or DEFAULT_SIZE).lower().replace("×", "x").replace(" ", "")
    if size not in SIZES:
        raise ValueError(f"size must be one of {', '.join(SIZES)}.")
    theme = str(opts.get("theme") or DEFAULT_THEME).strip().lower()
    theme = THEME_ALIASES.get(theme, theme)
    if theme not in THEMES:
        raise ValueError(f"theme must be one of {', '.join(THEMES)}.")
    title = clean_text(opts.get("title"), 70) or default_title(data)
    subtitle = opts.get("subtitle")
    subtitle = brand.TAGLINE if subtitle is None else clean_text(subtitle, 110)
    return {"size": size, "theme": theme, "title": title, "subtitle": subtitle}


def render_svg(data: dict[str, Any], opts: dict[str, Any] | None = None, watermarked: bool = True) -> str:
    o = normalize_options(data, opts)
    th = THEMES[o["theme"]]
    win, hin = SIZES[o["size"]]
    W, H = win * UNITS_PER_INCH, hin * UNITS_PER_INCH
    s = W / 1296.0
    prep = prepare(data)
    out: list[str] = []
    out.append(f'<svg xmlns="http://www.w3.org/2000/svg" width="{win}in" height="{hin}in" viewBox="0 0 {_f(W)} {_f(H)}" '
               f'data-size="{o["size"]}" data-theme="{o["theme"]}" data-watermarked="{"true" if watermarked else "false"}">')
    out.append(f"<title>{_x(o['title'])} · {brand.BRAND_NAME} poster</title>")
    out.append(f'<defs><radialGradient id="lc-paper" cx="50%" cy="45%" r="75%"><stop offset="0" stop-color="{th["paper"]}"/>'
               f'<stop offset="1" stop-color="{th["paper2"]}"/></radialGradient></defs>')
    out.append(f'<rect width="{_f(W)}" height="{_f(H)}" fill="url(#lc-paper)"/>')

    # Frame: bold outer rule + hairline inner rule + corner ornaments.
    m1, m2 = 34 * s, 44 * s
    out.append(f'<rect x="{_f(m1)}" y="{_f(m1)}" width="{_f(W - 2 * m1)}" height="{_f(H - 2 * m1)}" fill="none" '
               f'stroke="{th["ink"]}" stroke-width="{_f(2.6 * s)}"/>')
    out.append(f'<rect x="{_f(m2)}" y="{_f(m2)}" width="{_f(W - 2 * m2)}" height="{_f(H - 2 * m2)}" fill="none" '
               f'stroke="{th["ink"]}" stroke-width="{_f(0.6 * s)}"/>')
    for cx, cy in ((m1, m1), (W - m1, m1), (m1, H - m1), (W - m1, H - m1)):
        r = 5 * s
        out.append(f'<path d="M{_f(cx)} {_f(cy - r)}L{_f(cx + r)} {_f(cy)}L{_f(cx)} {_f(cy + r)}L{_f(cx - r)} {_f(cy)}Z" '
                   f'fill="{th["accent"]}" stroke="{th["ink"]}" stroke-width="{_f(0.6 * s)}"/>')

    cxp = W / 2
    left, right = 72 * s, W - 72 * s
    # ---- header
    rose_r = 30 * s
    out.append(brand.compass_rose(cxp, 116 * s, rose_r, ink=th["ink"], light=th["paper"], accent=th["accent"],
                                  font=SERIF))
    out.append(f'<text x="{_f(cxp)}" y="{_f(178 * s)}" text-anchor="middle" font-family="{_x(SANS)}" font-weight="500" '
               f'font-size="{_f(10.5 * s)}" letter-spacing="{_f(4.2 * s)}" fill="{th["muted"]}">A MAP OF ANCESTRAL ORIGINS</text>')
    tfs = 66 * s
    max_tw = right - left - 40 * s
    while text_width(o["title"], tfs, "serif") > max_tw and tfs > 30 * s:
        tfs -= 2 * s
    out.append(f'<text x="{_f(cxp)}" y="{_f(238 * s)}" text-anchor="middle" font-family="{_x(SERIF)}" font-weight="600" '
               f'font-size="{_f(tfs)}" fill="{th["ink"]}">{_x(o["title"])}</text>')
    if o["subtitle"]:
        sfs = 21 * s
        while text_width(o["subtitle"], sfs, "serif") > max_tw and sfs > 12 * s:
            sfs -= 1 * s
        out.append(f'<text x="{_f(cxp)}" y="{_f(274 * s)}" text-anchor="middle" font-family="{_x(SERIF)}" font-style="italic" '
                   f'font-weight="500" font-size="{_f(sfs)}" fill="{th["muted"]}">{_x(o["subtitle"])}</text>')
    span = date_span(prep)
    ry = 304 * s
    span_w = text_width(span, 12.5 * s, "sans", 3 * s) if span else 0
    gapw = span_w / 2 + 26 * s
    out.append(f'<path d="M{_f(cxp - 250 * s)} {_f(ry)}H{_f(cxp - gapw)}M{_f(cxp + gapw)} {_f(ry)}H{_f(cxp + 250 * s)}" '
               f'stroke="{th["accent"]}" stroke-width="{_f(0.8 * s)}"/>')
    for sx in (-1, 1):
        dx = cxp + sx * (gapw - 9 * s)
        r = 3.2 * s
        out.append(f'<path d="M{_f(dx)} {_f(ry - r)}L{_f(dx + r)} {_f(ry)}L{_f(dx)} {_f(ry + r)}L{_f(dx - r)} {_f(ry)}Z" fill="{th["accent"]}"/>')
    if span:
        out.append(f'<text x="{_f(cxp)}" y="{_f(ry + 4.4 * s)}" text-anchor="middle" font-family="{_x(SANS)}" font-weight="500" '
                   f'font-size="{_f(12.5 * s)}" letter-spacing="{_f(3 * s)}" fill="{th["ink"]}">{_x(span)}</text>')

    # ---- vertical budget
    map_top = 330 * s
    footer_h = 92 * s
    legend_h = 118 * s
    avail = H - map_top - footer_h - legend_h
    mw = right - left
    bounds = frame_bounds(prep)
    desired = mw * (bounds[3] - bounds[2]) / (bounds[1] - bounds[0])
    min_map = avail * 0.6
    n_named = len([p for p in prep["places"] if p["name"]])
    register_need = (54 + math.ceil(n_named / 3) * 17) * s if n_named >= 4 else 0
    mh = max(min_map, min(avail, desired))
    if register_need and avail - mh >= 110 * s:
        mh = max(min_map, avail - register_need)  # give unused register space back to the map
    register_h = avail - mh
    if register_h < 110 * s or not register_need:
        mh, register_h = avail, 0
    view = fit_view(bounds, left, map_top, mw, mh)

    # ---- map panel
    out.append(f'<defs><clipPath id="lc-map-clip"><rect x="{_f(left)}" y="{_f(map_top)}" width="{_f(mw)}" height="{_f(mh)}"/></clipPath></defs>')
    out.append(f'<g clip-path="url(#lc-map-clip)">')
    out.append(f'<rect x="{_f(left)}" y="{_f(map_top)}" width="{_f(mw)}" height="{_f(mh)}" fill="{th["ocean"]}"/>')
    out.extend(draw_graticule(view, th, s))
    out.extend(draw_basemap(view, th, s))
    out.extend(draw_routes(view, prep, th, s))
    pins_svg, pin_boxes = draw_pins(view, prep, th, s)
    out.extend(pins_svg)
    max_labels = 20 if o["size"] == "18x24" else 28
    labels_svg, n_labels = draw_labels(view, prep, th, s, pin_boxes, max_labels, route_samples(view, prep, s))
    out.extend(labels_svg)
    if not prep["markers"]:
        out.append(f'<text x="{_f(cxp)}" y="{_f(map_top + mh / 2)}" text-anchor="middle" font-family="{_x(SERIF)}" '
                   f'font-style="italic" font-size="{_f(24 * s)}" fill="{th["muted"]}">No mapped places yet</text>')
    # small compass in the map corner
    out.append(f'<g opacity="0.9">' + brand.compass_rose(right - 40 * s, map_top + 46 * s, 22 * s, ink=th["ink"],
                                                         light=th["paper"], accent=th["accent"], font=SERIF) + "</g>")
    out.append("</g>")
    out.append(f'<rect x="{_f(left)}" y="{_f(map_top)}" width="{_f(mw)}" height="{_f(mh)}" fill="none" stroke="{th["ink"]}" '
               f'stroke-width="{_f(1.1 * s)}"/>')
    out.append(f'<rect x="{_f(left - 4 * s)}" y="{_f(map_top - 4 * s)}" width="{_f(mw + 8 * s)}" height="{_f(mh + 8 * s)}" '
               f'fill="none" stroke="{th["ink"]}" stroke-width="{_f(0.45 * s)}"/>')

    # ---- register of places (only when the map leaves room)
    y = map_top + mh
    if register_h:
        out.extend(draw_register(prep, th, s, left, right, y + 26 * s, register_h - 30 * s))
        y += register_h

    # ---- summary + legend
    n_people = len(prep["people"])
    n_gen = len(prep["gens"])
    n_places = len(prep["places"])
    n_countries = len(prep["countries"])
    bits = [f"{n_people} ANCESTOR{'S' if n_people != 1 else ''}", f"{n_gen} GENERATION{'S' if n_gen != 1 else ''}",
            f"{n_places} PLACE{'S' if n_places != 1 else ''}"]
    if n_countries > 1:
        bits.append(f"{n_countries} COUNTRIES")
    out.append(f'<text x="{_f(cxp)}" y="{_f(y + 36 * s)}" text-anchor="middle" font-family="{_x(SANS)}" font-weight="500" '
               f'font-size="{_f(11 * s)}" letter-spacing="{_f(3.2 * s)}" fill="{th["ink"]}">{_x("  ·  ".join(bits))}</text>')
    out.extend(draw_legend(prep, th, s, cxp, y + 64 * s, right - left))

    # ---- footer / maker mark
    fy = H - 66 * s
    out.append(f'<path d="M{_f(left)} {_f(fy - 18 * s)}H{_f(right)}" stroke="{th["ink"]}" stroke-width="{_f(0.5 * s)}" stroke-opacity="0.6"/>')
    out.append(brand.compass_rose(left + 9 * s, fy, 8.5 * s, ink=th["ink"], light=th["paper"], accent=th["accent"],
                                  north_label=False, ticks=False))
    out.append(f'<text x="{_f(left + 24 * s)}" y="{_f(fy + 3.4 * s)}" font-family="{_x(SANS)}" font-weight="600" '
               f'font-size="{_f(9 * s)}" letter-spacing="{_f(3 * s)}" fill="{th["ink"]}">{brand.BRAND_NAME.upper()}</text>')
    out.append(f'<text x="{_f(cxp)}" y="{_f(fy + 3.4 * s)}" text-anchor="middle" font-family="{_x(SERIF)}" font-style="italic" '
               f'font-weight="500" font-size="{_f(11 * s)}" fill="{th["muted"]}">{_x(brand.TAGLINE)}</text>')
    out.append(f'<text x="{_f(right)}" y="{_f(fy + 3.4 * s)}" text-anchor="end" font-family="{_x(SANS)}" '
               f'font-size="{_f(6.8 * s)}" letter-spacing="{_f(0.8 * s)}" fill="{th["muted"]}">'
               f'{brand.DOMAIN.upper()} · BASEMAP: NATURAL EARTH (PUBLIC DOMAIN)</text>')

    if watermarked:
        out.append(watermark(W, H, th, s))
    out.append("</svg>")
    return "".join(out)


def draw_register(prep: dict[str, Any], th: dict[str, Any], s: float, left: float, right: float, y: float, h: float) -> list[str]:
    places = [p for p in prep["places"] if p["name"]]
    places.sort(key=lambda p: (min(p["years"]) if p["years"] else 9999, p["name"]))
    out = []
    cx = (left + right) / 2
    out.append(f'<text x="{_f(cx)}" y="{_f(y)}" text-anchor="middle" font-family="{_x(SANS)}" font-weight="500" '
               f'font-size="{_f(9.5 * s)}" letter-spacing="{_f(3.6 * s)}" fill="{th["muted"]}">REGISTER OF PLACES</text>')
    row_h = 17 * s
    top = y + 20 * s
    rows = max(int((h - 24 * s) // row_h), 0)
    if rows <= 0:
        return out
    cols = 3
    capacity = rows * cols
    shown = places[:capacity]
    if not shown:
        return out
    rows = math.ceil(len(shown) / cols)
    colw = (right - left - 40 * s) / cols
    fs = 11.5 * s
    for i, p in enumerate(shown):
        c, r = divmod(i, rows)
        x0 = left + 20 * s + c * colw
        yy = top + r * row_h + fs * 0.8
        yrs = sorted(p["years"])
        yr = f"{yrs[0]}" + (f"–{yrs[-1]}" if yrs and yrs[-1] != yrs[0] else "") if yrs else ""
        name = p["name"]
        maxw = colw - text_width(yr, 8 * s, "sans") - 24 * s
        while text_width(name, fs, "serif") > maxw and len(name) > 4:
            name = name[:-2].rstrip(", ") + "…"
        col = gen_color(th, max(p["gens"]) if p["gens"] else 0)
        out.append(f'<circle cx="{_f(x0)}" cy="{_f(yy - fs * 0.3)}" r="{_f(2.4 * s)}" fill="{col}"/>')
        out.append(f'<text x="{_f(x0 + 8 * s)}" y="{_f(yy)}" font-family="{_x(SERIF)}" font-weight="600" font-size="{_f(fs)}" '
                   f'fill="{th["ink"]}">{_x(name)}</text>')
        out.append(f'<text x="{_f(x0 + colw - 16 * s)}" y="{_f(yy)}" text-anchor="end" font-family="{_x(SANS)}" '
                   f'font-size="{_f(8 * s)}" letter-spacing="{_f(0.6 * s)}" fill="{th["muted"]}">{_x(yr)}</text>')
        # dotted leader between name and year
        lx0 = x0 + 8 * s + text_width(name, fs, "serif") + 4 * s
        lx1 = x0 + colw - 16 * s - text_width(yr, 8 * s, "sans", 0.6 * s) - 4 * s
        if lx1 - lx0 > 8 * s:
            out.append(f'<path d="M{_f(lx0)} {_f(yy - 1.5 * s)}H{_f(lx1)}" stroke="{th["muted"]}" stroke-width="{_f(0.6 * s)}" '
                       f'stroke-dasharray="{_f(0.6 * s)} {_f(2.4 * s)}" stroke-linecap="round" stroke-opacity="0.7"/>')
    return out


def draw_legend(prep: dict[str, Any], th: dict[str, Any], s: float, cx: float, y: float, width: float) -> list[str]:
    out = []
    items = [(gen_color(th, g), generation_label(g, prep["scheme"])) for g in prep["gens"]][:9]
    fs = 10 * s
    sw = 18 * s
    def row(entries: list[tuple[str, str, str]], yy: float) -> None:
        widths = [sw + 6 * s + text_width(lbl, fs, "sans", 0.5 * s) for _k, _c, lbl in entries]
        total = sum(widths) + 22 * s * (len(entries) - 1)
        x = cx - total / 2
        for (kind, col, lbl), w in zip(entries, widths):
            if kind == "gen":
                out.append(f'<path d="M{_f(x)} {_f(yy - 3.5 * s)}q{_f(sw / 2)} {_f(-6 * s)} {_f(sw)} 0" fill="none" stroke="{col}" '
                           f'stroke-width="{_f(2.4 * s)}" stroke-linecap="round"/>')
            elif kind == "birth":
                out.append(f'<circle cx="{_f(x + sw / 2)}" cy="{_f(yy - 3.5 * s)}" r="{_f(3.6 * s)}" fill="{col}" '
                           f'stroke="{th["paper"]}" stroke-width="{_f(1 * s)}"/>')
            elif kind == "burial":
                r, mx, my = 4 * s, x + sw / 2, yy - 3.5 * s
                out.append(f'<path d="M{_f(mx)} {_f(my - r)}L{_f(mx + r)} {_f(my)}L{_f(mx)} {_f(my + r)}L{_f(mx - r)} {_f(my)}Z" '
                           f'fill="{th["paper"]}" stroke="{col}" stroke-width="{_f(1.2 * s)}"/>'
                           f'<circle cx="{_f(mx)}" cy="{_f(my)}" r="{_f(r * 0.32)}" fill="{col}"/>')
            elif kind == "anchor":
                out.append(star_pin(x + sw / 2, yy - 3.5 * s, 4.6 * s, th, s))
            elif kind == "life":
                out.append(f'<path d="M{_f(x)} {_f(yy - 3.5 * s)}H{_f(x + sw)}" stroke="{col}" stroke-width="{_f(1.2 * s)}" '
                           f'stroke-dasharray="{_f(3 * s)} {_f(2.4 * s)}"/>')
            out.append(f'<text x="{_f(x + sw + 6 * s)}" y="{_f(yy)}" font-family="{_x(SANS)}" font-size="{_f(fs)}" '
                       f'letter-spacing="{_f(0.5 * s)}" fill="{th["ink"]}">{_x(lbl)}</text>')
            x += w + 22 * s

    gens = [("gen", c, l) for c, l in items]
    if gens:
        per = 5
        for i in range(0, len(gens), per):
            row(gens[i:i + per], y + (i // per) * 20 * s)
        y += (math.ceil(len(gens) / per)) * 20 * s
    # Only list what the map actually plots (current maps are birthplaces + parent links only).
    keys = [("birth", th["muted"], "Birthplace")]
    if any(m.get("kind") == "burial" for m in prep["markers"]):
        keys.append(("burial", th["muted"], "Burial place"))
    keys.append(("gen", th["muted"], "Child → parent migration"))
    if any(e.get("kind") == "life" for e in prep["edges"]):
        keys.append(("life", th["muted"], "Birth → burial"))
    if prep.get("anchor"):
        keys.insert(0, ("anchor", th["accent"], "You (birthplace)"))
    row(keys, y + 6 * s)
    return out


# --------------------------------------------------------------------- export


def png_dpi(size: str, requested: int | None = None) -> int:
    """Highest DPI (<= requested, default 300) that stays under POSTER_PNG_MAX_PIXELS."""
    win, hin = SIZES[size]
    want = int(requested or os.environ.get("POSTER_PNG_DPI") or 300)
    max_px = int(os.environ.get("POSTER_PNG_MAX_PIXELS") or 40_000_000)
    dpi = max(24, min(want, 300))
    while dpi > 24 and win * dpi * hin * dpi > max_px:
        dpi -= 10
    return dpi


def convert(svg: str, fmt: str, size: str, dpi: int | None = None, timeout: int = 150) -> bytes:
    """svg -> svg(outlined)/png/pdf with rsvg-convert in a private temp dir (deleted afterwards)."""
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {', '.join(FORMATS)}.")
    exe = shutil.which("rsvg-convert")
    if not exe:
        raise RuntimeError("Poster export needs rsvg-convert (librsvg2-bin), which isn't installed on this server.")
    tmp = tempfile.mkdtemp(prefix="lc-poster-")
    try:
        os.chmod(tmp, 0o700)
        src = os.path.join(tmp, "poster.svg")
        dst = os.path.join(tmp, "poster." + fmt)
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(svg)
        cmd = [exe, "-f", fmt, "-o", dst]
        if fmt == "png":
            d = png_dpi(size, dpi)
            cmd += ["-d", str(d), "-p", str(d)]
        cmd.append(src)
        env = dict(os.environ)
        if FONTCONFIG_FILE.exists():
            env["FONTCONFIG_FILE"] = str(FONTCONFIG_FILE)
        with _convert_lock:
            proc = subprocess.run(cmd, capture_output=True, timeout=timeout, env=env)
        if proc.returncode != 0:
            raise RuntimeError("Poster conversion failed: " + proc.stderr.decode("utf-8", "replace")[-300:])
        with open(dst, "rb") as fh:
            body = fh.read()
        if fmt == "svg":  # keep the physical print size on the outlined SVG
            win, hin = SIZES[size]

            def fix(m: re.Match[bytes]) -> bytes:
                tag = re.sub(rb'\swidth="[^"]*"', b' width="%din"' % win, m.group(0), count=1)
                return re.sub(rb'\sheight="[^"]*"', b' height="%din"' % hin, tag, count=1)

            body = re.sub(rb"<svg\b[^>]*>", fix, body, count=1)
        return body
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def export(data: dict[str, Any], opts: dict[str, Any] | None, fmt: str, watermarked: bool = False,
           dpi: int | None = None) -> tuple[bytes, str, str]:
    """Return (bytes, content_type, filename)."""
    o = normalize_options(data, opts)
    svg = render_svg(data, o, watermarked=watermarked)
    body = convert(svg, fmt, o["size"], dpi)
    ctype = {"svg": "image/svg+xml", "png": "image/png", "pdf": "application/pdf"}[fmt]
    slug = re.sub(r"[^a-z0-9]+", "-", o["title"].lower()).strip("-")[:40] or "family"
    return body, ctype, f"lineage-compass-poster-{slug}-{o['size']}.{fmt}"


def catalog() -> dict[str, Any]:
    return {
        "priceCents": PRICE_CENTS, "currency": "USD", "priceLabel": "$19",
        "sizes": [{"id": k, "label": f"{w} × {h} in", "widthIn": w, "heightIn": h, "pngDpi": png_dpi(k),
                   "pngPixels": [w * png_dpi(k), h * png_dpi(k)]} for k, (w, h) in SIZES.items()],
        "themes": [{"id": k, "label": v["label"], "paper": v["paper"], "ink": v["ink"], "accent": v["accent"]}
                   for k, v in THEMES.items()],
        "formats": list(FORMATS), "tools": tools_available(),
        "defaults": {"size": DEFAULT_SIZE, "theme": DEFAULT_THEME, "subtitle": brand.TAGLINE},
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Render a Lineage Compass poster from a map JSON.")
    ap.add_argument("map_json")
    ap.add_argument("output", help="output path (.svg, .png or .pdf)")
    ap.add_argument("--size", default=DEFAULT_SIZE, choices=list(SIZES))
    ap.add_argument("--theme", default=DEFAULT_THEME, choices=list(THEMES))
    ap.add_argument("--title")
    ap.add_argument("--subtitle")
    ap.add_argument("--dpi", type=int)
    ap.add_argument("--watermark", action="store_true", help="add the PREVIEW watermark")
    ap.add_argument("--raw-svg", action="store_true", help="write the layout SVG (live text) instead of outlined SVG")
    args = ap.parse_args()
    data = json.loads(Path(args.map_json).read_text(encoding="utf-8"))
    opts = {"size": args.size, "theme": args.theme, "title": args.title, "subtitle": args.subtitle}
    fmt = Path(args.output).suffix.lstrip(".").lower()
    t = time.time()
    if fmt == "svg" and args.raw_svg:
        Path(args.output).write_text(render_svg(data, opts, watermarked=args.watermark), encoding="utf-8")
    else:
        body, _ctype, _name = export(data, opts, fmt, watermarked=args.watermark, dpi=args.dpi)
        Path(args.output).write_bytes(body)
    print(f"Wrote {args.output} in {time.time() - t:.2f}s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

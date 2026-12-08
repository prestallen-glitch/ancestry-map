#!/usr/bin/env python3
"""Lineage Compass rebrand, printable poster pipeline, entitlements and tile config tests.

    python3 scripts/test_poster_and_brand.py

No network and no real payments: a tiny mock stands in for Stripe, and app servers run
on 127.0.0.1 with temporary data dirs. PNG/PDF/SVG export checks need rsvg-convert
(librsvg2-bin), which the Dockerfile installs.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

import brand  # noqa: E402
import geocode_places as gp  # noqa: E402
import poster_entitlement as pe  # noqa: E402
import poster_renderer as pr  # noqa: E402
from test_hosted_mode import Client, start_server  # noqa: E402
from test_oauth_and_gedcomx import free_port  # noqa: E402

RESULTS: list[tuple[bool, str]] = []
SVG_NS = "{http://www.w3.org/2000/svg}"
EXAMPLE = json.loads((PROJECT_ROOT / "data" / "example_map.json").read_text(encoding="utf-8")) \
    if (PROJECT_ROOT / "data" / "example_map.json").exists() else None
HAVE_RSVG = shutil.which("rsvg-convert") is not None
ISOLATE = {"POSTER_PREVIEW_UNLOCK_CODE": "", "POSTER_CHECKOUT_PROVIDER": "", "STRIPE_SECRET_KEY": "",
           "STRIPE_PRICE_ID": "", "PADDLE_API_KEY": "", "PADDLE_PRICE_ID": "", "GEOAPIFY_TILE_KEY": "",
           "GEOAPIFY_TILE_STYLE": "", "GEOAPIFY_API_KEY": "", "NOMINATIM_USER_AGENT": ""}

LIVING_GED = """0 HEAD
1 CHAR UTF-8
0 @I1@ INDI
1 NAME Rosa /Livingstone/
1 SEX F
1 BIRT
2 DATE 1990
2 PLAC Provo, Utah, Utah, United States
1 FAMC @F1@
0 @I2@ INDI
1 NAME Paul /Example/
1 SEX M
1 BIRT
2 DATE 1925
2 PLAC Salt Lake City, Salt Lake, Utah, United States
1 DEAT
2 DATE 1999
2 PLAC Salt Lake City, Salt Lake, Utah, United States
1 FAMS @F1@
0 @I3@ INDI
1 NAME Martha /Hansen/
1 SEX F
1 BIRT
2 DATE 1928
2 PLAC Logan, Cache, Utah, United States
1 DEAT
2 DATE 2001
2 PLAC Logan, Cache, Utah, United States
1 FAMS @F1@
0 @F1@ FAM
1 HUSB @I2@
1 WIFE @I3@
1 CHIL @I1@
0 TRLR
"""


def check(cond: bool, label: str) -> None:
    RESULTS.append((bool(cond), label))
    print(("  PASS  " if cond else "  FAIL  ") + label, flush=True)


def parse_svg(text: str) -> ET.Element | None:
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        return None


def png_size(body: bytes) -> tuple[int, int] | None:
    if body[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", body[16:24])


def living_map() -> dict:
    """Example-style map where one person is (wrongly) still flagged living: must never be drawn."""
    data = json.loads(json.dumps(EXAMPLE))
    victim = data["people"][0]
    victim["living"] = True
    victim["name"] = "Zelda Secretliving"
    for m in data["markers"]:
        if m["personId"] == victim["id"]:
            m["name"] = "Zelda Secretliving"
            m["displayName"] = "Secretville, Nowhere"
            m["place"] = "Secretville, Nowhere"
    return data


def anchor_poster_map(include_root_birthplace: bool) -> dict:
    """LIVING_GED (living root Rosa, b. Provo) -> map data, with or without the 'You (birthplace)' anchor."""
    import parse_gedcom as pg
    tree = pg.parse_gedcom_text(LIVING_GED, "living.ged", "@I1@", 4, include_root_birthplace=include_root_birthplace)
    lookup = {gp.normalize_place("Provo, Utah, Utah, United States"): {"lat": 40.2338, "lon": -111.6585},
              gp.normalize_place("Salt Lake City, Salt Lake, Utah, United States"): {"lat": 40.7608, "lon": -111.891},
              gp.normalize_place("Logan, Cache, Utah, United States"): {"lat": 41.737, "lon": -111.8338}}
    return gp.build_map_data({k: tree[k] for k in ("meta", "people", "life_edges", "lineage_edges")}, lookup, [], False)


# --------------------------------------------------------------------- [1] brand


def test_brand_static() -> None:
    print("\n[1] Lineage Compass brand (static files)", flush=True)
    html = brand.apply_brand((PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8"))
    check("<title>Lineage Compass" in html and "<h1>Lineage Compass</h1>" in html, "index.html title + hero say Lineage Compass")
    check("Find out where you came from." in html, "tagline on the page")
    check(re.search(r'<link rel="icon" type="image/svg\+xml" href="data:image/svg\+xml,', html) is not None,
          "inline SVG compass favicon")
    check('class="brand-mark"' in html and "compass-rose" in html, "compass-rose mark in the header")
    check("© 2026 Lineage Compass" in html and "support@lineagecompass.com" in html, "footer copyright + support email")
    check("Ancestry Map" not in html, "no leftover 'Ancestry Map' copy in index.html")
    check('id="poster-btn"' in html and "Create Printable Poster" in html and "$19" in html, "poster button markup")
    check("Unlock Full-Res Poster ($19)" in html and "Have a preview code?" in html, "studio unlock + preview-code UI")
    check("Download Print PDF" in html and "Download High-Res PNG" in html and "Download SVG" in html, "studio download buttons")
    plain = re.sub(r"<[^>]+>", "", html)
    check("$19 one-time · Instant high-res SVG, PNG &amp; print-ready PDF · No subscription" in plain, "pricing/value summary copy")
    check('<script src="tiles.js"></script>' in html, "tiles.js loaded before app.js")
    rose = brand.compass_svg(64)
    check(parse_svg(rose) is not None and rose.count("<path") >= 16, "compass_svg is valid SVG with an 8-point star")
    check(brand.favicon_data_uri().startswith("data:image/svg+xml,"), "favicon data URI")
    check(gp.default_user_agent() == brand.DEFAULT_USER_AGENT ==
          "LineageCompass/1.0 (+https://lineagecompass.com; support@lineagecompass.com)", "default geocoder User-Agent")
    docker = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    check("librsvg2-bin" in docker and "docs/ops/privacy-policy-draft.md" in docker and "natural_earth_land.geojson" in docker,
          "Dockerfile installs rsvg-convert and checks legal drafts + basemap are bundled")
    ignore = (PROJECT_ROOT / ".dockerignore").read_text(encoding="utf-8")
    check(not re.search(r"^(docs|assets|data/natural_earth)", ignore, re.M), ".dockerignore doesn't exclude docs/, assets/ or the basemap")
    js = (PROJECT_ROOT / "web" / "app.js").read_text(encoding="utf-8")
    check("/api/poster/preview" in js and "/api/poster/export" in js and "/api/poster/unlock" in js
          and "/api/poster/checkout" in js, "app.js wires the poster endpoints")


# --------------------------------------------------------------------- [2] renderer


def test_renderer() -> None:
    print("\n[2] poster renderer", flush=True)
    ne = PROJECT_ROOT / "data" / "natural_earth_land.geojson"
    lic = (PROJECT_ROOT / "data" / "NATURAL_EARTH_LICENSE.txt").read_text(encoding="utf-8")
    check(ne.exists() and ne.stat().st_size < 1_500_000, f"Natural Earth basemap bundled and small ({ne.stat().st_size // 1024} KB)")
    check("public domain" in lic.lower() and "naturalearthdata.com" in lic, "Natural Earth license/attribution file")
    layers = {layer for layer, *_ in pr.load_basemap()}
    check({"land", "lake", "border", "state"} <= layers, f"basemap layers {sorted(layers)}")
    if not EXAMPLE:
        check(False, "data/example_map.json missing (run serve_map.py once)")
        return
    check(pr.default_title(EXAMPLE) == "The Example Family", f"default title from the parents' surname ({pr.default_title(EXAMPLE)})")
    for size, (w, h) in pr.SIZES.items():
        for theme in pr.THEMES:
            svg = pr.render_svg(EXAMPLE, {"size": size, "theme": theme}, watermarked=(theme == "heirloom"))
            root = parse_svg(svg)
            ok = (root is not None and root.get("width") == f"{w}in" and root.get("height") == f"{h}in"
                  and root.get("viewBox") == f"0 0 {w * 72} {h * 72}" and root.get("data-theme") == theme)
            check(ok, f"{size} {theme}: valid SVG, {w}x{h} in, viewBox in points")
    svg_wm = pr.render_svg(EXAMPLE, {}, watermarked=True)
    svg_clean = pr.render_svg(EXAMPLE, {}, watermarked=False)
    check("lc-watermark" in svg_wm and "LINEAGE COMPASS · PREVIEW" in svg_wm, "watermarked preview has the diagonal PREVIEW pattern")
    check("lc-watermark" not in svg_clean and "PREVIEW" not in svg_clean, "full-res render has no watermark")
    th = pr.THEMES["heirloom"]
    check(f'fill="{th["land"]}"' in svg_clean and "lc-map-clip" in svg_clean, "Natural Earth land drawn inside the clipped map panel")
    check("tile.openstreetmap" not in svg_clean and "<image" not in svg_clean, "no raster tiles or images in the poster")
    check("The Example Family" in svg_clean and "Find out where you came from." in svg_clean, "title + default subtitle")
    check(re.search(r"18[0-9]{2} – 20[0-9]{2}", svg_clean) is not None, "date span in the header")
    check("29 ANCESTORS" in svg_clean and "4 GENERATIONS" in svg_clean and "COUNTRIES" in svg_clean, "summary line")
    check("Parents" in svg_clean and "Great-grandparents" in svg_clean and "Birthplace" in svg_clean, "generation legend + key")
    callouts = re.findall(r">([A-Z][A-Z .]+, [A-Z ]+)</text>", svg_clean)
    check("REGISTER OF PLACES" in svg_clean and "Stockholm, Sweden" in svg_clean and len(callouts) >= 10
          and len(set(callouts)) == len(callouts), f"register + {len(callouts)} non-duplicate place callouts")
    check("LINEAGE COMPASS" in svg_clean and "NATURAL EARTH (PUBLIC DOMAIN)" in svg_clean and "compass-rose" in svg_clean,
          "maker mark, basemap credit and compass emblem")
    check(svg_clean.count('stroke-dasharray="') >= 10 and svg_clean.count("Q") > 10, "Bezier/great-circle routes drawn")
    evil = pr.render_svg(EXAMPLE, {"title": '<script>alert(1)</script> & "Co"', "subtitle": "x\x00y"}, watermarked=False)
    check("<script>" not in evil and "&lt;script&gt;" in evil and parse_svg(evil) is not None, "user title is XML-escaped")
    leak = pr.render_svg(living_map(), {}, watermarked=False)
    check("Secretliving" not in leak and "SECRETVILLE" not in leak.upper(), "a person flagged living is never drawn")
    root_living = json.loads(json.dumps(EXAMPLE))
    check(root_living["meta"].get("rootIsLiving") and "living person" not in pr.render_svg(root_living, {}, False).lower(),
          "living starting person isn't named on the poster")
    on, off = anchor_poster_map(True), anchor_poster_map(False)
    svg_on = pr.render_svg(on, {"theme": "botanical-sage"}, watermarked=False)
    svg_off = pr.render_svg(off, {"theme": "botanical-sage"}, watermarked=False)
    check(parse_svg(svg_on) is not None and svg_on.count('class="lc-anchor"') == 2 and "You (birthplace)" in svg_on,
          "anchor on: poster draws the 'You (birthplace)' star on the map + its legend swatch")
    check("lc-anchor" not in svg_off and "You (birthplace)" not in svg_off and "PROVO" not in svg_off.upper(),
          "anchor off: no star, no legend entry, no starting-person birthplace")
    check("2 ANCESTORS" in svg_on and "2 ANCESTORS" in svg_off,
          "poster ancestor count never includes the 'You' anchor (2 ancestors either way)")
    check("Rosa" not in svg_on and "Livingstone" not in svg_on, "living starting person's name never on the poster")
    empty = dict(EXAMPLE, markers=[], edges=[], people=[])
    check(parse_svg(pr.render_svg(empty, {}, True)) is not None and pr.default_title(empty) == pr.DEFAULT_TITLE,
          "empty map still renders (default title 'Our Family Lineage')")
    for bad in ({"size": "11x17"}, {"theme": "neon"}):
        try:
            pr.render_svg(EXAMPLE, bad)
            check(False, f"rejects {bad}")
        except ValueError:
            check(True, f"rejects {bad}")
    check(pr.png_dpi("18x24") == 300 and pr.png_dpi("24x36") == 210,
          f"PNG DPI under the 40 MP memory cap: 18x24 @ {pr.png_dpi('18x24')} (5400x7200), 24x36 @ {pr.png_dpi('24x36')}")
    cat = pr.catalog()
    check(cat["priceCents"] == 1900 and len(cat["themes"]) == 4 and [s["id"] for s in cat["sizes"]] == ["18x24", "24x36"],
          "catalog: $19, 4 themes, 2 sizes")
    if not HAVE_RSVG:
        check(False, "rsvg-convert is installed (needed for PNG/PDF export)")
        return
    t = time.time()
    body, ctype, name = pr.export(EXAMPLE, {"size": "18x24"}, "png", dpi=30)
    check(ctype == "image/png" and png_size(body) == (540, 720), f"PNG export at 30 DPI is 540x720 ({png_size(body)})")
    body, ctype, name = pr.export(EXAMPLE, {"size": "24x36", "theme": "midnight"}, "pdf")
    page = "?"
    if shutil.which("pdfinfo"):
        with tempfile.NamedTemporaryFile(suffix=".pdf") as fh:
            fh.write(body)
            fh.flush()
            info = subprocess.run(["pdfinfo", fh.name], capture_output=True, text=True).stdout
            page = (re.search(r"Page size:\s*([\d.]+ x [\d.]+)", info) or [None, "?"])[1]
        check(body[:5] == b"%PDF-" and page == "1728 x 2592", f"vector PDF export, 24x36 in page ({page} pt)")
    else:
        check(body[:5] == b"%PDF-", "vector PDF export")
    check(name == "lineage-compass-poster-the-example-family-24x36.pdf", f"export filename ({name})")
    body, ctype, name = pr.export(EXAMPLE, {"size": "18x24", "theme": "ivory"}, "svg")
    check(ctype == "image/svg+xml" and b'width="18in"' in body[:400] and b"<text" not in body,
          "SVG export: text outlined (font-independent), 18x24 in")
    check(time.time() - t < 30, f"exports finished quickly ({time.time() - t:.1f}s)")


# --------------------------------------------------------------------- [2b] sprint 4: arcs, framing, themes


def _hex(c: str) -> tuple[float, float, float]:
    return tuple(int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))  # type: ignore[return-value]


def _lum(c: str) -> float:
    r, g, b = (v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in _hex(c))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def synthetic(points: list[tuple[str, float, float, int]], edges: list[tuple[int, int]] | None = None) -> dict:
    """Tiny map: (place, lat, lon, people-here) tuples -> markers/people/edges."""
    people, markers, ed = [], [], []
    for i, (name, lat, lon, n) in enumerate(points):
        for k in range(n):
            pid = f"@S{i}_{k}@"
            people.append({"id": pid, "name": f"P {i}{k}", "surname": "Test", "sex": "M", "living": False})
            markers.append({"personId": pid, "lat": lat, "lon": lon, "displayName": f"{name}, Testland", "place": name,
                            "kind": "birth", "year": 1850 + i, "generation": 1 + (i % 3)})
    for a, b in edges or []:
        fa, fb = points[a], points[b]
        ed.append({"id": f"e{a}{b}", "kind": "lineage", "childId": f"@S{a}_0@", "parentId": f"@S{b}_0@", "generation": 2,
                   "from": {"lat": fa[1], "lon": fa[2]}, "to": {"lat": fb[1], "lon": fb[2]}})
    return {"people": people, "markers": markers, "edges": ed, "meta": {"generationScheme": "starting_person"}}


def test_sprint4() -> None:
    print("\n[2b] sprint 4: subtle arcs, adaptive framing, Botanical Sage", flush=True)
    # ---- themes
    check(list(pr.THEMES) == ["heirloom", "midnight", "ivory", "botanical-sage"], f"4 themes in order ({list(pr.THEMES)})")
    check(pr.THEMES["botanical-sage"]["label"] == "Botanical Sage", "Botanical Sage label")
    labels = [t["label"] for t in pr.catalog()["themes"]]
    check(labels == ["Heirloom Parchment", "Midnight Navy", "Gallery Ivory", "Botanical Sage"], f"catalog labels {labels}")
    aliases = {"heirloom-parchment": "heirloom", "midnight-navy": "midnight", "gallery-ivory": "ivory", "sage": "botanical-sage",
               "Botanical-Sage": "botanical-sage"}
    check(all(pr.normalize_options(EXAMPLE or {}, {"theme": k})["theme"] == v for k, v in aliases.items()), "long theme ids/aliases resolve")
    for tid, th in pr.THEMES.items():
        check(all(re.fullmatch(r"#[0-9a-f]{6}", th[k]) for k in ("paper", "paper2", "ink", "muted", "accent", "ocean", "land", "coast",
                                                                     "waterline", "border", "state", "grat", "lake")) and len(th["gens"]) >= 8,
              f"{tid}: complete colour palette")
        check(contrast(th["ink"], th["paper"]) >= 7 and contrast(th["ink"], th["ocean"]) >= 6 and contrast(th["ink"], th["land"]) >= 6,
              f"{tid}: title/label ink contrast >= 7:1 on paper, >= 6:1 on map ({contrast(th['ink'], th['paper']):.1f})")
        check(contrast(th["muted"], th["paper"]) >= 3.5, f"{tid}: muted text legible ({contrast(th['muted'], th['paper']):.1f}:1)")
        check(contrast(th["land"], th["ocean"]) >= 1.08 and contrast(th["coast"], th["land"]) >= 2.4 and contrast(th["coast"], th["ocean"]) >= 2.0,
              f"{tid}: crisp coastlines (coast/land {contrast(th['coast'], th['land']):.1f}, land/ocean {contrast(th['land'], th['ocean']):.2f})")
        check(contrast(th["state"], th["land"]) >= 1.3 and contrast(th["border"], th["land"]) >= 2.4, f"{tid}: state + border lines visible on land")
        weak = [g for g in th["gens"][:6] if contrast(g, th["land"]) < 2.0 and contrast(g, th["ocean"]) < 2.0]
        check(not weak, f"{tid}: first six generation colours readable over land or sea")
    sage = pr.THEMES["botanical-sage"]
    check(_lum(sage["land"]) > _lum(sage["ocean"]) > 0.35 and sage["land"] != pr.THEMES["heirloom"]["land"]
          and int(sage["ocean"][3:5], 16) > int(sage["ocean"][1:3], 16) < int(sage["ocean"][3:5], 16),
          "Botanical Sage: cream land on a sage-green ocean")
    check(len({th["paper"] for th in pr.THEMES.values()}) == 4 and len({th["land"] for th in pr.THEMES.values()}) == 4,
          "all four themes are visually distinct")
    sg = pr.render_svg(EXAMPLE, {"theme": "botanical-sage"}, watermarked=False) if EXAMPLE else ""
    check(parse_svg(sg) is not None and 'data-theme="botanical-sage"' in sg and sage["land"] in sg and sage["ink"] in sg,
          "Botanical Sage poster renders with its own palette")
    check("Cormorant" in sg and "Outfit" in sg, "typography: same serif/sans pairing across themes")
    # ---- arcs
    lifts = [(L, pr.arc_lift(L, 1.0)) for L in (20, 60, 120, 200, 400, 900, 2000)]
    check(all(abs(v / L - 0.075) < 1e-9 for L, v in lifts if 60 <= L <= 200), "mid-length arcs lift ~0.075 of the chord (apex height)")
    check(all(v <= pr.ARC_LIFT_MAX for _L, v in lifts) and lifts[-1][1] == pr.ARC_LIFT_MAX and lifts[-2][1] == pr.ARC_LIFT_MAX
          and lifts[4][1] > 15 and lifts[5][1] >= 15,
          f"long hops keep growing past 15 pt and cap at {pr.ARC_LIFT_MAX} pt (graceful, not almost-straight)")
    check(lifts[0][1] >= pr.ARC_LIFT_MIN and 0.06 <= pr.ARC_LIFT_RATIO <= 0.09, "short hops keep a delicate minimum curve")
    check(abs(pr.arc_lift(1000, 2.0) - 2 * pr.arc_lift(500, 1.0)) < 1e-9
          and abs(pr.arc_lift(4000, 2.0) - 2 * pr.arc_lift(2000, 1.0)) < 1e-9,
          "arc lift scales with the poster size (chord length included)")
    view = pr.View(0, 0, 1152, 1000, -40.0, pr.merc_y(48), 1152 / 120)
    trans = pr.arc_geom(view, {"lat": 40.7, "lon": -111.9}, {"lat": 55.7, "lon": 12.6}, 1.0)
    x1, y1, cx, cy, x2, y2 = trans
    apex_y = 0.25 * y1 + 0.5 * cy + 0.25 * y2
    chord_mid_y = (y1 + y2) / 2
    check(20 < chord_mid_y - apex_y <= pr.ARC_LIFT_MAX + 0.01 and (x2 - x1) > 600,
          f"transatlantic arc bows a visible {chord_mid_y - apex_y:.1f} pt (not flattened to 15 pt)")
    short = pr.arc_geom(view, {"lat": 40.2, "lon": -111.7}, {"lat": 41.7, "lon": -111.8}, 1.0)
    sh_mid = 0.25 * short[1] + 0.5 * short[3] + 0.25 * short[5]
    apex = (0.25 * short[0] + 0.5 * short[2] + 0.25 * short[4], sh_mid)
    dist = math.hypot(apex[0] - (short[0] + short[4]) / 2, apex[1] - (short[1] + short[5]) / 2)
    check(0.5 < dist <= 15, f"short regional hop still bows gently ({dist:.1f} pt)")
    check(pr.arc_geom(view, {"lat": 40, "lon": -111}, {"lat": 40, "lon": -111}, 1.0) is None, "zero-length hop draws nothing")
    pts = [("Salt Lake City", 40.76, -111.89, 3), ("Copenhagen", 55.68, 12.57, 3), ("Manchester", 53.48, -2.24, 2)]
    world = synthetic(pts, [(0, 1), (0, 2)])
    svg = pr.render_svg(world, {"theme": "midnight"}, watermarked=False)
    root = parse_svg(svg)
    check(root is not None and svg.count("Q") >= 2, "routes are quadratic curves")
    i_route = svg.index('stroke-opacity="0.92"')
    i_pin = svg.index("<circle", svg.index('clip-path="url(#lc-map-clip)"'))
    check(i_route < i_pin, "arcs are drawn beneath the pins")
    sw = [float(v) for v in re.findall(r'stroke-width="([0-9.]+)" stroke-opacity="0.92"', svg)]
    check(sw and all(1.2 <= v <= 1.9 for v in sw) and "stroke-linecap=\"round\"" in svg, f"refined line weight ({sw[:1]} pt)")
    check(re.search(r'<g fill="none" stroke="#[0-9a-f]{6}" stroke-opacity="0.55" stroke-width="[0-9.]+" stroke-linecap="round" stroke-linejoin="round"><path d="M', svg) is not None,
          "tiny direction chevrons on long lineage arcs")
    # ---- adaptive framing
    def span_of(b: tuple[float, float, float, float]) -> tuple[float, float]:
        return b[1] - b[0], b[3] - b[2]

    def bounds_for(*ll: tuple[float, float]) -> tuple[tuple[float, float, float, float], dict]:
        d = synthetic([(f"P{i}", la, lo, 1) for i, (la, lo) in enumerate(ll)])
        prep = pr.prepare(d)
        return pr.frame_bounds(prep), prep

    def contains(b, ll) -> bool:
        return all(b[0] <= lo <= b[1] and b[2] <= pr.merc_y(la) <= b[3] for la, lo in ll)

    utah = [(40.23, -111.66), (40.77, -111.86), (41.22, -111.97), (41.74, -111.83)]
    b, _ = bounds_for(*utah)
    w, h = span_of(b)
    check(contains(b, utah) and w >= pr.MIN_FRAME_SPAN - 1e-9 and h >= pr.MIN_FRAME_SPAN - 1e-9 and w <= 8,
          f"single-state tree keeps a sensible minimum window ({w:.1f} x {h:.1f} deg) and stays centred")
    cx_ = (b[0] + b[1]) / 2
    check(abs(cx_ - (-111.66 + -111.97) / 2) < 0.6, "minimum window is centred on the ancestors")
    one, _ = bounds_for((40.7, -111.9))
    check(span_of(one)[0] >= pr.MIN_FRAME_SPAN - 1e-9, "a single place still gets a context window, not a blank zoom")
    midwest = [(41.6, -93.6), (44.98, -93.27), (41.88, -87.63), (39.1, -94.58), (38.63, -90.2)]
    b, _ = bounds_for(*midwest)
    lons = [p[1] for p in midwest]
    ys = [pr.merc_y(p[0]) for p in midwest]
    spn = max(max(lons) - min(lons), max(ys) - min(ys))
    padf = (b[1] - b[0] - (max(lons) - min(lons))) / 2 / spn
    check(contains(b, midwest) and 0.10 <= padf <= 0.15, f"multi-state tree: {padf * 100:.0f}% padding (10-14%)")
    cont = [(34.0, -118.2), (47.6, -122.3), (25.8, -80.2), (44.9, -68.8), (30.0, -90.0)]
    b, _ = bounds_for(*cont)
    lons = [p[1] for p in cont]
    ys = [pr.merc_y(p[0]) for p in cont]
    spn = max(max(lons) - min(lons), max(ys) - min(ys))
    padf = (b[1] - b[0] - (max(lons) - min(lons))) / 2 / spn
    check(contains(b, cont) and 0.10 <= padf <= 0.14, f"continental tree (~{spn:.0f} deg): {padf * 100:.0f}% padding")
    trans_pts = [(40.7, -111.9), (55.7, 12.6), (53.5, -2.2), (59.3, 18.1), (51.5, -0.1)]
    b, _ = bounds_for(*trans_pts)
    lons = [p[1] for p in trans_pts]
    spn = max(lons) - min(lons)
    padf = (b[1] - b[0] - spn) / 2 / spn
    check(contains(b, trans_pts) and spn > 100 and 0.08 <= padf <= 0.12, f"transatlantic tree ({spn:.0f} deg): {padf * 100:.0f}% padding (8-12%)")
    check(all(pr.frame_pad(a) >= pr.frame_pad(c) for a, c in ((1, 5), (5, 30), (30, 50), (50, 100), (100, 200))) and pr.frame_pad(500) == 0.08,
          "padding tightens monotonically as the tree widens")
    world_pts = [(40.7, -111.9), (-33.9, 151.2), (51.5, -0.1)]
    b, _ = bounds_for(*world_pts)
    check(b[0] == -180.0 and b[1] == 180.0, "worldwide tree falls back to the whole world")
    empty_b = pr.frame_bounds(pr.prepare(synthetic([])))
    check(empty_b[0] < -100 and empty_b[1] > 150, "no places -> world view")
    # transatlantic fills the frame: the points use most of the width
    vv = pr.fit_view(pr.frame_bounds(pr.prepare(synthetic([(f"P{i}", la, lo, 1) for i, (la, lo) in enumerate(trans_pts)]))), 72, 330, 1152, 1000)
    xs = [vv.p(lo, la)[0] for la, lo in trans_pts]
    check((max(xs) - min(xs)) / 1152 >= 0.8, f"both continents fill {100 * (max(xs) - min(xs)) / 1152:.0f}% of the frame width")
    # ---- labels: hubs first, no collisions
    hubs = [("Big Hub", 40.76, -111.89, 8), ("Provo", 40.23, -111.66, 4), ("Ogden", 41.22, -111.97, 3), ("Logan", 41.74, -111.83, 2)]
    crowded = hubs + [(f"Hamlet {i}", 40.0 + 0.045 * i, -111.8 + 0.03 * i, 1) for i in range(30)]
    svg = pr.render_svg(synthetic(crowded), {"size": "18x24"}, watermarked=False)
    txt = [(el.get("x"), el.get("y"), el.get("font-size"), el.get("text-anchor"), "".join(el.itertext()))
           for el in parse_svg(svg).iter(SVG_NS + "text") if el.get("font-weight") == "500" and el.get("letter-spacing") is not None]
    names = [x[4] for x in txt]
    check(any("BIG HUB" in n for n in names), "the top ancestral hub (most people/events) is always labelled")
    check(any("PROVO" in n for n in names), "second hub labelled too")
    boxes = []
    for x, y, fs, anchor, text in txt:
        if not text.isupper() or "," not in text:
            continue
        f = float(fs)
        w = pr.text_width(text, f, "sans", 0.5)
        x = float(x)
        x0 = x if anchor == "start" else x - w if anchor == "end" else x - w / 2
        boxes.append((x0, float(y) - f * 0.85, x0 + w, float(y) + f * 0.2, text))
    clash = [(a[4], b2[4]) for i, a in enumerate(boxes) for b2 in boxes[i + 1:]
             if not (a[2] <= b2[0] or b2[2] <= a[0] or a[3] <= b2[1] or b2[3] <= a[1])]
    check(len(boxes) >= 4 and not clash, f"{len(boxes)} callouts in a dense cluster, none overlapping {clash[:2]}")
    if EXAMPLE:
        svg = pr.render_svg(EXAMPLE, {"size": "24x36"}, watermarked=False)
        txt = [(el.get("x"), el.get("y"), el.get("font-size"), el.get("text-anchor"), "".join(el.itertext()))
               for el in parse_svg(svg).iter(SVG_NS + "text") if el.get("font-weight") == "500" and el.get("letter-spacing") is not None]
        bx = []
        for x, y, fs, anchor, text in txt:
            if not text.isupper() or "," not in text:
                continue
            f = float(fs)
            w = pr.text_width(text, f, "sans", 0.5)
            x0 = float(x) if anchor == "start" else float(x) - w if anchor == "end" else float(x) - w / 2
            bx.append((x0, float(y) - f * 0.85, x0 + w, float(y) + f * 0.2, text))
        clash = [(a[4], c[4]) for i, a in enumerate(bx) for c in bx[i + 1:]
                 if not (a[2] <= c[0] or c[2] <= a[0] or a[3] <= c[1] or c[3] <= a[1])]
        check(len(bx) >= 10 and not clash, f"sample tree 24x36: {len(bx)} callouts, no overlaps")
    # label steering: arcs avoided when a clear spot exists
    samples = pr.route_samples(view, pr.prepare(world), 1.0)
    check(len(samples) > 20 and all(isinstance(p, tuple) for p in samples), "route sampling feeds label placement")
    # ---- UI wiring
    html = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
    check('value="botanical-sage"' in html and "Botanical Sage" in html and html.count('name="poster-theme"') == 4,
          "Poster Studio offers all four themes")
    css = (PROJECT_ROOT / "web" / "styles.css").read_text(encoding="utf-8")
    check(".poster-themes" in css and "repeat(2" in css.split(".poster-themes {")[1].split("}")[0], "theme picker lays out four swatches (2 x 2)")
    ign = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    dign = (PROJECT_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines() if (PROJECT_ROOT / ".dockerignore").exists() else []
    check("build-notes/" in ign, ".gitignore ignores build-notes/")
    check(any(l.strip().rstrip("/") == "build-notes" for l in dign), ".dockerignore ignores build-notes/")


# --------------------------------------------------------------------- [3] entitlement


class StripeMock(BaseHTTPRequestHandler):
    sessions: dict[str, dict] = {}

    def log_message(self, *a) -> None:  # noqa: D401
        pass

    def _json(self, obj: dict, status: int = 200) -> None:
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        if self.headers.get("Authorization") != "Bearer sk_test_mock":
            return self._json({"error": "auth"}, 401)
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
        sid = f"cs_test_{len(self.sessions) + 1}"
        self.sessions[sid] = {"id": sid, "payment_status": "unpaid", "client_reference_id": form.get("client_reference_id"),
                              "metadata": {"map_key": form.get("metadata[map_key]")}, "form": form}
        self._json({"id": sid, "url": f"https://checkout.stripe.test/{sid}"})

    def do_GET(self) -> None:  # noqa: N802
        sid = urlparse(self.path).path.rsplit("/", 1)[-1]
        if sid not in self.sessions:
            return self._json({"error": "missing"}, 404)
        self._json(self.sessions[sid])


def test_entitlements() -> None:
    print("\n[3] entitlements + checkout providers", flush=True)
    store = pe.PosterEntitlementStore(ttl=60, secret=b"k" * 32)
    mk = pe.map_fingerprint(EXAMPLE)
    check(len(mk) == 24 and mk == pe.map_fingerprint(json.loads(json.dumps(EXAMPLE))), "map fingerprint is stable")
    check(store.active("s1", mk) is None, "no entitlement by default")
    store.grant("s1", mk, "test-unlock")
    check(store.active("s1", mk) is not None and store.active("s2", mk) is None and store.active("s1", "other") is None,
          "entitlement is bound to one session and one map")
    store.grant("s3", mk, "x", ttl=-1)
    check(store.active("s3", mk) is None, "expired entitlement is ignored")
    store.revoke_session("s1")
    check(store.active("s1", mk) is None, "revoked with the session")
    tok = store.issue_token("s1", mk)
    check(store.verify_token(tok, "s1", mk), "signed download token verifies")
    check(not store.verify_token(tok, "s2", mk) and not store.verify_token(tok, "s1", "other"), "token bound to session + map")
    check(not store.verify_token(tok[:-2] + ("AA" if tok[-2:] != "AA" else "BB"), "s1", mk), "tampered token rejected")
    check(not store.verify_token(store.issue_token("s1", mk, ttl=-5), "s1", mk), "expired token rejected")
    check("s1" not in store.session_ref("s1") and len(store.session_ref("s1")) == 32, "provider reference never exposes the session id")
    check(all(store.allow_attempt("rl") for _ in range(8)) and not store.allow_attempt("rl"), "unlock attempts rate-limited")
    check(isinstance(pe.checkout_provider_from_env({}), pe.UnconfiguredCheckoutProvider), "no keys -> unconfigured")
    check(isinstance(pe.checkout_provider_from_env({"POSTER_CHECKOUT_PROVIDER": "stripe"}), pe.UnconfiguredCheckoutProvider),
          "stripe selected without keys -> unconfigured")
    st = pe.checkout_provider_from_env({"STRIPE_SECRET_KEY": "sk", "STRIPE_PRICE_ID": "price_1"})
    check(isinstance(st, pe.StripeCheckoutProvider) and st.public_config()["live"], "Stripe keys -> stripe (live)")
    pd = pe.checkout_provider_from_env({"PADDLE_API_KEY": "k", "PADDLE_PRICE_ID": "pri_1", "PADDLE_ENV": "sandbox"})
    check(isinstance(pd, pe.PaddleCheckoutProvider) and not pd.public_config()["live"] and pd.public_config()["environment"] == "sandbox",
          "Paddle keys -> paddle stub (not live yet)")
    res = pe.UnconfiguredCheckoutProvider({}).create_checkout()
    check(res["status"] == "coming_soon" and "opening soon" in res["message"], "unconfigured checkout says 'coming soon'")
    check(json.dumps(st.public_config()).find("sk") < 0, "provider public config never includes secret keys")
    check(pe.check_unlock_code(" abc ", "abc") and not pe.check_unlock_code("abd", "abc") and not pe.check_unlock_code("", ""),
          "unlock code check (constant-time, empty never matches)")
    port = free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), StripeMock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        stripe = pe.StripeCheckoutProvider({"STRIPE_SECRET_KEY": "sk_test_mock", "STRIPE_PRICE_ID": "price_19",
                                            "STRIPE_API_BASE": f"http://127.0.0.1:{port}"})
        ref = store.session_ref("buyer")
        out = stripe.create_checkout(session_ref=ref, map_key=mk, base_url="https://lineagecompass.com", price_cents=1900,
                                     description="poster")
        sess = StripeMock.sessions["cs_test_1"]
        check(out["url"].startswith("https://checkout.stripe.test/") and sess["form"]["mode"] == "payment"
              and sess["form"]["line_items[0][price]"] == "price_19" and "{CHECKOUT_SESSION_ID}" in sess["form"]["success_url"],
              "Stripe Checkout Session request (mode=payment, price, return URL)")
        check(stripe.verify_return({"cs": "cs_test_1"}, ref) is None, "unpaid session doesn't unlock")
        sess["payment_status"] = "paid"
        check((stripe.verify_return({"cs": "cs_test_1"}, ref) or {}).get("mapKey") == mk, "paid session unlocks its map")
        check(stripe.verify_return({"cs": "cs_test_1"}, store.session_ref("someone-else")) is None, "paid session of another visitor doesn't")
        check(stripe.verify_return({"cs": "../../evil"}, ref) is None, "malformed checkout id rejected")
        bad = pe.StripeCheckoutProvider({"STRIPE_SECRET_KEY": "sk_wrong", "STRIPE_PRICE_ID": "p", "STRIPE_API_BASE": f"http://127.0.0.1:{port}"})
        try:
            bad.create_checkout(session_ref=ref, map_key=mk, base_url="x", price_cents=1900, description="")
            check(False, "Stripe errors raise CheckoutError")
        except pe.CheckoutError as exc:
            check("sk_wrong" not in str(exc), f"Stripe errors raise CheckoutError without echoing the key ({exc})")
    finally:
        srv.shutdown()


# --------------------------------------------------------------------- [4] server


def post_raw(c: Client, path: str, body: dict):
    """POST JSON but keep the raw response bytes (for SVG/PNG/PDF downloads)."""
    import urllib.request
    from test_oauth_and_gedcomx import OPENER
    req = urllib.request.Request(c.base + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          **({"Cookie": f"ancestry_session={c.cookie}"} if c.cookie else {})})
    try:
        resp = OPENER.open(req, timeout=120)
        status, headers, data = resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:  # type: ignore[attr-defined]
        status, headers, data = exc.code, exc.headers, exc.read()
    sc = headers.get("Set-Cookie")
    if sc and sc.startswith("ancestry_session="):
        c.cookie = sc.split(";", 1)[0].split("=", 1)[1]
    return status, headers, data


def upload(c: Client, text: str) -> dict:
    c.req("POST", "/api/upload-gedcom?generations=4", raw=text.encode(),
          headers={"Content-Type": "application/octet-stream", "X-Filename": "living.ged"})
    return c.wait()


def test_server(tmp: Path) -> None:
    import urllib.error  # noqa: F401  (used by post_raw)
    print("\n[4] hosted poster endpoints (checkout not configured, no preview code)", flush=True)
    procs = []
    try:
        A, base, _log = start_server({**ISOLATE, "HOSTED_MODE": "true"}, tmp / "A", "A", "http://127.0.0.1:9")
        procs.append(A)
        c = Client(base, "visitor")
        s, _, page = c.get("/")
        check(s == 200 and "Lineage Compass" in str(page), "GET / serves the Lineage Compass page")
        for path in ("/privacy", "/terms"):
            s, h, body = c.get(path)
            body = str(body)
            check(s == 200 and f"· {brand.BRAND_NAME}</title>" in body and "lineagecompass.com" in body
                  and "© 2026 Lineage Compass" in body and 'rel="icon"' in body,
                  f"{path}: Lineage Compass page chrome")
            check("[ENG" not in body and "Ancestry Map" not in body, f"{path}: no internal [ENG] notes or old brand")
        _, _, terms = c.get("/terms")
        check("$19" in str(terms) and "Lineage Compass, LLC" in str(terms), "/terms shows Charter's $19 poster terms")
        _, _, priv = c.get("/privacy")
        check("poster" in str(priv).lower() and "Lineage Compass" in str(priv), "/privacy shows the poster/payment updates")
        s, _, cfg = c.get("/api/config")
        check(s == 200 and cfg["brand"]["name"] == "Lineage Compass" and cfg["brand"]["supportEmail"] == "support@lineagecompass.com"
              and cfg["tileConfig"] == {"provider": "default"}, "/api/config: brand + default tiles")
        s, h, _ = c.get("/api/map-standalone")
        check(s == 200 and 'filename="lineage-compass-map.html"' in (h.get("Content-Disposition") or ""), "standalone download is lineage-compass-map.html")
        s, _, st = c.get("/api/poster/status")
        check(s == 200 and st["priceCents"] == 1900 and st["priceLabel"] == "$19" and len(st["themes"]) == 4 and "botanical-sage" in [x["id"] for x in st["themes"]]
              and [x["id"] for x in st["sizes"]] == ["18x24", "24x36"], "status: $19, sizes, themes")
        check(st["checkout"]["provider"] == "unconfigured" and not st["checkout"]["live"] and st["entitled"] is False
              and st["unlock"] == {"code": False, "local": False, "available": False}, "status: unconfigured checkout, locked, no unlock")
        check(st["hasMap"] and st["isExampleData"] and st["defaultTitle"] == "The Example Family", "status: sample map + default title")
        s, h, body = post_raw(c, "/api/poster/preview", {"size": "24x36", "theme": "midnight", "title": "Our Atlas"})
        check(s == 200 and (h.get("Content-Type") or "").startswith("image/svg+xml") and b"lc-watermark" in body
              and b'data-size="24x36"' in body and b"Our Atlas" in body, "preview: watermarked SVG for the sample map")
        s, h, body = post_raw(c, "/api/poster/preview", {"theme": "botanical-sage"})
        check(s == 200 and b'data-theme="botanical-sage"' in body and b"lc-watermark" in body, "preview: Botanical Sage theme works over the API")
        s, _, err = c.post("/api/poster/preview", {"size": "A4"})
        check(s == 400 and "size" in err.get("error", ""), "preview rejects unknown sizes")
        s, _, body = post_raw(c, "/api/poster/export", {"format": "pdf"})
        payload = json.loads(body)
        check(s == 402 and payload.get("paymentRequired") and payload.get("priceCents") == 1900, "export without entitlement -> 402")
        s, _, co = c.post("/api/poster/checkout", {})
        check(s == 200 and co["status"] == "coming_soon" and co["provider"] == "unconfigured", "checkout -> 'coming soon'")
        s, _, un = c.post("/api/poster/unlock", {"code": "anything"})
        check(s == 403, "unlock is disabled when no preview code is configured")
        st_up = upload(c, LIVING_GED)
        check(st_up["state"] == "done", f"living-root GEDCOM mapped ({st_up.get('message')})")
        s, _, body = post_raw(c, "/api/poster/preview", {})
        check(s == 200 and b"Livingstone" not in body and b"Rosa" not in body and b"The Example Family" in body,
              "preview of an uploaded tree leaves the living starting person out")
        s, _, st = c.get("/api/poster/status")
        check(not st["isExampleData"] and st["defaultTitle"] == "The Example Family", "status follows the uploaded map")

        print("\n[5] hosted with POSTER_PREVIEW_UNLOCK_CODE (test unlock + downloads)", flush=True)
        B, base_b, _ = start_server({**ISOLATE, "HOSTED_MODE": "true", "POSTER_PREVIEW_UNLOCK_CODE": "lc-test-7741"},
                                    tmp / "B", "B", "http://127.0.0.1:9")
        procs.append(B)
        buyer, other = Client(base_b, "buyer"), Client(base_b, "other")
        _, _, st = buyer.get("/api/poster/status")
        check(st["unlock"] == {"code": True, "local": False, "available": True}, "status advertises preview codes")
        s, _, r = buyer.post("/api/poster/unlock", {"code": "wrong"})
        check(s == 403 and "isn't valid" in r.get("error", ""), "wrong preview code -> 403")
        s, _, r = buyer.post("/api/poster/unlock", {"code": "lc-test-7741"})
        check(s == 200 and r["entitled"] and r["token"], "right preview code unlocks this map")
        _, _, st = buyer.get("/api/poster/status")
        check(st["entitled"] and st["entitlement"]["source"] == "test-unlock", "status shows the entitlement")
        if HAVE_RSVG:
            for fmt, magic in (("svg", b"<?xml"), ("png", b"\x89PNG"), ("pdf", b"%PDF-")):
                t = time.time()
                s, h, body = post_raw(buyer, "/api/poster/export", {"format": fmt, "size": "18x24", "theme": "ivory"})
                cd = h.get("Content-Disposition") or ""
                check(s == 200 and body.startswith(magic) and cd.startswith("attachment;") and cd.endswith(f'18x24.{fmt}"'),
                      f"export {fmt}: {len(body) // 1024} KB, {time.time() - t:.1f}s, {cd}")
                if fmt == "png":
                    check(png_size(body) == (5400, 7200), f"18x24 PNG is 300 DPI ({png_size(body)})")
        s, _, body = post_raw(other, "/api/poster/export", {"format": "pdf"})
        check(s == 402, "another visitor is still locked (entitlement is per session)")
        s, _, body = post_raw(other, "/api/poster/export", {"format": "pdf", "token": r["token"]})
        check(s == 402, "a copied download token doesn't work in another session")
        upload(buyer, LIVING_GED)
        s, _, body = post_raw(buyer, "/api/poster/export", {"format": "pdf"})
        check(s == 402, "a different map needs its own unlock")
        rl = Client(base_b, "guesser")
        codes = [rl.post("/api/poster/unlock", {"code": f"guess{i}"})[0] for i in range(9)]
        check(codes[:8] == [403] * 8 and codes[8] == 429, "preview-code guessing is rate-limited")

        print("\n[6] Geoapify tile config", flush=True)
        C, base_c, _ = start_server({**ISOLATE, "HOSTED_MODE": "true", "GEOAPIFY_TILE_KEY": "tilekeyPUBLIC123",
                                     "GEOAPIFY_TILE_STYLE": "positron", "GEOAPIFY_API_KEY": "geocodeSECRET999"},
                                    tmp / "C", "C", "http://127.0.0.1:9")
        procs.append(C)
        cc = Client(base_c, "tiles")
        _, _, auth = cc.get("/api/auth/status")
        tc = auth.get("tileConfig") or {}
        check(tc.get("provider") == "geoapify" and tc.get("style") == "positron"
              and tc.get("tileUrl") == "https://maps.geoapify.com/v1/tile/positron/{z}/{x}/{y}.png?apiKey=tilekeyPUBLIC123"
              and tc.get("retinaUrl", "").endswith("/{y}@2x.png?apiKey=tilekeyPUBLIC123"), "auth/status exposes Geoapify tileConfig")
        check(tc.get("attribution") == 'Powered by <a href="https://www.geoapify.com/" target="_blank" rel="noopener">Geoapify</a> | '
              '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors',
              "exact Geoapify + OSM attribution")
        leaked = any("geocodeSECRET999" in json.dumps(cc.get(p)[2]) for p in ("/api/auth/status", "/api/config", "/api/poster/status", "/"))
        check(not leaked, "GEOAPIFY_API_KEY (geocoding) never reaches the browser")
        D, base_d, _ = start_server({**ISOLATE, "HOSTED_MODE": "true", "GEOAPIFY_API_KEY": "geocodeSECRET999",
                                     "GEOAPIFY_TILE_STYLE": "../../etc"}, tmp / "D", "D", "http://127.0.0.1:9")
        procs.append(D)
        dd = Client(base_d, "default")
        _, _, auth = dd.get("/api/auth/status")
        check(auth.get("tileConfig") == {"provider": "default"} and "geocodeSECRET999" not in json.dumps(auth),
              "no GEOAPIFY_TILE_KEY -> default tiles (API key alone isn't used for tiles)")
        E, base_e, _ = start_server({**ISOLATE, "HOSTED_MODE": "true", "GEOAPIFY_TILE_KEY": "tilekeyPUBLIC123",
                                     "GEOAPIFY_TILE_STYLE": "Bad Style!"}, tmp / "E", "E", "http://127.0.0.1:9")
        procs.append(E)
        _, _, auth = Client(base_e, "e").get("/api/auth/status")
        check((auth.get("tileConfig") or {}).get("style") == "osm-bright-smooth", "invalid style falls back to osm-bright-smooth")
        node = shutil.which("node")
        if node:
            script = r"""
const t = require(process.argv[1]);
const g = {provider:"geoapify", tileUrl:"https://maps.geoapify.com/v1/tile/positron/{z}/{x}/{y}.png?apiKey=abc123",
  retinaUrl:"https://maps.geoapify.com/v1/tile/positron/{z}/{x}/{y}@2x.png?apiKey=abc123", attribution:"ATTR", maxZoom:20};
const out = {
  geo: t.tileLayerSpec(g, "https:", 1), retina: t.tileLayerSpec(g, "https:", 2).url,
  none: t.tileLayerSpec(null, "https:", 1), file: t.tileLayerSpec(g, "file:", 1).provider,
  evil: t.tileLayerSpec({provider:"geoapify", tileUrl:"https://evil.example/{z}/{x}/{y}.png"}, "https:", 1).provider,
};
console.log(JSON.stringify(out));
"""
            res = subprocess.run([node, "-e", script, str(PROJECT_ROOT / "web" / "tiles.js")], capture_output=True, text=True, timeout=30)
            try:
                o = json.loads(res.stdout)
            except ValueError:
                o = {}
            check(o.get("geo", {}).get("provider") == "geoapify" and o["geo"]["options"]["attribution"] == "ATTR"
                  and o["geo"]["url"].endswith(".png?apiKey=abc123"), "tiles.js: Geoapify layer when configured")
            check(o.get("retina", "").endswith("@2x.png?apiKey=abc123"), "tiles.js: @2x tiles on retina screens")
            check(o.get("none", {}).get("url") == "https://tile.openstreetmap.org/{z}/{x}/{y}.png", "tiles.js: unchanged OSM tiles when unset")
            check(o.get("file") == "esri" and o.get("evil") == "default", "tiles.js: file:// -> Esri; unexpected tile hosts ignored")
        else:
            check(False, "node is installed (tiles.js checks)")

        print("\n[7] local mode test unlock", flush=True)
        L, base_l, _ = start_server(dict(ISOLATE), tmp / "L", "L", "http://127.0.0.1:9")
        procs.append(L)
        lc = Client(base_l, "owner")
        _, _, st = lc.get("/api/poster/status")
        check(st["unlock"]["local"] and st["unlock"]["available"] and not st["entitled"], "local mode offers a test unlock")
        s, _, body = post_raw(lc, "/api/poster/export", {"format": "pdf"})
        check(s == 402, "local mode still gates exports until unlocked")
        s, _, r = lc.post("/api/poster/unlock", {})
        check(s == 200 and r["entitled"], "local test unlock needs no code")
        if HAVE_RSVG:
            s, h, body = post_raw(lc, "/api/poster/export", {"format": "pdf", "size": "24x36"})
            check(s == 200 and body.startswith(b"%PDF-"), "local full-res PDF export works")
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="lc-poster-test-"))
    try:
        test_brand_static()
        test_renderer()
        test_sprint4()
        test_entitlements()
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

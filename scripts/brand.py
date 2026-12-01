#!/usr/bin/env python3
"""Lineage Compass brand constants and the compass-rose mark (stdlib only).

One source of truth for the product name, tagline, domain, support address and the
compass-rose SVG used in the web header, the favicon, legal pages and printable posters.
"""

from __future__ import annotations

import math
import urllib.parse

BRAND_NAME = "Lineage Compass"
TAGLINE = "Find out where you came from."
DOMAIN = "lineagecompass.com"
SITE_URL = "https://" + DOMAIN
SUPPORT_EMAIL = "support@" + DOMAIN
DEFAULT_USER_AGENT = f"LineageCompass/1.0 (+{SITE_URL}; {SUPPORT_EMAIL})"
STANDALONE_FILENAME = "lineage-compass-map.html"
COPYRIGHT_YEAR = 2026


def _f(v: float) -> str:
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _pt(cx: float, cy: float, angle_deg: float, r: float) -> tuple[float, float]:
    a = math.radians(angle_deg)  # 0 = north, clockwise
    return cx + math.sin(a) * r, cy - math.cos(a) * r


def compass_rose(cx: float, cy: float, r: float, ink: str = "#2b2116", light: str = "#f4ecdc",
                 accent: str = "#b08a4a", north_label: bool = True, ticks: bool = True,
                 font: str = "'Cormorant Garamond', Georgia, serif") -> str:
    """Return an SVG <g> with a classic two-tone 8-point compass rose centered at (cx, cy)."""
    sw = max(r * 0.03, 0.4)
    parts = [f'<g class="compass-rose">']
    parts.append(f'<circle cx="{_f(cx)}" cy="{_f(cy)}" r="{_f(r)}" fill="none" stroke="{ink}" stroke-width="{_f(sw * 1.3)}"/>')
    parts.append(f'<circle cx="{_f(cx)}" cy="{_f(cy)}" r="{_f(r * 0.86)}" fill="none" stroke="{ink}" stroke-width="{_f(sw * 0.6)}"/>')
    if ticks:
        d = []
        for i in range(64):
            ang = i * 360 / 64
            inner = r * (0.86 if i % 8 == 0 else 0.91 if i % 2 == 0 else 0.945)
            x1, y1 = _pt(cx, cy, ang, inner)
            x2, y2 = _pt(cx, cy, ang, r)
            d.append(f"M{_f(x1)} {_f(y1)}L{_f(x2)} {_f(y2)}")
        parts.append(f'<path d="{"".join(d)}" stroke="{ink}" stroke-width="{_f(sw * 0.55)}" fill="none"/>')
    # Inner accent ring.
    parts.append(f'<circle cx="{_f(cx)}" cy="{_f(cy)}" r="{_f(r * 0.34)}" fill="none" stroke="{accent}" stroke-width="{_f(sw * 0.8)}"/>')

    def star(angles: list[float], length: float, width: float) -> None:
        for ang in angles:
            tip = _pt(cx, cy, ang, length)
            left = _pt(cx, cy, ang - 45, width)
            right = _pt(cx, cy, ang + 45, width)
            parts.append(f'<path d="M{_f(tip[0])} {_f(tip[1])}L{_f(cx)} {_f(cy)}L{_f(left[0])} {_f(left[1])}Z" '
                         f'fill="{ink}" stroke="{ink}" stroke-width="{_f(sw * 0.5)}" stroke-linejoin="round"/>')
            parts.append(f'<path d="M{_f(tip[0])} {_f(tip[1])}L{_f(cx)} {_f(cy)}L{_f(right[0])} {_f(right[1])}Z" '
                         f'fill="{light}" stroke="{ink}" stroke-width="{_f(sw * 0.5)}" stroke-linejoin="round"/>')

    star([45, 135, 225, 315], r * 0.6, r * 0.13)
    star([0, 90, 180, 270], r * 0.97, r * 0.17)
    parts.append(f'<circle cx="{_f(cx)}" cy="{_f(cy)}" r="{_f(r * 0.075)}" fill="{accent}" stroke="{ink}" stroke-width="{_f(sw * 0.5)}"/>')
    if north_label:
        fs = r * 0.36
        parts.append(f'<text x="{_f(cx)}" y="{_f(cy - r - fs * 0.35)}" text-anchor="middle" font-family="{font}" '
                     f'font-weight="700" font-size="{_f(fs)}" fill="{ink}">N</text>')
    parts.append("</g>")
    return "".join(parts)


def compass_svg(size: int = 64, ink: str = "#d4b26a", light: str = "#1b1713", accent: str = "#d4b26a",
                north_label: bool = False, ticks: bool = True) -> str:
    """A standalone compass-rose SVG document (square, transparent background)."""
    pad = size * 0.04
    r = size / 2 - pad
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" width="{size}" height="{size}">'
            + compass_rose(size / 2, size / 2, r, ink=ink, light=light, accent=accent,
                           north_label=north_label, ticks=ticks)
            + "</svg>")


def favicon_data_uri() -> str:
    svg = compass_svg(64, ink="#d4b26a", light="#1b1713", accent="#d4b26a", ticks=False)
    return "data:image/svg+xml," + urllib.parse.quote(svg, safe=" :/=,'#-.()")


if __name__ == "__main__":
    print(compass_svg(256))

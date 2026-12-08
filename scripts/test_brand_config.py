#!/usr/bin/env python3
"""Brand config tests: the product name comes from scripts/brand.py only.

  * derived forms (upper / slug / camel) follow BRAND_NAME;
  * placeholders ({{BRAND}}, {{LEGAL_ENTITY}}...) and the JS mirror (window.__BRAND__) are filled in;
  * no hardcoded product name ("Lineage Compass" and its variants) outside brand.py, the tests and docs;
  * the served pages, legal pages and standalone/frozen renders show the brand from brand.py;
  * ?capture=1 (ad-clip mode) markup exists.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
import brand  # noqa: E402

PASSED = FAILED = 0


def check(ok: bool, msg: str) -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  PASS  {msg}")
    else:
        FAILED += 1
        print(f"  FAIL  {msg}")


# Spellings of the previous product name ("Lineage Compass") and its domain that must not be hardcoded.
# The internal JS global LineageCompassTiles (web/tiles.js) is not displayed and is excluded.
NAME_RE = re.compile(r"lineage[ -_]?compass(?!tiles)", re.I)
ALLOWED = {"scripts/brand.py", "README.md"}


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=PROJECT_ROOT, capture_output=True, text=True).stdout
    return [l for l in out.splitlines() if l]


def test_units() -> None:
    print("\n[1] brand.py derived forms and placeholders")
    words = brand.BRAND_NAME.split()
    check(brand.BRAND_UPPER == brand.BRAND_NAME.upper(), "BRAND_UPPER")
    check(brand.BRAND_SLUG == "-".join(w.lower() for w in words), "BRAND_SLUG")
    check(brand.BRAND_CAMEL == "".join(w[:1].upper() + w[1:] for w in words), "BRAND_CAMEL")
    check(brand.DEFAULT_USER_AGENT.startswith(brand.BRAND_CAMEL + "/"), "default User-Agent uses BRAND_CAMEL")
    check(brand.STANDALONE_FILENAME == f"{brand.BRAND_SLUG}-map.html", "standalone file name uses BRAND_SLUG")
    check(brand.BRAND_NAME == "Globe Roots", "BRAND_NAME is Globe Roots")
    check(brand.LEGAL_ENTITY == "[ENTITY NAME]", "LEGAL_ENTITY is the placeholder [ENTITY NAME]")
    check("lineagecompass" not in (brand.DOMAIN + brand.SITE_URL + brand.SUPPORT_EMAIL).lower()
          and "globeroots" not in brand.DOMAIN.lower(), "DOMAIN/SUPPORT_EMAIL: no unowned domain")
    t = brand.apply_brand('<a href="mailto:{{SUPPORT_EMAIL}}">{{SUPPORT_EMAIL}}</a> {{SITE_URL}}')
    check("mailto:" not in t if brand.SUPPORT_EMAIL.startswith("[") else "mailto:" in t,
          "mailto link dropped when the support address is a bracketed placeholder")
    t = brand.apply_brand("{{BRAND}}|{{BRAND_UPPER}}|{{BRAND_SLUG}}|{{BRAND_CAMEL}}|{{LEGAL_ENTITY}}|{{LEGAL_ENTITY_UPPER}}")
    check(t == "|".join([brand.BRAND_NAME, brand.BRAND_UPPER, brand.BRAND_SLUG, brand.BRAND_CAMEL,
                         brand.LEGAL_ENTITY, brand.LEGAL_ENTITY.upper()]), "all placeholders replaced")
    js = brand.brand_js()
    check(js.startswith("<script>window.__BRAND__=") and f'"name": "{brand.BRAND_NAME}"' in js, "JS mirror window.__BRAND__")


def test_no_hardcoded() -> None:
    print("\n[2] no hardcoded product name outside brand.py, tests and docs")
    offenders = []
    for rel in tracked_files():
        if rel in ALLOWED or rel.startswith("docs/") or Path(rel).name.startswith("test_"):
            continue
        p = PROJECT_ROOT / rel
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if NAME_RE.search(line):
                offenders.append(f"{rel}:{i}")
    check(not offenders, f"no hardcoded product name in code/static files {offenders[:10]}")
    idx = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
    check(idx.count("{{BRAND}}") >= 6 and "<!-- @brand-js -->" in idx, "index.html uses {{BRAND}} placeholders + @brand-js")
    for doc in ("privacy-policy-draft.md", "terms-of-service-draft.md"):
        md = (PROJECT_ROOT / "docs" / "ops" / doc).read_text(encoding="utf-8")
        stripped = md.replace(brand.LEGAL_ENTITY, "").replace(brand.LEGAL_ENTITY.upper(), "")
        check("{{BRAND}}" in md and not NAME_RE.search(stripped),
              f"{doc}: product name via {{{{BRAND}}}}, legal entity via placeholder")


def test_no_entity_name() -> None:
    print("\n[2b] no specific legal-entity name (e.g. 'Launchpad 2Seven') in tracked files")
    pat = re.compile(r"launch\s*pad", re.I)
    offenders = []
    for rel in tracked_files():
        if Path(rel).name.startswith("test_"):
            continue
        try:
            text = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if pat.search(line):
                offenders.append(f"{rel}:{i}")
    check(not offenders, f"no 'Launchpad' in tracked non-test files {offenders[:10]}")


def test_served() -> None:
    print("\n[3] served pages show the brand from brand.py")
    from test_hosted_mode import Client, start_server  # noqa: E402
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="lc-brand-test-"))
    proc = None
    try:
        proc, base, _ = start_server({"HOSTED_MODE": "true"}, tmp / "A", "A", "http://127.0.0.1:9")
        c = Client(base, "v")
        s, _, page = c.get("/")
        page = str(page)
        check(s == 200 and f"<title>{brand.BRAND_NAME} ·" in page and f"<h1>{brand.BRAND_NAME}</h1>" in page
              and f'og:site_name" content="{brand.BRAND_NAME}"' in page, "/ title, header and OG site name = BRAND_NAME")
        check("{{BRAND" not in page and "{{LEGAL" not in page and "@brand-js" not in page and "window.__BRAND__=" in page,
              "/ has no leftover placeholders; JS mirror injected")
        pages = {}
        for path in ("/terms", "/refund", "/privacy"):
            s, _, body = c.get(path)
            body = str(body)
            pages[path] = body
            check(s == 200 and brand.BRAND_NAME in body and "{{" not in body, f"{path}: brand filled in")
            check("lineagecompass" not in body.lower() and "lineage compass" not in body.lower(),
                  f"{path}: no previous name or unowned domain")
            check("mailto:[CONTACT_EMAIL]" not in body, f"{path}: no mailto link to a placeholder")
        check("TO THE MAXIMUM EXTENT PERMITTED BY LAW, [ENTITY NAME]," in pages["/terms"],
              "/terms: all-caps liability line uses the [ENTITY NAME] placeholder")
        for path, body in [("/", page)] + list(pages.items()):
            check("launchpad" not in body.lower(), f"{path}: no specific legal-entity name")
        s, h, sa = c.get("/api/map-standalone")
        check(s == 200 and f'filename="{brand.STANDALONE_FILENAME}"' in (h.get("Content-Disposition") or "")
              and "window.__BRAND__=" in str(sa) and "{{BRAND" not in str(sa) and "{{LEGAL" not in str(sa), "standalone download branded from brand.py")
    finally:
        if proc:
            proc.terminate()


def test_capture_flag() -> None:
    print("\n[4] ?capture=1 ad-clip mode")
    idx = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
    css = (PROJECT_ROOT / "web" / "styles.css").read_text(encoding="utf-8")
    js = (PROJECT_ROOT / "web" / "landing.js").read_text(encoding="utf-8")
    check('get("capture")==="1"' in idx and 'classList.add("lc-capture")' in idx, "index.html sets html.lc-capture for ?capture=1")
    check('params.get("capture") === "1"' in js, "landing globe skipped for ?capture=1")
    for sel in (".top-bar", ".poster-btn", ".ph-pill", ".timeline-controls", ".footer-legal-text", ".landing"):
        check(f"html.lc-capture {sel}" in css, f"capture mode hides {sel}")
    check("html.lc-capture .leaflet-control-attribution" not in css and "html.lc-capture #geocode-credit { display: inline; }" in css,
          "capture mode keeps the tile/geocoder attribution")
    check((PROJECT_ROOT / "scripts" / "capture_ad_clip.py").exists(), "scripts/capture_ad_clip.py present")


def main() -> int:
    test_units()
    test_no_hardcoded()
    test_no_entity_name()
    test_served()
    test_capture_flag()
    print(f"\n{PASSED}/{PASSED + FAILED} checks passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())

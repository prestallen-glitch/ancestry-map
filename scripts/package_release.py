#!/usr/bin/env python3
"""Create a clean, shareable zip of the app (no personal data, caches or secrets).

    python3 scripts/package_release.py          # -> release/ancestry-map-YYYYMMDD.zip

Everything matched by .gitignore is left out, so the zip contains only code,
the web UI, the sample GEDCOM / sample geocode cache, and docs.
"""

from __future__ import annotations

import fnmatch
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def ignore_patterns() -> list[str]:
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")]


def ignored(rel: str, patterns: list[str]) -> bool:
    parts = rel.split("/")
    for pat in patterns:
        if pat.endswith("/"):
            if pat.rstrip("/") in parts[:-1] or any(fnmatch.fnmatch(p, pat.rstrip("/")) for p in parts[:-1]):
                return True
        elif "/" in pat:
            if fnmatch.fnmatch(rel, pat):
                return True
        elif any(fnmatch.fnmatch(p, pat) for p in parts):
            return True
    return False


def main() -> int:
    patterns = ignore_patterns() + [".git/"]
    out_dir = ROOT / "release"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"ancestry-map-{time.strftime('%Y%m%d')}.zip"
    count = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(ROOT.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT).as_posix()
            if ignored(rel, patterns):
                continue
            info = zipfile.ZipInfo.from_file(path, f"ancestry-map/{rel}")
            with open(path, "rb") as fh:
                zf.writestr(info, fh.read(), zipfile.ZIP_DEFLATED)
            count += 1
    print(f"Wrote {out} ({count} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

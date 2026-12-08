#!/usr/bin/env python3
"""Record a short ad clip (about 10-15 s) of the Example Family map animation.

The page is opened with ?capture=1&skip=1, which skips the landing globe and hides every menu,
button, overlay, the brand title/logo and the footer copyright that names the brand. The map-tile
and geocoder attribution (required by their licenses) stays visible.

Only the built-in Example Family data is used, never an uploaded or real family tree: the script
refuses to record if the page is not showing the example data.

Output (default build-notes/ad-clips/, which is gitignored):
  example-family-1080x1080.mp4   square
  example-family-1080x1920.mp4   vertical (Reels / TikTok / Stories)
Playwright records WebM; it is converted to H.264 MP4 with ffmpeg when ffmpeg is installed,
otherwise the WebM is kept.

Usage (needs Playwright + a Chrome/Chromium; ffmpeg optional):
  python3 scripts/capture_ad_clip.py                       # starts a local server itself
  python3 scripts/capture_ad_clip.py --base-url http://127.0.0.1:8765
  python3 scripts/capture_ad_clip.py --seconds 14 --out build-notes/ad-clips
"""

from __future__ import annotations

import argparse
import re
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SIZES = {"1080x1080": (1080, 1080), "1080x1920": (1080, 1920)}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_local_server() -> tuple[subprocess.Popen, str, Path]:
    port = free_port()
    tmp = Path(tempfile.mkdtemp(prefix="lc-adclip-"))
    env = dict(os.environ)
    for k in ("HOSTED_MODE", "PORT", "HOST", "FAMILYSEARCH_CLIENT_ID"):
        env.pop(k, None)
    env.update({"HOSTED_MODE": "true", "HOST": "127.0.0.1", "PORT": str(port),
                "ANCESTRY_MAP_DATA_DIR": str(tmp / "data"), "ANCESTRY_MAP_HOME": str(tmp / "home")})
    proc = subprocess.Popen([sys.executable, str(PROJECT_ROOT / "scripts" / "serve_map.py")], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/api/health", timeout=2).read()
            return proc, base, tmp
        except Exception:
            time.sleep(0.3)
    proc.kill()
    raise SystemExit("local server did not start")


def record(base: str, out: Path, seconds: float, lead_in: float, chrome: str | None) -> list[Path]:
    from playwright.sync_api import sync_playwright

    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome) if chrome else p.chromium.launch()
        for label, (w, h) in SIZES.items():
            tmpdir = Path(tempfile.mkdtemp(prefix="lc-adclip-video-"))
            ctx = browser.new_context(viewport={"width": w, "height": h},
                                      record_video_dir=str(tmpdir), record_video_size={"width": w, "height": h})
            page = ctx.new_page()
            page.goto(f"{base}/?capture=1&skip=1", wait_until="load")
            page.wait_for_function("window.lcApp && window.lcApp.isExample && window.lcApp.isExample()", timeout=30000)
            # Start from "just you" (timeline rewound) so the clip shows the tree unfolding.
            page.evaluate("""() => { const s = document.getElementById('year-slider');
                s.value = s.min; s.dispatchEvent(new Event('input', {bubbles: true})); }""")
            page.wait_for_timeout(800)
            page.evaluate("window.lcApp.captureFill && window.lcApp.captureFill()")
            page.wait_for_timeout(int(lead_in * 1000))
            page.evaluate("document.getElementById('btn-play').click()")  # hidden in capture mode: click via JS
            page.wait_for_timeout(int(seconds * 1000))
            video = page.video
            ctx.close()  # finalizes the recording
            webm = Path(video.path())
            browser_started = tmpdir
            target = out / f"example-family-{label}.mp4"
            ffmpeg = shutil.which("ffmpeg")
            trim = detect_blank_lead(webm, ffmpeg) if ffmpeg else 0.0
            if ffmpeg:
                subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-ss", f"{trim:.2f}", "-i", str(webm), "-an",
                                "-vf", f"scale={w}:{h}:flags=lanczos,format=yuv420p", "-r", "30",
                                "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-movflags", "+faststart",
                                str(target)], check=True)
            else:
                target = out / f"example-family-{label}.webm"
                shutil.copyfile(webm, target)
            shutil.rmtree(browser_started, ignore_errors=True)
            results.append(target)
        browser.close()
    return results


def detect_blank_lead(webm: Path, ffmpeg: str) -> float:
    """Seconds at the start of the recording before the basemap tiles are drawn (page load),
    judged by average luma of the top half of the frame (dark page background vs pale map)."""
    t = 0.0
    while t < 6.0:
        out = subprocess.run([ffmpeg, "-ss", f"{t:.2f}", "-i", str(webm), "-frames:v", "1",
                              "-vf", "crop=iw:ih/2:0:0,signalstats,metadata=print:key=lavfi.signalstats.YAVG",
                              "-f", "null", "-"], capture_output=True, text=True).stderr
        m = re.search(r"YAVG=([0-9.]+)", out)
        if m and float(m.group(1)) > 150:
            return t
        t += 0.25
    return 0.0


def duration(path: Path) -> str:
    probe = shutil.which("ffprobe")
    if not probe:
        return "?"
    out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True).stdout.strip()
    try:
        return f"{float(out):.1f} s"
    except ValueError:
        return "?"


def main() -> int:
    ap = argparse.ArgumentParser(description="Record Example Family ad clips (1080x1080 and 1080x1920).")
    ap.add_argument("--base-url", help="Existing server to record (default: start a local hosted-mode server).")
    ap.add_argument("--out", default=str(PROJECT_ROOT / "build-notes" / "ad-clips"))
    ap.add_argument("--seconds", type=float, default=12.0, help="Seconds recorded after Play is pressed (default 12).")
    ap.add_argument("--lead-in", type=float, default=1.5, help="Seconds of still map before Play (default 1.5).")
    ap.add_argument("--chrome", default="/usr/bin/google-chrome" if Path("/usr/bin/google-chrome").exists() else None)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    proc = tmp = None
    base = args.base_url
    try:
        if not base:
            proc, base, tmp = start_local_server()
        for path in record(base.rstrip("/"), out, args.seconds, args.lead_in, args.chrome):
            print(f"{path}  ({duration(path)})")
    finally:
        if proc:
            proc.terminate()
            proc.wait(timeout=10)
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

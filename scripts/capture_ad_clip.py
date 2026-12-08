#!/usr/bin/env python3
"""Record short, brand-free ad clips of the Example Family map animation (1080x1080 and 1080x1920).

The page is opened with ?capture=1&skip=1, which skips the landing globe and hides every menu,
button, overlay, the brand title/logo and the footer copyright that names the brand. The map-tile
and geocoder attribution (required by their licenses) stays visible.

Only the built-in Example Family data is used, never an uploaded or real family tree: the script
refuses to record if the page is not showing the example data.

How a clip is cut:
  * The script drives the timeline slider itself along a piecewise schedule instead of pressing
    Play at a constant speed. It starts one year after the latest ancestor birth year (1959 for the
    Example Family, no pin yet), reaches that birth year (1958) after a short lead, moves slowly
    (--slow-rate, default 3.5 timeline years/s) while a generation's pins and arcs appear, and races
    through each ~20-year gap between generations in --gap-seconds (default 0.65 s). Without this,
    those gaps are ~3 s in which only the year counter moves.
  * Frames come from the Chrome DevTools screencast (PNG, with a timestamp per frame), plus a
    baseline screenshot taken just before Play. The screencast clock is not the Python clock, so
    the cut points are found from the pixels of the frames (map area only):
      start = the first captured frame that differs from the baseline (the first pin/arc drawn),
      end   = the last captured frame that differs from the one before it (the fullest map).
    The clip therefore starts exactly on the first frame that shows a pin or arc.
  * After playback ends on the fullest map (every pin and arc), that last frame is held for
    --hold seconds (default 2), so the final frame works as a thumbnail.
  * Frames are encoded to constant 30 fps H.264 MP4 with ffmpeg (frames are repeated/dropped to
    follow their real timestamps).

Output (default build-notes/ad-clips/, gitignored):
  example-family-1080x1080.mp4 / example-family-1080x1920.mp4
  example-family-1080x1080-final.png / example-family-1080x1920-final.png   (final frame)

Usage (needs Playwright + Chrome/Chromium + ffmpeg):
  python3 scripts/capture_ad_clip.py                       # starts a local server itself
  python3 scripts/capture_ad_clip.py --base-url http://127.0.0.1:8765
"""

from __future__ import annotations

import argparse
import base64
import json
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
FPS = 30

COUNT_JS = """() => {
  const vis = e => { const s = getComputedStyle(e); return s.display !== 'none' && s.visibility !== 'hidden' && +s.opacity > 0.05; };
  const pins = [...document.querySelectorAll('.leaflet-marker-icon')].filter(vis).length;
  const arcs = [...document.querySelectorAll('path.lineage-arc')].filter(vis).length;
  return {pins, arcs, year: (document.getElementById('current-year') || {}).textContent || '',
          playing: !!window.lcApp.isPlaying()};
}"""

SETUP_JS = """(startYear) => {
  const s = document.getElementById('year-slider');
  const now = Number((document.getElementById('current-year').textContent || '').split('\\u2192')[0].trim()) || 2026;
  s.value = String(Math.max(0, now - startYear));
  s.dispatchEvent(new Event('input', {bubbles: true}));
  const sp = document.getElementById('speed-select');
  sp.value = '0.5';
  sp.dispatchEvent(new Event('change', {bubbles: true}));
}"""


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


def latest_birth_year() -> int:
    data = json.loads((PROJECT_ROOT / "data" / "example_map.json").read_text(encoding="utf-8"))
    years = [m.get("year") for m in data.get("markers", []) if isinstance(m.get("year"), int) and not m.get("anchor")]
    return max(years)


SET_YEAR_JS = """(year) => {
  const s = document.getElementById('year-slider');
  const now = Number((document.getElementById('current-year').textContent || '').split('\\u2192')[0].trim()) || 2026;
  s.value = String(Math.max(0, Math.round(now - year)));
  s.dispatchEvent(new Event('input', {bubbles: true}));
}"""


def example_birth_years() -> list[int]:
    data = json.loads((PROJECT_ROOT / "data" / "example_map.json").read_text(encoding="utf-8"))
    return sorted({m.get("year") for m in data.get("markers", [])
                   if isinstance(m.get("year"), int) and not m.get("anchor")}, reverse=True)


def build_schedule(births: list[int], cluster_gap_years: int = 10, slow_years_per_sec: float = 3.5,
                   gap_seconds: float = 0.65, lead_seconds: float = 0.12) -> list[tuple[float, float]]:
    """Piecewise-linear timeline schedule [(year, seconds)] for the clip.

    The Example Family's ancestor births come in generations separated by ~20-year gaps. At a
    constant speed those gaps are ~3 s of nothing but the year counter moving. The schedule keeps a
    slow pace while a generation's pins/arcs appear and races through the gaps between generations
    in `gap_seconds`, so new pins/arcs keep landing within about a second of each other.
    """
    clusters: list[list[int]] = [[births[0]]]
    for y in births[1:]:
        if clusters[-1][-1] - y > cluster_gap_years:
            clusters.append([y])
        else:
            clusters[-1].append(y)
    pts: list[tuple[float, float]] = []
    t = 0.0
    year = float(births[0] + 1)          # one year after the latest birth: no pin yet
    pts.append((year, t))
    t += lead_seconds
    year = float(births[0])              # first pin appears here -> clip start
    pts.append((year, t))
    for i, cl in enumerate(clusters):
        if i > 0:
            # gap: from just after the previous cluster's oldest birth to this cluster's newest
            t += gap_seconds
            year = float(cl[0])
            pts.append((year, t))
        oldest = float(min(cl))
        if oldest < year:
            t += (year - oldest) / slow_years_per_sec
            year = oldest
            pts.append((year, t))
    return pts


def schedule_year(pts: list[tuple[float, float]], t: float) -> float:
    if t <= pts[0][1]:
        return pts[0][0]
    for (y0, t0), (y1, t1) in zip(pts, pts[1:]):
        if t0 <= t <= t1:
            return y0 if t1 == t0 else y0 + (y1 - y0) * (t - t0) / (t1 - t0)
    return pts[-1][0]



def record_one(browser, base: str, w: int, h: int, start_year: int, hold: float, frames_dir: Path,
               slow_rate: float = 3.5, gap_seconds: float = 0.65) -> dict:
    ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1)
    page = ctx.new_page()
    page.goto(f"{base}/?capture=1&skip=1", wait_until="load")
    page.wait_for_function("window.lcApp && window.lcApp.isExample && window.lcApp.isExample()", timeout=30000)
    page.wait_for_timeout(1500)  # basemap tiles
    page.evaluate(SETUP_JS, start_year)
    page.evaluate("window.lcApp.captureFill && window.lcApp.captureFill()")
    page.wait_for_timeout(2500)  # tiles at the new zoom
    before = page.evaluate(COUNT_JS)
    if before["pins"] or before["arcs"]:
        raise SystemExit(f"start position already shows pins/arcs: {before}")

    cdp = ctx.new_cdp_session(page)
    frames: list[tuple[float, Path]] = []
    frames_dir.mkdir(parents=True, exist_ok=True)

    def on_frame(ev):
        idx = len(frames)
        path = frames_dir / f"f{idx:05d}.png"
        path.write_bytes(base64.b64decode(ev["data"]))
        frames.append((float(ev["metadata"].get("timestamp") or time.time()), path))
        try:
            cdp.send("Page.screencastFrameAck", {"sessionId": ev["sessionId"]})
        except Exception:
            pass

    cdp.on("Page.screencastFrame", on_frame)
    baseline = frames_dir / "baseline.png"
    page.screenshot(path=str(baseline))
    cdp.send("Page.startScreencast", {"format": "png", "maxWidth": w, "maxHeight": h, "everyNthFrame": 1})
    page.wait_for_timeout(300)
    # Drive the timeline ourselves along a piecewise schedule (slow within a generation, fast across
    # the gaps between generations) instead of pressing Play at a constant speed.
    schedule = build_schedule(example_birth_years(), slow_years_per_sec=slow_rate, gap_seconds=gap_seconds)
    seen_pin = False
    t_start = time.time()
    total = schedule[-1][1]
    last_year = None
    while True:
        t = time.time() - t_start
        year = schedule_year(schedule, t)
        yr = int(round(year))
        if yr != last_year:
            page.evaluate(SET_YEAR_JS, yr)
            last_year = yr
        c = page.evaluate(COUNT_JS)
        if c["pins"] or c["arcs"]:
            seen_pin = True
        if t >= total:
            break
        page.wait_for_timeout(15)
    page.wait_for_timeout(int((hold + 0.5) * 1000))
    try:
        cdp.send("Page.stopScreencast")
    except Exception:
        pass
    final = page.evaluate(COUNT_JS)
    ctx.close()
    if not seen_pin:
        raise SystemExit("no pins appeared")
    return {"frames": frames, "final": final, "baseline": baseline}


_PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _png_chunks(path: Path):
    data = Path(path).read_bytes()
    if data[:8] != _PNG_SIG:
        raise SystemExit(f"not a PNG: {path}")
    pos = 8
    while pos < len(data):
        length = int.from_bytes(data[pos:pos + 4], "big")
        ctype = data[pos + 4:pos + 8]
        yield ctype, data[pos + 8:pos + 8 + length]
        pos += 12 + length


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def load_png_map_area(path: Path, ignore_bottom_frac: float) -> tuple[int, int, bytes]:
    """Decode an 8-bit RGB/RGBA (non-interlaced) PNG with the standard library and return
    (width, rows_kept, RGB bytes of the top rows, excluding the bottom strip)."""
    import struct
    import zlib
    width = height = depth = ctype = interlace = None
    idat = bytearray()
    for t, body in _png_chunks(path):
        if t == b"IHDR":
            width, height, depth, ctype, _comp, _filt, interlace = struct.unpack(">IIBBBBB", body)
        elif t == b"IDAT":
            idat += body
    if depth != 8 or ctype not in (2, 6) or interlace:
        raise SystemExit(f"unsupported PNG format in {path} (depth={depth}, color={ctype})")
    bpp = 3 if ctype == 2 else 4
    raw = zlib.decompress(bytes(idat))
    stride = width * bpp
    keep = int(height * (1.0 - ignore_bottom_frac))
    out = bytearray()
    prev = bytearray(stride)
    pos = 0
    for y in range(height):
        f = raw[pos]
        line = bytearray(raw[pos + 1:pos + 1 + stride])
        pos += 1 + stride
        if f == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif f == 3:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif f == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                c = prev[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + _paeth(a, prev[i], c)) & 0xFF
        elif f != 0:
            raise SystemExit(f"bad PNG filter {f} in {path}")
        prev = line
        if y < keep:
            if bpp == 3:
                out += line
            else:
                for x in range(width):
                    out += line[x * 4:x * 4 + 3]
    return width, keep, bytes(out)


class FrameCompare:
    """Compares captured frames on the map area only (the bottom strip, where the hidden timeline
    readout lives, is ignored so a ticking year there never counts as motion)."""

    def __init__(self, ignore_bottom_frac: float = 0.12):
        self.frac = ignore_bottom_frac
        self.cache: dict[Path, bytes] = {}

    def get(self, path: Path) -> bytes:
        if path not in self.cache:
            self.cache[path] = load_png_map_area(path, self.frac)[2]
        return self.cache[path]

    def differs(self, a: Path, b: Path, threshold: int = 24, min_pixels: int = 30) -> bool:
        da, db = self.get(a), self.get(b)
        if len(da) != len(db):
            return True
        n = 0
        for i in range(0, len(da), 3):
            if (abs(da[i] - db[i]) > threshold or abs(da[i + 1] - db[i + 1]) > threshold
                    or abs(da[i + 2] - db[i + 2]) > threshold):
                n += 1
                if n >= min_pixels:
                    return True
        return False


def first_changed_frame(frames, baseline: Path, cmp: FrameCompare) -> int:
    for i, (_, path) in enumerate(frames):
        if cmp.differs(baseline, path):
            return i
    raise SystemExit("no frame differs from the baseline: nothing appeared")


def last_motion_frame(frames, start_idx: int, cmp: FrameCompare) -> int:
    last = start_idx
    for i in range(start_idx + 1, len(frames)):
        if cmp.differs(frames[i - 1][1], frames[i][1]):
            last = i
    return last


def encode(rec: dict, w: int, h: int, hold: float, target: Path, final_png: Path) -> dict:
    frames = rec["frames"]
    baseline = rec["baseline"]
    cmp = FrameCompare()
    # Clocks differ (the screencast metadata timestamp is not the Python wall clock), so the cut is
    # decided from the pixels of the captured frames themselves, not from timestamps:
    #  * start = the first frame that differs from the pre-playback baseline (first pin/arc drawn)
    #  * end   = the last frame that differs from its predecessor (fullest map), after which the
    #            frame is held for --hold seconds
    start_idx = first_changed_frame(frames, baseline, cmp)
    end_idx = last_motion_frame(frames, start_idx, cmp)
    used = frames[start_idx:end_idx + 1]
    lines = []
    for i, (ts, path) in enumerate(used):
        nxt = used[i + 1][0] if i + 1 < len(used) else ts + 1.0 / FPS
        lines.append(f"file '{path}'\nduration {max(nxt - ts, 0.001):.4f}")
    hold_frames = max(1, round(hold * FPS))
    for _ in range(hold_frames):
        lines.append(f"file '{used[-1][1]}'\nduration {1.0 / FPS:.4f}")
    lines.append(f"file '{used[-1][1]}'")
    concat = target.parent / f"{target.stem}-concat.txt"
    concat.write_text("\n".join(lines) + "\n", encoding="utf-8")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat),
                    "-vf", f"scale={w}:{h}:flags=lanczos,fps={FPS},format=yuv420p",
                    "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-movflags", "+faststart", str(target)],
                   check=True)
    concat.unlink(missing_ok=True)
    shutil.copyfile(used[-1][1], final_png)
    return {"clip_seconds": duration_seconds(target), "source_frames": len(used),
            "start_idx": start_idx, "end_idx": end_idx, "hold_frames": hold_frames}


def duration_seconds(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return 0.0


def main() -> int:
    ap = argparse.ArgumentParser(description="Record brand-free Example Family ad clips (1080x1080 and 1080x1920).")
    ap.add_argument("--base-url", help="Existing server to record (default: start a local hosted-mode server).")
    ap.add_argument("--out", default=str(PROJECT_ROOT / "build-notes" / "ad-clips"))
    ap.add_argument("--hold", type=float, default=2.0, help="Seconds the final (fullest) frame is held (default 2).")
    ap.add_argument("--start-year", type=int, default=None,
                    help="Timeline position before Play (default: one year after the latest Example birth year).")
    ap.add_argument("--slow-rate", type=float, default=3.5,
                    help="Timeline years per second while a generation's pins/arcs appear (default 3.5).")
    ap.add_argument("--gap-seconds", type=float, default=0.65,
                    help="Seconds spent racing through each gap between generations (default 0.65).")
    ap.add_argument("--chrome", default="/usr/bin/google-chrome" if Path("/usr/bin/google-chrome").exists() else None)
    args = ap.parse_args()
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg is required")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    start_year = args.start_year if args.start_year is not None else latest_birth_year() + 1
    from playwright.sync_api import sync_playwright

    proc = tmp = None
    base = args.base_url
    try:
        if not base:
            proc, base, tmp = start_local_server()
        base = base.rstrip("/")
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=args.chrome) if args.chrome else p.chromium.launch()
            for label, (w, h) in SIZES.items():
                fdir = Path(tempfile.mkdtemp(prefix="lc-adclip-frames-"))
                rec = record_one(browser, base, w, h, start_year, args.hold, fdir,
                                 slow_rate=args.slow_rate, gap_seconds=args.gap_seconds)
                target = out / f"example-family-{label}.mp4"
                final_png = out / f"example-family-{label}-final.png"
                info = encode(rec, w, h, args.hold, target, final_png)
                print(f"{target}  {info['clip_seconds']:.2f} s   final pins={rec['final']['pins']} "
                      f"arcs={rec['final']['arcs']}   -> {final_png}")
                print(f"    source frames {info['source_frames']}: start idx {info['start_idx']} "
                      f"(first frame that differs from the pre-playback baseline), end idx {info['end_idx']} "
                      f"(last frame with motion) + {info['hold_frames']} held frames")
                shutil.rmtree(fdir, ignore_errors=True)
            browser.close()
    finally:
        if proc:
            proc.terminate()
            proc.wait(timeout=10)
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

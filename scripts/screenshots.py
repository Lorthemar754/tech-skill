#!/usr/bin/env python3
"""Lean evidence screenshots for audit findings, uploaded to the team image host.

A screenshot earns its place only when it proves a visual defect that text
cannot: a pop-up covering content, horizontal overflow, unreadably small
text, pasted-in markup debris that shows on the page, an empty heading
block, a broken 404 design. Never shoot a passing item, never a full page.

Capture rule (keeps images small and to the point):

* ``selector`` given: the element is scrolled into view, outlined in red
  (``highlight``, on by default) and clipped with 24 px padding; the clip is
  capped at 1200 CSS px tall (``truncated``). A missing or invisible element
  is an error: no fallback to a whole page.
* ``full_viewport`` with a selector: one screen scrolled to the outlined
  element (context around it) instead of a tight clip.
* no ``selector``: only the current viewport, never ``full_page``.
* desktop 1366x900 is the default; mobile 390x844 only for defects of the
  mobile layout itself (overflow, tap targets, mobile-only blocks).
* PNG at native resolution (desktop scale 1, mobile scale 2), no downscaling
  and no lossy re-encoding: text in a screenshot must stay readable
  (a WebP downscaled to 800 px made a paragraph of copy illegible).

Every audited URL is checked with ``validate_url_strict`` and every browser
request goes through ``make_safe_playwright_route_handler``. The upload is a
multipart POST (field ``file``) to ``SCREENSHOT_UPLOAD_URL`` with
``Authorization: Bearer SCREENSHOT_UPLOAD_TOKEN``; both come from the
environment, else the nearest ``.env`` above the working directory, else
the plugin ``.env``. The token is never printed. The upload host is the
team's own server, never an audited URL.

Usage:
    python3 scripts/screenshots.py --spec shots.json --out shots-result.json
    python3 scripts/screenshots.py --url https://example.com/ --viewport mobile --selector h1 --id h1 --out r.json
    python3 scripts/screenshots.py --spec shots.json --out r.json --no-upload --dir ./screenshots

Spec: JSON list of {"id", "url", "viewport": "desktop" (default)|"mobile", "selector",
"highlight", "full_viewport", "note", "wait_ms", "scroll_to"}.

Exit codes: 0 = at least one shot succeeded (or the spec was empty),
1 = every shot failed, 2 = bad arguments or upload credentials missing.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
from typing import Optional
from urllib.parse import urlparse

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
_PLUGIN_ROOT = os.path.dirname(_SCRIPTS_DIR)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

try:  # the pure helpers below must import without the runtime (offline tests)
    from url_safety import (  # noqa: E402
        URLSafetyError,
        make_safe_playwright_route_handler,
        playwright_http_credentials,
        validate_url_strict,
    )
except ImportError:  # pragma: no cover
    URLSafetyError = ValueError
    make_safe_playwright_route_handler = playwright_http_credentials = validate_url_strict = None

try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - surfaced by the CLI
    sync_playwright = None
    PlaywrightTimeout = Exception

MOBILE_UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
             "Chrome/150.0.7871.114 Mobile Safari/537.36 TechSEO/1.0")
DESKTOP_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/150.0.7871.114 Safari/537.36 TechSEO/1.0")
PROFILES = {
    "mobile": {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True,
               "has_touch": True, "user_agent": MOBILE_UA},
    "desktop": {"viewport": {"width": 1366, "height": 900}, "device_scale_factor": 1,
                "user_agent": DESKTOP_UA},
}
PADDING = 24
MAX_CLIP_HEIGHT = 1200
MAX_WIDTH = 800
MAX_BYTES = 150 * 1024
QUALITY_STEPS = (0.7, 0.6, 0.5, 0.4, 0.3)
UPLOAD_KEYS = ("SCREENSHOT_UPLOAD_URL", "SCREENSHOT_UPLOAD_TOKEN")
_ID_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class SpecError(ValueError):
    pass


class CredentialsMissing(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------
def normalize_spec(raw) -> list[dict]:
    """Validate and fill defaults for a list of shot specs."""
    if not isinstance(raw, list):
        raise SpecError("spec must be a JSON list of shots")
    shots, seen = [], set()
    for i, s in enumerate(raw):
        if not isinstance(s, dict):
            raise SpecError(f"shot {i}: must be an object")
        url = (s.get("url") or "").strip()
        if not url or urlparse(url).scheme not in ("http", "https"):
            raise SpecError(f"shot {i}: url must be http(s)")
        viewport = s.get("viewport") or "desktop"
        if viewport not in PROFILES:
            raise SpecError(f"shot {i}: viewport must be mobile or desktop")
        selector = (s.get("selector") or "").strip() or None
        shot_id = _ID_SAFE.sub("-", str(s.get("id") or f"shot-{i + 1}")).strip("-") or f"shot-{i + 1}"
        if shot_id in seen:
            shot_id = f"{shot_id}-{i + 1}"
        seen.add(shot_id)
        wait_ms = s.get("wait_ms", 1500)
        if not isinstance(wait_ms, int) or not 0 <= wait_ms <= 15000:
            raise SpecError(f"shot {i}: wait_ms must be an integer 0..15000")
        shots.append({
            "id": shot_id, "url": url, "viewport": viewport, "selector": selector,
            "highlight": bool(s.get("highlight", selector is not None)),
            "full_viewport": bool(s.get("full_viewport", False)),
            "note": str(s.get("note") or ""), "wait_ms": wait_ms,
            "scroll_to": (s.get("scroll_to") or "").strip() or None,
        })
    return shots


def compute_clip(box: dict, viewport: dict, padding: int = PADDING,
                 max_height: int = MAX_CLIP_HEIGHT) -> tuple[dict, bool]:
    """Clip around an element box (page coordinates). Returns (clip, truncated)."""
    x = max(0.0, box["x"] - padding)
    y = max(0.0, box["y"] - padding)
    right = min(float(viewport["width"]), box["x"] + box["width"] + padding)
    width = max(1.0, right - x)
    height = box["height"] + (box["y"] - y) + padding
    truncated = height > max_height
    height = min(height, max_height)
    return {"x": round(x, 1), "y": round(y, 1), "width": round(width, 1), "height": round(max(1.0, height), 1)}, truncated


def target_size(width: int, height: int, max_width: int = MAX_WIDTH) -> tuple[int, int]:
    """Downscale (never upscale) so the width is at most ``max_width``."""
    if width <= max_width:
        return width, height
    ratio = max_width / width
    return max_width, max(1, round(height * ratio))


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------
def _parse_env_file(path: str) -> dict:
    values = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


def _env_files(cwd: Optional[str] = None, plugin_root: str = _PLUGIN_ROOT) -> list[str]:
    """Nearest .env above cwd, then the plugin .env (highest priority first)."""
    files = []
    directory = cwd or os.getcwd()
    while True:
        candidate = os.path.join(directory, ".env")
        if os.path.isfile(candidate):
            files.append(candidate)
            break
        parent = os.path.dirname(directory)
        if parent == directory:
            break
        directory = parent
    plugin_env = os.path.join(plugin_root, ".env")
    if os.path.isfile(plugin_env) and plugin_env not in files:
        files.append(plugin_env)
    return files


def load_upload_config(cwd: Optional[str] = None, plugin_root: str = _PLUGIN_ROOT) -> dict:
    """Environment first, then .env files. Raises CredentialsMissing naming keys only."""
    merged: dict = {}
    for path in reversed(_env_files(cwd, plugin_root)):
        merged.update(_parse_env_file(path))
    cfg = {k: (os.environ.get(k) or merged.get(k) or "").strip() for k in UPLOAD_KEYS}
    missing = [k for k in UPLOAD_KEYS if not cfg[k]]
    if missing:
        raise CredentialsMissing("missing " + ", ".join(missing) + " (environment or .env)")
    if urlparse(cfg["SCREENSHOT_UPLOAD_URL"]).scheme != "https":
        raise CredentialsMissing("SCREENSHOT_UPLOAD_URL must be an https URL")
    if len(cfg["SCREENSHOT_UPLOAD_TOKEN"]) < 16:
        raise CredentialsMissing("SCREENSHOT_UPLOAD_TOKEN is shorter than 16 characters")
    return cfg


def _scrub(text: str, secret: Optional[str]) -> str:
    return text.replace(secret, "***") if secret else text


def absolute_image_url(url: str, upload_url: str) -> str:
    """The host answers without a scheme when PUBLIC_URL is unset (img.example.com/x.webp)."""
    url = url.strip()
    if url.startswith(("https://", "http://")):
        return url
    up = urlparse(upload_url)
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        return f"https://{up.netloc}{url}"
    return "https://" + url


def upload(path: str, cfg: dict, timeout: int = 60) -> dict:
    """POST the file to the image host. Returns {url, id} or {error}."""
    import requests

    token = cfg["SCREENSHOT_UPLOAD_TOKEN"]
    try:
        with open(path, "rb") as fh:
            r = requests.post(cfg["SCREENSHOT_UPLOAD_URL"], headers={"Authorization": f"Bearer {token}"},
                              files={"file": (os.path.basename(path), fh, "image/png")}, timeout=timeout)
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or not body.get("url"):
            return {"error": _scrub(f"upload HTTP {r.status_code}: {body.get('error') or r.text[:200]}", token)}
        return {"url": absolute_image_url(body["url"], cfg["SCREENSHOT_UPLOAD_URL"]), "id": body.get("id")}
    except Exception as exc:  # noqa: BLE001
        return {"error": _scrub(f"upload failed: {type(exc).__name__}: {exc}"[:300], token)}


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------
_ENCODE_JS = r"""
async ([src, w, h, q]) => {
  const img = new Image();
  await new Promise((ok, bad) => { img.onload = ok; img.onerror = bad; img.src = src; });
  const c = document.createElement('canvas'); c.width = w; c.height = h;
  const ctx = c.getContext('2d');
  ctx.imageSmoothingQuality = 'high';
  ctx.drawImage(img, 0, 0, w, h);
  return c.toDataURL('image/webp', q);
}
"""

_HIGHLIGHT_JS = r"""
(el) => { el.style.setProperty('outline', '3px solid #e11d48', 'important');
          el.style.setProperty('outline-offset', '2px', 'important'); }
"""


def png_size(png: bytes) -> tuple[int, int]:
    """Width and height from a PNG header."""
    if png[:8] != b"\x89PNG\r\n\x1a\n" or len(png) < 24:
        raise ValueError("not a PNG")
    return int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")


def _encode(encoder_page, png: bytes) -> tuple[bytes, int, int]:
    """Keep Playwright's PNG as it is: native resolution, lossless."""
    w, h = png_size(png)
    return png, w, h


def _encode_webp(encoder_page, png: bytes) -> tuple[bytes, int, int]:
    """Former lossy path (WebP, width <= MAX_WIDTH); kept for reference, unused."""
    src = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    w, h = target_size(*png_size(png))
    data = b""
    for q in QUALITY_STEPS:
        url = encoder_page.evaluate(_ENCODE_JS, [src, w, h, q])
        data = base64.b64decode(url.split(",", 1)[1])
        if len(data) <= MAX_BYTES:
            break
    return data, w, h


def _save(res: dict, out_dir: str, shot_id: str, data: bytes, w: int, h: int) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{shot_id}.png")
    with open(path, "wb") as fh:
        fh.write(data)
    res.update({"file": os.path.abspath(path), "width": w, "height": h, "bytes": len(data)})
    return res


def _shoot(browser, encoder_page, shot: dict, out_dir: str, timeout_ms: int) -> dict:
    res = {k: shot[k] for k in ("id", "url", "viewport", "selector", "note")}
    res.update({"file": None, "width": None, "height": None, "bytes": None, "uploaded_url": None,
                "upload_id": None, "error": None, "truncated": False})
    try:
        validate_url_strict(shot["url"])
    except URLSafetyError as exc:
        res["error"] = f"url_safety: {exc}"
        return res
    profile = PROFILES[shot["viewport"]]
    context = browser.new_context(**profile, **playwright_http_credentials(shot["url"]))
    try:
        page = context.new_page()
        page.route("**/*", make_safe_playwright_route_handler())
        try:
            page.goto(shot["url"], wait_until="load", timeout=timeout_ms)
        except PlaywrightTimeout:
            pass
        page.wait_for_timeout(shot["wait_ms"])
        if shot["scroll_to"]:
            loc = page.locator(shot["scroll_to"]).first
            if loc.count():
                loc.scroll_into_view_if_needed(timeout=5000)
        if shot["selector"]:
            loc = page.locator(shot["selector"]).first
            if not loc.count() or not loc.is_visible():
                res["error"] = "selector not found/visible"
                return res
            loc.scroll_into_view_if_needed(timeout=5000)
            if shot["highlight"]:
                loc.evaluate(_HIGHLIGHT_JS)
            if shot["full_viewport"]:  # element in context: one screen, scrolled to it
                png = page.screenshot(full_page=False, type="png")
                data, w, h = _encode(encoder_page, png)
                return _save(res, out_dir, shot["id"], data, w, h)
            bb = loc.bounding_box()
            if not bb or bb["width"] <= 0 or bb["height"] <= 0:
                res["error"] = "selector not found/visible"
                return res
            sx, sy = page.evaluate("() => [window.scrollX, window.scrollY]")
            box = {"x": bb["x"] + sx, "y": bb["y"] + sy, "width": bb["width"], "height": bb["height"]}
            clip, truncated = compute_clip(box, profile["viewport"])
            png = page.screenshot(clip=clip, full_page=True, type="png")
            res["truncated"] = truncated
        else:
            png = page.screenshot(full_page=False, type="png")
        data, w, h = _encode(encoder_page, png)
        _save(res, out_dir, shot["id"], data, w, h)
    except Exception as exc:  # noqa: BLE001 - one shot must not stop the rest
        res["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        context.close()
    return res


def run(shots: list[dict], out_dir: str, cfg: Optional[dict], timeout: int = 30) -> list[dict]:
    if sync_playwright is None:
        return [dict(id=s["id"], url=s["url"], viewport=s["viewport"], selector=s["selector"], note=s["note"],
                     file=None, width=None, height=None, bytes=None, uploaded_url=None, upload_id=None,
                     error="playwright is not installed; run /tech-seo setup", truncated=False) for s in shots]
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            enc_ctx = browser.new_context()
            encoder_page = enc_ctx.new_page()  # about:blank, only decodes data: URLs
            for shot in shots:
                res = _shoot(browser, encoder_page, shot, out_dir, timeout * 1000)
                if res["file"] and cfg:
                    up = upload(res["file"], cfg)
                    if up.get("error"):
                        res["error"] = up["error"]
                    else:
                        res["uploaded_url"], res["upload_id"] = up["url"], up.get("id")
                print(f"[shot] {shot['id']} {res['error'] or res['uploaded_url'] or res['file']}",
                      file=sys.stderr, flush=True)
                results.append(res)
            enc_ctx.close()
        finally:
            browser.close()
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description="Lean evidence screenshots, uploaded to the image host (JSON)")
    ap.add_argument("--spec", help="JSON list of shots")
    ap.add_argument("--url", help="Single shot: page URL")
    ap.add_argument("--viewport", choices=list(PROFILES), default="desktop")
    ap.add_argument("--selector", help="Single shot: CSS selector to clip around")
    ap.add_argument("--id", default="shot-1", help="Single shot: id (file name)")
    ap.add_argument("--note", default="")
    ap.add_argument("--dir", default="screenshots", help="Local folder for the images")
    ap.add_argument("--out", required=True, help="Write the results JSON here")
    ap.add_argument("--no-upload", action="store_true", help="Keep images local only")
    ap.add_argument("--timeout", type=int, default=30)
    args = ap.parse_args()

    if bool(args.spec) == bool(args.url):
        print("Error: give exactly one of --spec or --url", file=sys.stderr)
        return 2
    try:
        if args.spec:
            with open(args.spec, encoding="utf-8") as fh:
                raw = json.load(fh)
        else:
            raw = [{"id": args.id, "url": args.url, "viewport": args.viewport,
                    "selector": args.selector, "note": args.note}]
        shots = normalize_spec(raw)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    cfg = None
    if not args.no_upload and shots:
        try:
            cfg = load_upload_config()
        except CredentialsMissing as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
    results = run(shots, args.dir, cfg, args.timeout) if shots else []
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2)
    print(f"Result written to {args.out}", file=sys.stderr)
    if not shots:
        return 0
    return 0 if any(r["file"] and not r["error"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())

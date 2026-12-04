#!/usr/bin/env python3
"""Lighthouse lab data and CrUX field data through PageSpeed Insights v5,
with a local Lighthouse CLI fallback.

Ported from claude-seo's ``pagespeed_check.py`` and trimmed to what the site
audit reports: the four Lighthouse category scores, lab LCP / TBT / CLS /
FCP / Speed Index, URL- and origin-level field p75 for LCP / INP / CLS, the
largest opportunities and the failed SEO audits.

API key lookup order: ``--api-key``, ``PAGESPEED_API_KEY``, ``GOOGLE_API_KEY``,
then ``api_key`` in ``~/.config/claude-seo/google-api.json`` (shared with the
claude-seo plugin). Without a key PSI still answers but is quickly rate
limited (HTTP 429).

Local fallback (``--local fallback``, the default): when PSI fails, run
``npx lighthouse`` (pinned, Node.js 22.19+) against the Chromium that
``tech-seo setup`` installed for Playwright. Each run takes 20-60 s and
yields lab data only: CrUX field data exists only in PSI. ``--local always``
skips PSI; ``--local never`` disables the fallback.

Security exception: Chrome inside Lighthouse resolves DNS itself, so the
Playwright route guard from ``url_safety`` cannot reach it. The start URL is
validated and its redirects are followed through the SSRF-safe fetcher
first, and Lighthouse starts at that already-validated final URL; later
subresource requests are not filtered.

Usage:
    python3 scripts/pagespeed.py https://example.com/ --strategy mobile desktop --out psi.json
    python3 scripts/pagespeed.py https://example.com/ --local always

Exit codes: 0 = at least one run succeeded, 1 = every run failed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from fetch_page import fetch_page  # noqa: E402
from url_safety import URLSafetyError, safe_requests_get, validate_url_strict  # noqa: E402

LIGHTHOUSE_PIN = "lighthouse@13.5.0"

PSI_ENDPOINT = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
LAB_AUDITS = {
    "largest-contentful-paint": "LCP", "total-blocking-time": "TBT",
    "cumulative-layout-shift": "CLS", "first-contentful-paint": "FCP", "speed-index": "SI",
}
FIELD_METRICS = {
    "LARGEST_CONTENTFUL_PAINT_MS": "LCP", "INTERACTION_TO_NEXT_PAINT": "INP",
    "CUMULATIVE_LAYOUT_SHIFT_SCORE": "CLS", "EXPERIMENTAL_TIME_TO_FIRST_BYTE": "TTFB",
}
IMAGE_AUDITS = ("uses-responsive-images", "modern-image-formats", "uses-optimized-images",
                "offscreen-images", "image-size-responsive", "unsized-images")
_KEY_RE = re.compile(r"(?i)(key=)[^&\s]+")


def api_key(explicit: Optional[str] = None) -> Optional[str]:
    if explicit:
        return explicit
    for var in ("PAGESPEED_API_KEY", "GOOGLE_API_KEY"):
        if os.environ.get(var):
            return os.environ[var]
    try:
        cfg = Path.home() / ".config" / "claude-seo" / "google-api.json"
        value = json.loads(cfg.read_text(encoding="utf-8")).get("api_key")
        return value or None
    except (OSError, ValueError, RuntimeError):
        return None


def parse_psi(data: dict) -> dict:
    """Reduce a PSI v5 response to the audit's fields. Pure function."""
    lr = data.get("lighthouseResult", {})
    audits = lr.get("audits", {})
    out: dict = {
        "scores": {k: round((v.get("score") or 0) * 100) for k, v in lr.get("categories", {}).items()},
        "lab": {}, "field": {}, "opportunities": [], "failed_seo_audits": [], "image_audits": [],
        "lighthouse_version": lr.get("lighthouseVersion"),
    }
    for audit_id, label in LAB_AUDITS.items():
        a = audits.get(audit_id) or {}
        if a.get("numericValue") is not None:
            out["lab"][label] = {"value": round(a["numericValue"], 3), "display": a.get("displayValue"),
                                 "score": a.get("score")}
    for scope, key in (("url", "loadingExperience"), ("origin", "originLoadingExperience")):
        exp = data.get(key) or {}
        metrics = exp.get("metrics") or {}
        if not metrics:
            continue
        field = {"overall": exp.get("overall_category")}
        for name, label in FIELD_METRICS.items():
            m = metrics.get(name)
            if m and m.get("percentile") is not None:
                p75 = m["percentile"] / 100 if label == "CLS" else m["percentile"]
                field[label] = {"p75": p75, "rating": (m.get("category") or "").lower()}
        out["field"][scope] = field
    for audit_id, a in audits.items():
        details = a.get("details") or {}
        savings = details.get("overallSavingsMs") or (a.get("metricSavings") or {}).get("LCP")
        if details.get("type") == "opportunity" and savings and savings > 0:
            out["opportunities"].append({"id": audit_id, "title": a.get("title"),
                                         "savings_ms": round(savings)})
    out["opportunities"].sort(key=lambda x: -x["savings_ms"])
    out["opportunities"] = out["opportunities"][:8]
    for ref in (lr.get("categories", {}).get("seo", {}).get("auditRefs") or []):
        a = audits.get(ref.get("id")) or {}
        if a.get("score") is not None and a["score"] < 0.9:
            out["failed_seo_audits"].append({"id": ref["id"], "title": a.get("title")})
    for audit_id in IMAGE_AUDITS:
        a = audits.get(audit_id) or {}
        if a.get("score") is not None and a["score"] < 0.9:
            out["image_audits"].append({"id": audit_id, "title": a.get("title"),
                                        "display": a.get("displayValue")})
    return out


def _chromium_path() -> Optional[str]:
    """The Chromium binary Playwright installed (``PLAYWRIGHT_BROWSERS_PATH`` is
    set by ``tech-seo run``), or ``CHROME_PATH`` when the user provides one."""
    if os.environ.get("CHROME_PATH"):
        return os.environ["CHROME_PATH"]
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            path = p.chromium.executable_path
        return path if path and os.path.isfile(path) else None
    except Exception:  # noqa: BLE001 - reported by the caller as "no Chromium"
        return None


def run_local(url: str, strategy: str, timeout: int = 180) -> dict:
    """Run the Lighthouse CLI once and reduce its report like a PSI answer."""
    result = {"url": url, "strategy": strategy, "source": "lighthouse-cli", "error": None}
    fetched = fetch_page(url, timeout=30)  # validates the URL and every redirect hop
    if fetched.get("error"):
        result["error"] = f"pre-flight fetch failed: {fetched['error']}"[:200]
        return result
    target = fetched.get("url") or url
    try:
        validate_url_strict(target)
    except URLSafetyError as exc:
        result["error"] = f"url_safety: {exc}"
        return result
    npx = shutil.which("npx")
    if not npx:
        result["error"] = "local Lighthouse needs Node.js 22.19+ (npx not found on PATH)"
        return result
    chrome = _chromium_path()
    if not chrome:
        result["error"] = "local Lighthouse needs Chromium: run /tech-seo setup"
        return result
    with tempfile.TemporaryDirectory(prefix="tech-seo-lh-") as tmp:
        report = os.path.join(tmp, "report.json")
        cmd = [npx, "--yes", LIGHTHOUSE_PIN, target, "--output=json", f"--output-path={report}",
               "--quiet", "--only-categories=performance,accessibility,best-practices,seo",
               "--chrome-flags=--headless=new --no-first-run --no-default-browser-check"]
        if strategy == "desktop":
            cmd.append("--preset=desktop")
        env = dict(os.environ, CHROME_PATH=chrome)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout, env=env, check=False)
        except subprocess.TimeoutExpired:
            result["error"] = f"local Lighthouse timed out after {timeout}s"
            return result
        if not os.path.isfile(report):
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or [""]
            result["error"] = f"local Lighthouse exit {proc.returncode}: {tail[0][:200]}"
            return result
        with open(report, encoding="utf-8") as fh:
            lhr = json.load(fh)
    if lhr.get("runtimeError"):
        result["error"] = f"Lighthouse runtime error: {lhr['runtimeError'].get('code')}"
        return result
    result["tested_url"] = target
    result.update(parse_psi({"lighthouseResult": lhr}))
    return result


def run(url: str, strategy: str, key: Optional[str], timeout: int = 120,
        local: str = "fallback") -> dict:
    """PSI first; the local CLI when ``local`` is ``always``, or ``fallback`` and PSI failed."""
    if local == "always":
        return run_local(url, strategy)
    result = run_psi(url, strategy, key, timeout)
    if result["error"] and local == "fallback":
        fallback = run_local(url, strategy)
        fallback["psi_error"] = result["error"]
        return fallback
    return result


def run_psi(url: str, strategy: str, key: Optional[str], timeout: int = 120) -> dict:
    result = {"url": url, "strategy": strategy, "source": "psi", "error": None}
    try:
        validate_url_strict(url)
    except URLSafetyError as exc:
        result["error"] = f"url_safety: {exc}"
        return result
    params = [("url", url), ("strategy", strategy.upper())] + [
        ("category", c) for c in ("PERFORMANCE", "ACCESSIBILITY", "BEST_PRACTICES", "SEO")]
    headers = {"X-Goog-Api-Key": key} if key else {}
    try:
        resp = safe_requests_get(PSI_ENDPOINT, params=params, headers=headers, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - reported in-band, key never echoed
        result["error"] = _KEY_RE.sub(r"\1<redacted>", f"{type(exc).__name__}: {exc}")[:200]
        return result
    if resp.status_code != 200:
        hint = " (rate limited; configure PAGESPEED_API_KEY)" if resp.status_code == 429 else ""
        result["error"] = f"PSI HTTP {resp.status_code}{hint}"
        return result
    result.update(parse_psi(resp.json()))
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="PageSpeed Insights (Lighthouse + CrUX) summary (JSON)")
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--strategy", nargs="+", choices=("mobile", "desktop"), default=["mobile", "desktop"])
    ap.add_argument("--api-key", help="Google API key (prefer the PAGESPEED_API_KEY env var)")
    ap.add_argument("--local", choices=("fallback", "always", "never"), default="fallback",
                    help="Local Lighthouse CLI: when PSI fails (default), instead of PSI, or never")
    ap.add_argument("--out")
    args = ap.parse_args()
    key = api_key(args.api_key)
    runs = []
    for url in args.urls:
        for strategy in args.strategy:
            print(f"[lighthouse] {strategy} {url}", file=sys.stderr, flush=True)
            runs.append(run(url, strategy, key, local=args.local))
    result = {"api_key_used": bool(key), "runs": runs}
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        print(text)
    return 0 if any(not r["error"] for r in runs) else 1


if __name__ == "__main__":
    sys.exit(main())

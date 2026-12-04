#!/usr/bin/env python3
"""Rendered-page checks that raw HTML cannot answer.

For each URL the page is loaded three ways -- raw HTTP (no JavaScript), a
desktop Chromium render and a mobile Chromium render (touch, mobile UA,
390 px viewport) -- and compared:

``no_js``        editorial ``copy_words``, internal links and H1 in raw HTML
                 against the rendered DOM (``page_corpus.fill_record`` on both)
``parity``       desktop vs mobile: copy, links, schema types, title,
                 description, canonical, robots, hreflang, visible words
``layout``       horizontal overflow and the elements that cause it
``fonts``        share of visible text set below 12 px on mobile
``overlays``     fixed / sticky elements covering 30 %+ of the mobile viewport
                 after load (interstitials, cookie walls, app banners)
``hidden_text``  text blocks the browser does not display, split into
                 interactive UI (menus, tabs, sliders, modals) and the rest
``images``       srcset coverage and images decoded far larger than displayed
``serving``      raw fetch with a mobile vs desktop User-Agent: body size,
                 ``Vary: User-Agent``, redirects to a separate mobile host

Subresources go through ``make_safe_playwright_route_handler``.

Usage:
    python3 scripts/render_checks.py https://example.com/ https://example.com/catalog/ --out render.json

Exit codes: 0 = checks ran (per-URL errors in-band), 1 = Playwright missing,
2 = bad arguments.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from bs4 import BeautifulSoup  # noqa: E402
from fetch_page import DEFAULT_USER_AGENT, fetch_page  # noqa: E402
from page_corpus import empty_record, fill_record  # noqa: E402
from site_crawl import schema_facts  # noqa: E402
from url_safety import (  # noqa: E402
    URLSafetyError,
    make_safe_playwright_route_handler,
    playwright_http_credentials,
    validate_url_strict,
)

try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - surfaced by the CLI
    sync_playwright = None
    PlaywrightTimeout = Exception

MOBILE_UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
             "Chrome/150.0.7871.114 Mobile Safari/537.36 TechSEO/1.0")
DESKTOP = {"viewport": {"width": 1366, "height": 900}, "device_scale_factor": 1,
           "user_agent": DEFAULT_USER_AGENT}
MOBILE = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 3, "is_mobile": True,
          "has_touch": True, "user_agent": MOBILE_UA}

# Runs inside the page. Returns plain JSON; keep it self-contained.
_PROBE_JS = r"""
() => {
  const vw = window.innerWidth, vh = window.innerHeight;
  const INTERACTIVE = /(menu|nav|dropdown|modal|popup|tab|accordion|collapse|slider|swiper|carousel|tooltip|drawer|offcanvas|mega|submenu|cart|filter|more|expand|toggle|spoiler|collapsible)/i;
  const sel = (el) => el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') +
      (typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/).slice(0,2).join('.') : '');
  const doc = document.documentElement;
  const overflow = [];
  if (doc.scrollWidth > vw + 1) {
    for (const el of document.body.querySelectorAll('*')) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.right > vw + 1 && getComputedStyle(el).position !== 'fixed') {
        overflow.push({el: sel(el), right: Math.round(r.right)});
        if (overflow.length >= 8) break;
      }
    }
  }
  let small = 0, total = 0, minFont = 99;
  const hidden = {interactive: 0, other: 0, samples: []};
  let visibleWords = 0;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const seen = new Set();
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const text = node.textContent.replace(/\s+/g, ' ').trim();
    if (text.length < 2) continue;
    const el = node.parentElement;
    if (!el || ['SCRIPT','STYLE','NOSCRIPT','TEMPLATE'].includes(el.tagName)) continue;
    const visible = el.checkVisibility ? el.checkVisibility({opacityProperty: true, visibilityProperty: true}) : !!el.offsetParent;
    const cs = getComputedStyle(el);
    const offscreen = visible && (parseFloat(cs.textIndent) < -999 || parseFloat(cs.fontSize) === 0);
    if (visible && !offscreen) {
      const size = parseFloat(cs.fontSize);
      total += text.length;
      if (size < 12) small += text.length;
      if (size > 0) minFont = Math.min(minFont, size);
      visibleWords += text.split(' ').length;
    } else if (text.length >= 30) {
      let block = el;
      while (block.parentElement && block.parentElement !== document.body &&
             !(block.checkVisibility ? block.parentElement.checkVisibility({opacityProperty: true, visibilityProperty: true}) : block.parentElement.offsetParent)) {
        block = block.parentElement;
      }
      let ctx = '', p = el;
      for (let i = 0; p && i < 8; i++, p = p.parentElement) {
        ctx += ' ' + (typeof p.className === 'string' ? p.className : '') + ' ' + (p.id || '') + ' ' + p.tagName;
      }
      const kind = (INTERACTIVE.test(ctx) || /\b(NAV|HEADER|FOOTER|DIALOG)\b/.test(ctx)) ? 'interactive' : 'other';
      hidden[kind] += text.length;
      if (kind === 'other' && !seen.has(block) && hidden.samples.length < 10) {
        seen.add(block);
        hidden.samples.push({el: sel(block), reason: offscreen ? 'offscreen/zero-size' : 'not displayed', text: text.slice(0, 120)});
      }
    }
  }
  const overlays = [];
  for (const el of document.body.querySelectorAll('*')) {
    const cs = getComputedStyle(el);
    if (cs.position !== 'fixed' && cs.position !== 'sticky') continue;
    if (!(el.checkVisibility ? el.checkVisibility({opacityProperty: true, visibilityProperty: true}) : el.offsetParent)) continue;
    const r = el.getBoundingClientRect();
    const w = Math.max(0, Math.min(r.right, vw) - Math.max(r.left, 0));
    const h = Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0));
    const cover = (w * h) / (vw * vh);
    if (cover >= 0.3) overlays.push({el: sel(el), cover: Math.round(cover * 100), text: el.innerText.replace(/\s+/g,' ').slice(0, 120)});
    if (overlays.length >= 5) break;
  }
  const imgs = [...document.images];
  const oversized = imgs.filter(i => i.clientWidth > 20 && i.naturalWidth > i.clientWidth * window.devicePixelRatio * 1.5)
      .slice(0, 10).map(i => ({src: (i.currentSrc || i.src).slice(0, 200), natural: i.naturalWidth, shown: i.clientWidth}));
  const vp = document.querySelector('meta[name="viewport"]');
  return {
    viewport_meta: vp ? vp.content : null,
    scroll_width: doc.scrollWidth, viewport_width: vw,
    horizontal_overflow: doc.scrollWidth > vw + 1, overflow_elements: overflow,
    small_text_share: total ? Math.round(small / total * 1000) / 10 : 0,
    min_font_px: minFont === 99 ? null : minFont,
    hidden_text_chars: hidden, visible_words: visibleWords,
    overlays,
    images: {count: imgs.length, with_srcset: imgs.filter(i => i.srcset).length, oversized},
  };
}
"""


def _dom_facts(url: str, final_url: str, html: str) -> dict:
    rec = empty_record(url)
    rec["final_url"] = final_url
    fill_record(rec, html)
    soup = BeautifulSoup(html, "html.parser")
    hreflang = sorted(link.get("hreflang") for link in soup.find_all("link", hreflang=True))
    links = {a["href"] for a in soup.find_all("a", href=True)}
    return {"copy_words": rec["copy_words"], "h1": rec["h1"], "title": rec["title"],
            "meta_description": rec["meta_description"], "canonical": rec["canonical"],
            "meta_robots": rec["meta_robots"], "hreflang": hreflang, "links": len(links),
            "schema_types": schema_facts(soup)["types"], "html_bytes": len(html)}


def _render(browser, url: str, profile: dict, timeout_ms: int) -> dict:
    context = browser.new_context(**profile, **playwright_http_credentials(url))
    try:
        page = context.new_page()
        page.route("**/*", make_safe_playwright_route_handler())
        status = None
        try:
            resp = page.goto(url, wait_until="load", timeout=timeout_ms)
            status = resp.status if resp else None
        except PlaywrightTimeout:
            pass
        page.wait_for_timeout(3000)  # let delayed pop-ups and lazy content appear
        probe = page.evaluate(_PROBE_JS)
        html = page.content()
        return {"status": status, "final_url": page.url, "probe": probe,
                "dom": _dom_facts(url, page.url, html)}
    finally:
        context.close()


def _serving(url: str, timeout: int) -> dict:
    desk = fetch_page(url, timeout=timeout)
    mob = fetch_page(url, timeout=timeout, user_agent=MOBILE_UA)
    vary = {k.lower(): v for k, v in (desk.get("headers") or {}).items()}.get("vary", "")
    return {"desktop_final_url": desk.get("url"), "mobile_final_url": mob.get("url"),
            "desktop_bytes": len(desk.get("content") or ""), "mobile_bytes": len(mob.get("content") or ""),
            "vary_user_agent": "user-agent" in vary.lower(),
            "mobile_redirects_elsewhere": bool(mob.get("url") and desk.get("url")
                                               and mob["url"].split("/")[2] != desk["url"].split("/")[2]),
            "raw": desk}


def check_urls(urls: list[str], timeout: int = 30) -> dict:
    if sync_playwright is None:
        return {"error": "playwright is not installed; run /tech-seo setup", "pages": []}
    pages = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            for url in urls:
                entry: dict = {"url": url, "error": None}
                start = time.monotonic()
                try:
                    validate_url_strict(url)
                    serving = _serving(url, timeout)
                    raw = serving.pop("raw")
                    entry["serving"] = serving
                    entry["raw"] = _dom_facts(url, raw.get("url") or url, raw.get("content") or "") \
                        if raw.get("content") else None
                    entry["desktop"] = _render(browser, url, DESKTOP, timeout * 1000)
                    entry["mobile"] = _render(browser, url, MOBILE, timeout * 1000)
                except URLSafetyError as exc:
                    entry["error"] = f"url_safety: {exc}"
                except Exception as exc:  # noqa: BLE001 - one page must not stop the rest
                    entry["error"] = f"{type(exc).__name__}: {exc}"[:300]
                entry["seconds"] = round(time.monotonic() - start, 1)
                pages.append(entry)
                print(f"[render] {url} {entry['error'] or 'ok'}", file=sys.stderr, flush=True)
        finally:
            browser.close()
    return {"error": None, "pages": pages}


def main() -> int:
    ap = argparse.ArgumentParser(description="Rendered mobile/desktop/no-JS checks (JSON)")
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--timeout", type=int, default=30)
    ap.add_argument("--out")
    args = ap.parse_args()
    if sync_playwright is None:
        print("Error: playwright is not installed; run /tech-seo setup", file=sys.stderr)
        return 1
    result = check_urls(args.urls, args.timeout)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

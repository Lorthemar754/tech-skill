#!/usr/bin/env python3
"""Deterministic fact sheet for a single-page SEO review.

Fetches one URL (raw, or rendered when it is an SPA shell), then runs the
same extractors the list-driven scans use, so a page reviewed alone and the
same page inside ``content_audit.py`` never disagree about its word count,
page type or heading defects.

What it measures
================
``meta``       title / description lengths, canonical, robots (meta and
               ``X-Robots-Tag``), lang, hreflang, Open Graph, Twitter Card
``content``    editorial ``copy_words`` (nav, cards, footers and generated
               FAQ removed -- see ``page_corpus.py``) next to the raw
               ``word_count``, page type and its minimum, truncation,
               heading order, grammar, stale years, E-E-A-T markers,
               missing inventory terms
``links``      internal / external / nofollow counts, empty anchors
``images``     alt coverage, missing dimensions, lazy-loading method, legacy
               formats, and (optional) byte sizes via HEAD requests
``schema``     JSON-LD types, parse errors, deprecated types, ``@type``
               values that cannot be schema.org types
``perf_hints`` render-blocking scripts and stylesheets in ``<head>``, DOM size

Everything is reported, nothing is scored: scoring and prioritisation are
the agent's job, because they depend on intent the HTML cannot state.

Usage:
    python3 scripts/page_audit.py https://example.com/page/ --json
    python3 scripts/page_audit.py https://example.com/ --render never --out page.json
    python3 scripts/page_audit.py https://example.com/ --image-sizes 0

Exit codes: 0 = page fetched and analysed, 1 = fetch failed or HTTP >= 400.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
from urllib.parse import urlparse

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import content_audit  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402
from fetch_page import fetch_page  # noqa: E402
from page_corpus import empty_record, fill_record  # noqa: E402
from parse_html import parse_html  # noqa: E402
from url_safety import safe_requests_head  # noqa: E402

TITLE_RANGE = (30, 60)
DESC_RANGE = (120, 160)
IMAGE_WARN_BYTES = 200 * 1024
IMAGE_CRIT_BYTES = 500 * 1024
DOM_WARN_NODES = 1500

OG_REQUIRED = ("og:title", "og:description", "og:image", "og:url")
TWITTER_REQUIRED = ("twitter:card", "twitter:title", "twitter:description")

# Mirrors hooks/validate-schema.py and references/schema-types.md.
DEPRECATED_SCHEMA = {
    "HowTo": "rich results removed September 2023",
    "SpecialAnnouncement": "deprecated July 2025",
    "CourseInfo": "retired June 2025",
    "EstimatedSalary": "retired June 2025",
    "LearningVideo": "retired June 2025",
    "ClaimReview": "retired June 2025",
    "VehicleListing": "retired June 2025",
}
INFO_SCHEMA = {
    "FAQPage": "no Google rich result since May 2026; keep if present, do not add for SERP benefit",
}

# A schema.org type name is a PascalCase identifier, optionally written as a
# full https://schema.org/ IRI. A slug, a sentence or a template placeholder
# in @type means a CMS field was bound to the wrong property, and Google
# ignores the whole node.
_SCHEMA_TYPE_RE = re.compile(r"^(?:https?://schema\.org/)?[A-Z][A-Za-z0-9]*$")

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}

_LEGACY_IMG = re.compile(r"(?i)\.(jpe?g|png|gif|bmp)(?:$|[?#])")


def _finding(findings: list, severity: str, area: str, message: str) -> None:
    findings.append({"severity": severity, "area": area, "message": message})


def _schema_types(node, out: set) -> None:
    if isinstance(node, dict):
        t = node.get("@type")
        if isinstance(t, str):
            out.add(t)
        elif isinstance(t, list):
            out.update(x for x in t if isinstance(x, str))
        for v in node.values():
            _schema_types(v, out)
    elif isinstance(node, list):
        for v in node:
            _schema_types(v, out)


def _schema_report(soup) -> dict:
    types: set = set()
    errors: list[str] = []
    blocks = 0
    for i, script in enumerate(soup.find_all("script", type=re.compile(r"(?i)application/ld\+json")), 1):
        blocks += 1
        raw = (script.string or script.get_text() or "").strip()
        try:
            _schema_types(json.loads(raw), types)
        except (json.JSONDecodeError, RecursionError) as exc:
            errors.append(f"block {i}: {type(exc).__name__}: {exc}")
    microdata = sorted({(t.get("itemtype") or "").rsplit("/", 1)[-1]
                        for t in soup.find_all(attrs={"itemtype": True})} - {""})
    invalid = sorted(t for t in types if not _SCHEMA_TYPE_RE.match(t))
    types -= set(invalid)
    return {
        "json_ld_blocks": blocks,
        "types": sorted(types),
        "invalid_types": invalid,
        "microdata_types": microdata,
        "parse_errors": errors,
        "deprecated": {t: DEPRECATED_SCHEMA[t] for t in types if t in DEPRECATED_SCHEMA},
        "info": {t: INFO_SCHEMA[t] for t in types if t in INFO_SCHEMA},
    }


def _perf_hints(soup) -> dict:
    head = soup.find("head")
    blocking_js, blocking_css = [], []
    if head:
        for s in head.find_all("script", src=True):
            if not (s.has_attr("async") or s.has_attr("defer")
                    or (s.get("type") or "").lower() == "module"):
                blocking_js.append(s["src"])
        for link in head.find_all("link", rel=True, href=True):
            rel = " ".join(link["rel"]).lower() if isinstance(link["rel"], list) else link["rel"].lower()
            media = (link.get("media") or "all").lower()
            if "stylesheet" in rel and media in ("all", "screen", ""):
                blocking_css.append(link["href"])
    preloads = [link.get("href") for link in soup.find_all("link", rel=True)
                if "preload" in " ".join(link["rel"]).lower()]
    return {
        "render_blocking_scripts": blocking_js,
        "render_blocking_stylesheets": blocking_css,
        "preloads": preloads,
        "dom_nodes": len(soup.find_all(True)),
    }


def _image_sizes(images: list[dict], limit: int, timeout: int) -> dict:
    """HEAD the first ``limit`` distinct images for Content-Length.

    Sequential by design: ``url_safety`` pins DNS under a non-reentrant lock.
    """
    sizes: dict[str, int | None] = {}
    errors: dict[str, str] = {}
    for img in images:
        if len(sizes) + len(errors) >= limit:
            break
        src = img.get("src") or ""
        if not src.startswith(("http://", "https://")) or src in sizes or src in errors:
            continue
        try:
            resp = safe_requests_head(src, timeout=timeout, allow_redirects=True)
            length = resp.headers.get("Content-Length")
            sizes[src] = int(length) if length and length.isdigit() else None
        except Exception as exc:  # noqa: BLE001 - best-effort probe; URLSafetyError included
            errors[src] = f"{type(exc).__name__}: {exc}"[:200]
    return {"sizes": sizes, "errors": errors}


def _fetch(url: str, render: str, timeout: int) -> dict:
    """Return ``{url, status_code, html, headers, redirect_chain, mode, is_spa, error}``."""
    if render == "never":
        r = fetch_page(url, timeout=timeout)
        return {"url": r.get("url"), "status_code": r.get("status_code"),
                "html": r.get("content"), "headers": r.get("headers") or {},
                "redirect_chain": r.get("redirect_chain") or [],
                "mode": "raw", "is_spa": None, "error": r.get("error")}
    from render_page import render_page  # Playwright is optional until needed.
    if "://" not in url:
        url = f"https://{url}"
    r = render_page(url, mode=render, timeout_ms=timeout * 1000, extract_content=False)
    return {"url": r.get("url"), "status_code": r.get("status_code"),
            "html": r.get("content"), "headers": r.get("headers") or {},
            "redirect_chain": [x["url"] for x in r.get("redirect_chain") or []],
            "mode": r.get("mode_used"), "is_spa": r.get("is_spa"), "error": r.get("error")}


def audit_html(url: str, final_url: str, html: str, headers: dict | None = None,
               today: datetime.date | None = None) -> dict:
    """Analyse already-fetched HTML. Pure function; no network access."""
    today = today or datetime.date.today()
    headers = {k.lower(): v for k, v in (headers or {}).items()}
    findings: list[dict] = []
    soup = BeautifulSoup(html, "html.parser")
    parsed = parse_html(html, final_url)

    record = empty_record(url)
    record["final_url"] = final_url
    fill_record(record, html)

    # --- meta -------------------------------------------------------------
    title = record["title"] or ""
    desc = record["meta_description"] or ""
    robots = (record["meta_robots"] or "").lower()
    x_robots = (headers.get("x-robots-tag") or "").lower()
    meta = {
        "title": title, "title_len": len(title),
        "meta_description": desc, "desc_len": len(desc),
        "canonical": record["canonical"], "canonical_is_self": record["canonical_is_self"],
        "meta_robots": record["meta_robots"], "x_robots_tag": headers.get("x-robots-tag"),
        "lang": record["lang"], "hreflang": parsed["hreflang"],
        "open_graph": parsed["open_graph"], "twitter_card": parsed["twitter_card"],
        "og_missing": [k for k in OG_REQUIRED if not parsed["open_graph"].get(k)],
        "twitter_missing": [k for k in TWITTER_REQUIRED if not parsed["twitter_card"].get(k)],
    }
    if not title:
        _finding(findings, "critical", "meta", "missing <title>")
    elif not TITLE_RANGE[0] <= len(title) <= TITLE_RANGE[1]:
        _finding(findings, "medium", "meta",
                 f"title is {len(title)} chars (target {TITLE_RANGE[0]}-{TITLE_RANGE[1]})")
    if not desc:
        _finding(findings, "high", "meta", "missing meta description")
    elif not DESC_RANGE[0] <= len(desc) <= DESC_RANGE[1]:
        _finding(findings, "low", "meta",
                 f"meta description is {len(desc)} chars (target {DESC_RANGE[0]}-{DESC_RANGE[1]})")
    if "noindex" in robots or "noindex" in x_robots:
        _finding(findings, "critical", "indexability",
                 "page is noindex (meta robots or X-Robots-Tag); confirm it is intentional")
    if not record["canonical"]:
        _finding(findings, "high", "indexability", "no canonical tag")
    elif record["canonical_is_self"] is False:
        _finding(findings, "high", "indexability",
                 f"canonical points elsewhere: {record['canonical']}")
    if not record["lang"]:
        _finding(findings, "low", "meta", "<html> has no lang attribute")
    if meta["og_missing"]:
        _finding(findings, "low", "social", f"Open Graph missing: {', '.join(meta['og_missing'])}")
    if meta["twitter_missing"] and not parsed["open_graph"]:
        _finding(findings, "low", "social",
                 f"Twitter Card missing: {', '.join(meta['twitter_missing'])}")

    # --- content ----------------------------------------------------------
    page_type = record["page_type"] or "unknown"
    min_words = content_audit.MIN_WORDS.get(page_type, content_audit.MIN_WORDS["unknown"])
    copy = record["main_copy"] or ""
    heading_issues = content_audit._heading_issues(record)
    truncated = content_audit._truncation(copy, record["copy_structure"])
    content = {
        "page_type": page_type,
        "copy_words": record["copy_words"],
        "raw_word_count": parsed["word_count"],
        "faq_words": record["faq_words"],
        "review_words": record["review_words"],
        "min_words": min_words,
        "thin": record["copy_words"] < min_words,
        "templated_ratio": record["templated_ratio"],
        "item_count": record["item_count"],
        "declared_item_count": record["declared_item_count"],
        "pagination_pages": record["pagination_pages"],
        "h1": record["h1"],
        "headings": record["headings"],
        "heading_issues": heading_issues,
        "truncated": truncated,
        "grammar_flags": content_audit._grammar_flags(copy, record["headings"]),
        "stale_years": content_audit._stale_years(copy, today),
        "eeat": content_audit._eeat_signals(record),
        "missing_terms": content_audit._missing_terms(record),
        "main_copy": copy,
    }
    if record["copy_words"] == 0:
        _finding(findings, "high", "content",
                 "no editorial copy extracted; the page may be JS-rendered or listing-only "
                 "-- confirm before calling it thin")
    elif content["thin"]:
        _finding(findings, "high", "content",
                 f"thin: {record['copy_words']} editorial words, minimum {min_words} "
                 f"for page type '{page_type}' (raw count incl. chrome: {parsed['word_count']})")
    if truncated:
        _finding(findings, "high", "content", f"truncated copy: {'; '.join(truncated)}")
    if heading_issues:
        _finding(findings, "medium", "headings", "; ".join(heading_issues))
    if content["stale_years"]:
        _finding(findings, "medium", "content",
                 f"stale years in copy: {', '.join(content['stale_years'])}")
    if content["missing_terms"]:
        _finding(findings, "medium", "content",
                 f"inventory terms absent from copy: {', '.join(content['missing_terms'])}")
    if content["grammar_flags"]:
        _finding(findings, "low", "content", f"grammar: {'; '.join(content['grammar_flags'])}")
    if not content["eeat"] and page_type in {"article", "info", "service"}:
        _finding(findings, "low", "eeat", "no author or date signals in the copy")

    # --- links ------------------------------------------------------------
    internal = parsed["links"]["internal"]
    external = parsed["links"]["external"]
    links = {
        "internal": len(internal),
        "external": len(external),
        "nofollow": sum(1 for a in internal + external if "nofollow" in (a.get("rel") or [])),
        "empty_anchor": sum(1 for a in internal + external if not a.get("text")),
        "external_domains": sorted({urlparse(a["href"]).netloc for a in external})[:50],
    }
    if links["internal"] == 0:
        _finding(findings, "high", "links", "no internal links found")

    # --- images -----------------------------------------------------------
    imgs = parsed["images"]
    lazy: dict[str, int] = {}
    for im in imgs:
        lazy[im["lazy_method"]] = lazy.get(im["lazy_method"], 0) + 1
    missing_alt = [im["src"] for im in imgs if im.get("alt") is None]
    empty_alt = [im["src"] for im in imgs if im.get("alt") == ""]
    no_dims = [im["src"] for im in imgs if not (im.get("width") and im.get("height"))]
    legacy = [im["src"] for im in imgs if _LEGACY_IMG.search(im.get("src") or "")]
    images = {
        "count": len(imgs),
        "missing_alt": missing_alt,
        "empty_alt": empty_alt,
        "missing_dimensions": no_dims,
        "legacy_format": legacy,
        "lazy_methods": lazy,
        "items": imgs,
    }
    if missing_alt:
        _finding(findings, "medium", "images", f"{len(missing_alt)} image(s) have no alt attribute")
    if no_dims:
        _finding(findings, "medium", "images",
                 f"{len(no_dims)} image(s) lack width/height (CLS risk)")
    if legacy:
        _finding(findings, "low", "images",
                 f"{len(legacy)} image(s) served as JPEG/PNG/GIF; consider WebP/AVIF")

    # --- schema / perf ----------------------------------------------------
    schema = _schema_report(soup)
    for t, why in schema["deprecated"].items():
        _finding(findings, "high", "schema", f"deprecated schema type {t}: {why}")
    for t, why in schema["info"].items():
        _finding(findings, "info", "schema", f"{t}: {why}")
    for t in schema["invalid_types"]:
        _finding(findings, "high", "schema",
                 f"JSON-LD @type {t!r} is not a schema.org type (likely a template field "
                 f"bound to @type); the node is ignored")
    for err in schema["parse_errors"]:
        _finding(findings, "high", "schema", f"invalid JSON-LD {err}")
    if not schema["types"] and not schema["microdata_types"] and not schema["invalid_types"]:
        _finding(findings, "medium", "schema", "no structured data found")

    perf = _perf_hints(soup)
    if perf["render_blocking_scripts"]:
        _finding(findings, "medium", "performance",
                 f"{len(perf['render_blocking_scripts'])} render-blocking script(s) in <head> "
                 "(no async/defer) -- LCP/INP risk")
    if perf["dom_nodes"] > DOM_WARN_NODES:
        _finding(findings, "low", "performance",
                 f"DOM has {perf['dom_nodes']} elements (> {DOM_WARN_NODES}) -- INP risk")

    findings.sort(key=lambda f: SEVERITY_ORDER[f["severity"]])
    return {
        "url": url, "final_url": final_url,
        "meta": meta, "content": content, "links": links, "images": images,
        "schema": schema, "perf_hints": perf, "findings": findings,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Single-page SEO fact sheet (JSON)")
    ap.add_argument("url", help="Page URL")
    ap.add_argument("--render", choices=("auto", "always", "never"), default="auto",
                    help="auto: render only SPA shells (needs Chromium); never: raw HTTP")
    ap.add_argument("--timeout", type=int, default=30)
    ap.add_argument("--image-sizes", type=int, default=20,
                    help="HEAD up to N images for byte size (0 disables)")
    ap.add_argument("--save-html", help="Also write the analysed HTML here")
    ap.add_argument("--out", help="Write the JSON result here")
    ap.add_argument("--json", action="store_true", help="Print JSON to stdout")
    args = ap.parse_args()

    fetched = _fetch(args.url, args.render, args.timeout)
    if fetched["error"] or not fetched["html"]:
        print(f"Error: {fetched['error'] or 'empty response body'}", file=sys.stderr)
        return 1
    if (fetched["status_code"] or 0) >= 400:
        print(f"Error: HTTP {fetched['status_code']} for {fetched['url']}", file=sys.stderr)
        return 1

    result = audit_html(args.url, fetched["url"] or args.url, fetched["html"], fetched["headers"])
    result["fetch"] = {
        "status_code": fetched["status_code"],
        "redirect_chain": fetched["redirect_chain"],
        "mode": fetched["mode"],
        "is_spa": fetched["is_spa"],
    }

    if args.image_sizes > 0 and result["images"]["items"]:
        probe = _image_sizes(result["images"]["items"], args.image_sizes, args.timeout)
        result["images"]["sizes"] = probe["sizes"]
        result["images"]["size_errors"] = probe["errors"]
        crit = [u for u, n in probe["sizes"].items() if n and n > IMAGE_CRIT_BYTES]
        warn = [u for u, n in probe["sizes"].items() if n and IMAGE_WARN_BYTES < n <= IMAGE_CRIT_BYTES]
        if crit:
            _finding(result["findings"], "high", "images", f"{len(crit)} image(s) over 500 KB")
        if warn:
            _finding(result["findings"], "medium", "images", f"{len(warn)} image(s) over 200 KB")
        result["findings"].sort(key=lambda f: SEVERITY_ORDER[f["severity"]])

    if args.save_html:
        with open(args.save_html, "w", encoding="utf-8") as fh:
            fh.write(fetched["html"])
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
        print(f"Result written to {args.out}", file=sys.stderr)
    if args.json or not args.out:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

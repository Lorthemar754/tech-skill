#!/usr/bin/env python3
"""Technical Search Console facts for the site audit.

Three API blocks, each reported on its own so one failure does not hide the
others:

``sitemaps``          Sitemaps API: what is submitted, when Google last
                      downloaded it, errors and warnings, submitted URL counts
                      (``indexed`` is deprecated and always 0, so it is not
                      reported), plus what robots.txt declares but nobody
                      submitted.
``search_analytics``  Search Analytics by page for the last ``--days`` days:
                      clicks and impressions per language folder, junk URLs
                      that earn impressions (parameters, ``//``, index files,
                      http, the other www form, upper case), slash pairs for
                      the trailing-slash decision, crawled URLs with clicks
                      that now 404 or redirect, URLs with clicks missing from
                      the sitemap; search appearance and device totals.
``inspection``        URL Inspection for a small sample (``--inspect-max``,
                      default 20; Google allows 2000 per day per property):
                      verdict, coverage state, robots state, Google-selected
                      vs declared canonical, crawler (mobile / desktop), last
                      crawl, rich-result items and issues.

``not_available_via_api`` lists the Search Console reports the API does not
expose (page indexing totals, crawl stats, Core Web Vitals, manual actions,
security issues, links, removals, HTTPS); they stay manual checks.

Credentials and property selection are shared with ``gsc_pages.py``
(``GOOGLE_CLIENT_ID``, ``GOOGLE_CLIENT_SECRET``, ``GSC_REFRESH_TOKEN``;
values are never printed). Requests go only to the fixed Google endpoints;
audited URLs are passed as parameters and never fetched, so this script does
not use ``url_safety``.

Usage:
    python3 scripts/gsc_audit.py https://example.com/ --out gsc.json
    python3 scripts/gsc_audit.py https://example.com/ --crawl audit-raw.json --out gsc.json
    python3 scripts/gsc_audit.py https://example.com/ --inspect https://example.com/a --out gsc.json

Exit codes: 0 = JSON written (blocks may carry their own ``error``),
1 = API or property error, 2 = credentials missing or lacking the Search
Console scope.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from collections import defaultdict
from typing import Optional
from urllib.parse import parse_qsl, quote, urldefrag, urlsplit

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import requests  # noqa: E402
from gsc_pages import (  # noqa: E402
    API_ROOT,
    DATA_LAG_DAYS,
    CredentialsMissing,
    access_token,
    list_properties,
    load_credentials,
    pick_property,
    query,
)

INSPECT_ENDPOINT = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
STALE_SITEMAP_DAYS = 30
ROW_LIMIT = 25000

# Same semantics as site_audit._LANG_SEG: a first path segment that names a
# language version of the site.
LANG_SEG = {"ru", "uk", "ua", "en", "de", "pl", "fr", "es", "it", "kz", "kk", "be", "ro", "cs",
            "tr", "lt", "lv", "et", "pt", "nl", "hu", "bg", "sk", "sl", "hr", "sr", "zh", "ja"}

JUNK_PARAMS = {"page", "p", "pg", "sort", "order", "orderby", "order_by", "sort_by", "dir", "limit",
               "filter", "filters", "q", "s", "search", "query", "route", "path", "product_id",
               "gclid", "fbclid", "yclid", "ref", "view", "per_page", "price", "brand", "color"}

NOT_AVAILABLE_VIA_API = [
    "Page indexing report totals (Indexing > Pages): indexed / not indexed counts and reasons",
    "Crawl stats (Settings > Crawl stats): host status, response codes, crawl requests",
    "Core Web Vitals report (Experience > Core Web Vitals): grouped URL status",
    "Manual actions (Security & Manual Actions > Manual actions)",
    "Security issues (Security & Manual Actions > Security issues)",
    "Links report (Links): external and internal links",
    "Removals (Indexing > Removals)",
    "HTTPS report (Experience > HTTPS)",
]


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested)
# ---------------------------------------------------------------------------
def _norm(url: str) -> str:
    return urldefrag(url or "")[0].strip()


def _bare(host: str) -> str:
    host = (host or "").lower()
    return host[4:] if host.startswith("www.") else host


def junk_reasons(url: str, home_url: str) -> list[str]:
    """Why a URL with impressions looks like a duplicate or technical variant."""
    parts = urlsplit(url)
    home = urlsplit(home_url)
    reasons = []
    if parts.query:
        keys = {k.lower() for k, _ in parse_qsl(parts.query, keep_blank_values=True)}
        if keys & JUNK_PARAMS or any(k.startswith("utm_") for k in keys):
            reasons.append("query_parameter")
        else:
            reasons.append("query_parameter_other")
    if "//" in parts.path:
        reasons.append("double_slash")
    if any(seg.lower() in ("index.php", "index.html", "index.htm", "home.php", "home.html")
           for seg in parts.path.split("/")):
        reasons.append("index_file")
    if parts.scheme == "http" and home.scheme == "https":
        reasons.append("http")
    if (parts.hostname or "").lower() != (home.hostname or "").lower() and \
            _bare(parts.hostname) == _bare(home.hostname):
        reasons.append("other_www_form")
    if parts.path != parts.path.lower():
        reasons.append("uppercase")
    return reasons


def _lang_of(url: str) -> str:
    seg = urlsplit(url).path.strip("/").split("/")[0].lower()
    return seg if seg in LANG_SEG else "root"


def classify_gsc_pages(rows: list[dict], home_url: str, crawl_pages: Optional[list[dict]] = None,
                       sitemap_urls: Optional[list[str]] = None) -> dict:
    """Derive technical signals from Search Analytics page rows.

    ``rows`` are API rows (``keys[0]`` = page URL, ``clicks``, ``impressions``).
    """
    pages = {}
    for r in rows:
        url = r["keys"][0]
        pages[url] = {"clicks": int(r.get("clicks", 0)), "impressions": int(r.get("impressions", 0))}

    by_lang: dict = defaultdict(lambda: {"pages": 0, "clicks": 0, "impressions": 0})
    for url, m in pages.items():
        b = by_lang[_lang_of(url)]
        b["pages"] += 1
        b["clicks"] += m["clicks"]
        b["impressions"] += m["impressions"]

    junk = []
    reason_counts: dict = defaultdict(int)
    for url, m in pages.items():
        if not m["impressions"]:
            continue
        rs = junk_reasons(url, home_url)
        if rs:
            junk.append({"url": url, "reasons": rs, **m})
            for x in rs:
                reason_counts[x] += 1
    junk.sort(key=lambda x: -x["impressions"])

    pairs = []
    slash_clicks = {"with_slash": 0, "without_slash": 0}
    for url, m in pages.items():
        path = urlsplit(url).path
        if path in ("", "/"):
            continue
        if path.endswith("/"):
            slash_clicks["with_slash"] += m["clicks"]
        else:
            slash_clicks["without_slash"] += m["clicks"]
            other = url.split("?")[0] + "/" if "?" not in url else None
            if other and other in pages and m["impressions"] and pages[other]["impressions"]:
                pairs.append({"without_slash": url, "without_slash_metrics": m,
                              "with_slash": other, "with_slash_metrics": pages[other]})
    pairs.sort(key=lambda p: -(p["without_slash_metrics"]["impressions"]
                               + p["with_slash_metrics"]["impressions"]))
    holder = None
    if slash_clicks["with_slash"] or slash_clicks["without_slash"]:
        holder = "with_slash" if slash_clicks["with_slash"] >= slash_clicks["without_slash"] else "without_slash"

    lost = []
    for pg in crawl_pages or []:
        url = pg.get("url")
        if url not in pages or not pages[url]["clicks"]:
            continue
        status = pg.get("status") or 0
        final = pg.get("final_url") or url
        redirected = bool(pg.get("redirects")) or final != url
        if status >= 400 or redirected:
            lost.append({"url": url, "status": status, "final_url": final,
                         "redirected": redirected, **pages[url]})
    lost.sort(key=lambda x: -x["clicks"])

    not_in_sm = None
    if sitemap_urls is not None:
        sm = {_norm(u) for u in sitemap_urls}
        missing = [{"url": u, **m} for u, m in pages.items() if m["clicks"] and _norm(u) not in sm]
        missing.sort(key=lambda x: -x["clicks"])
        not_in_sm = {"count": len(missing), "top": missing[:20]}

    return {
        "pages_with_data": len(pages),
        "by_language": dict(sorted(by_lang.items())),
        "junk_with_impressions": {"count": len(junk), "by_reason": dict(reason_counts), "top": junk[:30]},
        "slash_pairs": {"pairs": pairs[:20], "pair_count": len(pairs),
                        "clicks_by_form": slash_clicks, "form_with_more_clicks": holder},
        "lost_traffic": lost[:30],
        "not_in_sitemap_with_clicks": not_in_sm,
    }


def pick_inspection_urls(home_url: str, pages: Optional[list[dict]], max_n: int = 20) -> list[str]:
    """Home, other-language alternates, suspicious pages, then one per page type."""
    pages = pages or []
    ok = [p for p in pages if p.get("status") == 200 and (p.get("final_url") or p.get("url")) == p.get("url")]
    by_url = {p.get("url"): p for p in pages}
    out: list[str] = []

    def add(u: Optional[str]) -> None:
        if u and u not in out:
            out.append(u)

    home = by_url.get(home_url) or next((p for p in ok if p.get("page_type") == "home"), None)
    add(home.get("url") if home else home_url)
    sources = ([home] if home else []) + [p for p in ok if p is not home and p.get("hreflang")][:2]
    for p in sources:
        for alt in p.get("hreflang") or []:
            href = alt.get("href")
            if href and _norm(href) != _norm(p.get("url")) and (alt.get("lang") or "").lower() != "x-default":
                add(href)
    for p in ok:
        robots = (p.get("meta_robots") or "").lower()
        elsewhere = p.get("canonical") and p.get("canonical_is_self") is False
        if "noindex" in robots or elsewhere:
            add(p["url"])
    by_type: dict = defaultdict(list)
    for p in ok:
        by_type[p.get("page_type") or "unknown"].append(p["url"])
    depth = 0
    while len(out) < max_n and any(len(v) > depth for v in by_type.values()):
        for t in sorted(by_type):
            if depth < len(by_type[t]):
                add(by_type[t][depth])
        depth += 1
    return out[:max_n]


def derive_sitemaps(entries: list[dict], declared: Optional[list[str]] = None,
                    today: Optional[dt.date] = None) -> dict:
    """Summarise Sitemaps API entries against what robots.txt declares."""
    today = today or dt.date.today()
    rows = []
    for e in entries:
        rows.append({
            "path": e.get("path"),
            "type": e.get("type"),
            "is_index": bool(e.get("isSitemapsIndex")),
            "is_pending": bool(e.get("isPending")),
            "last_submitted": e.get("lastSubmitted"),
            "last_downloaded": e.get("lastDownloaded"),
            "errors": int(e.get("errors") or 0),
            "warnings": int(e.get("warnings") or 0),
            "contents": [{"type": c.get("type"), "submitted": int(c.get("submitted") or 0)}
                         for c in e.get("contents") or []],
        })
    submitted = {_norm(r["path"]) for r in rows}
    declared_n = {_norm(u) for u in declared or []}
    stale = []
    never = []
    for r in rows:
        if not r["last_downloaded"]:
            never.append(r["path"])
            continue
        try:
            d = dt.date.fromisoformat(r["last_downloaded"][:10])
        except ValueError:
            continue
        if (today - d).days > STALE_SITEMAP_DAYS:
            stale.append({"path": r["path"], "last_downloaded": r["last_downloaded"]})
    return {
        "submitted": rows,
        "declared_in_robots_not_submitted": sorted(declared_n - submitted),
        "submitted_not_declared": sorted(submitted - declared_n) if declared is not None else [],
        "with_errors": [r["path"] for r in rows if r["errors"]],
        "with_warnings": [r["path"] for r in rows if r["warnings"]],
        "never_downloaded": never,
        "stale": stale,
    }


def _dedupe_issues(issues) -> list[dict]:
    """One row per (message, severity) with how many items repeat it."""
    counts: dict = {}
    for i in issues:
        key = (i.get("issueMessage"), i.get("severity"))
        counts[key] = counts.get(key, 0) + 1
    return [{"message": m, "severity": s, "count": n} for (m, s), n in counts.items()]


def summarize_inspection(url: str, data: dict) -> dict:
    """Keep the fields that matter from one URL Inspection response."""
    res = (data or {}).get("inspectionResult") or {}
    idx = res.get("indexStatusResult") or {}
    rich = res.get("richResultsResult") or {}
    refs = idx.get("referringUrls") or []
    return {
        "url": url,
        "verdict": idx.get("verdict"),
        "coverage_state": idx.get("coverageState"),
        "robots_txt_state": idx.get("robotsTxtState"),
        "indexing_state": idx.get("indexingState"),
        "page_fetch_state": idx.get("pageFetchState"),
        "google_canonical": idx.get("googleCanonical"),
        "user_canonical": idx.get("userCanonical"),
        "last_crawl_time": idx.get("lastCrawlTime"),
        "crawled_as": idx.get("crawledAs"),
        "sitemaps": idx.get("sitemap") or [],
        "referring_urls": {"count": len(refs), "first": refs[:3]},
        "rich_results": {
            "verdict": rich.get("verdict"),
            "detected": [{"type": d.get("richResultType"), "items": len(d.get("items") or []),
                          "issues": _dedupe_issues(i for it in d.get("items") or []
                                                   for i in it.get("issues") or [])}
                         for d in rich.get("detectedItems") or []],
        } if rich else None,
    }


def derive_inspection(results: list[dict]) -> dict:
    return {
        "not_indexed": [{"url": r["url"], "verdict": r["verdict"], "coverage_state": r["coverage_state"]}
                        for r in results if r["verdict"] != "PASS"],
        "canonical_mismatch": [{"url": r["url"], "google": r["google_canonical"], "declared": r["user_canonical"]}
                               for r in results if r["google_canonical"] and r["user_canonical"]
                               and _norm(r["google_canonical"]) != _norm(r["user_canonical"])],
        "crawled_as_desktop": [r["url"] for r in results if r["crawled_as"] == "DESKTOP"],
        "rich_result_issues": [{"url": r["url"], "type": d["type"], "issues": d["issues"]}
                               for r in results for d in ((r["rich_results"] or {}).get("detected") or [])
                               if d["issues"]],
        "fetch_problems": [{"url": r["url"], "state": r["page_fetch_state"]} for r in results
                           if r["page_fetch_state"] and r["page_fetch_state"] != "SUCCESSFUL"],
        "blocked_by_robots": [r["url"] for r in results if r["robots_txt_state"] == "DISALLOWED"],
    }


# ---------------------------------------------------------------------------
# API blocks
# ---------------------------------------------------------------------------
def _window(days: int) -> tuple[str, str]:
    end = dt.date.today() - dt.timedelta(days=DATA_LAG_DAYS)
    return (end - dt.timedelta(days=days - 1)).isoformat(), end.isoformat()


def _sitemaps_block(token: str, prop: str, declared: Optional[list[str]]) -> dict:
    try:
        resp = requests.get(f"{API_ROOT}/sites/{quote(prop, safe='')}/sitemaps", timeout=30,
                            headers={"Authorization": f"Bearer {token}"})
        if resp.status_code != 200:
            return {"error": f"sitemaps.list failed: HTTP {resp.status_code} {resp.text[:200]}"}
        out = derive_sitemaps(resp.json().get("sitemap") or [], declared)
        out["error"] = None
        return out
    except requests.RequestException as exc:
        return {"error": f"sitemaps.list failed: {type(exc).__name__}"}


def _analytics_block(token: str, prop: str, days: int, home_url: str, pages: Optional[list[dict]],
                     sitemap_urls: Optional[list[str]]) -> dict:
    start, end = _window(days)
    try:
        rows: list[dict] = []
        start_row = 0
        while True:
            chunk = query(token, prop, {"startDate": start, "endDate": end, "dimensions": ["page"],
                                        "rowLimit": ROW_LIMIT, "startRow": start_row})
            rows.extend(chunk)
            if len(chunk) < ROW_LIMIT:
                break
            start_row += ROW_LIMIT
        out = classify_gsc_pages(rows, home_url, pages, sitemap_urls)
        out["window"] = {"start": start, "end": end, "days": days}
        out["totals"] = {"clicks": sum(int(r.get("clicks", 0)) for r in rows),
                         "impressions": sum(int(r.get("impressions", 0)) for r in rows)}
        out["error"] = None
    except (RuntimeError, requests.RequestException) as exc:
        return {"error": str(exc)[:300], "window": {"start": start, "end": end, "days": days}}
    for dim, key in (("searchAppearance", "search_appearance"), ("device", "devices")):
        try:
            rs = query(token, prop, {"startDate": start, "endDate": end, "dimensions": [dim], "rowLimit": 100})
            out[key] = [{"key": r["keys"][0], "clicks": int(r.get("clicks", 0)),
                         "impressions": int(r.get("impressions", 0))} for r in rs]
        except (RuntimeError, requests.RequestException) as exc:
            out[key] = {"error": str(exc)[:200]}
    return out


def _inspection_block(token: str, prop: str, urls: list[str]) -> dict:
    results = []
    error = None
    for u in urls:
        try:
            resp = requests.post(INSPECT_ENDPOINT, timeout=60, headers={"Authorization": f"Bearer {token}"},
                                 json={"inspectionUrl": u, "siteUrl": prop, "languageCode": "ru"})
        except requests.RequestException as exc:
            error = f"urlInspection failed on {u}: {type(exc).__name__}"
            break
        if resp.status_code == 429 or "quota" in resp.text[:500].lower() and resp.status_code != 200:
            error = f"quota reached after {len(results)} URLs: HTTP {resp.status_code}"
            break
        if resp.status_code != 200:
            results.append({"url": u, "error": f"HTTP {resp.status_code} {resp.text[:200]}"})
            continue
        results.append(summarize_inspection(u, resp.json()))
        time.sleep(0.2)
    good = [r for r in results if "error" not in r]
    return {"requested": len(urls), "inspected": len(good), "error": error,
            "results": results, **derive_inspection(good)}


def collect(home_url: str, *, pages: Optional[list[dict]] = None, sitemap_urls: Optional[list[str]] = None,
            declared_sitemaps: Optional[list[str]] = None, inspect_urls: Optional[list[str]] = None,
            max_inspect: int = 20, days: int = 28, prop: Optional[str] = None) -> dict:
    """All three blocks; never raises for missing credentials (``skipped``)."""
    try:
        token = access_token(load_credentials())
        properties = list_properties(token)
    except CredentialsMissing as exc:
        return {"error": f"credentials missing: {exc}", "skipped": True}
    except (RuntimeError, requests.RequestException) as exc:
        return {"error": str(exc)[:300], "skipped": True}
    prop = prop or pick_property(properties, home_url)
    if not prop:
        return {"error": f"no Search Console property for {urlsplit(home_url).hostname}; "
                         f"available: {', '.join(properties) or 'none'}", "skipped": True}
    urls = inspect_urls or pick_inspection_urls(home_url, pages, max_inspect)
    return {
        "property": prop,
        "error": None,
        "sitemaps": _sitemaps_block(token, prop, declared_sitemaps),
        "search_analytics": _analytics_block(token, prop, days, home_url, pages, sitemap_urls),
        "inspection": _inspection_block(token, prop, urls[:max_inspect]) if max_inspect else
        {"requested": 0, "inspected": 0, "error": None, "results": []},
        "not_available_via_api": NOT_AVAILABLE_VIA_API,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Technical Search Console facts for the site audit (JSON)")
    ap.add_argument("home_url")
    ap.add_argument("--out", required=True)
    ap.add_argument("--property", help="sc-domain:example.com or https://example.com/ (auto by default)")
    ap.add_argument("--inspect-max", type=int, default=20, help="URL Inspection sample size (0 = skip)")
    ap.add_argument("--inspect", nargs="*", help="Inspect exactly these URLs")
    ap.add_argument("--days", type=int, default=28)
    ap.add_argument("--crawl", help="audit-raw.json from site_audit.py (pages, sitemap URLs, robots)")
    args = ap.parse_args()

    pages = sitemap_urls = declared = None
    if args.crawl:
        with open(args.crawl, encoding="utf-8") as fh:
            raw = json.load(fh)
        pages = (raw.get("crawl") or {}).get("pages")
        sitemap_urls = (raw.get("sitemaps") or {}).get("urls")
        declared = (raw.get("robots") or {}).get("sitemaps")
    data = collect(args.home_url, pages=pages, sitemap_urls=sitemap_urls, declared_sitemaps=declared,
                   inspect_urls=args.inspect, max_inspect=args.inspect_max, days=args.days,
                   prop=args.property)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    print(f"Result written to {args.out}", file=sys.stderr)
    if data.get("skipped"):
        print(f"Search Console skipped: {data['error']}", file=sys.stderr)
        return 2 if "credentials" in (data.get("error") or "") or "scope" in (data.get("error") or "") else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

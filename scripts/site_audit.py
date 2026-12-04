#!/usr/bin/env python3
"""Checklist-driven technical site audit: facts per checklist item.

Runs every probe the technical audit checklist needs and files the facts
under the checklist's item IDs (``1.1`` .. ``7.8``, see
``skills/tech-seo-audit/references/checklist.md``):

1. redirect trace of the start URL; robots.txt; sitemap discovery and a
   stratified sitemap sample (``site_probes``)
2. breadth-first crawl of the host plus the sitemap sample, a top-up to
   ``--min-per-type`` pages of each page type, and a size check of a sample
   of images (``site_crawl``)
3. URL-variant probes built from real inner URLs: www, HTTPS, index files,
   trailing slash, case, double slashes, random 404s; pagination and site
   search probes
4. TLS certificate, security headers, favicon, subdomains from Certificate
   Transparency, GTM container contents
5. W3C HTML and CSS validators (optional, ``--no-w3c``)
6. rendered mobile / desktop / no-JS checks (optional, ``--no-render``)
7. Lighthouse: PageSpeed Insights, or the local Lighthouse CLI when PSI
   fails (optional, ``--no-psi``; see ``--lighthouse-local``)
8. Safe Browsing and VirusTotal, only when their API keys are set

Each item gets ``signal`` -- ``pass``, ``fail``, ``warn``, ``info``,
``manual`` (cannot be automated) or ``not_checked`` (a step was skipped or
failed) -- and the ``evidence`` behind it. The signal is a mechanical first
read; the skill confirms or overrides it with judgement.

Usage:
    python3 scripts/site_audit.py https://example.com/ --out audit.json
    python3 scripts/site_audit.py https://example.com/ --max-pages 200 --no-psi --out audit.json

Exit codes: 0 = audit written, 1 = start URL unreachable or not HTML, 2 = bad arguments.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
from collections import Counter, defaultdict
from typing import Optional
from urllib.parse import parse_qsl, unquote, urlparse

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import site_crawl as sc  # noqa: E402
import site_probes as sp  # noqa: E402
from fetch_page import fetch_page  # noqa: E402
from page_corpus import _PAGINATION_PAT  # noqa: E402
from url_safety import safe_requests_get  # noqa: E402

SEARCH_KEYS = {"s", "q", "search", "query", "text", "keyword", "keywords", "search_query", "k", "term"}
SORT_KEYS = {"sort", "order", "orderby", "order_by", "sort_by", "sortby", "dir", "direction", "sorting"}
FILTER_KEYS = {"filter", "filters", "f", "price", "min_price", "max_price", "price_from", "price_to",
               "color", "colour", "brand", "size", "limit", "per_page", "perpage", "view", "set_filter",
               "arrfilter", "attr", "pa", "filter_brand", "availability"}
_SEARCH_PATH = re.compile(r"(?i)/(search|poisk|pošuk|poshuk|find)(/|$)")
_FILTER_PATH = re.compile(r"(?i)/(filter|f)/|/sort[-_]|;filter")
_FUNNEL = re.compile(r"(?i)/(cart|basket|korzina|korzyna|checkout|order|oformlenie|oformlennya|"
                     r"register|registration|signup|sign-up|login|auth|account|cabinet|kabinet|my-account)(/|$|\?)")
_LANG_SEG = {"ru", "uk", "ua", "en", "de", "pl", "fr", "es", "it", "kz", "kk", "be", "ro", "cs",
             "tr", "lt", "lv", "et", "pt", "nl", "hu", "bg", "sk", "sl", "hr", "sr", "zh", "ja"}
_HREFLANG_CODE = re.compile(r"^(x-default|[a-z]{2,3}(-([A-Za-z]{4}|[A-Za-z]{2}|\d{3}))?)$")
_GA4_ID = re.compile(r"\bG-[A-Z0-9]{6,12}\b")
# Country codes routinely written where a language code belongs. ``ua`` is
# not an ISO 639 language at all; Ukrainian is ``uk`` (shop-two.example: lang="ua").
_COUNTRY_NOT_LANGUAGE = {"ua": "uk", "kz": "kk", "cz": "cs", "dk": "da", "se": "sv", "jp": "ja",
                         "gr": "el", "ee": "et", "si": "sl", "rs": "sr", "cn": "zh", "kr": "ko",
                         "ge": "ka", "am": "hy", "il": "he", "by": "be", "gb": "en", "us": "en"}


_SERVICE_PATH = re.compile(r"(?i)/(cart|basket|korzina|korzyna|checkout|order|oformlenie|oformlennya|"
                           r"oformlennya-zamovlennya|register|registration|signup|login|auth|account|"
                           r"cabinet|kabinet|my-account|wishlist|compare|thank-you|thanks|dyakuyu|spasibo)(/|$)")


def service_page_kind(url: str) -> Optional[str]:
    """Why a URL is expected to be noindex: pagination, sort, filter, search,
    or a service page (cart, account...). None for pages that should rank."""
    if _PAGINATION_PAT.search(url):
        return "pagination"
    keys = {k.lower() for k, _ in parse_qsl(urlparse(url).query, keep_blank_values=True)}
    if keys & SEARCH_KEYS or _SEARCH_PATH.search(url):
        return "search"
    if keys & SORT_KEYS:
        return "sort"
    if keys & FILTER_KEYS or _FILTER_PATH.search(url):
        return "filter"
    if _SERVICE_PATH.search(urlparse(url).path + "/"):
        return "service"
    return None


def lang_problem(code: Optional[str]) -> Optional[str]:
    """Why an html lang / hreflang value is wrong, or None when it is valid."""
    if not code:
        return None
    if code.lower() == "x-default":
        return None
    if not _HREFLANG_CODE.match(code):
        return f"'{code}' is not a valid language code"
    primary = code.split("-", 1)[0].lower()
    if primary in _COUNTRY_NOT_LANGUAGE:
        return f"'{code}' starts with a country code; use '{_COUNTRY_NOT_LANGUAGE[primary]}'"
    return None


def _progress(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def item(signal: str, evidence: dict, notes: Optional[list[str]] = None) -> dict:
    return {"signal": signal, "evidence": evidence, "notes": notes or []}


def _sig(fail: bool = False, warn: bool = False) -> str:
    return "fail" if fail else "warn" if warn else "pass"


# ---------------------------------------------------------------------------
# Collection
# ---------------------------------------------------------------------------
def _ok_pages(pages: list[dict]) -> list[dict]:
    return [p for p in pages if p.get("parsed") and p.get("status") == 200 and not p.get("redirects")]


def _inner_samples(pages: list[dict], limit: int = 3) -> list[str]:
    """One inner URL per page type, shallowest first, topped up with URLs from
    other site sections when the site has fewer page types than ``limit``."""
    ordered = sorted((p for p in _ok_pages(pages)[1:] if "?" not in p["url"]),
                     key=lambda p: (p.get("depth") is None, p.get("depth") or 0))
    out, types, sections = [], set(), set()
    for p in ordered:
        if p["page_type"] not in types:
            types.add(p["page_type"])
            sections.add(urlparse(p["url"]).path.strip("/").split("/")[0])
            out.append(p["url"])
    for p in ordered:
        section = urlparse(p["url"]).path.strip("/").split("/")[0]
        if len(out) < limit and p["url"] not in out and section not in sections:
            sections.add(section)
            out.append(p["url"])
    return out[:limit]


def _pagination_probe(pages: list[dict], by_url: dict, timeout: int) -> Optional[dict]:
    for base in _ok_pages(pages):
        if base.get("pagination_pages", 1) < 2:
            continue
        for link in base.get("internal_links", []):
            m = _PAGINATION_PAT.search(link["href"])
            if not m or m.group(1) != "2":
                continue
            page2_url = link["href"]
            page2 = by_url.get(page2_url) or sc.fetch_facts((page2_url, timeout))
            page1_url = page2_url[:m.start(1)] + "1" + page2_url[m.end(1):]
            keep = ("url", "status", "title", "meta_description", "canonical", "canonical_is_self",
                    "copy_words", "copy_hash", "meta_robots", "h1")
            return {"base": {k: base.get(k) for k in keep},
                    "page2": {k: page2.get(k) for k in keep},
                    "page1_variant": sp.variant_probe(page1_url, base["url"], timeout)}
    return None


def _search_probe(home: dict, rules: sp.RobotsRules, timeout: int) -> Optional[dict]:
    form = home.get("search_form")
    if form and form.get("input") and form.get("method") == "get":
        sep = "&" if "?" in form["action"] else "?"
        url = f"{form['action']}{sep}{form['input']}=test"
    elif (home.get("schema") or {}).get("search_action"):
        target = home["schema"]["search_action"].get("target") or ""
        url = re.sub(r"\{[^}]+\}", "test", str(target)) if target else None
    else:
        url = None
    if not url:
        return {"url": None, "note": "no GET search form or SearchAction found on the homepage"}
    facts = sc.fetch_facts((url, timeout))
    return {"url": url, "status": facts.get("status"), "robots_allowed": rules.allowed(url),
            "meta_robots": facts.get("meta_robots"), "x_robots_tag": facts.get("x_robots_tag"),
            "canonical": facts.get("canonical"), "title": facts.get("title"),
            "items_found": facts.get("item_count"), "final_url": facts.get("final_url")}


def _gtm_containers(ids: list[str], timeout: int) -> dict:
    out = {}
    for gid in ids[:3]:
        try:
            resp = safe_requests_get(f"https://www.googletagmanager.com/gtm.js?id={gid}", timeout=timeout)
            out[gid] = sorted(set(_GA4_ID.findall(resp.text))) if resp.status_code == 200 else f"HTTP {resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            out[gid] = f"error: {type(exc).__name__}"
    return out


def parity_targets(pages: list[dict], home: dict, inner: list[str], limit: int = 8) -> tuple[list[dict], list[str]]:
    """Home, inner samples and the language alternates their hreflang declares.

    Alternates matter most: an alternate the crawler never reaches (because a
    browser is redirected away from it) is exactly what this probe is for.
    """
    by_url = {pg["url"]: pg for pg in pages}
    out: dict[str, Optional[str]] = {}
    langs: list[str] = []
    for u in [home["url"]] + inner[:2]:
        pg = by_url.get(u) or {}
        alts = [h for h in pg.get("hreflang") or [] if h.get("href") and h.get("lang")]
        own = next((h["lang"] for h in alts if sp.same_url(h["href"], u)), pg.get("lang"))
        out.setdefault(u, own)
        for h in alts:
            code = h["lang"].lower()
            if code != "x-default":
                out.setdefault(h["href"], code)
                if code.split("-")[0] not in langs:
                    langs.append(code.split("-")[0])
    if not langs and home.get("lang"):
        langs = [home["lang"].split("-")[0].lower()]
    return [{"url": u, "expected_lang": lang} for u, lang in list(out.items())[:limit]], langs


def language_sitemap_candidates(origin: str, pages: list[dict], sm: dict) -> dict:
    """``/<lang>/sitemap.xml`` for every language folder seen in the crawl or in
    hreflang, unless the sitemap already listed it."""
    seen = {f["url"] for f in sm.get("files") or []}
    segs: Counter = Counter()
    for pg in pages:
        for u in [pg["url"]] + [h.get("href") or "" for h in pg.get("hreflang") or []]:
            parts = urlparse(u).path.strip("/").split("/")
            if parts and parts[0].lower() in _LANG_SEG:
                segs[parts[0].lower()] += 1
    out = {}
    for seg, n in segs.items():
        u = f"{origin}/{seg}/sitemap.xml"
        if n >= 3 and u not in seen:
            out[u] = "language_folder"
    return out


def googlebot_only_alternates(pages: list[dict], parity: dict, limit: int = 15) -> list[str]:
    """hreflang alternates the crawler could not read (browsers are redirected
    away) but Googlebot gets, spread across page types. Only when the parity
    probe showed that Googlebot and browsers get different answers."""
    readable = {pg["url"] for pg in _ok_pages(pages)}
    by_type: dict[str, list[str]] = defaultdict(list)
    for pg in _ok_pages(pages):
        for h in pg.get("hreflang") or []:
            href = h.get("href")
            if href and href not in readable and (h.get("lang") or "").lower() != "x-default" and \
                    href not in by_type[pg["page_type"]]:
                by_type[pg["page_type"]].append(href)
    out: list[str] = []
    while len(out) < limit and any(by_type.values()):
        for typ in list(by_type):
            if by_type[typ] and len(out) < limit:
                u = by_type[typ].pop(0)
                if u not in out:
                    out.append(u)
    return out


def canonical_targets_to_check(pages: list[dict], crawl: dict) -> list[str]:
    """Canonical targets whose status the crawl does not already know."""
    known = {pg["url"] for pg in pages} | {pg.get("final_url") for pg in pages}
    for bucket in (crawl.get("internal_links") or {}).values():
        known |= {e["url"] for e in bucket}
    seen: list[str] = []
    for pg in _ok_pages(pages):
        c = pg.get("canonical")
        if c and pg.get("canonical_is_self") is False and c not in known and c not in seen:
            seen.append(c)
    return seen


def collect(url: str, args) -> dict:
    timeout = args.timeout
    start = url if "://" in url else f"https://{url}"
    _progress(f"[start] {start}")
    start_trace = sp.trace(start, timeout=timeout)
    if start_trace["final_status"] != 200:
        raise RuntimeError(f"start URL did not return 200: {start_trace.get('error') or start_trace['final_status']}")
    home_url = sc.normalize_url(start_trace["final_url"])
    p = urlparse(home_url)
    origin = f"{p.scheme}://{p.netloc}"
    host = p.hostname or ""

    _progress("[robots] robots.txt")
    rb = sp.robots(origin, timeout)
    rules = sp.RobotsRules(rb.get("text") or "")
    _progress("[sitemaps] discovery")
    sm = sp.sitemaps(origin, rb.get("sitemaps") or [], timeout=max(timeout, 30))
    sample = sp.stratified_sample(sm["urls"], args.sitemap_sample)

    crawl = sc.crawl(home_url, max_pages=args.max_pages, workers=args.workers, timeout=timeout,
                     extra_urls=sample, robots=None if args.ignore_robots else rules,
                     max_link_checks=args.max_link_checks,
                     max_external_checks=0 if args.no_external_checks else args.max_external_checks,
                     min_per_type=args.min_per_type, topup_pool=sm["urls"], max_topup=args.max_topup,
                     max_image_checks=args.max_image_checks, progress=True)
    pages = crawl["pages"]
    by_url = {pg["url"]: pg for pg in pages}
    home = pages[0]
    inner = _inner_samples(pages)

    _progress("[variants] redirect and 404 probes")
    variants = {k: [sp.variant_probe(u, exp, timeout) for u, exp in pairs]
                for k, pairs in sp.build_variants(home_url, inner).items()}
    _progress("[pagination / search]")
    pagination = _pagination_probe(pages, by_url, timeout)
    search = _search_probe(home, rules, timeout)

    parity = None
    if not args.no_parity:
        _progress("[parity] browser / Googlebot / Accept-Language / cookies")
        targets, langs = parity_targets(pages, home, inner)
        parity = sp.serving_parity(targets, langs, timeout)

    alt_views = []
    if parity and parity["findings"]["googlebot_differs"]:
        alts = googlebot_only_alternates(pages, parity)
        _progress(f"[parity] {len(alts)} language alternates fetched as Googlebot")
        for u in alts:
            r = fetch_page(u, timeout=timeout, user_agent=sp.GOOGLEBOT_SMARTPHONE_UA,
                           extra_headers={"Accept-Language": None})
            if r.get("status_code") == 200 and r.get("content") and not r.get("error"):
                f = sc.extract_facts(r["content"], u, sc.normalize_url(r["url"]))
                alt_views.append({"url": u, "status": 200, "view": "googlebot", "page_type": f["page_type"],
                                  "lang": f["lang"], "viewports": f["viewports"],
                                  "pasted_markup": f["pasted_markup"], "title": f["title"]})

    canon_targets = {}
    for u in canonical_targets_to_check(pages, crawl)[:20]:
        tr = sp.trace(u, timeout=timeout)
        canon_targets[u] = {"status": tr["final_status"], "final_url": tr["final_url"], "noindex": tr["noindex"],
                            "hops": [h["status"] for h in tr["hops"]], "error": tr["error"]}

    lang_sm = language_sitemap_candidates(origin, pages, sm)
    if lang_sm:
        _progress(f"[sitemaps] {len(lang_sm)} language-folder candidates")
        sm = sp.sitemaps(origin, rb.get("sitemaps") or [], timeout=max(timeout, 30), extra=lang_sm)

    gsc = None
    if not args.no_gsc:
        _progress("[gsc] Search Console: sitemaps, search analytics, URL inspection")
        try:
            import gsc_audit
            gsc = gsc_audit.collect(home_url, pages=pages, sitemap_urls=sm["urls"],
                                    declared_sitemaps=rb.get("sitemaps") or [],
                                    max_inspect=args.gsc_inspect, prop=args.gsc_property)
        except Exception as exc:  # noqa: BLE001 - GSC is optional; the checklist must still be written
            gsc = {"error": f"{type(exc).__name__}: {exc}"[:300]}

    gsc_sm = {s["path"]: "search_console" for s in ((gsc or {}).get("sitemaps") or {}).get("submitted") or []
              if s.get("path") and s["path"] not in {f["url"] for f in sm["files"]}}
    if gsc_sm:
        _progress(f"[sitemaps] {len(gsc_sm)} more submitted in Search Console")
        sm = sp.sitemaps(origin, rb.get("sitemaps") or [], timeout=max(timeout, 30),
                         extra={**{f["url"]: f.get("found_via") for f in sm["files"] if f.get("found_via")}, **gsc_sm})

    _progress("[security] TLS, headers, favicon")
    home_resp = fetch_page(home_url, timeout=timeout)
    tls = sp.tls(host) if home_url.startswith("https://") else {"error": "site is not served over HTTPS"}
    headers = sp.security_headers(home_resp.get("headers") or {})
    fav = sp.favicon(origin, home.get("favicons") or [], timeout)
    known_subs: dict[str, str] = {}
    for u in sm["foreign_host_urls"]:
        known_subs.setdefault(urlparse(u).hostname or "", "listed in the sitemap")
    for pg in pages:
        for lk in pg.get("external_links", []):
            known_subs.setdefault(urlparse(lk["href"]).hostname or "", "linked from the site")
    subs = None if args.no_subdomains else sp.subdomains(sc.strip_www(host), known_subs)

    gtm_ids = sorted({g for pg in pages for g in (pg.get("analytics") or {}).get("gtm", {})})
    gtm = _gtm_containers(gtm_ids, timeout) if gtm_ids else {}

    w3c = None
    if not args.no_w3c:
        _progress("[w3c] HTML and CSS validators")
        w3c = {"html": [], "css": sp.w3c_css(home_url)}
        for u in [home_url] + inner[:2]:
            w3c["html"].append(sp.w3c_html(u, home_resp.get("content") if u == home_url else None))

    render = None
    if not args.no_render:
        _progress("[render] mobile / desktop / no-JS")
        import render_checks
        render = render_checks.check_urls([home_url] + inner, timeout=max(timeout, 30))

    psi = None
    if not args.no_psi:
        import pagespeed
        key = pagespeed.api_key()
        psi = {"api_key_used": bool(key), "runs": []}
        for u in [home_url] + inner[:1]:
            for strategy in ("mobile", "desktop"):
                _progress(f"[lighthouse] {strategy} {u}")
                psi["runs"].append(pagespeed.run(u, strategy, key, local=args.lighthouse_local))

    reputation = {}
    sb_key = os.environ.get("SAFE_BROWSING_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if sb_key:
        reputation["safe_browsing"] = sp.safe_browsing([home_url] + [pg["url"] for pg in _ok_pages(pages)][:49], sb_key)
    if os.environ.get("VT_API_KEY"):
        reputation["virustotal"] = sp.virustotal(sc.strip_www(host), os.environ["VT_API_KEY"])

    resources = set()
    for pg in _ok_pages(pages)[:10]:
        resources.update(pg.get("scripts", []) + pg.get("stylesheets", []) + pg["images"]["srcs"][:10])
    blocked_resources = sorted(u for u in resources if sc.is_internal(u, host) and not rules.allowed(u))

    return {"start": start, "start_trace": start_trace, "home_url": home_url, "origin": origin,
            "host": host, "robots": rb, "sitemaps": sm, "sitemap_sample": sample, "crawl": crawl,
            "inner_samples": inner, "variants": variants, "pagination": pagination, "search": search,
            "parity": parity, "alternate_views": alt_views, "canonical_targets": canon_targets, "gsc": gsc,
            "tls": tls, "security_headers": headers, "favicon": fav, "subdomains": subs,
            "gtm_containers": gtm, "w3c": w3c, "render": render, "psi": psi, "reputation": reputation,
            "robots_blocked_resources": blocked_resources, "robots_rules_text": rb.get("text") or "",
            "options": {k: v for k, v in vars(args).items() if k not in ("url", "out", "raw_out")}}


# ---------------------------------------------------------------------------
# Items (pure over collected data)
# ---------------------------------------------------------------------------
def _variant_item(results: Optional[list], good: set, bad: set, notes: Optional[list] = None,
                  error_ok: bool = False) -> dict:
    if not results:
        return item("not_checked", {}, ["no probe URLs could be built (no inner pages crawled)"])
    rows = [{"probe": r["url"], "result": r["result"], "hops": r["hops"],
             "canonical": r.get("canonical"), "error": r.get("error")} for r in results]
    kinds = {r["result"] for r in results}
    if kinds == {"error"} and not error_ok:
        return item("not_checked", {"probes": rows}, notes)
    effective = {k for k in kinds if not (k == "error" and error_ok)}
    signal = _sig(fail=bool(effective & bad), warn=bool(effective - good - bad - {"error"}))
    return item(signal, {"probes": rows}, notes)


def _types(page: dict) -> set:
    return set((page.get("schema") or {}).get("types", []))


def _issues_for(pages: list[dict], types: set) -> list[str]:
    c = Counter(i for pg in pages for i in (pg.get("schema") or {}).get("issues", [])
                if i.split(":", 1)[0] in types)
    return [f"{msg} (x{n})" for msg, n in c.most_common(12)]


def _group(urls: list[str], keep: int = 6) -> dict:
    return {"count": len(urls), "urls": urls[:keep]}


def _share(n: int, d: int) -> str:
    return f"{n}/{d}" if d else "0/0"


def _schema_type_item(pages: list[dict], wanted: set, scope: str, label: str,
                      required_if_present: bool = True) -> dict:
    if not pages:
        return item("info", {"scope": scope, "pages_in_scope": 0}, [f"no {scope} pages crawled; not applicable"])
    have = [pg for pg in pages if _types(pg) & wanted]
    issues = _issues_for(pages, wanted)
    missing = [pg["url"] for pg in pages if not _types(pg) & wanted][:10]
    required_issues = [i for i in issues if "required" in i or "needs one of" in i or "BreadcrumbList:" in i]
    signal = _sig(fail=not have, warn=bool(missing) or (required_if_present and bool(required_issues)))
    return item(signal, {"scope": scope, "type": label, "with_type": _share(len(have), len(pages)),
                         "missing_on": missing, "property_issues": issues})


IMG_WARN_BYTES = 200 * 1024   # checklist 3.18: over 200 KB is a warning
IMG_FAIL_BYTES = 500 * 1024   # over 500 KB is critical
_LEGACY_TYPES = {"image/jpeg", "image/jpg", "image/png", "image/gif", "image/bmp"}
_LEGACY_EXT = re.compile(r"(?i)\.(jpe?g|png|gif|bmp)(?:$|[?#])")


def _kb(n: int) -> float:
    return round(n / 1024, 1)


def image_size_item(weights: Optional[dict]) -> dict:
    """3.18: file size of the sampled images against the 200 / 500 KB limits."""
    if weights is None:
        return item("not_checked", {}, ["image size check skipped (--max-image-checks 0)"])
    rows = weights.get("results") or []
    sized = [r for r in rows if r.get("bytes") is not None and (r.get("status") or 0) < 400]
    if not sized:
        return item("not_checked" if rows else "info",
                    {"images_found": weights.get("images_found", 0), "checked": len(rows),
                     "errors": [r for r in rows if r.get("error")][:5]},
                    ["no image answered with a size" if rows else "no images found on the crawled pages"])
    over_fail = [r for r in sized if r["bytes"] > IMG_FAIL_BYTES]
    over_warn = [r for r in sized if IMG_WARN_BYTES < r["bytes"] <= IMG_FAIL_BYTES]
    by_type: dict[str, dict] = {}
    for r in sized:
        row = by_type.setdefault(r.get("page_type") or "unknown",
                                 {"checked": 0, "over_200kb": 0, "over_500kb": 0, "max_kb": 0})
        row["checked"] += 1
        row["over_200kb"] += r["bytes"] > IMG_WARN_BYTES
        row["over_500kb"] += r["bytes"] > IMG_FAIL_BYTES
        row["max_kb"] = max(row["max_kb"], _kb(r["bytes"]))
    largest = [{"url": r["url"], "kb": _kb(r["bytes"]), "content_type": r.get("content_type"),
                "page": r.get("page"), "page_type": r.get("page_type")}
               for r in sorted(sized, key=lambda r: -r["bytes"]) if r["bytes"] > IMG_WARN_BYTES][:12]
    notes = ["thresholds from the checklist: over 200 KB is a warning, over 500 KB is critical"]
    if weights.get("checked", 0) < weights.get("images_found", 0):
        notes.append(f"{weights['checked']} of {weights['images_found']} distinct image URLs were checked, "
                     "spread across page types; raise --max-image-checks for more")
    return item(_sig(fail=bool(over_fail), warn=bool(over_warn)),
                {"images_found": weights.get("images_found", 0), "checked": len(rows), "measured": len(sized),
                 "over_200kb": len(over_warn) + len(over_fail), "over_500kb": len(over_fail),
                 "largest": largest, "by_page_type": by_type,
                 "without_size": len(rows) - len(sized),
                 "errors": [{"url": r["url"], "error": r["error"]} for r in rows if r.get("error")][:5]},
                notes)


def image_format_item(ok: list[dict], weights: Optional[dict]) -> dict:
    """3.19: share of JPEG/PNG/GIF against WebP/AVIF. The served Content-Type
    wins over the file extension: /photo.jpg may be negotiated to WebP."""
    rows = [r for r in ((weights or {}).get("results") or []) if r.get("content_type") and (r.get("status") or 0) < 400]
    if rows:
        types = Counter(r["content_type"] for r in rows)
        legacy = [r for r in rows if r["content_type"] in _LEGACY_TYPES]
        basis, total = "Content-Type of the size-checked images", len(rows)
        examples = [{"url": r["url"], "content_type": r["content_type"], "page": r.get("page")} for r in legacy[:8]]
    else:
        srcs = [u for pg in ok for u in pg["images"].get("srcs", [])]
        types = Counter((m.group(1).lower() if (m := re.search(r"(?i)\.(\w{3,4})(?:$|[?#])", u)) else "unknown")
                        for u in srcs)
        legacy = [u for u in srcs if _LEGACY_EXT.search(u)]
        basis, total = "file extension in the page HTML", len(srcs)
        examples = [{"url": u} for u in legacy[:8]]
    if not total:
        return item("info", {"images": 0}, ["no images found on the crawled pages"])
    share = len(legacy) / total
    return item(_sig(warn=share > 0.1),
                {"basis": basis, "images": total, "legacy_format": len(legacy),
                 "legacy_share_percent": round(100 * share, 1), "by_format": dict(types.most_common(8)),
                 "legacy_examples": examples},
                ["SVG logos and icons are fine as they are; the item is about raster photos"])


def pagination_item(pag: Optional[dict]) -> dict:
    """3.15: page 2 of one paginated listing against page 1 and a /page-1 variant."""
    if not pag:
        return item("info", {}, ["no paginated listing found in the crawl; not applicable or not reached"])
    b, p2, v1 = pag["base"], pag["page2"], pag["page1_variant"]
    same_title = bool(b.get("title")) and b.get("title") == p2.get("title")
    same_desc = bool(b.get("meta_description")) and b.get("meta_description") == p2.get("meta_description")
    text_repeated = bool(b.get("copy_hash")) and b.get("copy_hash") == p2.get("copy_hash") and (p2.get("copy_words") or 0) >= 30
    canon_to_first = p2.get("canonical_is_self") is False
    # The checklist asks for a self canonical on page 2+; none at all is a
    # miss too (autoparts.example/jet/page-2 passed without one).
    canon_missing = not p2.get("canonical")
    page1_dup = v1["result"] in ("duplicate", "canonicalized")
    return item(_sig(fail=same_title or same_desc or text_repeated or canon_to_first or canon_missing or page1_dup,
                     warn=v1["result"] not in ("permanent", "not_found")),
                {"base": b["url"], "page2": p2["url"], "same_title": same_title,
                 "same_description": same_desc, "page2_canonical": p2.get("canonical"),
                 "page2_canonical_is_self": p2.get("canonical_is_self"),
                 "page2_canonical_missing": canon_missing,
                 "description_text_repeated_on_page2": text_repeated,
                 "page2_copy_words": p2.get("copy_words"), "page1_variant": v1})

def build_items(d: dict) -> dict:
    crawl = d["crawl"]
    pages = crawl["pages"]
    ok = _ok_pages(pages)
    home = pages[0]
    items: dict[str, dict] = {}
    by_type: dict[str, list] = defaultdict(list)
    for pg in ok:
        by_type[pg["page_type"]].append(pg)
    variants = d.get("variants") or {}

    # --- 1. Analytics -------------------------------------------------------
    missing_ga = [pg["url"] for pg in ok if not sc.has_google_analytics(pg["analytics"])]
    ids: Counter = Counter()
    for pg in ok:
        a = pg["analytics"]
        for key in ("gtm", "gtag_js", "gtag_config", "ua_create", "yandex_metrica_init"):
            ids.update({f"{key}:{i}": 1 for i in a.get(key, {})})
    items["1.1"] = item(_sig(fail=bool(missing_ga)) if ok else "not_checked",
                        {"pages_checked": len(ok), "pages_without_ga_gtm": len(missing_ga),
                         "missing_sample": missing_ga[:10], "ids_by_page_count": dict(ids.most_common(10))},
                        ["GA4 fired from inside GTM, server-side tagging or a consent loader is invisible in HTML; "
                         "a GTM container counts as installed"])
    dups = {pg["url"]: pg["analytics_duplicates"] for pg in ok if pg["analytics_duplicates"]}
    direct = {i for pg in ok for i in pg["analytics"].get("gtag_config", {}) if i.startswith("G-")}
    in_gtm = {i for v in (d.get("gtm_containers") or {}).values() if isinstance(v, list) for i in v}
    overlap = sorted(direct & in_gtm)
    items["1.2"] = item(_sig(fail=bool(dups), warn=bool(overlap)) if ok else "not_checked",
                        {"pages_with_duplicates": len(dups), "examples": dict(list(dups.items())[:8]),
                         "ga4_ids_in_gtm_containers": d.get("gtm_containers"),
                         "ga4_ids_both_direct_and_in_gtm": overlap},
                        ["an ID both configured with gtag() on the page and present in the GTM container "
                         "may double-count; confirm in GTM whether that tag fires on the same pages"] if overlap else [])

    # --- 2. Redirects -------------------------------------------------------
    www = variants.get("www")
    www_notes = []
    if www and all(r["result"] == "error" and "DNS" in (r.get("error") or "") for r in www):
        www_notes.append("the other www variant has no DNS record, so no mirror exists")
    items["2.1"] = _variant_item(www, {"permanent"}, {"duplicate", "canonicalized"}, www_notes, error_ok=True)
    items["2.1"]["evidence"]["main_mirror"] = d["origin"]
    items["2.2"] = _variant_item(variants.get("index_files"), {"permanent", "not_found", "redirect_to_404"},
                                 {"duplicate", "canonicalized"})
    items["2.3"] = _variant_item(variants.get("https"), {"permanent"}, {"duplicate", "canonicalized"},
                                 ["an 'error' on http:// means port 80 does not answer; visitors typing http:// see an error"])
    items["2.4"] = _variant_item(variants.get("trailing_slash"), {"permanent", "not_found", "redirect_to_404"},
                                 {"duplicate"},
                                 ["before changing the slash policy, check in GSC which form holds traffic (manual)"])
    items["2.5"] = _variant_item(variants.get("random_404"), {"not_found", "redirect_to_404"},
                                 {"duplicate", "canonicalized"},
                                 ["200 on a random URL is a soft 404; a redirect to the homepage is treated as a soft 404 by Google"])
    items["2.6"] = _variant_item(variants.get("case"), {"permanent", "not_found", "redirect_to_404"}, {"duplicate"})
    items["2.7"] = _variant_item(variants.get("double_slash"), {"permanent", "not_found", "redirect_to_404"},
                                 {"duplicate"})

    # --- 3. Base checks -----------------------------------------------------
    sm = d["sitemaps"]
    sm_ok = [f for f in sm["files"] if f.get("status") == 200 and f.get("kind") in ("urlset", "sitemapindex")]
    sample_set = set(d.get("sitemap_sample") or [])
    sample_pages = [pg for pg in pages if pg["url"] in sample_set]
    sample_bad = [{"url": pg["url"], "status": pg.get("status"), "redirect": bool(pg.get("redirects")),
                   "noindex": "noindex" in f"{pg.get('meta_robots') or ''} {pg.get('x_robots_tag') or ''}".lower(),
                   "canonical_elsewhere": pg.get("canonical_is_self") is False}
                  for pg in sample_pages if pg.get("status") != 200 or pg.get("redirects")
                  or pg.get("canonical_is_self") is False
                  or "noindex" in f"{pg.get('meta_robots') or ''} {pg.get('x_robots_tag') or ''}".lower()]
    items["3.1"] = item(_sig(fail=not sm_ok, warn=bool(sample_bad or sm["http_urls"] or sm["foreign_host_count"]
                                                      or any(f.get("error") or f.get("status") != 200
                                                             for f in sm["files"]))),
                        {"files": [{k: f.get(k) for k in ("url", "status", "kind", "url_count", "children", "error")}
                                   for f in sm["files"]][:15],
                         "total_urls": sm["total_urls"], "sections": sm["sections"],
                         "sample_checked": len(sample_pages),
                         "sample_page_types": dict(Counter(pg.get("page_type") for pg in sample_pages if pg.get("parsed"))),
                         "sample_problems": sample_bad[:15], "http_urls": sm["http_urls"],
                         "foreign_host_urls": sm["foreign_host_count"]},
                        ["whether the sitemap is submitted in Google Search Console cannot be checked without GSC access (manual)"])
    rb = d["robots"]
    items["3.2"] = item("fail" if rb.get("status") != 200 or rb.get("blocks_all_googlebot") or rb.get("error")
                        else _sig(warn=bool(rb.get("issues"))),
                        {"url": rb["url"], "status": rb.get("status"), "content_type": rb.get("content_type"),
                         "issues": rb.get("issues", []), "info": rb.get("info", []), "groups": rb.get("groups"),
                         "error": rb.get("error"), "text_head": (rb.get("text") or "")[:1500]})
    variant_dups = [r["url"] for rows in variants.values() for r in rows if r["result"] == "duplicate"
                    and rows is not variants.get("random_404")]
    items["3.3"] = item(_sig(warn=bool(crawl["duplicate_copy"] or crawl["near_duplicate_copy"] or variant_dups)),
                        {"exact_copy_groups": [_group(g) for g in crawl["duplicate_copy"][:10]],
                         "near_duplicates": crawl["near_duplicate_copy"][:10],
                         "url_variants_answering_200": variant_dups[:10],
                         "indexable_pages_compared": crawl["indexable_pages"]},
                        ["for a deep duplicate analysis across a URL list, run /tech-seo cannibal"])

    url_issues: dict[str, list] = defaultdict(list)
    for pg in ok:
        u = pg["url"]
        path = urlparse(u).path
        if urlparse(u).query:
            url_issues["query_string"].append(u)
        if len(u) > 115:
            url_issues["longer_than_115"].append(u)
        if path != path.lower():
            url_issues["uppercase"].append(u)
        if "_" in path:
            url_issues["underscore"].append(u)
        if unquote(path) != path or re.search(r"[^\x00-\x7f]", path):
            url_issues["non_ascii"].append(u)
        if re.search(r"/\d{3,}(/|$)|[?&](id|pid|product_id|cat)=\d", u):
            url_issues["numeric_id"].append(u)
        if len([s for s in path.split("/") if s]) > 5:
            url_issues["deeper_than_5_segments"].append(u)
    bad_urls = {u for v in url_issues.values() for u in v}
    items["3.4"] = item(_sig(warn=len(bad_urls) > 0.1 * max(len(ok), 1)) if ok else "not_checked",
                        {"pages_checked": len(ok), "urls_with_issues": len(bad_urls),
                         "by_issue": {k: {"count": len(v), "examples": v[:5]} for k, v in url_issues.items()},
                         "url_examples": [pg["url"] for pg in ok[:8]]})
    no_title = [pg["url"] for pg in ok if not pg.get("title")]
    no_desc = [pg["url"] for pg in ok if not pg.get("meta_description")]
    no_h1 = [pg["url"] for pg in ok if not pg.get("h1")]
    multi_h1 = [pg["url"] for pg in ok if len(pg.get("h1") or []) > 1]
    items["3.5"] = item(_sig(fail=bool(no_title)), {"pages_checked": len(ok), "missing": len(no_title), "examples": no_title[:10]})
    items["3.6"] = item(_sig(fail=bool(no_desc)), {"pages_checked": len(ok), "missing": len(no_desc), "examples": no_desc[:10]})
    items["3.7"] = item(_sig(fail=bool(crawl["duplicate_titles"])),
                        {"groups": len(crawl["duplicate_titles"]),
                         "examples": [{"title": t, **_group(u)} for t, u in crawl["duplicate_titles"][:8]]},
                        ["only indexable pages with a self canonical are compared"])
    items["3.8"] = item(_sig(fail=bool(crawl["duplicate_descriptions"])),
                        {"groups": len(crawl["duplicate_descriptions"]),
                         "examples": [{"description": t, **_group(u)} for t, u in crawl["duplicate_descriptions"][:8]]})
    items["3.9"] = item(_sig(fail=bool(no_h1)), {"pages_checked": len(ok), "missing": len(no_h1), "examples": no_h1[:10],
                                                  "multiple_h1": len(multi_h1), "multiple_h1_examples": multi_h1[:5]})
    il = crawl["internal_links"]
    unchecked = crawl["internal_link_targets"] - crawl["internal_link_targets_checked"]
    items["3.10"] = item(_sig(fail=bool(il["broken"])),
                         {"targets": crawl["internal_link_targets"], "checked": crawl["internal_link_targets_checked"],
                          "broken": len(il["broken"]), "examples": il["broken"][:12], "errors": il["errors"][:5]},
                         [f"{unchecked} link targets were beyond the check budget"] if unchecked else [])
    items["3.11"] = item(_sig(warn=bool(il["redirected"])),
                         {"redirected_targets": len(il["redirected"]), "examples": il["redirected"][:12]})

    rules = sp.RobotsRules(d.get("robots_rules_text") or "")
    param_urls: dict[str, list] = defaultdict(list)
    all_targets = {lk["href"] for pg in pages for lk in pg.get("internal_links", [])}
    for u in all_targets:
        keys = {k.lower() for k, _ in parse_qsl(urlparse(u).query, keep_blank_values=True)}
        kind = ("search" if keys & SEARCH_KEYS or _SEARCH_PATH.search(u) else
                "sort" if keys & SORT_KEYS else
                "filter" if keys & FILTER_KEYS or _FILTER_PATH.search(u) else None)
        if kind:
            param_urls[kind].append(u)
    open_urls = []
    for kind, urls in param_urls.items():
        for u in urls:
            if not rules.allowed(u):
                continue
            pg = next((p for p in pages if p["url"] == u), None)
            indexable = pg is None or (not pg.get("redirects") and pg.get("status") == 200 and
                                       "noindex" not in f"{pg.get('meta_robots') or ''} {pg.get('x_robots_tag') or ''}".lower()
                                       and pg.get("canonical_is_self") is not False)
            if indexable:
                open_urls.append({"url": u, "kind": kind, "fetched": pg is not None})
    search = d.get("search") or {}
    search_open = bool(search.get("url") and search.get("robots_allowed") and search.get("status") == 200
                       and "noindex" not in f"{search.get('meta_robots') or ''} {search.get('x_robots_tag') or ''}".lower())
    items["3.12"] = item(_sig(fail=search_open or any(o["fetched"] for o in open_urls), warn=bool(open_urls)),
                         {"parameter_urls_found": {k: len(v) for k, v in param_urls.items()},
                          "crawlable_and_indexable": open_urls[:12], "search_probe": search,
                          "robots_blocked_urls_seen": crawl["robots_blocked_count"]},
                         ["'fetched: false' means the URL is allowed by robots.txt but its meta robots were not read"])

    no_canon = [pg["url"] for pg in ok if not pg.get("canonical")]
    elsewhere = [{"url": pg["url"], "canonical": pg["canonical"]} for pg in ok if pg.get("canonical_is_self") is False]
    multi = [pg["url"] for pg in ok if pg.get("canonical_count", 0) > 1]
    relative = [pg["url"] for pg in ok if pg.get("canonical_raw") and not pg["canonical_raw"].startswith("http")]
    items["3.13"] = item(_sig(fail=bool(no_canon or multi), warn=bool(elsewhere or relative)),
                         {"pages_checked": len(ok), "missing": len(no_canon), "missing_examples": no_canon[:8],
                          "pointing_elsewhere": len(elsewhere), "elsewhere_examples": elsewhere[:8],
                          "multiple_canonical_tags": multi[:5], "relative_canonical": relative[:5]})
    def robots_of(pg: dict) -> str:
        return f"{pg.get('meta_robots') or ''} {pg.get('x_robots_tag') or ''}".lower()

    noindex = [{"url": pg["url"], "type": pg.get("page_type"),
                "source": "meta" if "noindex" in (pg.get("meta_robots") or "").lower() else "X-Robots-Tag",
                "service_page": service_page_kind(pg["url"])}
               for pg in pages if pg.get("parsed") and "noindex" in robots_of(pg)]
    important_noindex = [n for n in noindex if not n["service_page"]]
    expected_noindex = Counter(n["service_page"] for n in noindex if n["service_page"])
    # nofollow, not noindex, is what stops Google following a listing's links to products.
    nofollow = [{"url": pg["url"], "type": pg.get("page_type")}
                for pg in ok if re.search(r"\bnofollow\b|\bnone\b", robots_of(pg))]
    items["3.14"] = item(_sig(fail=bool(important_noindex), warn=bool(nofollow)),
                         {"important_pages_noindex": important_noindex[:12],
                          "service_pages_noindex": {"count": sum(expected_noindex.values()),
                                                    "by_kind": dict(expected_noindex),
                                                    "examples": [n["url"] for n in noindex if n["service_page"]][:5]},
                          "pages_with_nofollow": nofollow[:10],
                          "homepage_noindex": home["url"] in {n["url"] for n in important_noindex}},
                         ["noindex on pagination, sorting, filters, search, cart and account pages is normal; "
                          "only noindex on home, category, product, service, article and info pages is a problem"])

    items["3.15"] = pagination_item(d.get("pagination"))
    subs = d.get("subdomains")
    if subs is None:
        items["3.16"] = item("not_checked", {}, ["subdomain discovery skipped (--no-subdomains)"])
    else:
        exposed = [s["host"] for s in subs["probed"] if s["test_like"] and s["indexable"]]
        facts = [{"host": s["host"], "found_via": s["source"], "indexable": s["indexable"],
                  "closed_by": s["closed_by"], "status": s["status"], "test_like": s["test_like"]}
                 for s in subs["probed"] if s["dns"]]
        items["3.16"] = item("not_checked" if subs["ct_error"] and not subs["names"] else
                             _sig(fail=bool(exposed)) if facts else "info",
                             {"subdomains": facts, "names_found": subs["total_names"],
                              "sources": subs["sources"], "wildcard_dns": subs.get("wildcard_dns"),
                              "test_like_indexable": exposed,
                              "crt_sh_error": subs["ct_error"]},
                             ["closed = robots.txt Disallow: /, noindex on its homepage, HTTP 401/403 or no DNS; "
                              "report each subdomain as a fact: open or closed and by what"]
                             + (["crt.sh did not answer; the list holds subdomains seen in links, the sitemap "
                                 "and guessed staging names only"] if subs["ct_error"] else []))

    img_rows = {}
    for t, pgs in by_type.items():
        n = sum(pg["images"]["count"] for pg in pgs)
        img_rows[t] = {"pages": len(pgs), "images": n,
                       "missing_alt": sum(pg["images"]["missing_alt"] for pg in pgs),
                       "empty_alt": sum(pg["images"]["empty_alt"] for pg in pgs),
                       "with_title": sum(pg["images"]["with_title"] for pg in pgs),
                       "alt_samples": [a for pg in pgs[:3] for a in pg["images"]["alt_samples"][:4]]}
    total_imgs = sum(r["images"] for r in img_rows.values())
    no_alt = sum(r["missing_alt"] + r["empty_alt"] for r in img_rows.values())
    items["3.17"] = item(_sig(warn=total_imgs > 0 and no_alt > 0.1 * total_imgs),
                         {"by_page_type": img_rows, "images_total": total_imgs, "without_alt_text": no_alt},
                         ["empty alt is correct for decorative images; judge templates from alt_samples. "
                          "The image title attribute has no ranking effect"])
    items["3.18"] = image_size_item(crawl.get("image_weights"))
    items["3.19"] = image_format_item(ok, crawl.get("image_weights"))
    items["3.20"] = item("manual", {"search_probe": search,
                                    "sort_or_filter_urls_seen": {k: len(v) for k, v in param_urls.items() if k != "search"}},
                         ["whether search, filters and sorting return correct results needs a human run-through"])
    chrome = {pg["url"]: pg["chrome_headings"] for pg in ok if pg.get("chrome_headings")}
    common = Counter(h for hs in chrome.values() for h in set(hs)).most_common(10)
    items["3.21"] = item(_sig(warn=bool(chrome)),
                         {"pages_with_chrome_headings": _share(len(chrome), len(ok)),
                          "most_repeated": [f"{h} (on {n} pages)" for h, n in common]})
    funnel = sorted({u for u in all_targets if _FUNNEL.search(u)})[:15]
    funnel_status = {r["url"]: r["status"] for r in il["broken"] + il["redirected"] if r["url"] in funnel}
    items["3.22"] = item("manual", {"funnel_urls_found": funnel, "funnel_urls_broken_or_redirected": funnel_status},
                         ["the purchase / registration flow needs a human run-through"])
    dev = [{"url": pg["url"], "markers": pg["dev_markers"]} for pg in ok if pg.get("dev_markers")]
    empty = [pg["url"] for pg in ok[1:] if pg.get("copy_words", 0) < 20 and pg.get("item_count", 0) == 0
             and pg.get("raw_words", 0) < 80]
    items["3.23"] = item(_sig(fail=bool(dev), warn=bool(empty)),
                         {"development_markers": dev[:10], "near_empty_pages": empty[:10]})
    r404 = (variants.get("random_404") or [None])[0]
    if not r404:
        items["3.24"] = item("not_checked", {})
    else:
        items["3.24"] = item(_sig(fail=r404["final_status"] not in (404, 410),
                                  warn=r404["final_status"] in (404, 410) and (r404.get("links") or 0) < 5),
                             {"probe": r404["url"], "status": r404["final_status"], "hops": r404["hops"],
                              "page_links": r404.get("links"), "page_title": r404.get("title")},
                             ["'page_links' counts <a> tags on the 404 page; a designed page keeps the site navigation"])
    fav = d.get("favicon") or {}
    fav_ok = [c for c in fav.get("checks", []) if c["status"] == 200 and c["bytes"] > 0
              and "html" not in (c.get("content_type") or "")]
    items["3.25"] = item(_sig(fail=not fav_ok, warn=bool(fav_ok) and not fav.get("declared")), fav)
    el = crawl["external_links"]
    domains = Counter(urlparse(lk["href"]).hostname for pg in ok for lk in pg.get("external_links", []))
    ext_total = sum(len(pg.get("external_links", [])) for pg in ok)
    ext_nofollow = sum(1 for pg in ok for lk in pg.get("external_links", []) if lk["nofollow"])
    spam = sorted({u for pg in ok for u in pg.get("spam_links", [])})
    items["3.26"] = item(_sig(fail=bool(spam), warn=bool(el["broken"])),
                         {"external_links": ext_total, "unique_targets": crawl["external_link_targets"],
                          "checked": crawl["external_link_targets_checked"], "nofollow_share": _share(ext_nofollow, ext_total),
                          "top_domains": dict(domains.most_common(15)), "broken": el["broken"][:10],
                          "spam_pattern_links": spam[:10],
                          "http_targets": sorted({lk["href"] for pg in ok for lk in pg.get("external_links", [])
                                                  if lk["href"].startswith("http://")})[:10]})

    no_lang = [pg["url"] for pg in ok if not pg.get("lang")]
    langs = Counter((pg.get("lang") or "").lower() for pg in ok if pg.get("lang"))
    bad_lang = sorted({f"{v}: {lang_problem(v)}" for v in langs if lang_problem(v)})
    # Language folders count only when they serve pages: /en/ links that
    # redirect to the homepage are not a second language version.
    lang_dirs = sorted({seg for pg in ok for seg in [urlparse(pg["url"]).path.strip("/").split("/")[0].lower()]
                        if seg in _LANG_SEG})
    hl_pages = [pg for pg in ok if pg.get("hreflang")]
    hl_issues: list[str] = []
    ok_by_url = {pg["url"]: pg for pg in ok}
    for pg in hl_pages:
        codes = [h["lang"] for h in pg["hreflang"]]
        bad = [c for c in codes if not c or lang_problem(c)]
        if bad:
            hl_issues.append(f"{pg['url']}: invalid codes {bad[:3]}")
        if not any(sp.same_url(h["href"], pg["url"]) for h in pg["hreflang"]):
            hl_issues.append(f"{pg['url']}: no self-referencing hreflang")
        if "x-default" not in codes:
            hl_issues.append(f"{pg['url']}: no x-default")
        for h in pg["hreflang"]:
            other = ok_by_url.get(sc.normalize_url(h["href"]))
            if other and other is not pg and not any(sp.same_url(x["href"], pg["url"]) for x in other.get("hreflang", [])):
                hl_issues.append(f"{h['href']}: no return link to {pg['url']}")
    hl_broken = [r["url"] for r in il["broken"] + il["redirected"]
                 if any(sp.same_url(r["url"], h["href"]) for pg in hl_pages for h in pg["hreflang"])]
    multilingual = len(lang_dirs) > 0 or len(langs) > 1
    items["3.27"] = item(_sig(fail=bool(no_lang) or bool(bad_lang) or (multilingual and not hl_pages)
                              or bool(hl_broken), warn=bool(hl_issues)),
                         {"pages_without_html_lang": len(no_lang), "examples": no_lang[:5],
                          "html_lang_values": dict(langs), "invalid_html_lang": bad_lang,
                          "language_folders_serving_pages": lang_dirs,
                          "pages_with_hreflang": _share(len(hl_pages), len(ok)),
                          "hreflang_issues": hl_issues[:12], "hreflang_targets_not_200": hl_broken[:8]},
                         [] if multilingual else ["no second language detected; hreflang is only needed on multilingual sites"])

    depths = Counter(pg["depth"] for pg in ok if pg.get("depth") is not None)
    deep = [{"url": pg["url"], "depth": pg["depth"], "type": pg["page_type"]} for pg in ok if (pg.get("depth") or 0) > 3]
    unreached = [pg["url"] for pg in sample_pages if pg.get("depth") is None]
    exhausted = crawl["uncrawled_discovered"] == 0
    items["3.28"] = item(_sig(warn=bool(deep) or (exhausted and bool(unreached))),
                         {"depth_distribution": dict(sorted(depths.items())), "deeper_than_3": deep[:12],
                          "sitemap_urls_not_reached_by_links": len(unreached), "unreached_examples": unreached[:8],
                          "crawl_exhausted": exhausted, "pages_crawled": len(pages)},
                         [] if exhausted else ["the crawl stopped at --max-pages; unreached sitemap URLs may just be beyond the budget"])
    inlinks = crawl["inlinks"]
    # Sitemap URLs fetched to top up a page type count too: they were picked
    # from the sitemap, not from links, so they test the same thing.
    sitemap_checked = list(dict.fromkeys(list(d.get("sitemap_sample") or []) +
                                         [pg["url"] for pg in pages if pg.get("from_sitemap_topup")]))
    orphans = [u for u in sitemap_checked if not inlinks.get(sc.normalize_url(u))]
    items["3.29"] = item(_sig(warn=bool(orphans)) if exhausted else ("warn" if orphans else "pass"),
                         {"sitemap_urls_checked": len(sitemap_checked), "no_inlinks_from_crawled_pages": len(orphans),
                          "examples": orphans[:10], "crawl_exhausted": exhausted},
                         [] if exhausted else ["crawl did not reach every page; an 'orphan' here is a candidate, "
                                               "confirm it against a full crawl (Screaming Frog) or GSC"])

    render = d.get("render")
    rpages = [r for r in (render or {}).get("pages", []) if not r.get("error") and r.get("desktop")]
    if not rpages:
        reason = "rendered checks skipped (--no-render)" if render is None else (render or {}).get("error") or "every render failed"
        for key in ("3.30", "3.31", "5.2", "5.3", "5.4", "5.5", "5.6", "5.7"):
            items[key] = item("not_checked", {}, [reason])
    else:
        js_rows, js_fail = [], False
        for r in rpages:
            raw, dom = r.get("raw") or {}, r["desktop"]["dom"]
            ratio = (raw.get("copy_words", 0) / dom["copy_words"]) if dom["copy_words"] else 1.0
            h1_lost = bool(dom["h1"]) and not raw.get("h1")
            links_ratio = (raw.get("links", 0) / dom["links"]) if dom["links"] else 1.0
            js_fail |= (ratio < 0.5 and dom["copy_words"] >= 50) or h1_lost or links_ratio < 0.5
            js_rows.append({"url": r["url"], "copy_words_raw": raw.get("copy_words"), "copy_words_rendered": dom["copy_words"],
                            "links_raw": raw.get("links"), "links_rendered": dom["links"], "h1_missing_without_js": h1_lost})
        items["3.30"] = item(_sig(fail=js_fail), {"pages": js_rows})
        hid = [{"url": r["url"], "hidden_other_chars": r["desktop"]["probe"]["hidden_text_chars"]["other"],
                "hidden_ui_chars": r["desktop"]["probe"]["hidden_text_chars"]["interactive"],
                "samples": r["desktop"]["probe"]["hidden_text_chars"]["samples"][:5]} for r in rpages]
        inline = [{"url": pg["url"], **h} for pg in ok for h in pg.get("hidden_inline", []) if h["zone"] == "content"][:8]
        items["3.31"] = item(_sig(warn=any(h["samples"] for h in hid) or bool(inline)),
                             {"rendered": hid, "inline_style_hidden_blocks": inline},
                             ["text in tabs, accordions and menus is normal UI; flag only text that no interaction reveals"])
        par_rows, par_fail, hide_rows, hide_warn = [], False, [], False
        over_rows, over_fail, ov_rows, ov_fail, ov_warn, font_rows, font_warn = [], False, [], False, False, [], False
        serve_rows = []
        for r in rpages:
            dd, md = r["desktop"]["dom"], r["mobile"]["dom"]
            dp, mp = r["desktop"]["probe"], r["mobile"]["probe"]
            copy_ratio = md["copy_words"] / dd["copy_words"] if dd["copy_words"] else 1.0
            diffs = [k for k in ("title", "meta_description", "canonical", "meta_robots", "hreflang") if dd[k] != md[k]]
            schema_lost = sorted(set(dd["schema_types"]) - set(md["schema_types"]))
            links_ratio = md["links"] / dd["links"] if dd["links"] else 1.0
            par_fail |= copy_ratio < 0.8 or bool(diffs) or bool(schema_lost)
            par_rows.append({"url": r["url"], "copy_words_desktop": dd["copy_words"], "copy_words_mobile": md["copy_words"],
                             "links_desktop": dd["links"], "links_mobile": md["links"], "links_ratio": round(links_ratio, 2),
                             "meta_differs": diffs, "schema_missing_on_mobile": schema_lost})
            vis = mp["visible_words"] / dp["visible_words"] if dp["visible_words"] else 1.0
            hide_warn |= vis < 0.7
            hide_rows.append({"url": r["url"], "visible_words_desktop": dp["visible_words"],
                              "visible_words_mobile": mp["visible_words"], "ratio": round(vis, 2),
                              "hidden_non_ui_chars_mobile": mp["hidden_text_chars"]["other"]})
            over_fail |= mp["horizontal_overflow"]
            over_rows.append({"url": r["url"], "scroll_width": mp["scroll_width"], "viewport": mp["viewport_width"],
                              "overflowing": mp["overflow_elements"][:5]})
            ov_fail |= any(o["cover"] >= 50 for o in mp["overlays"])
            ov_warn |= bool(mp["overlays"])
            ov_rows.append({"url": r["url"], "overlays": mp["overlays"]})
            font_warn |= mp["small_text_share"] > 15
            font_rows.append({"url": r["url"], "text_below_12px_percent": mp["small_text_share"], "min_font_px": mp["min_font_px"]})
            serve_rows.append({"url": r["url"], **r["serving"]})
        items["5.2"] = item(_sig(fail=par_fail), {"pages": par_rows})
        items["5.3"] = item(_sig(warn=hide_warn), {"pages": hide_rows},
                            ["content that loads only after a click cannot be seen by a crawler; the render does not click"])
        items["5.4"] = item(_sig(fail=over_fail), {"viewport": "390x844 (mobile)", "pages": over_rows})
        items["5.5"] = item(_sig(fail=ov_fail, warn=ov_warn), {"pages": ov_rows},
                            ["overlays are measured 3 s after load on mobile; a slim cookie bar is acceptable"])
        mdot = any(s["mobile_redirects_elsewhere"] for s in serve_rows)
        dyn = any(s["vary_user_agent"] or (s["desktop_bytes"] and abs(s["mobile_bytes"] - s["desktop_bytes"]) / s["desktop_bytes"] > 0.2)
                  for s in serve_rows)
        items["5.6"] = item("warn" if mdot or dyn else "pass",
                            {"model": "separate mobile URLs" if mdot else "dynamic serving" if dyn else "responsive (same HTML)",
                             "pages": serve_rows})
        items["5.7"] = item(_sig(warn=font_warn), {"pages": font_rows})

    # --- schema (3.32-3.42) -------------------------------------------------
    key_types = ("home", "category", "product", "article")
    parse_errs = [{"url": pg["url"], "errors": pg["schema"]["parse_errors"]} for pg in ok if pg["schema"]["parse_errors"]]
    coverage = {t: {"pages": len(pgs), "with_schema": sum(1 for pg in pgs if _types(pg)),
                    "types": dict(Counter(x for pg in pgs for x in _types(pg)).most_common(8))}
                for t, pgs in by_type.items()}
    bare = [t for t in key_types if t in coverage and coverage[t]["with_schema"] == 0]
    all_issues = Counter(i for pg in ok for i in pg["schema"]["issues"] if "required" in i or "needs one of" in i)
    items["3.32"] = item(_sig(fail=bool(parse_errs), warn=bool(bare) or bool(all_issues)),
                         {"coverage_by_page_type": coverage, "templates_without_schema": bare,
                          "json_parse_errors": parse_errs[:5],
                          "required_property_issues": [f"{m} (x{n})" for m, n in all_issues.most_common(10)]},
                         ["Google's Rich Results Test has no public API; required properties are checked against "
                          "Google's documentation. For one page in depth, run /tech-seo page <url>"])
    home_pages = by_type.get("home") or [home]
    items["3.33"] = _schema_type_item(home_pages, sc.ORG_TYPES, "home", "Organization")
    items["3.33"]["evidence"]["pages_with_org_anywhere"] = sum(1 for pg in ok if _types(pg) & sc.ORG_TYPES)
    items["3.34"] = _schema_type_item(home_pages, {"WebSite"}, "home", "WebSite")
    sa = (home.get("schema") or {}).get("search_action")
    sa_bad = bool(sa) and not re.search(r"\{[^}]+\}", str(sa.get("target") or ""))
    # SearchAction is not a checklist row of its own: reported inside WebSite, never a defect by absence.
    items["3.34"]["evidence"]["search_action"] = sa
    items["3.34"]["evidence"]["search_action_broken"] = sa_bad
    items["3.34"]["notes"].append("SearchAction is Info only: Google retired the sitelinks search box in "
                                  "November 2024; flag it only when its target lacks a {placeholder}")
    info_pages = by_type.get("info", []) + by_type.get("service", [])
    items["3.35"] = _schema_type_item(info_pages, sc.WEBPAGE_TYPES, "info/service", "WebPage or subtype",
                                      required_if_present=False)
    if items["3.35"]["signal"] == "fail":
        items["3.35"]["signal"] = "warn"
    items["3.36"] = _schema_type_item([pg for pg in ok if pg["page_type"] != "home"], {"BreadcrumbList"},
                                      "inner pages", "BreadcrumbList")
    cats = by_type.get("category", [])
    items["3.37"] = _schema_type_item(cats, {"CollectionPage", "ItemList"}, "category", "CollectionPage / ItemList")
    if cats:
        items["3.37"]["evidence"]["itemlist_vs_cards"] = [
            {"url": pg["url"], "itemlist_items": pg["schema"]["itemlist_items"], "cards_on_page": pg["item_count"]}
            for pg in cats[:8]]
    img_obj = [pg["url"] for pg in ok if "ImageObject" in _types(pg)]
    items["3.38"] = item(_sig(warn=not img_obj), {"pages_with_ImageObject": _share(len(img_obj), len(ok)),
                                                  "examples": img_obj[:5],
                                                  "property_issues": _issues_for(ok, {"ImageObject"})},
                         ["ImageObject is usually nested (Product.image, Article.image, Organization.logo)"])
    prods = by_type.get("product", [])
    items["3.39"] = _schema_type_item(prods, {"Product", "ProductGroup"}, "product", "Product")
    if prods:
        items["3.39"]["evidence"].update({
            "with_offers": _share(sum(1 for pg in prods if _types(pg) & {"Offer", "AggregateOffer"}), len(prods)),
            "with_aggregate_rating": _share(sum(1 for pg in prods if "AggregateRating" in _types(pg)), len(prods)),
            "with_review": _share(sum(1 for pg in prods if "Review" in _types(pg)), len(prods)),
            "property_issues": _issues_for(prods, {"Product", "Offer", "AggregateOffer", "AggregateRating", "Review", "ProductGroup"})})
    # FAQPage is not a checklist row of its own: reported inside 3.32 as Info.
    faq = [pg["url"] for pg in ok if "FAQPage" in _types(pg)]
    items["3.32"]["evidence"]["faq_page"] = {"pages_with_FAQPage": _share(len(faq), len(ok)), "examples": faq[:5],
                                             "property_issues": _issues_for(ok, {"FAQPage"})}
    items["3.32"]["notes"].append("FAQPage is Info only: Google retired FAQ rich results for all sites on "
                                  "2026-05-07; keep existing markup, do not add it for SERP benefit")
    arts = by_type.get("article", [])
    items["3.40"] = _schema_type_item(arts, sc.ARTICLE_TYPES, "article", "Article / BlogPosting")
    if arts:
        persons = sum(1 for pg in arts if pg["schema"]["article_person_authors"])
        items["3.41"] = item(_sig(warn=persons < len(arts)),
                             {"articles": len(arts), "with_Person_author": persons,
                              "property_issues": _issues_for(ok, {"Person"})})
    else:
        items["3.41"] = item("info", {"articles": 0}, ["no article pages crawled; not applicable"])
    nav = [pg["url"] for pg in ok if "SiteNavigationElement" in _types(pg)]
    items["3.42"] = item("info", {"pages_with_SiteNavigationElement": _share(len(nav), len(ok))},
                         ["SiteNavigationElement powers no Google feature; its absence is not a defect"])
    og_req = ("og:title", "og:description", "og:image", "og:url")
    og_missing = {k: sum(1 for pg in ok if not pg["open_graph"].get(k)) for k in og_req + ("og:type",)}
    home_og = [k for k in og_req if not home.get("open_graph", {}).get(k)]
    items["3.43"] = item(_sig(fail=bool(home_og), warn=any(og_missing[k] > 0.1 * len(ok) for k in og_req)),
                         {"pages_checked": len(ok), "missing_counts": og_missing, "homepage_missing": home_og,
                          "homepage_og": home.get("open_graph")})
    tw = sum(1 for pg in ok if pg["twitter"].get("twitter:card"))
    items["3.44"] = item(_sig(warn=tw == 0), {"pages_with_twitter_card": _share(tw, len(ok)),
                                              "homepage_twitter": home.get("twitter")},
                         ["X falls back to og:title / og:description / og:image; twitter:card still selects the card layout"])

    # --- 4. Crawling / validation -------------------------------------------
    declared = [f for f in sm["files"] if f.get("declared_in_robots")]
    items["4.1"] = item(_sig(fail=not rb.get("sitemaps"), warn=any(f.get("status") != 200 for f in declared)),
                        {"sitemap_lines": rb.get("sitemaps", []),
                         "declared_status": [{"url": f["url"], "status": f.get("status")} for f in declared]})
    w3c = d.get("w3c")
    if not w3c:
        items["4.2"] = item("not_checked", {}, ["W3C validation skipped (--no-w3c)"])
        items["4.3"] = item("not_checked", {}, ["W3C validation skipped (--no-w3c)"])
    else:
        html_ok = [h for h in w3c["html"] if not h.get("error")]
        items["4.2"] = item("not_checked" if not html_ok else _sig(fail=any(h["fatal"] for h in html_ok),
                                                                     warn=any(h["errors"] for h in html_ok)),
                            {"validator": "https://validator.w3.org/nu/", "pages": w3c["html"]},
                            ["most validator errors do not affect indexing; judge by the top messages"])
        css = w3c["css"]
        items["4.3"] = item("not_checked" if css.get("error") else _sig(warn=bool(css.get("errors"))),
                            {"validator": "https://jigsaw.w3.org/css-validator/", **css},
                            ["the CSS validator reports vendor prefixes and newer CSS features as errors"])

    # --- 5. Mobile (5.1, 5.8, 5.9; 5.2-5.7 above) ---------------------------
    no_vp = [pg["url"] for pg in ok if not pg.get("viewport")]
    psi_runs = [r for r in ((d.get("psi") or {}).get("runs") or []) if not r.get("error")]
    mob = [r for r in psi_runs if r["strategy"] == "mobile"]
    overflow = items.get("5.4", {}).get("signal") == "fail"
    vp_multi = [{"url": pg["url"], "values": pg["viewports"]["values"]} for pg in ok
                if (pg.get("viewports") or {}).get("count", 0) > 1]
    vp_zoom = [{"url": pg["url"], "values": pg["viewports"]["values"]} for pg in ok
               if (pg.get("viewports") or {}).get("zoom_blocked") or (pg.get("viewports") or {}).get("maximum_scale_below_2")]
    items["5.1"] = item(_sig(fail=home["url"] in no_vp or overflow,
                             warn=bool(no_vp or vp_multi or vp_zoom) or items.get("5.7", {}).get("signal") == "warn"),
                        {"pages_without_viewport_meta": len(no_vp), "examples": no_vp[:5],
                         "homepage_viewport": home.get("viewport"),
                         "homepage_viewports": (home.get("viewports") or {}).get("values"),
                         "pages_with_several_viewport_tags": len(vp_multi), "several_examples": vp_multi[:5],
                         "pages_blocking_zoom": len(vp_zoom), "zoom_examples": vp_zoom[:5],
                         "horizontal_overflow": items.get("5.4", {}).get("signal"),
                         "small_text": items.get("5.7", {}).get("signal"),
                         "lighthouse_mobile": [{"url": r["url"], "scores": r["scores"]} for r in mob]},
                        ["browsers apply the LAST viewport tag: a second tag overrides the first; "
                         "user-scalable=no / maximum-scale<2 blocks pinch-zoom (Lighthouse accessibility audit meta-viewport)",
                         "Google retired the Mobile-Friendly Test in December 2023; this item combines the viewport, "
                         "overflow, font-size and Lighthouse mobile checks instead"])
    srcset = sum(pg["images"]["with_srcset"] for pg in ok)
    legacy = sum(pg["images"]["legacy_format"] for pg in ok)
    oversized = [o for r in rpages for o in r["mobile"]["probe"]["images"]["oversized"]] if rpages else []
    psi_img = [a for r in mob for a in r.get("image_audits", [])]
    items["5.8"] = item(_sig(warn=bool(oversized or psi_img) or (total_imgs > 20 and srcset < 0.3 * total_imgs)),
                        {"images": total_imgs, "with_srcset": srcset, "legacy_format": legacy,
                         "oversized_on_mobile": oversized[:8], "lighthouse_image_audits": psi_img[:8]})
    blocked = d.get("robots_blocked_resources") or []
    items["5.9"] = item(_sig(fail=any(re.search(r"\.(css|js)(\?|$)", u) for u in blocked), warn=bool(blocked)),
                        {"resources_checked": "scripts, stylesheets and images of up to 10 pages (same host)",
                         "blocked_for_googlebot": blocked[:15]})

    # --- 6. Speed -----------------------------------------------------------
    psi = d.get("psi")
    if not psi_runs:
        why = "Lighthouse skipped (--no-psi)" if psi is None else "; ".join(
            f"{r.get('psi_error') + ' -> ' if r.get('psi_error') else ''}{r.get('error') or ''}"
            for r in (psi or {}).get("runs", []))[:400]
        items["6.1"] = item("not_checked", {"api_key_used": (psi or {}).get("api_key_used")}, [why])
    else:
        perf = [r["scores"].get("performance", 0) for r in mob] or [r["scores"].get("performance", 0) for r in psi_runs]
        field_slow = any((r.get("field", {}).get("origin") or {}).get("overall") == "SLOW" for r in psi_runs)
        local_only = all(r.get("source") == "lighthouse-cli" for r in psi_runs)
        items["6.1"] = item(_sig(fail=min(perf) < 50 or field_slow, warn=min(perf) < 90),
                            {"runs": [{k: r.get(k) for k in ("url", "strategy", "source", "scores", "lab", "field",
                                                             "opportunities", "failed_seo_audits", "psi_error")}
                                      for r in psi_runs]},
                            ["lab scores vary between runs; field data (CrUX) is what Google uses"]
                            + (["local Lighthouse CLI run from this machine: lab data only, no CrUX field data; "
                                "scores depend on this machine's CPU and network"] if local_only else []))

    # --- 7. Security --------------------------------------------------------
    t = d.get("tls") or {}
    items["7.1"] = item(_sig(fail=not t.get("valid") or (t.get("days_left") or 0) < 0,
                             warn=(t.get("days_left") or 99) < 30),
                        {**t, "http_to_https": items["2.3"]["signal"],
                         "hsts": d["security_headers"]["present"].get("strict-transport-security")})
    rep = d.get("reputation") or {}
    sb = rep.get("safe_browsing")
    spam_ev = {"spam_pattern_links": spam[:10]}
    if sb and not sb.get("error"):
        items["7.2"] = item(_sig(fail=bool(sb["matches"]), warn=bool(spam)), {"safe_browsing": sb, **spam_ev})
    else:
        items["7.2"] = item("manual" if not spam else "warn", {"safe_browsing": sb, **spam_ev},
                            ["check manually: https://transparencyreport.google.com/safe-browsing/search "
                             "(automated only when SAFE_BROWSING_API_KEY or GOOGLE_API_KEY is set)"])
    vt = rep.get("virustotal")
    if vt and not vt.get("error"):
        mal = (vt.get("stats") or {}).get("malicious", 0) + (vt.get("stats") or {}).get("suspicious", 0)
        items["7.3"] = item(_sig(fail=mal > 0), vt)
    else:
        items["7.3"] = item("manual", {"virustotal": vt},
                            ["check manually: the domain at https://www.virustotal.com "
                             "(automated only when VT_API_KEY is set)"])
    items["7.4"] = item("manual", {}, ["manual actions are visible only in Google Search Console "
                                       "(Security & Manual Actions > Manual actions); there is no API"])
    items["7.5"] = item("manual", {"safe_browsing": sb},
                        ["the Security issues report exists only in Google Search Console; Safe Browsing covers part of it"])
    mixed = {pg["url"]: pg["mixed_content"] for pg in ok if pg.get("mixed_content")}
    active = any(re.match(r"<(script|iframe|link stylesheet|object|embed|form)", m) for v in mixed.values() for m in v)
    items["7.6"] = item(_sig(fail=active, warn=bool(mixed)),
                        {"pages_with_mixed_content": _share(len(mixed), len(ok)), "examples": dict(list(mixed.items())[:6])})
    form_pages = [pg for pg in ok if pg.get("user_forms")]
    unprotected = [pg["url"] for pg in form_pages if not pg.get("captcha")]
    providers = Counter(c for pg in ok for c in pg.get("captcha", []))
    items["7.7"] = item("info" if not form_pages else _sig(warn=bool(unprotected)),
                        {"pages_with_user_forms": len(form_pages), "providers_seen": dict(providers),
                         "forms_without_captcha": unprotected[:10]},
                        ["forms may be protected server-side (honeypot, rate limiting); confirm manually before flagging"])
    sh = d["security_headers"]
    items["7.8"] = item(_sig(fail=len(sh["issues"]) >= 4, warn=bool(sh["issues"])), sh)

    return dict(sorted(items.items(), key=lambda kv: tuple(int(x) for x in kv[0].split("."))))


# ---------------------------------------------------------------------------
# Beyond the checklist (pure over collected data)
# ---------------------------------------------------------------------------
def index_signal_conflicts(pages: list[dict], link_buckets: dict, canonical_targets: dict,
                           sitemap_urls: list[str]) -> dict:
    """Pages that send Google contradictory indexing signals.

    ``noindex_with_canonical_elsewhere``  noindex plus a canonical to another URL
        (shop-one.example/uk/tv/?page=2: noindex, follow + canonical /uk/tv/); Google
        may carry the noindex over to the canonical target
    ``canonical_to_redirect`` / ``canonical_to_error`` / ``canonical_to_noindex``
        the canonical target is itself a redirect, a 4xx/5xx or noindex
    ``noindex_in_sitemap`` / ``canonicalized_in_sitemap``  the sitemap lists a
        URL the page itself excludes
    ``hreflang_to_non_canonical``  an hreflang alternate that redirects, errors,
        is noindex or canonicalizes elsewhere
    """
    by_url = {pg["url"]: pg for pg in pages}
    link_status = {}
    for name, bucket in (link_buckets or {}).items():
        for e in bucket:
            link_status[e["url"]] = e.get("status")

    def robots(pg: dict) -> str:
        return f"{pg.get('meta_robots') or ''} {pg.get('x_robots_tag') or ''}".lower()

    def target_state(u: str) -> Optional[str]:
        pg = by_url.get(u)
        if pg:
            if pg.get("redirects") or (pg.get("final_url") and pg["final_url"] != u):
                return "redirect"
            if (pg.get("status") or 0) >= 400:
                return "error"
            if "noindex" in robots(pg):
                return "noindex"
            if pg.get("canonical_is_self") is False:
                return "canonicalized"
            return "ok" if pg.get("status") == 200 else None
        if u in canonical_targets:
            ct = canonical_targets[u]
            if ct.get("hops") and len(ct["hops"]) > 1:
                return "redirect"
            if (ct.get("status") or 0) >= 400:
                return "error"
            return "noindex" if ct.get("noindex") else ("ok" if ct.get("status") == 200 else None)
        s = link_status.get(u)
        if s:
            return "redirect" if 300 <= s < 400 else ("error" if s >= 400 else "ok")
        return None

    sm = set(sitemap_urls or [])
    out = {k: [] for k in ("noindex_with_canonical_elsewhere", "canonical_to_redirect", "canonical_to_error",
                           "canonical_to_noindex", "noindex_in_sitemap", "canonicalized_in_sitemap",
                           "hreflang_to_non_canonical")}
    for pg in _ok_pages(pages):
        r = robots(pg)
        canon = pg.get("canonical")
        elsewhere = bool(canon) and pg.get("canonical_is_self") is False
        if "noindex" in r and elsewhere:
            out["noindex_with_canonical_elsewhere"].append({"url": pg["url"], "robots": r.strip(), "canonical": canon})
        if elsewhere:
            st = target_state(canon)
            if st in ("redirect", "error", "noindex"):
                out[f"canonical_to_{st}"].append({"url": pg["url"], "canonical": canon})
        if pg["url"] in sm and "noindex" in r:
            out["noindex_in_sitemap"].append(pg["url"])
        if pg["url"] in sm and elsewhere:
            out["canonicalized_in_sitemap"].append({"url": pg["url"], "canonical": canon})
        for h in pg.get("hreflang") or []:
            href = h.get("href")
            if not href or href == pg["url"]:
                continue
            st = target_state(href)
            if st in ("redirect", "error", "noindex", "canonicalized"):
                out["hreflang_to_non_canonical"].append({"page": pg["url"], "hreflang": h.get("lang"),
                                                         "href": href, "state": st})
    counts = {k: len(v) for k, v in out.items()}
    seen, dedup = set(), []
    for e in out["hreflang_to_non_canonical"]:
        if e["href"] not in seen:
            seen.add(e["href"])
            dedup.append(e)
    out["hreflang_to_non_canonical"] = dedup
    return {"counts": counts, **{k: v[:10] for k, v in out.items()}}


def pasted_markup_rows(ok: list[dict]) -> list[dict]:
    rows = []
    for pg in ok:
        pm = pg.get("pasted_markup") or {}
        debris = pm.get("mso_declarations", 0) + pm.get("o_p_tags", 0) + pm.get("mso_classes", 0) + pm.get("gdocs_guid", 0)
        if debris or pm.get("empty_headings"):
            rows.append({"url": pg["url"], "mso_declarations": pm.get("mso_declarations", 0),
                         "o_p_tags": pm.get("o_p_tags", 0), "mso_classes": pm.get("mso_classes", 0),
                         "gdocs_guid": pm.get("gdocs_guid", 0), "inline_fonts": pm.get("inline_fonts", {}),
                         "empty_headings": pm.get("empty_headings", [])[:3]})
    return sorted(rows, key=lambda r: -(r["mso_declarations"] + r["o_p_tags"] + 10 * len(r["empty_headings"])))


def build_extras(d: dict) -> dict:
    """Checks outside the team checklist; same item shape (signal / evidence / notes)."""
    crawl = d["crawl"]
    pages = crawl["pages"]
    ok = _ok_pages(pages)
    extras: dict[str, dict] = {}
    par = d.get("parity")
    if par is None:
        extras["serving_parity"] = item("not_checked", {}, ["skipped (--no-parity)"])
    else:
        f = par["findings"]
        extras["serving_parity"] = item(
            _sig(fail=bool(f["googlebot_differs"] or f["browser_redirected"]),
                 warn=bool(f["cookie_dependent"] or f["lang_mismatch"] or f["ignores_accept_language"])),
            {"profiles": par["profiles"], "urls_checked": [r["url"] for r in par["rows"]], **f},
            ["Google: do not redirect automatically by language and do not vary the answer by User-Agent; "
             "Googlebot keeps no cookies and usually sends no Accept-Language"])
    conf = index_signal_conflicts(pages, crawl.get("internal_links") or {}, d.get("canonical_targets") or {},
                                  d["sitemaps"]["urls"])
    # A redirect seen by the crawler may not exist for Googlebot (shop-one.example RU
    # pages: 302 for browsers, 200 for Googlebot): label it from the parity probe.
    gb = {r["url"]: (r["profiles"].get("googlebot") or {}) for r in (par or {}).get("rows", [])}
    for e in conf["hreflang_to_non_canonical"]:
        g = gb.get(e["href"])
        if g:
            e["googlebot"] = {"status": g.get("status"), "final_url": g.get("final_url")}
            e["browser_only"] = e["state"] == "redirect" and g.get("status") == 200 and \
                sp.same_url(g.get("final_url"), e["href"])
    c = conf["counts"]
    extras["index_signal_conflicts"] = item(
        _sig(fail=bool(c["canonical_to_error"] or c["canonical_to_noindex"]),
             warn=any(v for k, v in c.items() if k not in ("canonical_to_error", "canonical_to_noindex"))), conf)
    alt = d.get("alternate_views") or []
    rows = pasted_markup_rows(ok) + [dict(r, view="googlebot") for r in pasted_markup_rows(alt)]
    rows.sort(key=lambda r: -(r["mso_declarations"] + r["o_p_tags"] + 10 * len(r["empty_headings"])))
    extras["pasted_markup"] = item(_sig(warn=bool(rows)),
                                   {"pages_checked": len(ok), "googlebot_only_pages_checked": len(alt),
                                    "pages_affected": len(rows), "pages": rows[:10]},
                                   ["mso-* / <o:p> / Mso* classes = pasted from MS Word; docs-internal-guid = "
                                    "Google Docs; an empty heading still counts in the outline"])
    return extras


def search_console_section(gsc: Optional[dict]) -> dict:
    """Search Console data as collected (``gsc_audit.collect``), or why it is missing."""
    if gsc is None:
        return {"skipped": True, "error": "skipped (--no-gsc)"}
    return gsc


def summary(d: dict, items: dict) -> dict:
    crawl = d["crawl"]
    return {
        "site": d["origin"], "home_url": d["home_url"], "date": datetime.date.today().isoformat(),
        "pages_crawled": len(crawl["pages"]), "ok_pages": len(_ok_pages(crawl["pages"])),
        "crawl_exhausted": crawl["uncrawled_discovered"] == 0,
        "sitemap_urls": d["sitemaps"]["total_urls"], "sitemap_sample": len(d.get("sitemap_sample") or []),
        "page_types": dict(Counter(p.get("page_type") for p in _ok_pages(crawl["pages"]))),
        "inner_samples": d["inner_samples"],
        "type_topup": crawl.get("type_topup"),
        "signals": dict(Counter(i["signal"] for i in items.values())),
        "steps_skipped": [k for k, v in (("render", d.get("render")), ("psi", d.get("psi")), ("w3c", d.get("w3c")),
                                         ("subdomains", d.get("subdomains"))) if v is None],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Checklist-driven technical site audit (JSON)")
    ap.add_argument("url", help="Site homepage")
    ap.add_argument("--max-pages", type=int, default=100)
    ap.add_argument("--sitemap-sample", type=int, default=50, help="Sitemap URLs fetched beyond the crawl")
    ap.add_argument("--workers", type=int, default=4, help="Parallel fetch processes")
    ap.add_argument("--timeout", type=int, default=20)
    ap.add_argument("--max-link-checks", type=int, default=300)
    ap.add_argument("--max-external-checks", type=int, default=50)
    ap.add_argument("--no-external-checks", action="store_true")
    ap.add_argument("--min-per-type", type=int, default=10,
                    help="Top each page type (category, product, article, info, service) up to N pages; 0 = off")
    ap.add_argument("--max-topup", type=int, default=80, help="Pages fetched at most for the per-type top-up")
    ap.add_argument("--max-image-checks", type=int, default=200,
                    help="Distinct image URLs size-checked for 3.18 / 3.19; 0 = off")
    ap.add_argument("--ignore-robots", action="store_true", help="Crawl URLs robots.txt disallows")
    ap.add_argument("--no-render", action="store_true", help="Skip Chromium checks")
    ap.add_argument("--no-psi", action="store_true", help="Skip Lighthouse entirely (PSI and local)")
    ap.add_argument("--lighthouse-local", choices=("fallback", "always", "never"), default="fallback",
                    help="Local Lighthouse CLI when PSI fails (default), instead of PSI, or never")
    ap.add_argument("--no-w3c", action="store_true", help="Skip W3C HTML/CSS validators")
    ap.add_argument("--no-subdomains", action="store_true", help="Skip crt.sh subdomain discovery")
    ap.add_argument("--no-parity", action="store_true",
                    help="Skip the browser / Googlebot / Accept-Language / cookie comparison")
    ap.add_argument("--no-gsc", action="store_true", help="Skip Search Console even when credentials are set")
    ap.add_argument("--gsc-property", help="Search Console property (default: picked from the account)")
    ap.add_argument("--gsc-inspect", type=int, default=20, help="URLs sent to URL Inspection (quota 2000/day)")
    ap.add_argument("--out", required=True, help="Write the checklist JSON here")
    ap.add_argument("--raw-out", help="Also write all collected data here")
    args = ap.parse_args()
    try:
        data = collect(args.url, args)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    items = build_items(data)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump({"summary": summary(data, items), "items": items, "extras": build_extras(data),
                   "search_console": search_console_section(data.get("gsc"))},
                  fh, ensure_ascii=False, indent=2)
    print(f"Result written to {args.out}", file=sys.stderr)
    if args.raw_out:
        with open(args.raw_out, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Host-level probes for the site audit.

Each probe answers one checklist question with raw facts:

``trace``            manual redirect walk (status of every hop), used for the
                     www / HTTPS / index file / trailing slash / case /
                     double-slash / random-404 variants
``robots``           robots.txt fetch, syntax issues, Google-style rule
                     matching (``*`` and ``$`` wildcards, longest match wins)
``sitemaps``         discovery (robots.txt, common paths), sitemap index
                     recursion, gzip, URL counts, stratified URL sample
``tls``              certificate validity, issuer, days to expiry
``security_headers`` HSTS, CSP, X-Content-Type-Options, frame protection,
                     Referrer-Policy, Permissions-Policy, version leaks
``subdomains``       names from Certificate Transparency (crt.sh), each
                     probed for status, noindex and robots.txt
``w3c_html``         W3C Nu HTML Checker (validator.w3.org fetches the page itself)
``w3c_css``          W3C CSS Validator (jigsaw.w3.org fetches the page itself)
``safe_browsing``    Google Safe Browsing v4 lookup (needs an API key)
``virustotal``       VirusTotal domain report (needs an API key)

Every request to a user-supplied host goes through ``url_safety``; the
third-party services above are fixed public endpoints.

Usage:
    python3 scripts/site_probes.py trace https://example.com/index.php
    python3 scripts/site_probes.py robots https://example.com/
    python3 scripts/site_probes.py sitemaps https://example.com/
    python3 scripts/site_probes.py tls example.com

Exit codes: 0 = probe ran (its findings are in the JSON), 2 = bad arguments.
"""
from __future__ import annotations

import argparse
import datetime
import gzip
import json
import os
import random
import re
import socket
import ssl
import string
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import Optional
from urllib.parse import quote, urljoin, urlparse

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import certifi  # noqa: E402  (installed with requests)
from fetch_page import DEFAULT_USER_AGENT, fetch_page  # noqa: E402
from url_safety import (  # noqa: E402
    URLSafetyError,
    safe_requests_get,
    safe_requests_session,
    validate_url_strict,
)

MAX_SITEMAP_BYTES = 50 * 1024 * 1024
MAX_SITEMAP_FILES = 30
MAX_SITEMAP_URLS = 50000
ROBOTS_GOOGLE_LIMIT = 500 * 1024
_TEST_SUBDOMAIN = re.compile(r"(?i)(^|[.-])(dev|test|testing|stage|staging|stg|beta|demo|preprod|"
                             r"pre-prod|uat|qa|sandbox|old|new|tmp|temp|local)\d*([.-]|$)")


def _lower_headers(headers: dict) -> dict:
    return {k.lower(): v for k, v in (headers or {}).items()}


def same_url(a: Optional[str], b: Optional[str]) -> bool:
    if not a or not b:
        return False
    pa, pb = urlparse(a), urlparse(b)
    return (pa.scheme.lower(), (pa.hostname or "").lower(), pa.path or "/", pa.query) == \
        (pb.scheme.lower(), (pb.hostname or "").lower(), pb.path or "/", pb.query)


def random_token(n: int = 10) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


# ---------------------------------------------------------------------------
# Redirect tracing
# ---------------------------------------------------------------------------
_CANONICAL_RE = re.compile(r"<link[^>]+rel=['\"]?canonical['\"]?[^>]*>", re.I)
_HREF_RE = re.compile(r"href=['\"]([^'\"]+)['\"]", re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_HTML_LANG_RE = re.compile(r"<html\b[^>]*\blang=[\"']?([A-Za-z-]+)", re.I)
_H1_RE = re.compile(r"<h1\b[^>]*>(.*?)</h1>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_COOKIE_PAIR_RE = re.compile(r"(?:^|,\s*)([A-Za-z0-9_.\-]+)=([^;,]*)")


def _cookie_pairs(set_cookie: str) -> list[str]:
    """``name=value`` pairs from a (comma-joined) Set-Cookie header, attributes dropped."""
    return [f"{m.group(1)}={m.group(2)}" for m in _COOKIE_PAIR_RE.finditer(set_cookie or "")
            if m.group(1).lower() not in ("expires", "max-age", "path", "domain", "samesite")]


_NOINDEX_RE = re.compile(r"<meta[^>]+name=['\"]?(?:robots|googlebot)['\"]?[^>]+noindex", re.I)
_A_HREF_RE = re.compile(r"<a\s[^>]*href=", re.I)


def trace(url: str, *, max_hops: int = 6, timeout: int = 20, user_agent: Optional[str] = None,
          headers: Optional[dict] = None) -> dict:
    """Follow redirects one hop at a time and record each status.

    ``user_agent`` and ``headers`` (Accept-Language, Cookie) are sent on every
    hop; cookies set along the way are NOT replayed, like a crawler.
    """
    hops: list[dict] = []
    current = url
    out: dict = {"requested": url, "hops": hops, "final_url": None, "final_status": None,
                 "error": None, "canonical": None, "title": None, "noindex": False,
                 "internal_links": 0, "bytes": 0}
    for _ in range(max_hops):
        r = fetch_page(current, timeout=timeout, follow_redirects=False, user_agent=user_agent,
                       extra_headers=headers)
        if r.get("error"):
            out["error"] = r["error"][:300]
            break
        out.setdefault("set_cookies", [])
        sc_header = _lower_headers(r.get("headers")).get("set-cookie")
        if sc_header:
            out["set_cookies"].extend(_cookie_pairs(sc_header))
        status = r.get("status_code")
        location = _lower_headers(r.get("headers")).get("location")
        hops.append({"url": current, "status": status,
                     "location": urljoin(current, location) if location else None})
        if status and 300 <= status < 400 and location:
            current = urljoin(current, location)
            continue
        out["final_url"], out["final_status"] = current, status
        body = r.get("content") or ""
        out["bytes"] = len(body)
        m = _CANONICAL_RE.search(body)
        if m:
            h = _HREF_RE.search(m.group(0))
            out["canonical"] = urljoin(current, h.group(1)) if h else None
        t = _TITLE_RE.search(body)
        out["title"] = re.sub(r"\s+", " ", t.group(1)).strip()[:150] if t else None
        lang = _HTML_LANG_RE.search(body)
        out["lang"] = lang.group(1).lower() if lang else None
        h1 = _H1_RE.search(body)
        out["h1"] = re.sub(r"\s+", " ", _TAG_RE.sub(" ", h1.group(1))).strip()[:150] if h1 else None
        out["noindex"] = bool(_NOINDEX_RE.search(body)) or "noindex" in (
            _lower_headers(r.get("headers")).get("x-robots-tag") or "").lower()
        out["internal_links"] = len(_A_HREF_RE.findall(body))
        break
    else:
        out["error"] = f"more than {max_hops} redirects"
    return out


# ---------------------------------------------------------------------------
# Serving parity: does the answer depend on User-Agent, language or cookies?
# ---------------------------------------------------------------------------
GOOGLEBOT_SMARTPHONE_UA = (
    "Mozilla/5.0 (Linux; Android 6.0.1; Nexus 5X Build/MMB29P) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.7871.114 Mobile Safari/537.36 "
    "(compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
)


def parity_profiles(langs: list[str]) -> list[dict]:
    """Request profiles: a browser per site language, a browser without
    Accept-Language, and Googlebot smartphone (which sends no Accept-Language
    and keeps no cookies)."""
    profiles = [{"id": "browser_no_lang", "ua": None, "headers": {"Accept-Language": None}}]
    for lang in langs[:3]:
        profiles.append({"id": f"browser_{lang}", "ua": None,
                         "headers": {"Accept-Language": f"{lang},{lang.split('-')[0]};q=0.9"}})
    profiles.append({"id": "googlebot", "ua": GOOGLEBOT_SMARTPHONE_UA, "headers": {"Accept-Language": None}})
    return profiles


def _signature(tr: dict) -> dict:
    return {"status": tr.get("final_status"), "final_url": tr.get("final_url"), "lang": tr.get("lang"),
            "title": tr.get("title"), "h1": tr.get("h1"), "noindex": tr.get("noindex"),
            "hops": [f"{h['status']} {h['url']}" for h in tr.get("hops") or []], "error": tr.get("error")}


def serving_parity(targets: list[dict], langs: list[str], timeout: int = 20) -> dict:
    """Fetch each target under every profile, plus once more as a browser that
    replays the cookies the site set on the first visit.

    ``targets``: [{"url": ..., "expected_lang": "ru" | None}] (expected
    language from the hreflang annotation that points at the URL).
    """
    profiles = parity_profiles(langs)
    rows = []
    for tg in targets:
        res = {}
        cookies: list[str] = []
        for pf in profiles:
            tr = trace(tg["url"], timeout=timeout, user_agent=pf["ua"], headers=pf["headers"])
            res[pf["id"]] = _signature(tr)
            if pf["id"].startswith("browser") and not cookies:
                cookies = tr.get("set_cookies") or []
        if cookies:
            hdrs = {"Accept-Language": None, "Cookie": "; ".join(dict.fromkeys(cookies))}
            res["browser_with_cookies"] = _signature(trace(tg["url"], timeout=timeout, headers=hdrs))
            res["browser_with_cookies"]["cookie_names"] = sorted({c.split("=")[0] for c in cookies})
        rows.append({"url": tg["url"], "expected_lang": tg.get("expected_lang"), "profiles": res})
    return {"profiles": [p["id"] for p in profiles], "rows": rows, "findings": parity_findings(rows)}


def _first_status(hops: Optional[list]) -> int:
    try:
        return int(str((hops or ["0"])[0]).split()[0])
    except ValueError:
        return 0


def _primary(lang: Optional[str]) -> Optional[str]:
    return lang.split("-")[0].lower() if lang else None


def parity_findings(rows: list[dict]) -> dict:
    """Pure analysis of ``serving_parity`` rows.

    ``googlebot_differs``    Googlebot gets another status, final URL or page
                             language than a browser: cloaking / dynamic
                             serving by User-Agent (shop-one.example/tv/: browsers 302
                             to /uk/tv/, Googlebot 200 Russian page)
    ``browser_redirected``   a browser without a language cookie is redirected
                             away from a URL that hreflang declares as a
                             language version (automatic language redirect)
    ``ignores_accept_language`` every Accept-Language lands on the same other
                             language: the redirect is not even negotiated
    ``cookie_dependent``     replaying the site's own cookies changes the answer
    ``lang_mismatch``        the page served to Googlebot declares another
                             ``<html lang>`` than its hreflang annotation
    """
    out = {k: [] for k in ("googlebot_differs", "browser_redirected", "ignores_accept_language",
                           "cookie_dependent", "lang_mismatch")}
    for row in rows:
        pr = row["profiles"]
        url, exp = row["url"], _primary(row.get("expected_lang"))
        gb = pr.get("googlebot") or {}
        browsers = {k: v for k, v in pr.items() if k.startswith("browser_") and k != "browser_with_cookies"}
        base = browsers.get("browser_no_lang") or next(iter(browsers.values()), {})

        def key(s: dict) -> tuple:
            return (s.get("status"), s.get("final_url"), _primary(s.get("lang")))

        if gb and base and not gb.get("error") and key(gb) != key(base):
            out["googlebot_differs"].append({
                "url": url, "googlebot": {k: gb.get(k) for k in ("status", "final_url", "lang", "hops")},
                "browser": {k: base.get(k) for k in ("status", "final_url", "lang", "hops")}})
        moved = {k: v for k, v in browsers.items()
                 if v.get("final_url") and not same_url(v["final_url"], url)
                 and 300 <= _first_status(v.get("hops")) < 400}
        if moved:
            out["browser_redirected"].append({
                "url": url, "expected_lang": exp,
                "landed": {k: {"final_url": v["final_url"], "lang": v.get("lang"), "hops": v["hops"]}
                           for k, v in moved.items()}})
            lang_profiles = [k for k in moved if k != "browser_no_lang"]
            if lang_profiles and len({moved[k]["final_url"] for k in lang_profiles}) == 1 and \
                    any(k == f"browser_{exp}" for k in lang_profiles):
                out["ignores_accept_language"].append({"url": url, "expected_lang": exp,
                                                       "all_land_on": moved[lang_profiles[0]]["final_url"]})
        ck = pr.get("browser_with_cookies")
        if ck and base and key(ck) != key(base):
            out["cookie_dependent"].append({"url": url, "cookie_names": ck.get("cookie_names"),
                                            "with_cookies": {k: ck.get(k) for k in ("status", "final_url", "lang")},
                                            "without": {k: base.get(k) for k in ("status", "final_url", "lang")}})
        if exp and gb.get("status") == 200 and gb.get("lang") and _primary(gb["lang"]) != exp:
            out["lang_mismatch"].append({"url": url, "expected_lang": exp, "html_lang": gb["lang"]})
    return out


def classify(tr: dict, expected: Optional[str] = None) -> str:
    """One word for a variant probe.

    ``permanent`` (301/308 reaching ``expected``), ``permanent_elsewhere``,
    ``redirect_to_404`` (any redirect that ends in 404/410),
    ``temporary`` (302/303/307), ``chain`` (more than one redirect hop),
    ``not_found`` (404/410), ``duplicate`` (the variant itself answers 200),
    ``canonicalized`` (200 but its canonical points at ``expected``),
    ``other`` (any other status), ``error``.
    """
    if tr.get("error") and not tr.get("hops"):
        return "error"
    hops = tr.get("hops") or []
    first = hops[0]["status"] if hops else tr.get("final_status")
    if first in (404, 410):
        return "not_found"
    if first == 200:
        if expected and same_url(tr.get("canonical"), expected):
            return "canonicalized"
        return "duplicate"
    if first and 300 <= first < 400:
        if tr.get("final_status") in (404, 410):
            return "redirect_to_404"
        redirects = sum(1 for h in hops if h["status"] and 300 <= h["status"] < 400)
        if first in (302, 303, 307):
            return "temporary"
        if redirects > 1:
            return "chain"
        if expected and not same_url(tr.get("final_url"), expected):
            return "permanent_elsewhere"
        return "permanent"
    return "other"


def variant_probe(url: str, expected: Optional[str], timeout: int = 20) -> dict:
    tr = trace(url, timeout=timeout)
    return {"url": url, "expected": expected, "result": classify(tr, expected),
            "hops": [f"{h['status']} {h['url']}" for h in tr["hops"]],
            "final_url": tr["final_url"], "final_status": tr["final_status"],
            "canonical": tr["canonical"], "error": tr["error"], "title": tr["title"],
            "links": tr["internal_links"], "noindex": tr["noindex"]}


def toggle_www(url: str) -> str:
    p = urlparse(url)
    host = p.hostname or ""
    new = host[4:] if host.startswith("www.") else f"www.{host}"
    return p._replace(netloc=new).geturl()


def build_variants(home: str, inner: list[str]) -> dict[str, list[tuple[str, Optional[str]]]]:
    """(probe URL, URL it should end at) pairs per checklist item."""
    p = urlparse(home)
    origin = f"{p.scheme}://{p.netloc}"
    root = origin + "/"
    out: dict[str, list] = defaultdict(list)
    out["www"].append((toggle_www(root), root))
    out["www"].append((toggle_www(root).replace("https://", "http://", 1), root))
    for name in ("index.php", "index.html", "index.htm", "home.php", "home.html", "home"):
        out["index_files"].append((f"{origin}/{name}", root))
    out["https"].append((root.replace("https://", "http://", 1), root))
    for u in inner[:2]:
        out["https"].append((u.replace("https://", "http://", 1), u))
    for u in inner[:3]:
        up = urlparse(u)
        path = up.path
        if path in ("", "/"):
            continue
        toggled = path[:-1] if path.endswith("/") else path + "/"
        out["trailing_slash"].append((up._replace(path=toggled).geturl(), u))
        if path.lower() != path.upper():
            out["case"].append((up._replace(path=path.upper()).geturl(), u))
        segs = path.strip("/").split("/")
        out["double_slash"].append((up._replace(path=path + ("/" if path.endswith("/") else "//")).geturl(), u))
        if len(segs) >= 2:
            mid = "/" + segs[0] + "//" + "/".join(segs[1:]) + ("/" if path.endswith("/") else "")
            out["double_slash"].append((up._replace(path=mid).geturl(), u))
        out["double_slash"].append((f"{origin}/{path}", u))
        tok = random_token()
        out["random_404"].append((up._replace(path=path.rstrip("/") + tok + ("/" if path.endswith("/") else "")).geturl(), None))
        out["random_404"].append((up._replace(path=path.rstrip("/") + "/" + tok + "/").geturl(), None))
        if len(segs) >= 2:
            swapped = "/" + "/".join([random_token(6)] + segs[1:]) + ("/" if path.endswith("/") else "")
            out["random_404"].append((up._replace(path=swapped).geturl(), None))
    out["random_404"].insert(0, (f"{origin}/{random_token()}/", None))
    out["random_404"].insert(1, (f"{origin}/{random_token()}.html", None))
    return dict(out)


# ---------------------------------------------------------------------------
# robots.txt
# ---------------------------------------------------------------------------
_KNOWN_DIRECTIVES = {"user-agent", "disallow", "allow", "sitemap", "crawl-delay", "host",
                     "clean-param", "noindex", "request-rate", "visit-time"}


class RobotsRules:
    """Google-style robots.txt matcher (RFC 9309 plus ``*`` / ``$`` wildcards).

    ``urllib.robotparser`` does plain prefix matching and so misreads the
    ``Disallow: /*?sort=`` rules most catalogues rely on.
    """

    def __init__(self, text: str):
        self.groups: list[tuple[list[str], list[tuple[str, str]]]] = []
        agents: list[str] = []
        rules: list[tuple[str, str]] = []
        last_was_agent = False
        for raw in (text or "").splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (x.strip() for x in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if not last_was_agent and (agents or rules):
                    self.groups.append((agents, rules))
                    agents, rules = [], []
                agents.append(value.lower())
                last_was_agent = True
            elif key in ("allow", "disallow"):
                if agents:
                    rules.append((key, value))
                last_was_agent = False
            else:
                last_was_agent = False
        if agents:
            self.groups.append((agents, rules))

    def _rules_for(self, ua: str) -> list[tuple[str, str]]:
        ua = ua.lower()
        best, best_len, star = None, -1, None
        for agents, rules in self.groups:
            for a in agents:
                if a == "*":
                    star = (star or []) + rules
                elif a in ua and len(a) > best_len:
                    best, best_len = rules, len(a)
        if best is not None:
            merged = []
            for agents, rules in self.groups:
                if any(a != "*" and a in ua and len(a) == best_len for a in agents):
                    merged += rules
            return merged
        return star or []

    @staticmethod
    def _match(pattern: str, path: str) -> bool:
        if not pattern:
            return False
        anchored = pattern.endswith("$")
        regex = re.escape(pattern.rstrip("$")).replace(r"\*", ".*")
        return re.match(regex + ("$" if anchored else ""), path) is not None

    def allowed(self, url: str, ua: str = "Googlebot") -> bool:
        p = urlparse(url)
        path = (p.path or "/") + (f"?{p.query}" if p.query else "")
        if path == "/robots.txt":
            return True
        verdict, length = True, -1
        for kind, pattern in self._rules_for(ua):
            if kind == "disallow" and not pattern:
                continue
            if self._match(pattern, path) or self._match(quote(pattern, safe="/*$?=&%:;@+,"), path):
                plen = len(pattern)
                if plen > length or (plen == length and kind == "allow"):
                    verdict, length = kind == "allow", plen
        return verdict


def analyse_robots(text: str) -> dict:
    issues: list[str] = []
    info: list[str] = []
    sitemaps: list[str] = []
    seen_agent = False
    for n, raw in enumerate((text or "").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if ":" not in line:
            issues.append(f"line {n}: no ':' separator: {raw.strip()[:80]}")
            continue
        key, value = (x.strip() for x in line.split(":", 1))
        k = key.lower()
        if k not in _KNOWN_DIRECTIVES:
            issues.append(f"line {n}: unknown directive '{key}'")
        elif k == "user-agent":
            seen_agent = True
        elif k in ("allow", "disallow") and not seen_agent:
            issues.append(f"line {n}: {key} before any User-agent (ignored)")
        elif k == "sitemap":
            sitemaps.append(value)
            if not value.lower().startswith(("http://", "https://")):
                issues.append(f"line {n}: Sitemap must be an absolute URL: {value[:80]}")
        elif k == "noindex":
            issues.append(f"line {n}: 'Noindex' in robots.txt is unsupported by Google since 2019")
        elif k == "crawl-delay":
            info.append(f"line {n}: Crawl-delay is ignored by Google")
        elif k in ("host", "clean-param"):
            info.append(f"line {n}: '{key}' is Yandex-specific; Google ignores it")
    rules = RobotsRules(text)
    blocks_all = not rules.allowed("https://x/", "Googlebot")
    if blocks_all:
        issues.append("Googlebot is disallowed from the whole site (Disallow: /)")
    size = len((text or "").encode("utf-8"))
    if size > ROBOTS_GOOGLE_LIMIT:
        issues.append(f"file is {size} bytes; Google reads only the first 500 KiB")
    return {"issues": issues, "info": info, "sitemaps": sitemaps, "blocks_all_googlebot": blocks_all,
            "groups": [{"agents": a, "rules": len(r)} for a, r in rules.groups], "bytes": size}


def robots(origin: str, timeout: int = 20) -> dict:
    url = urljoin(origin, "/robots.txt")
    r = fetch_page(url, timeout=timeout)
    headers = _lower_headers(r.get("headers"))
    out = {"url": url, "status": r.get("status_code"), "final_url": r.get("url"),
           "content_type": headers.get("content-type"), "error": r.get("error"),
           "text": None, "redirects": r.get("redirect_details") or []}
    if r.get("status_code") == 200 and not r.get("error"):
        text = r.get("content") or ""
        if "<html" in text[:500].lower():
            out["error"] = "robots.txt returns an HTML page"
        out["text"] = text[:20000]
        out.update(analyse_robots(text))
    return out


# ---------------------------------------------------------------------------
# Sitemaps
# ---------------------------------------------------------------------------
def _xml_local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_sitemap(raw: bytes) -> dict:
    """Return ``{kind, urls, children, lastmod, error}`` for one sitemap body."""
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)[:MAX_SITEMAP_BYTES]
        except OSError as exc:
            return {"kind": None, "urls": [], "children": [], "lastmod": 0, "error": f"gzip: {exc}"}
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        return {"kind": None, "urls": [], "children": [], "lastmod": 0, "error": f"XML: {exc}"}
    kind = _xml_local(root.tag)
    locs, lastmod = [], 0
    for entry in root:
        loc = None
        for child in entry:
            name = _xml_local(child.tag)
            if name == "loc" and child.text:
                loc = child.text.strip()
            elif name == "lastmod" and (child.text or "").strip():
                lastmod += 1
        if loc:
            locs.append(loc)
    if kind == "sitemapindex":
        return {"kind": kind, "urls": [], "children": locs, "lastmod": lastmod, "error": None}
    if kind == "urlset":
        return {"kind": kind, "urls": locs, "children": [], "lastmod": lastmod, "error": None}
    return {"kind": kind, "urls": [], "children": [], "lastmod": 0,
            "error": f"root element is <{kind}>, expected <urlset> or <sitemapindex>"}


def _fetch_bytes(url: str, timeout: int) -> tuple[Optional[int], bytes, dict, Optional[str]]:
    try:
        resp = safe_requests_get(url, timeout=timeout, allow_redirects=True, stream=True,
                                 headers={"User-Agent": DEFAULT_USER_AGENT})
        body = resp.raw.read(MAX_SITEMAP_BYTES, decode_content=True)
        return resp.status_code, body, _lower_headers(dict(resp.headers)), None
    except Exception as exc:  # noqa: BLE001 - reported in-band
        return None, b"", {}, f"{type(exc).__name__}: {exc}"[:200]


def sitemaps(origin: str, declared: list[str], timeout: int = 30, extra: Optional[dict] = None) -> dict:
    """``extra``: {sitemap URL: how it was found} beyond robots.txt and the
    standard paths, e.g. ``/uk/sitemap.xml`` for a language folder or a
    sitemap submitted in Search Console (shop-one.example: /uk/sitemap.xml, 12 427
    URLs, submitted in GSC but missing from robots.txt)."""
    extra = extra or {}
    candidates = list(dict.fromkeys(declared + [urljoin(origin, p) for p in (
        "/sitemap.xml", "/sitemap_index.xml", "/sitemap-index.xml", "/wp-sitemap.xml")] + list(extra)))
    files: list[dict] = []
    urls: list[str] = []
    queue = [(u, u in declared) for u in candidates]
    seen: set[str] = set()
    site = (urlparse(origin).hostname or "").lower()
    while queue and len(files) < MAX_SITEMAP_FILES:
        url, declared_here = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        status, body, headers, err = _fetch_bytes(url, timeout)
        entry = {"url": url, "declared_in_robots": declared_here, "found_via": extra.get(url),
                 "status": status,
                 "content_type": headers.get("content-type"), "error": err}
        if status == 200 and body:
            parsed = parse_sitemap(body)
            entry.update({"kind": parsed["kind"], "url_count": len(parsed["urls"]),
                          "children": len(parsed["children"]), "lastmod": parsed["lastmod"],
                          "error": parsed["error"]})
            urls.extend(parsed["urls"][: MAX_SITEMAP_URLS - len(urls)])
            queue.extend((c, False) for c in parsed["children"])
        elif not declared_here and extra.get(url) != "search_console" and status in (404, 410, None):
            continue  # a guessed path that does not exist is not a finding
        files.append(entry)
    unique = list(dict.fromkeys(urls))
    foreign = [u for u in unique if (urlparse(u).hostname or "").lower() != site]
    return {
        "files": files,
        "total_urls": len(unique),
        "duplicates_in_sitemaps": len(urls) - len(unique),
        "http_urls": sum(1 for u in unique if u.startswith("http://")),
        "foreign_host_urls": foreign[:20],
        "foreign_host_count": len(foreign),
        "sections": _sections(unique),
        "urls": unique,
    }


def _sections(urls: list[str]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for u in urls:
        seg = (urlparse(u).path.strip("/").split("/") or [""])[0] or "/"
        counts[seg] += 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1])[:30])


def stratified_sample(urls: list[str], n: int) -> list[str]:
    """Round-robin across first path segments so every section is sampled."""
    buckets: dict[str, list[str]] = defaultdict(list)
    for u in urls:
        seg = (urlparse(u).path.strip("/").split("/") or [""])[0]
        buckets[seg].append(u)
    order = sorted(buckets, key=lambda k: -len(buckets[k]))
    out: list[str] = []
    i = 0
    while len(out) < n and any(i < len(buckets[k]) for k in order):
        for k in order:
            if i < len(buckets[k]) and len(out) < n:
                out.append(buckets[k][i])
        i += 1
    return out


# ---------------------------------------------------------------------------
# TLS, headers, favicon
# ---------------------------------------------------------------------------
def tls(host: str, timeout: int = 15) -> dict:
    out = {"host": host, "valid": None, "error": None, "issuer": None, "not_after": None,
           "days_left": None, "protocol": None, "san_count": None}
    try:
        _url, ip = validate_url_strict(f"https://{host}/")
        # certifi, as requests uses: python.org builds on macOS ship no system CA
        # store, so the stdlib default context fails every certificate.
        ctx = ssl.create_default_context(cafile=certifi.where())
        with socket.create_connection((ip, 443), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as s:
                cert = s.getpeercert()
                out["protocol"] = s.version()
        not_after = cert.get("notAfter")
        expires = datetime.datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), datetime.timezone.utc)
        out["not_after"] = expires.date().isoformat()
        out["days_left"] = (expires - datetime.datetime.now(datetime.timezone.utc)).days
        issuer = dict(x[0] for x in cert.get("issuer", ()))
        out["issuer"] = issuer.get("organizationName") or issuer.get("commonName")
        out["san_count"] = len(cert.get("subjectAltName", ()))
        out["valid"] = True
    except ssl.SSLCertVerificationError as exc:
        out["valid"] = False
        out["error"] = f"certificate verification failed: {exc.verify_message or exc}"[:300]
    except (URLSafetyError, OSError, ValueError) as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]
    return out


def security_headers(headers: dict) -> dict:
    h = _lower_headers(headers)
    present = {k: h.get(k) for k in (
        "strict-transport-security", "content-security-policy", "content-security-policy-report-only",
        "x-content-type-options", "x-frame-options", "referrer-policy", "permissions-policy",
        "cross-origin-opener-policy", "server", "x-powered-by") if h.get(k)}
    issues = []
    hsts = h.get("strict-transport-security") or ""
    if not hsts:
        issues.append("Strict-Transport-Security missing")
    else:
        m = re.search(r"max-age\s*=\s*(\d+)", hsts)
        if not m or int(m.group(1)) < 15552000:
            issues.append("HSTS max-age below 180 days")
    csp = h.get("content-security-policy") or ""
    if not csp:
        issues.append("Content-Security-Policy missing" + (
            " (report-only present)" if h.get("content-security-policy-report-only") else ""))
    if (h.get("x-content-type-options") or "").lower() != "nosniff":
        issues.append("X-Content-Type-Options: nosniff missing")
    if not h.get("x-frame-options") and "frame-ancestors" not in csp:
        issues.append("no clickjacking protection (X-Frame-Options or CSP frame-ancestors)")
    if not h.get("referrer-policy"):
        issues.append("Referrer-Policy missing")
    if not h.get("permissions-policy"):
        issues.append("Permissions-Policy missing")
    if re.search(r"\d", h.get("server") or "") or h.get("x-powered-by"):
        issues.append("server software version disclosed (Server / X-Powered-By)")
    return {"present": present, "issues": issues}


def favicon(origin: str, links: list[str], timeout: int = 20) -> dict:
    out = {"declared": links[:5], "checks": []}
    for url in list(dict.fromkeys(links[:3] + [urljoin(origin, "/favicon.ico")])):
        status, body, headers, err = _fetch_bytes(url, timeout)
        out["checks"].append({"url": url, "status": status, "content_type": headers.get("content-type"),
                              "bytes": len(body), "error": err})
    return out


# ---------------------------------------------------------------------------
# Subdomains
# ---------------------------------------------------------------------------
def ct_subdomains(domain: str, timeout: int = 45) -> dict:
    """Hostnames under ``domain`` seen in Certificate Transparency logs (crt.sh)."""
    url = f"https://crt.sh/?q={quote('%.' + domain)}&output=json"
    rows, error = [], None
    for _attempt in range(2):  # crt.sh answers 502 under load; one retry is usually enough
        try:
            resp = safe_requests_get(url, timeout=timeout, headers={"User-Agent": DEFAULT_USER_AGENT})
            if resp.status_code == 200:
                rows, error = resp.json(), None
                break
            error = f"crt.sh HTTP {resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            error = f"crt.sh: {type(exc).__name__}: {exc}"[:200]
    if error:
        return {"names": [], "error": error}
    names: set[str] = set()
    for row in rows:
        for name in str(row.get("name_value", "")).split("\n"):
            name = name.strip().lower().lstrip("*.")
            if name.endswith(domain) and name not in (domain, f"www.{domain}"):
                names.add(name)
    return {"names": sorted(names), "error": None}


# Names tried even when nothing links to them: the usual homes of staging copies.
GUESSED_SUBDOMAINS = ("dev", "test", "stage", "staging", "beta", "demo", "new", "old")


def closed_by(probe: dict) -> list[str]:
    """Why a subdomain is closed to indexing; empty when it is open."""
    reasons = []
    if probe.get("dns") is False:
        return ["no public DNS"]
    status = probe.get("status")
    if status in (401, 403):
        reasons.append(f"HTTP {status}")
    elif status and status >= 400:
        reasons.append(f"HTTP {status}")
    if probe.get("robots_blocks_all"):
        reasons.append("robots.txt Disallow: /")
    if probe.get("noindex"):
        reasons.append("noindex on the homepage")
    if probe.get("redirects_to") and not (urlparse(probe["redirects_to"]).hostname or "").endswith(probe["host"]):
        reasons.append(f"redirects to {probe['redirects_to']}")
    if status is None and not reasons:
        reasons.append(f"no answer: {probe.get('error') or 'unknown'}")
    return reasons


def probe_subdomain(name: str, timeout: int = 15, source: str = "crt.sh") -> dict:
    out = {"host": name, "source": source,
           "test_like": bool(_TEST_SUBDOMAIN.search(name.split(".")[0] + ".")),
           "dns": True, "status": None, "final_url": None, "noindex": None, "robots_blocks_all": None,
           "auth_required": None, "error": None}
    try:
        validate_url_strict(f"https://{name}/")
    except URLSafetyError as exc:
        out["dns"] = False
        out["error"] = f"no public DNS: {exc}"[:200]
        out["closed_by"] = closed_by(out)
        out["indexable"] = False
        return out
    tr = trace(f"https://{name}/", timeout=timeout)
    if tr["error"] and not tr["hops"]:
        tr = trace(f"http://{name}/", timeout=timeout)
    out.update({"status": tr["final_status"], "final_url": tr["final_url"], "error": tr["error"],
                "noindex": tr["noindex"], "auth_required": tr["final_status"] == 401,
                "redirects_to": tr["final_url"] if tr["hops"] and len(tr["hops"]) > 1 else None})
    if tr["final_status"] == 200:
        rb = robots(f"https://{name}/" if (tr["final_url"] or "").startswith("https") else f"http://{name}/",
                    timeout=timeout)
        out["robots_blocks_all"] = rb.get("blocks_all_googlebot", False) if rb.get("text") is not None else False
    out["closed_by"] = closed_by(out)
    out["indexable"] = not out["closed_by"]
    return out


def subdomains(domain: str, known: Optional[dict[str, str]] = None, limit: int = 25,
               timeout: int = 15) -> dict:
    """Subdomains from crt.sh, plus ``known`` ones (host -> where it was seen:
    links, sitemap) and a few guessed staging names that resolve in DNS."""
    ct = ct_subdomains(domain)
    sources: dict[str, str] = {n: "crt.sh" for n in ct["names"]}
    for host, where in (known or {}).items():
        host = host.lower()
        if host.endswith("." + domain) and host != f"www.{domain}":
            sources.setdefault(host, where)
    # With wildcard DNS every guessed name resolves (garden.example: all
    # eight answered 403), so guesses prove nothing and are skipped.
    try:
        validate_url_strict(f"https://{random_token(12)}.{domain}/")
        wildcard = True
    except URLSafetyError:
        wildcard = False
    for guess in () if wildcard else GUESSED_SUBDOMAINS:
        host = f"{guess}.{domain}"
        if host not in sources:
            try:
                validate_url_strict(f"https://{host}/")
                sources[host] = "guessed name, resolves in DNS"
            except URLSafetyError:
                continue
    names = sorted(sources, key=lambda n: (not _TEST_SUBDOMAIN.search(n.split(".")[0] + "."), n))
    return {"sources": sorted(set(sources.values())), "ct_error": ct["error"], "wildcard_dns": wildcard,
            "total_names": len(names),
            "names": names[:100], "probed": [probe_subdomain(n, timeout, sources[n]) for n in names[:limit]]}


# ---------------------------------------------------------------------------
# W3C validators
# ---------------------------------------------------------------------------
def _top_messages(messages: list[dict], limit: int = 12) -> list[dict]:
    counts: dict[str, dict] = {}
    for m in messages:
        key = m["message"][:160]
        if key not in counts:
            counts[key] = {"message": key, "count": 0, "first_line": m.get("line"), "extract": m.get("extract")}
        counts[key]["count"] += 1
    return sorted(counts.values(), key=lambda x: -x["count"])[:limit]


def w3c_html(page_url: str, html: Optional[str] = None, timeout: int = 60) -> dict:
    """W3C Nu checker. The validator fetches ``page_url`` itself; a POST of
    ``html`` is the fallback (validator.w3.org answers 502 to bodies over
    roughly 100 KB, so large pages are never POSTed)."""
    out = {"page": page_url, "errors": None, "warnings": None, "fatal": None, "top_errors": [], "error": None}
    endpoint = "https://validator.w3.org/nu/?out=json"
    data = None
    try:
        resp = safe_requests_get(f"{endpoint}&doc={quote(page_url, safe='')}", timeout=timeout,
                                 headers={"User-Agent": DEFAULT_USER_AGENT})
        data = resp.json() if "json" in (resp.headers.get("content-type") or "") else None
        if data is None and html and len(html.encode("utf-8")) < 100_000:
            with safe_requests_session(endpoint) as s:
                resp = s.post(endpoint, data=html.encode("utf-8"), timeout=timeout,
                              headers={"Content-Type": "text/html; charset=utf-8",
                                       "User-Agent": DEFAULT_USER_AGENT})
            data = resp.json() if "json" in (resp.headers.get("content-type") or "") else None
        if data is None:
            out["error"] = f"validator.w3.org: HTTP {resp.status_code}, non-JSON answer"
            return out
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"validator.w3.org: {type(exc).__name__}: {exc}"[:200]
        return out
    msgs = data.get("messages", [])
    errors = [{"message": m.get("message", ""), "line": m.get("lastLine"),
               "extract": (m.get("extract") or "")[:120]} for m in msgs if m.get("type") == "error"]
    fatal = [m for m in msgs if m.get("subType") == "fatal" or m.get("type") == "non-document-error"]
    out.update({"errors": len(errors), "fatal": len(fatal),
                "warnings": sum(1 for m in msgs if m.get("subType") == "warning"),
                "top_errors": _top_messages(errors)})
    return out


def w3c_css(page_url: str, timeout: int = 90) -> dict:
    endpoint = ("https://jigsaw.w3.org/css-validator/validator?uri=" + quote(page_url, safe="")
                + "&profile=css3svg&output=json&warning=0")
    out = {"page": page_url, "errors": None, "top_errors": [], "error": None}
    try:
        resp = safe_requests_get(endpoint, timeout=timeout, headers={"User-Agent": DEFAULT_USER_AGENT})
        data = resp.json().get("cssvalidation", {})
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"jigsaw.w3.org: {type(exc).__name__}: {exc}"[:200]
        return out
    errs = [{"message": f"{e.get('source', '')}: {(e.get('message') or '').strip()}",
             "line": e.get("line")} for e in data.get("errors", [])]
    out.update({"errors": data.get("result", {}).get("errorcount", len(errs)),
                "top_errors": _top_messages(errs)})
    return out


# ---------------------------------------------------------------------------
# Reputation services (optional keys)
# ---------------------------------------------------------------------------
def safe_browsing(urls: list[str], api_key: str, timeout: int = 30) -> dict:
    endpoint = "https://safebrowsing.googleapis.com/v4/threatMatches:find"
    body = {"client": {"clientId": "tech-seo", "clientVersion": "0.1.0"},
            "threatInfo": {"threatTypes": ["MALWARE", "SOCIAL_ENGINEERING", "UNWANTED_SOFTWARE",
                                           "POTENTIALLY_HARMFUL_APPLICATION"],
                           "platformTypes": ["ANY_PLATFORM"], "threatEntryTypes": ["URL"],
                           "threatEntries": [{"url": u} for u in urls[:50]]}}
    try:
        with safe_requests_session(endpoint) as s:
            resp = s.post(endpoint, json=body, timeout=timeout, headers={"X-Goog-Api-Key": api_key})
        if resp.status_code != 200:
            return {"checked": 0, "matches": [], "error": f"Safe Browsing HTTP {resp.status_code}"}
        matches = resp.json().get("matches", [])
        return {"checked": len(urls[:50]), "error": None,
                "matches": [{"url": m.get("threat", {}).get("url"), "type": m.get("threatType")} for m in matches]}
    except Exception as exc:  # noqa: BLE001
        return {"checked": 0, "matches": [], "error": f"{type(exc).__name__}"[:200]}


def virustotal(domain: str, api_key: str, timeout: int = 30) -> dict:
    endpoint = f"https://www.virustotal.com/api/v3/domains/{quote(domain)}"
    try:
        resp = safe_requests_get(endpoint, timeout=timeout, headers={"x-apikey": api_key})
        if resp.status_code != 200:
            return {"error": f"VirusTotal HTTP {resp.status_code}"}
        attrs = resp.json().get("data", {}).get("attributes", {})
        return {"error": None, "stats": attrs.get("last_analysis_stats"),
                "reputation": attrs.get("reputation"),
                "flagged_by": sorted(k for k, v in (attrs.get("last_analysis_results") or {}).items()
                                     if v.get("category") in ("malicious", "suspicious"))[:20]}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}"[:200]}


def main() -> int:
    ap = argparse.ArgumentParser(description="Host-level SEO probes (JSON)")
    ap.add_argument("probe", choices=("trace", "robots", "sitemaps", "tls", "headers", "subdomains"))
    ap.add_argument("target", help="URL, or a bare host for tls/subdomains")
    args = ap.parse_args()
    if args.probe == "trace":
        result = trace(args.target)
    elif args.probe == "robots":
        result = robots(args.target)
    elif args.probe == "sitemaps":
        rb = robots(args.target)
        result = sitemaps(args.target, rb.get("sitemaps") or [])
        result["urls"] = result["urls"][:50]
    elif args.probe == "tls":
        result = tls(args.target)
    elif args.probe == "headers":
        result = security_headers(fetch_page(args.target).get("headers") or {})
    else:
        result = subdomains(args.target)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

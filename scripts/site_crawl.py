#!/usr/bin/env python3
"""Breadth-first site crawl that reduces every page to checklist facts.

The site audit needs facts no single-page script can give: which pages lack
analytics, which titles repeat, which internal links 404 or redirect, how
many clicks a page sits from the homepage, and which sitemap URLs nothing
links to. This module walks one host from its homepage and records, per page:

``status``      HTTP status, redirect hops, content type, ``X-Robots-Tag``
``meta``        title, description, robots, canonical (and how many), lang,
                hreflang, Open Graph, Twitter Card, viewport, favicon links
``content``     page type, editorial ``copy_words`` and ``copy_hash`` (both
                from ``page_corpus.fill_record``), H1s, H2-H6 inside site
                chrome, development placeholders, inline-hidden text
``analytics``   GTM containers, gtag.js and analytics.js loads, gtag config
                calls, Yandex Metrica, each counted per ID
``schema``      JSON-LD / microdata / RDFa types and property-level issues
``links``       internal targets with their page zone (nav, header, footer,
                aside, content), external links, spam-pattern anchors
``images``      alt and title coverage, srcset use, legacy formats
``security``    mixed-content resources, forms and CAPTCHA providers

After the crawl it tops every page type up to ``min_per_type`` pages (URLs
shaped like the pages already typed, from the link graph and the sitemap),
checks the status of every internal link target it did not crawl (HEAD, GET
on 405/501), a sample of external links, the file size of a sample of
images, and derives duplicate titles, descriptions and copy, click depth and
inlink counts.

Everything is reported, nothing is scored.

Usage:
    python3 scripts/site_crawl.py https://example.com/ --max-pages 100 --out crawl.json
    python3 scripts/site_crawl.py https://example.com/ --workers 4 --max-link-checks 300

Exit codes: 0 = crawl finished (per-page errors are reported in-band),
1 = the start URL could not be fetched.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from typing import Iterable, Optional
from urllib.parse import urldefrag, urljoin, urlparse

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from bs4 import BeautifulSoup  # noqa: E402
from fetch_page import fetch_page  # noqa: E402
from page_corpus import (  # noqa: E402
    empty_record,
    fill_record,
    jaccard,
    normalize_space,
    shingles,
)
from url_safety import safe_requests_get, safe_requests_head  # noqa: E402

try:
    import lxml  # noqa: F401
    _HTML_PARSER = "lxml"
except ImportError:  # pragma: no cover
    _HTML_PARSER = "html.parser"

# Assets and documents are link-checked but never parsed as pages.
_NON_HTML_EXT = re.compile(
    r"(?i)\.(?:jpe?g|png|gif|webp|avif|svg|ico|bmp|tiff?|pdf|docx?|xlsx?|pptx?|zip|rar|7z|gz|"
    r"mp[34]|webm|avi|mov|wav|ogg|css|js|json|xml|txt|csv|woff2?|ttf|eot|exe|apk|dmg)$")

_ZONE_TAGS = ("nav", "header", "footer", "aside")
_CHROME_CLASS = re.compile(r"(?i)(^|[-_\s])(menu|nav|navbar|navigation|footer|header|sidebar|"
                           r"widget|mega|breadcrumbs?|topbar|catalog-menu)([-_\s]|$)")

# --- analytics ---------------------------------------------------------------
_GTM_SNIPPET = re.compile(
    r"\(\s*window\s*,\s*document\s*,\s*['\"]script['\"]\s*,\s*['\"][\w$]+['\"]\s*,\s*"
    r"['\"](GTM-[A-Z0-9]+)['\"]\s*\)")
_GTM_SRC = re.compile(r"googletagmanager\.com/gtm\.js\?id=(GTM-[A-Z0-9]+)")
_GTM_NOSCRIPT = re.compile(r"googletagmanager\.com/ns\.html\?id=(GTM-[A-Z0-9]+)")
_GTAG_SRC = re.compile(r"googletagmanager\.com/gtag/js\?id=((?:G|UA|AW|DC|GT)-[A-Z0-9-]+)")
_GTAG_CONFIG = re.compile(r"gtag\(\s*['\"]config['\"]\s*,\s*['\"]((?:G|UA|AW)-[A-Z0-9-]+)['\"]")
_ANALYTICS_JS = re.compile(r"google-analytics\.com/(?:analytics|ga)\.js")
_UA_CREATE = re.compile(r"ga\(\s*['\"]create['\"]\s*,\s*['\"](UA-\d+-\d+)['\"]")
_YM_TAG = re.compile(r"mc\.yandex\.(?:ru|com|by|kz|ua|com\.tr)/metrika/tag\.js")
_YM_INIT = re.compile(r"\bym\(\s*(\d{5,})\s*,\s*['\"]init['\"]")

# --- security / forms --------------------------------------------------------
_CAPTCHA_PATS = {
    "recaptcha": re.compile(r"(?i)google\.com/recaptcha|gstatic\.com/recaptcha|recaptcha\.net|g-recaptcha"),
    "hcaptcha": re.compile(r"(?i)hcaptcha\.com|h-captcha"),
    "turnstile": re.compile(r"(?i)challenges\.cloudflare\.com/turnstile|cf-turnstile"),
    "yandex-smartcaptcha": re.compile(r"(?i)smartcaptcha\.yandexcloud\.net|smart-captcha"),
}
_SEARCH_INPUT_NAMES = {"s", "q", "search", "query", "text", "keyword", "keywords", "search_query", "k"}
_SPAM_PAT = re.compile(
    r"(?i)\b(casino|kazino|казино|viagra|cialis|porn|порно|1xbet|pin-?up|vulkan|вулкан|"
    r"букмекер|ставки на спорт|escort|эскорт)\b")
_DEV_PAT = re.compile(
    r"(?i)lorem ipsum|coming soon|under construction|страница (?:находится )?в разработке|"
    r"раздел (?:находится )?в разработке|сторінка (?:знаходиться )?(?:у|в) розробці|"
    r"розділ (?:знаходиться )?(?:у|в) розробці|скоро здесь появится|тестовая страница|test page")
_HIDDEN_STYLE = re.compile(r"(?i)display\s*:\s*none|visibility\s*:\s*hidden")
_LEGACY_IMG = re.compile(r"(?i)\.(jpe?g|png|gif|bmp)(?:$|[?#])")
_WORD = re.compile(r"\w+")
# Office / Google Docs debris left when copy is pasted into a CMS editor
# (shop-one.example/uk/tv/: 93 mso-* declarations, 23 <o:p>, font-family: Calibri).
_MSO_DECL = re.compile(r"(?i)\bmso-[a-z-]+\s*:")
_O_P_TAG = re.compile(r"(?i)<o:p\b")
_MSO_CLASS = re.compile(r"(?i)class=[\"']?Mso[A-Za-z]")
_GDOCS_GUID = re.compile(r"(?i)docs-internal-guid-")
_STYLE_ATTR = re.compile(r"(?is)style=(\"[^\"]*\"|'[^']*')")
_FONT_FAMILY = re.compile(r"(?i)font-family\s*:\s*(?:&quot;|[\"'])?\s*([^;,\"'&]+)")
_ZOOM_BLOCK = re.compile(r"(?i)user-scalable\s*=\s*(no|0)\b")
_MAX_SCALE = re.compile(r"(?i)maximum-scale\s*=\s*([\d.]+)")


def viewport_facts(contents: list[str]) -> dict:
    """Every ``<meta name=viewport>`` on the page and what it does to zooming.

    Browsers apply the last tag, so a second one silently overrides the
    first (shop-one.example: ``width=device-width`` followed by ``user-scalable=0``).
    """
    zoom_blocked = [c for c in contents if _ZOOM_BLOCK.search(c)]
    low_max = []
    for c in contents:
        m = _MAX_SCALE.search(c)
        try:
            if m and float(m.group(1)) < 2:
                low_max.append(c)
        except ValueError:
            pass
    return {"count": len(contents), "values": contents[:5], "zoom_blocked": bool(zoom_blocked),
            "maximum_scale_below_2": bool(low_max),
            "device_width": any("width=device-width" in c.replace(" ", "").lower() for c in contents)}


def pasted_markup_facts(html: str, soup) -> dict:
    """Word / Google Docs debris and empty headings in the page body."""
    body = soup.body
    body_html = str(body) if body is not None else html
    fonts = Counter(m.group(1).strip() for s in _STYLE_ATTR.findall(body_html)
                    for m in _FONT_FAMILY.finditer(s) if m.group(1).strip())
    empty = []
    for h in (body or soup).find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        if normalize_space(h.get_text(" ")).replace("\xa0", "").strip() or h.find("img"):
            continue
        empty.append({"tag": h.name, "html": re.sub(r"\s+", " ", str(h))[:160]})
    return {
        "mso_declarations": len(_MSO_DECL.findall(body_html)),
        "o_p_tags": len(_O_P_TAG.findall(body_html)),
        "mso_classes": len(_MSO_CLASS.findall(body_html)),
        "gdocs_guid": len(_GDOCS_GUID.findall(body_html)),
        "inline_fonts": dict(fonts.most_common(5)),
        "inline_styles": body_html.count(' style="') + body_html.count(" style='"),
        "empty_headings": empty[:10],
    }

# --- schema ------------------------------------------------------------------
# Minimal property rules for the types the audit checklist names. ``required``
# follows Google's rich-result requirements where one exists; ``one_of``
# lists alternatives of which at least one must be present.
SCHEMA_RULES: dict[str, dict] = {
    "Organization": {"required": ["name", "url"], "recommended": ["logo", "sameAs", "contactPoint"]},
    "LocalBusiness": {"required": ["name", "address"], "recommended": ["telephone", "openingHoursSpecification", "geo"]},
    "WebSite": {"required": ["name", "url"], "recommended": []},
    "WebPage": {"required": [], "recommended": ["name", "url"]},
    "CollectionPage": {"required": [], "recommended": ["name", "url"]},
    "BreadcrumbList": {"required": ["itemListElement"], "recommended": []},
    "ItemList": {"required": ["itemListElement"], "recommended": []},
    "Product": {"required": ["name"], "one_of": [["offers", "review", "aggregateRating"]],
                "recommended": ["image", "description", "sku", "brand"]},
    "ProductGroup": {"required": ["name"], "recommended": ["hasVariant", "variesBy", "productGroupID"]},
    "Offer": {"required": ["priceCurrency"], "one_of": [["price", "priceSpecification"]],
              "recommended": ["availability", "url"]},
    "AggregateOffer": {"required": ["lowPrice", "priceCurrency"], "recommended": ["highPrice", "offerCount"]},
    "AggregateRating": {"required": ["ratingValue"], "one_of": [["reviewCount", "ratingCount"]],
                        "recommended": ["bestRating"]},
    "Review": {"required": ["author", "reviewRating"], "recommended": ["datePublished", "reviewBody"]},
    "Article": {"required": ["headline"], "recommended": ["author", "datePublished", "dateModified", "image"]},
    "BlogPosting": {"required": ["headline"], "recommended": ["author", "datePublished", "dateModified", "image"]},
    "NewsArticle": {"required": ["headline"], "recommended": ["author", "datePublished", "dateModified", "image"]},
    "Person": {"required": ["name"], "recommended": ["url", "sameAs", "jobTitle"]},
    "ImageObject": {"required": [], "one_of": [["contentUrl", "url"]], "recommended": []},
    "SearchAction": {"required": ["target"], "recommended": ["query-input"]},
    "FAQPage": {"required": ["mainEntity"], "recommended": []},
    "SiteNavigationElement": {"required": [], "recommended": ["name", "url"]},
}
ORG_TYPES = {
    "Organization", "Corporation", "LocalBusiness", "Store", "OnlineStore", "OnlineBusiness",
    "NGO", "EducationalOrganization", "MedicalOrganization", "ProfessionalService",
    "AutoDealer", "ElectronicsStore", "FurnitureStore", "HardwareStore", "HomeGoodsStore",
    "ClothingStore", "Restaurant", "Hotel", "TravelAgency", "RealEstateAgent", "LegalService",
    "FinancialService", "HealthAndBeautyBusiness", "HomeAndConstructionBusiness",
}
WEBPAGE_TYPES = {
    "WebPage", "AboutPage", "ContactPage", "CollectionPage", "ItemPage", "ProfilePage",
    "CheckoutPage", "SearchResultsPage", "QAPage", "FAQPage", "MedicalWebPage", "RealEstateListing",
}
ARTICLE_TYPES = {"Article", "BlogPosting", "NewsArticle", "TechArticle", "Report"}


# ---------------------------------------------------------------------------
# URL helpers
# ---------------------------------------------------------------------------
def strip_www(host: str) -> str:
    host = (host or "").lower()
    return host[4:] if host.startswith("www.") else host


def normalize_url(url: str) -> str:
    """Drop the fragment and lowercase scheme and host; keep path and query as-is."""
    url, _ = urldefrag(url.strip())
    p = urlparse(url)
    netloc = (p.hostname or "").lower()
    if p.port and not ((p.scheme == "http" and p.port == 80) or (p.scheme == "https" and p.port == 443)):
        netloc = f"{netloc}:{p.port}"
    path = p.path or "/"
    return p._replace(scheme=p.scheme.lower(), netloc=netloc, path=path).geturl()


def is_internal(url: str, site_host: str) -> bool:
    return strip_www(urlparse(url).hostname or "") == strip_www(site_host)


def is_page_candidate(url: str) -> bool:
    p = urlparse(url)
    return p.scheme in ("http", "https") and not _NON_HTML_EXT.search(p.path or "")


# ---------------------------------------------------------------------------
# Per-page extraction (pure; no network)
# ---------------------------------------------------------------------------
def _zone(tag) -> str:
    for parent in tag.parents:
        name = getattr(parent, "name", None)
        if name in _ZONE_TAGS:
            return name
        if name and parent.get("role") in ("navigation", "banner", "contentinfo"):
            return {"navigation": "nav", "banner": "header", "contentinfo": "footer"}[parent["role"]]
    return "content"


def _in_chrome(tag) -> bool:
    for parent in tag.parents:
        name = getattr(parent, "name", None)
        if not name:
            continue
        if name in _ZONE_TAGS:
            return True
        cls = " ".join(parent.get("class") or []) + " " + (parent.get("id") or "")
        if _CHROME_CLASS.search(cls):
            return True
    return False


def document_base(soup, final_url: str) -> str:
    """URL that relative links resolve against: ``<base href>`` when present.

    OpenCart themes write ``<base href="https://site/">`` and relative
    ``href="news/"`` links; resolving them against the page URL invents
    /diagnostika/news/ and /brands/my-account/ (autoparts.example).
    """
    base = soup.find("base", href=True)
    href = (base.get("href") or "").strip() if base else ""
    if not href:
        return final_url
    resolved = urljoin(final_url, href)
    return resolved if urlparse(resolved).scheme in ("http", "https") else final_url


# Lazy loaders keep the real file in a data attribute and a placeholder in src.
_LAZY_SRC_ATTRS = ("data-src", "data-lazy-src", "data-original", "data-lazy")


_TRACKER_IMG = re.compile(r"(?i)facebook\.com/tr\b|google-analytics\.com/|doubleclick\.net/|"
                          r"mc\.yandex\.\w+/watch|bat\.bing\.com/|googleadservices\.com/")


def image_url(img, base: str) -> Optional[str]:
    """Absolute URL of the file an ``<img>`` actually shows, or None.

    Tracking pixels are not images of the site: the Facebook pixel's
    ``<noscript><img>`` counted as a legacy GIF in 3.19 (autoparts.example).
    """
    if str(img.get("width") or "").strip() in ("0", "1") and str(img.get("height") or "").strip() in ("0", "1"):
        return None
    for attr in _LAZY_SRC_ATTRS + ("src",):
        val = (img.get(attr) or "").strip()
        if val and not val.startswith("data:"):
            url = urljoin(base, val)
            return None if _TRACKER_IMG.search(url) else url
    return None


def _count(pattern: re.Pattern, text: str) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for m in pattern.finditer(text):
        out[m.group(1)] += 1
    return dict(out)


def analytics_facts(html: str) -> dict:
    gtm = _count(_GTM_SNIPPET, html)
    for k, v in _count(_GTM_SRC, html).items():
        gtm[k] = gtm.get(k, 0) + v
    return {
        "gtm": gtm,
        "gtm_noscript": _count(_GTM_NOSCRIPT, html),
        "gtag_js": _count(_GTAG_SRC, html),
        "gtag_config": _count(_GTAG_CONFIG, html),
        "analytics_js_loads": len(_ANALYTICS_JS.findall(html)),
        "ua_create": _count(_UA_CREATE, html),
        "yandex_metrica_loads": len(_YM_TAG.findall(html)),
        "yandex_metrica_init": _count(_YM_INIT, html),
    }


def analytics_duplicates(a: dict) -> list[str]:
    """IDs loaded or configured more than once on one page."""
    dups = []
    for key, label in (("gtm", "GTM container"), ("gtag_js", "gtag.js"),
                       ("gtag_config", "gtag config"), ("ua_create", "analytics.js create"),
                       ("yandex_metrica_init", "Yandex Metrica init")):
        for ident, n in (a.get(key) or {}).items():
            if n > 1:
                dups.append(f"{label} {ident} x{n}")
    if a.get("analytics_js_loads", 0) > 1:
        dups.append(f"analytics.js loaded x{a['analytics_js_loads']}")
    if a.get("yandex_metrica_loads", 0) > 1:
        dups.append(f"Yandex Metrica tag.js loaded x{a['yandex_metrica_loads']}")
    return dups


def has_google_analytics(a: dict) -> bool:
    return bool(a.get("gtm") or a.get("gtag_js") or a.get("gtag_config")
                or a.get("analytics_js_loads") or a.get("ua_create"))


def _types_of(node: dict) -> list[str]:
    t = node.get("@type")
    types = t if isinstance(t, list) else [t]
    return [x.rsplit("/", 1)[-1] for x in types if isinstance(x, str)]


def _present(node: dict, key: str) -> bool:
    v = node.get(key)
    return v not in (None, "", [], {})


def _walk_typed(node, out: list) -> None:
    if isinstance(node, dict):
        if "@type" in node:
            out.append(node)
        for v in node.values():
            _walk_typed(v, out)
    elif isinstance(node, list):
        for v in node:
            _walk_typed(v, out)


def validate_schema_node(node: dict) -> list[str]:
    issues = []
    for t in _types_of(node):
        rule = SCHEMA_RULES.get("Organization" if t in ORG_TYPES and t not in SCHEMA_RULES else t)
        if not rule:
            continue
        for key in rule.get("required", []):
            if not _present(node, key):
                issues.append(f"{t}: missing required '{key}'")
        for group in rule.get("one_of", []):
            if not any(_present(node, k) for k in group):
                issues.append(f"{t}: needs one of {', '.join(group)}")
        for key in rule.get("recommended", []):
            if not _present(node, key):
                issues.append(f"{t}: missing recommended '{key}'")
        if t == "BreadcrumbList" and isinstance(node.get("itemListElement"), list):
            positions = []
            for i, item in enumerate(node["itemListElement"], 1):
                if not isinstance(item, dict):
                    continue
                positions.append(item.get("position"))
                inner = item.get("item")
                name = item.get("name") or (inner.get("name") if isinstance(inner, dict) else None)
                if not name:
                    issues.append(f"BreadcrumbList: item {i} has no name")
                last = i == len(node["itemListElement"])
                if not item.get("item") and not last:
                    issues.append(f"BreadcrumbList: item {i} has no 'item' URL")
            try:
                if [int(p) for p in positions] != list(range(1, len(positions) + 1)):
                    issues.append("BreadcrumbList: positions are not 1..n")
            except (TypeError, ValueError):
                issues.append("BreadcrumbList: non-numeric position")
    return issues


def schema_facts(soup) -> dict:
    nodes: list[dict] = []
    parse_errors: list[str] = []
    blocks = soup.find_all("script", type=re.compile(r"(?i)application/ld\+json"))
    for i, script in enumerate(blocks, 1):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        try:
            _walk_typed(json.loads(raw), nodes)
        except (json.JSONDecodeError, RecursionError) as exc:
            parse_errors.append(f"block {i}: {type(exc).__name__}: {str(exc)[:120]}")
    types: set[str] = set()
    issues: list[str] = []
    search_action = None
    itemlist_items = 0
    person_authors = 0
    for node in nodes:
        node_types = _types_of(node)
        types.update(node_types)
        issues.extend(validate_schema_node(node))
        if "SearchAction" in node_types:
            target = node.get("target")
            if isinstance(target, dict):
                target = target.get("urlTemplate")
            search_action = {"target": target, "query_input": node.get("query-input")}
        if "ItemList" in node_types and isinstance(node.get("itemListElement"), list):
            itemlist_items = max(itemlist_items, len(node["itemListElement"]))
        author = node.get("author")
        if set(node_types) & ARTICLE_TYPES and author:
            authors = author if isinstance(author, list) else [author]
            person_authors += sum(1 for a in authors if isinstance(a, dict) and "Person" in _types_of(a))
    microdata = sorted({(t.get("itemtype") or "").rstrip("/").rsplit("/", 1)[-1]
                        for t in soup.find_all(attrs={"itemtype": True})} - {""})
    rdfa = sorted({t.get("typeof") for t in soup.find_all(attrs={"typeof": True})} - {None, ""})
    return {
        "json_ld_blocks": len(blocks),
        "types": sorted(types | set(microdata)),
        "json_ld_types": sorted(types),
        "microdata_types": microdata,
        "rdfa_types": rdfa,
        "issues": sorted(set(issues)),
        "parse_errors": parse_errors,
        "search_action": search_action,
        "itemlist_items": itemlist_items,
        "article_person_authors": person_authors,
    }


def extract_facts(html: str, url: str, final_url: str) -> dict:
    """Reduce fetched HTML to the facts the checklist needs. Pure function."""
    record = empty_record(url)
    record["final_url"] = final_url
    fill_record(record, html)
    soup = BeautifulSoup(html, _HTML_PARSER)
    site_host = urlparse(final_url).hostname or ""
    https = final_url.startswith("https://")
    base = document_base(soup, final_url)

    def meta_content(**attrs) -> Optional[str]:
        tag = soup.find("meta", attrs=attrs)
        return (tag.get("content") or "").strip() if tag else None

    og = {m.get("property").lower(): (m.get("content") or "").strip()
          for m in soup.find_all("meta", property=re.compile(r"(?i)^og:"))}
    twitter = {m.get("name").lower(): (m.get("content") or "").strip()
               for m in soup.find_all("meta", attrs={"name": re.compile(r"(?i)^twitter:")})}
    hreflang = [{"lang": link.get("hreflang"), "href": urljoin(base, link.get("href") or "")}
                for link in soup.find_all("link", hreflang=True)]
    canonicals = soup.find_all("link", rel=lambda v: v and "canonical" in (
        v if isinstance(v, list) else [v]))
    favicons = [urljoin(base, link.get("href") or "") for link in soup.find_all(
        "link", rel=lambda v: v and "icon" in " ".join(v if isinstance(v, list) else [v]).lower())
        if link.get("href")]

    # Links
    internal: dict[tuple, dict] = {}
    external: list[dict] = []
    spam: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:", "viber:", "skype:")):
            continue
        target = urljoin(base, href)
        # Cloudflare email obfuscation: the href is rewritten to a mailto by JS
        # and 404s for any client that does not run it (shop-two.example footer).
        if urlparse(target).scheme not in ("http", "https") or "/cdn-cgi/l/email-protection" in target:
            continue
        target = normalize_url(target)
        zone = _zone(a)
        text = normalize_space(a.get_text(" "))[:100]
        rel = [r.lower() for r in (a.get("rel") or [])]
        if is_internal(target, site_host):
            internal.setdefault((target, zone), {"href": target, "zone": zone})
        else:
            external.append({"href": target, "text": text, "zone": zone,
                             "nofollow": bool({"nofollow", "sponsored", "ugc"} & set(rel))})
            if _SPAM_PAT.search(text) or _SPAM_PAT.search(target):
                spam.append(target)

    # Images
    imgs = soup.find_all("img")
    img_src = [u for u in (image_url(i, base) for i in imgs) if u]
    alts = [i.get("alt") for i in imgs]
    images = {
        "count": len(imgs),
        "missing_alt": sum(1 for a in alts if a is None),
        "empty_alt": sum(1 for a in alts if a is not None and not a.strip()),
        "with_title": sum(1 for i in imgs if (i.get("title") or "").strip()),
        "with_srcset": sum(1 for i in imgs if i.get("srcset") or i.get("data-srcset")),
        "in_picture": sum(1 for i in imgs if i.parent is not None and i.parent.name == "picture"),
        "legacy_format": sum(1 for s in img_src if _LEGACY_IMG.search(s)),
        "alt_samples": [a.strip()[:80] for a in alts if a and a.strip()][:15],
        "srcs": img_src[:40],
    }

    # Mixed content: active and passive subresources over http on an https page.
    mixed = []
    if https:
        for tag, attr in (("img", "src"), ("script", "src"), ("iframe", "src"), ("video", "src"),
                          ("audio", "src"), ("source", "src"), ("embed", "src"), ("object", "data"),
                          ("form", "action")):
            for t in soup.find_all(tag):
                val = (t.get(attr) or "").strip()
                if val.lower().startswith("http://"):
                    mixed.append(f"<{tag}> {val[:200]}")
        for link in soup.find_all("link", href=True):
            rel = " ".join(link.get("rel") or []).lower()
            if ("stylesheet" in rel or "icon" in rel or "preload" in rel) and \
                    link["href"].lower().startswith("http://"):
                mixed.append(f"<link {rel}> {link['href'][:200]}")

    # Headings inside site chrome (menus, footers, sidebars).
    chrome_headings = []
    for h in soup.find_all(["h2", "h3", "h4", "h5", "h6"]):
        text = normalize_space(h.get_text(" "))
        if len(_WORD.findall(text)) and len(text) > 1 and _in_chrome(h):
            chrome_headings.append(f"{h.name}: {text[:80]}")

    # Forms, search, CAPTCHA.
    forms = soup.find_all("form")
    search_form = None
    for f in forms:
        for inp in f.find_all("input"):
            name = (inp.get("name") or "").lower()
            if (inp.get("type") or "").lower() == "search" or name in _SEARCH_INPUT_NAMES:
                search_form = {"action": urljoin(base, f.get("action") or final_url),
                               "method": (f.get("method") or "get").lower(), "input": inp.get("name")}
                break
        if search_form:
            break
    user_forms = sum(1 for f in forms if f.find(["textarea"]) or f.find(
        "input", type=re.compile(r"(?i)^(email|tel|password)$")))
    captcha = sorted(k for k, pat in _CAPTCHA_PATS.items() if pat.search(html))

    viewports = viewport_facts([(m.get("content") or "").strip() for m in soup.find_all(
        "meta", attrs={"name": re.compile(r"(?i)^viewport$")})])
    pasted = pasted_markup_facts(html, soup)

    # Visible text for placeholder detection and a raw word count.
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    hidden_inline = []
    for el in soup.find_all(style=_HIDDEN_STYLE):
        text = normalize_space(el.get_text(" "))
        if len(_WORD.findall(text)) >= 15:
            hidden_inline.append({"tag": el.name, "zone": _zone(el),
                                  "class": " ".join(el.get("class") or [])[:60], "text": text[:120]})
    visible = normalize_space(soup.get_text(" "))
    dev = sorted({m.group(0).lower() for m in _DEV_PAT.finditer(visible)})

    scripts = [urljoin(base, s["src"]) for s in BeautifulSoup(html, _HTML_PARSER).find_all(
        "script", src=True)][:20]
    styles = [urljoin(base, link["href"]) for link in BeautifulSoup(html, _HTML_PARSER).find_all(
        "link", href=True) if "stylesheet" in " ".join(link.get("rel") or []).lower()][:20]

    analytics = analytics_facts(html)
    return {
        "title": record["title"],
        "meta_description": record["meta_description"],
        "meta_robots": record["meta_robots"],
        "canonical": urljoin(base, record["canonical"]) if record["canonical"] else None,
        "canonical_raw": record["canonical"],
        "canonical_count": len(canonicals),
        "canonical_is_self": record["canonical_is_self"],
        "lang": record["lang"],
        "hreflang": hreflang,
        "open_graph": og,
        "twitter": twitter,
        "viewport": meta_content(name="viewport"),
        "viewports": viewports,
        "pasted_markup": pasted,
        "favicons": favicons,
        "page_type": record["page_type"],
        "h1": record["h1"],
        "copy_words": record["copy_words"],
        "copy_hash": record["copy_hash"],
        "main_copy": record["main_copy"][:3000],
        "faq_words": record["faq_words"],
        "item_count": record["item_count"],
        "pagination_pages": record["pagination_pages"],
        "chrome_headings": chrome_headings[:30],
        "dev_markers": dev,
        "hidden_inline": hidden_inline[:10],
        "raw_words": len(_WORD.findall(visible)),
        "html_bytes": len(html.encode("utf-8", "replace")),
        "analytics": analytics,
        "analytics_duplicates": analytics_duplicates(analytics),
        "schema": schema_facts(BeautifulSoup(html, _HTML_PARSER)),
        "internal_links": list(internal.values()),
        "external_links": external[:200],
        "spam_links": spam[:10],
        "images": images,
        "mixed_content": mixed[:20],
        "forms": len(forms),
        "user_forms": user_forms,
        "search_form": search_form,
        "captcha": captcha,
        "scripts": scripts,
        "stylesheets": styles,
    }


# ---------------------------------------------------------------------------
# Network workers (module-level so ProcessPoolExecutor can pickle them)
# ---------------------------------------------------------------------------
def fetch_facts(job: tuple) -> dict:
    url, timeout = job
    resp = fetch_page(url, timeout=timeout)
    headers = {k.lower(): v for k, v in (resp.get("headers") or {}).items()}
    facts = {
        "url": url,
        "final_url": normalize_url(resp["url"]) if resp.get("url") else url,
        "status": resp.get("status_code"),
        "redirects": resp.get("redirect_details") or [],
        "error": resp.get("error"),
        "content_type": headers.get("content-type"),
        "x_robots_tag": headers.get("x-robots-tag"),
        "parsed": False,
    }
    html = resp.get("content") or ""
    ctype = (facts["content_type"] or "").lower()
    if facts["error"] or (facts["status"] or 0) >= 400 or not html:
        return facts
    if ctype and "html" not in ctype:
        return facts
    try:
        facts.update(extract_facts(html, url, facts["final_url"]))
        facts["parsed"] = True
    except Exception as exc:  # noqa: BLE001 - one broken page must not stop the crawl
        facts["error"] = f"parse failed: {type(exc).__name__}: {exc}"[:300]
    return facts


def link_status(job: tuple) -> dict:
    """Status of one URL without following redirects: HEAD, GET on 405/501."""
    url, timeout = job
    out = {"url": url, "status": None, "location": None, "error": None}
    try:
        resp = safe_requests_head(url, timeout=timeout, allow_redirects=False,
                                  headers={"User-Agent": "Mozilla/5.0 TechSEO/1.0"})
        status = resp.status_code
        location = resp.headers.get("Location")
        if status in (403, 405, 501):
            r = fetch_page(url, timeout=timeout, follow_redirects=False)
            if r.get("error"):
                raise RuntimeError(r["error"])
            status = r.get("status_code")
            location = {k.lower(): v for k, v in (r.get("headers") or {}).items()}.get("location")
        out["status"] = status
        out["location"] = urljoin(url, location) if location else None
    except Exception as exc:  # noqa: BLE001 - reported in-band
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
    return out


def image_weight(job: tuple) -> dict:
    """File size of one image: Content-Length of a HEAD, else a one-byte
    ranged GET read from Content-Range. Redirects are followed by hand so
    every hop passes the URL safety check."""
    url, timeout = job
    out = {"url": url, "status": None, "bytes": None, "content_type": None, "error": None}
    headers = {"User-Agent": "Mozilla/5.0 TechSEO/1.0"}
    try:
        current = url
        for _ in range(4):
            resp = safe_requests_head(current, timeout=timeout, allow_redirects=False, headers=headers)
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                current = urljoin(current, resp.headers["Location"])
                continue
            break
        status = resp.status_code
        length = resp.headers.get("Content-Length")
        ctype = resp.headers.get("Content-Type")
        if status in (403, 405, 501) or (status == 200 and not length):
            with safe_requests_get(current, timeout=timeout, allow_redirects=False, stream=True,
                                   headers={**headers, "Range": "bytes=0-0"}) as r:
                status = 200 if r.status_code == 206 else r.status_code
                ctype = r.headers.get("Content-Type") or ctype
                total = re.search(r"/(\d+)\s*$", r.headers.get("Content-Range") or "")
                length = total.group(1) if total else (r.headers.get("Content-Length") if r.status_code == 200 else None)
        out["status"] = status
        out["content_type"] = (ctype or "").split(";")[0].strip().lower() or None
        if length and str(length).isdigit():
            out["bytes"] = int(length)
    except Exception as exc:  # noqa: BLE001 - reported in-band
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
    return out


def _run(func, jobs: list, pool) -> list:
    if pool is None:
        return [func(j) for j in jobs]
    return list(pool.map(func, jobs))


def _progress(on: bool, msg: str) -> None:
    if on:
        print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# Crawl
# ---------------------------------------------------------------------------
def crawl(start_url: str, *, max_pages: int = 100, workers: int = 4, timeout: int = 20,
          extra_urls: Iterable[str] = (), robots=None, max_link_checks: int = 300,
          max_external_checks: int = 50, min_per_type: int = 0, topup_pool: Iterable[str] = (),
          max_topup: int = 80, max_image_checks: int = 0, progress: bool = False) -> dict:
    """Crawl one host breadth-first and return pages plus derived analyses.

    ``robots`` is an object with ``allowed(url) -> bool`` (see
    ``site_probes.RobotsRules``); disallowed URLs are recorded, not fetched,
    the way Googlebot would treat them. ``extra_urls`` (a sitemap sample) are
    fetched after the crawl so analytics and meta coverage reach pages the
    link graph did not. ``min_per_type`` then tops up each page type seen
    (and articles, when blog URLs exist) with up to ``max_topup`` more pages
    drawn from uncrawled links and ``topup_pool`` (the full sitemap).
    ``max_image_checks`` image URLs, spread across page types, get a size check.
    """
    start = normalize_url(start_url if "://" in start_url else f"https://{start_url}")
    site_host = urlparse(start).hostname or ""
    depth_of: dict[str, int] = {start: 0}
    pages: dict[str, dict] = {}
    blocked: set[str] = set()
    frontier = [start]
    depth = 0
    pool = ProcessPoolExecutor(max_workers=workers) if workers > 1 else None
    try:
        while frontier and len(pages) < max_pages:
            batch = frontier[: max_pages - len(pages)]
            for url, facts in zip(batch, _run(fetch_facts, [(u, timeout) for u in batch], pool)):
                facts["depth"] = depth_of[url]
                pages[url] = facts
                _progress(progress, f"[crawl {len(pages)}/{max_pages}] d{depth} "
                                    f"{facts.get('status')} {url}")
                if depth == 0 and facts.get("final_url"):
                    site_host = urlparse(facts["final_url"]).hostname or site_host
                    # The start URL is the homepage whatever its markup says; a
                    # homepage carrying Product schema is otherwise typed "product".
                    if facts.get("parsed"):
                        facts["page_type"] = "home"
                if not is_internal(facts.get("final_url") or url, site_host):
                    continue
                for link in facts.get("internal_links", []):
                    target = link["href"]
                    if target in depth_of or not is_page_candidate(target):
                        continue
                    if robots is not None and not robots.allowed(target):
                        blocked.add(target)
                        continue
                    depth_of[target] = depth + 1
            depth += 1
            # Clean URLs first: a faceted catalogue can emit thousands of
            # parameter URLs that would starve the budget of real pages.
            frontier = sorted((u for u, d in depth_of.items() if d == depth and u not in pages),
                              key=lambda u: ("?" in u, len(u)))

        extra = [normalize_url(u) for u in extra_urls]
        extra = [u for u in dict.fromkeys(extra) if u not in pages and is_internal(u, site_host)]
        for url, facts in zip(extra, _run(fetch_facts, [(u, timeout) for u in extra], pool)):
            facts["depth"] = depth_of.get(url)
            facts["from_sitemap_sample"] = True
            pages[url] = facts
            _progress(progress, f"[sitemap sample] {facts.get('status')} {url}")

        topup = _top_up(pages, depth_of, list(topup_pool), site_host, robots, min_per_type,
                        max_topup, timeout, pool, progress) if min_per_type > 0 else None

        link_checks = _check_links(pages, timeout, max_link_checks,
                                   max_external_checks, pool, progress)
        images = _check_images(pages, timeout, max_image_checks, pool, progress) if max_image_checks > 0 else None
    finally:
        if pool is not None:
            pool.shutdown()

    return {
        "start_url": start,
        "site_host": site_host,
        "pages": list(pages.values()),
        "discovered_urls": len(depth_of),
        "uncrawled_discovered": sum(1 for u in depth_of if u not in pages),
        "robots_blocked_urls": sorted(blocked)[:200],
        "robots_blocked_count": len(blocked),
        "depth_of": depth_of,
        "type_topup": topup,
        "image_weights": images,
        **link_checks,
        **analyse(list(pages.values())),
    }


TOPUP_TYPES = ("category", "product", "article", "info", "service")


def _ok(page: dict) -> bool:
    return bool(page.get("parsed")) and page.get("status") == 200 and not page.get("redirects")


def url_shape(url: str) -> tuple:
    """(first path segment, segment count, has query): URLs of one template
    usually share it (/catalog/<cat>/<slug> vs /news/<slug>)."""
    p = urlparse(url)
    segs = [x for x in (p.path or "/").split("/") if x]
    return (segs[0].lower() if segs else "", len(segs), bool(p.query))


def _topup_score(url: str, shapes: Counter) -> int:
    shape = url_shape(url)
    if shape in shapes:
        return 2
    if any(s[1:] == shape[1:] for s in shapes):
        return 1
    return 0


def _top_up(pages: dict, depth_of: dict, pool_urls: list, site_host: str, robots,
            min_per_type: int, max_topup: int, timeout: int, pool, progress: bool) -> dict:
    """Fetch more pages of each under-represented type until it has
    ``min_per_type`` pages or candidates run out.

    A breadth-first crawl of a shop fills its budget with menu categories and
    reaches few products and no blog posts (autoparts.example: 1 of 41 814
    URLs was an article), so per-type checks judged a template from one page.

    First, one URL of every URL shape no fetched page has yet (most frequent
    shapes first) is fetched, so templates the crawl never reached get typed.
    Then each type below ``min_per_type`` is topped up with URLs shaped like
    its pages. Folder names play no part: they differ from site to site.
    """
    fetched = 0
    discovered = [u for u in depth_of if u not in pages]
    sitemap = [u for u in dict.fromkeys(normalize_url(u) for u in pool_urls)
               if u not in pages and is_internal(u, site_host) and is_page_candidate(u)
               and (robots is None or robots.allowed(u))]
    tried: set[str] = set(pages)
    seen_shapes = {url_shape(u) for u, pg in pages.items() if _ok(pg)}
    explore: list[str] = []

    def take(u: str) -> None:
        tried.add(u)
        seen_shapes.add(url_shape(u))
        explore.append(u)

    # 1. The items of every listing: one child link per unseen shape. A blog
    #    index or catalogue section links its own posts / products below it.
    for pg in sorted((p for p in pages.values() if _ok(p) and p.get("page_type") == "category"),
                     key=lambda p: len(p["url"])):
        own = urlparse(pg["url"]).path.rstrip("/") + "/"
        for lk in pg.get("internal_links", []):
            u = lk["href"]
            if (lk.get("zone") == "content" and u not in tried and url_shape(u) not in seen_shapes
                    and urlparse(u).path.startswith(own) and is_page_candidate(u)
                    and (robots is None or robots.allowed(u))):
                take(u)
                break
        if len(explore) >= 15:
            break
    # 2. The most frequent URL shapes nothing fetched has yet.
    by_shape: dict[tuple, list] = defaultdict(list)
    for u in discovered + sitemap:
        if u not in tried:
            by_shape[url_shape(u)].append(u)
    unseen = sorted((sh for sh in by_shape if sh not in seen_shapes and sh[0]),
                    key=lambda sh: (-len(by_shape[sh]), sh))
    for sh in unseen[: max(0, 25 - len(explore))]:
        take(sorted(by_shape[sh], key=lambda x: (x not in depth_of, len(x)))[0])
    explore = explore[:max_topup]
    for url, facts in zip(explore, _run(fetch_facts, [(u, timeout) for u in explore], pool)):
        facts["depth"] = depth_of.get(url)
        facts["from_type_topup"] = True
        facts["from_sitemap_topup"] = url not in depth_of
        pages[url] = facts
        fetched += 1
        _progress(progress, f"[type explore] {facts.get('status')} {facts.get('page_type')} {url}")
    for _ in range(4):
        typed: dict[str, list] = defaultdict(list)
        for pg in pages.values():
            if _ok(pg):
                typed[pg.get("page_type")].append(pg["url"])
        need = {t: min_per_type - len(typed[t]) for t in TOPUP_TYPES
                if 0 < len(typed[t]) < min_per_type}
        budget = max_topup - fetched
        if not need or budget <= 0:
            break
        batch: list[str] = []
        for t, n in need.items():
            shapes = Counter(url_shape(u) for u in typed[t])
            scored = [(_topup_score(u, shapes), u in depth_of, u) for u in discovered + sitemap
                      if u not in tried]
            picks = sorted((x for x in scored if x[0] > 0), key=lambda x: (-x[0], not x[1], len(x[2])))
            for _, _, u in picks[: n * 2]:
                if u not in tried and len(batch) < budget:
                    tried.add(u)
                    batch.append(u)
        if not batch:
            break
        for url, facts in zip(batch, _run(fetch_facts, [(u, timeout) for u in batch], pool)):
            facts["depth"] = depth_of.get(url)
            facts["from_type_topup"] = True
            facts["from_sitemap_topup"] = url not in depth_of
            pages[url] = facts
            fetched += 1
            _progress(progress, f"[type top-up] {facts.get('status')} {facts.get('page_type')} {url}")
    counts = Counter(pg.get("page_type") for pg in pages.values() if _ok(pg))
    return {"min_per_type": min_per_type, "fetched": fetched, "budget": max_topup,
            "pages_by_type": dict(counts),
            "short_types": {t: counts[t] for t in TOPUP_TYPES if 0 < counts[t] < min_per_type}}


def _check_images(pages: dict, timeout: int, max_checks: int, pool, progress: bool) -> dict:
    """Size-check up to ``max_checks`` distinct image URLs, taken round-robin
    across page types and pages so no template is left out."""
    by_type: dict[str, list] = defaultdict(list)
    source: dict[str, dict] = {}
    for pg in pages.values():
        if not _ok(pg):
            continue
        for src in pg.get("images", {}).get("srcs", []):
            if src not in source and urlparse(src).scheme in ("http", "https"):
                source[src] = {"page": pg["url"], "page_type": pg.get("page_type")}
                by_type[pg.get("page_type")].append(src)
    queues = [list(v) for v in by_type.values()]
    picked: list[str] = []
    while len(picked) < max_checks and any(queues):
        for q in queues:
            if q and len(picked) < max_checks:
                picked.append(q.pop(0))
    _progress(progress, f"[images] size check of {len(picked)} of {len(source)} image URLs")
    results = [{**r, **source[r["url"]]} for r in _run(image_weight, [(u, timeout) for u in picked], pool)]
    return {"images_found": len(source), "checked": len(results), "results": results}


def _check_links(pages: dict, timeout: int, max_checks: int,
                 max_external: int, pool, progress: bool) -> dict:
    sources: dict[str, list] = defaultdict(list)
    ext_sources: dict[str, list] = defaultdict(list)
    for page in pages.values():
        for link in page.get("internal_links", []):
            sources[link["href"]].append((page["url"], link["zone"]))
        for link in page.get("external_links", []):
            ext_sources[link["href"]].append((page["url"], link["zone"]))

    known: dict[str, dict] = {}
    for url, page in pages.items():
        status = page.get("status")
        if page.get("redirects"):
            status = page["redirects"][0]["status_code"]
        known[url] = {"url": url, "status": status, "location": page.get("final_url")
                      if page.get("redirects") else None, "error": page.get("error")}
    unknown = [u for u in sources if u not in known][:max_checks]
    _progress(progress, f"[links] checking {len(unknown)} uncrawled internal targets")
    for res in _run(link_status, [(u, timeout) for u in unknown], pool):
        known[res["url"]] = res
    ext_urls = list(ext_sources)[:max_external]
    _progress(progress, f"[links] checking {len(ext_urls)} external targets")
    ext_results = _run(link_status, [(u, timeout) for u in ext_urls], pool)

    def bucket(results: Iterable[dict], src: dict) -> dict:
        broken, redirected, errors = [], [], []
        for r in results:
            entry = {"url": r["url"], "status": r["status"], "location": r.get("location"),
                     "sources": [{"page": p, "zone": z} for p, z in src.get(r["url"], [])[:5]],
                     "source_count": len(src.get(r["url"], []))}
            if r.get("error") and r["status"] is None:
                entry["error"] = r["error"]
                errors.append(entry)
            elif r["status"] and r["status"] >= 400:
                broken.append(entry)
            elif r["status"] and 300 <= r["status"] < 400:
                redirected.append(entry)
        return {"broken": broken, "redirected": redirected, "errors": errors}

    internal = bucket((known[u] for u in sources if u in known), sources)
    external = bucket(ext_results, ext_sources)
    return {
        "internal_link_targets": len(sources),
        "internal_link_targets_checked": sum(1 for u in sources if u in known),
        "internal_links": internal,
        "external_link_targets": len(ext_sources),
        "external_link_targets_checked": len(ext_urls),
        "external_links": external,
        "inlinks": {u: len({p for p, _ in s}) for u, s in sources.items()},
    }


def _indexable(page: dict) -> bool:
    robots = f"{page.get('meta_robots') or ''} {page.get('x_robots_tag') or ''}".lower()
    return (page.get("parsed") and page.get("status") == 200 and not page.get("redirects")
            and "noindex" not in robots and page.get("canonical_is_self") is not False)


def analyse(pages: list[dict]) -> dict:
    """Duplicate titles / descriptions / copy among indexable pages."""
    indexable = [p for p in pages if _indexable(p)]
    by_title: dict[str, list] = defaultdict(list)
    by_desc: dict[str, list] = defaultdict(list)
    by_copy: dict[str, list] = defaultdict(list)
    for p in indexable:
        if p.get("title"):
            by_title[p["title"].strip().lower()].append(p["url"])
        if p.get("meta_description"):
            by_desc[p["meta_description"].strip().lower()].append(p["url"])
        if p.get("copy_words", 0) >= 30 and p.get("copy_hash"):
            by_copy[p["copy_hash"]].append(p["url"])

    def groups(d: dict) -> list:
        return sorted(([k, v] for k, v in d.items() if len(v) > 1), key=lambda g: -len(g[1]))

    near = []
    candidates = [(p["url"], shingles(p.get("main_copy") or "")) for p in indexable
                  if p.get("copy_words", 0) >= 50]
    for i in range(len(candidates)):
        for j in range(i + 1, len(candidates)):
            score = jaccard(candidates[i][1], candidates[j][1])
            if score >= 0.8:
                near.append({"a": candidates[i][0], "b": candidates[j][0], "jaccard": round(score, 2)})
    near.sort(key=lambda x: -x["jaccard"])
    return {
        "indexable_pages": len(indexable),
        "duplicate_titles": groups(by_title)[:30],
        "duplicate_descriptions": groups(by_desc)[:30],
        "duplicate_copy": [g[1] for g in groups(by_copy)][:30],
        "near_duplicate_copy": near[:30],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Breadth-first site crawl with checklist facts (JSON)")
    ap.add_argument("url", help="Start URL (usually the homepage)")
    ap.add_argument("--max-pages", type=int, default=100)
    ap.add_argument("--workers", type=int, default=4, help="Parallel fetch processes")
    ap.add_argument("--timeout", type=int, default=20)
    ap.add_argument("--max-link-checks", type=int, default=300)
    ap.add_argument("--max-external-checks", type=int, default=50)
    ap.add_argument("--out", help="Write JSON here")
    args = ap.parse_args()
    result = crawl(args.url, max_pages=args.max_pages, workers=args.workers, timeout=args.timeout,
                   max_link_checks=args.max_link_checks,
                   max_external_checks=args.max_external_checks, progress=True)
    if not result["pages"] or not result["pages"][0].get("parsed"):
        print(f"Error: start URL could not be fetched: {result['pages'][0].get('error') if result['pages'] else ''}",
              file=sys.stderr)
        return 1
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"Result written to {args.out}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Shared page-corpus builder for list-driven SEO analysis.

Both ``cannibal_scan.py`` and ``content_audit.py`` start from the same input:
a plain-text file holding one URL per line. This module owns everything they
share -- reading the list, fetching concurrently through the SSRF-safe
fetcher, and reducing each response to a normalized ``PageRecord``.

The record deliberately separates three kinds of text that generic parsers
conflate:

``main_copy``
    Editorial prose written for the page (category intro, buying guide,
    article body). Link-dense navigation, listing cards, and footers are
    stripped. This is what content quality must be judged on -- the raw
    ``word_count`` from ``parse_html.py`` counts menu items and product
    names, which is why a 183-word category page can report 900 words.

``items``
    Listing entries (products, posts, services) with name and href. Two
    pages that render the same item set are duplicates regardless of how
    different their titles read, so this is the strongest cannibalization
    signal available without SERP data.

``review_copy``
    Customer reviews and testimonials. Written by visitors, not for the
    page, and often in another language or about another service, so they
    are measured separately instead of padding ``main_copy``.

``headings``
    Document-order ``(level, text)`` pairs. Order matters: a sidebar ``h3``
    emitted before the ``h1`` is invisible to a parser that only collects
    per-level lists.

Usage:
    python3 scripts/page_corpus.py urls.txt --json
    python3 scripts/page_corpus.py urls.txt --cache-dir .cache --workers 8

Exit codes: 0 = corpus built (per-page errors are reported in-band),
1 = input file unusable or every fetch failed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from typing import Iterable, Optional
from urllib.parse import urljoin

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from fetch_page import fetch_page  # noqa: E402

try:
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover - dependency surfaced by runtime doctor
    print("Error: beautifulsoup4 is required. Run /tech-seo setup.", file=sys.stderr)
    raise

_HTML_PARSER = "html.parser"

# Containers that never hold editorial prose.
_BOILERPLATE_TAGS = ("script", "style", "noscript", "template", "svg",
                     "nav", "header", "footer", "aside", "form", "iframe")

# Class/id fragments that mark chrome or listing scaffolding.
_CHROME_PAT = re.compile(
    r"(?i)(^|[-_\s])(nav|menu|breadcrumb|sidebar|widget|footer|header|cart|basket"
    r"|login|search|filter|facet|sort|pagination|pager|cookie|popup|modal|banner"
    r"|social|share|subscribe|newsletter|compare|wishlist|copyright)([-_\s]|$)"
)
_ITEM_PAT = re.compile(
    r"(?i)(^|[-_\s])(product-thumb|product-item|product-card|product-layout|product-grid"
    r"|catalog-item|goods-item|item-card|post-card|entry-card|card-product"
    r"|type-product)([-_\s]|$)"
)
# Merchandising widgets that list *other* pages' products: related items,
# upsells, "recently viewed", carousels. Cards inside them are not the page's
# inventory. Counting them made every product page on a WooCommerce shop look
# like a 10-item category sharing a "listing" with every other product page.
_WIDGET_PAT = re.compile(
    r"(?i)(^|[-_\s])(related|upsells?|cross-sells?|crosssell|similar|recommend\w*"
    r"|recently|viewed|also-bought|swiper|slick|owl|carousel|slider)([-_\s]|$)"
)
# CMS body classes / JSON-LD types that state the template outright. They beat
# any heuristic built on link counts or prices.
_PRODUCT_BODY_PAT = re.compile(r"(?i)(^|\s)(single-product|product-template-default)(\s|$)")
_LISTING_BODY_PAT = re.compile(
    r"(?i)(^|\s)(tax-product_cat|tax-product_tag|post-type-archive-product"
    r"|woocommerce-shop|archive|category|blog)(\s|$)")
_ARTICLE_BODY_PAT = re.compile(r"(?i)(^|\s)(single-post|single-format-standard)(\s|$)")
# /page/2/ (WordPress), /page-2 (OpenCart SEO URL modules: autoparts.example/jet/page-2),
# ?page=2, ?PAGEN_1=2 (Bitrix).
_PAGINATION_PAT = re.compile(r"(?:/page[/-]|[?&](?:page|p|paged|PAGEN_\d+)=)(\d+)(?!\w)")
# Page type comes from what the page declares and how it links, never from
# folder names: a blog lives under /news/, /blog/, /journal/ or /stati/
# depending on the site.
_ARTICLE_TYPES = {"Article", "BlogPosting", "NewsArticle"}
_ARTICLE_SCHEMA_PAT = re.compile(r'(?i)"@type"\s*:\s*"(?:Article|BlogPosting|NewsArticle)"')
_ARTICLE_ITEMTYPE_PAT = re.compile(r"(?i)schema\.org/(?:Article|BlogPosting|NewsArticle)/?$")
# Distinct pages one or more levels below its own path that a page links to
# from its content before it counts as a section index (a listing).
HUB_CHILD_LINKS = 8
_COPY_PAT = re.compile(
    r"(?i)(^|[-_\s])(description|desc|content|article|entry-content|post-content"
    r"|seo-text|seotext|text-block|category-text|full-text|main-text)([-_\s]|$)"
)

# "Показано с 1 по 25 из 59", "Showing 1 to 25 of 59", "Знайдено 59 товарів"
_DECLARED_COUNT_PATS = (
    re.compile(r"(?i)показано\s+с\s+\d+\s+по\s+\d+\s+из\s+(\d+)"),
    re.compile(r"(?i)показано\s+з\s+\d+\s+по\s+\d+\s+з\s+(\d+)"),
    re.compile(r"(?i)showing\s+\d+\s+to\s+\d+\s+of\s+(\d+)"),
    re.compile(r"(?i)(?:знайдено|найдено)\s+(\d+)\s+товар"),
    re.compile(r"(?i)(\d+)\s+(?:товар\w*|products?|items?)\s+(?:найдено|found|в категории)"),
)

_FAQ_CLASS_PAT = re.compile(r"(?i)(^|[-_\s])(faq|questions?|accordion)([-_\s]|$)")
_FAQ_HEADING_PAT = re.compile(
    r"(?i)(часто\s+задаваемые|часті\s+запитання|частые\s+вопросы"
    r"|frequently\s+asked|\bF\.?A\.?Q\.?\b|вопрос\w*\s+и\s+ответ)")

# Review / testimonial blocks. Reviews are user-generated copy: a service page
# with a 150-word description and a 400-word testimonial slider is still thin.
_REVIEW_CLASS_PAT = re.compile(
    r"(?i)(^|[-_\s])(reviews?|testimonials?|otzyv\w*|otziv\w*|vidguk\w*|vidhuk\w*"
    r"|feedbacks?)([-_\s]|$)")
_REVIEW_HEADING_PAT = re.compile(
    r"(?i)^\s*(отзыв\w*|відгук\w*|reviews?|testimonials?|customer\s+reviews"
    r"|что\s+(говорят|пишут)\s+(о|про)\s+нас|що\s+(говорять|пишуть)\s+про\s+нас"
    r"|what\s+(our\s+)?(clients|customers|patients)\s+say)")

# URL segments that name a service section: /services/<slug>, /uslugi/<slug>,
# /poslugy/<slug>, optionally with a language suffix (/services-ua/<slug>).
_SERVICE_PATH_PAT = re.compile(
    r"(?i)(^|/)(services?|uslug[aiy]?|usluhy|poslug[aiy]?|posluh[aiy]?)(-[a-z]{2})?/[^/]+")
_SERVICE_SCHEMA_PAT = re.compile(
    r'(?i)"@type"\s*:\s*"(Service|MedicalProcedure|MedicalTherapy|ProfessionalService)"')

_WORD_RE = re.compile(r"[0-9A-Za-zЀ-ӿ’'-]+")


def tokenize(text: str) -> list[str]:
    """Lowercase word tokens, Cyrillic-aware."""
    return [t.lower() for t in _WORD_RE.findall(text or "")]


# Zero-width characters are not whitespace to ``\s``, so builders that pad
# empty blocks with U+200D (Webflow does) leave them glued to the copy: the
# last sentence then "ends" in U+200D and an empty heading reads as non-empty.
_INVISIBLE_RE = re.compile("[\u200b\u200c\u200d\u2060\ufeff]")


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", _INVISIBLE_RE.sub("", text or "")).strip()


def shingles(text: str, size: int = 5) -> set[str]:
    """Word n-grams used for near-duplicate comparison.

    Shingles beat token-set overlap here because two category texts about
    the same product family share almost all vocabulary; what separates a
    rewrite from a copy-paste is whether the *sequences* match.
    """
    toks = tokenize(text)
    if len(toks) < size:
        return {" ".join(toks)} if toks else set()
    return {" ".join(toks[i:i + size]) for i in range(len(toks) - size + 1)}


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def containment(a: set, b: set) -> float:
    """|A n B| / min(|A|,|B|) -- catches subset relationships Jaccard hides."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def read_url_list(path: str) -> list[str]:
    """Read a URL-per-line file. Blank lines and ``#`` comments are ignored.

    Also tolerates CSV/TSV exports by taking the first whitespace- or
    comma-separated field, and de-duplicates while preserving order.
    """
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        raw = fh.read()

    seen: set[str] = set()
    urls: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        field = re.split(r"[\s,;]", line, maxsplit=1)[0].strip().strip('"\'')
        if not field or field.lower() in {"url", "urls", "address", "loc"}:
            continue
        if "://" not in field:
            if not re.match(r"^[A-Za-z0-9.-]+\.[A-Za-z]{2,}", field):
                continue
            field = f"https://{field}"
        if field not in seen:
            seen.add(field)
            urls.append(field)
    return urls


def _attr_blob(tag) -> str:
    """Class + id of a tag, tolerant of tags already detached from the tree."""
    attrs = getattr(tag, "attrs", None)
    if not attrs:
        return ""
    cls = attrs.get("class") or []
    if isinstance(cls, str):
        cls = [cls]
    return " ".join(list(cls) + [attrs.get("id") or ""])


def _link_density(tag) -> float:
    text = len(normalize_space(tag.get_text(" ")))
    if text == 0:
        return 1.0
    link_text = sum(len(normalize_space(a.get_text(" "))) for a in tag.find_all("a"))
    return min(1.0, link_text / text)


def _extract_headings(soup) -> list[dict]:
    out = []
    for tag in soup.find_all(re.compile(r"^h[1-6]$")):
        text = normalize_space(tag.get_text(" "))
        if text:
            out.append({"level": int(tag.name[1]), "text": text})
    return out


def _in_widget(tag) -> bool:
    """True when the tag sits inside a related/upsell/carousel widget."""
    return tag.find_parent(lambda t: bool(_WIDGET_PAT.search(_attr_blob(t) or ""))) is not None


def _card_name(card, link) -> str:
    """Product name of a listing card.

    Many themes wrap only the image (plus a price badge) in the first link, so
    its text is "Ціна: 108414 грн" -- a price, not a name. The image alt and
    the card's own heading identify the item; anchor text is the last resort.
    """
    title = normalize_space(link.get("title") or "")
    if title:
        return title
    img = link.find("img", alt=True) or card.find("img", alt=True)
    if img and normalize_space(img.get("alt")):
        return normalize_space(img.get("alt"))
    heading = card.find(re.compile(r"^h[1-6]$")) or card.find(
        class_=re.compile(r"(?i)(title|name)"))
    if heading and normalize_space(heading.get_text(" ")):
        return normalize_space(heading.get_text(" "))
    return normalize_space(link.get_text(" "))


def _structural_page_type(soup) -> Optional[str]:
    """Page template as declared by the CMS, or None when nothing says.

    WordPress/WooCommerce put the template in ``<body class>``; most other
    platforms ship a JSON-LD ``Product``. Both are more reliable than counting
    links next to prices, which a "latest products" block on every product
    page defeats.
    """
    body = soup.find("body")
    body_cls = " ".join(body.get("class") or []) if body else ""
    if _PRODUCT_BODY_PAT.search(body_cls):
        return "product"
    if _ARTICLE_BODY_PAT.search(body_cls):
        return "article"
    if _LISTING_BODY_PAT.search(body_cls):
        return "category"
    for script in soup.find_all("script", type="application/ld+json"):
        text = script.string or script.get_text() or ""
        if re.search(r'"@type"\s*:\s*"product"', text, re.I):
            return "product"
    if _declares_article(soup):
        return "article"
    return None


def _declares_article(soup) -> bool:
    """True when the page itself says it is an article: ``article:published_time``,
    a top-level JSON-LD Article / BlogPosting / NewsArticle, or the same type
    as the microdata root.

    Only the page's own node counts: a listing that nests posts inside an
    ItemList is not an article page. ``og:type=article`` alone does not count:
    OpenCart sets it on every information page (autoparts.example/o-magazine,
    /privacy, /dostavka-i-oplata).
    """
    if soup.find("meta", attrs={"property": re.compile(r"(?i)^article:published_time$")}):
        return True
    for el in soup.find_all(attrs={"itemtype": _ARTICLE_ITEMTYPE_PAT}):
        if not el.find_parent(attrs={"itemscope": True}):
            return True
    for script in soup.find_all("script", type="application/ld+json"):
        text = script.string or script.get_text() or ""
        if not _ARTICLE_SCHEMA_PAT.search(text):
            continue
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            continue
        nodes = data if isinstance(data, list) else [data]
        nodes = [g for n in nodes if isinstance(n, dict) for g in (n.get("@graph") or [n])]
        for node in nodes:
            types = node.get("@type") if isinstance(node, dict) else None
            types = types if isinstance(types, list) else [types]
            if _ARTICLE_TYPES & {t for t in types if isinstance(t, str)}:
                return True
    return False


_DATE_PAT = re.compile(r"\d{4}-\d{2}-\d{2}")


def _page_dates(soup) -> tuple[Optional[str], Optional[str]]:
    """(published, modified) as YYYY-MM-DD from ``article:*`` meta, else JSON-LD.

    Only the page's own declaration counts, same as ``_declares_article``: the
    ``datePublished`` of a post card in an ItemList is another page's date.
    """
    found = {}
    for key, prop in (("published", "article:published_time"), ("modified", "article:modified_time")):
        tag = soup.find("meta", attrs={"property": re.compile(rf"(?i)^{prop}$")})
        match = _DATE_PAT.search(tag.get("content") or "") if tag else None
        if match:
            found[key] = match.group(0)
    if len(found) < 2:
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or script.get_text() or "")
            except (ValueError, RecursionError):
                continue
            nodes = data if isinstance(data, list) else [data]
            nodes = [g for n in nodes if isinstance(n, dict) for g in (n.get("@graph") or [n])]
            for node in nodes:
                types = node.get("@type") if isinstance(node, dict) else None
                types = types if isinstance(types, list) else [types]
                if not _ARTICLE_TYPES & {t for t in types if isinstance(t, str)}:
                    continue
                for key, field in (("published", "datePublished"), ("modified", "dateModified")):
                    match = _DATE_PAT.search(str(node.get(field) or ""))
                    if match and key not in found:
                        found[key] = match.group(0)
    return found.get("published"), found.get("modified")


def child_link_count(soup, url: str) -> int:
    """Distinct pages below this page's own path linked from outside the
    site chrome. A section index links to its children (/news/ to
    /news/<post>, /diagnostika/ to /diagnostika/<sub>/); a leaf page does not.
    """
    parsed = re.match(r"^(https?://[^/?#]+)([^?#]*)", url or "")
    if not parsed:
        return 0
    origin, own = parsed.group(1).lower(), parsed.group(2) or "/"
    own = own if own.endswith("/") else own + "/"
    if own == "/":
        return 0
    base_tag = soup.find("base", href=True)
    base = urljoin(url, base_tag["href"]) if base_tag and base_tag.get("href") else url
    children = set()
    for a in soup.find_all("a", href=True):
        if a.find_parent(["nav", "header", "footer", "aside"]):
            continue
        target = urljoin(base, a["href"].strip())
        m = re.match(r"^(https?://[^/?#]+)([^?#]*)(\?[^#]*)?", target)
        if not m or m.group(1).lower() != origin or m.group(3):
            continue
        path = m.group(2)
        if path.startswith(own) and path.rstrip("/") != own.rstrip("/") and not _PAGINATION_PAT.search(path):
            children.add(path.rstrip("/"))
    return len(children)


def _pagination_pages(soup) -> int:
    """Highest page number linked from the page (1 when unpaginated)."""
    best = 1
    for a in soup.find_all("a", href=True):
        m = _PAGINATION_PAT.search(a["href"])
        if m:
            try:
                best = max(best, int(m.group(1)))
            except ValueError:
                continue
    return best


def _extract_items(soup, base_host: str) -> list[dict]:
    """Pull listing entries (products/posts) from repeated card markup.

    Strategy: find elements whose class marks them as a listing card. If the
    theme uses no recognizable card class, fall back to the largest group of
    sibling links that share a URL prefix depth and carry non-trivial anchor
    text -- enough to compare inventories across two pages of the same theme.
    """
    items: list[dict] = []
    seen: set[str] = set()

    for tag in soup.find_all(["div", "li", "article", "section"]):
        blob = _attr_blob(tag)
        if not blob or not _ITEM_PAT.search(blob):
            continue
        # Nested card markup (li.product > div.product-card) would otherwise
        # yield the same entry twice; only the outermost card counts.
        if tag.find_parent(lambda t: t is not tag and _ITEM_PAT.search(_attr_blob(t) or "")):
            continue
        if _in_widget(tag):
            continue
        link = tag.find("a", href=True)
        if not link:
            continue
        href = link["href"]
        name = _card_name(tag, link)
        if not name or href in seen:
            continue
        seen.add(href)
        items.append({"name": name, "url": href})

    if items:
        return items

    # Fallback for themes with no recognizable card class. Grouping anchors by
    # URL depth alone is not safe: a category mega-menu is the largest such
    # group on every page of the site, and treating it as inventory makes
    # every page a "100% identical inventory" duplicate of every other. So a
    # candidate must look like a listing entry -- it carries its own image,
    # and its block sits next to a price -- and the winning group must live
    # under one common parent rather than being scattered across the DOM.
    groups: dict[int, list[tuple]] = {}
    for a in soup.find_all("a", href=True):
        name = normalize_space(a.get("title") or a.get_text(" "))
        if len(name) < 12 or len(name) > 200:
            continue
        href = a["href"]
        if base_host and base_host not in href and "://" in href:
            continue
        block = a.find_parent(["li", "div", "article", "section"]) or a
        blob = _attr_blob(block)
        if blob and _CHROME_PAT.search(blob):
            continue
        if _in_widget(block):
            continue
        has_img = a.find("img") is not None or block.find("img") is not None
        if not has_img:
            continue
        if not _PRICE_PAT.search(normalize_space(block.get_text(" "))[:600]):
            continue
        parent = block.parent
        groups.setdefault(id(parent), []).append((parent, {"name": name, "url": href}))

    if groups:
        best = max(groups.values(), key=len)
        if len(best) >= 5:
            for _parent, it in best:
                if it["url"] not in seen:
                    seen.add(it["url"])
                    items.append(it)
    return items


_PRICE_PAT = re.compile(
    r"(?i)(\d[\d\s.,]*\s*(?:грн|₴|uah|руб|\$|€|usd|eur|zł|pln)"
    r"|(?:грн|₴|uah|\$|€)\s*\d)")

_UI_PHRASE_PATS = (
    re.compile(r"(?i)\bсортировать\s*:.*?(?=[А-ЯA-Z]|$)"),
    re.compile(r"(?i)\bсортувати\s*:.*?(?=[А-ЯA-Z]|$)"),
    re.compile(r"(?i)\bsort\s+by\s*:.*?(?=[A-Z]|$)"),
    re.compile(r"(?i)\bпоказывать\s*:\s*(?:\d+\s*)+"),
    re.compile(r"(?i)\bпоказувати\s*:\s*(?:\d+\s*)+"),
    re.compile(r"(?i)\bshow\s*:\s*(?:\d+\s*)+"),
    re.compile(r"(?i)сравнение товаров\s*\(\d+\)"),
    re.compile(r"(?i)порівняння товарів\s*\(\d+\)"),
)


def _scrub_ui_phrases(text: str) -> str:
    """Drop listing-widget labels that survive container-level filtering."""
    for pat in _UI_PHRASE_PATS:
        text = pat.sub(" ", text)
    return normalize_space(text)


def _strip_faq(work) -> str:
    """Remove FAQ blocks from the working tree and return their text.

    Auto-generated store FAQs ("ТОП-3 самых популярных товаров...") are
    almost pure product-name echo. Counting them as editorial prose is how a
    183-word category page reports 876 words and escapes a thin-content
    flag, so they are measured separately.
    """
    chunks: list[str] = []

    for tag in list(work.find_all(True)):
        if getattr(tag, "decomposed", False) or tag.parent is None:
            continue
        attrs = getattr(tag, "attrs", None) or {}
        itemtype = (attrs.get("itemtype") or "").lower()
        blob = _attr_blob(tag)
        if "faqpage" in itemtype or (blob and _FAQ_CLASS_PAT.search(blob)):
            chunks.append(normalize_space(tag.get_text(" ")))
            tag.decompose()

    # Heading-delimited FAQ: everything from the FAQ heading to the next
    # heading of the same or higher level.
    for heading in list(work.find_all(re.compile(r"^h[1-6]$"))):
        if getattr(heading, "decomposed", False) or heading.parent is None:
            continue
        if not _FAQ_HEADING_PAT.search(heading.get_text(" ")):
            continue
        level = int(heading.name[1])
        section = [heading]
        for sib in heading.find_next_siblings():
            if re.match(r"^h[1-6]$", getattr(sib, "name", "") or "") and \
                    int(sib.name[1]) <= level:
                break
            section.append(sib)
        chunks.append(normalize_space(" ".join(t.get_text(" ") for t in section)))
        for t in section:
            t.decompose()

    return normalize_space(" ".join(c for c in chunks if c))


def _strip_reviews(work) -> str:
    """Remove review/testimonial blocks from the working tree, return their text.

    Same shape as ``_strip_faq``: class/id or Review microdata first, then a
    heading-delimited section ("Отзывы", "Відгуки", "Testimonials").
    """
    chunks: list[str] = []

    for tag in list(work.find_all(True)):
        if getattr(tag, "decomposed", False) or tag.parent is None:
            continue
        attrs = getattr(tag, "attrs", None) or {}
        itemtype = (attrs.get("itemtype") or "").lower()
        blob = _attr_blob(tag)
        if itemtype.endswith("/review") or (blob and _REVIEW_CLASS_PAT.search(blob)):
            chunks.append(normalize_space(tag.get_text(" ")))
            tag.decompose()

    for heading in list(work.find_all(re.compile(r"^h[1-6]$"))):
        if getattr(heading, "decomposed", False) or heading.parent is None:
            continue
        if not _REVIEW_HEADING_PAT.search(normalize_space(heading.get_text(" "))):
            continue
        level = int(heading.name[1])
        section = [heading]
        for sib in heading.find_next_siblings():
            if re.match(r"^h[1-6]$", getattr(sib, "name", "") or "") and \
                    int(sib.name[1]) <= level:
                break
            section.append(sib)
        chunks.append(normalize_space(" ".join(t.get_text(" ") for t in section)))
        for t in section:
            t.decompose()

    return normalize_space(" ".join(c for c in chunks if c))


def templated_ratio(copy: str, items: list[dict]) -> float:
    """Share of copy tokens that only ever appear inside listing item names.

    A high ratio means the "content" is the product grid written out as
    sentences -- no information a shopper could not read off the cards.
    """
    copy_tokens = tokenize(copy)
    if not copy_tokens:
        return 0.0
    item_tokens: set[str] = set()
    for it in items:
        item_tokens.update(tokenize(it.get("name", "")))
    if not item_tokens:
        return 0.0
    covered = sum(1 for t in copy_tokens if t in item_tokens)
    return round(covered / len(copy_tokens), 3)


def _extract_main_copy(soup) -> tuple[str, str, dict, str]:
    """Simplified readability pass: densest low-link-density prose blocks.

    Returns ``(editorial_copy, faq_copy, structure, review_copy)``. Listing
    cards, chrome, FAQ and review blocks are removed from a working copy of the tree first, so a category
    page yields its intro/buying-guide text only.
    """
    work = BeautifulSoup(str(soup), _HTML_PARSER)

    for tag in work.find_all(_BOILERPLATE_TAGS):
        tag.decompose()
    faq_copy = _strip_faq(work)
    review_copy = _strip_reviews(work)
    # Materialize the list first: decomposing a parent detaches its children,
    # and a detached tag raises on attribute access mid-iteration.
    for tag in list(work.find_all(True)):
        if getattr(tag, "decomposed", False) or tag.parent is None:
            continue
        # Body classes describe the template ("body-footer-mobile", "has-header"),
        # not a chrome block; matching them deletes the whole page.
        if tag.name in ("html", "body"):
            continue
        # Elementor wraps every block, post body included, in "elementor-widget"
        # and "elementor-widget-container"; drop the prefix so only the widget
        # kind ("nav-menu", "theme-post-content") is judged.
        blob = _attr_blob(tag).replace("elementor-widget", "elementor")
        if blob and (_CHROME_PAT.search(blob) or _ITEM_PAT.search(blob)):
            tag.decompose()

    # List structure inside the editorial region. An enumeration that is
    # announced in prose and then rendered as a <ul> holding one real <li>
    # plus an empty one is copy abandoned mid-edit -- the defect is visible
    # in the markup and invisible in the flattened text.
    list_items = 0
    empty_list_items = 0
    lists: list[dict] = []
    for lst in work.find_all(["ul", "ol"]):
        items = 0
        empty = 0
        for li in lst.find_all("li", recursive=False):
            text = normalize_space(li.get_text(" ")).replace("\xa0", "").strip()
            if text:
                items += 1
            else:
                empty += 1
        if items == 0 and empty == 0:
            continue
        # The prose immediately before a list is what announced it. Keeping
        # it lets a truncation check ask "did *this* list deliver on *that*
        # promise", instead of comparing a promise against every list on the
        # page and passing because some unrelated list had two entries.
        lead_parts: list[str] = []
        node = lst
        for _ in range(4):
            node = node.find_previous_sibling()
            if node is None:
                break
            lead_parts.insert(0, normalize_space(node.get_text(" ")))
        lead = normalize_space(" ".join(lead_parts))[-250:]
        lists.append({"items": items, "empty": empty, "lead": lead})
        list_items += items
        empty_list_items += empty

    structure = {"list_items": list_items,
                 "empty_list_items": empty_list_items,
                 "lists": lists}

    candidates: list[tuple[float, str]] = []
    for tag in work.find_all(["div", "section", "article", "main"]):
        blob = _attr_blob(tag)
        text = normalize_space(tag.get_text(" "))
        words = len(tokenize(text))
        if words < 25:
            continue
        density = _link_density(tag)
        if density > 0.4:
            continue
        # Prefer shallow containers: a wrapper repeats its children's text.
        nested = len(tag.find_all(["div", "section", "article"]))
        score = words * (1.0 - density) / (1 + 0.25 * nested)
        if _COPY_PAT.search(blob):
            score *= 2.5
        candidates.append((score, text))

    if not candidates:
        paras = [normalize_space(p.get_text(" ")) for p in work.find_all("p")]
        joined = " ".join(p for p in paras if len(tokenize(p)) >= 8)
        return _scrub_ui_phrases(joined), faq_copy, structure, review_copy

    candidates.sort(key=lambda c: c[0], reverse=True)
    best_score, best = candidates[0]

    # Absorb runner-ups, but reject anything that mostly restates what is
    # already collected. Nested wrappers yield a superset of their child's
    # text, so a plain substring test lets the same paragraph land three
    # times and inflates the word count by 3x.
    parts = [best]
    seen = shingles(best)
    for score, text in candidates[1:8]:
        if score < best_score * 0.35 or len(tokenize(text)) < 40:
            continue
        sh = shingles(text)
        if containment(sh, seen) > 0.3:
            continue
        parts.append(text)
        seen |= sh

    return (_scrub_ui_phrases(normalize_space(" ".join(parts))), faq_copy,
            structure, review_copy)


def _declared_item_count(text: str) -> Optional[int]:
    for pat in _DECLARED_COUNT_PATS:
        m = pat.search(text)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                continue
    return None


def _guess_page_type(url: str, soup, items: list[dict], headings: list[dict]) -> str:
    path = re.sub(r"^https?://[^/]+", "", url).strip("/")
    if not path:
        return "home"
    blob = str(soup)[:200000].lower()
    if len(items) >= 5 or "добавить в корзину" in blob or "add to cart" in blob:
        if re.search(r"(?i)(price|цена|ціна)", blob) and len(items) >= 5:
            return "category"
    if re.search(r"(?i)(itemprop=\"price\"|\bartikul\b|артикул|\bsku\b)", blob) and len(items) < 5:
        return "product"
    # A section index without recognised cards is still a listing
    # (autoparts.example/news/ was typed "article", /diagnostika/ "info").
    if child_link_count(soup, url) >= HUB_CHILD_LINKS:
        return "category"
    # A service page may show a few sub-service cards; a services hub with a
    # full grid of them is still a listing.
    if len(items) < 5 and (_SERVICE_PATH_PAT.search(path) or _SERVICE_SCHEMA_PAT.search(blob)):
        return "service"
    if len(items) >= 5:
        return "category"
    return "info"


def empty_record(url: str) -> dict:
    """A PageRecord with every field at its no-data default."""
    return {
        "url": url,
        "final_url": None,
        "status_code": None,
        "error": None,
        "redirected": False,
        "redirect_chain": [],
        "title": None,
        "meta_description": None,
        "meta_robots": None,
        "canonical": None,
        "canonical_is_self": None,
        "h1": [],
        "headings": [],
        "items": [],
        "item_count": 0,
        "declared_item_count": None,
        "pagination_pages": 1,
        "main_copy": "",
        "copy_words": 0,
        "faq_copy": "",
        "faq_words": 0,
        "review_copy": "",
        "review_words": 0,
        "copy_structure": {"list_items": 0, "empty_list_items": 0, "lists": []},
        "templated_ratio": 0.0,
        "page_type": "unknown",
        "lang": None,
        "published": None,
        "modified": None,
        "copy_hash": None,
    }


def build_record(url: str, timeout: int = 30) -> dict:
    """Fetch one URL and reduce it to a PageRecord."""
    record = empty_record(url)
    resp = fetch_page(url, timeout=timeout)
    record["status_code"] = resp.get("status_code")
    record["final_url"] = resp.get("url")
    record["redirect_chain"] = resp.get("redirect_chain") or []
    record["redirected"] = bool(record["redirect_chain"])
    if resp.get("error"):
        record["error"] = resp["error"]
        return record
    # A 404 template has an H1 ("Ошибка") and no copy. Parsing it as a page
    # reports a thin-content defect on a URL that does not exist.
    if (record["status_code"] or 0) >= 400:
        record["error"] = f"HTTP {record['status_code']}"
        return record
    html = resp.get("content") or ""
    if not html:
        record["error"] = "empty response body"
        return record
    return fill_record(record, html)


def fill_record(record: dict, html: str) -> dict:
    """Populate a PageRecord's content fields from already-fetched HTML.

    ``record`` must carry ``url`` and, when known, ``final_url``. Split from
    ``build_record`` so single-page analysis can reuse the exact extraction
    the list-driven scans use, on HTML it fetched (or rendered) itself.
    """
    url = record["url"]
    soup = BeautifulSoup(html, _HTML_PARSER)

    title_tag = soup.find("title")
    record["title"] = normalize_space(title_tag.get_text(" ")) if title_tag else None
    desc = soup.find("meta", attrs={"name": re.compile(r"(?i)^description$")})
    record["meta_description"] = (desc.get("content") or "").strip() if desc else None
    robots = soup.find("meta", attrs={"name": re.compile(r"(?i)^robots$")})
    record["meta_robots"] = (robots.get("content") or "").strip() if robots else None
    canon = soup.find("link", rel=lambda v: v and "canonical" in " ".join(
        v if isinstance(v, list) else [v]).lower())
    record["canonical"] = (canon.get("href") or "").strip() if canon else None
    html_tag = soup.find("html")
    record["lang"] = (html_tag.get("lang") or "").strip() if html_tag else None
    record["published"], record["modified"] = _page_dates(soup)

    final = (record["final_url"] or url).rstrip("/")
    if record["canonical"]:
        record["canonical_is_self"] = record["canonical"].rstrip("/") == final

    record["headings"] = _extract_headings(soup)
    record["h1"] = [h["text"] for h in record["headings"] if h["level"] == 1]

    base_host = re.sub(r"^https?://([^/]+).*", r"\1", record["final_url"] or url)
    structural_type = _structural_page_type(soup)
    # A product page has no inventory of its own; whatever product cards it
    # shows are cross-sells shared across the catalogue.
    if structural_type != "product":
        record["items"] = _extract_items(soup, base_host)
    record["item_count"] = len(record["items"])
    record["pagination_pages"] = _pagination_pages(soup)
    record["declared_item_count"] = _declared_item_count(
        normalize_space(soup.get_text(" "))[:400000])

    (record["main_copy"], record["faq_copy"],
     record["copy_structure"], record["review_copy"]) = _extract_main_copy(soup)
    record["copy_words"] = len(tokenize(record["main_copy"]))
    record["faq_words"] = len(tokenize(record["faq_copy"]))
    record["review_words"] = len(tokenize(record["review_copy"]))
    record["templated_ratio"] = templated_ratio(record["main_copy"], record["items"])
    record["copy_hash"] = hashlib.sha256(
        record["main_copy"].encode("utf-8")).hexdigest()[:16]
    record["page_type"] = structural_type or _guess_page_type(
        record["final_url"] or url, soup, record["items"], record["headings"])
    return record


# Bump when PageRecord extraction changes, so caches built by an older parser
# are re-fetched instead of silently feeding stale items/page types.
RECORD_SCHEMA = 7


def _cache_path(cache_dir: str, url: str) -> str:
    key = hashlib.sha256(f"v{RECORD_SCHEMA}:{url}".encode("utf-8")).hexdigest()[:20]
    return os.path.join(cache_dir, f"{key}.json")


def _fetch_one(job: tuple) -> dict:
    """Module-level worker so ProcessPoolExecutor can pickle it."""
    url, timeout, cache_dir = job
    if cache_dir:
        path = _cache_path(cache_dir, url)
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    cached = json.load(fh)
                cached["from_cache"] = True
                return cached
            except (OSError, json.JSONDecodeError):
                pass
    rec = build_record(url, timeout=timeout)
    if cache_dir and not rec.get("error"):
        try:
            with open(_cache_path(cache_dir, url), "w", encoding="utf-8") as fh:
                json.dump(rec, fh, ensure_ascii=False)
        except OSError:
            pass
    return rec


def build_corpus(urls: Iterable[str], workers: int = 1, timeout: int = 30,
                 cache_dir: Optional[str] = None, delay: float = 0.0,
                 progress: bool = False) -> list[dict]:
    """Fetch every URL and return PageRecords in input order.

    Parallelism uses *processes*, not threads: ``url_safety`` guards its
    DNS-pinning critical section with a non-blocking lock and raises rather
    than serialize, so two pinned fetches in one process are a hard error by
    design. Separate processes each own their socket module, which keeps the
    safety contract intact.

    ``workers=1`` (the default) fetches sequentially and honours ``delay``,
    which is the polite choice when every URL points at one host.
    ``cache_dir`` stores one JSON per URL so the second skill of a pair does
    not re-crawl a site the first already walked.
    """
    urls = list(urls)
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
    jobs = [(u, timeout, cache_dir) for u in urls]
    results: list[dict] = []

    def _report(i: int, rec: dict) -> None:
        if progress:
            mark = "cache" if rec.get("from_cache") else rec.get("status_code")
            print(f"[{i}/{len(urls)}] {mark} {rec['url']}", file=sys.stderr)

    if workers <= 1:
        for i, job in enumerate(jobs, 1):
            rec = _fetch_one(job)
            results.append(rec)
            _report(i, rec)
            if delay and i < len(jobs) and not rec.get("from_cache"):
                time.sleep(delay)
        return results

    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i, rec in enumerate(pool.map(_fetch_one, jobs), 1):
            results.append(rec)
            _report(i, rec)
    return results


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Build a normalized page corpus from a URL list file")
    ap.add_argument("url_list", help="Text file with one URL per line")
    ap.add_argument("--json", action="store_true", help="Emit JSON to stdout")
    ap.add_argument("--out", help="Write JSON corpus to this path")
    ap.add_argument("--workers", type=int, default=1,
                    help="Parallel fetch processes (not threads; see build_corpus)")
    ap.add_argument("--delay", type=float, default=0.3,
                    help="Seconds between sequential fetches (workers=1 only)")
    ap.add_argument("--timeout", type=int, default=30)
    ap.add_argument("--cache-dir", help="Reuse fetched pages across runs")
    ap.add_argument("--limit", type=int, help="Only process the first N URLs")
    args = ap.parse_args()

    try:
        urls = read_url_list(args.url_list)
    except OSError as exc:
        print(f"Error: cannot read {args.url_list}: {exc}", file=sys.stderr)
        return 1
    if not urls:
        print(f"Error: no usable URLs found in {args.url_list}", file=sys.stderr)
        return 1
    if args.limit:
        urls = urls[: args.limit]

    corpus = build_corpus(urls, workers=args.workers, timeout=args.timeout,
                          cache_dir=args.cache_dir, delay=args.delay,
                          progress=True)
    ok = [r for r in corpus if not r.get("error")]
    if not ok:
        print("Error: every fetch failed", file=sys.stderr)
        return 1

    payload = {"count": len(corpus), "fetched": len(ok), "pages": corpus}
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        print(f"Corpus written to {args.out} ({len(ok)}/{len(corpus)} fetched)")
    if args.json or not args.out:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

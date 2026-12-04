#!/usr/bin/env python3
"""Cannibalization and duplicate-page detector for a list of URLs.

Takes a text file of URLs (one per line), builds a page corpus via
``page_corpus.py``, and reports clusters of pages that compete with each
other. Every cluster ships the evidence that produced it, because the
decision the user has to make -- merge, canonicalize, or differentiate --
depends on *why* two pages collide.

Signals, strongest first
========================

``item_jaccard`` / ``item_containment``
    Overlap of the listing inventories (products, posts, services). Two
    category pages that render the same 59 products are duplicates no
    matter how differently their titles read, and no text-similarity
    metric detects that -- their copy can be 100% distinct. This is the
    signal generic SEO crawlers miss.

``copy_jaccard``
    5-word shingle overlap of editorial copy only (nav, cards and FAQ
    excluded by page_corpus). Catches boilerplate copy-paste across pages
    whose inventories differ.

``title_sim`` / ``h1_sim``
    Stopword-stripped token overlap. Weakest on its own -- two genuinely
    different pages in one niche share most vocabulary -- so it only
    escalates a pair that another signal already flagged.

Resolution status
=================
A pair is only a *problem* when nothing already resolves it. If A
canonicalizes to B, or A 301s to B, they are reported as ``resolved`` and
excluded from the problem list. Two self-canonical pages with the same
inventory are ``unresolved`` and are what the user must act on.

Usage:
    python3 scripts/cannibal_scan.py urls.txt --json
    python3 scripts/cannibal_scan.py urls.txt --corpus corpus.json --out dupes.json
    python3 scripts/cannibal_scan.py urls.txt --min-score 0.5 --cache-dir .cache

Exit codes: 0 = scan completed (clusters may or may not exist),
1 = input unusable or no page could be fetched.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from itertools import combinations

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from page_corpus import (  # noqa: E402
    build_corpus,
    containment,
    jaccard,
    read_url_list,
    shingles,
    tokenize,
)

# Multilingual stoplist: RU/UK/EN function words plus retail filler that
# appears in almost every commercial title and carries no distinguishing
# signal ("buy", "price", "shop", "delivery").
STOPWORDS = {
    # ru/uk
    "и", "в", "во", "на", "с", "со", "для", "по", "от", "до", "из", "за", "к",
    "у", "о", "об", "при", "не", "а", "но", "или", "же", "то", "как", "что",
    "это", "все", "весь", "та", "та́", "й", "у", "із", "до", "під", "над",
    "та", "які", "які́", "є", "бути",
    # en
    "the", "a", "an", "and", "or", "of", "for", "to", "in", "on", "with",
    "by", "from", "at", "is", "are", "be",
    # retail filler
    "купить", "купити", "buy", "цена", "цены", "ціна", "ціни", "price",
    "prices", "магазин", "shop", "store", "интернет", "інтернет", "online",
    "доставка", "delivery", "заказать", "замовити", "order", "продажа",
    "продаж", "sale", "каталог", "catalog", "catalogue",
}

DEFAULT_MIN_SCORE = 0.45


def _sig_tokens(text: str) -> set[str]:
    """Significant tokens: stopwords removed, numbers kept.

    Numbers are what separate variants in a catalogue ("Інвертор 10 кВт" vs
    "Інвертор 40 кВт", "панель 645 Вт" vs "650 Вт"). Dropping them made every
    power/size variant a 100% title twin of every other: 45 of 50 clusters on
    an 832-page solar shop were such variants.
    """
    return {t for t in tokenize(text)
            if t not in STOPWORDS and (len(t) > 2 or t.isdigit())}


_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")


def _numbers(text: str) -> set[str]:
    """Numeric values in a title/H1, decimal comma normalized ("7,5" == "7.5")."""
    return {n.replace(",", ".") for n in _NUM_RE.findall(text or "")}


def _variant_numbers_differ(a: dict, b: dict) -> bool:
    """True when two titles name different numeric variants of one thing."""
    na = _numbers(a.get("title") or "") | _numbers(" ".join(a.get("h1") or []))
    nb = _numbers(b.get("title") or "") | _numbers(" ".join(b.get("h1") or []))
    return bool(na and nb and na != nb)


def _norm_item_key(item: dict) -> str:
    """Identity of a listing entry, resilient to theme-level URL differences.

    The same product is routinely linked at two paths (``/category-a/sku``
    and ``/category-b/sku``), so the URL's last segment plus the normalized
    name is a steadier key than the href.
    """
    url = (item.get("url") or "").split("?")[0].rstrip("/")
    slug = url.rsplit("/", 1)[-1].lower() if url else ""
    name = " ".join(sorted(_sig_tokens(item.get("name") or "")))
    return slug or name


def _url_path(url: str) -> str:
    return re.sub(r"^https?://[^/]+", "", url or "").split("?")[0]


def _depth(url: str) -> int:
    return len([p for p in _url_path(url).strip("/").split("/") if p])


def _same_page(a: dict, b: dict) -> bool:
    """True when two records are the same destination (post-redirect)."""
    return (a.get("final_url") or a["url"]).rstrip("/") == \
           (b.get("final_url") or b["url"]).rstrip("/")


def _resolution(a: dict, b: dict) -> tuple[str, str]:
    """Classify whether something already resolves the duplication.

    Returns ``(status, note)`` where status is ``resolved`` or ``unresolved``.
    """
    a_final = (a.get("final_url") or a["url"]).rstrip("/")
    b_final = (b.get("final_url") or b["url"]).rstrip("/")
    a_canon = (a.get("canonical") or "").rstrip("/")
    b_canon = (b.get("canonical") or "").rstrip("/")

    if a_canon and a_canon == b_final:
        return "resolved", f"{a['url']} canonicalizes to {b['url']}"
    if b_canon and b_canon == a_final:
        return "resolved", f"{b['url']} canonicalizes to {a['url']}"
    if a.get("redirected") and a_final == b_final:
        return "resolved", f"{a['url']} redirects to {b['url']}"
    if b.get("redirected") and b_final == a_final:
        return "resolved", f"{b['url']} redirects to {a['url']}"

    noindex = []
    for rec in (a, b):
        if "noindex" in (rec.get("meta_robots") or "").lower():
            noindex.append(rec["url"])
    if noindex:
        return "resolved", f"noindex on {', '.join(noindex)}"

    both_self = a.get("canonical_is_self") and b.get("canonical_is_self")
    if both_self:
        return "unresolved", "both pages are self-canonical"
    missing = [r["url"] for r in (a, b) if not r.get("canonical")]
    if missing:
        return "unresolved", f"no canonical tag on {', '.join(missing)}"
    return "unresolved", "canonicals point elsewhere, not at each other"


BOILERPLATE_DF = 0.5
# A phrase or item on more than this many distinct pages is site furniture
# regardless of corpus size. Without the cap, the ratio alone fails at scale:
# on a 1117-page crawl the threshold becomes 558 pages, so a template used by
# "only" 500 rental and category pages is never filtered -- and every page
# built from it joins one 506-page cluster.
BOILERPLATE_ABS_CAP = 20


def corpus_boilerplate(pages: list[dict], df_ratio: float = BOILERPLATE_DF) -> dict:
    """Identify site-wide furniture so it cannot masquerade as duplication.

    Anything present on more than ``df_ratio`` of the crawled pages is, by
    definition, not what makes two specific pages duplicates of each other.
    Two classes of noise are removed this way, and both produced real false
    positives before this existed:

    *Navigation as inventory* -- a category mega-menu is the largest group of
    links on every page. Extracted as "items", it makes all 25 pages report a
    100% identical inventory of 343 entries.

    *Templated copy as content* -- "{Category} на сайте X - это надежное
    решение..." is generated per category from one string. Fourteen unrelated
    categories then show a 64-68% copy overlap.

    Returns ``{"item_keys": set, "shingles": set}`` of tokens to ignore.
    """
    n = len(pages)
    if n < 3:
        return {"item_keys": set(), "shingles": set()}
    cutoff = max(3, min(int(n * df_ratio), BOILERPLATE_ABS_CAP))

    item_df: dict[str, int] = {}
    shingle_df: dict[str, int] = {}
    for rec in pages:
        for key in {_norm_item_key(i) for i in rec.get("items", [])}:
            if key:
                item_df[key] = item_df.get(key, 0) + 1
        for sh in shingles(rec.get("main_copy", "")):
            shingle_df[sh] = shingle_df.get(sh, 0) + 1

    return {
        "item_keys": {k for k, c in item_df.items() if c > cutoff},
        "shingles": {k for k, c in shingle_df.items() if c > cutoff},
    }


def _norm_heading(text: str) -> str:
    return " ".join(tokenize(text or ""))


def _exact_twin(a: dict, b: dict) -> bool:
    return (_norm_heading(a.get("title")) == _norm_heading(b.get("title"))
            and _norm_heading(" ".join(a.get("h1") or []))
            == _norm_heading(" ".join(b.get("h1") or [])))


def _has_evidence(items: set, sh: set) -> bool:
    """Whether a page has any content signal beyond its title and H1."""
    return len(items) >= 3 or len(sh) >= 10


def compare_pair(a: dict, b: dict, boilerplate: dict | None = None) -> dict:
    """Compute every duplication signal for one page pair."""
    bp = boilerplate or {"item_keys": set(), "shingles": set()}

    a_items = {_norm_item_key(i) for i in a.get("items", []) if _norm_item_key(i)}
    b_items = {_norm_item_key(i) for i in b.get("items", []) if _norm_item_key(i)}
    a_items -= bp["item_keys"]
    b_items -= bp["item_keys"]
    have_items = len(a_items) >= 3 and len(b_items) >= 3

    a_sh = shingles(a.get("main_copy", "")) - bp["shingles"]
    b_sh = shingles(b.get("main_copy", "")) - bp["shingles"]
    have_copy = len(a_sh) >= 10 and len(b_sh) >= 10

    sig = {
        "item_jaccard": round(jaccard(a_items, b_items), 3) if have_items else None,
        "item_containment": round(containment(a_items, b_items), 3) if have_items else None,
        "copy_jaccard": round(jaccard(a_sh, b_sh), 3) if have_copy else None,
        "title_sim": round(jaccard(_sig_tokens(a.get("title") or ""),
                                   _sig_tokens(b.get("title") or "")), 3),
        "h1_sim": round(jaccard(_sig_tokens(" ".join(a.get("h1") or [])),
                                _sig_tokens(" ".join(b.get("h1") or []))), 3),
        "same_declared_count": bool(
            a.get("declared_item_count")
            and a.get("declared_item_count") == b.get("declared_item_count")),
        "same_page_type": a.get("page_type") == b.get("page_type"),
        "variant_numbers_differ": _variant_numbers_differ(a, b),
    }

    # Only the first listing page is fetched, so on a paginated category the
    # comparison covers the items it shows, not the whole inventory. Saying
    # "100% identical" about 25 of 420 products would overstate the evidence,
    # so coverage travels with the finding. Themes without a "Showing 1-12 of
    # 55" counter still link /page/N/, which is enough to know it is partial.
    da, db = a.get("declared_item_count"), b.get("declared_item_count")
    full_a = (not da or da <= len(a_items)) and (a.get("pagination_pages") or 1) <= 1
    full_b = (not db or db <= len(b_items)) and (b.get("pagination_pages") or 1) <= 1
    sig["inventory_coverage"] = "full" if (full_a and full_b) else "first_page_only"
    sig["declared_totals"] = [da, db]

    reasons: list[str] = []
    score = 0.0

    ij, ic = sig["item_jaccard"], sig["item_containment"]
    if ij is not None:
        if ij >= 0.85:
            score = max(score, 0.95)
            if sig["inventory_coverage"] == "full":
                reasons.append(
                    f"identical inventory: all {len(a_items & b_items)} listed "
                    f"items match, and both pages list their full catalogue")
            else:
                if da and da == db:
                    same = " (both declare the same total)"
                elif da or db:
                    same = f" (declared totals differ: {da} vs {db})"
                else:
                    same = (f" (paginated: page 1 of {a.get('pagination_pages') or 1}"
                            f" vs {b.get('pagination_pages') or 1})")
                reasons.append(
                    f"first listing page is identical: {len(a_items & b_items)} "
                    f"of {len(a_items)} shown items match{same}")
        elif ic is not None and ic >= 0.85:
            score = max(score, 0.8)
            reasons.append(
                f"one inventory contains the other: {int(ic * 100)}% containment "
                f"({len(a_items & b_items)} shared items)")
        elif ij >= 0.5:
            score = max(score, 0.6)
            reasons.append(f"inventories overlap {int(ij * 100)}%")

    cj = sig["copy_jaccard"]
    if cj is not None:
        if cj >= 0.75:
            score = max(score, 0.9)
            reasons.append(f"editorial copy is {int(cj * 100)}% identical")
        elif cj >= 0.4:
            score = max(score, 0.55)
            reasons.append(f"editorial copy overlaps {int(cj * 100)}%")

    if sig["same_declared_count"] and (ij is None or ij >= 0.5):
        score += 0.05
        reasons.append(
            f"both declare the same total of {a['declared_item_count']} items")

    # Title/H1 similarity never creates a cluster on its own: in a narrow
    # niche every page shares vocabulary, and a catalogue repeats one title
    # template per variant. It only sharpens a pair another signal flagged.
    # Two narrow exceptions follow below.
    twin = (sig["title_sim"] >= 0.8 and sig["h1_sim"] >= 0.8
            and not sig["variant_numbers_differ"])
    if twin and score > 0:
        score = max(score, 0.7)
        reasons.append("title and H1 are near-identical")
    elif twin and _exact_twin(a, b) and not _has_evidence(a_items, a_sh) \
            and not _has_evidence(b_items, b_sh):
        # Nothing to compare (empty or JS-rendered bodies), yet the pages
        # carry the exact same title and H1. That is a finding in itself,
        # reported at a score that marks it as unconfirmed.
        score = 0.7
        reasons.append("exact same title and H1; no copy or inventory to "
                       "compare (JS-rendered or empty body)")
    elif score > 0 and (sig["title_sim"] >= 0.5 or sig["h1_sim"] >= 0.6):
        score += 0.08
        reasons.append(
            f"title/H1 overlap (title {int(sig['title_sim'] * 100)}%, "
            f"H1 {int(sig['h1_sim'] * 100)}%)")

    if score > 0 and sig["variant_numbers_differ"] and (ij is None or ij < 0.5):
        # Same template text on two sizes of one product line. The copy is a
        # quality problem (rewrite it); the pages themselves target different
        # queries, so merging them is the wrong remedy.
        reasons.append("titles name different variants (numbers differ): "
                       "templated copy, not one page twice")

    if score > 0 and not sig["same_page_type"]:
        score -= 0.15
        reasons.append(
            f"different page types ({a.get('page_type')} vs {b.get('page_type')})")

    status, note = _resolution(a, b)
    return {
        "a": a["url"], "b": b["url"],
        "score": round(max(0.0, min(1.0, score)), 3),
        "signals": sig,
        "reasons": reasons,
        "resolution": status,
        "resolution_note": note,
    }


def _duplicate_type(pair: dict) -> str:
    s = pair["signals"]
    if s["item_jaccard"] is not None and s["item_jaccard"] >= 0.85:
        return "identical_inventory"
    if s["item_containment"] is not None and s["item_containment"] >= 0.85:
        return "subset_inventory"
    if s["copy_jaccard"] is not None and s["copy_jaccard"] >= 0.75:
        return "duplicate_copy"
    if (s["title_sim"] >= 0.8 and s["h1_sim"] >= 0.8
            and not s.get("variant_numbers_differ")):
        return "title_h1_twin"
    return "partial_overlap"


# Pair types strong enough to merge two pages into one cluster. Clustering on
# weak overlap too lets transitivity chain unrelated pages together: A barely
# resembles B, B barely resembles C, and the union-find reports A and C as
# duplicates although nothing ever compared them directly.
STRONG_TYPES = frozenset({
    "identical_inventory", "subset_inventory", "duplicate_copy", "title_h1_twin",
})
STRONG_SCORE = 0.7


def _cluster(pairs: list[dict]) -> list[list[str]]:
    """Union-find over flagged pairs."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: str, y: str) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[rx] = ry

    for p in pairs:
        union(p["a"], p["b"])

    groups: dict[str, list[str]] = {}
    for url in parent:
        groups.setdefault(find(url), []).append(url)
    return [sorted(g) for g in groups.values() if len(g) > 1]


def _pick_primary(members: list[str], by_url: dict[str, dict]) -> str:
    """Recommend which URL should survive a merge.

    Ranked by inventory size, then editorial depth, then shallower URL
    (shallow paths usually carry more internal links), then shorter URL.
    """
    def key(url: str):
        r = by_url[url]
        return (
            -(r.get("item_count") or 0),
            -(r.get("copy_words") or 0),
            _depth(url),
            len(url),
        )
    return sorted(members, key=key)[0]


def scan(corpus: list[dict], min_score: float = DEFAULT_MIN_SCORE) -> dict:
    pages = [r for r in corpus if not r.get("error")]
    by_url = {r["url"]: r for r in pages}

    boilerplate = corpus_boilerplate(pages)

    all_pairs: list[dict] = []
    for a, b in combinations(pages, 2):
        if _same_page(a, b):
            all_pairs.append({
                "a": a["url"], "b": b["url"], "score": 1.0,
                "signals": {}, "reasons": ["both URLs resolve to the same page"],
                "resolution": "resolved",
                "resolution_note": "same final URL after redirects",
            })
            continue
        pair = compare_pair(a, b, boilerplate)
        if pair["score"] >= min_score:
            all_pairs.append(pair)

    flagged = [p for p in all_pairs if p["resolution"] == "unresolved"]
    resolved = [p for p in all_pairs if p["resolution"] == "resolved"]

    strong = [p for p in flagged
              if p["score"] >= STRONG_SCORE and _duplicate_type(p) in STRONG_TYPES]
    weak = [p for p in flagged if p not in strong]

    clusters = []
    for members in _cluster(strong):
        member_pairs = [p for p in strong
                        if p["a"] in members and p["b"] in members]
        primary = _pick_primary(members, by_url)
        types = {_duplicate_type(p) for p in member_pairs}
        clusters.append({
            "members": members,
            "size": len(members),
            "primary_recommendation": primary,
            "duplicate_types": sorted(types),
            "max_score": max(p["score"] for p in member_pairs),
            "pairs": sorted(member_pairs, key=lambda p: -p["score"]),
            "pages": [{
                "url": u,
                "title": by_url[u].get("title"),
                "h1": by_url[u].get("h1"),
                "page_type": by_url[u].get("page_type"),
                "item_count": by_url[u].get("item_count"),
                "declared_item_count": by_url[u].get("declared_item_count"),
                "pagination_pages": by_url[u].get("pagination_pages") or 1,
                "copy_words": by_url[u].get("copy_words"),
                "canonical": by_url[u].get("canonical"),
                "canonical_is_self": by_url[u].get("canonical_is_self"),
                "copy_excerpt": (by_url[u].get("main_copy") or "")[:600],
            } for u in members],
        })
    clusters.sort(key=lambda c: (-c["max_score"], -c["size"]))

    return {
        "pages_analyzed": len(pages),
        "pages_failed": len(corpus) - len(pages),
        "min_score": min_score,
        "boilerplate_filtered": {
            "item_keys": len(boilerplate["item_keys"]),
            "copy_shingles": len(boilerplate["shingles"]),
        },
        "clusters": clusters,
        "weak_overlap_pairs": sorted(weak, key=lambda p: -p["score"])[:200],
        "weak_overlap_count": len(weak),
        "resolved_pairs": resolved,
        "failures": [{"url": r["url"], "error": r["error"],
                      "status_code": r.get("status_code")}
                     for r in corpus if r.get("error")],
    }


def render_text(result: dict) -> str:
    lines: list[str] = []
    n = len(result["clusters"])
    lines.append(f"Pages analyzed: {result['pages_analyzed']} "
                 f"(failed: {result['pages_failed']})")
    bp = result.get("boilerplate_filtered") or {}
    if bp:
        lines.append(f"Site-wide boilerplate ignored: {bp.get('item_keys', 0)} "
                     f"nav/menu entries, {bp.get('copy_shingles', 0)} template phrases")
    lines.append(f"Unresolved duplicate clusters: {n}")
    lines.append("")
    for i, c in enumerate(result["clusters"], 1):
        lines.append(f"--- Cluster {i} ({c['size']} pages, "
                     f"score {c['max_score']}, {', '.join(c['duplicate_types'])})")
        if c["size"] > 15:
            lines.append("      NOTE: a cluster this large is a template-level "
                         "defect, not a set of specific duplicate pages. "
                         "Showing the first 15 members.")
        for pg in c["pages"][:15]:
            mark = ">>" if pg["url"] == c["primary_recommendation"] else "  "
            declared = pg["declared_item_count"]
            shown = f"{pg['item_count']}/{declared}" if declared else str(pg["item_count"])
            if (pg.get("pagination_pages") or 1) > 1:
                shown += f" (page 1 of {pg['pagination_pages']})"
            lines.append(f" {mark} {pg['url']}")
            lines.append(f"      H1: {', '.join(pg['h1'] or []) or '-'} | "
                         f"items: {shown} | copy: {pg['copy_words']}w")
        for p in c["pairs"][:3]:
            lines.append(f"      why: {'; '.join(p['reasons'])}")
            lines.append(f"      unresolved: {p['resolution_note']}")
        lines.append("")
    if result["resolved_pairs"]:
        lines.append(f"Already resolved (no action needed): "
                     f"{len(result['resolved_pairs'])} pairs")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Detect cannibalization and duplicate pages across a URL list")
    ap.add_argument("url_list", help="Text file with one URL per line")
    ap.add_argument("--corpus", help="Reuse a page_corpus.py JSON instead of crawling")
    ap.add_argument("--out", help="Write the JSON result here")
    ap.add_argument("--json", action="store_true", help="Print JSON to stdout")
    ap.add_argument("--min-score", type=float, default=DEFAULT_MIN_SCORE)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--delay", type=float, default=0.3)
    ap.add_argument("--timeout", type=int, default=30)
    ap.add_argument("--cache-dir", help="Share fetched pages with other skills")
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()

    if args.corpus:
        try:
            with open(args.corpus, encoding="utf-8") as fh:
                corpus = json.load(fh)["pages"]
        except (OSError, json.JSONDecodeError, KeyError) as exc:
            print(f"Error: cannot read corpus {args.corpus}: {exc}", file=sys.stderr)
            return 1
    else:
        try:
            urls = read_url_list(args.url_list)
        except OSError as exc:
            print(f"Error: cannot read {args.url_list}: {exc}", file=sys.stderr)
            return 1
        if not urls:
            print(f"Error: no usable URLs in {args.url_list}", file=sys.stderr)
            return 1
        if args.limit:
            urls = urls[: args.limit]
        corpus = build_corpus(urls, workers=args.workers, timeout=args.timeout,
                              cache_dir=args.cache_dir, delay=args.delay,
                              progress=True)

    if not any(not r.get("error") for r in corpus):
        print("Error: no page could be fetched", file=sys.stderr)
        return 1

    result = scan(corpus, min_score=args.min_score)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
        print(f"Result written to {args.out}", file=sys.stderr)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(render_text(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())

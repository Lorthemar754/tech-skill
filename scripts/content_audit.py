#!/usr/bin/env python3
"""Bulk content-quality auditor across a list of URLs.

Takes a text file of URLs (one per line), builds a page corpus via
``page_corpus.py``, and emits one CSV row per page with the content defects
found. The metrics are the deterministic half of a content review: word
counts, truncation, heading structure, template share, cross-page copy
duplication, spec-term coverage, staleness and E-E-A-T signals. Judgement
calls that need reading comprehension are left to the agent, which fills the
``comment`` column for the rows this script flags.

Why the word count differs from every other tool
================================================
``copy_words`` counts *editorial prose only*. ``page_corpus`` strips
navigation, listing cards, footers and auto-generated FAQ blocks first. A
category page that a generic crawler reports as 900 words is routinely 180
words of actual copy plus 700 words of menu and product names, and only the
first number decides whether the page is thin.

Detectors
=========

``truncated``
    Copy that promises an enumeration and never delivers it -- "look at the
    following parameters:" followed by one item -- or that ends without
    terminal punctuation (zero-width padding such as U+200D is ignored). This is the single most common defect in migrated
    category text and no readability score detects it.

``boilerplate_ratio``
    Share of a page's copy built from phrases repeated on more than
    max(4, 10%) of the corpus -- a site-wide template or a widget such as a
    reviews block. A page at 0.9 has a template with the category name swapped
    in, which is a doorway-page pattern regardless of its word count.

``missing_terms``
    Specification and commercial terms that occur across the page's own
    listing items but never in its copy. If a category sells pumps rated in
    bar and l/min and the copy mentions neither, it cannot answer the
    queries that inventory attracts.

Usage:
    python3 scripts/content_audit.py urls.txt --csv report.csv
    python3 scripts/content_audit.py urls.txt --csv report.csv --json out.json
    python3 scripts/content_audit.py urls.txt --csv report.csv \\
        --merge-comments comments.json

``--merge-comments`` takes ``{"<url>": "<comment>"}`` and rewrites the
``comment`` column, which is how the agent's per-page read-through lands in
the same CSV without the script re-crawling. Relative paths in a comment are
rewritten to full URLs; paths that match nothing unambiguously are left
as written and listed in a warning.

Exit codes: 0 = audit completed, 1 = input unusable or nothing fetched.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import json
import os
import re
import sys
from urllib.parse import urlparse

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from page_corpus import (  # noqa: E402
    build_corpus,
    jaccard,
    normalize_space,
    read_url_list,
    shingles,
    tokenize,
)

# Minimums mirror skills/tech-seo/references/quality-gates.md so this script and
# the interactive skills never disagree about what "thin" means.
MIN_WORDS = {
    "home": 500,
    "category": 400,
    "product": 400,
    "service": 800,
    "article": 1500,
    "info": 400,
    "unknown": 300,
}

# An enumeration promise: the sentence commits to a list.
_PROMISE_PATS = (
    re.compile(r"(?i)(следующи[ем]|такие|нескольк\w+|ряд|перечень|список)\s+"
               r"(параметр\w*|критери\w*|фактор\w*|характеристик\w*|пункт\w*|"
               r"момент\w*|аспект\w*|вид\w*|тип\w*|признак\w*)"),
    re.compile(r"(?i)(наступн\w+|так\w+|кільк\w+)\s+"
               r"(параметр\w*|критері\w*|фактор\w*|характеристик\w*)"),
    re.compile(r"(?i)\b(the following|several|a number of)\s+"
               r"(parameters|criteria|factors|characteristics|aspects|points)"),
    re.compile(r"(?i)(рассмотрим|разберем|расскажем|перечислим)\s+\w+"),
)

# Markers that a list item is starting, used to count delivered items.
_ENUM_MARKER = re.compile(
    r"(?i)(?:^|[.;:!?]\s+)(во-первых|во-вторых|в-третьих|первый|второй|третий"
    r"|перш|друг|перше|друге|first|second|third)\b")

_GRAMMAR_CHECKS = (
    ("doubled_word",
     re.compile(r"(?i)\b([а-яёa-zіїєґ]{4,})\s+\1\b")),
    ("no_space_after_period",
     re.compile(r"[а-яёa-zіїєґ]{2}\.[А-ЯЁA-ZІЇЄҐ][а-яёa-zіїєґ]{2}")),
    ("space_before_punct",
     re.compile(r"\s+[,;:]")),
    ("repeated_punct",
     re.compile(r"[,.!?]{3,}")),
    ("lowercase_after_period",
     re.compile(r"[а-яёa-zіїєґ]\.\s+[а-яёa-zіїєґ]{3,}")),
)

_EEAT_AUTHOR = re.compile(
    r"(?i)(автор|author|byline|редактор|editor|эксперт|експерт|reviewed by"
    r"|написал|написав|rel=[\"']?author)")
_EEAT_DATE = re.compile(
    r"(?i)(datepublished|datemodified|обновлено|оновлено|updated|опубликовано"
    r"|published|дата публикации)")

TERMINAL_PUNCT = ".!?\u2026)\u00bb\"'"
INVISIBLE = "\u200b\u200c\u200d\u2060\ufeff\xa0"

# A path written into a comment ("/ru/services/x", or just "/x"). The
# lookbehind keeps it from matching inside a full URL or a unit like "\u043b/\u043c\u0438\u043d".
_REL_LINK = re.compile(r"(?<![\w/:.])/[\w\-./%]*[\w\-]")

_YEAR_PAT = re.compile(r"\b(19[89]\d|20[0-4]\d)\b")

# Spec-bearing tokens worth checking for: units and commercial modifiers.
_SPEC_TOKEN = re.compile(
    r"(?i)^(бар|bar|вт|квт|kw|w|л|l|мл|ml|кг|kg|г|g|мм|mm|см|cm|м|m|в|v|а|a"
    r"|ач|ah|об|rpm|нм|nm|атм|atm|psi|дб|db|гц|hz)$")

CSV_COLUMNS = [
    "url", "status", "page_type", "h1", "title_len", "desc_len",
    "copy_words", "min_words", "thin", "truncated", "heading_issues",
    "boilerplate_ratio", "templated_ratio", "duplicate_copy_with",
    "missing_terms", "grammar_flags", "stale_years", "eeat",
    "priority", "issue_count", "comment",
]


def _heading_issues(rec: dict) -> list[str]:
    """Structural defects in document order.

    Order is the point: a sidebar filter ``h3`` emitted before the ``h1``
    only shows up if headings are read as a sequence, and per-level lists
    (the usual parser output) throw that away.
    """
    issues: list[str] = []
    heads = rec.get("headings") or []
    levels = [h["level"] for h in heads]

    h1_count = levels.count(1)
    if h1_count == 0:
        issues.append("no_h1")
    elif h1_count > 1:
        issues.append(f"multiple_h1({h1_count})")

    if 1 in levels and levels.index(1) > 0:
        before = [h["text"] for h in heads[: levels.index(1)]]
        issues.append(f"heading_before_h1({len(before)})")

    body_h2 = levels.count(2)
    if rec.get("copy_words", 0) >= 250 and body_h2 == 0:
        issues.append("no_h2_in_long_copy")

    prev = None
    for lvl in levels:
        if prev is not None and lvl > prev + 1:
            issues.append(f"skipped_level(h{prev}->h{lvl})")
            break
        prev = lvl

    # Pseudo-headings: short title-like fragments sitting inside the prose
    # that should have been real headings.
    copy = rec.get("main_copy") or ""
    pseudo = 0
    for frag in re.split(r"(?<=[.!?])\s+", copy):
        frag = frag.strip()
        words = tokenize(frag)
        if 2 <= len(words) <= 7 and not frag.endswith((".", "!", "?", ":", ",")):
            pseudo += 1
    if pseudo >= 2:
        issues.append(f"pseudo_headings({pseudo})")

    return issues


def _truncation(copy, structure=None):
    """Detect copy that stops before it finishes what it announced.

    Delivery is measured against the *markup*, not the flattened text.
    Counting short sentences as delivered items was too permissive: in
    "...the following parameters: Power. this parameter depends on the
    task." the single delivered item plus its own explanation read as two
    items and the defect passed. A list element is unambiguous -- one
    non-empty <li> after an enumeration promise means one item was written,
    and a trailing empty <li> is copy abandoned mid-edit.
    """
    flags = []
    if not copy:
        return flags
    structure = structure or {}
    list_items = structure.get("list_items", 0)
    empty_items = structure.get("empty_list_items", 0)

    for pat in _PROMISE_PATS:
        m = pat.search(copy)
        if not m:
            continue
        promise = normalize_space(m.group(0))
        tail = copy[m.end():]
        marker_items = len(_ENUM_MARKER.findall(tail))

        # Prefer the list this promise actually introduced. Falling back to
        # the page-wide item total lets an unrelated list elsewhere in the
        # copy vouch for a promise that was never kept.
        announced = None
        promise_key = " ".join(tokenize(promise))
        for lst in structure.get("lists", []):
            lead_key = " ".join(tokenize(lst.get("lead", "")))
            if promise_key and promise_key in lead_key:
                announced = lst
                break

        delivered = announced["items"] if announced else max(list_items, marker_items)
        if delivered < 2:
            flags.append(
                'promise_not_delivered("%s" -> %d item)' % (promise, delivered))
        if announced and announced.get("empty"):
            flags.append("abandoned_list_after_promise")
        break

    if empty_items:
        flags.append("empty_list_items(%d)" % empty_items)

    # Corpora cached before normalize_space dropped zero-width characters
    # still carry them, so strip here too rather than trust the input.
    stripped = re.sub(f"[{INVISIBLE}]", "", copy).rstrip()
    if stripped and stripped[-1] not in TERMINAL_PUNCT:
        flags.append("no_terminal_punctuation")

    return flags


def _heading_ends(copy: str, headings: list[dict]) -> set[int]:
    """Offsets in the flattened copy where a heading's text ends.

    Extraction joins a heading and the paragraph under it with a space, so
    "Что такое элайнеры" + "Элайнеры — прозрачные каппы" reads as the typo
    "элайнеры Элайнеры". Knowing where headings end separates the two.
    """
    ends: set[int] = set()
    low = copy.lower()
    for h in headings or []:
        text = normalize_space(h.get("text", "")).lower()
        if len(text) < 3:
            continue
        start = low.find(text)
        while start != -1:
            ends.add(start + len(text))
            start = low.find(text, start + 1)
    return ends


def _grammar_flags(copy: str, headings: list[dict] | None = None) -> list[str]:
    out = []
    ends = _heading_ends(copy, headings) if headings else set()
    for name, pat in _GRAMMAR_CHECKS:
        hits = list(pat.finditer(copy))
        if name == "doubled_word":
            hits = [m for m in hits if m.end(1) not in ends]
        if hits:
            out.append(f"{name}({len(hits)})")
    return out


def absolutize_links(comment: str, page_url: str, corpus_urls: list[str]) -> tuple[str, list[str]]:
    """Rewrite relative paths in a comment to full URLs.

    A comment is read in a spreadsheet, away from the site, so "/sdelat-plombu"
    is not a link anyone can open. A path is resolved against the corpus
    first: an exact path match, then a unique trailing-slug match, so a slug
    written without its section ("/implantacija-1-zuba") still lands on the
    real URL instead of a guessed one. A multi-segment path that matches
    nothing is joined to the page's origin. Anything else is left as written
    and returned, so the caller can report it instead of emitting a
    fabricated URL.
    """
    parsed = urlparse(page_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    by_path: dict[str, str] = {}
    for u in corpus_urls:
        pu = urlparse(u)
        if pu.netloc == parsed.netloc:
            by_path[pu.path.rstrip("/")] = u
    unresolved: list[str] = []

    def _resolve(m: re.Match) -> str:
        path = m.group(0).rstrip("/")
        if path in by_path:
            return by_path[path]
        # ``path`` starts with "/", so endswith() only matches whole segments.
        tail = [u for p, u in by_path.items() if p.endswith(path)]
        if len(set(tail)) == 1:
            return tail[0]
        if path.count("/") >= 2 and not tail:
            return origin + path
        unresolved.append(m.group(0))
        return m.group(0)

    return _REL_LINK.sub(_resolve, comment), unresolved


def _stale_years(text: str, today: datetime.date) -> list[str]:
    """Years mentioned that are at least two calendar years behind."""
    stale = set()
    for y in _YEAR_PAT.findall(text or ""):
        year = int(y)
        if 1990 <= year <= today.year - 2:
            stale.add(y)
    return sorted(stale)


def _eeat_signals(rec: dict) -> list[str]:
    present = []
    blob = " ".join(filter(None, [
        rec.get("main_copy"), " ".join(rec.get("h1") or []),
        rec.get("meta_description"),
    ]))
    if _EEAT_AUTHOR.search(blob):
        present.append("author")
    if _EEAT_DATE.search(blob):
        present.append("date")
    return present


def _missing_terms(rec: dict, limit: int = 8) -> list[str]:
    """Spec/unit terms the inventory uses that the copy never mentions."""
    item_tokens: dict[str, int] = {}
    for it in rec.get("items", []):
        for tok in set(tokenize(it.get("name", ""))):
            item_tokens[tok] = item_tokens.get(tok, 0) + 1
    if not item_tokens:
        return []
    n_items = max(1, len(rec.get("items", [])))
    copy_tokens = set(tokenize(rec.get("main_copy", "")))

    missing = []
    for tok, count in sorted(item_tokens.items(), key=lambda kv: -kv[1]):
        if count < max(2, n_items * 0.25):
            continue
        if tok in copy_tokens or tok.isdigit() or len(tok) < 2:
            continue
        if not (_SPEC_TOKEN.match(tok) or len(tok) >= 4):
            continue
        missing.append(tok)
        if len(missing) >= limit:
            break
    return missing


def _boilerplate_ratio(rec: dict, boiler_shingles: set) -> float:
    sh = shingles(rec.get("main_copy", ""))
    if not sh:
        return 0.0
    return round(len(sh & boiler_shingles) / len(sh), 3)


def _corpus_boilerplate_shingles(pages: list[dict], df_ratio: float = 0.1,
                                 min_pages: int = 4) -> set:
    """Phrases repeated on more pages than any real copy-paste would reach.

    The cutoff scales with the corpus but has an absolute floor. A share-only
    cutoff (the old 40%) never catches a widget that sits on a subset of
    pages: a reviews block on 9 hub pages of 76 is 12%, stayed "editorial",
    and made the hubs look like duplicates of one another. Text copied to 2-3
    pages stays under the floor and is reported as duplication instead.
    """
    n = len(pages)
    if n < 3:
        return set()
    cutoff = max(min_pages, int(n * df_ratio))
    df: dict[str, int] = {}
    for rec in pages:
        for sh in shingles(rec.get("main_copy", "")):
            df[sh] = df.get(sh, 0) + 1
    return {k for k, c in df.items() if c > cutoff}


def _duplicate_copy(pages: list[dict], boiler: set, threshold: float = 0.55) -> dict:
    """Map each URL to other URLs whose non-boilerplate copy closely matches."""
    sigs = {r["url"]: shingles(r.get("main_copy", "")) - boiler for r in pages}
    out: dict[str, list[str]] = {u: [] for u in sigs}
    urls = list(sigs)
    for i, a in enumerate(urls):
        if len(sigs[a]) < 10:
            continue
        for b in urls[i + 1:]:
            if len(sigs[b]) < 10:
                continue
            if jaccard(sigs[a], sigs[b]) >= threshold:
                out[a].append(b)
                out[b].append(a)
    return out


def _priority(issues: dict) -> str:
    if issues["thin"] or issues["truncated"] or issues["boilerplate_ratio"] >= 0.7 \
            or issues["duplicate_copy_with"]:
        return "P1"
    if issues["heading_issues"] or issues["missing_terms"] or issues["stale_years"]:
        return "P2"
    if issues["grammar_flags"] or not issues["eeat"]:
        return "P3"
    return "OK"


def _auto_comment(row: dict) -> str:
    """Deterministic English summary. The agent overwrites this for flagged
    rows, in the language of the site's content."""
    bits: list[str] = []
    if row["thin"]:
        bits.append(f"thin content: {row['copy_words']} words against a "
                    f"minimum of {row['min_words']} for page type '{row['page_type']}'")
    if row["truncated"]:
        bits.append(f"copy is truncated ({row['truncated']})")
    if row["boilerplate_ratio"] >= 0.7:
        bits.append(f"{int(row['boilerplate_ratio'] * 100)}% of the copy is a "
                    f"site-wide template")
    if row["duplicate_copy_with"]:
        n = len(row["duplicate_copy_with"].split(" | "))
        bits.append(f"copy is duplicated on {n} other page(s)")
    if row["heading_issues"]:
        bits.append(f"heading structure: {row['heading_issues']}")
    if row["missing_terms"]:
        bits.append(f"copy never mentions key inventory terms: "
                    f"{row['missing_terms']}")
    if row["stale_years"]:
        bits.append(f"stale years in copy: {row['stale_years']}")
    if row["grammar_flags"]:
        bits.append(f"grammar: {row['grammar_flags']}")
    if not row["eeat"] and row["page_type"] in {"article", "info", "service"}:
        bits.append("no E-E-A-T signals (author, date)")
    return "; ".join(bits) or "no significant issues found"


def audit(corpus: list[dict], today: datetime.date | None = None) -> dict:
    today = today or datetime.date.today()
    # Corpora built before page_corpus marked HTTP errors carry 4xx/5xx pages
    # without ``error``; they are missing pages, not thin ones.
    corpus = [dict(r, error=r.get("error") or f"HTTP {r['status_code']}")
              if (r.get("status_code") or 0) >= 400 else r for r in corpus]
    pages = [r for r in corpus if not r.get("error")]
    boiler = _corpus_boilerplate_shingles(pages)
    dupes = _duplicate_copy(pages, boiler)

    # Heading defects present on nearly every page are a template bug, not a
    # per-page content problem. Repeating "heading_before_h1" on 25 of 25 rows
    # buries the defects that actually differ, so they move to the top level.
    heading_map = {rec["url"]: _heading_issues(rec) for rec in pages}
    site_wide_headings = set()
    if len(pages) >= 5:
        # Count by issue *kind*, ignoring the parenthetical detail: a theme
        # that skips h3->h5 on some pages and h3->h4 on others is still one
        # template bug, and keying on the exact string would split the count
        # below the threshold and suppress nothing.
        df = {}
        for issues in heading_map.values():
            for kind in {i.split("(")[0] for i in issues}:
                df[kind] = df.get(kind, 0) + 1
        site_wide_headings = {k for k, c in df.items() if c >= len(pages) * 0.8}

    rows: list[dict] = []
    for rec in pages:
        page_type = rec.get("page_type") or "unknown"
        min_words = MIN_WORDS.get(page_type, MIN_WORDS["unknown"])
        copy_words = rec.get("copy_words") or 0
        copy = rec.get("main_copy") or ""

        heading_issues = [i for i in heading_map[rec["url"]]
                          if i.split("(")[0] not in site_wide_headings]
        truncated = _truncation(copy, rec.get("copy_structure"))
        grammar = _grammar_flags(copy, rec.get("headings"))
        stale = _stale_years(copy, today)
        eeat = _eeat_signals(rec)
        missing = _missing_terms(rec)
        boiler_ratio = _boilerplate_ratio(rec, boiler)

        row = {
            "url": rec["url"],
            "status": rec.get("status_code"),
            "page_type": page_type,
            "h1": " | ".join(rec.get("h1") or []),
            "title_len": len(rec.get("title") or ""),
            "desc_len": len(rec.get("meta_description") or ""),
            "copy_words": copy_words,
            "min_words": min_words,
            "thin": "yes" if copy_words < min_words else "",
            "truncated": "; ".join(truncated),
            "heading_issues": "; ".join(heading_issues),
            "boilerplate_ratio": boiler_ratio,
            "templated_ratio": rec.get("templated_ratio") or 0.0,
            "duplicate_copy_with": " | ".join(dupes.get(rec["url"], [])),
            "missing_terms": ", ".join(missing),
            "grammar_flags": "; ".join(grammar),
            "stale_years": ", ".join(stale),
            "eeat": ", ".join(eeat),
        }
        row["priority"] = _priority({
            "thin": bool(row["thin"]),
            "truncated": bool(truncated),
            "boilerplate_ratio": boiler_ratio,
            "duplicate_copy_with": bool(row["duplicate_copy_with"]),
            "heading_issues": bool(heading_issues),
            "missing_terms": bool(missing),
            "stale_years": bool(stale),
            "grammar_flags": bool(grammar),
            "eeat": bool(eeat),
        })
        row["issue_count"] = sum(bool(row[k]) for k in (
            "thin", "truncated", "heading_issues", "duplicate_copy_with",
            "missing_terms", "grammar_flags", "stale_years"))
        row["comment"] = _auto_comment(row)
        rows.append(row)

    # A URL from the list that does not open is still a finding for whoever
    # owns the list (a dead link in the menu or sitemap), so it keeps a row
    # instead of vanishing from the CSV.
    for rec in corpus:
        if rec.get("error"):
            rows.append({
                "url": rec["url"], "status": rec.get("status_code") or "",
                "priority": "ERR", "issue_count": 0,
                "comment": f"page does not open: {rec['error']}",
            })

    order = {"ERR": -1, "P1": 0, "P2": 1, "P3": 2, "OK": 3}
    rows.sort(key=lambda r: (order.get(r["priority"], 9), -r["issue_count"]))

    return {
        "pages_analyzed": len(pages),
        "pages_failed": len(corpus) - len(pages),
        "boilerplate_shingles": len(boiler),
        "site_wide_heading_issues": sorted(site_wide_headings),
        "rows": rows,
        "needs_review": [r["url"] for r in rows if r["priority"] in {"P1", "P2"}],
        "failures": [{"url": r["url"], "error": r["error"],
                      "status_code": r.get("status_code")}
                     for r in corpus if r.get("error")],
    }


def write_csv(rows: list[dict], path: str) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Bulk content-quality audit across a URL list")
    ap.add_argument("url_list", help="Text file with one URL per line")
    ap.add_argument("--corpus", help="Reuse a page_corpus.py JSON instead of crawling")
    ap.add_argument("--csv", help="Write the per-page CSV report here")
    ap.add_argument("--out", help="Write the full JSON result here")
    ap.add_argument("--json", action="store_true", help="Print JSON to stdout")
    ap.add_argument("--merge-comments",
                    help='JSON file of {"url": "comment"} to fill the comment column')
    ap.add_argument("--only-problems", action="store_true",
                    help="Exclude priority=OK rows from the CSV")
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

    result = audit(corpus)

    if args.merge_comments:
        try:
            with open(args.merge_comments, encoding="utf-8") as fh:
                comments = json.load(fh)
            merged = 0
            unresolved: list[str] = []
            corpus_urls = [r["url"] for r in corpus]
            for row in result["rows"]:
                if row["url"] in comments:
                    row["comment"], missed = absolutize_links(
                        comments[row["url"]], row["url"], corpus_urls)
                    unresolved += missed
                    merged += 1
            print(f"Merged {merged} agent comments", file=sys.stderr)
            if unresolved:
                print("Warning: relative links left as written (no unique match "
                      f"in the URL list): {', '.join(sorted(set(unresolved)))}",
                      file=sys.stderr)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Warning: cannot merge comments: {exc}", file=sys.stderr)

    rows = result["rows"]
    if args.only_problems:
        rows = [r for r in rows if r["priority"] != "OK"]

    if args.csv:
        write_csv(rows, args.csv)
        print(f"CSV written to {args.csv} ({len(rows)} rows)", file=sys.stderr)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
        print(f"JSON written to {args.out}", file=sys.stderr)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif not args.csv and not args.out:
        for row in rows:
            print(f"[{row['priority']}] {row['url']}\n    {row['comment']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

---
name: tech-seo-cannibal
description: >
  Keyword cannibalization and duplicate-page detection across a list of URLs.
  Takes a text file of pages, compares listing inventories, editorial copy,
  titles and H1s, then reports which pages compete with each other and why.
  Use when user says "cannibalization", "каннибализация", "duplicate pages",
  "дубли страниц", "competing pages", "which pages compete", "same products",
  "overlapping categories", "/tech-seo cannibal", or supplies a URL list to
  check for duplicates.
user-invocable: true
argument-hint: "<urls.txt> [--min-score 0.45]"
license: MIT
metadata:
  version: "0.1.0"
  category: seo
---

# Cannibalization Scanner

Finds pages on one site that compete with each other, from a plain list of URLs.

---

## Command

```
/tech-seo cannibal <urls.txt>
```

`urls.txt` holds one URL per line. Blank lines and `#` comments are ignored,
and a CSV/TSV export works too (the first column is read). Built for lists of
roughly 50-300 pages.

---

## Why inventory beats text similarity

Generic duplicate-content tools compare text. That misses the most expensive
duplication on e-commerce and directory sites: two categories with **completely
different copy** that list **exactly the same products**.

A real case this scanner was built against (a Russian-language store):

| | Page A | Page B |
|---|---|---|
| URL | `/accessories/car/pressure-washers/` | `/sto-equipment/washing-units/` |
| H1 | "High-pressure washers" | "Washing units" |
| Copy | 182 words, unique | 466 words, unique |
| Products | the same 59 | the same 59 |
| canonical | self | self |

No text-similarity metric flags this pair. Inventory overlap flags it at 100%.

---

## Signals

Ranked by how much weight the score gives them:

| Signal | What it means | Threshold |
|---|---|---|
| `item_jaccard` | Listing inventories match | >=0.85 -> `identical_inventory` |
| `item_containment` | One inventory sits inside the other | >=0.85 -> `subset_inventory` |
| `copy_jaccard` | 5-word shingle overlap of editorial copy | >=0.75 -> `duplicate_copy` |
| `title_sim` / `h1_sim` | Stopword-stripped token overlap | both >=0.8 -> `title_h1_twin` |

Title and H1 similarity **never** create a cluster alone. In a narrow niche
every page shares vocabulary, so on their own they generate noise; they only
sharpen a pair another signal already flagged. The one exception: the exact
same title and H1 on two pages that have no copy or inventory to compare
(JS-rendered or empty bodies), reported as unconfirmed.

Numbers are part of the comparison. "Inverter 10 kW" and "Inverter 40 kW",
or "panel 645 W" and "650 W", are variants, not duplicates: when the numbers
in two titles differ (`variant_numbers_differ`), they are never title twins.

The stoplist and the page-structure patterns cover Russian, Ukrainian and
English. Other languages work, with noisier title similarity.

### Product pages have no inventory

On a product page, product cards belong to related-items, upsell or "latest
products" widgets shared across the catalogue. The template is read from the
CMS (`<body class="single-product">`, JSON-LD `Product`) and such pages carry
no inventory. Cards inside related/upsell/carousel containers are skipped on
listing pages too.

### Pagination limits coverage

Only the first listing page is fetched. When a page links `/page/N/` or has a
"Showing 1-12 of 55" counter, inventory evidence is marked
`first_page_only`: two categories sharing the same first 12 products are a
strong signal, but say it is page 1 of N, not the whole catalogue.

### Site-wide boilerplate is removed first

Anything appearing on more than half the crawled pages (capped at 20 pages)
is furniture, not duplication. Two noise sources are filtered before any
comparison, and both produced real false positives before the filter existed:

- **Navigation read as inventory.** A category mega-menu is the largest link
  group on every page. Without filtering, 25 unrelated pages all reported a
  "100% identical inventory" of 343 entries.
- **Templated copy read as content.** "{Category} at site X is a reliable
  choice..." generated per category made 14 unrelated categories show 64-68%
  copy overlap.

The run reports how much was filtered so the number is auditable.

### Resolved pairs are excluded

A pair is only a problem when nothing already fixes it. These are reported
separately as `resolved`, with no action needed:

- A canonicalizes to B (or the reverse)
- A 301s to B
- Either page carries `noindex`
- Both URLs resolve to the same final page

What lands in the problem list is two self-canonical, indexable pages that
compete.

---

## Workflow

1. **Crawl the list.**
   `tech-seo run page_corpus.py <urls.txt> --out corpus.json --cache-dir .tech-seo-cache`
   fetches every page once through the SSRF-safe fetcher and caches it, so
   `/tech-seo content-audit` can reuse the crawl without re-fetching.
2. **Scan.** `tech-seo run cannibal_scan.py <urls.txt> --corpus corpus.json --out dupes.json`
3. **Read the clusters.** For each cluster the script hands you titles, H1s,
   copy excerpts, inventory counts and the evidence that grouped them.
4. **Judge intent.** This part is yours, not the script's; see below.
5. **Report.** One list of duplicate pages, each with a one-line reason.

Run both steps in one command when the corpus is not needed separately:

```
tech-seo run cannibal_scan.py <urls.txt> --cache-dir .tech-seo-cache --out dupes.json
```

Useful flags: `--min-score` (default 0.45), `--limit N`, `--delay` (seconds
between sequential fetches, default 0.3), `--workers N` (parallel
**processes**; `url_safety` is single-threaded by design, so never add
threads).

---

## Intent analysis (agent, not script)

The script decides that two pages overlap. You decide what should happen to
them, and that is a judgement about search intent. For each cluster, work
through:

**1. Do the two pages answer the same query, or adjacent ones?**
Compare the head term behind each H1. "High-pressure washers" (consumer,
"which one do I buy") and "Washing units" (professional, "equipment for a
service station") *look* like different intents, but if they list the same
59 SKUs, the intent split is claimed, not real.

**2. Which modifiers differ?**
Commercial (buy, price, order) vs informational (how to choose, what is) vs
navigational (brand names). Two commercial pages for one product set always
cannibalize. A commercial page and a genuine buying guide do not, even at
high copy overlap.

**3. Is the audience different in a way the page reflects?**
A consumer page and a professional page can legitimately coexist, if the
inventories, specs, price bands and copy actually diverge. If only the H1
differs, it is one page wearing two hats.

**4. Which page should survive?**
The script recommends a primary by inventory size, then editorial depth, then
URL shallowness. Override it when you have better evidence: internal link
counts, or the page that already ranks (ask the user, or use ranking data
from an MCP server if one is connected).

**5. What is the remedy?**
- Identical inventory + identical intent -> **301** the weaker into the stronger
- Identical inventory + a real intent split worth keeping -> **differentiate**:
  split the product sets, rewrite both texts, cross-link
- Identical inventory but one page must stay reachable -> **canonical** to primary
- Duplicate copy only, different inventory -> **rewrite** the copy, keep both

Never recommend a blanket `noindex` on a page carrying internal links or
inventory; it strands the link equity. Prefer canonical or 301.

---

## Output

A flat list of duplicate pages with a short reason each. Keep it scannable:
the user asked for a list, not a report.

**Every URL is written in full**: scheme, host and path, exactly as the
script reports it (`https://example.com/category/page/`), never shortened to
a path (`/category/page/`) or elided with `...`. The user opens these pages
from the report; a relative path is not clickable in a terminal, chat or
exported document. This applies everywhere a page is named: cluster members,
tables, evidence lines, failures and the false-positive list.

Shape of the list (write it in the user's language):

```
## Duplicates and cannibalization: 3 clusters

### 1. High-pressure washers (2 pages)
- https://example.com/accessories/car/pressure-washers/  (182 words)
- https://example.com/sto-equipment/washing-units/  <- RECOMMENDED primary, 466 words
**Why duplicates:** both pages list the same 59 products (100% inventory
match) and both are self-canonical. The H1s and texts differ, but the product
set is identical, so they compete for one intent.
**Intent verdict:** one commercial intent; the consumer/professional split is
not reflected in the inventory.
**Remedy:** 301 the first page to the second.
```

State the intent verdict explicitly for every cluster, since that is what the
script cannot compute. If a cluster is a false positive after your intent
review, say so and drop it; do not pad the list.

---

## Publish the HTML report (always, without asking)

This step is part of the command, not an option: it runs even when this
skill was invoked directly (`/tech-seo:tech-seo-cannibal`) and the `tech-seo`
orchestrator was never loaded. After the chat answer is written:

1. Load the `tech-seo-report` sub-skill (`Skill("tech-seo:tech-seo-report")`)
   and follow it in full: `references/report-format.md` (body structure for
   `cannibal`), the template `references/report-template.html` copied
   verbatim, styles untouched.
2. The page repeats the chat answer section for section; exact numbers come
   from the files this command wrote (the cannibalization JSON). No findings added or dropped.
3. Save as `report-cannibal-<domain>-<YYYY-MM-DD>.html` in the scratchpad and
   publish with `tech-seo publish <file>` from the main session (a subagent
   cannot make the POST). It uses the shared `get-html-report` publisher
   and server; do not use the `get-html-report` dark style, and do not
   offer `/get-html-report` separately.
4. End the chat answer with one line: `Отчёт: <link>` (in the user's
   language). Keep the `documentId`: a correction re-publishes with
   `--document-id`, so the link stays the same.

Skip only when the command stopped on an error before producing a result.
If publishing fails (credentials missing, 401, timeout), the chat answer
stands; add one line saying why there is no link, per the
`tech-seo-report` error table.

## Error handling

| Scenario | Action |
|---|---|
| File missing or empty | Report it, show the expected format (one URL per line), stop |
| Some URLs 404/timeout | Continue; list failures separately at the end, never silently |
| Every fetch failed | Report it; likely a bot wall. Suggest checking that the site allows the default user agent |
| Fewer than 2 pages fetched | Nothing to compare; say so rather than emitting an empty list |
| All pages JS-rendered (copy empty) | Flag that inventories may be incomplete; results lean on titles/H1s only |

---

## Related commands

- Content quality of the surviving page -> `/tech-seo content-audit <urls.txt>`
- Deep review of the chosen primary -> `/tech-seo page <url>`

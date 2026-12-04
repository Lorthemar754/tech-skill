---
name: tech-seo-page
description: >
  Deep single-page SEO analysis covering on-page elements, editorial content
  quality, technical meta tags, indexability, schema, images, and Core Web
  Vitals risks, with a score card and ready-to-paste JSON-LD. Use when user
  says "analyze this page", "check page SEO", "single URL", "check this page",
  "page analysis", "/tech-seo page", or provides a single URL for review.
user-invocable: true
argument-hint: "<url>"
license: MIT
metadata:
  version: "0.1.0"
  category: seo
---

# Single Page Analysis

## Collect the facts

```
tech-seo run page_audit.py <url> --out page.json --save-html page.html
```

The script fetches the page once through the SSRF-safe fetcher and reports
facts without scoring them. `--render auto` (default) renders SPA shells with
Chromium; `--render never` stays on raw HTTP when Chromium is not installed;
`--render always` forces a render. `--image-sizes N` HEADs up to N images for
byte size (default 20, `0` disables).

What the JSON holds:

| Key | Contents |
|---|---|
| `fetch` | status, redirect chain, `raw` or `rendered`, `is_spa` |
| `meta` | title/description and lengths, canonical, meta robots, `X-Robots-Tag`, lang, hreflang, OG and Twitter tags with the missing ones listed |
| `content` | `copy_words` (editorial prose only), `raw_word_count`, `faq_words`, `review_words`, `page_type` (`home`, `category`, `product`, `service`, `article`, `info`), `min_words`, truncation, heading issues, grammar, stale years, E-E-A-T markers, missing inventory terms, `main_copy` |
| `links` | internal / external / nofollow / empty-anchor counts |
| `images` | alt coverage, missing dimensions, `lazy_methods`, legacy formats, `sizes` |
| `schema` | JSON-LD types, `invalid_types` (`@type` values that are not schema.org types, e.g. a slug), microdata types, parse errors, deprecated and info-level types |
| `perf_hints` | render-blocking scripts and stylesheets, preloads, DOM size |
| `findings` | deterministic issues, sorted critical → info |

`findings` is a starting point, not the report. Read `main_copy` and the
saved HTML, then judge what the script cannot: intent, relevance, E-E-A-T
depth, and whether each finding matters for this page.

### Word count

Judge thin content on `copy_words`, never on `raw_word_count`. The raw count
includes navigation, product cards and footers; on a typical category page it
is several times the real editorial copy. If `copy_words` is 0, the page is
either listing-only or JS-rendered: check `fetch.is_spa` and re-run with
`--render always` before calling it thin.

## What to analyze

Thresholds come from `../tech-seo/references/quality-gates.md` (relative to
this skill's directory).

### On-page SEO
- Title: 30-60 characters, primary keyword near the start, unique
- Meta description: 120-160 characters, compelling, includes the keyword
- H1: exactly one, matches page intent, includes the keyword
- H2-H6: logical hierarchy, no skipped levels, nothing before the H1
- URL: short, descriptive, hyphenated, no parameters
- Internal links: enough of them, descriptive anchors
- External links: to authoritative sources, reasonable count

### Content quality
- `copy_words` against the page-type minimum
- Readability: sentence length, paragraphing, scannability
- Keyword use: natural, semantic variations present, no stuffing
- E-E-A-T signals: author, credentials, first-hand experience markers
  (`../tech-seo/references/eeat-framework.md`)
- Freshness: publication and update dates, no stale years in the copy
- Truncation and missing inventory terms from `content`

### Technical elements
- Canonical: present, self-referencing or deliberately pointing elsewhere
- Robots: index/follow unless intentionally blocked, in meta and headers
- Open Graph: og:title, og:description, og:image, og:url
- Twitter Card: twitter:card, twitter:title, twitter:description
- Hreflang: if multi-language, reciprocal and valid codes

### Schema markup
- Detect every type (JSON-LD preferred) and validate required properties
  (`../tech-seo/references/schema-types.md`)
- Identify missing opportunities for the page type
- Never recommend HowTo. FAQPage has no Google rich result since May 2026:
  flag existing FAQPage at Info, do not recommend removing it, do not
  recommend adding it. Use QAPage for genuine Q&A.

### Images
- Alt text: present, descriptive, keywords only where natural
- File size: >200 KB warning, >500 KB critical (from `images.sizes`)
- Format: recommend WebP/AVIF over JPEG/PNG
- Dimensions: width/height set, to prevent CLS
- Lazy loading: report `lazy_method` per image (native | perfmatters | ewww |
  js-generic | none). Do not flag "not lazy-loaded" when a JS lazy-loader is
  detected; Perfmatters, EWWW and lazysizes strip the native
  `loading="lazy"` attribute on purpose and use `data-src` placeholders.
  Above-the-fold hero images should not be lazy-loaded at all.

### Core Web Vitals (risk only; not measurable from HTML)
Use `../tech-seo/references/cwv-thresholds.md`.
- LCP risk: huge hero image, render-blocking resources, no preload
- INP risk: heavy or blocking JS, DOM over ~1,500 elements
- CLS risk: images without dimensions, injected content

## Synthesis

Walk `../tech-seo/references/thinking-framework.md` before writing the plan.
The highest-leverage constraint goes first: a noindex, a canonical pointing
elsewhere, or JS-only content outranks every on-page tweak.

## Output

### Page score card
```
Overall Score: XX/100

On-Page SEO:     XX/100  ████████░░
Content Quality: XX/100  ██████████
Technical:       XX/100  ███████░░░
Schema:          XX/100  █████░░░░░
Images:          XX/100  ████████░░
```

State that Core Web Vitals are not part of the score because they were not
measured.

### Issues found
Grouped by priority: Critical → High → Medium → Low. Each issue names the
evidence (the tag, the count, the URL).

### Recommendations
Specific, actionable, with expected impact. Do not add a "how to check" or
"how would we know it failed" line to each recommendation.

### Schema suggestions
Ready-to-use JSON-LD built from real values on the page. Start from
`schema/templates.json` at the plugin root, replace every placeholder, and
use absolute URLs and ISO 8601 dates. Never emit placeholder text.

## Optional data sources

If DataForSEO MCP tools are available, use `serp_organic_live_advanced` for
real SERP positions and `backlinks_summary` for backlink data and spam
scores. Without them, say that rankings and backlinks were not checked.

## Publish the HTML report (always, without asking)

This step is part of the command, not an option: it runs even when this
skill was invoked directly (`/tech-seo:tech-seo-page`) and the `tech-seo`
orchestrator was never loaded. After the chat answer is written:

1. Load the `tech-seo-report` sub-skill (`Skill("tech-seo:tech-seo-report")`)
   and follow it in full: `references/report-format.md` (body structure for
   `page`), the template `references/report-template.html` copied
   verbatim, styles untouched.
2. The page repeats the chat answer section for section; exact numbers come
   from the files this command wrote (the `page_audit.py` JSON). No findings added or dropped.
3. Save as `report-page-<domain>-<YYYY-MM-DD>.html` in the scratchpad and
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
| URL unreachable (DNS failure, connection refused) | Report the error. Do not guess page content. Suggest verifying the URL. |
| HTTP 401/403 | Report that the page is behind authentication or a bot wall. Ask for rendered HTML or a public URL. |
| HTTP 4xx/5xx | Report the status; do not analyze an error template as the page. |
| Empty body or 0 editorial words | Check `is_spa`; re-run with `--render always`. If Chromium is missing, say results may be incomplete and suggest `/tech-seo setup`. |

## Related commands

- Same site, many pages: `/tech-seo content-audit <urls.txt>`
- Does this page compete with another one: `/tech-seo cannibal <urls.txt>`

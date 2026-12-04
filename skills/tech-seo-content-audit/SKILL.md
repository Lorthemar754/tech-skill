---
name: tech-seo-content-audit
description: >
  Bulk content-quality audit across a list of URLs, producing a CSV of problem
  pages with per-page comments. Detects thin copy, text truncated mid-thought,
  templated boilerplate, broken heading structure, duplicated copy, missing
  spec terms, stale dates and absent E-E-A-T signals. Use when user says
  "content audit", "аудит контента", "проверь тексты", "bulk content check",
  "CSV of content problems", "thin content across site", "which pages need
  rewriting", "/tech-seo content-audit", or supplies a URL list for content
  review.
user-invocable: true
argument-hint: "<urls.txt> [--csv report.csv]"
license: MIT
metadata:
  version: "0.1.0"
  category: seo
---

# Bulk Content Audit

One CSV row per page, listing what is wrong with its text.

---

## Command

```
/tech-seo content-audit <urls.txt>
```

`urls.txt` holds one URL per line. Built for lists of roughly 50-300 pages.

---

## The word count is not the usual word count

`copy_words` counts **editorial prose only**. Navigation, listing cards,
footers and auto-generated FAQ blocks are stripped before counting.

This matters more than it sounds. On a real category page a generic parser
reported 900 words. The actual editorial copy was 182 words; the other ~718
were menu items, product names and a generated FAQ. Judged on 900 the page
passes every thin-content threshold. Judged on 182 it fails all of them.

Auto-generated store FAQs ("TOP-3 most popular products...") are measured
separately as `faq_words` because they are product-name echo, not content.
Reviews and testimonials are measured as `review_words`: they are written by
visitors, not for the page, so they never lift a page out of "thin".

---

## Detectors

| Column | Detects | Why it matters |
|---|---|---|
| `thin` | `copy_words` below the page-type minimum | Thresholds mirror `../tech-seo/references/quality-gates.md` |
| `truncated` | Copy that promises a list and never delivers it | The most common defect in migrated category text |
| `boilerplate_ratio` | Share of copy made of phrases repeated on more than max(4, 10%) of pages | >=0.7 is a template with the category name swapped in, or a page whose only "copy" is a shared widget such as a reviews block |
| `duplicate_copy_with` | Other URLs whose copy closely matches | Cross-page duplication after boilerplate removal |
| `heading_issues` | `no_h1`, `multiple_h1`, `heading_before_h1`, `no_h2_in_long_copy`, `skipped_level`, `pseudo_headings` | Read in document order, so a sidebar H3 before the H1 is caught |
| `missing_terms` | Spec/unit terms common in the page's own inventory but absent from its copy | A pump category that never says "bar" or "l/min" cannot answer the queries its inventory attracts |
| `grammar_flags` | Doubled words (not across a heading and the paragraph under it), missing space after period, space before comma, repeated punctuation | Language-agnostic, no dictionary needed |
| `stale_years` | Years two or more calendar years old | "the most popular products of 2021" on a page served in 2026 |
| `eeat` | Author and date signals present | Weighted for `article`/`info` page types |

Promise and enumeration patterns cover Russian, Ukrainian and English.

### Truncation, specifically

Zero-width padding (U+200D and similar, common in Webflow exports) is
ignored when checking how the copy ends.

The detector reads the **markup**, not the flattened text. Given:

```html
<p>When choosing a washer, look at the following parameters:</p>
<ul>
  <li>Power. this parameter depends directly on...</li>
  <li>&nbsp;</li>
</ul>
```

it reports `promise_not_delivered("the following parameters" -> 1 item)` plus
`abandoned_list_after_promise`. The prose announces several parameters and
delivers one, and the empty `<li>` is copy abandoned mid-edit. Counting
sentences instead of list elements misses this: the single item plus its own
explanation reads as two items and the defect passes.

### Site-wide defects are reported once

A heading defect present on 80%+ of pages is a template bug, not a per-page
content problem. Those move to `site_wide_heading_issues` at the top level so
they do not occupy a column on every row and bury the defects that actually
differ between pages.

---

## Workflow

1. **Crawl and measure.**
   ```
   tech-seo run content_audit.py <urls.txt> --cache-dir .tech-seo-cache \
       --csv content-report.csv --out content-audit.json
   ```
   If `/tech-seo cannibal` already ran with the same `--cache-dir`, nothing
   is re-fetched.

2. **Read the flagged pages.** The JSON's `needs_review` lists every P1/P2
   URL. For each, read `main_copy` from the corpus and form an actual
   opinion: what is the page missing, what should replace the template text,
   what would a buyer need that is not there. The script measures; you read.
   The corpus is `corpus.json` when one was built, otherwise the per-URL
   files in the cache directory (build one with
   `tech-seo run page_corpus.py <urls.txt> --cache-dir .tech-seo-cache --out corpus.json`;
   it reads cached pages and re-fetches only URLs that failed before).

3. **Write the comments.** Produce `comments.json` as
   `{"<url>": "<comment>"}` and merge it in:
   ```
   tech-seo run content_audit.py <urls.txt> --corpus corpus.json \
       --csv content-report.csv --merge-comments comments.json
   ```
   This rewrites the `comment` column without re-crawling.

4. **Hand over the CSV** and summarize the top problems in chat.

### Traffic from Search Console

Run it when the verdict depends on traffic: the user mentions traffic,
growth, GSC or queries, asks which pages to keep or remove, or asks for a
brief for the copywriter. Skip it for a pure defect scan.

```
tech-seo run gsc_pages.py <urls.txt> --out gsc.json
```

Per URL: clicks, impressions, CTR and position for the last 90 days, the 90
before and the same 90 a year earlier, a `trend` label (`growing`, `flat`,
`declining`, `no_data`) and the top 20 queries. The property is picked from
the URLs' host. Exit 2 means credentials are missing or lack the Search
Console scope: tell the user to run `tech-seo run gsc_pages.py --auth` once
(it opens the Google consent screen and saves `GSC_REFRESH_TOKEN` to the
plugin `.env`), and continue without traffic. Never print `.env` values.

### Brief for the copywriter

When the user wants the result as a brief ("ТЗ копірайтеру" / "ТЗ
копирайтеру"), follow `references/refresh-brief.md`: verdict per article
(remove / refresh only / refresh and expand), out-of-date facts, what the
article can be expanded with, in the site's language. You write the
verdicts into `verdicts.json`; the document is laid out by the script, not
by hand:

```
tech-seo run refresh_brief.py <urls.txt> --corpus corpus.json --gsc gsc.json \
    --verdicts verdicts.json --out brief.html --check-redirects
tech-seo publish brief.html
```

It refuses verdicts that leave a URL without a decision or redirect to a
removed or 404 page; `--check-redirects` also requests every 301 target.
Fix what it lists and run it again.

Flags: `--only-problems` (drop `priority=OK` rows), `--limit N`, `--delay`,
`--workers N` (parallel **processes**; `url_safety` is single-threaded by
design, never add threads).

---

## Writing the comment column

The auto-generated comment is an English fallback, not the deliverable. A
useful comment names the specific gap and the specific fix. Compare:

> Auto: `thin content: 182 words against a minimum of 400 for page type 'category'; copy is truncated`

> Yours: `The copy stops early: it announces "the following parameters" for
> choosing a washer and covers one (power). Nothing on pressure in bar, flow
> in l/min or motor type, although all of these appear in the product names
> on this page. Expand to 600-900 words, split into H2s by selection
> criterion, remove "2021" from the FAQ.`

Rules:
- Name what is missing, using evidence from the page's own inventory
- Give the target (word count, structure), not just the verdict
- One comment per page, 1-3 sentences, no boilerplate repeated across rows
- Write comments in the language of the site's content
- Every page reference is a full URL with scheme and domain
  (`https://example.com/ru/services/x`), never `/x` or `/ru/services/x`: the
  CSV is read away from the site, and a bare slug may match several URLs.
  `--merge-comments` rewrites relative paths it can resolve unambiguously
  against the URL list and warns about the rest; fix every path it lists
- If a page is genuinely fine, say so plainly instead of inventing a defect

---

## Priority

| Priority | Trigger |
|---|---|
| P1 | thin, truncated, `boilerplate_ratio >= 0.7`, or duplicated copy |
| P2 | heading issues, missing spec terms, or stale years |
| P3 | grammar flags only, or missing E-E-A-T signals |
| OK | nothing found |
| ERR | URL did not open (4xx/5xx, timeout); kept as a row so dead links in the list stay visible |

Rows sort ERR first, then P1, P2, P3, OK, and by issue count within a
priority.

---

## CSV columns

`url`, `status`, `page_type`, `h1`, `title_len`, `desc_len`, `copy_words`,
`min_words`, `thin`, `truncated`, `heading_issues`, `boilerplate_ratio`,
`templated_ratio`, `duplicate_copy_with`, `missing_terms`, `grammar_flags`,
`stale_years`, `eeat`, `priority`, `issue_count`, `comment`

Written UTF-8 with BOM so Excel opens Cyrillic correctly without an import step.

---

## Publish the HTML report (always, without asking)

This step is part of the command, not an option: it runs even when this
skill was invoked directly (`/tech-seo:tech-seo-content-audit`) and the `tech-seo`
orchestrator was never loaded. After the chat answer is written:

1. Load the `tech-seo-report` sub-skill (`Skill("tech-seo:tech-seo-report")`)
   and follow it in full: `references/report-format.md` (body structure for
   `content-audit`), the template `references/report-template.html` copied
   verbatim, styles untouched.
2. The page repeats the chat answer section for section; exact numbers come
   from the files this command wrote (`content-audit.json` and the CSV). No findings added or dropped.
3. Save as `report-content-audit-<domain>-<YYYY-MM-DD>.html` in the scratchpad and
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
| File missing or empty | Report it, show the expected format, stop |
| Some URLs 404/timeout | Continue; they get `priority=ERR` rows and are listed in the JSON's `failures`. Never describe them as thin |
| Every fetch failed | Report it; likely a bot wall, not a content problem |
| Copy extraction returns 0 words on most pages | Content is probably JS-rendered. Say so; do not report the whole site as thin |
| Page type misdetected | Note it; `page_type` drives the thin threshold, so a wrong type makes `thin` unreliable for that row |

Never report a page as thin when its copy could not be extracted. An empty
extraction and an empty page are different findings.

---

## Related commands

- Pages that duplicate each other's *inventory* -> `/tech-seo cannibal <urls.txt>`
- Deep single-page review of a flagged row -> `/tech-seo page <url>`

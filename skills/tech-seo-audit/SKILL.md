---
name: tech-seo-audit
description: >
  Checklist-driven technical SEO audit of a whole site: runs every item of
  the team's technical audit checklist (analytics, base redirects, sitemap,
  robots.txt, titles, H1, canonicals, noindex, pagination, subdomains,
  hreflang, click depth, schema.org, Open Graph, W3C validation, mobile,
  Lighthouse, HTTPS, mixed content, security headers) and answers with a
  status table per checklist item, marking items that cannot be automated.
  Use when the user says "technical audit", "техаудит", "технический аудит",
  "проверь сайт по чек-листу", "seo-audit", "/tech-seo audit", or supplies a
  homepage URL for a full technical check.
user-invocable: true
argument-hint: "<homepage url> [--max-pages N]"
license: MIT
metadata:
  version: "0.1.0"
  category: seo
---

# Technical Site Audit (checklist)

The checklist lives in `references/checklist.csv` (the team's original, in
Russian) and `references/checklist.md` (item IDs, what the script measures,
how to judge each item). Load `checklist.md` before writing the table,
`references/search-console.md` and `references/beyond-checklist.md` before
reading `search_console` / `extras` and running the explorers, and
`references/schema-fixes.md` (JSON-LD examples and documentation links)
before writing the conclusion.

## 1. Collect the facts

```
tech-seo run site_audit.py <url> --out audit.json --raw-out audit-raw.json
```

Run it in the background: on 100 pages it takes 5-15 minutes. Progress goes
to stderr. While it runs, tell the user what is being checked; do not
predict results.

What it does, in order: redirect trace of the start URL, robots.txt,
sitemap discovery plus a stratified sample of sitemap URLs, a breadth-first
crawl that respects robots.txt, a top-up to at least 10 pages of every page
type (category, product, article, info, service) from uncrawled links and
the sitemap, a file-size check of up to 200 images spread across page
types, internal and external link checks, URL
variant probes (www, HTTP, index files, trailing slash, case, `//`, random
404s), pagination and site-search probes, TLS, security headers, favicon,
subdomains from Certificate Transparency, GTM container contents, W3C HTML
and CSS validators, Chromium renders (desktop, mobile, raw HTML),
PageSpeed Insights for the homepage and one inner page, a serving-parity
probe (browser per language, browser without language, Googlebot
smartphone, browser with the site's cookies) on the home page, two inner
pages and their hreflang alternates, contradictory-indexing-signal and
pasted-markup detectors, and Search Console (sitemaps, Search Analytics,
URL Inspection of up to 20 URLs) when its credentials are set.

| Flag | Default | Use |
|---|---|---|
| `--max-pages` | 100 | Crawl budget. The checklist asks for 50-100 pages for analytics; raise for big sites |
| `--sitemap-sample` | 50 | Sitemap URLs fetched beyond the crawl, spread across sections |
| `--workers` | 4 | Parallel fetch processes. Lower to 1-2 for fragile or rate-limited hosts |
| `--max-link-checks` | 300 | Uncrawled internal link targets checked with HEAD |
| `--min-per-type` | 10 | Top every page type up to N pages; 0 turns the top-up off |
| `--max-topup` | 80 | Pages fetched at most for the top-up |
| `--max-image-checks` | 200 | Image URLs size-checked for 3.18 / 3.19; 0 turns it off |
| `--no-parity` | off | Skip the browser / Googlebot / language / cookie comparison |
| `--no-gsc` | off | Skip Search Console even when credentials are set |
| `--gsc-property` | auto | Search Console property, e.g. `sc-domain:example.com` |
| `--gsc-inspect` | 20 | URLs sent to URL Inspection (quota 2000/day per property) |
| `--no-render` | off | Skip Chromium checks (3.30, 3.31, 5.2-5.7 become `not_checked`) |
| `--no-psi` | off | Skip Lighthouse entirely (6.1) |
| `--lighthouse-local` | `fallback` | Local Lighthouse CLI: when PSI fails, `always` (skip PSI), or `never` |
| `--no-w3c` | off | Skip W3C validators (4.2, 4.3); they receive the page URL |
| `--no-subdomains` | off | Skip crt.sh (3.16) |
| `--ignore-robots` | off | Crawl disallowed URLs too |

Optional keys, read from the environment, never passed on the command line:
`PAGESPEED_API_KEY` (or `GOOGLE_API_KEY`, or `api_key` in
`~/.config/claude-seo/google-api.json`) for 6.1; `SAFE_BROWSING_API_KEY`
for 7.2; `VT_API_KEY` for 7.3. Without the last two, 7.2 and 7.3 are
ordinary manual checks (👤): do not mention the keys in the answer. Without a PSI key Google usually answers
HTTP 429; the audit then runs Lighthouse locally (`npx lighthouse`, Node.js
22.19+, the Playwright Chromium). A local run gives lab data only: say that
CrUX field data needs `PAGESPEED_API_KEY`, and that local scores depend on
this machine's CPU and network. Each run's `source` is `psi` or
`lighthouse-cli`. If both fail, report 6.1 as not checked with both errors.

If Chromium is missing, run with `--no-render` and suggest `/tech-seo setup`.

## 2. Read the result

`audit.json` holds `summary`, `items` (the checklist), `extras` (checks
beyond the checklist, same item shape) and `search_console`. Each item has:

- `signal`: `pass`, `fail`, `warn`, `info`, `manual`, `not_checked`
- `evidence`: the measured facts (URLs, counts, hop chains, samples)
- `notes`: caveats the script already knows about

The signal is a mechanical first read. Confirm or override it per
`checklist.md`. Typical overrides:

- a canonical pointing elsewhere on a filter or variant page is intended
- noindex on cart, account or thank-you pages is correct
- hidden text in a "show more" block is UI, not cloaking
- a W3C or CSS error count is noise unless the top messages matter
- `page_type` is a heuristic: a news listing typed `article` or catalogue
  pages typed `info` change which schema items apply (3.35-3.41); judge
  from the URLs in the evidence
- identical `exact_copy_groups` on product pages are often a shared template
  block, not duplicate pages; open one URL pair before calling it duplication
- a crawl that hit `--max-pages` cannot prove orphans or click depth:
  report what was measured and the coverage (`summary.crawl_exhausted`);
  `summary.type_topup.pages_by_type` says how many pages of each type the
  per-type items rest on, `short_types` the types that stayed below 10

Open `audit-raw.json` only for detail the items lack (full page list,
redirect bodies, render probes). It can be large; read with `jq`-style
extraction, not whole.

`search_console` answers parts of 3.1, 2.4, 3.3, 3.13, 3.14, 3.27 and 3.32
that used to be manual: fold them into those rows
(`references/search-console.md`). Where Search Console and the crawler
disagree about what Google gets, GSC wins on what is indexed and the
disagreement itself is a finding. Never conclude what Googlebot sees from
browser fetches: `extras.serving_parity` and URL Inspection say it.

## 2a. Explore beyond the checklist (three agents)

Spawn `tech-seo:tech-seo-explorer` three times in one message, themes
`indexing`, `markup`, `render`, as `references/beyond-checklist.md` says.
While they run, draft the checklist tables. When they return, read their
`explore-<theme>.json` files, filter, merge and spot-check per that
reference. If the agent type is unavailable (plugin not reloaded), say so
in "Не проверено" and continue with `extras` only.

## 2b. Screenshots

Only for defects a person must see (overlays, overflow, unreadable text,
visible layout or copy breakage, wrong language shown, an undesigned 404),
one per defect type, never for passing items or invisible facts. Build
`shots.json` and run `tech-seo run screenshots.py --spec shots.json --out
shots-result.json --dir shots/` (rules in `references/beyond-checklist.md`).

## 3. Write the answer

Answer in the user's language. For a Russian-speaking user, copy the item
names verbatim from `checklist.csv` so the table can be pasted back into the
team's sheet.

Start with two lines: site, date, pages crawled / sitemap URLs, which steps
were skipped (including Search Console or explorers). Then one table per checklist section, in checklist order,
every row present, including those that could not be checked:

```
### 3. <section name>

| № | Item | Priority | Status | Result |
|---|---|---|---|---|
| 3.5 | <item text from checklist.csv> | 1 | ✅ | Title present on all 98 checked pages |
| 3.9 | ... | 1 | ❌ | No H1 on 4 of 98 pages: /vakansi/, /servis-tesla/, ... |
| 3.20 | ... | 1 | 👤 | Needs a manual run-through: <what to click> |
```

Status icons (translate the legend into the user's language once, above the
first table):

| Icon | Meaning |
|---|---|
| ✅ | OK |
| ❌ | Error, must fix |
| ⚠️ | Remark, should fix or verify |
| ℹ️ | Information / not applicable |
| 👤 | Cannot be automated: manual check, say how |
| ⛔ | Not checked this run: say why (skipped step, timeout, failed request) |

Result column rules:

- One or two sentences with the evidence: counts over the checked total,
  1-3 example URLs (relative paths are fine), the hop chain for redirects.
- For 👤 and ⛔, say exactly what the person has to do or configure
  (e.g. "GSC -> Security & Manual Actions", "set PAGESPEED_API_KEY").
- Never state a result for an item that was not measured.
- Keep URLs, header names, tag names and schema types as they are.
- A screenshot that proves the row goes at the end of the cell as a link:
  `[скриншот](https://img...)`.

After the seven checklist sections, two more, in this order:

- `### Search Console`: a plain table "Что проверено | Результат" from
  `search_console` (`references/search-console.md`). If it was skipped,
  one line why (no credentials, no access to the property).
- `### Вне чек-листа` (English: "Beyond the checklist"): the script
  `extras` with a non-pass signal and the kept explorer findings, numbered
  `В.1`, `В.2`... with columns № / Находка / Важность / Где / Доказательство
  (`references/beyond-checklist.md`).

## 4. Conclusion (after the tables)

Head this part "Conclusion" in the user's language (Russian: `## Вывод`),
nothing else. The tables describe; the conclusion tells people what to do.
Write it for the developer, content manager and SEO who will act on it, in
the user's language, as four blocks in this order, headed by name without
numbers (Russian: "Технические правки", "Контент", "Проверить вручную",
"Не проверено"). Walk
`../tech-seo/references/thinking-framework.md` first: a robots.txt or
noindex blocker outranks every tag fix.

Everywhere in the conclusion, write page URLs in full, with scheme and domain
(`https://www.example.com/blog/page/2/`, never `/blog/page/2/`). Give 2-3
example URLs and the total ("and 14 more pages"); the full list stays in
`audit-raw.json`.

Sort each item into exactly one block by who fixes it. An item with both a
template defect and per-page copy goes into both blocks, each with its part.
`В.n` findings join the blocks too: by `owner`, priority from `severity`
(critical/high -> 1, medium -> 2, low -> 3), entry headed `**В.n <name>.**`.

### Technical fixes

Every ❌ and ⚠️ item a developer fixes (server, CMS, templates, markup),
grouped under **Priority 1**, **Priority 2**, **Priority 3** from the
checklist; within a group, sitewide before single-page. One entry per item:

```
**<№> <short item name>.** <what is wrong, one clause, with full URLs>. <what to do: the target state>.
```

State the target state as an instruction ("set up a single 301 straight to
www", "leave one canonical tag", "remove the link from the sitemap index"),
not as a restated finding. Worked examples of the rewrite:

| Result column (table) | Conclusion entry |
|---|---|
| Main mirror is https://www. Two-redirect chain: http://example.com/ → 301 https://example.com/ → 301 https://www.example.com/. A single 301 straight to www is needed | Main mirror is https://www.example.com/. Chain of two redirects: http://example.com/ → 301 https://example.com/ → 301 https://www.example.com/. Set up a single 301 from every http and non-www variant straight to https://www.example.com/ |
| Yoast sitemap_index.xml: 9 sitemaps, 1 730 URLs. All 50 sampled URLs are 200 with no noindex. The index lists https://shop.example.com/, which is an HTML page, not XML: remove it. GSC submission: check manually | Remove the link to the HTML page https://shop.example.com/ from the Yoast sitemap index https://www.example.com/sitemap_index.xml (GSC submission goes to the manual block) |
| /blog/page/2/, /catalog/page/2/, /page/3/ and others carry two canonical tags. On /projects/page/2/, /3/, /7/ canonical points to page 1, not to itself | On pagination pages, e.g. https://www.example.com/blog/page/2/ and https://www.example.com/catalog/page/2/, there are two canonical tags: leave one. Make that canonical self-referencing: https://www.example.com/projects/page/2/ must point to itself, not to https://www.example.com/projects/ |

Markup items (3.32-3.44): add under the entry a JSON-LD (or meta tag)
example built for one real URL of the site from
`references/schema-fixes.md`, filled with values the audit saw on that
page, plus the documentation links listed there for that type. One example
per type, not per page.

### Content

Findings a copywriter or content manager fixes: duplicate or near-duplicate
copy (3.3), empty and placeholder pages (3.23), titles, descriptions and H1
that need individual text rather than a template fix (3.5-3.9), alt texts to
write (3.17). Copy the Result text of the item as it is, including "open and
check" advice; change only the URLs, to full ones. Example:

> **3.3** Identical text on three projects (https://www.example.com/project/a/,
> https://www.example.com/project/b/, https://www.example.com/project/c/).
> The text of https://www.example.com/projects/ matches
> https://www.example.com/project/d/ (Jaccard 1.0). The projects probably
> have no description of their own, only a shared template block. Open and check.

### Check manually

Every 👤 item and every manual part of an automated item that Search
Console did not answer (sitemap submission and slash form only when
`search_console` was skipped; forms protected server-side, which noindex
pages are important; the reports in `not_available_via_api`). 7.2 and 7.3 without API
keys belong here as plain manual checks (Safe Browsing site status,
VirusTotal), not in "Not checked". One entry each: what to
check, where (full URL or the GSC report path), what counts as a problem.

### Not checked

⛔ items and the reason (skipped step, timeout, failed request), one short
list, plus Search Console or explorer themes that did not run. Add one line on coverage when a per-type item rests on few pages
(`summary.type_topup.short_types`), e.g. "articles: 3 pages checked, the
blog has no more".

Do not add a separate "how to verify" line per recommendation. The answer
ends with the "Not checked" block (then the report link): no "where
to start", summary, next-review or leading-indicator paragraph, even though
the thinking framework's GROW step suggests one.

## 5. Publish the HTML report (always, without asking)

This step is part of the audit, not an option: it runs even when the audit
was invoked directly (`/tech-seo:tech-seo-audit`) and the `tech-seo`
orchestrator was never loaded. After the chat answer is written:

1. Load the `tech-seo-report` sub-skill (`Skill("tech-seo:tech-seo-report")`)
   and follow it in full: `references/report-format.md`, the template
   `references/report-template.html` copied verbatim, styles untouched.
2. The page repeats the chat answer (header lines, every section table,
   the conclusion with its four blocks and JSON-LD examples). Exact numbers
   come from `audit.json`; no findings added or dropped.
3. Save as `report-audit-<domain>-<YYYY-MM-DD>.html` in the scratchpad and
   publish with `tech-seo publish <file>` from the main session (a subagent
   cannot make the POST). It uses the shared `get-html-report` publisher
   and server; do not use the `get-html-report` dark style, and do not
   offer `/get-html-report` separately.
4. End the chat answer with one line: `Отчёт: <link>` (in the user's
   language). Keep the `documentId`: a correction re-publishes with
   `--document-id`, so the link stays the same.

Skip only when the audit stopped on an error (exit 1 / exit 3). If
publishing fails (credentials missing, 401, timeout), the chat answer
stands; add one line saying why there is no link, per the
`tech-seo-report` error table.

## Hard rules

Inherit every hard rule of the `tech-seo` orchestrator: no HowTo, FAQPage
at Info only, INP never FID, no Core Web Vitals values that were not
measured, no content claims when a fetch failed. SearchAction and
SiteNavigationElement are Info: no Google feature uses them.

Never write what Google or Googlebot sees, indexes or cannot reach from
crawler (browser) data alone: check `extras.serving_parity` (Googlebot
profile) and `search_console.inspection` first (shop-one.example: browsers were
redirected from the RU pages, Googlebot got 200 and the pages were
indexed). Tags are counted from parsed HTML only; a tag inside an HTML
comment does not exist.

## Error handling

| Scenario | Action |
|---|---|
| Exit 1: start URL unreachable or not 200 | Report the error; ask for the correct homepage; do not audit |
| Exit 3: runtime not ready | Suggest `/tech-seo setup` |
| Most pages 403 / 429 | The host blocks the crawler: rerun with `--workers 1`; report the blocked share |
| A step returns `error` in its evidence | Mark only the dependent items ⛔ and finish the rest |

## Related commands

- One page in depth: `/tech-seo page <url>`
- Competing and duplicate pages: `/tech-seo cannibal <urls.txt>`
- Content defects across pages: `/tech-seo content-audit <urls.txt>`

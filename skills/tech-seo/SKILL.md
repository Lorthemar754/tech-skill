---
name: tech-seo
description: >
  Technical and content SEO toolkit: deep single-page analysis, keyword
  cannibalization and duplicate-page detection across a URL list, and bulk
  content-quality audits with a CSV of problem pages, and a checklist-driven
  technical audit of a whole site. Routes `/tech-seo page`, `/tech-seo cannibal`,
  `/tech-seo content-audit`, `/tech-seo audit`, `/tech-seo setup` and
  `/tech-seo doctor`. Use when the user asks for a page SEO review, duplicate
  or competing pages, thin or truncated copy across many pages, a technical
  site audit against the checklist, or supplies a URL or a URL list for SEO
  review.
user-invocable: true
argument-hint: "[page|cannibal|content-audit|audit|report|setup|doctor] [url | urls.txt]"
license: MIT
metadata:
  version: "0.1.0"
  category: seo
---

# Tech SEO

**Invocation:** `/tech-seo <command> <argument>`.

**Runtime:** run bundled Python tools only through `tech-seo run <script.py>`.
Plugin installs put `bin/tech-seo` on `PATH`; in a source checkout use
`./bin/tech-seo`. Never call bundled scripts with a bare Python interpreter,
and never fetch pages with curl, wget or ad-hoc HTTP: every fetch goes through
the SSRF-safe fetcher in `scripts/url_safety.py`.

## Commands

| Command | Sub-skill | What it does |
|---|---|---|
| `/tech-seo page <url>` | `tech-seo-page` | Deep single-page analysis with score card and JSON-LD suggestions |
| `/tech-seo cannibal <urls.txt>` | `tech-seo-cannibal` | Pages that compete with each other: shared inventory, copy, titles |
| `/tech-seo content-audit <urls.txt>` | `tech-seo-content-audit` | CSV of content defects with a per-page comment |
| `/tech-seo audit <homepage>` | `tech-seo-audit` | Whole-site technical audit against the checklist, one status row per item |
| `/tech-seo report` | `tech-seo-report` | Publish (or update) the HTML report of the last deliverable and return the link |
| `/tech-seo setup` | this skill | Create or refresh the isolated Python runtime and Chromium |
| `/tech-seo doctor` | this skill | Check runtime readiness without changing anything |

For `page`, `cannibal`, `content-audit`, `audit` and `report`, load the
sub-skill and follow it. A single URL with no command routes to `page`, unless the user asks
for a technical audit, a site check or "the checklist", which routes to
`audit`; a `.txt`/`.csv` file of URLs
with no command: ask whether the user wants duplicates (`cannibal`), content
defects (`content-audit`), or both.

### Both list commands on one file

`cannibal` and `content-audit` share one crawl. Run them with the same
`--cache-dir .tech-seo-cache` and the second run fetches nothing. When the
user asks for both, crawl once first:

```
tech-seo run page_corpus.py <urls.txt> --cache-dir .tech-seo-cache --out corpus.json
```

then spawn the `tech-seo-cannibal` and `tech-seo-content-audit` agents in
parallel, both pointed at `corpus.json`. Two agents crawling the same site
at once doubles the load on it for no gain.

## Runtime setup

Run setup only when the user invokes `/tech-seo setup` or explicitly asks to
repair dependencies. Execute `tech-seo setup`, then report core and Chromium
status separately. `tech-seo setup --skip-browser` installs the core runtime
without Chromium (rendered-page features then stay unavailable).

For diagnosis run `tech-seo doctor --json`; its output omits absolute paths
and environment values on purpose.

If any `tech-seo run` command says setup is required, suggest
`/tech-seo setup`. Do not improvise a `pip install`, and do not fall back to
global or user-site packages.

## Shared references

Loaded on demand by the sub-skills, all in `references/` next to this file:

| File | Used for |
|---|---|
| `quality-gates.md` | Word-count minimums per page type, title/description/alt rules |
| `schema-types.md` | Active, retired and deprecated Schema.org types |
| `eeat-framework.md` | E-E-A-T signals and scoring |
| `cwv-thresholds.md` | LCP / INP / CLS thresholds and common bottlenecks |
| `thinking-framework.md` | How findings become recommendations |

JSON-LD templates live in `schema/templates.json` at the plugin root.

## Hard rules

- Never recommend HowTo schema (rich results removed September 2023).
- FAQPage: Google retired FAQ rich results for all sites on May 7, 2026.
  Flag existing FAQPage at Info, do not recommend removing it, do not
  recommend adding it for SERP benefit, and do not claim an AI-citation
  benefit. Use QAPage for genuine user Q&A.
- All Core Web Vitals references use INP, never FID.
- Core Web Vitals cannot be measured from HTML. Flag risks; never state
  measured values you do not have.
- Never describe a page's content from its URL when the fetch failed.

## Output language

Answer in the language the user writes in. Keep URLs, domains, HTML tags,
HTTP headers, metric and standard names (LCP, INP, CLS, E-E-A-T, hreflang,
JSON-LD), code, schema.org values, JSON keys, file names and commands as
they are. Keywords and queries under analysis stay in the site's language.

## Error handling

| Scenario | Action |
|---|---|
| Unknown command | List the commands above and suggest the closest one |
| URL unreachable | Report the error, suggest checking the URL; do not guess content |
| Runtime not ready | Suggest `/tech-seo setup` |
| A parallel agent fails | Report the part that succeeded and name the part that failed |

## Published report

Every finished deliverable (a page review, a duplicate list, a content
audit, a site audit) is also published as an HTML page, without asking:
load the `tech-seo-report` sub-skill and follow it (template, markup,
`tech-seo publish`), then end the chat answer with the link. The page
repeats the chat answer; it never adds or drops findings.

A correction to a report published in this conversation re-publishes with
`--document-id`, so the link stays the same. Do not use the global
`get-html-report` skill or its dark style for these reports, and do not
offer `/get-html-report` separately.

Skip publishing for setup, doctor, data-fetch steps and errors. If
publishing fails (skill missing, credentials missing, server error), the
chat answer stands; add one line saying why there is no link.

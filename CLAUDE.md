# Tech SEO

A Claude Code plugin for technical and content SEO. Four analyses, one
shared fetch-and-extract layer:

- `/tech-seo page <url>`: deep single-page review
- `/tech-seo cannibal <urls.txt>`: pages that compete with each other
- `/tech-seo content-audit <urls.txt>`: CSV of content defects per page
- `/tech-seo audit <homepage>`: whole-site technical audit against the checklist

Scripts measure; the model judges. Every script emits facts as JSON (or CSV)
and leaves intent, prioritisation and the written verdict to the skill.

## Layout

```
tech-seo/
  .claude-plugin/
    plugin.json                 # Plugin manifest
    marketplace.json            # Local marketplace entry
  bin/tech-seo                  # Launcher: finds Python 3.10+, execs scripts/runtime.py;
                                #   `tech-seo publish` runs the report publisher with Node
  .env.example                  # HTML_REPORT_* and GOOGLE_CLIENT_* / GSC_REFRESH_TOKEN (copy to .env)
  skills/
    tech-seo/                   # Orchestrator: routing, runtime setup, hard rules
      SKILL.md
      references/               # Shared knowledge, loaded on demand
        quality-gates.md        #   word-count minimums, title/desc/alt rules
        schema-types.md         #   active / retired / deprecated schema types
        eeat-framework.md       #   E-E-A-T signals and scoring
        cwv-thresholds.md       #   LCP / INP / CLS thresholds, bottlenecks
        thinking-framework.md   #   findings -> recommendations method
    tech-seo-page/SKILL.md
    tech-seo-cannibal/SKILL.md
    tech-seo-content-audit/
      SKILL.md
      references/refresh-brief.md #   keep/remove verdicts + copywriter brief format
    tech-seo-report/            # HTML report: build from the template, publish, return the link
      SKILL.md
      references/
        report-template.html    #   HTML shell (styles + status filter), do not edit per report
        report-format.md        #   markup vocabulary, structure per command, publishing
        api.md                  #   HTML Share ingest API and error bodies
    tech-seo-audit/
      SKILL.md
      references/
        checklist.csv           #   the team's checklist, verbatim (Russian)
        checklist.md            #   item ID -> evidence keys -> how to judge
        schema-fixes.md         #   JSON-LD examples + docs links for markup fixes
        search-console.md       #   what the GSC API shows and how each block feeds the checklist
        beyond-checklist.md     #   extras, the three explorers, screenshot rules
  agents/
    tech-seo-explorer.md        # Free-form audit findings per theme (indexing / markup / render), verified
    tech-seo-cannibal.md        # Intent judgement over cannibal_scan clusters
    tech-seo-content-audit.md   # Per-page comments over content_audit rows
  scripts/
    runtime.py                  # setup / doctor / run (stdlib only, allowlisted dispatch)
    url_safety.py               # SSRF policy, DNS pinning, Playwright route guard
    fetch_page.py               # Safe HTTP fetch, deterministic decoding
    render_page.py              # Playwright render for SPA shells, trafilatura, htmldate
    parse_html.py               # Generic SEO element parser (meta, links, images, schema)
    page_corpus.py              # URL list -> PageRecords (editorial copy, items, headings)
    page_audit.py               # Single-page fact sheet (uses page_corpus + content_audit)
    cannibal_scan.py            # Pairwise overlap, boilerplate filter, clustering
    content_audit.py            # Per-page content detectors -> CSV
    site_audit.py               # Checklist audit orchestrator: facts per item ID
    site_crawl.py               # BFS crawl, per-page checklist facts, link checks
    site_probes.py              # Redirect variants, robots, sitemaps, TLS, headers, W3C
    render_checks.py            # Chromium desktop/mobile/no-JS comparisons
    pagespeed.py                # PageSpeed Insights (Lighthouse + CrUX), local Lighthouse fallback
    gsc_pages.py                # Search Console clicks/queries per URL, trend; --auth issues the token
    gsc_audit.py                # Site audit view of Search Console: sitemaps, Search Analytics, URL Inspection
    screenshots.py              # Evidence screenshots (element clip / one viewport), desktop default, lossless PNG, upload to image host
    refresh_brief.py            # Copywriter refresh brief (HTML) from corpus + GSC + verdicts.json
  hooks/                        # PostToolUse JSON-LD validation on Edit/Write
  schema/templates.json         # JSON-LD templates for schema suggestions
  tests/                        # pytest, offline
```

### Dependency graph

```
url_safety  <-  fetch_page  <-  page_corpus  <-  cannibal_scan
     ^              ^               ^        <-  content_audit
     |              |               |                 ^
render_page    parse_html           +---- page_audit -+
                                    ^
          site_probes, render_checks, pagespeed <- site_crawl <- site_audit

  fetch_page <- refresh_brief  (reads corpus.json, gsc.json from gsc_pages)
```

`page_corpus.fill_record()` is the single extraction path. Anything that
needs editorial copy, listing items, headings or page type calls it, so the
analyses never disagree about the same page.

## Development rules

- Run bundled scripts through `tech-seo run <script.py>`; a new script must be
  added to `ALLOWED_CORE_SCRIPTS` in `scripts/runtime.py` or it cannot run.
- Scripts have a module docstring, an argparse CLI, JSON (or CSV) output, and
  documented exit codes.
- Keep SKILL.md files under 500 lines; reference files focused and under
  ~200 lines.
- Kebab-case skill directories, prefixed `tech-seo-`.
- Agents are invoked with the Agent tool, never via Bash.
- Changing `requirements.txt` marks the runtime stale; users re-run
  `tech-seo setup`.
- When changing what `page_corpus` extracts, bump `RECORD_SCHEMA` so cached
  records from the old parser are re-fetched.
- Page type comes from what a page declares (JSON-LD, microdata, `og:type`,
  CMS body classes) and how it links (cards, links to its own children),
  never from folder names such as /news/ or /blog/: they differ per site.
- Test with `python3 -m pytest tests/` (install `requirements-dev.txt` into
  a virtual environment first). Tests are offline; keep them that way.
- Every regression test names the real-site false positive it reproduces.

## Security rules

- Every network request to a user-supplied URL goes through
  `scripts/url_safety.py`: `validate_url_strict()` plus the pinned request
  helpers, or `make_safe_playwright_route_handler()` inside Playwright.
- One documented exception: the local Lighthouse fallback in
  `scripts/pagespeed.py` runs Chrome through `npx lighthouse`, which the
  Playwright route guard cannot reach. The start URL and its redirects are
  validated through `fetch_page` first and Lighthouse starts at the
  validated final URL; do not add other unguarded browser or CLI fetches.
- `url_safety` pins DNS under a non-blocking lock. Parallelism uses
  processes (`--workers`), never threads.
- No hardcoded paths; resolve relative to `os.path.dirname(os.path.abspath(__file__))`.
- Never commit credentials or `.env` files. `.env.example` lists the keys
  with empty values; the real `.env` in the plugin root is git-ignored.
- HTTP Basic Auth for a closed staging site comes from `HTTP_AUTH_HOST` /
  `HTTP_AUTH_USER` / `HTTP_AUTH_PASSWORD` (environment or `.env`).
  `url_safety` sends it only to that exact host: `safe_requests_get` /
  `safe_requests_head` attach it, `playwright_http_credentials()` scopes it
  to one origin in Chromium. Never pass credentials on the command line or
  print them. PSI, local Lighthouse and the W3C validator cannot log in.
- `gsc_pages.py` calls only the fixed Google OAuth and Search Console
  endpoints; audited URLs are query parameters, never fetched, so it does
  not go through `url_safety`.
- `screenshots.py` opens audited URLs only through Playwright with the
  `url_safety` route guard, and POSTs images only to the configured
  `SCREENSHOT_UPLOAD_URL` (https) with `SCREENSHOT_UPLOAD_TOKEN`; the token
  is never printed.
- Publishing a report is a POST to the team's own HTML Share server
  (`HTML_REPORT_API_URL`), not to a user-supplied URL; it goes through the
  shared `~/.claude/skills/get-html-report/bin/publish-report.mjs` only
  (`bin/tech-seo publish`; not bundled, `HTML_REPORT_PUBLISHER` overrides).

## Language

All text inside the project (code, comments, docs, skill instructions,
script output) is English. Regex patterns and test fixtures keep the
Russian/Ukrainian strings they match, because the detectors are built for
sites in those languages. `skills/tech-seo-audit/references/checklist.csv`
stays in Russian: it is the team's checklist as data, and its item names are
copied verbatim into the audit table.

## Extending

- A new analysis = a script in `scripts/` + an allowlist entry + a
  `skills/tech-seo-<name>/SKILL.md` + a row in the orchestrator's command
  table + tests.
- A new page-level check belongs in `page_audit.audit_html()` (single page)
  or `content_audit.audit()` (corpus-wide); corpus-dependent checks
  (boilerplate, duplication) cannot run on one page.
- A new language: extend the stoplist in `cannibal_scan.py` and the promise,
  FAQ, declared-count and UI-phrase patterns in `page_corpus.py` and
  `content_audit.py`, with fixtures from a real site.

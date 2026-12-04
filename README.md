# Tech SEO

A Claude Code plugin for technical and content SEO.

| Command | What you get |
|---|---|
| `/tech-seo page <url>` | Score card, prioritized issues, recommendations, ready-to-paste JSON-LD |
| `/tech-seo cannibal <urls.txt>` | A list of pages that compete with each other, with the evidence, an intent verdict and a remedy per cluster |
| `/tech-seo content-audit <urls.txt>` | A CSV with one row per page: thin or truncated copy, templates, duplicates, heading defects, missing terms, and a written comment |
| `/tech-seo audit <homepage>` | The technical audit checklist run against the whole site: a status table per checklist item, manual items marked with what to check by hand |
| `/tech-seo report` | Publishes (or updates) the HTML report of the last result on the team's HTML Share server; every result above is published automatically |
| `/tech-seo setup` | Creates the isolated Python runtime and installs Chromium |
| `/tech-seo doctor` | Checks the runtime without changing it |

`urls.txt` is one URL per line (a CSV/TSV export works; the first column is
read). The list commands are built for roughly 50-300 pages and share one
crawl cache, so running both on the same list fetches each page once.

## What makes it different

- **Editorial word count.** Navigation, product cards, footers and generated
  FAQs are removed before counting. A category page a generic crawler calls
  900 words is often 180 words of real copy.
- **Inventory-based duplicate detection.** Two categories with different
  text that list the same products are duplicates; text similarity cannot
  see that.
- **Truncation read from markup.** Copy that announces "the following
  parameters" and delivers one list item is flagged.
- **Boilerplate filtered first.** Menus and templated copy that repeat across
  the site are not reported as duplication.
- **SSRF-safe fetching.** Every request validates the target, pins DNS and
  refuses private, loopback and metadata addresses, including after
  redirects and inside Chromium.

## Install

Requires Python 3.10+.

As a local plugin marketplace:

```
/plugin marketplace add /path/to/tech-seo
/plugin install tech-seo@tech-seo
```

Then, in Claude Code:

```
/tech-seo setup
```

`setup` builds a private virtual environment (it never touches global
packages) and installs Chromium for rendering JS-built pages. Use
`tech-seo setup --skip-browser` from a shell for a core-only runtime.

From a source checkout, run tools with `./bin/tech-seo run <script.py> ...`.

### Report server

Every result is also published as an HTML page on an
HTML Share instance. Copy
`.env.example` to `.env` in the plugin root (or put the same keys in the
`.env` of the project you work in) and fill in:

```
HTML_REPORT_API_URL=https://reports.example.com   # no trailing slash
HTML_REPORT_TOKEN=hw_...                          # admin panel, API tokens tab
```

`.env` is git-ignored. Publishing needs Node.js 18+ (`tech-seo publish`);
without credentials or Node the analysis still runs and the answer says why
there is no link. Check a report without sending it:
`./bin/tech-seo publish report.html --dry-run`.

### Environment variables

| Variable | Effect |
|---|---|
| `TECH_SEO_PYTHON` | Python 3.10+ executable used to bootstrap the runtime |
| `TECH_SEO_DATA_DIR` | Where the virtual environment and Chromium live |
| `PAGESPEED_API_KEY` | PageSpeed Insights key for the Lighthouse item of `audit` (falls back to `GOOGLE_API_KEY`, then claude-seo's `~/.config/claude-seo/google-api.json`). Without it, `audit` runs Lighthouse locally via `npx` (Node.js 22.19+), lab data only |
| `CHROME_PATH` | Chrome for the local Lighthouse run (default: the Chromium installed by `setup`) |
| `SAFE_BROWSING_API_KEY` | Google Safe Browsing lookup in `audit` (malware item) |
| `VT_API_KEY` | VirusTotal domain report in `audit` (antivirus item) |
| `HTML_REPORT_API_URL`, `HTML_REPORT_TOKEN` | HTML Share server and token for published reports (environment or `.env`) |

## Running the scripts directly

```
tech-seo run page_audit.py https://example.com/page/ --out page.json
tech-seo run page_corpus.py urls.txt --cache-dir .tech-seo-cache --out corpus.json
tech-seo run cannibal_scan.py urls.txt --corpus corpus.json --out dupes.json
tech-seo run content_audit.py urls.txt --corpus corpus.json --csv report.csv --out audit.json
tech-seo run site_audit.py https://example.com/ --out site-audit.json --raw-out site-audit-raw.json
```

Each script prints `--help`.

## Development

```
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

See `CLAUDE.md` for architecture and contribution rules.

## Origin and license

Derived from [Claude SEO](https://github.com/AgriciDaniel/claude-seo)
(MIT, © 2026 agricidaniel): the `seo-page`, `seo-cannibal` and
`seo-content-audit` skills with the scripts, references, hooks and tests they
depend on; `pagespeed.py` is trimmed from its `pagespeed_check.py`. MIT licensed; see `LICENSE`.

Publishing uses the shared get-html-report skill
(`get-html-report`, MIT), installed once in `~/.claude/skills/get-html-report`;
it is not bundled here (`HTML_REPORT_PUBLISHER` overrides the path).

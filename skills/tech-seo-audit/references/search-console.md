# Search Console in the audit

`site_audit.py` calls `gsc_audit.collect()` when `GSC_REFRESH_TOKEN` (scope
`webmasters.readonly`) and the OAuth client are configured; the result is
`audit.json` -> `search_console`. Without credentials it reads
`{"skipped": true, "error": ...}` and the manual items stay manual. The
property is picked from the account (`--gsc-property` overrides).

GSC is Google's own view. The crawler is one browser without cookies. When
the two disagree, the disagreement is the finding, and GSC wins on what
Google indexed. Never write "Google does not see X" from crawler data alone.

## What the API gives, and where it goes

| Block | Key | Use for | Judge by |
|---|---|---|---|
| Sitemaps | `sitemaps.submitted[]` | 3.1 (submission), 4.1 | Every sitemap in robots.txt submitted; `with_errors` empty; `last_downloaded` recent (`stale` = older than 30 days). `submitted_not_declared`: a submitted sitemap (e.g. `/uk/sitemap.xml`) missing from robots.txt: add the line. `contents.submitted` is the URL count; Google no longer reports indexed counts here |
| Search Analytics | `search_analytics.by_language` | 3.27, language versions | Clicks / impressions / URLs per language folder; a version with near-zero impressions is the real "not visible" signal |
| | `junk_with_impressions` | 3.3, 3.12, 2.2, 2.6, 2.7 | Parameter, `index.php`, uppercase, `//`, http/www URLs that Google shows in search: duplicates that made it into the index. Report count per reason and the top URLs |
| | `slash_pairs`, `form_with_more_clicks` | 2.4 | Which slash form carries the traffic; keep that form when changing the policy |
| | `lost_traffic` | 3.10, 3.11 | URLs with clicks that now 404 or redirect for the crawler. If URL Inspection says the same URL is indexed with 200, the redirect is browser-only (see serving parity) |
| | `not_in_sitemap_with_clicks` | 3.1 | Pages earning clicks that the sitemap omits |
| | `search_appearance[]` | 3.32, 3.39 | Rich results actually shown (PRODUCT_SNIPPETS, REVIEW_SNIPPET, MERCHANT_LISTINGS...). Proof that markup works, or that it never shows |
| | `devices[]` | 5.x context | Mobile share of clicks |
| URL Inspection | `inspection.results[]` | 3.13, 3.14, 3.27, 3.32 | Up to `--gsc-inspect` (default 20) URLs: home, hreflang alternates, noindex / canonical-elsewhere pages, one per page type |
| | `not_indexed` | 3.14, 3.28 | `coverageState` says why ("URL is unknown to Google", "Crawled - currently not indexed", "Alternate page with proper canonical tag"). Unknown important pages = discovery problem (links, sitemap) |
| | `canonical_mismatch` | 3.13 | Google chose another canonical than the page declares: duplicates or weak signals |
| | `crawled_as_desktop` | 5.x | The site is still crawled by the desktop bot |
| | `rich_result_issues` | 3.32, 3.39, 3.40 | What Rich Results Test would say: replaces the manual check for the inspected URLs. Quote `message` and `count` |
| | `fetch_problems`, `blocked_by_robots` | 3.2, 2.x | Google failed to fetch or robots.txt blocks it |

API quota: URL Inspection 2000 per day and 600 per minute per property.
On HTTP 429 the script stops inspecting and records `inspection.error`.

## What the API does not give (stays manual)

`not_available_via_api` lists them with the GSC menu path: the Page
indexing report totals, Crawl stats, the Core Web Vitals report, Manual
actions (7.4), Security issues (7.5), Links, Removals, the HTTPS report.
Put them in "Check manually" with the path.

## Writing it up

- After the checklist tables add `### Search Console` with a plain table
  (what was checked | result), five to ten rows: sitemaps, traffic by
  language, junk URLs in search, slash form, lost traffic, rich results
  shown, inspection verdicts.
- Feed the facts into the checklist rows they answer (3.1 submission, 2.4
  slash form, 3.32 rich results) instead of leaving them 👤.
- A GSC fact that contradicts a crawler fact is a finding in "Вне
  чек-листа" with both sides quoted.

# Technical audit checklist: item map

`checklist.csv` (next to this file) is the checklist as the team keeps it,
in Russian. This file maps each row to the `items` key in `audit.json`, says
what the script measured, and how to judge it. IDs are `section.row` of
`checklist.csv`; the unnumbered second row of section 1 is `1.2`. When a row
is added to or removed from the CSV, renumber this file and the `items[...]`
keys in `scripts/site_audit.py` together (the test asserts 74 rows).

Per-type checks (3.32-3.44 and the page-level rows) run on the crawl plus a
top-up of up to `--min-per-type` (default 10) pages of every page type;
`summary.type_topup.short_types` lists types that stayed below it.

Legend for **Can automate**: `yes` = the script decides it; `partial` = the
script gives evidence, a human confirms part of it; `no` = needs access or a
human run-through the script does not have.

## 1. Analytics

| ID | Checks | Can automate | Judge by |
|---|---|---|---|
| 1.1 | GA / GTM on every page | yes | `pages_without_ga_gtm` over `pages_checked` (crawl + sitemap sample, 50-150 pages). A GTM container counts as installed; GA4 inside GTM is invisible in HTML |
| 1.2 | No duplicate GA / GTM code | partial | `examples` = IDs loaded twice on one page (fail). `ga4_ids_both_direct_and_in_gtm` = a GA4 ID both hard-coded and inside the GTM container: possible double count, confirm in GTM |

## 2. Base redirects

Every probe row shows the hop chain. `result` values: `permanent` (301/308
to the expected URL), `redirect_to_404`, `not_found`, `temporary` (302/307),
`chain` (2+ hops), `permanent_elsewhere`, `duplicate` (the variant itself
answers 200), `canonicalized` (200 with a canonical to the main URL), `error`.

| ID | Checks | Can automate | Judge by |
|---|---|---|---|
| 2.1 | www / non-www, one main mirror | yes | Both variants must end at `main_mirror` in one 301. `chain` via http://www is a warning (two hops). A variant without DNS is fine |
| 2.2 | index.php / index.html / home.php / home.html | yes | 301 to `/`, or 404. 200 is a duplicate homepage |
| 2.3 | HTTP -> HTTPS | yes | Every http:// probe 301s to the same path on https://. `error` means port 80 is closed |
| 2.4 | Trailing slash policy | partial | The other slash form 301s or 404s. Which form to keep needs GSC traffic data (manual note) |
| 2.5 | Deleted pages give 404 / 410 | yes | Random suffix, random segment and swapped first segment all return 404/410. 200 = soft 404; redirect to home = soft 404 |
| 2.6 | Case variants do not duplicate | yes | Upper-case path 301s to lower case or 404s |
| 2.7 | Repeated slashes | yes | `//` at the end, in the middle and after the host 301 to the clean URL or 404 |

## 3. Base checks

| ID | Checks | Can automate | Judge by |
|---|---|---|---|
| 3.1 | XML sitemap exists, submitted in GSC | partial | `files` valid, `sample_problems` (non-200, redirect, noindex, canonical elsewhere) in the sample, `sample_page_types` covers the site's templates. Compare `sections` with the hreflang targets: a language folder (e.g. /ua/) absent from every sitemap is a fail. GSC submission is manual unless the `seo-google` skill is configured |
| 3.2 | robots.txt without errors | yes | status 200, `text/plain`, no `issues`. Read `text_head`: no `Disallow: /` for everyone, no blocked sections that should rank |
| 3.3 | No duplicate content on different URLs | partial | `exact_copy_groups`, `near_duplicates` (Jaccard >= 0.8 on editorial copy), `url_variants_answering_200`. Deep check: `/tech-seo cannibal` |
| 3.4 | Human-readable URLs | yes | `by_issue` share. Cyrillic (`non_ascii`) URLs on RU/UA sites are allowed but transliteration is the norm; judge from `url_examples` |
| 3.5 | No missing title | yes | `missing` |
| 3.6 | No missing description | yes | `missing` |
| 3.7 | No duplicate titles | yes | `examples` groups; paginated or filtered duplicates with a canonical elsewhere are excluded already |
| 3.8 | No duplicate descriptions | yes | as 3.7 |
| 3.9 | No missing H1 | yes | `missing`; `multiple_h1` as a note |
| 3.10 | No links to 404 | yes | `examples` with `sources` and the page `zone` (nav, header, footer, content). `errors` are timeouts, not 404s |
| 3.11 | No links to redirects | yes | `examples`; 307 language/geo redirects on nav links still cost a hop |
| 3.12 | Search / sort pages closed from crawl or index | yes | `crawlable_and_indexable` must be empty and `search_probe` must be blocked in robots.txt or noindex. Either robots or noindex is acceptable |
| 3.13 | Self canonical on every page | yes | `missing`, `pointing_elsewhere` (judge each: pagination, filters and variants may point elsewhere on purpose), multiple or relative canonicals |
| 3.14 | Important pages not noindex | yes | `important_pages_noindex`: home, category, product, service, article and info pages with noindex (fail). Pagination, sorting, filters, search, cart and account with noindex are normal: count them in `service_pages_noindex`, do not flag or question them. Noindex does not stop Google following links to products; `nofollow` (or `none`) does: `pages_with_nofollow` on listings is a warning |
| 3.15 | Pagination: unique title/description, self canonical, no page 1, no description text on page 2+ | yes | fields of `pagination`; `info` when no paginated listing was reached |
| 3.16 | Subdomains; test subdomains closed | yes | Subdomains come from crt.sh, links, the sitemap and guessed staging names (dev, test, stage...). For each, state the fact: open for indexing, or closed and by what (`closed_by`: robots.txt Disallow: /, noindex on its homepage, HTTP 401/403). E.g. "Known subdomain uasolar.example.com: open for indexing". A test-like subdomain that is open = fail. Do not send this item to manual checks |
| 3.17 | Image title / alt templates | partial | `by_page_type` coverage and `alt_samples`: product/category images should carry the item name. The title attribute has no ranking effect |
| 3.18 | Image file size: > 200 KB warning, > 500 KB critical | yes | `over_200kb`, `over_500kb` over `measured`, `largest` with the page each sits on, `by_page_type`. A sample of distinct image URLs spread across page types (`--max-image-checks`), sized by HEAD or a ranged GET |
| 3.19 | WebP / AVIF instead of JPEG / PNG | yes | `legacy_share_percent`, `by_format`. Basis is the served Content-Type when sizes were checked (a .jpg may be served as WebP), else the file extension. SVG icons are fine |
| 3.20 | Search, filters, sorting work | no | Evidence only (`search_probe`, parameter URLs seen). Mark manual |
| 3.21 | H2-H6 in menus / footer should be `<div>` | yes | `most_repeated` headings inside nav/header/footer/sidebar |
| 3.22 | Purchase / registration path works | no | Manual; list `funnel_urls_found` and any broken or redirected ones |
| 3.23 | No empty or under-construction pages | yes | `development_markers` (lorem ipsum, "в разработке", "coming soon") = fail; `near_empty_pages` to review |
| 3.24 | Designed 404 page returning 404 | yes | `status` 404/410 and `page_links` >= 5 (site navigation present) |
| 3.25 | Favicon | yes | a 200 image in `checks`; `declared` empty = only /favicon.ico fallback |
| 3.26 | Outgoing external links | yes | `top_domains`, `broken`, `http_targets`, `spam_pattern_links` (casino, pharma, adult anchors = injected spam, fail) |
| 3.27 | hreflang and `<html lang>` | yes | `invalid_html_lang` (e.g. `ua` instead of `uk`), missing lang, `hreflang_issues` (self link, x-default, return links, invalid codes). No hreflang on a single-language site is a pass. Cross-check 4.2: hreflang `<link>` after an invalid head element (`<noscript><img>`, `<div>`) lands in `<body>` and Google ignores it |
| 3.28 | Important pages within 3 clicks | partial | `deeper_than_3`; which pages are important is judgement. Budget-limited crawl: see `crawl_exhausted` |
| 3.29 | No orphan pages | partial | Sitemap URLs (sample + per-type top-up) with no inlinks from crawled pages. Only a candidate list unless `crawl_exhausted` |
| 3.30 | Main content without JavaScript | yes | raw vs rendered `copy_words`, links and H1 |
| 3.31 | No hidden text | partial | `samples` of text the browser does not display outside menus/tabs; decide whether a click reveals it |
| 3.32 | schema.org on key templates, valid | partial | `coverage_by_page_type`, `json_parse_errors`, `required_property_issues`. `faq_page` is Info only (no rich result since 2026-05-07). Rich Results Test has no API; say so |
| 3.33 | Organization | yes | on the homepage; `property_issues` |
| 3.34 | WebSite | yes | on the homepage. `search_action` is Info only (sitelinks search box retired Nov 2024); `search_action_broken` = target without a `{placeholder}` |
| 3.35 | WebPage or subtype (AboutPage, ContactPage...) | yes | info/service pages coverage |
| 3.36 | BreadcrumbList | yes | inner pages coverage, positions 1..n, names, item URLs |
| 3.37 | CollectionPage / ItemList on categories | yes | coverage; `itemlist_vs_cards` compares ItemList length with cards shown |
| 3.38 | ImageObject | yes | usually nested in Product.image / Article.image / logo |
| 3.39 | Product + Offer + AggregateRating + Review | yes | coverage and `property_issues`; rating/review only where real reviews exist |
| 3.40 | Article / BlogPosting | yes | article pages coverage and properties |
| 3.41 | Person for blog authors | yes | `with_Person_author` |
| 3.42 | SiteNavigationElement | yes | Info always: no Google feature uses it |
| 3.43 | Open Graph | yes | `missing_counts`, `homepage_missing` |
| 3.44 | Twitter Cards | yes | `pages_with_twitter_card`; X falls back to OG |

## 4. Crawling / validation

| ID | Checks | Can automate | Judge by |
|---|---|---|---|
| 4.1 | Sitemap declared in robots.txt | yes | `sitemap_lines` and their status (a declared 404 is a warning) |
| 4.2 | HTML without fatal errors | yes | W3C Nu (validator.w3.org fetches the page). Report `fatal` and the top messages that matter (duplicate IDs, unclosed tags, head elements in body, invalid lang) |
| 4.3 | CSS valid | yes | W3C CSS validator. Vendor prefixes and modern CSS show as errors: judge the top messages, never the raw count |

## 5. Mobile

| ID | Checks | Can automate | Judge by |
|---|---|---|---|
| 5.1 | Passes Google's mobile-friendly test | partial | Google retired that test in Dec 2023: say so, then combine viewport meta, 5.4, 5.7 and Lighthouse mobile. `pages_with_several_viewport_tags` (the last tag wins) and `pages_blocking_zoom` (`user-scalable=no/0`, `maximum-scale` < 2) are warnings. Only parsed tags count: a viewport inside `<!-- -->` is not a tag |
| 5.2 | Mobile has all SEO content (text, links, schema, meta) | yes | `pages`: copy ratio, links ratio, `meta_differs`, `schema_missing_on_mobile` |
| 5.3 | No content hidden on mobile / loaded only on click | partial | visible-word ratio mobile/desktop; click-loaded content cannot be seen without clicking |
| 5.4 | No horizontal scroll | yes | `scroll_width` > viewport and `overflowing` elements |
| 5.5 | No pop-ups covering content | yes | `overlays` >= 30 % of the viewport 3 s after load; >= 50 % = fail |
| 5.6 | Does mobile differ from desktop | yes | `model`: responsive, dynamic serving (Vary: User-Agent or different HTML), separate mobile URLs |
| 5.7 | Font readable without zoom | yes | `text_below_12px_percent` > 15 = warning |
| 5.8 | Responsive, optimised images | yes | `with_srcset`, `legacy_format`, `oversized_on_mobile`, `lighthouse_image_audits` |
| 5.9 | CSS / JS / images not blocked in robots.txt | yes | `blocked_for_googlebot` |

## 6. Speed

| ID | Checks | Can automate | Judge by |
|---|---|---|---|
| 6.1 | Lighthouse | yes | Mobile + desktop for the homepage and one inner page: scores, lab LCP/TBT/CLS, top opportunities; CrUX field LCP/INP/CLS only when `source` is `psi`. Without a key PSI answers 429 and the local Lighthouse CLI runs instead (lab only). Thresholds: `../../tech-seo/references/cwv-thresholds.md` |

## 7. Security

| ID | Checks | Can automate | Judge by |
|---|---|---|---|
| 7.1 | Working HTTPS, valid certificate | yes | `valid`, `days_left` (< 30 warning), issuer |
| 7.2 | No malware / suspicious content | partial | Safe Browsing when `SAFE_BROWSING_API_KEY` or `GOOGLE_API_KEY` is set; spam-anchor heuristic always. Otherwise 👤 manual: transparencyreport.google.com/safe-browsing (do not report the missing key) |
| 7.3 | Passes an antivirus check | partial | VirusTotal when `VT_API_KEY` is set. Otherwise 👤 manual: virustotal.com (do not report the missing key) |
| 7.4 | No Google manual actions | no | GSC only (Security & Manual Actions); no API |
| 7.5 | No security issues | no | GSC Security issues report; Safe Browsing covers part |
| 7.6 | No mixed content | yes | active (script, iframe, stylesheet, form) = fail; passive (img) = warning |
| 7.7 | reCAPTCHA or other protection | partial | forms with email/phone/password/textarea and the CAPTCHA provider found; server-side protection is invisible |
| 7.8 | Security headers | yes | HSTS, CSP, X-Content-Type-Options, frame protection, Referrer-Policy, Permissions-Policy, version disclosure |

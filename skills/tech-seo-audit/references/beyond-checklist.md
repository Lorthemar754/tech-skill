# Beyond the checklist: extras, explorers, screenshots

## Script extras (`audit.json` -> `extras`)

Same shape as checklist items (`signal`, `evidence`, `notes`).

| Key | What it measures | Judge by |
|---|---|---|
| `serving_parity` | Home, two inner pages and every hreflang alternate they declare, fetched as: browser without Accept-Language, browser per site language, Googlebot smartphone, browser replaying the site's own cookies | `googlebot_differs`: Googlebot gets another status / URL / language than people = serving by User-Agent (fail). `browser_redirected` + `ignores_accept_language`: automatic language redirect that even ignores the browser language (fail). `cookie_dependent`: the answer depends on a cookie Googlebot never has. `lang_mismatch`: `<html lang>` differs from hreflang |
| `index_signal_conflicts` | Contradictory indexing signals | `noindex_with_canonical_elsewhere` (pagination `?page=2` with noindex + canonical to page 1), `canonical_to_redirect / error / noindex`, `noindex_in_sitemap`, `canonicalized_in_sitemap`, `hreflang_to_non_canonical` |
| `pasted_markup` | Word / Google Docs debris and empty headings in crawled pages | `mso_declarations`, `o_p_tags`, `mso_classes`, `gdocs_guid`, `inline_fonts`, `empty_headings`. The crawler only sees what a cookieless browser sees: language versions it never reached are covered by the markup explorer |

Viewport facts moved into checklist item 5.1 (`homepage_viewports`,
`pages_with_several_viewport_tags`, `pages_blocking_zoom`). Only parsed,
active tags count; a commented-out tag is not a tag.

## Explorers (three agents, in parallel)

After `site_audit.py` finishes, spawn `tech-seo:tech-seo-explorer` three
times in ONE message, `theme` = `indexing`, `markup`, `render`. Each prompt
gives: the theme, absolute paths to `audit.json` and `audit-raw.json`, the
output path `explore-<theme>.json` next to them, a working directory
`explore-<theme>/`. Nothing else: the agent file holds the method.

When all three return, read the three JSON files (not the agents' prose):

1. Drop findings without `observed` and `how_verified`, and findings that
   restate a checklist row without new evidence.
2. Merge duplicates across themes (same URL, same defect): keep the one
   with the stronger evidence.
3. A `"kind": "correction"` changes the checklist row it names: fix the
   row's status and Result, and say in the finding what was corrected.
4. Spot-check every critical or high finding yourself with one command
   from its `how_verified` before it goes into the answer.
5. `rejected` hypotheses are not reported, except a rejected claim the user
   brought from another tool, which gets one line in "Не проверено" or the
   finding it contradicts.

Number the kept findings `В.1`, `В.2`, ... (Russian) or `X.1`, ... and
write the section after "Search Console":

```
### Вне чек-листа

| № | Находка | Важность | Где | Доказательство |
|---|---|---|---|---|
| В.1 | Googlebot получает русскую страницу, браузер — 302 на /uk/ | высокая | https://site.ua/tv/ | браузер: 302 → /uk/tv/; Googlebot: 200, lang="ru" |
```

In the conclusion each finding goes to the block of its `owner` (dev ->
technical fixes, content -> content, seo -> check manually when it needs a
decision), priority from `severity` (critical/high -> 1, medium -> 2,
low -> 3).

## Screenshots

A screenshot is evidence, not decoration. Take one only where a person
must SEE the defect to believe or locate it, and text cannot show it as
fast. There is no count limit; each shot must earn its place.

Take:

- a pop-up or banner covering content (5.5 `overlays`)
- horizontal overflow, with the overflowing element (5.4 `overflowing`)
- unreadable small text on mobile, the block concerned (5.7)
- visible layout breakage, empty headings showing as gaps, Word debris
  visible in copy (`extras.pasted_markup`, explorer proposals)
- the wrong language shown to a person (a browser landing on another
  language version), one viewport
- a 404 page without site design (3.24 failing)
- explorer proposals that pass the same test

Never: passing items, redirects, headers, status codes, meta tags,
schema, robots, sitemaps, anything not visible on screen. One shot per
defect type, on its clearest URL, not one per affected page.

How: write `shots.json` (list of `{id, url, viewport, selector, note}`),
smallest selector that shows the defect. `desktop` always, `mobile` only
when the defect belongs to the mobile layout (overflow on a 390 px screen,
a mobile-only block, tap targets, text too small on the phone). A defect
that looks the same on both (a preloader, wrong-language copy) is shot on
desktop. Images are PNG at native resolution: text must stay readable. Then

```
tech-seo run screenshots.py --spec shots.json --out shots-result.json --dir shots/
```

Uploads go to `SCREENSHOT_UPLOAD_URL` with `SCREENSHOT_UPLOAD_TOKEN`
(plugin `.env`). Files are public by link and are never deleted by the
server. A shot whose selector is missing fails without a fallback image:
drop it rather than retake a full screen. In the chat answer put the link
in the Result cell (`[скриншот](https://img...png)`); in the HTML report the
same plain link, never an embedded image.

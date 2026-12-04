# Refresh brief for a copywriter

The deliverable when the user asks for the content audit "as a brief for the
copywriter" ("ТЗ копірайтеру", "ТЗ копирайтеру"), usually for blog posts: per
article, keep or remove, what is out of date, and what the article can be
expanded with. It replaces the per-page comment column as the main output;
the CSV is still written.

## Inputs

| Source | Gives |
|---|---|
| `content-audit.json`, `corpus.json` | Copy, word count, headings, stale years |
| `gsc.json` (`gsc_pages.py`) | Clicks/impressions for 3 windows, `trend`, top queries |
| `corpus.json` | `published` / `modified` dates (`article:*` meta or JSON-LD) |
| The raw HTML (`fetch_page.py`) | Images and their alt, when the copy looks like it lives in a picture |

Text that lives only in an image (an infographic case study) is not on the
page for search: say so and ask for it to be moved into the text.

## Decision per article

Each article gets one verdict.

| Verdict | When |
|---|---|
| **Remove** | Dated news whose subject is over (a 2022 inflation figure, a past election), with no traffic or only declining traffic and a handful of queries, **or** a weaker duplicate of another article in the list or on the site. Say where it redirects (301 to the stronger article, full URL) or that it returns 410 when nothing fits |
| **Refresh only** | `trend = growing`: fix out-of-date facts and years, nothing else |
| **Refresh and expand** | `trend` is `flat`, `declining` or `no_data` and the topic is still searched (queries exist, or the subject is evergreen) |
| **Not in the brief** | Up to date and nothing to fix. Do not mention it anywhere in the published file; list it in the chat answer only |

Compare `year_ago` with `current` before calling a seasonal article
declining: holiday calendars, summer work and Oktoberfest dip every year.

## Redirects

- Check every 301 target with `fetch_page.py <url> --no-redirects` before
  naming it: it must answer 200 and must not be removed in the same brief.
  A redirect to a page that is itself gone is worse than none.
- A URL in the list that already answers 404 is not an article to rewrite:
  it goes into a "deleted without a redirect" table (URL, 301 target,
  impressions in the last 90 days) at the top of the document, sorted by
  impressions. When a previous brief exists, check the URLs it marked
  "remove" the same way and add the ones that are 404 to that table.
- Each "remove" article carries the note that the page is deleted only
  after the 301 is in place.

Without GSC data (`gsc_pages.py` exit 2) say so in the chat answer and in
the document intro, and make the expand part conditional ("if traffic is
not growing").

## What goes into each article

In this order, under an `h3` with the article's number and H1:

1. One meta line: full URL as a link, publication date, word count. Under
   it a traffic table: rows year ago / previous 90 days / last 90 days (with
   dates), columns clicks / impressions / position, and a last row with the
   change to the previous window and to a year ago (`▲ +12 %`, `▼ -40 %`).
2. **Verdict** (one of the four above) and why, in one or two sentences.
3. **Out of date**: each stale fact quoted, what replaces it, and the source
   to take the new figure from. Years: an article titled "best cities in
   2026" is moved to the current or next year when that year is near.
4. **What the article can be expanded with**: topics and questions, not an
   H2 outline to copy. Take them from GSC queries the page already gets
   impressions for (positions 5-30 are the cheapest wins) and from what a
   reader of the topic needs that the copy lacks. Give a target word count.
   Above the list, a table of up to 8 of those queries: query / impressions
   / clicks / position. High impressions with near-zero clicks usually mean
   the page does not answer the query in its first lines: say so.
5. **Rules for this article**: the general rules (heading levels, year only
   where it will be updated, no "N years on the market" counters, legal
   review for visa/residence texts, links to named related articles) are
   written into every article they apply to. No shared "general rules"
   section: the copywriter gets one article at a time.
6. **Duplicates**: related articles by full URL and how to split the topic.

Leave out: Title and Description suggestions, spelling and typo fixes,
anything about articles that need nothing.

## Language

The whole document, headings and table included, is written in the
language of the site's content (Ukrainian for a Ukrainian blog), not the
language of the chat. The chat answer stays in the user's language.

## HTML layout

`scripts/refresh_brief.py` lays it out from `verdicts.json` (schema in its
docstring) inside the `tech-seo-report` template; labels exist for `uk`,
`ru` and `en`. Text fields are HTML fragments: wrap URLs in `<a href>`.
What it produces:

- `h1`, meta paragraph, one intro paragraph (period of GSC windows, what
  the verdicts mean).
- A batch traffic table: clicks and impressions of all audited URLs for
  the three windows and the change, plus one line counting the verdicts.
- Summary table sorted by article number from the input list. Columns: №,
  article (link to the anchor `#a<N>` inside the document), verdict,
  clicks as `year ago → previous → current`, change (clicks, or
  impressions when clicks are under 10), impressions now, position.
  Articles that need nothing are not rows.
- Calendars and other year-bound pages: when the next year's version
  already exists, the old one is a 301; in October-November also note that
  the following year's version should be prepared now.
- One `h3 id="a<N>"` per article in the same order.

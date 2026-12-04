# Published report: format and publishing

Every finished deliverable of `/tech-seo page`, `cannibal`, `content-audit`
and `audit` is also published as an HTML page on the team's HTML Share
server. The page carries the same content as the chat answer, in the same
language; this file says how to build it and send it (skill `tech-seo-report`).

## 1. Build the document

Copy `report-template.html` (next to this file) verbatim and fill it:

| Placeholder | Value |
|---|---|
| `{{LANG}}` | language of the chat answer: `ru`, `uk`, `en` |
| `{{DOC_TITLE}}` | e.g. `Технический аудит autoparts.example` |
| `<!-- REPORT SECTIONS GO HERE -->` | replace with the body markup below |

Never edit the `<style>` or `<script>` blocks, add no other CSS, no class
names except `checklist` on tables, no inline images (link them by URL).
Write the file to the scratchpad (or the working directory when there is
none): `report-<command>-<domain>-<YYYY-MM-DD>.html`.

## 2. Markup vocabulary

The template styles plain HTML; these are the only blocks to use.

```html
<h1>Технический аудит&nbsp;<a href="https://example.com/">example.com</a></h1>
<p>Site · date · coverage line (first paragraph: styled as meta).</p>
<p>Second intro paragraph if needed (skipped steps, API limits).</p>
<p>Легенда: ✅ в порядке · ❌ ошибка … (a paragraph starting "Легенда" / "Legend"
   gets the legend box and, after it, the status filter bar).</p>

<h3>1. Section name</h3>
<table class="checklist">
  <thead><tr><th>№</th><th>Пункт</th><th>Приоритет</th><th>Статус</th><th>Результат</th></tr></thead>
  <tbody>
    <tr><td>1.1</td><td>Item text</td><td>1</td><td>✅</td><td>Result with <code>tags</code></td></tr>
  </tbody>
</table>

<hr />
<h2>Вывод</h2>
<h3>Технические правки</h3>
<h4>Приоритет 1</h4>
<p><strong>3.27 Short name.</strong> What is wrong, full URLs as links. Target state.</p>
<pre><code>{ "@context": "https://schema.org", … }</code></pre>
<p>Документация: <a href="https://developers.google.com/…">Breadcrumb</a>.</p>

<h3>Проверить вручную</h3>
<ul><li><strong>3.20</strong> What to check, where, what counts as a problem.</li></ul>
```

Rules:

- `class="checklist"` only on tables with the five columns № / item /
  priority / status / result. The script then draws the priority badge,
  the status colour strip and counts the row in the filter bar. The status
  cell holds exactly one icon: ✅ ❌ ⚠️ ℹ️ 👤 ⛔. The priority cell holds a
  bare number.
- Any other table (score cards, cluster lists, per-page comments) is a
  plain `<table>` with a `<thead>`; it gets the frame and zebra rows only.
- Every URL, in tables and text, is an `<a href>`; in tables relative
  paths may stay as text, as in the chat table.
- Escape `<`, `>` and `&` inside `<code>` and `<pre>`.
- Screenshots (from `screenshots.py`, already uploaded) are plain links,
  never embedded images: `<a href="https://img...png" target="_blank"
  rel="noopener">скриншот</a>` (opens in a new tab) at the
  end of the table cell or entry they prove, as in the chat answer.
- Paragraphs that start with `<strong>` are entries; the last paragraph of
  the page, if any, is drawn as a closing callout box.

## 3. Structure per command

| Command | Body |
|---|---|
| `audit` | The tasks come first, the evidence after: h1, meta, notes; `h2` "Вывод" with the four blocks as `h3` (`h4` for priority groups); `<hr>`; `h2` "Чек-лист"; the legend paragraph; one `h3` + `table.checklist` per checklist section; `h3` "Search Console" (plain table); `h3` "Вне чек-листа" (plain table: №, находка, важность, где, доказательство). This order differs from the chat answer (tables first, for pasting into the team sheet) on purpose |
| `page` | h1 with the URL, meta; score card as a plain table; findings as `h3` sections with plain tables or entry paragraphs; JSON-LD suggestions in `pre` |
| `cannibal` | h1, meta; one `h3` per cluster with a plain table (URL, title, overlap) and an entry paragraph with the remedy |
| `content-audit` | h1, meta; summary table; `h3` per defect type with the affected URLs; link the CSV path in the text only if it is published elsewhere |

The page carries the chat answer's sections (in the order above for
`audit`). Do not add findings,
scores or advice that the chat answer does not have, and do not drop any.

## 4. Publish

```bash
tech-seo publish <file.html>            # ./bin/tech-seo publish in a source checkout
```

- It reads `HTML_REPORT_API_URL` and `HTML_REPORT_TOKEN` from the
  environment, else the nearest `.env` above the working directory, else
  the plugin root `.env`; runs a preflight (placeholders left, fragment,
  size over 5 MB) and prints `published: <url>` and `documentId: <id>`.
- A correction to a report already published in this conversation: edit
  the file and re-run with `--document-id <id>`; the link stays the same.
- Run it from the main session (it needs Bash); never from a subagent.

Put the link on the last line of the chat answer, in the user's language:
`Отчёт: https://…/v/…`.

| Failure | What to say |
|---|---|
| `tech-seo publish requires Node.js` | install Node.js 18+; only publishing needs it |
| `HTML_REPORT_API_URL` / `HTML_REPORT_TOKEN` not set | which one is missing and that it goes into the project `.env`; never write a token into a file yourself |
| 401 | the token is unknown to that server; issue a new one in its admin panel |
| timeout / connection error | the server did not answer; the local file is kept, re-run the same command |

A failed publish never replaces the chat answer: the answer is complete on
its own, the link is an addition.

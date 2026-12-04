---
name: tech-seo-report
description: >
  Publishes a finished tech-seo deliverable (page review, duplicate list,
  content audit, technical site audit) as a styled standalone HTML page on
  the team's HTML Share server and returns the link. Runs automatically
  after every tech-seo deliverable; also use when the user asks for an HTML
  report, a link to the analysis, to publish or share it, or to update a
  report already published, in any language.
user-invocable: true
argument-hint: "[title or subject]"
license: MIT
metadata:
  version: "0.1.0"
  category: reporting
  upstream: "get-html-report skill"
---

# Tech SEO report

Turns analysis that already exists in this conversation into one HTML page
in the tech-seo report style and publishes it. Output is one link.

This skill never re-runs analysis. It formats and ships what is already in
the chat answer. If there is no finished deliverable in the conversation,
say so and stop.

Based on the `get-html-report` skill (see `metadata.upstream`). The publish
script is NOT bundled: `tech-seo publish` calls the shared skill's
`~/.claude/skills/get-html-report/bin/publish-report.mjs` (override with
`HTML_REPORT_PUBLISHER`), so every tool publishes through one copy. The dark deck shell of that skill is not
used: the style is `references/report-template.html`.

## When it runs

- After every finished deliverable of `/tech-seo page`, `cannibal`,
  `content-audit` and `audit`, without asking.
- When the user asks for a report, a link, or a change to a published one.

Not after setup, doctor, data-fetch steps, intake questions or errors.

## Workflow

### 1. Collect

Work from the chat answer: its tables, findings, URLs and JSON-LD. If the
analysis wrote files (`audit.json`, the CSV), read exact numbers from them
rather than retyping. Do not soften findings and do not add new ones.

### 2. Language

The language of the chat answer, not of the audited site. URLs, header
names, tag names, metric names and schema types stay as they are.

### 3. Compose

Read `references/report-format.md`, then copy `references/report-template.html`
verbatim and fill it as that file says. Never edit the template's `<style>`
or `<script>`. Write the document to the scratchpad (or the working
directory when there is none) as
`report-<command>-<domain>-<YYYY-MM-DD>.html`.

### 4. Publish

```bash
tech-seo publish report-audit-example.com-2026-09-28.html
```

From a source checkout use `./bin/tech-seo publish ...`. The command runs a
preflight (placeholders left, fragment instead of document, over 5 MB) and
refuses rather than ships something broken. Flags: `--dry-run` checks
without sending, `--document-id ID` updates a report published earlier in
this conversation (the link stays the same), `--title "..."`, `--no-share`.

Credentials: `HTML_REPORT_API_URL` and `HTML_REPORT_TOKEN`, taken from the
environment, else the nearest `.env` above the working directory, else the
`.env` in the plugin root (see `.env.example`). Request contract and error
bodies: `~/.claude/skills/get-html-report/references/api.md` (shared skill).

Run it in the main session: it needs Bash, and a tool-restricted subagent
cannot make the POST. If a subagent produced the analysis, publish after it
returns.

### 5. Report back

Last line of the chat answer, in the user's language:

```
Отчёт: https://reports.example.com/v/TGSEM48j2REh
```

Keep the `documentId` from the output for later corrections in this
conversation; mention it only if the user may update the report.

## Corrections

When the user asks to change a published report, edit the local file and
re-publish with `--document-id`. Do not create a second document.

## Error handling

| Scenario | Action |
|---|---|
| `HTML_REPORT_API_URL` / `HTML_REPORT_TOKEN` missing | Say which one is missing and that it belongs in `.env` (project or plugin root). Never write a token into a file yourself |
| `tech-seo publish requires Node.js` | Node.js 18+ is needed for publishing only; the analysis is unaffected |
| 401 | The token is unknown to that server: issue a new one in its admin panel, API tokens tab |
| Preflight reports leftover `{{...}}` | Fill the placeholder; do not delete the marker text |
| Timeout or connection error | The server did not answer; the local file is kept, re-run the same command |
| Over 5 MB | Something is inlined: link images by URL |

A failed publish never replaces the chat answer; add one line saying why
there is no link.

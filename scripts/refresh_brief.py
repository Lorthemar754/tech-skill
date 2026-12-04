#!/usr/bin/env python3
"""Copywriter refresh brief: one HTML document from measured data plus verdicts.

Scripts measure; the model judges. This script only lays out what the model
decided (``verdicts.json``) next to what was measured (``corpus.json`` from
page_corpus, ``gsc.json`` from gsc_pages) in the format described in
``skills/tech-seo-content-audit/references/refresh-brief.md``:

- a table of pages deleted without a redirect (404 now, 301 target, impressions);
- batch traffic for three windows, verdict counts;
- a summary table sorted by the article's number in the URL list, linking to
  ``#a<N>`` anchors;
- per article: meta line, traffic table, verdict, out-of-date facts, GSC
  queries and "what to expand with" (expand only), rules, or redirect and
  what to transfer (remove).

Pages listed as ``unchanged`` never appear in the document.

verdicts.json::

    {
      "lang": "uk",                       # labels: uk, ru, en
      "title": "...", "meta": "...",      # <title>/<h1> text, first paragraph
      "home": "https://example.com/blog/",  # optional h1 link
      "intro": "...",                     # optional extra paragraph (HTML)
      "gone": {"intro": "...", "after": "...",
               "rows": [{"url": "...", "redirect": "..." | null, "source": "..."}]},
      "unchanged": ["<url>", ...],
      "articles": {"<url>": {
          "verdict": "refresh" | "expand" | "remove",
          "why": "...", "outdated": ["..."], "expand": ["..."], "rules": ["..."],
          "target_words": "1200-1500", "redirect": "<url>", "transfer": "..."}}
    }

Text fields are HTML fragments written by the model (links, <strong>); they
are inserted as they are. URLs, queries and headings from measured data are
escaped.

Checks (exit 1): unknown verdict, remove without redirect, expand without
expand items or target, a redirect to a page that is removed, gone or 404 in
the corpus, a URL from the list with no decision. ``--check-redirects``
additionally requests every redirect target through the SSRF-safe fetcher
without following redirects; anything but 200 fails (exit 2).

Usage:
    python3 scripts/refresh_brief.py urls.txt --corpus corpus.json --gsc gsc.json \\
        --gsc gsc-prev.json --verdicts verdicts.json --out brief.html --check-redirects

Exit codes: 0 = document written, 1 = invalid input or verdicts,
2 = a redirect target does not answer 200.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from html import escape
from typing import Optional

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
_PLUGIN_ROOT = os.path.dirname(_SCRIPTS_DIR)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

DEFAULT_TEMPLATE = os.path.join(_PLUGIN_ROOT, "skills", "tech-seo-report", "references",
                                "report-template.html")
VERDICTS = ("refresh", "expand", "remove")
QUERY_ROWS = 8
QUERY_MAX_POSITION = 40

# Document labels in the language of the audited site. Data, like the regex
# fixtures: the brief is read by the site's copywriter.
LABELS = {
    "uk": {
        "current": "Останні 90 днів", "previous": "Попередні 90 днів", "year_ago": "Рік тому",
        "refresh": "Оновити актуальність", "expand": "Оновити й розширити", "remove": "Видалити, 301",
        "gone_verdict": "Вже видалено (404)", "unchanged": "без змін",
        "period": "Період", "clicks": "Кліки", "impressions": "Покази", "position": "Позиція",
        "change_row": "Зміна: до попередніх / до року тому",
        "batch": "Трафік партії ({n} статей)", "batch_change": "Зміна до попередніх 90 днів / до року тому",
        "summary": "Зведення", "num": "№", "article": "Стаття", "verdict": "Рішення",
        "clicks_path": "Кліки: рік тому → попер. → зараз", "change": "Зміна",
        "imp_now": "Покази зараз", "imp_suffix": " показів", "new": "нове",
        "verdict_counts": "Рішення",
        "gone_title": "Терміново: видалені сторінки без редиректу",
        "gone_cols": ("Видалена сторінка (404)", "301 на", "Покази за 90 днів", "Кліки зараз / рік тому", "Звідки"),
        "gone_none": "редирект не потрібен (трафіку не було)",
        "articles": "ТЗ по статтях", "published": "опубліковано", "words": "слів",
        "decision": "Рішення", "redirect_to": "видалити, 301 на",
        "transfer": "Що перенести.", "remove_note": "Сторінку не видаляти, доки не налаштовано 301 — інакше вона стане 404.",
        "important": "Важливо.", "outdated": "Що застаріло.",
        "queries": "Запити, за якими стаття вже показується", "queries_hint": "(останні 90 днів)",
        "query": "Запит", "expand": "Чим можна розширити статтю",
        "expand_hint": "(орієнтовно {target} слів, зараз {words})", "rules": "Правила для цієї статті.",
        "no_gsc": "Дані Search Console недоступні: розширення виконується, лише якщо трафік статті не росте.",
        "intro": ("Трафік — кліки та покази з Search Console: останні 90 днів ({cur}) порівняно з попередніми "
                  "90 днями і з тим самим періодом рік тому. <strong>Оновити актуальність</strong> — виправляємо "
                  "лише застарілі факти; <strong>Оновити й розширити</strong> — трафік не росте, а тема шукається; "
                  "<strong>Видалити, 301</strong> — статті без трафіку або дублі сильнішої статті, редирект налаштовує "
                  "SEO-спеціаліст. Статті, які не потребують змін, до документа не включено."),
    },
    "ru": {
        "current": "Последние 90 дней", "previous": "Предыдущие 90 дней", "year_ago": "Год назад",
        "refresh": "Обновить актуальность", "expand": "Обновить и расширить", "remove": "Удалить, 301",
        "gone_verdict": "Уже удалено (404)", "unchanged": "без изменений",
        "period": "Период", "clicks": "Клики", "impressions": "Показы", "position": "Позиция",
        "change_row": "Изменение: к предыдущим / к году назад",
        "batch": "Трафик партии ({n} статей)", "batch_change": "Изменение к предыдущим 90 дням / к году назад",
        "summary": "Сводка", "num": "№", "article": "Статья", "verdict": "Решение",
        "clicks_path": "Клики: год назад → пред. → сейчас", "change": "Изменение",
        "imp_now": "Показы сейчас", "imp_suffix": " показов", "new": "новое",
        "verdict_counts": "Решения",
        "gone_title": "Срочно: удалённые страницы без редиректа",
        "gone_cols": ("Удалённая страница (404)", "301 на", "Показы за 90 дней", "Клики сейчас / год назад", "Откуда"),
        "gone_none": "редирект не нужен (трафика не было)",
        "articles": "ТЗ по статьям", "published": "опубликовано", "words": "слов",
        "decision": "Решение", "redirect_to": "удалить, 301 на",
        "transfer": "Что перенести.", "remove_note": "Страницу не удалять, пока не настроен 301 — иначе она станет 404.",
        "important": "Важно.", "outdated": "Что устарело.",
        "queries": "Запросы, по которым статья уже показывается", "queries_hint": "(последние 90 дней)",
        "query": "Запрос", "expand": "Чем можно расширить статью",
        "expand_hint": "(ориентировочно {target} слов, сейчас {words})", "rules": "Правила для этой статьи.",
        "no_gsc": "Данные Search Console недоступны: расширение выполняется, только если трафик статьи не растёт.",
        "intro": ("Трафик — клики и показы из Search Console: последние 90 дней ({cur}) в сравнении с предыдущими "
                  "90 днями и с тем же периодом год назад. <strong>Обновить актуальность</strong> — правим только "
                  "устаревшие факты; <strong>Обновить и расширить</strong> — трафик не растёт, а тему ищут; "
                  "<strong>Удалить, 301</strong> — статьи без трафика или дубли более сильной статьи, редирект "
                  "настраивает SEO-специалист. Статьи, которым изменения не нужны, в документ не включены."),
    },
    "en": {
        "current": "Last 90 days", "previous": "Previous 90 days", "year_ago": "A year ago",
        "refresh": "Refresh facts", "expand": "Refresh and expand", "remove": "Remove, 301",
        "gone_verdict": "Already removed (404)", "unchanged": "unchanged",
        "period": "Period", "clicks": "Clicks", "impressions": "Impressions", "position": "Position",
        "change_row": "Change: vs previous / vs a year ago",
        "batch": "Batch traffic ({n} articles)", "batch_change": "Change vs previous 90 days / vs a year ago",
        "summary": "Summary", "num": "#", "article": "Article", "verdict": "Verdict",
        "clicks_path": "Clicks: year ago → previous → now", "change": "Change",
        "imp_now": "Impressions now", "imp_suffix": " impressions", "new": "new",
        "verdict_counts": "Verdicts",
        "gone_title": "Urgent: pages deleted without a redirect",
        "gone_cols": ("Deleted page (404)", "301 to", "Impressions, 90 days", "Clicks now / a year ago", "Source"),
        "gone_none": "no redirect needed (no traffic)",
        "articles": "Brief per article", "published": "published", "words": "words",
        "decision": "Verdict", "redirect_to": "remove, 301 to",
        "transfer": "What to move.", "remove_note": "Do not delete the page before the 301 is in place, or it becomes a 404.",
        "important": "Important.", "outdated": "Out of date.",
        "queries": "Queries the article already shows for", "queries_hint": "(last 90 days)",
        "query": "Query", "expand": "What the article can be expanded with",
        "expand_hint": "(about {target} words, now {words})", "rules": "Rules for this article.",
        "no_gsc": "Search Console data is unavailable: expand only if the article's traffic is not growing.",
        "intro": ("Traffic is Search Console clicks and impressions: the last 90 days ({cur}) against the previous "
                  "90 days and the same window a year ago. <strong>Refresh facts</strong>: fix out-of-date facts only; "
                  "<strong>Refresh and expand</strong>: traffic is not growing and the topic is searched; "
                  "<strong>Remove, 301</strong>: no traffic or a duplicate of a stronger article. Articles that need "
                  "nothing are not in this document."),
    },
}

WINDOWS = ("year_ago", "previous", "current")


class BriefError(ValueError):
    pass


def _norm(url: str) -> str:
    return url.strip().rstrip("/")


def fmt(n: int) -> str:
    return f"{n:,}".replace(",", "&nbsp;")


def delta(cur: int, prev: int, new_label: str = "new") -> str:
    if prev == 0:
        return "—" if cur == 0 else new_label
    pct = round((cur - prev) / prev * 100)
    arrow = "▲" if pct > 0 else ("▼" if pct < 0 else "•")
    return f"{arrow}&nbsp;{'+' if pct > 0 else ''}{pct}&nbsp;%"


def pos(p: Optional[float]) -> str:
    return "—" if p is None else str(p).replace(".", ",")


def dmy(iso: Optional[str]) -> str:
    if not iso:
        return "—"
    y, m, d = iso[:10].split("-")
    return f"{d}.{m}.{y}"


def link(url: str, text: Optional[str] = None) -> str:
    return f'<a href="{escape(url, quote=True)}">{escape(text or url)}</a>'


def load_inputs(urls_path: str, corpus_path: str, gsc_paths: list[str], verdicts_path: str):
    with open(urls_path, encoding="utf-8") as fh:
        urls = [u.strip() for u in fh if u.strip() and not u.startswith("#")]
    with open(corpus_path, encoding="utf-8") as fh:
        corpus = json.load(fh)
    records = corpus["pages"] if isinstance(corpus, dict) else corpus
    gsc: dict = {}
    windows = None
    for path in gsc_paths:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        windows = windows or data.get("windows")
        for page in data.get("pages", []):
            gsc[_norm(page["url"])] = page
    with open(verdicts_path, encoding="utf-8") as fh:
        verdicts = json.load(fh)
    return urls, {_norm(r["url"]): r for r in records}, gsc, windows, verdicts


def validate(urls: list[str], records: dict, verdicts: dict) -> list[str]:
    """Problems that make the brief wrong; empty when it can be built."""
    errors = []
    articles = {_norm(u): v for u, v in (verdicts.get("articles") or {}).items()}
    unchanged = {_norm(u) for u in verdicts.get("unchanged") or []}
    gone_rows = (verdicts.get("gone") or {}).get("rows") or []
    gone = {_norm(r["url"]) for r in gone_rows}
    in_list = {_norm(u) for u in urls}
    if verdicts.get("lang", "uk") not in LABELS:
        errors.append(f"unknown lang {verdicts.get('lang')!r}; use one of {', '.join(LABELS)}")

    removed = {u for u, v in articles.items() if v.get("verdict") == "remove"}
    dead = removed | gone | {u for u, r in records.items() if r.get("status_code") == 404}
    for url, v in articles.items():
        if url not in in_list:
            errors.append(f"{url}: article is not in the URL list")
        verdict = v.get("verdict")
        if verdict not in VERDICTS:
            errors.append(f"{url}: verdict must be one of {', '.join(VERDICTS)}, got {verdict!r}")
        if verdict == "remove" and not v.get("redirect"):
            errors.append(f"{url}: remove needs a redirect target")
        if verdict == "expand" and not (v.get("expand") and v.get("target_words")):
            errors.append(f"{url}: expand needs 'expand' items and 'target_words'")
        if v.get("redirect") and _norm(v["redirect"]) in dead:
            errors.append(f"{url}: redirect target {v['redirect']} is itself removed or 404")
    for row in gone_rows:
        if row.get("redirect") and _norm(row["redirect"]) in dead:
            errors.append(f"{row['url']}: redirect target {row['redirect']} is itself removed or 404")
    for url in urls:
        n = _norm(url)
        if n not in articles and n not in unchanged and n not in gone:
            errors.append(f"{url}: no decision (add it to articles, unchanged or gone.rows)")
    return errors


def check_redirect_targets(verdicts: dict, timeout: int = 30) -> list[str]:
    """Targets that do not answer 200, requested without following redirects."""
    from fetch_page import fetch_page

    targets = {v["redirect"] for v in (verdicts.get("articles") or {}).values() if v.get("redirect")}
    targets |= {r["redirect"] for r in (verdicts.get("gone") or {}).get("rows") or [] if r.get("redirect")}
    failed = []
    for target in sorted(targets):
        resp = fetch_page(target, timeout=timeout, follow_redirects=False)
        if resp.get("status_code") != 200:
            failed.append(f"{target}: {resp.get('status_code') or resp.get('error')}")
    return failed


def _metrics(page: Optional[dict], window: str) -> dict:
    if not page:
        return {"clicks": 0, "impressions": 0, "position": None}
    return page[window]


def traffic_table(page: dict, L: dict, labels: dict) -> list[str]:
    out = [f"<table><thead><tr><th>{L['period']}</th><th>{L['clicks']}</th><th>{L['impressions']}</th>"
           f"<th>{L['position']}</th></tr></thead><tbody>"]
    for w in WINDOWS:
        r = page[w]
        clicks = f"<strong>{fmt(r['clicks'])}</strong>" if w == "current" else fmt(r["clicks"])
        out.append(f"<tr><td>{labels[w]}</td><td>{clicks}</td><td>{fmt(r['impressions'])}</td>"
                   f"<td>{pos(r['position'])}</td></tr>")
    c, p, y = page["current"], page["previous"], page["year_ago"]
    out.append(f"<tr><td>{L['change_row']}</td><td>{delta(c['clicks'], p['clicks'], L['new'])} / "
               f"{delta(c['clicks'], y['clicks'], L['new'])}</td><td>{delta(c['impressions'], p['impressions'], L['new'])} / "
               f"{delta(c['impressions'], y['impressions'], L['new'])}</td><td></td></tr></tbody></table>")
    return out


def build_body(urls: list[str], records: dict, gsc: dict, windows: Optional[dict], verdicts: dict) -> str:
    L = LABELS[verdicts.get("lang", "uk")]
    number = {_norm(u): i for i, u in enumerate(urls, 1)}
    articles = {_norm(u): v for u, v in (verdicts.get("articles") or {}).items()}
    gone_rows = (verdicts.get("gone") or {}).get("rows") or []
    in_list_gone = [r for r in gone_rows if _norm(r["url"]) in number]
    labels = {w: L[w] + (f" ({dmy(windows[w][0])}–{dmy(windows[w][1])})" if windows else "") for w in WINDOWS}

    out = []
    home = verdicts.get("home")
    title = escape(verdicts.get("title", ""))
    out.append(f"<h1>{title}&nbsp;{link(home)}</h1>" if home else f"<h1>{title}</h1>")
    if verdicts.get("meta"):
        out.append(f"<p>{verdicts['meta']}</p>")
    if windows:
        current = dmy(windows["current"][0]) + "–" + dmy(windows["current"][1])
        out.append(f"<p>{L['intro'].format(cur=current)}</p>")
    else:
        out.append(f"<p>{L['no_gsc']}</p>")
    if verdicts.get("intro"):
        out.append(f"<p>{verdicts['intro']}</p>")

    if gone_rows:
        gone = verdicts["gone"]
        rows = []
        for r in gone_rows:
            page = gsc.get(_norm(r["url"]))
            n = number.get(_norm(r["url"]))
            source = r.get("source") or (f"{L['num']} {n}" if n else "")
            rows.append((_metrics(page, "current")["impressions"], _metrics(page, "current")["clicks"],
                         _metrics(page, "year_ago")["clicks"], r, source))
        rows.sort(key=lambda x: -x[0])
        out.append(f"<h3>{L['gone_title']}</h3>")
        if gone.get("intro"):
            out.append(f"<p>{gone['intro']}</p>")
        out.append("<table><thead><tr>" + "".join(f"<th>{c}</th>" for c in L["gone_cols"]) + "</tr></thead><tbody>")
        for imp, clk, yclk, r, source in rows:
            target = link(r["redirect"]) if r.get("redirect") else L["gone_none"]
            out.append(f"<tr><td>{link(r['url'])}</td><td>{target}</td><td>{fmt(imp)}</td>"
                       f"<td>{fmt(clk)} / {fmt(yclk)}</td><td>{escape(source)}</td></tr>")
        out.append("</tbody></table>")
        if gone.get("after"):
            out.append(f"<p>{gone['after']}</p>")

    listed = [u for u in urls if _norm(u) in gsc]
    if windows and listed:
        tot = {w: sum(gsc[_norm(u)][w]["clicks"] for u in listed) for w in WINDOWS}
        imp = {w: sum(gsc[_norm(u)][w]["impressions"] for u in listed) for w in WINDOWS}
        out.append(f"<h3>{L['batch'].format(n=len(urls))}</h3>")
        out.append(f"<table><thead><tr><th>{L['period']}</th><th>{L['clicks']}</th><th>{L['impressions']}</th></tr></thead><tbody>")
        for w in WINDOWS:
            out.append(f"<tr><td>{labels[w]}</td><td>{fmt(tot[w])}</td><td>{fmt(imp[w])}</td></tr>")
        out.append(f"<tr><td><strong>{L['batch_change']}</strong></td>"
                   f"<td>{delta(tot['current'], tot['previous'], L['new'])} / {delta(tot['current'], tot['year_ago'], L['new'])}</td>"
                   f"<td>{delta(imp['current'], imp['previous'], L['new'])} / {delta(imp['current'], imp['year_ago'], L['new'])}</td></tr>")
        out.append("</tbody></table>")
    counts = [f"{L[v].lower()} — {sum(1 for a in articles.values() if a['verdict'] == v)}" for v in VERDICTS]
    if in_list_gone:
        counts.append(f"{L['gone_verdict'].lower()} — {len(in_list_gone)}")
    counts.append(f"{L['unchanged']} — {len(verdicts.get('unchanged') or [])}")
    out.append(f"<p>{L['verdict_counts']}: {', '.join(counts)}.</p>")

    out.append(f"<h3>{L['summary']}</h3>")
    out.append(f"<table><thead><tr><th>{L['num']}</th><th>{L['article']}</th><th>{L['verdict']}</th>"
               + (f"<th>{L['clicks_path']}</th><th>{L['change']}</th><th>{L['imp_now']}</th><th>{L['position']}</th>" if windows else "")
               + "</tr></thead><tbody>")
    shown = sorted([u for u in articles] + [_norm(r["url"]) for r in in_list_gone], key=lambda u: number[u])
    for u in shown:
        n = number[u]
        rec = records.get(u) or {}
        if u in articles:
            h1 = (rec.get("h1") or [u.rsplit("/", 1)[-1]])[0]
            cell, verdict = f'<a href="#a{n}">{escape(h1)}</a>', L[articles[u]["verdict"]]
        else:
            cell, verdict = escape(u.rsplit("/", 1)[-1]), L["gone_verdict"]
        row = f"<tr><td>{n}</td><td>{cell}</td><td>{verdict}</td>"
        page = gsc.get(u)
        if windows:
            c, p, y = (_metrics(page, w) for w in ("current", "previous", "year_ago"))
            change = (delta(c["clicks"], p["clicks"], L["new"]) if max(c["clicks"], p["clicks"]) >= 10
                      else delta(c["impressions"], p["impressions"], L["new"]) + L["imp_suffix"])
            row += (f"<td>{fmt(y['clicks'])} → {fmt(p['clicks'])} → <strong>{fmt(c['clicks'])}</strong></td>"
                    f"<td>{change}</td><td>{fmt(c['impressions'])}</td><td>{pos(c['position'])}</td>")
        out.append(row + "</tr>")
    out.append("</tbody></table><hr />")

    out.append(f"<h2>{L['articles']}</h2>")
    for u in sorted(articles, key=lambda x: number[x]):
        v, n, rec = articles[u], number[u], records.get(u) or {}
        url = next(x for x in urls if _norm(x) == u)
        h1 = (rec.get("h1") or [url])[0]
        out.append(f'<h3 id="a{n}">{n}. {escape(h1)}</h3>')
        out.append(f"<p>{link(url)} · {L['published']} {dmy(rec.get('published'))} · {rec.get('copy_words', 0)} {L['words']}</p>")
        if u in gsc:
            out.extend(traffic_table(gsc[u], L, labels))
        if v["verdict"] == "remove":
            out.append(f"<p><strong>{L['decision']}: {L['redirect_to']} {link(v['redirect'])}.</strong> {v.get('why', '')}</p>")
            if v.get("transfer"):
                out.append(f"<p><strong>{L['transfer']}</strong> {v['transfer']}</p>")
            out.append(f"<p><strong>{L['important']}</strong> {L['remove_note']}</p>")
            continue
        out.append(f"<p><strong>{L['decision']}: {L[v['verdict']].lower()}.</strong> {v.get('why', '')}</p>")
        if v.get("outdated"):
            out.append(f"<p><strong>{L['outdated']}</strong></p><ul>" + "".join(f"<li>{x}</li>" for x in v["outdated"]) + "</ul>")
        if v["verdict"] == "expand":
            queries = [q for q in (gsc.get(u) or {}).get("queries", [])
                       if q.get("position") and q["position"] <= QUERY_MAX_POSITION and len(q["query"]) > 6][:QUERY_ROWS]
            if queries:
                out.append(f"<p><strong>{L['queries']}</strong> {L['queries_hint']}:</p>")
                out.append(f"<table><thead><tr><th>{L['query']}</th><th>{L['impressions']}</th><th>{L['clicks']}</th>"
                           f"<th>{L['position']}</th></tr></thead><tbody>"
                           + "".join(f"<tr><td>{escape(q['query'])}</td><td>{fmt(q['impressions'])}</td><td>{q['clicks']}</td>"
                                     f"<td>{pos(q['position'])}</td></tr>" for q in queries)
                           + "</tbody></table>")
            hint = L["expand_hint"].format(target=escape(str(v["target_words"])), words=rec.get("copy_words", 0))
            out.append(f"<p><strong>{L['expand']}</strong> {hint}:</p><ul>" + "".join(f"<li>{x}</li>" for x in v["expand"]) + "</ul>")
        if v.get("rules"):
            out.append(f"<p><strong>{L['rules']}</strong></p><ul>" + "".join(f"<li>{x}</li>" for x in v["rules"]) + "</ul>")
    return "\n".join(out)


def render(body: str, verdicts: dict, template_path: str) -> str:
    with open(template_path, encoding="utf-8") as fh:
        template = fh.read()
    title = verdicts.get("title", "")
    return (template.replace("{{LANG}}", verdicts.get("lang", "uk"))
            .replace("{{DOC_TITLE}}", escape(title))
            .replace("<!-- REPORT SECTIONS GO HERE -->", body))


def main() -> int:
    ap = argparse.ArgumentParser(description="Build the copywriter refresh brief (HTML) from corpus, GSC and verdicts")
    ap.add_argument("urls", help="URL list in the order the articles are numbered")
    ap.add_argument("--corpus", required=True, help="corpus.json from page_corpus.py")
    ap.add_argument("--gsc", action="append", default=[], help="gsc.json from gsc_pages.py (repeatable)")
    ap.add_argument("--verdicts", required=True, help="verdicts.json written by the skill")
    ap.add_argument("--out", required=True, help="HTML document to write")
    ap.add_argument("--template", default=DEFAULT_TEMPLATE, help="Report template (default: tech-seo-report)")
    ap.add_argument("--check-redirects", action="store_true", help="Request every redirect target; anything but 200 fails")
    args = ap.parse_args()

    try:
        urls, records, gsc, windows, verdicts = load_inputs(args.urls, args.corpus, args.gsc, args.verdicts)
    except (OSError, ValueError, KeyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    errors = validate(urls, records, verdicts)
    if errors:
        print("Verdicts are not valid:\n  " + "\n  ".join(errors), file=sys.stderr)
        return 1
    if args.check_redirects:
        failed = check_redirect_targets(verdicts)
        if failed:
            print("Redirect targets that do not answer 200:\n  " + "\n  ".join(failed), file=sys.stderr)
            return 2
    html = render(build_body(urls, records, gsc, windows, verdicts), verdicts, args.template)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(html)
    articles = verdicts.get("articles") or {}
    counts = {v: sum(1 for a in articles.values() if a["verdict"] == v) for v in VERDICTS}
    print(f"Brief written to {args.out}: {counts}, gone {len((verdicts.get('gone') or {}).get('rows') or [])}, "
          f"unchanged {len(verdicts.get('unchanged') or [])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

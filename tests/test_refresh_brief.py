"""Offline tests for refresh_brief: verdict validation and document layout."""

from __future__ import annotations

import os
import sys

_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import refresh_brief  # noqa: E402

B = "https://example.com/blog/"
URLS = [B + "a/", B + "b/", B + "c/", B + "d/"]
WINDOWS = {"current": ["2026-08-19", "2026-11-16"], "previous": ["2026-05-21", "2026-08-18"],
           "year_ago": ["2025-08-20", "2025-11-17"]}


def _m(clicks, imp, position=7.0):
    return {"clicks": clicks, "impressions": imp, "ctr": 0.0, "position": position}


def _records():
    return {
        refresh_brief._norm(B + "a/"): {"url": B + "a/", "h1": ["Article A"], "copy_words": 300,
                                        "published": "2022-10-16", "status_code": 200},
        refresh_brief._norm(B + "b/"): {"url": B + "b/", "h1": ["Article B"], "copy_words": 500,
                                        "published": "2023-01-01", "status_code": 200},
        refresh_brief._norm(B + "c/"): {"url": B + "c/", "h1": [], "copy_words": 0, "status_code": 404},
        refresh_brief._norm(B + "d/"): {"url": B + "d/", "h1": ["Article D"], "copy_words": 400, "status_code": 200},
    }


def _gsc():
    page = lambda u, c, p, y: {"url": u, "current": c, "previous": p, "year_ago": y, "trend": "flat",
                               "queries": [{"query": "зарплата брутто це", "clicks": 2, "impressions": 309, "ctr": 0, "position": 6.9},
                                           {"query": "так", "clicks": 0, "impressions": 1, "ctr": 0, "position": 2}]}
    return {refresh_brief._norm(u): page(u, _m(10, 900), _m(20, 1200), _m(40, 2000)) for u in URLS}


def _verdicts(**over):
    v = {
        "lang": "uk", "title": "ТЗ", "meta": "meta",
        "articles": {
            B + "a/": {"verdict": "expand", "why": "w", "outdated": ["x"], "expand": ["y"], "target_words": "1200–1500"},
            B + "b/": {"verdict": "remove", "why": "w", "redirect": B + "a/", "transfer": "t"},
        },
        "unchanged": [B + "d/"],
        "gone": {"rows": [{"url": B + "c/", "redirect": B + "a/"}]},
    }
    v.update(over)
    return v


def test_valid_verdicts_have_no_errors():
    assert refresh_brief.validate(URLS, _records(), _verdicts()) == []


def test_redirect_to_a_removed_or_404_page_is_rejected():
    # agency.example: the 2026-10 brief sent /skilky-mozhna-realno-zarobyty-v-yevropi/
    # to /skilky-zaroblyayut-u-yevropi-v-2025-roczi/, which was itself deleted (404).
    v = _verdicts()
    v["articles"][B + "b/"]["redirect"] = B + "c/"
    errors = refresh_brief.validate(URLS, _records(), v)
    assert any("itself removed or 404" in e for e in errors)


def test_url_without_decision_is_reported():
    v = _verdicts(unchanged=[])
    assert any(e.startswith(B + "d/") and "no decision" in e for e in refresh_brief.validate(URLS, _records(), v))


def test_remove_without_redirect_and_expand_without_items_fail():
    v = _verdicts()
    v["articles"][B + "b/"].pop("redirect")
    v["articles"][B + "a/"]["expand"] = []
    errors = refresh_brief.validate(URLS, _records(), v)
    assert any("remove needs a redirect" in e for e in errors)
    assert any("expand needs" in e for e in errors)


def test_document_layout():
    body = refresh_brief.build_body(URLS, _records(), _gsc(), WINDOWS, _verdicts())
    # Anchored summary rows, sorted by list number; unchanged pages never appear.
    assert '<a href="#a1">Article A</a>' in body and '<h3 id="a2">' in body
    assert body.index('id="a1"') < body.index('id="a2"')
    assert "Article D" not in body and B + "d/" not in body
    # Deleted-without-redirect table and per-article traffic with change arrows.
    assert "Терміново: видалені сторінки без редиректу" in body
    assert "▼&nbsp;-50&nbsp;%" in body
    # Expand articles show GSC queries, filtering one-word noise.
    assert "зарплата брутто це" in body and "<td>так</td>" not in body
    assert "Сторінку не видаляти, доки не налаштовано 301" in body


def test_without_gsc_the_brief_says_so():
    body = refresh_brief.build_body(URLS, _records(), {}, None, _verdicts())
    assert "Дані Search Console недоступні" in body
    assert "Кліки: рік тому" not in body


def test_delta_formatting():
    assert refresh_brief.delta(130, 100) == "▲&nbsp;+30&nbsp;%"
    assert refresh_brief.delta(0, 0) == "—"
    assert refresh_brief.delta(5, 0, "нове") == "нове"

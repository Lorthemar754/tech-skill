"""Regression tests for scripts/content_audit.py and scripts/page_corpus.py.

Each case reproduces a false finding seen on a real Webflow dental site:
zero-width padding read as truncation, a heading glued to its paragraph read
as a doubled word, a 404 read as thin copy, and a reviews widget on a subset
of pages read as cross-page duplication.
"""

from __future__ import annotations

import os
import sys

import pytest

_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

pytest.importorskip("bs4")

import content_audit  # noqa: E402
from page_corpus import normalize_space  # noqa: E402

BASE = "https://example.com"


def _page(url: str, copy: str, **extra) -> dict:
    rec = {
        "url": url, "status_code": 200, "error": None, "page_type": "info",
        "h1": ["H"], "headings": [{"level": 1, "text": "H"}],
        "title": "t", "meta_description": "d", "main_copy": copy,
        "copy_words": len(copy.split()), "items": [], "copy_structure": {},
    }
    rec.update(extra)
    return rec


def test_normalize_space_drops_zero_width_characters():
    assert normalize_space("улыбки. ‍ ‍") == "улыбки."
    assert normalize_space("‍") == ""


def test_zero_width_padding_is_not_truncation():
    copy = "Текст заканчивается точкой. ‍ ‍"
    assert "no_terminal_punctuation" not in content_audit._truncation(copy)


def test_missing_period_is_still_truncation():
    copy = "цена и другая информация есть на нашем сайте ‍"
    assert "no_terminal_punctuation" in content_audit._truncation(copy)


def test_heading_followed_by_same_word_is_not_doubled():
    copy = "Что такое элайнеры Элайнеры — прозрачные каппы для выравнивания."
    headings = [{"level": 2, "text": "Что такое элайнеры"}]
    assert content_audit._grammar_flags(copy, headings) == []


def test_real_doubled_word_is_flagged():
    copy = "Лечение зубов зубов проводится без боли."
    assert content_audit._grammar_flags(copy, []) == ["doubled_word(1)"]


def test_http_error_page_is_a_failure_not_thin():
    corpus = [_page(f"{BASE}/a", "Нормальный текст. " * 60),
              _page(f"{BASE}/gone", "", status_code=404, h1=["Ошибка"])]
    result = content_audit.audit(corpus)
    assert result["pages_analyzed"] == 1
    assert result["failures"][0]["error"] == "HTTP 404"
    err = [r for r in result["rows"] if r["priority"] == "ERR"]
    assert [r["url"] for r in err] == [f"{BASE}/gone"]
    assert result["rows"][0]["priority"] == "ERR"


def test_widget_on_a_subset_of_pages_is_boilerplate_not_duplication():
    widget = ("Спасибо всей команде клиники за внимательное отношение и отличный "
              "результат лечения, рекомендую друзьям и знакомым без сомнений. ") * 4
    corpus = []
    for i in range(9):
        corpus.append(_page(f"{BASE}/hub{i}", widget))
    for i in range(60):
        corpus.append(_page(f"{BASE}/page{i}",
                            " ".join(f"уникальное{i}слово{j}" for j in range(80)) + "."))
    rows = {r["url"]: r for r in content_audit.audit(corpus)["rows"]}
    hub = rows[f"{BASE}/hub0"]
    assert hub["boilerplate_ratio"] >= 0.7
    assert hub["duplicate_copy_with"] == ""


def test_copy_pasted_to_two_pages_is_still_duplication():
    shared = " ".join(f"общий{j} текст{j}" for j in range(60)) + "."
    corpus = [_page(f"{BASE}/a", shared), _page(f"{BASE}/b", shared)]
    corpus += [_page(f"{BASE}/p{i}", " ".join(f"u{i}w{j}" for j in range(80)) + ".")
               for i in range(20)]
    rows = {r["url"]: r for r in content_audit.audit(corpus)["rows"]}
    assert rows[f"{BASE}/a"]["duplicate_copy_with"] == f"{BASE}/b"


@pytest.mark.parametrize("comment, expected", [
    ("склеить 301 с /sdelat-plombu.", f"склеить 301 с {BASE}/ru/services/sdelat-plombu."),
    ("см. /ru/services/sdelat-plombu", f"см. {BASE}/ru/services/sdelat-plombu"),
    ("хаб /services-ru/implantacija-zubov", f"хаб {BASE}/ru/services-ru/implantacija-zubov"),
    ("canonical на /ru/404", f"canonical на {BASE}/ru/404"),
    ("уже полный {0}/ru/services/sdelat-plombu".format(BASE),
     f"уже полный {BASE}/ru/services/sdelat-plombu"),
    ("расход л/мин и 30/33 предложений", "расход л/мин и 30/33 предложений"),
])
def test_absolutize_links(comment, expected):
    urls = [f"{BASE}/ru/services/sdelat-plombu",
            f"{BASE}/ru/services/implantacija-zubov",
            f"{BASE}/ru/services-ru/implantacija-zubov"]
    out, unresolved = content_audit.absolutize_links(comment, urls[0], urls)
    assert out == expected
    assert unresolved == []


def test_ambiguous_slug_is_left_and_reported():
    urls = [f"{BASE}/ru/services/implantacija-zubov",
            f"{BASE}/ru/services-ru/implantacija-zubov"]
    out, unresolved = content_audit.absolutize_links(
        "конкурирует с /implantacija-zubov", urls[0], urls)
    assert out == "конкурирует с /implantacija-zubov"
    assert unresolved == ["/implantacija-zubov"]

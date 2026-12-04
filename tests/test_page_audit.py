"""Offline tests for scripts/page_audit.py.

``audit_html`` is a pure function over fetched HTML, so these run without
network access. They pin the contract that matters most: the single-page
review uses the same editorial word count as the bulk content audit.
"""

from __future__ import annotations

import datetime
import os
import sys

import pytest

_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

pytest.importorskip("bs4")

import page_audit  # noqa: E402

URL = "https://example.com/guide/"
TODAY = datetime.date(2026, 9, 1)

PROSE = " ".join(
    f"Sentence {i} explains how to choose equipment for a small workshop in detail."
    for i in range(12)
)

HTML = f"""<!doctype html><html lang="en"><head>
<title>Choosing workshop equipment: a practical guide</title>
<meta name="description" content="short">
<link rel="canonical" href="{URL}">
<script src="/app.js"></script>
<script type="application/ld+json">{{"@context":"https://schema.org","@type":"HowTo","name":"x"}}</script>
<script type="application/ld+json">{{not json</script>
</head><body>
<nav><a href="/a/">Menu one</a><a href="/b/">Menu two</a><a href="/c/">Menu three</a></nav>
<h1>Choosing workshop equipment</h1>
<div class="entry-content"><p>{PROSE}</p><p>Prices were checked in 2019.</p></div>
<img src="/hero.jpg">
<img src="/logo.webp" alt="Logo" width="10" height="10" loading="lazy">
<a href="https://other.example/ref">source</a>
<footer>Footer text that should not count as copy at all.</footer>
</body></html>"""


@pytest.fixture(scope="module")
def result():
    return page_audit.audit_html(URL, URL, HTML, {"X-Robots-Tag": "index"}, today=TODAY)


def _messages(result, area):
    return [f["message"] for f in result["findings"] if f["area"] == area]


def test_editorial_word_count_excludes_chrome(result):
    content = result["content"]
    assert 0 < content["copy_words"] < content["raw_word_count"]
    assert "Footer" not in content["main_copy"]
    assert "Menu" not in content["main_copy"]


def test_meta_and_indexability(result):
    assert result["meta"]["canonical_is_self"] is True
    assert result["meta"]["desc_len"] == 5
    assert any("meta description" in m for m in _messages(result, "meta"))
    assert not _messages(result, "indexability")


def test_schema_deprecated_and_invalid_blocks_are_reported(result):
    schema = result["schema"]
    assert schema["json_ld_blocks"] == 2
    assert "HowTo" in schema["deprecated"]
    assert len(schema["parse_errors"]) == 1


def test_images_and_perf_hints(result):
    images = result["images"]
    assert images["missing_alt"] == ["https://example.com/hero.jpg"]
    assert images["missing_dimensions"] == ["https://example.com/hero.jpg"]
    assert images["lazy_methods"] == {"none": 1, "native": 1}
    assert result["perf_hints"]["render_blocking_scripts"] == ["/app.js"]


def test_stale_year_and_links(result):
    assert result["content"]["stale_years"] == ["2019"]
    assert result["links"]["external"] == 1
    assert result["links"]["internal"] == 3


def test_findings_are_sorted_by_severity(result):
    order = [page_audit.SEVERITY_ORDER[f["severity"]] for f in result["findings"]]
    assert order == sorted(order)


def test_noindex_header_is_critical():
    res = page_audit.audit_html(URL, URL, HTML, {"x-robots-tag": "noindex"}, today=TODAY)
    assert res["findings"][0]["severity"] == "critical"
    assert "noindex" in res["findings"][0]["message"]


def test_slug_in_json_ld_type_is_reported_as_invalid():
    # CMS templates that bind a slug or title field to @type produce nodes
    # Google ignores; they were listed as ordinary types.
    html = HTML.replace(
        '{not json',
        '{"@context":"https://schema.org","@type":"how-long-does-treatment-take","mainEntity":[]}')
    res = page_audit.audit_html(URL, URL, html, {}, today=TODAY)
    schema = res["schema"]
    assert schema["invalid_types"] == ["how-long-does-treatment-take"]
    assert "how-long-does-treatment-take" not in schema["types"]
    assert any("not a schema.org type" in m for m in _messages(res, "schema"))


def test_schema_org_iri_type_is_valid():
    html = HTML.replace(
        '{not json', '{"@context":"https://schema.org","@type":"https://schema.org/Dentist","name":"x"}')
    res = page_audit.audit_html(URL, URL, html, {}, today=TODAY)
    assert res["schema"]["invalid_types"] == []

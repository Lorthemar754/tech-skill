"""Offline checks for the report skill: template contract and publish wiring.

The publisher's preflight rejects leftover ``{{...}}`` placeholders and the
"REPORT SECTIONS GO HERE" marker, so the template must carry exactly the
placeholders report-format.md documents, and nothing else.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL = os.path.join(ROOT, "skills", "tech-seo-report")
TEMPLATE = os.path.join(SKILL, "references", "report-template.html")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def test_template_placeholders_match_the_format_doc():
    html = _read(TEMPLATE)
    assert set(re.findall(r"\{\{[A-Z_]+\}\}", html)) == {"{{LANG}}", "{{DOC_TITLE}}"}
    assert html.count("<!-- REPORT SECTIONS GO HERE -->") == 1
    fmt = _read(os.path.join(SKILL, "references", "report-format.md"))
    for token in ("{{LANG}}", "{{DOC_TITLE}}", "REPORT SECTIONS GO HERE", 'class="checklist"'):
        assert token in fmt


def test_column_rules_apply_to_checklist_tables_only():
    # Plain tables (page score cards, cannibal clusters) must not get the
    # checklist's narrow priority/status columns.
    css = _read(TEMPLATE).split("<style>")[1].split("</style>")[0]
    # Rows get data-s only inside checklist tables, so tr[data-s] rules are scoped too.
    assert not re.search(r"(?<!checklist )(?<!\[data-s\] )t[dh]:(first-child|nth-child)", css)
    assert "table.checklist td:nth-child(4)" in css


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_publish_dry_run_accepts_a_filled_template(tmp_path):
    html = (_read(TEMPLATE).replace("{{LANG}}", "ru").replace("{{DOC_TITLE}}", "Тест")
            .replace("<!-- REPORT SECTIONS GO HERE -->", "<h1>Тест</h1><p>ok</p>"))
    doc = tmp_path / "report.html"
    doc.write_text(html, encoding="utf-8")
    env = {**os.environ, "HTML_REPORT_API_URL": "https://reports.invalid", "HTML_REPORT_TOKEN": "t"}
    out = subprocess.run([os.path.join(ROOT, "bin", "tech-seo"), "publish", str(doc), "--dry-run"],
                         env=env, capture_output=True, text=True, cwd=tmp_path)
    assert out.returncode == 0, out.stderr
    assert "nothing was sent" in out.stdout and "Тест" in out.stdout
    # An unfilled template is refused by the preflight.
    doc.write_text(_read(TEMPLATE), encoding="utf-8")
    bad = subprocess.run([os.path.join(ROOT, "bin", "tech-seo"), "publish", str(doc), "--dry-run"],
                         env=env, capture_output=True, text=True, cwd=tmp_path)
    assert bad.returncode == 1 and "unfilled template placeholders" in bad.stderr

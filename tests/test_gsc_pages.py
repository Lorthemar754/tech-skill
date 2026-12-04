"""Offline tests for gsc_pages: property choice, windows, trend label, .env writes."""

from __future__ import annotations

import datetime as dt
import os
import sys

import pytest

_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

pytest.importorskip("requests")

import gsc_pages  # noqa: E402


def _m(clicks, impressions):
    return {"clicks": clicks, "impressions": impressions, "ctr": 0.0, "position": 10.0}


def test_domain_property_beats_url_prefix():
    # agency.example has both sc-domain:agency.example and https://agency.example/;
    # the domain property also covers www and http variants.
    props = ["https://agency.example/", "sc-domain:agency.example", "https://agency-de.example/"]
    assert gsc_pages.pick_property(props, "https://agency.example/blog/x/") == "sc-domain:agency.example"


def test_url_prefix_property_is_used_when_no_domain_property():
    props = ["https://agency-de.example/", "https://agency.example/"]
    assert gsc_pages.pick_property(props, "https://agency.example/blog/x/") == "https://agency.example/"
    assert gsc_pages.pick_property(props, "https://other.com/") is None


def test_windows_are_adjacent_and_lag_behind_today():
    win = gsc_pages.windows(90, today=dt.date(2026, 10, 20))
    assert win["current"] == ("2026-07-20", "2026-10-17")
    assert win["previous"][1] == "2026-07-19"
    assert win["year_ago"][1] == "2025-10-18"


@pytest.mark.parametrize("cur,prev,label", [
    (_m(130, 4000), _m(100, 3800), "growing"),
    (_m(70, 3000), _m(100, 3100), "declining"),
    (_m(105, 3000), _m(100, 3100), "flat"),
    (_m(1, 12), _m(0, 9), "no_data"),
    # Too few clicks to compare: impressions decide.
    (_m(2, 900), _m(3, 500), "growing"),
])
def test_trend_label(cur, prev, label):
    assert gsc_pages.trend(cur, prev) == label


def test_env_value_is_replaced_not_duplicated(tmp_path):
    path = tmp_path / ".env"
    path.write_text("HTML_REPORT_TOKEN=a\nGSC_REFRESH_TOKEN=old\n", encoding="utf-8")
    gsc_pages._write_env_value(str(path), "GSC_REFRESH_TOKEN", "new")
    assert path.read_text(encoding="utf-8") == "HTML_REPORT_TOKEN=a\nGSC_REFRESH_TOKEN=new\n"
    gsc_pages._write_env_value(str(path), "OTHER", "x")
    assert path.read_text(encoding="utf-8").endswith("OTHER=x\n")

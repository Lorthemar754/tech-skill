"""Offline tests for gsc_audit's pure helpers.

Fixtures reproduce shop-one.example (2026-12): the Russian version lives at the root
(/tv/, /lg) and 302-redirects to /uk/... without a language cookie; GSC still
shows impressions for ?page=2, //uk/blog/ and index.php?route= URLs.
"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import gsc_audit as ga  # noqa: E402

HOME = "https://shop-one.example/uk"


def row(url, clicks, impressions):
    return {"keys": [url], "clicks": clicks, "impressions": impressions}


ROWS = [
    row("https://shop-one.example/uk", 100, 5000),
    row("https://shop-one.example/uk/tv/", 40, 2000),
    row("https://shop-one.example/tv/", 30, 1500),           # RU root form
    row("https://shop-one.example/lg", 5, 400),
    row("https://shop-one.example/uk/lg?page=2", 0, 120),
    row("https://shop-one.example//uk/blog/", 0, 15),
    row("https://shop-one.example/index.php?route=product/product&product_id=387608", 1, 60),
    row("https://shop-one.example/uk/lg/", 2, 50),           # slash pair with /uk/lg
    row("https://shop-one.example/uk/lg", 20, 900),
]

CRAWL = [
    {"url": "https://shop-one.example/tv/", "final_url": "https://shop-one.example/uk/tv/", "status": 200,
     "redirects": [{"url": "https://shop-one.example/tv/", "status_code": 302}]},
    {"url": "https://shop-one.example/uk/tv/", "final_url": "https://shop-one.example/uk/tv/", "status": 200, "redirects": []},
    {"url": "https://shop-one.example/uk/lg/knopki-pulta_netflix/", "final_url": "https://shop-one.example/uk/lg/knopki-pulta_netflix/",
     "status": 403, "redirects": []},
]


def test_language_split_counts_root_as_russian_version():
    out = ga.classify_gsc_pages(ROWS, HOME, CRAWL, None)
    # //uk/blog/ counts as uk: the double slash is reported as junk, not as another language
    assert out["by_language"]["uk"]["pages"] == 6
    # /tv/, /lg, index.php
    assert out["by_language"]["root"]["clicks"] == 36


def test_junk_urls_with_impressions_shop_one():
    out = ga.classify_gsc_pages(ROWS, HOME, CRAWL, None)
    junk = {j["url"]: j["reasons"] for j in out["junk_with_impressions"]["top"]}
    assert "query_parameter" in junk["https://shop-one.example/uk/lg?page=2"]
    assert "double_slash" in junk["https://shop-one.example//uk/blog/"]
    idx = junk["https://shop-one.example/index.php?route=product/product&product_id=387608"]
    assert "index_file" in idx and "query_parameter" in idx
    assert "https://shop-one.example/uk/tv/" not in junk


def test_junk_reasons_http_www_uppercase():
    assert ga.junk_reasons("http://shop-one.example/uk", HOME) == ["http"]
    assert ga.junk_reasons("https://www.shop-one.example/uk", HOME) == ["other_www_form"]
    assert ga.junk_reasons("https://shop-one.example/UK/LG", HOME) == ["uppercase"]


def test_slash_pairs_and_holder():
    out = ga.classify_gsc_pages(ROWS, HOME, CRAWL, None)
    sp = out["slash_pairs"]
    assert sp["pair_count"] == 1
    assert sp["pairs"][0]["without_slash"] == "https://shop-one.example/uk/lg"
    # brand pages and the /uk home have no slash: 126 clicks vs 72 with a slash
    assert sp["form_with_more_clicks"] == "without_slash"


def test_lost_traffic_flags_redirecting_ru_url():
    out = ga.classify_gsc_pages(ROWS, HOME, CRAWL, None)
    lost = {x["url"]: x for x in out["lost_traffic"]}
    assert lost["https://shop-one.example/tv/"]["redirected"] is True
    assert "https://shop-one.example/uk/tv/" not in lost
    # 403 filter page has no GSC clicks: not reported
    assert "https://shop-one.example/uk/lg/knopki-pulta_netflix/" not in lost


def test_not_in_sitemap_only_when_sitemap_given():
    assert ga.classify_gsc_pages(ROWS, HOME, CRAWL, None)["not_in_sitemap_with_clicks"] is None
    # shop-one sitemap lists only root (RU) URLs: every /uk/ URL with clicks is missing
    out = ga.classify_gsc_pages(ROWS, HOME, CRAWL, ["https://shop-one.example/tv/", "https://shop-one.example/lg"])
    urls = {x["url"] for x in out["not_in_sitemap_with_clicks"]["top"]}
    assert "https://shop-one.example/uk/tv/" in urls and "https://shop-one.example/tv/" not in urls


PAGES = [
    {"url": "https://shop-one.example/uk", "final_url": "https://shop-one.example/uk", "status": 200, "page_type": "home",
     "hreflang": [{"lang": "ru", "href": "https://shop-one.example/"}, {"lang": "uk", "href": "https://shop-one.example/uk"}],
     "canonical": "https://shop-one.example/uk", "canonical_is_self": True, "meta_robots": None},
    {"url": "https://shop-one.example/uk/lg", "final_url": "https://shop-one.example/uk/lg", "status": 200, "page_type": "product",
     "hreflang": [{"lang": "ru", "href": "https://shop-one.example/lg"}, {"lang": "uk", "href": "https://shop-one.example/uk/lg"}],
     "canonical": "https://shop-one.example/uk/lg", "canonical_is_self": True, "meta_robots": None},
    {"url": "https://shop-one.example/uk/sales/", "final_url": "https://shop-one.example/uk/sales/", "status": 200,
     "page_type": "product", "hreflang": [], "canonical": "https://shop-one.example/uk/sales/", "canonical_is_self": True,
     "meta_robots": "noindex,nofollow"},
    {"url": "https://shop-one.example/uk/air_mouse/", "final_url": "https://shop-one.example/uk/air_mouse/", "status": 200,
     "page_type": "category", "hreflang": [], "canonical": "https://shop-one.example/uk/air-mouse",
     "canonical_is_self": False, "meta_robots": None},
    {"url": "https://shop-one.example/uk/blog/", "final_url": "https://shop-one.example/uk/blog/", "status": 200,
     "page_type": "info", "hreflang": [], "canonical": None, "canonical_is_self": None, "meta_robots": None},
    {"url": "https://shop-one.example/lg", "final_url": "https://shop-one.example/uk/lg", "status": 200, "page_type": "product",
     "hreflang": []},
]


def test_pick_inspection_order_shop_one():
    urls = ga.pick_inspection_urls(HOME, PAGES, 20)
    assert urls[0] == "https://shop-one.example/uk"
    # RU alternates come right after the home page
    assert urls[1:3] == ["https://shop-one.example/", "https://shop-one.example/lg"]
    assert "https://shop-one.example/uk/sales/" in urls and "https://shop-one.example/uk/air_mouse/" in urls
    assert "https://shop-one.example/uk/blog/" in urls
    assert len(urls) == len(set(urls))


def test_pick_inspection_cap():
    assert len(ga.pick_inspection_urls(HOME, PAGES, 3)) == 3


def test_derive_sitemaps():
    entries = [
        {"path": "https://shop-one.example/sitemap.xml", "lastSubmitted": "2026-01-10T10:00:00Z",
         "lastDownloaded": "2026-10-01T10:00:00Z", "isPending": False, "isSitemapsIndex": False,
         "type": "sitemap", "warnings": "0", "errors": "2",
         "contents": [{"type": "web", "submitted": "12416", "indexed": "0"}]},
        {"path": "https://shop-one.example/old-sitemap.xml", "errors": "0", "warnings": "1"},
    ]
    out = ga.derive_sitemaps(entries, ["https://shop-one.example/sitemap.xml", "https://shop-one.example/sitemap-uk.xml"],
                             today=dt.date(2026, 12, 4))
    assert out["declared_in_robots_not_submitted"] == ["https://shop-one.example/sitemap-uk.xml"]
    assert out["submitted_not_declared"] == ["https://shop-one.example/old-sitemap.xml"]
    assert out["with_errors"] == ["https://shop-one.example/sitemap.xml"]
    assert out["never_downloaded"] == ["https://shop-one.example/old-sitemap.xml"]
    assert out["stale"][0]["path"] == "https://shop-one.example/sitemap.xml"
    assert out["submitted"][0]["contents"] == [{"type": "web", "submitted": 12416}]


def test_summarize_and_derive_inspection():
    resp = {"inspectionResult": {
        "indexStatusResult": {"verdict": "NEUTRAL", "coverageState": "Page with redirect",
                              "robotsTxtState": "ALLOWED", "pageFetchState": "SUCCESSFUL",
                              "googleCanonical": "https://shop-one.example/uk/lg", "userCanonical": "https://shop-one.example/lg",
                              "crawledAs": "MOBILE", "referringUrls": ["a", "b", "c", "d"]},
        "richResultsResult": {"verdict": "FAIL", "detectedItems": [
            {"richResultType": "Product snippets",
             "items": [{"issues": [{"issueMessage": "Missing field \"name\"", "severity": "ERROR"}]},
                       {"issues": [{"issueMessage": "Missing field \"name\"", "severity": "ERROR"}]}]}]},
    }}
    r = ga.summarize_inspection("https://shop-one.example/lg", resp)
    assert r["referring_urls"] == {"count": 4, "first": ["a", "b", "c"]}
    d = ga.derive_inspection([r])
    assert d["not_indexed"][0]["coverage_state"] == "Page with redirect"
    assert d["canonical_mismatch"][0]["google"] == "https://shop-one.example/uk/lg"
    # shop-one.example/lg repeats the same warning once per Product item: reported once with a count
    assert d["rich_result_issues"][0]["issues"] == [
        {"message": "Missing field \"name\"", "severity": "ERROR", "count": 2}]
    assert not d["crawled_as_desktop"] and not d["fetch_problems"]

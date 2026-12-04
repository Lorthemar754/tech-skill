"""Checks beyond the checklist: viewport facts, pasted-markup debris, serving
parity analysis and contradictory indexing signals. Offline fixtures, each
reproducing a real shop-one.example case."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import site_audit  # noqa: E402
import site_crawl  # noqa: E402
import site_probes  # noqa: E402


def _facts(head: str, body: str) -> dict:
    html = f"<html lang='uk'><head><title>T</title>{head}</head><body>{body}</body></html>"
    return site_crawl.extract_facts(html, "https://shop-one.example/uk/tv/", "https://shop-one.example/uk/tv/")


# --- viewport ---------------------------------------------------------------
def test_commented_viewport_is_not_a_tag():
    # shop-one.example/uk/tv/: the user-scalable=0 tag is commented out; another tool
    # reported it as a second, zoom-blocking viewport.
    f = _facts('<!-- <meta name="viewport" content="width=device-width, initial-scale=1, '
               'maximum-scale=1,user-scalable=0"/> -->'
               '<meta name="viewport" content="width=device-width, initial-scale=1">', "<h1>x</h1>")
    assert f["viewports"]["count"] == 1
    assert f["viewports"]["zoom_blocked"] is False


def test_two_viewports_and_zoom_block_detected():
    f = _facts('<meta name="viewport" content="width=device-width, maximum-scale=1, user-scalable=0">'
               '<meta name="viewport" content="width=device-width, initial-scale=1">', "<h1>x</h1>")
    assert f["viewports"]["count"] == 2
    assert f["viewports"]["zoom_blocked"] is True
    assert f["viewports"]["maximum_scale_below_2"] is True


# --- pasted markup ----------------------------------------------------------
WORD_COPY = (
    '<h2 align="center" style="text-align:center"><b><span lang="RU" style=\'font-size:14.0pt;'
    'font-family:"Calibri",sans-serif;mso-ascii-theme-font:minor-latin\'><o:p></o:p></span></b></h2>'
    '<p class="MsoNormal" style="mso-margin-top-alt:auto;font-family:Calibri">Пульти для телевізорів'
    '<o:p></o:p></p>'
)


def test_word_debris_and_empty_heading():
    # shop-one.example/tv/ (RU): 93 mso-* declarations, 23 <o:p>, an H2 holding only <o:p>.
    pm = _facts("", "<h1>Пульти</h1>" + WORD_COPY)["pasted_markup"]
    assert pm["mso_declarations"] == 2
    assert pm["o_p_tags"] == 2
    assert pm["mso_classes"] == 1
    assert "Calibri" in pm["inline_fonts"]
    assert [h["tag"] for h in pm["empty_headings"]] == ["h2"]


def test_clean_copy_has_no_debris():
    pm = _facts("", "<h1>Пульти</h1><h2>Як обрати</h2><p>Текст</p>")["pasted_markup"]
    assert pm["mso_declarations"] == pm["o_p_tags"] == pm["mso_classes"] == 0
    assert pm["empty_headings"] == []


def test_image_heading_is_not_empty():
    pm = _facts("", '<h1><img src="/logo.png" alt="Shop"></h1>')["pasted_markup"]
    assert pm["empty_headings"] == []


# --- serving parity ---------------------------------------------------------
def _sig(status, final, lang, hops):
    return {"status": status, "final_url": final, "lang": lang, "hops": hops, "title": None, "h1": None,
            "noindex": False, "error": None}


def test_parity_shop_one_ru_page():
    # shop-one.example/tv/: every browser 302s to /uk/tv/ whatever Accept-Language says;
    # Googlebot and a browser replaying the site's cookies get the RU page.
    redirect = _sig(200, "https://shop-one.example/uk/tv/", "uk", ["302 https://shop-one.example/tv/", "200 https://shop-one.example/uk/tv/"])
    ru = _sig(200, "https://shop-one.example/tv/", "ru", ["200 https://shop-one.example/tv/"])
    rows = [{"url": "https://shop-one.example/tv/", "expected_lang": "ru", "profiles": {
        "browser_no_lang": redirect, "browser_ru": redirect, "browser_uk": redirect,
        "googlebot": ru, "browser_with_cookies": {**ru, "cookie_names": ["language"]}}}]
    f = site_probes.parity_findings(rows)
    assert len(f["googlebot_differs"]) == 1
    assert len(f["browser_redirected"]) == 1
    assert f["ignores_accept_language"][0]["all_land_on"] == "https://shop-one.example/uk/tv/"
    assert f["cookie_dependent"][0]["cookie_names"] == ["language"]
    assert f["lang_mismatch"] == []


def test_parity_consistent_page_is_clean():
    ok = _sig(200, "https://shop-one.example/uk/tv/", "uk", ["200 https://shop-one.example/uk/tv/"])
    rows = [{"url": "https://shop-one.example/uk/tv/", "expected_lang": "uk", "profiles": {
        "browser_no_lang": ok, "browser_ru": ok, "browser_uk": ok, "googlebot": ok}}]
    assert all(not v for v in site_probes.parity_findings(rows).values())


def test_cookie_pairs_ignore_attributes():
    header = ("PHPSESSID=abc; expires=Sat, 05-Dec-2026 02:15:31 GMT; Max-Age=43200; path=/; HttpOnly, "
              "show_set_lang=1; expires=Sun, 03-Jan-2027 14:15:31 GMT; path=/; domain=shop-one.example")
    assert site_probes._cookie_pairs(header) == ["PHPSESSID=abc", "show_set_lang=1"]


def test_parity_targets_include_hreflang_alternates():
    home = {"url": "https://shop-one.example/uk", "lang": "uk", "hreflang": [
        {"lang": "ru", "href": "https://shop-one.example/"}, {"lang": "uk", "href": "https://shop-one.example/uk"}]}
    inner = {"url": "https://shop-one.example/uk/tv/", "lang": "uk", "hreflang": [
        {"lang": "ru", "href": "https://shop-one.example/tv/"}, {"lang": "uk", "href": "https://shop-one.example/uk/tv/"}]}
    targets, langs = site_audit.parity_targets([home, inner], home, ["https://shop-one.example/uk/tv/"])
    urls = {t["url"]: t["expected_lang"] for t in targets}
    assert urls["https://shop-one.example/tv/"] == "ru"
    assert urls["https://shop-one.example/uk"] == "uk"
    assert set(langs) == {"ru", "uk"}


# --- contradictory indexing signals ----------------------------------------
def _page(url, **kw):
    base = {"url": url, "final_url": url, "status": 200, "parsed": True, "redirects": [],
            "meta_robots": None, "x_robots_tag": None, "canonical": url, "canonical_is_self": True,
            "hreflang": []}
    base.update(kw)
    return base


def test_noindex_with_canonical_elsewhere_on_pagination():
    # shop-one.example/uk/tv/?page=2: noindex, follow + canonical to /uk/tv/.
    pages = [_page("https://shop-one.example/uk/tv/"),
             _page("https://shop-one.example/uk/tv/?page=2", meta_robots="noindex, follow",
                   canonical="https://shop-one.example/uk/tv/", canonical_is_self=False)]
    out = site_audit.index_signal_conflicts(pages, {}, {}, [])
    assert out["counts"]["noindex_with_canonical_elsewhere"] == 1
    assert out["counts"]["canonical_to_redirect"] == 0


def test_canonical_and_hreflang_targets_states():
    # shop-one.example: hreflang ru -> https://shop-one.example/lg answers 302 for a browser.
    pages = [_page("https://shop-one.example/uk/lg", hreflang=[{"lang": "ru", "href": "https://shop-one.example/lg"}]),
             _page("https://shop-one.example/lg", final_url="https://shop-one.example/uk/lg",
                   redirects=[{"url": "https://shop-one.example/lg", "status_code": 302}]),
             _page("https://shop-one.example/uk/air_mouse/", canonical="https://shop-one.example/uk/air-mouse",
                   canonical_is_self=False)]
    canon_targets = {"https://shop-one.example/uk/air-mouse": {"status": 404, "hops": [404], "noindex": False}}
    out = site_audit.index_signal_conflicts(pages, {}, canon_targets, ["https://shop-one.example/uk/air_mouse/"])
    assert out["counts"]["canonical_to_error"] == 1
    assert out["counts"]["canonicalized_in_sitemap"] == 1
    assert out["hreflang_to_non_canonical"][0]["state"] == "redirect"


def test_language_sitemap_candidates():
    # shop-one.example: /uk/sitemap.xml (12 427 URLs) is submitted in GSC but not in robots.txt.
    pages = [{"url": f"https://shop-one.example/uk/p{i}", "hreflang": [{"lang": "ru", "href": f"https://shop-one.example/p{i}"}]}
             for i in range(3)]
    sm = {"files": [{"url": "https://shop-one.example/sitemap.xml"}]}
    assert site_audit.language_sitemap_candidates("https://shop-one.example", pages, sm) == {
        "https://shop-one.example/uk/sitemap.xml": "language_folder"}


def test_googlebot_only_alternates_spread_by_type():
    # shop-one.example: RU alternates (/tv/, /lg) redirect for the crawler, so their
    # Word debris (shop-one.example/tv/) was invisible until fetched as Googlebot.
    pages = [_page("https://shop-one.example/uk/tv/", page_type="category",
                   hreflang=[{"lang": "ru", "href": "https://shop-one.example/tv/"}]),
             _page("https://shop-one.example/uk/lg", page_type="product",
                   hreflang=[{"lang": "ru", "href": "https://shop-one.example/lg"},
                             {"lang": "x-default", "href": "https://shop-one.example/xd"}])]
    alts = site_audit.googlebot_only_alternates(pages, {}, limit=5)
    assert alts == ["https://shop-one.example/tv/", "https://shop-one.example/lg"]


def test_inline_font_inside_single_quoted_style():
    pm = _facts("", "<h1>x</h1>" + WORD_COPY)["pasted_markup"]
    assert pm["inline_fonts"].get("Calibri") == 2

"""Offline tests for the checklist site audit.

Covers the pure parts of ``site_crawl``, ``site_probes``, ``pagespeed`` and
``site_audit.build_items``. Regression cases name the false finding they
reproduce; all of them were seen on shop-two.example during the first real run.
"""

from __future__ import annotations

import gzip
import os
import sys

import pytest

_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

pytest.importorskip("bs4")

import pagespeed  # noqa: E402
import site_audit  # noqa: E402
import site_crawl as sc  # noqa: E402
import site_probes as sp  # noqa: E402

HOME = "https://example.com/"

PROSE = " ".join(f"Речення {i} пояснює, як обрати запчастини для електромобіля." for i in range(15))

GTM = """<script>(function(w,d,s,l,i){w[l]=w[l]||[];var f=d.getElementsByTagName(s)[0],
j=d.createElement(s);j.src='https://www.googletagmanager.com/gtm.js?id='+i;f.parentNode.insertBefore(j,f);
})(window,document,'script','dataLayer','GTM-ABC123');</script>"""

HOME_HTML = f"""<!doctype html><html lang="ua"><head>
<title>Example shop: parts and service</title>
<meta name="description" content="Parts and service for electric cars in Kyiv.">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="canonical" href="{HOME}">
<link rel="icon" href="/favicon.png">
<meta property="og:title" content="Example"><meta property="og:description" content="d">
<meta property="og:image" content="https://example.com/og.png"><meta property="og:url" content="{HOME}">
{GTM}{GTM}
<script src="https://www.google.com/recaptcha/api.js"></script>
<script src="http://cdn.example.net/lib.js"></script>
<script type="application/ld+json">{{"@context":"https://schema.org","@type":"Organization","name":"Example","url":"{HOME}"}}</script>
<script type="application/ld+json">{{"@context":"https://schema.org","@type":"Product","name":"Wheel"}}</script>
<script type="application/ld+json">{{"@type":"BreadcrumbList","itemListElement":[
 {{"@type":"ListItem","position":1,"name":"Home","item":"{HOME}"}},
 {{"@type":"ListItem","position":3,"name":"Parts"}}]}}</script>
</head><body>
<header><nav><a href="/parts/">Parts</a><a href="/service/">Service</a><h4>Каталог</h4><h4>.</h4></nav></header>
<h1>Example shop</h1>
<div class="entry-content"><p>{PROSE}</p></div>
<div style="display:none">{PROSE}</div>
<img src="/a.jpg"><img src="/b.webp" alt="Wheel" srcset="/b-2x.webp 2x">
<form action="/callback"><input type="email" name="email"><textarea name="m"></textarea></form>
<a href="https://casino.example.org/">лучшее казино</a>
<footer><a href="/cdn-cgi/l/email-protection#abc">[email&#160;protected]</a>
<a href="https://www.facebook.com/example" rel="nofollow">fb</a></footer>
</body></html>"""


@pytest.fixture(scope="module")
def home_facts():
    return sc.extract_facts(HOME_HTML, HOME, HOME)


# --- site_crawl.extract_facts ------------------------------------------------
def test_duplicate_gtm_snippet_is_reported(home_facts):
    assert home_facts["analytics"]["gtm"] == {"GTM-ABC123": 2}
    assert home_facts["analytics_duplicates"] == ["GTM container GTM-ABC123 x2"]
    assert sc.has_google_analytics(home_facts["analytics"])


def test_cloudflare_email_protection_link_is_not_a_page_link(home_facts):
    # shop-two.example: every footer linked /cdn-cgi/l/email-protection, which 404s for
    # clients that do not run Cloudflare's decoder -> reported as a broken link.
    assert not any("/cdn-cgi/" in link["href"] for link in home_facts["internal_links"])


def test_link_zones_and_external_flags(home_facts):
    zones = {link["href"]: link["zone"] for link in home_facts["internal_links"]}
    assert zones["https://example.com/parts/"] == "nav"
    fb = next(x for x in home_facts["external_links"] if "facebook" in x["href"])
    assert fb["nofollow"] and fb["zone"] == "footer"
    assert home_facts["spam_links"] == ["https://casino.example.org/"]


def test_chrome_headings_skip_punctuation_only(home_facts):
    # shop-two.example: an empty <h4>.</h4> in every menu was listed as a menu heading.
    assert home_facts["chrome_headings"] == ["h4: Каталог"]


def test_mixed_content_forms_and_captcha(home_facts):
    assert home_facts["mixed_content"] == ["<script> http://cdn.example.net/lib.js"]
    assert home_facts["user_forms"] == 1
    assert home_facts["captcha"] == ["recaptcha"]


def test_images_and_hidden_inline(home_facts):
    img = home_facts["images"]
    assert (img["count"], img["missing_alt"], img["with_srcset"], img["legacy_format"]) == (2, 1, 1, 1)
    assert home_facts["hidden_inline"][0]["zone"] == "content"


def test_schema_property_rules(home_facts):
    schema = home_facts["schema"]
    assert {"Organization", "Product", "BreadcrumbList"} <= set(schema["types"])
    issues = schema["issues"]
    assert "Product: needs one of offers, review, aggregateRating" in issues
    assert "BreadcrumbList: positions are not 1..n" in issues
    assert not any(i.startswith("Organization: missing required") for i in issues)


def test_duplicate_titles_and_copy_across_pages(home_facts):
    base = {"status": 200, "redirects": [], "parsed": True, "meta_robots": None,
            "x_robots_tag": None, "canonical_is_self": True}
    a = {**home_facts, **base, "url": "https://example.com/a/"}
    b = {**home_facts, **base, "url": "https://example.com/b/"}
    c = {**home_facts, **base, "url": "https://example.com/c/", "canonical_is_self": False}
    out = sc.analyse([a, b, c])
    assert out["duplicate_titles"][0][1] == ["https://example.com/a/", "https://example.com/b/"]
    assert out["duplicate_copy"] == [["https://example.com/a/", "https://example.com/b/"]]


# --- site_probes: robots.txt -------------------------------------------------
ROBOTS = """User-agent: *
Disallow: /admin/
Disallow: /*?sort=
Disallow: /*.pdf$
Allow: /admin/public/

User-agent: Googlebot
Disallow: /private/
"""


def test_robots_wildcards_and_longest_match():
    r = sp.RobotsRules(ROBOTS)
    assert not r.allowed("https://x/admin/secret", "Bingbot")
    assert r.allowed("https://x/admin/public/page", "Bingbot")
    assert not r.allowed("https://x/catalog/?sort=price", "Bingbot")
    assert not r.allowed("https://x/files/a.pdf", "Bingbot")
    assert r.allowed("https://x/files/a.pdf?x=1", "Bingbot")


def test_robots_specific_group_replaces_star():
    r = sp.RobotsRules(ROBOTS)
    assert r.allowed("https://x/admin/secret", "Googlebot")  # Googlebot group has no /admin/ rule
    assert not r.allowed("https://x/private/1", "Googlebot")


def test_analyse_robots_issues():
    out = sp.analyse_robots("Disallow: /x\nUser-agent: *\nNoindex: /y\nHost: example.com\nSitemap: /s.xml\n")
    joined = " ".join(out["issues"])
    assert "before any User-agent" in joined
    assert "Noindex" in joined and "absolute URL" in joined
    assert any("Yandex" in i for i in out["info"])
    assert sp.analyse_robots("User-agent: *\nDisallow: /\n")["blocks_all_googlebot"]


# --- site_probes: sitemaps ---------------------------------------------------
URLSET = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://example.com/a/</loc><lastmod>2026-01-01</lastmod></url>
<url><loc>https://example.com/b/</loc></url></urlset>"""


def test_parse_sitemap_urlset_gzip_and_index():
    out = sp.parse_sitemap(gzip.compress(URLSET))
    assert out["kind"] == "urlset" and out["urls"] == ["https://example.com/a/", "https://example.com/b/"]
    assert out["lastmod"] == 1
    idx = sp.parse_sitemap(b"<sitemapindex><sitemap><loc>https://example.com/s1.xml</loc></sitemap></sitemapindex>")
    assert idx["children"] == ["https://example.com/s1.xml"]
    assert sp.parse_sitemap(b"<html></html>")["error"]


def test_stratified_sample_covers_every_section():
    urls = [f"https://e.com/blog/{i}/" for i in range(20)] + ["https://e.com/shop/1/", "https://e.com/about/"]
    sample = sp.stratified_sample(urls, 4)
    assert {"https://e.com/shop/1/", "https://e.com/about/"} <= set(sample)


# --- site_probes: variant classification -------------------------------------
def _tr(*hops, final_status=None, canonical=None):
    hops = [{"url": u, "status": s, "location": None} for s, u in hops]
    return {"hops": hops, "final_status": final_status if final_status is not None else hops[-1]["status"],
            "final_url": hops[-1]["url"], "canonical": canonical, "error": None}


def test_classify_redirect_results():
    assert sp.classify(_tr((301, "https://www.e.com/"), (200, "https://e.com/")), "https://e.com/") == "permanent"
    assert sp.classify(_tr((302, "https://e.com/x"), (200, "https://e.com/")), "https://e.com/") == "temporary"
    assert sp.classify(_tr((301, "http://www.e.com/"), (301, "https://www.e.com/"), (200, "https://e.com/")),
                       "https://e.com/") == "chain"
    assert sp.classify(_tr((200, "https://e.com//x/"), canonical="https://e.com//x/"), "https://e.com/x/") == "duplicate"
    assert sp.classify(_tr((200, "https://e.com/X/"), canonical="https://e.com/x/"), "https://e.com/x/") == "canonicalized"


def test_redirect_ending_in_404_is_not_a_misdirected_301():
    # shop-two.example: /index.php 301s to /index.php/ which is 404 -- no duplicate
    # homepage, but it was reported as "301 to the wrong URL".
    tr = _tr((301, "https://e.com/index.php"), (404, "https://e.com/index.php/"))
    assert sp.classify(tr, "https://e.com/") == "redirect_to_404"


def test_build_variants_covers_each_checklist_row():
    v = sp.build_variants("https://e.com/", ["https://e.com/news/item/"])
    assert ("https://www.e.com/", "https://e.com/") in v["www"]
    assert ("https://e.com/news/item", "https://e.com/news/item/") in v["trailing_slash"]
    assert ("https://e.com/NEWS/ITEM/", "https://e.com/news/item/") in v["case"]
    assert ("https://e.com//news/item/", "https://e.com/news/item/") in v["double_slash"]
    assert ("https://e.com/news//item/", "https://e.com/news/item/") in v["double_slash"]
    assert len(v["random_404"]) == 5
    assert ("http://e.com/news/item/", "https://e.com/news/item/") in v["https"]


def test_security_headers():
    out = sp.security_headers({"Strict-Transport-Security": "max-age=100", "X-Powered-By": "PHP/7.2.34"})
    assert "HSTS max-age below 180 days" in out["issues"]
    assert any("version disclosed" in i for i in out["issues"])
    good = sp.security_headers({
        "Strict-Transport-Security": "max-age=31536000", "Content-Security-Policy": "frame-ancestors 'self'",
        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "strict-origin",
        "Permissions-Policy": "camera=()", "Server": "nginx"})
    assert good["issues"] == []


# --- site_audit ----------------------------------------------------------------
def test_country_code_in_lang_is_flagged():
    # shop-two.example: <html lang="ua"> passed as valid; Ukrainian is "uk".
    assert "use 'uk'" in site_audit.lang_problem("ua")
    assert site_audit.lang_problem("uk") is None
    assert site_audit.lang_problem("ru-UA") is None
    assert site_audit.lang_problem("x-default") is None
    assert site_audit.lang_problem("en_US")


def _page(facts: dict, url: str, depth: int) -> dict:
    return {**facts, "url": url, "final_url": url, "status": 200, "redirects": [], "error": None,
            "content_type": "text/html", "x_robots_tag": None, "parsed": True, "depth": depth}


def test_build_items_covers_all_74_rows(home_facts):
    inner_html = HOME_HTML.replace("<h1>Example shop</h1>", "").replace(
        f'<link rel="canonical" href="{HOME}">', "")
    inner = sc.extract_facts(inner_html, "https://example.com/parts/", "https://example.com/parts/")
    pages = [{**_page(home_facts, HOME, 0), "page_type": "home"},
             _page(inner, "https://example.com/parts/", 1)]
    assert inner["page_type"] == "product"
    empty = {"broken": [], "redirected": [], "errors": []}
    crawl = {"pages": pages, "uncrawled_discovered": 0, "robots_blocked_count": 0,
             "internal_link_targets": 2, "internal_link_targets_checked": 2, "internal_links": empty,
             "external_link_targets": 0, "external_link_targets_checked": 0, "external_links": empty,
             "inlinks": {HOME: 1, "https://example.com/parts/": 2}, **sc.analyse(pages)}
    probe = {"url": "https://www.example.com/", "result": "permanent", "hops": ["301 x", "200 y"],
             "final_url": HOME, "final_status": 200, "canonical": None, "error": None, "links": 20, "title": "404"}
    data = {
        "origin": "https://example.com", "home_url": HOME, "inner_samples": [], "crawl": crawl,
        "sitemaps": {"files": [], "total_urls": 0, "sections": {}, "http_urls": 0, "foreign_host_count": 0},
        "sitemap_sample": [], "robots": {"url": HOME + "robots.txt", "status": 404},
        "robots_rules_text": "", "variants": {"www": [probe], "random_404": [{**probe, "result": "duplicate"}]},
        "pagination": None, "search": None, "subdomains": None,
        "favicon": {"declared": [], "checks": []}, "tls": {"valid": True, "days_left": 10},
        "security_headers": {"present": {}, "issues": ["Referrer-Policy missing"]},
        "gtm_containers": {}, "w3c": None, "render": None, "psi": None, "reputation": {},
        "robots_blocked_resources": [],
    }
    items = site_audit.build_items(data)
    assert len(items) == 74
    assert list(items)[:3] == ["1.1", "1.2", "2.1"] and list(items)[-1] == "7.8"
    sig = {k: v["signal"] for k, v in items.items()}
    assert sig["1.2"] == "fail"          # GTM snippet twice
    assert sig["2.5"] == "fail"          # random URL answered 200
    assert sig["3.2"] == "fail"          # robots.txt 404
    assert sig["3.9"] == "fail"          # inner page without H1
    assert sig["3.13"] == "fail"         # inner page without canonical
    assert sig["3.27"] == "fail"         # lang="ua"
    assert sig["3.26"] == "fail"         # casino anchor
    assert sig["3.39"] == "warn"         # Product without offers / review / rating
    assert sig["3.37"] == "info"         # no category pages crawled
    assert sig["3.42"] == "info" and sig["7.4"] == "manual"
    assert sig["3.18"] == "not_checked"  # no image size check in this crawl
    assert "faq_page" in items["3.32"]["evidence"] and "search_action" in items["3.34"]["evidence"]
    assert sig["6.1"] == "not_checked" and sig["5.4"] == "not_checked"
    assert sig["7.1"] == "warn"          # certificate expires in 10 days
    assert sig["7.6"] == "fail"          # active mixed content (script)


# --- pagespeed -----------------------------------------------------------------
def test_parse_psi_extracts_scores_lab_and_field():
    data = {
        "lighthouseResult": {
            "lighthouseVersion": "12.0.0",
            "categories": {"performance": {"score": 0.42}, "seo": {"score": 0.9, "auditRefs": [{"id": "hreflang"}]}},
            "audits": {
                "largest-contentful-paint": {"numericValue": 4100.4, "displayValue": "4.1 s", "score": 0.2},
                "render-blocking-resources": {"title": "Eliminate render-blocking resources",
                                              "details": {"type": "opportunity", "overallSavingsMs": 900}},
                "hreflang": {"score": 0, "title": "Document doesn't have a valid hreflang"},
                "modern-image-formats": {"score": 0.5, "title": "Serve images in next-gen formats"},
            },
        },
        "originLoadingExperience": {"overall_category": "SLOW", "metrics": {
            "INTERACTION_TO_NEXT_PAINT": {"percentile": 320, "category": "AVERAGE"},
            "CUMULATIVE_LAYOUT_SHIFT_SCORE": {"percentile": 12, "category": "FAST"}}},
    }
    out = pagespeed.parse_psi(data)
    assert out["scores"] == {"performance": 42, "seo": 90}
    assert out["lab"]["LCP"]["value"] == 4100.4
    assert out["field"]["origin"]["INP"] == {"p75": 320, "rating": "average"}
    assert out["field"]["origin"]["CLS"]["p75"] == 0.12
    assert out["opportunities"][0]["id"] == "render-blocking-resources"
    assert out["failed_seo_audits"] == [{"id": "hreflang", "title": "Document doesn't have a valid hreflang"}]
    assert out["image_audits"][0]["id"] == "modern-image-formats"


def test_api_key_prefers_environment(monkeypatch):
    monkeypatch.setenv("PAGESPEED_API_KEY", "k1")
    assert pagespeed.api_key() == "k1"
    assert pagespeed.api_key("explicit") == "explicit"


def test_local_lighthouse_runs_only_when_psi_fails(monkeypatch):
    calls = []
    monkeypatch.setattr(pagespeed, "run_local", lambda url, strategy: calls.append("local") or
                        {"url": url, "strategy": strategy, "source": "lighthouse-cli", "error": None})
    monkeypatch.setattr(pagespeed, "run_psi", lambda url, strategy, key, timeout: calls.append("psi") or
                        {"url": url, "strategy": strategy, "source": "psi", "error": "PSI HTTP 429"})
    out = pagespeed.run(HOME, "mobile", None)
    assert calls == ["psi", "local"]
    assert out["source"] == "lighthouse-cli" and out["psi_error"] == "PSI HTTP 429"
    calls.clear()
    assert pagespeed.run(HOME, "mobile", None, local="never")["error"] == "PSI HTTP 429"
    assert calls == ["psi"]
    calls.clear()
    pagespeed.run(HOME, "mobile", None, local="always")
    assert calls == ["local"]


def test_noindex_on_pagination_is_expected():
    # garden.example: noindex on /blog/page/2/ and catalogue pagination was
    # reported as a 3.14 problem; noindex on listing pages 2+ is normal.
    assert site_audit.service_page_kind("https://e.com/blog/page/2/") == "pagination"
    assert site_audit.service_page_kind("https://e.com/catalog/?orderby=price") == "sort"
    assert site_audit.service_page_kind("https://e.com/?s=panel") == "search"
    assert site_audit.service_page_kind("https://e.com/korzina/") == "service"
    assert site_audit.service_page_kind("https://e.com/soniachni-paneli/") is None


def test_subdomain_closed_by_reasons():
    # garden.example: crt.sh answered 502 and the subdomain from the sitemap
    # was left as "check manually"; the probe itself states open or closed.
    assert sp.closed_by({"host": "a.e.com", "dns": True, "status": 200}) == []
    assert sp.closed_by({"host": "a.e.com", "dns": True, "status": 403}) == ["HTTP 403"]
    assert sp.closed_by({"host": "a.e.com", "dns": True, "status": 200, "noindex": True,
                         "robots_blocks_all": True}) == ["robots.txt Disallow: /", "noindex on the homepage"]
    assert sp.closed_by({"host": "a.e.com", "dns": False}) == ["no public DNS"]


def test_relative_links_resolve_against_base_href():
    # autoparts.example: <base href="https://autoparts.example/"> with
    # href="news/" on /diagnostika/ produced /diagnostika/news/ and
    # /brands/my-account/ as internal links and funnel URLs.
    html = ('<html><head><base href="https://e.com/"><link rel="canonical" href="diagnostika/"></head>'
            '<body><h1>D</h1><a href="news/">News</a><img data-src="image/a.jpg" src="data:image/gif;base64,R0">'
            '</body></html>')
    facts = sc.extract_facts(html, "https://e.com/diagnostika/", "https://e.com/diagnostika/")
    hrefs = {lk["href"] for lk in facts["internal_links"]}
    assert "https://e.com/news/" in hrefs and "https://e.com/diagnostika/news/" not in hrefs
    assert facts["canonical"] == "https://e.com/diagnostika/"
    assert facts["images"]["srcs"] == ["https://e.com/image/a.jpg"]   # lazy file, not the placeholder


def test_page_dash_n_is_pagination_for_noindex_rules():
    # autoparts.example/jet/page-2
    assert site_audit.service_page_kind("https://e.com/jet/page-2") == "pagination"


def test_image_size_item_thresholds():
    # autoparts.example: 3.18 (image weight) had no check at all and was left "not checked".
    rows = [{"url": "https://e.com/a.jpg", "status": 200, "bytes": 600 * 1024, "content_type": "image/jpeg",
             "page": "https://e.com/", "page_type": "home"},
            {"url": "https://e.com/b.webp", "status": 200, "bytes": 250 * 1024, "content_type": "image/webp",
             "page": "https://e.com/c/", "page_type": "category"},
            {"url": "https://e.com/c.webp", "status": 200, "bytes": 30 * 1024, "content_type": "image/webp",
             "page": "https://e.com/c/", "page_type": "category"},
            {"url": "https://e.com/d.png", "status": None, "bytes": None, "error": "Timeout", "page_type": "home"}]
    it = site_audit.image_size_item({"images_found": 10, "checked": 4, "results": rows})
    ev = it["evidence"]
    assert it["signal"] == "fail"
    assert (ev["over_200kb"], ev["over_500kb"], ev["measured"], ev["without_size"]) == (2, 1, 3, 1)
    assert ev["largest"][0]["kb"] == 600.0
    assert site_audit.image_size_item(None)["signal"] == "not_checked"
    fmt = site_audit.image_format_item([], {"results": rows})
    assert fmt["evidence"]["legacy_format"] == 1 and fmt["evidence"]["basis"].startswith("Content-Type")


def test_type_topup_fetches_product_shaped_urls(monkeypatch):
    # autoparts.example: 147 crawled pages held 1 article and 25 products of
    # 41 814 sitemap URLs; per-type checks judged a template from one page.
    def fake_fetch(job):
        url, _ = job
        kind = "product" if "/tools/" in url else "article" if "/zhurnal/" in url else "info"
        return {"url": url, "final_url": url, "status": 200, "redirects": [], "parsed": True, "page_type": kind}
    monkeypatch.setattr(sc, "fetch_facts", fake_fetch)
    pages = {"https://e.com/": {**fake_fetch(("https://e.com/", 1)), "page_type": "home"},
             "https://e.com/tools/hand/p1": fake_fetch(("https://e.com/tools/hand/p1", 1))}
    pool = [f"https://e.com/tools/hand/p{i}" for i in range(2, 30)] + ["https://e.com/zhurnal/post-1"]
    out = sc._top_up(pages, {"https://e.com/": 0}, pool, "e.com", None, 5, 20, 1, None, False)
    counts = out["pages_by_type"]
    # The article is found by exploring an unseen URL shape, not by its folder name.
    assert counts["product"] >= 5 and counts["article"] == 1
    assert out["fetched"] <= 20


def test_page2_without_canonical_fails_pagination():
    # autoparts.example/jet/page-2: unique title and description, no canonical
    # at all; 3.15 passed because only a canonical pointing elsewhere counted.
    page = {"url": "https://e.com/jet", "title": "JET", "meta_description": "d", "canonical": "https://e.com/jet",
            "copy_hash": "a", "copy_words": 300}
    p2 = {"url": "https://e.com/jet/page-2", "title": "JET page 2", "meta_description": "d page 2",
          "canonical": None, "canonical_is_self": None, "copy_hash": "b", "copy_words": 0}
    it = site_audit.pagination_item({"base": page, "page2": p2, "page1_variant": {"result": "not_found"}})
    assert it["signal"] == "fail" and it["evidence"]["page2_canonical_missing"]
    assert site_audit.pagination_item(None)["signal"] == "info"


def test_tracking_pixel_is_not_a_site_image():
    # autoparts.example: the Facebook pixel <noscript><img> counted as a legacy GIF in 3.19.
    html = ('<html><body><h1>x</h1><img src="https://www.facebook.com/tr?id=1&ev=PageView" width="1" height="1">'
            '<img src="https://mc.yandex.ru/watch/123"><img src="/a.png" alt="a"></body></html>')
    facts = sc.extract_facts(html, "https://e.com/", "https://e.com/")
    assert facts["images"]["srcs"] == ["https://e.com/a.png"]

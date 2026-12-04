"""Offline tests for page-type and editorial-copy extraction in page_corpus.

Fixtures are synthetic and site-neutral: they reproduce markup patterns that
recur across CMS templates (Webflow, WordPress, Tilda, custom builds), not one
site's HTML.
"""

from __future__ import annotations

import os
import sys

import pytest

_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

pytest.importorskip("bs4")

import page_corpus  # noqa: E402

DESCRIPTION = " ".join(
    f"Sentence {i} describes what the treatment involves and who it is for."
    for i in range(6)
)
REVIEW = " ".join(
    f"Review sentence {i} says the visit went well and the staff were kind."
    for i in range(10)
)


def _record(url: str, html: str) -> dict:
    rec = page_corpus.empty_record(url)
    rec["final_url"] = url
    return page_corpus.fill_record(rec, html)


def _page(body: str, head: str = "") -> str:
    return f"<!doctype html><html><head><title>t</title>{head}</head><body>{body}</body></html>"


@pytest.mark.parametrize("path", [
    "/services/root-canal-treatment",
    "/services-ua/likuvannja-kariyesu",
    "/ru/uslugi/lechenie-kariesa",
    "/poslugy/implantatsiia",
])
def test_service_url_is_service_page_type(path):
    # Service pages were typed "info" (400 words) instead of "service" (800),
    # so a 250-word service page passed as nearly adequate.
    rec = _record(f"https://example.com{path}", _page(f"<h1>Service</h1><p>{DESCRIPTION}</p>"))
    assert rec["page_type"] == "service"


def test_service_schema_is_service_page_type():
    head = '<script type="application/ld+json">{"@type": "MedicalProcedure", "name": "x"}</script>'
    rec = _record("https://example.com/root-canal", _page(f"<h1>x</h1><p>{DESCRIPTION}</p>", head))
    assert rec["page_type"] == "service"


def test_services_hub_with_card_grid_stays_listing():
    cards = "".join(
        f'<div class="product-card"><a href="/services/s{i}">Service {i}</a></div>'
        for i in range(8)
    )
    rec = _record("https://example.com/services/all", _page(f"<h1>All</h1>{cards}"))
    assert rec["page_type"] != "service"


def test_about_page_is_not_service():
    rec = _record("https://example.com/about-us", _page(f"<h1>About</h1><p>{DESCRIPTION}</p>"))
    assert rec["page_type"] == "info"


def test_testimonial_slider_is_not_editorial_copy():
    # A review slider outweighed the short description and became main_copy,
    # hiding that the page itself says almost nothing.
    html = _page(
        f'<h1>Treatment</h1><div class="service-text"><p>{DESCRIPTION}</p></div>'
        f'<div class="testimonials-wrapper"><div class="slide"><p>{REVIEW}</p></div></div>'
    )
    rec = _record("https://example.com/services/treatment", html)
    assert "Review sentence" not in rec["main_copy"]
    assert "treatment involves" in rec["main_copy"]
    assert rec["review_words"] > 100


def test_elementor_post_body_is_editorial_copy():
    # agency.example blog posts (Elementor) reported 0 words: every block sits in
    # "elementor-widget-container", which the chrome pattern read as "widget".
    html = _page(
        '<div class="elementor-element elementor-widget elementor-widget-nav-menu">'
        '<div class="elementor-widget-container"><a href="/a">Menu link</a></div></div>'
        '<div class="elementor-element elementor-widget elementor-widget-theme-post-content">'
        f'<div class="elementor-widget-container"><h1>Post</h1><p>{DESCRIPTION}</p>'
        f'<p>{DESCRIPTION}</p></div></div>'
    )
    rec = _record("https://example.com/blog/post/", html)
    assert "treatment involves" in rec["main_copy"]
    assert "Menu link" not in rec["main_copy"]


def test_publication_dates_come_from_article_meta_then_json_ld():
    # agency.example refresh briefs need the publication date per post; it was
    # fetched separately because PageRecords did not keep it.
    head = ('<meta property="article:published_time" content="2022-10-16T10:11:58+00:00">'
            '<script type="application/ld+json">{"@graph": ['
            '{"@type": "BlogPosting", "datePublished": "2022-10-16", "dateModified": "2024-06-10T11:21:22+00:00"},'
            '{"@type": "ItemList", "itemListElement": [{"@type": "BlogPosting", "datePublished": "2026-01-01"}]}'
            ']}</script>')
    rec = _record("https://example.com/blog/post/", _page(f"<h1>Post</h1><p>{DESCRIPTION}</p>", head))
    assert rec["published"] == "2022-10-16"
    assert rec["modified"] == "2024-06-10"


def test_page_without_dates_has_none():
    rec = _record("https://example.com/about", _page(f"<h1>About</h1><p>{DESCRIPTION}</p>"))
    assert rec["published"] is None and rec["modified"] is None


def test_body_class_naming_footer_does_not_drop_the_page():
    # agency.example (Superio theme) puts "body-footer-mobile" on <body>; the
    # chrome pattern matched it and decomposed the whole page to 0 words.
    html = (
        '<!doctype html><html><head><title>t</title></head>'
        f'<body class="single-post body-footer-mobile has-header"><h1>Post</h1>'
        f'<div class="entry-content"><p>{DESCRIPTION}</p></div></body></html>'
    )
    rec = _record("https://example.com/blog/post/", html)
    assert rec["copy_words"] > 50


def test_review_microdata_and_heading_section_are_stripped():
    html = _page(
        f'<h1>Treatment</h1><div class="content"><p>{DESCRIPTION}</p></div>'
        f'<div itemscope itemtype="https://schema.org/Review"><p>{REVIEW}</p></div>'
        f'<h2>Відгуки</h2><p>{REVIEW}</p><h2>Next section</h2><p>{DESCRIPTION}</p>'
    )
    rec = _record("https://example.com/services/treatment", html)
    assert "Review sentence" not in rec["main_copy"]
    assert rec["review_words"] > 200


def test_preview_class_is_not_a_review_block():
    html = _page(f'<h1>x</h1><div class="preview-text"><p>{DESCRIPTION}</p></div>')
    rec = _record("https://example.com/page", html)
    assert "treatment involves" in rec["main_copy"]
    assert rec["review_words"] == 0


def test_section_index_is_a_listing_whatever_the_folder_is_called():
    # autoparts.example: /news/ (27 post links, no recognised cards) was typed
    # "article" by a folder-name rule, and /diagnostika/ (24 subcategory
    # links) "info". Folder names differ per site, so the test uses neutral ones.
    posts = "".join(f'<p><a href="https://e.com/zhurnal/post-{i}">Post {i}</a></p>' for i in range(10))
    assert _record("https://e.com/zhurnal/", _page("<h1>Журнал</h1>" + posts))["page_type"] == "category"
    menu = "<nav>" + posts + "</nav>"
    assert _record("https://e.com/zhurnal/", _page("<h1>Журнал</h1>" + menu))["page_type"] == "info"
    base = '<base href="https://e.com/">'
    rel = "".join(f'<a href="journal/p{i}">p</a>' for i in range(10))
    assert _record("https://e.com/journal/", _page("<h1>J</h1>" + rel, base))["page_type"] == "category"


def test_article_is_what_the_page_declares_not_its_folder():
    ld = ('<script type="application/ld+json">{"@context":"https://schema.org",'
          '"@type":"Article","headline":"Как выбрать станок"}</script>')
    assert _record("https://e.com/kak-vybrat-stanok", _page("<h1>Как выбрать станок</h1>", ld))["page_type"] == "article"
    md = '<div itemscope itemtype="https://schema.org/BlogPosting"><h1>Z</h1></div>'
    assert _record("https://e.com/z", _page(md))["page_type"] == "article"
    # A post URL under a "news" folder with no article markup is not assumed to be one.
    assert _record("https://e.com/news/some-post", _page("<h1>Post</h1><p>text</p>"))["page_type"] == "info"


def test_article_nested_in_a_listing_does_not_make_an_article_page():
    listing_ld = ('<script type="application/ld+json">{"@type":"ItemList","itemListElement":['
                  '{"@type":"ListItem","position":1,"item":{"@type":"Article","headline":"a"}}]}</script>')
    assert _record("https://e.com/catalog/", _page("<h1>Catalog</h1>", listing_ld))["page_type"] != "article"
    nested_md = ('<div itemscope itemtype="https://schema.org/ItemList"><div itemprop="itemListElement" itemscope '
                 'itemtype="https://schema.org/Article">a</div></div>')
    assert _record("https://e.com/catalog/", _page("<h1>Catalog</h1>" + nested_md))["page_type"] != "article"


def test_opencart_page_dash_n_pagination_is_counted():
    # autoparts.example/jet links /jet/page-2; the pattern knew only /page/2/
    # and ?page=2, so 3.15 reported "no paginated listing found".
    rec = _record("https://e.com/jet", _page('<h1>JET</h1><a href="https://e.com/jet/page-2">2</a>'
                                             '<a href="https://e.com/jet/page-3">3</a>'))
    assert rec["pagination_pages"] == 3
    assert page_corpus._PAGINATION_PAT.search("https://e.com/page-builder") is None


def test_og_type_article_alone_does_not_make_an_article():
    # autoparts.example: OpenCart sets og:type=article on /o-magazine, /privacy
    # and /dostavka-i-oplata; they were typed "article" and failed 3.40.
    og = '<meta property="og:type" content="article">'
    assert _record("https://e.com/o-magazine", _page("<h1>О магазине</h1>", og))["page_type"] == "info"
    pub = og + '<meta property="article:published_time" content="2026-08-20T10:00:00+03:00">'
    assert _record("https://e.com/o-magazine", _page("<h1>Post</h1>", pub))["page_type"] == "article"

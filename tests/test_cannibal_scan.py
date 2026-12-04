"""Regression tests for scripts/cannibal_scan.py and page_corpus item parsing.

Each case reproduces a false finding (or a missed one) from an 832-page
WooCommerce solar shop: power variants reported as title twins because
numbers were dropped, clusters built from titles alone, related-product
carousels counted as a product page's inventory, and WooCommerce listing
cards not recognized at all.
"""

from __future__ import annotations

import os
import sys

import pytest

_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

bs4 = pytest.importorskip("bs4")

import cannibal_scan  # noqa: E402
import page_corpus  # noqa: E402

BASE = "https://shop.example"


def _page(path: str, title: str, h1: str, copy: str = "", items=None, **extra) -> dict:
    rec = {
        "url": BASE + path, "final_url": BASE + path, "error": None,
        "title": title, "h1": [h1], "main_copy": copy,
        "copy_words": len(copy.split()), "items": items or [],
        "item_count": len(items or []), "page_type": "category",
        "canonical": BASE + path, "canonical_is_self": True,
        "meta_robots": "index,follow", "redirected": False,
    }
    rec.update(extra)
    return rec


def _items(*slugs):
    return [{"name": s.replace("-", " "), "url": f"{BASE}/p/{s}/"} for s in slugs]


def test_power_variants_are_not_title_twins():
    a = _page("/inv-10/", "Інвертор 10 кВт - купити", "Інвертор 10 кВт")
    b = _page("/inv-40/", "Інвертор 40 кВт - купити", "Інвертор 40 кВт")
    pair = cannibal_scan.compare_pair(a, b)
    assert pair["signals"]["variant_numbers_differ"] is True
    assert pair["score"] == 0


def test_long_variant_titles_differing_only_by_number_do_not_cluster():
    t = "Гібридна сонячна електростанція {} кВт, з АКБ {} кВт/год для заміщення власного споживання"
    a = _page("/a/", t.format(100, 120), t.format(100, 120))
    b = _page("/b/", t.format(100, 60), t.format(100, 60))
    result = cannibal_scan.scan([a, b])
    assert result["clusters"] == []


def test_title_similarity_alone_never_creates_a_cluster():
    copy_a = " ".join(f"alpha{i}" for i in range(80))
    copy_b = " ".join(f"beta{i}" for i in range(80))
    a = _page("/a/", "Сонячні панелі на дах", "Сонячні панелі на дах", copy_a)
    b = _page("/b/", "Сонячні панелі на дах", "Сонячні панелі на дах", copy_b)
    assert cannibal_scan.compare_pair(a, b)["score"] == 0


def test_exact_twin_without_content_is_flagged_as_unconfirmed():
    a = _page("/a/", "Контакти", "Контакти")
    b = _page("/b/", "Контакти", "Контакти")
    pair = cannibal_scan.compare_pair(a, b)
    assert pair["score"] == 0.7
    assert any("no copy or inventory" in r for r in pair["reasons"])


def test_identical_inventory_still_clusters_across_different_titles():
    inv = _items(*[f"sku-{i}" for i in range(12)])
    a = _page("/na-dah/", "Панелі на дах", "Панелі на дах", items=inv)
    b = _page("/brand-x/", "Панелі Brand X", "Панелі Brand X", items=inv)
    result = cannibal_scan.scan([a, b])
    assert len(result["clusters"]) == 1
    assert "identical_inventory" in result["clusters"][0]["duplicate_types"]


def test_pagination_marks_inventory_as_first_page_only():
    inv = _items(*[f"sku-{i}" for i in range(12)])
    a = _page("/a/", "A", "A", items=inv, pagination_pages=5)
    b = _page("/b/", "B", "B", items=inv, pagination_pages=5)
    pair = cannibal_scan.compare_pair(a, b)
    assert pair["signals"]["inventory_coverage"] == "first_page_only"
    assert any("first listing page" in r for r in pair["reasons"])


_WOO_CARD = """
<div class="product type-product post-{n} instock">
  <div class="e-produce">
    <a class="e-produce__niuri" href="{base}/p/sku-{n}/">
      <img alt="Інвертор Model {n}" src="x.jpg"><span>Ціна: 1000{n} грн</span>
    </a>
  </div>
</div>"""


def _soup(html: str):
    return bs4.BeautifulSoup(html, "html.parser")


def test_woocommerce_listing_cards_are_extracted_with_image_alt_names():
    cards = "".join(_WOO_CARD.format(n=n, base=BASE) for n in range(6))
    soup = _soup(f"<html><body class='archive tax-product_cat'><div>{cards}</div></body></html>")
    items = page_corpus._extract_items(soup, "shop.example")
    assert len(items) == 6
    assert items[0]["name"] == "Інвертор Model 0"


def test_related_carousel_is_not_listing_inventory():
    cards = "".join(_WOO_CARD.format(n=n, base=BASE) for n in range(6))
    soup = _soup("<html><body class='archive'><div class='swiper-container'>"
                 f"<div class='swiper-wrapper'>{cards}</div></div></body></html>")
    assert page_corpus._extract_items(soup, "shop.example") == []


def test_single_product_template_is_a_product_page():
    soup = _soup("<html><body class='single single-product woocommerce'></body></html>")
    assert page_corpus._structural_page_type(soup) == "product"
    soup = _soup('<html><body><script type="application/ld+json">'
                 '{"@type":"Product","name":"x"}</script></body></html>')
    assert page_corpus._structural_page_type(soup) == "product"


def test_pagination_pages_reads_highest_linked_page():
    soup = _soup(f'<a href="{BASE}/cat/page/2/">2</a><a href="{BASE}/cat/page/5/">5</a>')
    assert page_corpus._pagination_pages(soup) == 5

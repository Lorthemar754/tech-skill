"""Offline tests for screenshots: spec validation, clip math, downscale, credentials."""

from __future__ import annotations

import os
import struct
import sys

import pytest

_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import screenshots as ss  # noqa: E402

TOKEN = "GFtesttoken1234567890"


def test_spec_defaults_and_highlight_follows_selector():
    # Desktop is the default: the team asked for mobile only when the defect
    # is mobile-specific (shop-one.example preloader was shot on mobile needlessly).
    shots = ss.normalize_spec([
        {"id": "pop", "url": "https://shop-one.example/uk", "selector": "div.modal"},
        {"url": "https://shop-one.example/uk/lg", "viewport": "mobile"},
    ])
    assert shots[0]["viewport"] == "desktop" and shots[0]["highlight"] is True
    assert shots[0]["wait_ms"] == 1500 and shots[0]["full_viewport"] is False
    assert shots[1]["selector"] is None and shots[1]["highlight"] is False
    assert shots[1]["id"] == "shot-2"


def test_spec_ids_are_file_safe_and_unique():
    shots = ss.normalize_spec([{"id": "../etc/x y", "url": "https://a.ua/"},
                               {"id": "../etc/x y", "url": "https://a.ua/b"}])
    assert "/" not in shots[0]["id"] and " " not in shots[0]["id"]
    assert shots[0]["id"] != shots[1]["id"]


@pytest.mark.parametrize("bad", [
    {"url": "ftp://a.ua/"},
    {"url": ""},
    {"url": "https://a.ua/", "viewport": "tablet"},
    {"url": "https://a.ua/", "wait_ms": -1},
    "https://a.ua/",
])
def test_spec_rejects_bad_shots(bad):
    with pytest.raises(ss.SpecError):
        ss.normalize_spec([bad])


def test_spec_must_be_a_list():
    with pytest.raises(ss.SpecError):
        ss.normalize_spec({"url": "https://a.ua/"})


def test_clip_pads_and_stays_inside_the_viewport_width():
    clip, truncated = ss.compute_clip({"x": 10, "y": 500, "width": 380, "height": 100},
                                      {"width": 390, "height": 844})
    assert clip == {"x": 0.0, "y": 476.0, "width": 390.0, "height": 148.0}
    assert truncated is False


def test_clip_caps_a_tall_element_and_marks_it_truncated():
    # A whole SEO-text block (shop-one.example home, ~3000 px tall) must not become a full-page shot.
    clip, truncated = ss.compute_clip({"x": 16, "y": 2000, "width": 358, "height": 3000},
                                      {"width": 390, "height": 844})
    assert clip["height"] == ss.MAX_CLIP_HEIGHT and truncated is True


def test_clip_at_page_top_does_not_go_negative():
    clip, _ = ss.compute_clip({"x": 0, "y": 5, "width": 100, "height": 20}, {"width": 1366, "height": 900})
    assert clip["x"] == 0.0 and clip["y"] == 0.0 and clip["height"] == 49.0


@pytest.mark.parametrize("w,h,expected", [
    (780, 1688, (780, 1688)),     # mobile viewport at scale 2 already fits
    (1366, 900, (800, 527)),      # desktop viewport is downscaled
    (800, 10, (800, 10)),
    (4000, 1, (800, 1)),          # never 0 px tall
])
def test_target_size(w, h, expected):
    assert ss.target_size(w, h) == expected


def test_png_size_reads_header():
    png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 1366, 900) + b"\x08\x02\x00\x00\x00"
    assert ss.png_size(png) == (1366, 900)
    with pytest.raises(ValueError):
        ss.png_size(b"GIF89a....................")


def _clear_env(monkeypatch):
    for k in ss.UPLOAD_KEYS:
        monkeypatch.delenv(k, raising=False)


def test_credentials_from_plugin_env(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    (plugin / ".env").write_text(f"SCREENSHOT_UPLOAD_URL=https://img.example.com/api/upload\n"
                                 f"SCREENSHOT_UPLOAD_TOKEN={TOKEN}\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    cfg = ss.load_upload_config(cwd=str(work), plugin_root=str(plugin))
    assert cfg["SCREENSHOT_UPLOAD_URL"] == "https://img.example.com/api/upload"


def test_missing_credentials_name_keys_but_never_values(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    (plugin / ".env").write_text(f"SCREENSHOT_UPLOAD_TOKEN={TOKEN}\n", encoding="utf-8")
    with pytest.raises(ss.CredentialsMissing) as exc:
        ss.load_upload_config(cwd=str(tmp_path), plugin_root=str(plugin))
    assert "SCREENSHOT_UPLOAD_URL" in str(exc.value) and TOKEN not in str(exc.value)


def test_upload_url_must_be_https(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("SCREENSHOT_UPLOAD_URL", "http://img.example.com/api/upload")
    monkeypatch.setenv("SCREENSHOT_UPLOAD_TOKEN", TOKEN)
    with pytest.raises(ss.CredentialsMissing) as exc:
        ss.load_upload_config(cwd=str(tmp_path), plugin_root=str(tmp_path))
    assert TOKEN not in str(exc.value)


def test_upload_errors_scrub_the_token(tmp_path, monkeypatch):
    pytest.importorskip("requests")
    import requests

    def boom(*a, **k):
        raise requests.ConnectionError(f"failed with header Bearer {TOKEN}")

    monkeypatch.setattr(requests, "post", boom)
    f = tmp_path / "x.webp"
    f.write_bytes(b"RIFF")
    out = ss.upload(str(f), {"SCREENSHOT_UPLOAD_URL": "https://img.example.com/api/upload",
                             "SCREENSHOT_UPLOAD_TOKEN": TOKEN})
    assert "error" in out and TOKEN not in out["error"]


@pytest.mark.parametrize("raw,expected", [
    # img.example.com without PUBLIC_URL answers "img.example.com/fx641pkj.webp"
    ("img.example.com/fx641pkj.webp", "https://img.example.com/fx641pkj.webp"),
    ("/fx641pkj.webp", "https://img.example.com/fx641pkj.webp"),
    ("https://img.example.com/a.webp", "https://img.example.com/a.webp"),
])
def test_uploaded_url_is_made_absolute(raw, expected):
    assert ss.absolute_image_url(raw, "https://img.example.com/api/upload") == expected


def test_encode_keeps_png_lossless():
    # shop-one.example/uk/bbk: a copy block downscaled to an 800 px WebP was illegible.
    import struct
    import zlib
    raw = b"".join(b"\x00" + b"\xff" * 3 * 1366 for _ in range(2))
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1366, 2, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    data, w, h = ss._encode(None, png)
    assert data == png and (w, h) == (1366, 2)

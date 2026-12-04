"""The brand logo can be a hosted URL or an uploaded image stored inline as a data URL."""
from __future__ import annotations

import base64

import pytest

from app.core import settings_store
from app.core.config import settings
from app.providers.notifications.client import NotificationProvider

SVG = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>'


def _field():
    return next(f for f in settings_store.EDITABLE_FIELDS if f["key"] == "BRAND_LOGO_URL")


def _data_url(raw: bytes, mime: str = "image/svg+xml") -> str:
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}"


def _save(value):
    return settings_store._coerce(_field(), value)


def test_the_logo_setting_offers_an_upload():
    assert _field()["type"] == "image"


def test_a_hosted_url_or_blank_is_kept_as_typed():
    assert _save("  https://cdn.example.com/logo.svg ") == "https://cdn.example.com/logo.svg"
    assert _save("") == ""
    assert _save(None) == ""


def test_an_uploaded_svg_is_stored_as_its_data_url():
    url = _data_url(SVG)
    assert _save(url) == url


def test_an_uploaded_png_is_accepted():
    url = _data_url(b"\x89PNG\r\n\x1a\nfake", "image/png")
    assert _save(url) == url


@pytest.mark.parametrize("value, message", [
    ("data:text/html;base64,PGgxPmhpPC9oMT4=", "must be an SVG, PNG, JPEG or WebP"),
    ("data:image/svg+xml,<svg></svg>", "must be an SVG, PNG, JPEG or WebP"),
    (_data_url(b"<html>not an svg</html>"), "is not an SVG file"),
    (_data_url(b"<svg>" + b" " * settings_store.IMAGE_MAX_BYTES), "256 KB or smaller"),
])
def test_a_bad_upload_is_refused(value, message):
    with pytest.raises(ValueError, match=message):
        _save(value)


def test_emails_skip_an_uploaded_logo_but_keep_a_hosted_one(monkeypatch):
    provider = NotificationProvider.__new__(NotificationProvider)
    monkeypatch.setattr(settings, "BRAND_LOGO_URL", _data_url(SVG))
    assert "<img" not in provider._get_html_body("hello")
    monkeypatch.setattr(settings, "BRAND_LOGO_URL", "https://cdn.example.com/logo.svg")
    assert 'src="https://cdn.example.com/logo.svg"' in provider._get_html_body("hello")

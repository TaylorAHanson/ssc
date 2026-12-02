"""Embedded apps can open framed in the app (the default) or as a plain link in a new tab."""
from __future__ import annotations

import pytest

from app.api.v1 import branding
from app.core import config, settings_store
from app.core.links import command_center_url


def _field():
    return next(f for f in settings_store.EDITABLE_FIELDS if f["key"] == "yaml:embedded_apps")


def _save(*apps):
    return settings_store._coerce(_field(), list(apps))


def test_an_app_embeds_unless_set_to_open_as_a_link():
    saved = _save(
        {"id": "dash", "url": "https://dash.example.com"},
        {"id": "wiki", "url": "https://wiki.example.com", "open_as": "Link"},
        {"id": "cc", "url": "https://cc.example.com", "open_as": "embed"},
    )
    # The default isn't written out, so saved apps from before the option stay as they were.
    assert [a.get("open_as") for a in saved] == [None, "link", None]


def test_an_unknown_open_as_is_refused():
    with pytest.raises(ValueError, match="open_as must be 'embed' or 'link'"):
        _save({"id": "wiki", "url": "https://wiki.example.com", "open_as": "popup"})


def test_branding_tells_the_page_how_each_app_opens(monkeypatch):
    monkeypatch.setitem(config._yaml_config, "embedded_apps", [
        {"id": "dash", "url": "https://dash.example.com"},
        {"id": "wiki", "url": "https://wiki.example.com", "open_as": "link"},
        {"id": "odd", "url": "https://odd.example.com", "open_as": "popup"},
    ])
    assert {a["id"]: a["open_as"] for a in branding._embedded_apps()} == {
        "dash": "embed", "wiki": "link", "odd": "embed",
    }


def test_the_command_center_button_uses_the_app_however_it_opens(monkeypatch):
    monkeypatch.setitem(config._yaml_config, "links", {"command_center_url": ""})
    monkeypatch.setitem(config._yaml_config, "embedded_apps", [
        {"id": "command_center", "url": "https://cc.example.com/", "open_as": "link"},
    ])
    assert command_center_url() == "https://cc.example.com"

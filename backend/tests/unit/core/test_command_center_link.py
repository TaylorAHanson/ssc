"""Discover's "Create widget in Command Center" button: off by default, and its address."""
from __future__ import annotations

from app.core import config, settings_store
from app.core.default_config import DEFAULT_CONFIG
from app.core.links import command_center_url


def _setup(monkeypatch, url="", embedded=None):
    monkeypatch.setitem(config._yaml_config, "links", {"command_center_url": url})
    monkeypatch.setitem(config._yaml_config, "embedded_apps", embedded or [])


def test_the_feature_ships_off_with_no_address():
    assert DEFAULT_CONFIG["features"]["command_center_widgets"] is False
    assert DEFAULT_CONFIG["links"]["command_center_url"] == ""


def test_no_address_means_no_button(monkeypatch):
    _setup(monkeypatch)
    assert command_center_url() == ""


def test_the_link_gets_a_scheme_and_loses_its_trailing_slash(monkeypatch):
    _setup(monkeypatch, url="cc.example.com/")
    assert command_center_url() == "https://cc.example.com"
    _setup(monkeypatch, url="  http://localhost:5174/  ")
    assert command_center_url() == "http://localhost:5174"


def test_a_blank_link_falls_back_to_the_embedded_command_center(monkeypatch):
    _setup(monkeypatch, embedded=[
        {"id": "other", "url": "https://other.example.com"},
        {"id": "command_center", "url": "https://cc.example.com/"},
    ])
    assert command_center_url() == "https://cc.example.com"


def test_the_dedicated_link_wins_over_the_embedded_app(monkeypatch):
    _setup(monkeypatch, url="https://direct.example.com",
           embedded=[{"id": "command_center", "url": "https://embedded.example.com"}])
    assert command_center_url() == "https://direct.example.com"


def test_the_setting_and_toggle_are_admin_editable():
    field = next(f for f in settings_store.EDITABLE_FIELDS if f["key"] == "yaml:links.command_center_url")
    assert field["requires"] == ["features.command_center_widgets"]
    cap = next(c for c in settings_store.CAPABILITIES if c["id"] == "command_center_widgets")
    assert cap["feature"] == "command_center_widgets"
    assert "command_center_widgets" in settings_store.FEATURE_DESCRIPTIONS

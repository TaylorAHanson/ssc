"""The app's own URL (for links in emails and Teams cards) is deploy-time config.

Databricks Apps injects it as DATABRICKS_APP_URL; APP_BASE_URL in the
environment overrides it (custom domain, local dev). It is not an Admin ->
Settings field any more, because a hand-typed value could only be wrong.
"""
import pytest

from app.core.config import Settings, _normalize_app_url


@pytest.fixture
def clean_env(monkeypatch):
    monkeypatch.delenv("APP_BASE_URL", raising=False)
    monkeypatch.delenv("DATABRICKS_APP_URL", raising=False)
    return monkeypatch


def _settings() -> Settings:
    return Settings(_env_file=None)


def test_databricks_apps_supplies_the_url(clean_env):
    clean_env.setenv("DATABRICKS_APP_URL", "https://my-app-123.aws.databricksapps.com/")
    assert _settings().APP_BASE_URL == "https://my-app-123.aws.databricksapps.com"


def test_app_base_url_in_the_environment_takes_precedence(clean_env):
    clean_env.setenv("DATABRICKS_APP_URL", "https://my-app-123.aws.databricksapps.com")
    clean_env.setenv("APP_BASE_URL", "https://portal.example.com/")
    assert _settings().APP_BASE_URL == "https://portal.example.com"


def test_blank_without_either_so_links_are_left_out(clean_env):
    assert _settings().APP_BASE_URL == ""


@pytest.mark.parametrize("raw, expected", [
    ("", ""),
    ("  ", ""),
    (None, ""),
    ("my-app.databricksapps.com", "https://my-app.databricksapps.com"),
    ("http://localhost:5173/", "http://localhost:5173"),
    ("https://a.example/base/", "https://a.example/base"),
])
def test_normalize_app_url(raw, expected):
    assert _normalize_app_url(raw) == expected

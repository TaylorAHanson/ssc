"""Credential resolution for registered workspaces.

Model: one secret scope per installation
(``settings.TARGET_WORKSPACE_SP_SECRET_SCOPE``), one list of named service
principals naming their secret keys in it (``settings.SERVICE_PRINCIPALS``), and
workspaces that pick one by name (``settings.WORKSPACE_SERVICE_PRINCIPALS``).
Validated without hitting Databricks by monkeypatching the secret reader to a
{(scope, key): value} map.
"""
import pytest

from app.core import workspaces as ws

DEV_SP = {"name": "sp-dev", "client_id_key": "sp_dev_client_id", "client_secret_key": "sp_dev_client_secret"}
PROD_SP = {"name": "sp-prod", "client_id_key": "sp_prod_client_id", "client_secret_key": "sp_prod_client_secret"}


@pytest.fixture(autouse=True)
def _clear_secret_cache(monkeypatch):
    ws._secret_cache.clear()
    monkeypatch.setattr(ws.settings, "SERVICE_PRINCIPALS", [dict(DEV_SP), dict(PROD_SP)])
    monkeypatch.setattr(ws.settings, "SENTINEL_MONITORED_WORKSPACES", [])
    monkeypatch.setattr(ws.settings, "DATABRICKS_CLIENT_ID", "global-cid", raising=False)
    monkeypatch.setattr(ws.settings, "DATABRICKS_CLIENT_SECRET", "global-secret", raising=False)
    monkeypatch.setattr(ws.settings, "DATABRICKS_TOKEN", None, raising=False)
    yield
    ws._secret_cache.clear()


def _fake_secrets(monkeypatch, mapping):
    """Patch _read_secret to resolve from a {(scope, key): value} mapping."""
    monkeypatch.setattr(ws, "_read_secret", lambda scope, key: mapping.get((scope, key)))


def _workspaces(monkeypatch, rows):
    monkeypatch.setattr(ws.settings, "WORKSPACE_SERVICE_PRINCIPALS", rows)


def _scope(monkeypatch, scope):
    monkeypatch.setattr(ws.settings, "TARGET_WORKSPACE_SP_SECRET_SCOPE", scope, raising=False)


SECRETS = {
    ("install_scope", "sp_dev_client_id"): "dev-cid",
    ("install_scope", "sp_dev_client_secret"): "dev-secret",
    ("install_scope", "sp_prod_client_id"): "prod-cid",
    ("install_scope", "sp_prod_client_secret"): "prod-secret",
}


def test_workspace_uses_its_assigned_service_principal(monkeypatch):
    """A workspace resolves the named SP it's assigned, from the install scope."""
    _scope(monkeypatch, "install_scope")
    _workspaces(monkeypatch, [
        {"name": "prod-a", "host": "https://a", "environment": "prod", "service_principal": "sp-prod"},
    ])
    _fake_secrets(monkeypatch, SECRETS)

    w = ws.get_target_workspaces()[0]
    assert w.client_id == "prod-cid"
    assert w.client_secret == "prod-secret"
    assert w.credential_source == "service_principal:sp-prod"


def test_workspaces_can_use_different_or_shared_sps(monkeypatch):
    """Each workspace picks its own SP; two share one by picking the same name."""
    _scope(monkeypatch, "install_scope")
    _workspaces(monkeypatch, [
        {"name": "dev-a", "host": "https://a", "environment": "dev", "service_principal": "sp-dev"},
        {"name": "dev-b", "host": "https://b", "environment": "dev", "service_principal": "sp-dev"},
        {"name": "prod-a", "host": "https://p", "environment": "prod", "service_principal": "sp-prod"},
    ])
    _fake_secrets(monkeypatch, SECRETS)

    result = {w.name: w for w in ws.get_target_workspaces()}
    assert result["dev-a"].client_id == "dev-cid"
    assert result["dev-b"].client_id == "dev-cid"
    assert result["prod-a"].client_id == "prod-cid"


def test_scope_comes_from_settings(monkeypatch):
    """The scope is the install-wide setting (databricks.yml / admin Settings)."""
    _scope(monkeypatch, "scope_from_settings")
    _workspaces(monkeypatch, [
        {"name": "dev-a", "host": "https://a", "environment": "dev", "service_principal": "sp-dev"},
    ])
    _fake_secrets(monkeypatch, {
        ("scope_from_settings", "sp_dev_client_id"): "cid",
        ("scope_from_settings", "sp_dev_client_secret"): "secret",
        ("other_scope", "sp_dev_client_id"): "wrong",
    })

    w = ws.get_target_workspaces()[0]
    assert w.client_id == "cid"
    assert w.credential_source == "service_principal:sp-dev"


def test_no_service_principal_falls_back_to_global_default(monkeypatch):
    """A workspace with no SP assigned uses the app's own SP / PAT."""
    _scope(monkeypatch, "install_scope")
    _workspaces(monkeypatch, [{"name": "x", "host": "https://x", "environment": "dev"}])
    _fake_secrets(monkeypatch, {})

    w = ws.get_target_workspaces()[0]
    assert w.client_id == "global-cid"
    assert w.credential_source == "global_default"


def test_an_unlisted_service_principal_falls_back_to_global_default(monkeypatch):
    """Picking a name that's no longer on the list uses the app's SP (logged), never a guess."""
    _scope(monkeypatch, "install_scope")
    _workspaces(monkeypatch, [
        {"name": "x", "host": "https://x", "environment": "dev", "service_principal": "gone"},
    ])
    _fake_secrets(monkeypatch, SECRETS)

    w = ws.get_target_workspaces()[0]
    assert w.client_id == "global-cid"
    assert w.credential_source == "global_default"


def test_missing_scope_falls_back_to_global_default(monkeypatch):
    """An assigned SP but no configured scope => fall back to the app's own SP."""
    _scope(monkeypatch, "")
    _workspaces(monkeypatch, [
        {"name": "dev-a", "host": "https://a", "environment": "dev", "service_principal": "sp-dev"},
    ])
    _fake_secrets(monkeypatch, {})

    w = ws.get_target_workspaces()[0]
    assert w.client_id == "global-cid"
    assert w.credential_source == "global_default"


@pytest.mark.parametrize(
    "name, explicit, expected",
    [
        ("fevm-taylor", "enterprise", "enterprise"),
        ("enterprise-prod", "domain", "domain"),
        ("enterprise-prod", "", "enterprise"),
        ("fevm-taylor", None, "domain"),
        ("fevm-taylor", " Enterprise ", "enterprise"),
        ("fevm-taylor", "bogus", "domain"),
    ],
)
def test_resolve_workspace_type(name, explicit, expected):
    assert ws.resolve_workspace_type(name, explicit) == expected


def test_workspace_type_column_and_trailing_slash_host(monkeypatch):
    """An explicit type is carried through, and host lookup ignores a trailing slash."""
    _scope(monkeypatch, "")
    _workspaces(monkeypatch, [
        {"name": "fevm-taylor", "host": "https://a.example.com/", "environment": "prod", "type": "enterprise"},
    ])
    w = ws.get_workspace_config("https://a.example.com")
    assert w.name == "fevm-taylor"
    assert w.workspace_type == "enterprise"


def test_registered_lookup_has_no_fallback(monkeypatch):
    _scope(monkeypatch, "")
    _workspaces(monkeypatch, [{"name": "a", "host": "https://a.example.com", "environment": "prod"}])
    assert ws.get_registered_workspace_config("a").host == "https://a.example.com"
    assert ws.get_registered_workspace_config("https://elsewhere.example.com") is None
    # get_workspace_config still hands back the app's credentials for an unknown https host.
    assert ws.get_workspace_config("https://elsewhere.example.com").name == "fallback"

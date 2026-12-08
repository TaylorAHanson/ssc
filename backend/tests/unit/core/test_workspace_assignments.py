"""Workspaces on the Service Principals page, OmniGuard's pick of which to monitor, and the
one-time move of the retired Target Workspaces list onto both."""
import asyncio
import logging

import pytest

from app.core import settings_store as ss
from app.core import workspaces as ws
from app.core.config import settings
from app.db.app_setting import AppSettingModel

LEGACY = [
    {"name": "dev-a", "host": "https://a.example.com", "environment": "dev",
     "client_id_key": "sp_dev_client_id", "client_secret_key": "sp_dev_client_secret"},
    {"name": "dev-b", "host": "https://b.example.com", "environment": "dev",
     "client_id_key": "sp_dev_client_id", "client_secret_key": "sp_dev_client_secret"},
    {"name": "enterprise-prod", "host": "https://p.example.com", "environment": "prod", "type": "enterprise",
     "client_id_key": "sp_prod_client_id", "client_secret_key": "sp_prod_client_secret"},
    {"name": "home", "host": "https://home.example.com", "environment": "dev"},
]

SECRETS = {
    ("scope", "sp_dev_client_id"): "dev-cid",
    ("scope", "sp_dev_client_secret"): "dev-secret",
    ("scope", "sp_prod_client_id"): "prod-cid",
    ("scope", "sp_prod_client_secret"): "prod-secret",
}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """Every setting these tests save or load is restored afterwards."""
    for key, value in {
        "SERVICE_PRINCIPALS": [],
        "WORKSPACE_SERVICE_PRINCIPALS": [],
        "SENTINEL_MONITORED_WORKSPACES": [],
        "SENTINEL_DATA_CERT_WORKSPACE": "",
        "TARGET_WORKSPACE_SP_SECRET_SCOPE": "scope",
        "DATABRICKS_HOST": "https://home.example.com",
        "DATABRICKS_CLIENT_ID": "app-cid",
        "DATABRICKS_CLIENT_SECRET": "app-secret",
        "DATABRICKS_TOKEN": "",
        "DATABRICKS_WAREHOUSE_ID": "wh",
    }.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    ws._secret_cache.clear()
    monkeypatch.setattr(ws, "_read_secret", lambda scope, key: SECRETS.get((scope, key)))
    yield
    ws._secret_cache.clear()


def _save_row(db, key, value):
    db.add(AppSettingModel(key=key, value=value, updated_by="test"))
    db.commit()


def _value(db, key):
    row = db.query(AppSettingModel).filter(AppSettingModel.key == key).first()
    return None if row is None else row.value


# --- Migration: the plan ---------------------------------------------------------

def test_each_key_pair_becomes_one_named_sp_and_every_workspace_is_monitored():
    plan = ss.plan_target_workspace_migration(LEGACY, [])
    assert [(sp["name"], sp["client_id_key"], sp["client_secret_key"]) for sp in plan["service_principals"]] == [
        ("sp_dev", "sp_dev_client_id", "sp_dev_client_secret"),
        ("sp_prod", "sp_prod_client_id", "sp_prod_client_secret"),
    ]
    assert plan["service_principals"][0]["purpose"] == "Moved from Target Workspaces; used by dev-a, dev-b"
    assert plan["workspaces"] == [
        {"name": "dev-a", "host": "https://a.example.com", "environment": "dev", "service_principal": "sp_dev"},
        {"name": "dev-b", "host": "https://b.example.com", "environment": "dev", "service_principal": "sp_dev"},
        {"name": "enterprise-prod", "host": "https://p.example.com", "environment": "prod", "type": "enterprise",
         "service_principal": "sp_prod"},
        # No keys = the app's own SP, as before.
        {"name": "home", "host": "https://home.example.com", "environment": "dev"},
    ]
    assert plan["monitored"] == ["dev-a", "dev-b", "enterprise-prod", "home"]
    # Key names are kept on the SP list only, never on a workspace.
    assert all("client_id_key" not in w for w in plan["workspaces"])


def test_a_listed_sp_with_the_same_keys_is_reused_and_new_names_dont_collide():
    existing = [
        {"name": "shared-dev", "client_id_key": "sp_dev_client_id", "client_secret_key": "sp_dev_client_secret"},
        {"name": "sp_prod", "client_id_key": "other_id", "client_secret_key": "other_secret"},
    ]
    plan = ss.plan_target_workspace_migration(LEGACY, existing)
    assert [sp["name"] for sp in plan["service_principals"]] == ["shared-dev", "sp_prod", "sp_prod-2"]
    assert [sp["name"] for sp in plan["added"]] == ["sp_prod-2"]
    by_ws = {w["name"]: w.get("service_principal") for w in plan["workspaces"]}
    assert by_ws == {"dev-a": "shared-dev", "dev-b": "shared-dev", "enterprise-prod": "sp_prod-2", "home": None}


def test_a_row_with_only_one_key_moves_without_an_sp_and_says_so(caplog):
    rows = [{"name": "half", "host": "https://h", "environment": "dev", "client_id_key": "only_id"}]
    with caplog.at_level(logging.WARNING, logger="app.core.settings_store"):
        plan = ss.plan_target_workspace_migration(rows, [])
    assert plan["workspaces"] == [{"name": "half", "host": "https://h", "environment": "dev"}]
    assert plan["added"] == []
    assert "only one of its two" in caplog.text


# --- Migration: against the settings table ---------------------------------------

def test_migration_writes_the_new_settings_once_and_keeps_the_old_row(db_session):
    _save_row(db_session, ss.LEGACY_TARGET_WORKSPACES_KEY, LEGACY)

    assert ss.migrate_target_workspaces(db_session) is True
    assert [sp["name"] for sp in _value(db_session, "SERVICE_PRINCIPALS")] == ["sp_dev", "sp_prod"]
    assert [w["name"] for w in _value(db_session, ss.WORKSPACE_ASSIGNMENTS_KEY)] == [
        "dev-a", "dev-b", "enterprise-prod", "home"]
    assert _value(db_session, ss.MONITORED_WORKSPACES_KEY) == ["dev-a", "dev-b", "enterprise-prod", "home"]
    assert _value(db_session, ss.LEGACY_TARGET_WORKSPACES_KEY) == LEGACY
    assert db_session.query(AppSettingModel).filter(
        AppSettingModel.key == ss.WORKSPACE_ASSIGNMENTS_KEY).one().updated_by == ss.MIGRATED_BY

    # Idempotent: a second boot leaves everything alone.
    assert ss.migrate_target_workspaces(db_session) is False


def test_migration_never_overwrites_newer_settings(db_session):
    _save_row(db_session, ss.LEGACY_TARGET_WORKSPACES_KEY, LEGACY)
    _save_row(db_session, ss.WORKSPACE_ASSIGNMENTS_KEY, [])
    assert ss.migrate_target_workspaces(db_session) is False
    assert _value(db_session, ss.WORKSPACE_ASSIGNMENTS_KEY) == []


def test_migration_keeps_an_admins_existing_monitored_pick(db_session):
    _save_row(db_session, ss.LEGACY_TARGET_WORKSPACES_KEY, LEGACY)
    _save_row(db_session, ss.MONITORED_WORKSPACES_KEY, ["dev-a"])
    assert ss.migrate_target_workspaces(db_session) is True
    assert _value(db_session, ss.MONITORED_WORKSPACES_KEY) == ["dev-a"]


def test_nothing_to_migrate_without_a_saved_list(db_session):
    assert ss.migrate_target_workspaces(db_session) is False
    assert _value(db_session, ss.WORKSPACE_ASSIGNMENTS_KEY) is None


def test_after_startup_every_workspace_signs_in_exactly_as_before(db_session, monkeypatch):
    """A deployed setup keeps working with no admin action: same SPs, same scans, same governance identity."""
    _save_row(db_session, ss.LEGACY_TARGET_WORKSPACES_KEY, LEGACY)
    _save_row(db_session, "SENTINEL_DATA_CERT_WORKSPACE", "enterprise-prod")

    ss.load_overrides(db_session)

    resolved = {w.name: w for w in ws.get_target_workspaces()}
    assert (resolved["dev-a"].client_id, resolved["dev-b"].client_secret) == ("dev-cid", "dev-secret")
    assert resolved["enterprise-prod"].client_id == "prod-cid"
    assert resolved["enterprise-prod"].workspace_type == "enterprise"
    assert resolved["home"].client_id == "app-cid" and resolved["home"].credential_source == "global_default"
    assert [w.name for w in ws.get_monitored_workspaces()] == ["dev-a", "dev-b", "enterprise-prod", "home"]

    made = {}

    class FakeProvider:
        def __init__(self, **kwargs):
            made.update(kwargs)

    monkeypatch.setattr("app.providers.databricks.DatabricksProvider", FakeProvider)
    ws.get_governance_uc_provider()
    assert (made["host"], made["client_id"], made["client_secret"]) == (
        "https://home.example.com", "prod-cid", "prod-secret")


# --- Saving the Service Principals and OmniGuard pages ---------------------------

SP_A = {"name": "sp-a", "client_id_key": "a_id", "client_secret_key": "a_secret"}
WS_A = {"name": "ws-a", "host": "https://a.example.com", "environment": "prod", "service_principal": "sp-a"}
WS_B = {"name": "ws-b", "host": "https://b.example.com", "environment": "dev"}


def test_an_sp_a_workspace_and_its_monitoring_can_be_added_in_one_save(db_session):
    ss.set_many(db_session, {
        ss.MONITORED_WORKSPACES_KEY: ["ws-a"],
        ss.WORKSPACE_ASSIGNMENTS_KEY: [WS_A, WS_B],
        "SERVICE_PRINCIPALS": [SP_A],
    })
    assert settings.WORKSPACE_SERVICE_PRINCIPALS[0]["service_principal"] == "sp-a"
    assert settings.SENTINEL_MONITORED_WORKSPACES == ["ws-a"]
    assert [i.name for i in ws.get_monitored_workspace_info(enrich=False)] == ["ws-a"]


def test_a_workspace_must_pick_a_listed_sp(db_session):
    with pytest.raises(ValueError, match="Service principal"):
        ss.set_many(db_session, {ss.WORKSPACE_ASSIGNMENTS_KEY: [WS_A]})


def test_only_listed_workspaces_can_be_monitored(db_session):
    ss.set_many(db_session, {"SERVICE_PRINCIPALS": [SP_A], ss.WORKSPACE_ASSIGNMENTS_KEY: [WS_A]})
    with pytest.raises(ValueError, match="nope is not one of: ws-a"):
        ss.set_many(db_session, {ss.MONITORED_WORKSPACES_KEY: ["ws-a", "nope"]})


def test_removing_a_monitored_workspace_says_to_untick_it_first(db_session):
    ss.set_many(db_session, {
        "SERVICE_PRINCIPALS": [SP_A], ss.WORKSPACE_ASSIGNMENTS_KEY: [WS_A, WS_B],
        ss.MONITORED_WORKSPACES_KEY: ["ws-b"],
    })
    with pytest.raises(ValueError, match="ws-b is monitored by OmniGuard"):
        ss.set_many(db_session, {ss.WORKSPACE_ASSIGNMENTS_KEY: [WS_A]})
    # Unticking it in the same save is fine.
    ss.set_many(db_session, {ss.WORKSPACE_ASSIGNMENTS_KEY: [WS_A], ss.MONITORED_WORKSPACES_KEY: []})


def test_removing_the_certification_workspace_is_refused(db_session):
    ss.set_many(db_session, {
        "SERVICE_PRINCIPALS": [SP_A], ss.WORKSPACE_ASSIGNMENTS_KEY: [WS_A, WS_B],
        "SENTINEL_DATA_CERT_WORKSPACE": "ws-a",
    })
    with pytest.raises(ValueError, match="data certification workspace"):
        ss.set_many(db_session, {ss.WORKSPACE_ASSIGNMENTS_KEY: [WS_B]})


def test_removing_an_sp_a_workspace_still_uses_is_refused(db_session):
    ss.set_many(db_session, {"SERVICE_PRINCIPALS": [SP_A], ss.WORKSPACE_ASSIGNMENTS_KEY: [WS_A]})
    with pytest.raises(ValueError, match=r"ws-a \(sp-a\)"):
        ss.set_many(db_session, {"SERVICE_PRINCIPALS": []})


def test_the_pages_offer_the_listed_names_and_keep_a_stale_one_visible(monkeypatch):
    monkeypatch.setattr(settings, "SERVICE_PRINCIPALS", [SP_A])
    monkeypatch.setattr(settings, "WORKSPACE_SERVICE_PRINCIPALS", [WS_A, {**WS_B, "service_principal": "gone"}])
    monkeypatch.setattr(settings, "SENTINEL_MONITORED_WORKSPACES", ["ws-b", "removed"])
    fields = {f["key"]: f for f in ss.get_state()["fields"]}

    # Listed names only; the saved value still holds "removed", which the page flags.
    assert fields[ss.MONITORED_WORKSPACES_KEY]["options"] == ["ws-a", "ws-b"]
    assert fields[ss.MONITORED_WORKSPACES_KEY]["value"] == ["ws-b", "removed"]
    assert fields["SENTINEL_DATA_CERT_WORKSPACE"]["options"] == ["", "ws-a", "ws-b"]
    sp_column = next(c for c in fields[ss.WORKSPACE_ASSIGNMENTS_KEY]["columns"] if c["key"] == "service_principal")
    assert sp_column["options"] == ["", "sp-a", "gone"]
    # The workspace list is rendered by the client's workspace editor.
    assert fields[ss.WORKSPACE_ASSIGNMENTS_KEY]["editor"] == "workspaces"


# --- OmniGuard's selection --------------------------------------------------------

def test_monitored_selection(monkeypatch, caplog):
    monkeypatch.setattr(settings, "WORKSPACE_SERVICE_PRINCIPALS", [WS_A, WS_B])
    assert [i.name for i in ws.get_monitored_workspace_info(enrich=False)] == ["ws-a", "ws-b"]

    monkeypatch.setattr(settings, "SENTINEL_MONITORED_WORKSPACES", ["ws-b", "removed"])
    with caplog.at_level(logging.WARNING, logger="app.core.workspaces"):
        assert [i.name for i in ws.get_monitored_workspace_info(enrich=False)] == ["ws-b"]
    assert "removed" in caplog.text
    # Registered but unmonitored workspaces are still there for everything else.
    assert [i.name for i in ws.get_target_workspace_info(enrich=False)] == ["ws-a", "ws-b"]


def test_with_nothing_registered_omniguard_scans_the_home_workspace(monkeypatch):
    monkeypatch.setattr(settings, "SENTINEL_MONITORED_WORKSPACES", ["stale"])
    assert [(i.name, i.host) for i in ws.get_monitored_workspace_info(enrich=False)] == [
        ("default", "https://home.example.com")]


def test_the_sentinel_and_allowlist_pickers_list_monitored_workspaces_without_secrets(monkeypatch):
    from app.api.v1 import governance

    monkeypatch.setattr(settings, "SERVICE_PRINCIPALS", [SP_A])
    monkeypatch.setattr(settings, "WORKSPACE_SERVICE_PRINCIPALS", [WS_A, WS_B])
    monkeypatch.setattr(settings, "SENTINEL_MONITORED_WORKSPACES", ["ws-a"])
    monkeypatch.setattr(governance, "_require_governance_admin", lambda user: None)

    out = asyncio.run(governance.list_target_workspaces(current_user=None))
    assert out["workspaces"] == [{"name": "ws-a", "environment": "prod", "host": "https://a.example.com"}]
    assert "sp-a" not in repr(out) and "a_id" not in repr(out)


def test_the_assignable_workspace_list_comes_from_the_workspace_cache(monkeypatch):
    from datetime import datetime, timezone

    from app.api.v1 import settings as settings_api
    from app.services import workspace_cache

    synced = datetime(2026, 12, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(workspace_cache, "enabled", lambda: True)
    monkeypatch.setattr(workspace_cache, "read_cached_workspaces", lambda status=None: ([
        {"workspace_id": "1", "workspace_name": "ws-a", "workspace_url": "https://a.example.com",
         "status": "RUNNING", "account_id": "acct", "region": "us-east-1"},
        {"workspace_id": "2", "workspace_name": "no-url", "workspace_url": None, "status": "RUNNING"},
        {"workspace_id": "3", "workspace_name": "ws-a", "workspace_url": "https://A.example.com/",
         "status": "CANCELLED"},
    ], synced))

    out = settings_api.assignable_workspaces(user=None)
    assert out["cache_enabled"] is True and out["synced_at"] == synced.isoformat()
    assert out["workspaces"] == [{"workspace_id": "1", "workspace_name": "ws-a",
                                  "workspace_url": "https://a.example.com", "status": "RUNNING"}]

    monkeypatch.setattr(workspace_cache, "enabled", lambda: False)
    off = settings_api.assignable_workspaces(user=None)
    assert off["cache_enabled"] is False and off["workspaces"] == []

"""Select-typed columns in collection settings (e.g. a workspace's type and service principal)."""
import pytest

from app.core import settings_store


def _workspaces_field():
    return next(f for f in settings_store.EDITABLE_FIELDS if f["key"] == settings_store.WORKSPACE_ASSIGNMENTS_KEY)


def _row(**extra):
    return {"name": "ws", "host": "https://a", "environment": "prod", **extra}


def test_select_column_accepts_listed_option():
    rows = settings_store._coerce_collection(_workspaces_field(), [_row(type="enterprise")])
    assert rows[0]["type"] == "enterprise"


def test_select_column_blank_is_dropped():
    rows = settings_store._coerce_collection(_workspaces_field(), [_row(type="")])
    assert "type" not in rows[0]


def test_select_column_rejects_unlisted_value():
    with pytest.raises(ValueError, match="Workspace type"):
        settings_store._coerce_collection(_workspaces_field(), [_row(type="enterprize")])


def test_options_from_column_checks_the_batch_on_save():
    batch = {"SERVICE_PRINCIPALS": [{"name": "sp-a", "client_id_key": "a", "client_secret_key": "b"}]}
    rows = settings_store._coerce_collection(_workspaces_field(), [_row(service_principal="sp-a")], batch)
    assert rows[0]["service_principal"] == "sp-a"
    with pytest.raises(ValueError, match="Service principal"):
        settings_store._coerce_collection(_workspaces_field(), [_row(service_principal="nope")], batch)


def test_options_from_column_keeps_a_saved_value_at_startup():
    rows = settings_store._coerce_collection(_workspaces_field(), [_row(service_principal="gone")])
    assert rows[0]["service_principal"] == "gone"


def test_hosts_get_a_scheme_and_lose_the_trailing_slash():
    rows = settings_store._coerce_collection(_workspaces_field(), [_row(host="adb-1.azuredatabricks.net/")])
    assert rows[0]["host"] == "https://adb-1.azuredatabricks.net"


def test_a_host_listed_twice_is_refused_on_save_but_kept_at_startup():
    rows = [_row(), _row(name="ws2", host="https://A/")]
    assert len(settings_store._coerce_collection(_workspaces_field(), rows)) == 2
    with pytest.raises(ValueError, match="same host"):
        settings_store._coerce_collection(_workspaces_field(), rows, {})

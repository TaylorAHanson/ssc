"""Discover's "Who can access this" tab: grants per principal, inherited ones, and which are the viewer's."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.models.rbac import AccessMatch, FindAccessResult
from app.services import discover_access as da


def _priv(name, kind=None, inherited=None):
    return SimpleNamespace(privilege=SimpleNamespace(value=name), inherited_from_type=kind,
                           inherited_from_name=inherited)


def _uc_client(assignments, owner="data-eng"):
    client = MagicMock()
    client.tables.get.return_value = SimpleNamespace(owner=owner)
    client.grants.get_effective.return_value = SimpleNamespace(privilege_assignments=assignments, next_page_token=None)
    return client


def test_unity_catalog_grants_are_complete_inherited_and_flag_the_viewers_groups():
    client = _uc_client([
        SimpleNamespace(principal="analysts", privileges=[_priv("SELECT", SimpleNamespace(value="SCHEMA"), "main.sales"),
                                                          _priv("USE_SCHEMA", SimpleNamespace(value="SCHEMA"), "main.sales")]),
        SimpleNamespace(principal="finance", privileges=[_priv("SELECT")]),
        SimpleNamespace(principal="ops", privileges=[_priv("MODIFY")]),
    ])
    out = da.load_asset_access(MagicMock(), "main.sales.orders", client, ["me@corp.com", "Analysts"])

    assert out["source"] == "unity_catalog" and out["complete"] and out["note"] is None
    assert out["owner"] == "data-eng" and not out["you_own_it"]
    first = out["grants"][0]
    assert first["principal"] == "analysts" and first["yours"] and first["can_read"]
    assert first["privileges"][0] == {"privilege": "SELECT", "inherited_from": "schema main.sales"}
    assert first["privileges"][1]["privilege"] == "USE SCHEMA"
    by_name = {g["principal"]: g for g in out["grants"]}
    assert by_name["finance"]["can_read"] and not by_name["finance"]["yours"]
    assert not by_name["ops"]["can_read"]
    client.grants.get_effective.assert_called_once_with("table", "main.sales.orders", page_token=None)


def test_a_viewer_who_cant_list_grants_gets_the_access_rules_marked_incomplete():
    client = _uc_client([], owner="me@corp.com")
    client.grants.get_effective.side_effect = PermissionError("PERMISSION_DENIED: need MANAGE")
    rules = FindAccessResult(matches=[
        AccessMatch(rule_id="r1", sheet="s", plane="uc", securable_type="schema", catalog="main",
                    schema_name="sales", principal_type="group", principal_name="analysts",
                    privileges=["SELECT", "USE SCHEMA"], via="parent"),
        AccessMatch(rule_id="r2", sheet="s", plane="uc", securable_type="table", catalog="main",
                    schema_name="sales", object_name="orders", principal_type="group",
                    principal_name="finance", privileges=["SELECT"], via="direct"),
    ])
    with patch("app.services.rbac.ledger.find_access", return_value=rules) as find:
        out = da.load_asset_access(MagicMock(), "main.sales.orders", client, ["me@corp.com", "finance"])

    assert out["source"] == "access_rules" and not out["complete"] and "access rules" in out["note"]
    assert out["you_own_it"]
    assert find.call_args.kwargs == {"catalog": "main", "schema_name": "sales", "object_name": "orders", "limit": 200}
    by_name = {g["principal"]: g for g in out["grants"]}
    assert by_name["finance"]["yours"] and by_name["finance"]["privileges"] == [{"privilege": "SELECT", "inherited_from": None}]
    assert by_name["analysts"]["privileges"][0]["inherited_from"] == "schema main.sales"


def test_service_principals_are_named_and_groups_listed_before_them():
    sp = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
    client = _uc_client([SimpleNamespace(principal=sp, privileges=[_priv("SELECT")]),
                         SimpleNamespace(principal="analysts", privileges=[_priv("SELECT")])])
    client.service_principals.list.return_value = [SimpleNamespace(display_name="etl-bot")]
    out = da.load_asset_access(MagicMock(), "main.sales.orders", client, ["me@corp.com"])

    assert [g["principal_type"] for g in out["grants"]] == ["group", "service_principal"]
    assert out["grants"][1]["display_name"] == "etl-bot"


def test_no_user_client_still_answers_from_the_access_rules():
    with patch("app.services.rbac.ledger.find_access", return_value=FindAccessResult(matches=[])):
        out = da.load_asset_access(MagicMock(), "main.sales.orders", None, ["me@corp.com"])
    assert out["source"] == "access_rules" and out["grants"] == [] and out["owner"] is None

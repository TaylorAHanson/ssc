"""Moving the Tool Registry's configuration between environments with a bundle."""
import uuid

import pytest

from app.db.tool_registry import TOOL_ORIGIN_LOCAL, TOOL_ORIGIN_MCP, McpSourceModel, ToolRegistryModel
from app.services import tool_registry_bundle as trb


def _tool(db, name, origin=TOOL_ORIGIN_LOCAL, source_id=None, **fields):
    row = ToolRegistryModel(
        id=str(uuid.uuid4()), tool_name=name, origin=origin, source_id=source_id, description="",
        enabled=fields.pop("enabled", True), enabled_for_main_agent=fields.pop("enabled_for_main_agent", True),
        enabled_for_workflow_agent=False, enabled_for_workflow_execution=False,
        allowed_roles=fields.pop("allowed_roles", []), identity_mode=fields.pop("identity_mode", "obo"),
        is_mutating=False, side_effect_class="read", **fields)
    db.add(row)
    db.commit()
    return row


def _source(db, name, url):
    row = McpSourceModel(id=str(uuid.uuid4()), name=name, server_url=url, kind="managed_functions",
                         enabled=True, default_identity_mode="obo")
    db.add(row)
    db.commit()
    return row


def _row(db, name):
    return db.query(ToolRegistryModel).filter_by(tool_name=name).one()


def test_export_is_keyed_by_name_with_no_row_ids(db_session):
    src = _source(db_session, "genie", "https://dev.example.com/mcp")
    _tool(db_session, "find_owner", allowed_roles=["Governance Admin"])
    _tool(db_session, "ask_genie", origin=TOOL_ORIGIN_MCP, source_id=src.id)

    bundle = trb.export_bundle(db_session)
    assert bundle["format"] == trb.BUNDLE_FORMAT
    assert bundle["sources"] == [{"name": "genie", "server_url": "https://dev.example.com/mcp",
                                  "kind": "managed_functions", "enabled": True, "default_identity_mode": "obo"}]
    by_name = {t["tool_name"]: t for t in bundle["tools"]}
    assert by_name["find_owner"]["allowed_roles"] == ["Governance Admin"]
    assert by_name["ask_genie"]["source"] == "genie"
    assert "id" not in by_name["find_owner"] and "source_id" not in by_name["ask_genie"]


def test_import_applies_settings_and_a_dry_run_writes_nothing(db_session):
    _tool(db_session, "find_owner")
    _tool(db_session, "run_sql")
    bundle = trb.export_bundle(db_session)
    for t in bundle["tools"]:
        if t["tool_name"] == "find_owner":
            t.update(allowed_roles=["governance_admin"], identity_mode="sp")
    bundle["tools"].append({"tool_name": "only_in_dev", "origin": "local", "enabled": True})

    preview = trb.import_bundle(db_session, bundle, dry_run=True)
    assert preview["updated"] == [{"tool": "find_owner", "changes": [
        {"field": "allowed_roles", "from": [], "to": ["Governance Admin"]},
        {"field": "identity_mode", "from": "obo", "to": "sp"}]}]
    assert preview["unchanged"] == 1
    assert preview["skipped"] == [{"tool": "only_in_dev", "reason": "this environment doesn't have this tool"}]
    assert _row(db_session, "find_owner").identity_mode == "obo"

    done = trb.import_bundle(db_session, bundle)
    assert done["updated"] == preview["updated"]
    row = _row(db_session, "find_owner")
    assert (row.identity_mode, row.allowed_roles) == ("sp", ["Governance Admin"])


def test_a_disabled_tool_arrives_with_its_surfaces_cleared(db_session):
    _tool(db_session, "find_owner")
    trb.import_bundle(db_session, {"format": trb.BUNDLE_FORMAT, "tools": [
        {"tool_name": "find_owner", "origin": "local", "enabled": False, "enabled_for_main_agent": True}]})
    row = _row(db_session, "find_owner")
    assert row.enabled is False and row.enabled_for_main_agent is False


def test_one_bad_entry_means_nothing_is_written(db_session):
    _tool(db_session, "find_owner")
    _tool(db_session, "run_sql")
    report = trb.import_bundle(db_session, {"format": trb.BUNDLE_FORMAT, "tools": [
        {"tool_name": "find_owner", "origin": "local", "identity_mode": "sp"},
        {"tool_name": "run_sql", "origin": "local", "identity_mode": "root"},
    ]})
    assert report["errors"] == [{"key": "run_sql", "error": "identity_mode must be 'sp' or 'obo'"}]
    assert _row(db_session, "find_owner").identity_mode == "obo"


def test_sources_are_matched_by_name_and_keep_their_own_url(db_session):
    here = _source(db_session, "genie", "https://prod.example.com/mcp")
    _tool(db_session, "ask_genie", origin=TOOL_ORIGIN_MCP, source_id=here.id)
    bundle = {"format": trb.BUNDLE_FORMAT, "sources": [
        {"name": "genie", "server_url": "https://dev.example.com/mcp", "kind": "managed_functions",
         "enabled": False, "default_identity_mode": "obo"},
        {"name": "vector", "server_url": "https://dev.example.com/vs", "kind": "managed_functions"},
    ], "tools": [
        {"tool_name": "ask_genie", "origin": "mcp", "source": "genie", "allowed_roles": ["User"]},
        {"tool_name": "vs_query", "origin": "mcp", "source": "vector"},
    ]}

    report = trb.import_bundle(db_session, bundle)
    assert report["sources_created"] == ["vector"]
    assert report["sources_updated"] == [{"name": "genie", "fields": ["enabled"]}]
    assert report["skipped"] == [{"tool": "vector/vs_query",
                                  "reason": "not discovered here yet: sync its source, then import again"}]
    db_session.refresh(here)
    assert here.server_url == "https://prod.example.com/mcp" and here.enabled is False
    assert _row(db_session, "ask_genie").allowed_roles == ["User"]


def test_an_unknown_format_is_refused(db_session):
    with pytest.raises(ValueError, match="Unrecognized bundle format"):
        trb.import_bundle(db_session, {"format": "selfservice.workflows/v1", "workflows": []})

"""The sync also records the dashboards that read a table or view directly."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from app.workers.tasks import sync_data_assets
from app.workers.tasks.sync_data_assets import _fetch_downstream_dashboards


def _provider(responses):
    provider = MagicMock()
    provider.client.config.host = "https://ws.example.com/"
    provider.client.lakeview.list.return_value = [SimpleNamespace(dashboard_id="d1", display_name="Ops")]
    provider.execute_sql = AsyncMock(side_effect=responses)
    return provider


def _row(fqn, dash_id):
    return {"source_table_full_name": fqn, "entity_id": dash_id, "workspace_id": None, "last_read": "2026-11-01"}


def _run(provider, mvs, tables, catalogs=None):
    return asyncio.run(_fetch_downstream_dashboards(provider, mvs, tables, catalogs))


def test_table_query_is_one_catalog_scoped_direct_read_query(monkeypatch):
    monkeypatch.setattr(sync_data_assets, "_workspaces_by_id", lambda: {})
    provider = _provider([
        {"rows": [_row("main.sales.orders", "d1"), _row("main.sales.untracked", "d1")]},
        {"rows": [_row("main.kpi.mv", "d1")]},
    ])

    out = _run(provider, ["main.kpi.mv"], ["main.sales.orders"], ["main", "o'brien"])

    table_sql, mv_sql = (c.args[0] for c in provider.execute_sql.call_args_list)
    assert "source_type IN ('TABLE', 'VIEW', 'MATERIALIZED_VIEW', 'STREAMING_TABLE')" in table_sql
    assert "AND direct_access" in table_sql
    assert "source_table_catalog IN ('main', 'o\\'brien')" in table_sql
    assert "source_type = 'METRIC_VIEW'" in mv_sql  # the metric-view query is unchanged
    assert [d["name"] for d in out["main.sales.orders"]] == ["Ops"]
    assert [d["id"] for d in out["main.kpi.mv"]] == ["d1"]
    assert "main.sales.untracked" not in out


def test_without_scan_catalogs_system_catalogs_are_excluded():
    provider = _provider([{"rows": []}])
    _run(provider, [], ["main.sales.orders"])
    assert "source_table_catalog NOT IN ('system', 'samples')" in provider.execute_sql.call_args.args[0]


def test_an_older_system_table_without_direct_access_is_retried_without_it():
    provider = _provider([RuntimeError("UNRESOLVED_COLUMN: `direct_access`"), {"rows": []}])
    out = _run(provider, [], ["main.sales.orders"])
    assert out == {"main.sales.orders": []}
    assert "direct_access" not in provider.execute_sql.call_args_list[1].args[0]


def test_table_lineage_failure_keeps_metric_view_dashboards(monkeypatch):
    monkeypatch.setattr(sync_data_assets, "_workspaces_by_id", lambda: {})
    provider = _provider([PermissionError("no SELECT"), {"rows": [_row("main.kpi.mv", "d1")]}])

    out = _run(provider, ["main.kpi.mv"], ["main.sales.orders"])

    assert [d["id"] for d in out["main.kpi.mv"]] == ["d1"]
    assert out["main.sales.orders"] == []


def test_metric_view_failure_keeps_table_dashboards(monkeypatch):
    monkeypatch.setattr(sync_data_assets, "_workspaces_by_id", lambda: {})
    provider = _provider([{"rows": [_row("main.sales.orders", "d1")]}, PermissionError("no SELECT")])

    out = _run(provider, ["main.kpi.mv"], ["main.sales.orders"])

    assert out["main.kpi.mv"] == [] and [d["id"] for d in out["main.sales.orders"]] == ["d1"]

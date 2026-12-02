"""Table insights for Discover: consumers, metric views built on a table, summary, built-on.

Live reads (definitions, DESCRIBE DETAIL, information_schema) run as the user;
only the sync's dashboard lineage is shared.
"""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.api.v1 import data_assets
from app.db.data_asset import DataAssetModel
from app.services import discover_insights as di

YAML_ORDERS = "version: 1.1\nsource: main.sales.orders\nmeasures:\n  - name: n\n    expr: COUNT(1)\n"
YAML_JOIN = (
    "version: 1.1\nsource: other.raw.events\njoins:\n  - name: o\n    source: main.sales.orders\n"
    "measures:\n  - name: n\n    expr: COUNT(1)\n"
)


@pytest.fixture(autouse=True)
def _fresh_caches():
    data_assets._definition_cache.clear()
    di._summary_cache.clear()
    yield
    data_assets._definition_cache.clear()
    di._summary_cache.clear()


def _asset(fqn, type_="TABLE", **kw):
    c, s, t = fqn.split(".")
    return DataAssetModel(id=fqn, catalog=c, schema=s, table_name=t, type=type_,
                          last_synced_at=datetime(2026, 11, 1), **kw)


# --- domain dashboard counting ---------------------------------------------------

def test_only_metric_views_count_toward_domain_dashboards():
    assert di.counts_toward_domain_dashboards(_asset("c.s.mv", "METRIC_VIEW"))
    assert not di.counts_toward_domain_dashboards(_asset("c.s.t", "TABLE"))


# --- consumers -----------------------------------------------------------------------

def test_lineage_api_entities_become_typed_consumers():
    entries = [
        {"tableInfo": {"name": "main.gold.x"}},
        {"notebookInfos": [{"workspace_id": 1, "notebook_id": 42}]},
        {"jobInfos": [{"workspace_id": 1, "job_id": 7}], "dashboardV3Infos": [{"dashboard_id": "d1"}]},
        {"mysteryInfos": [{"thing_id": "m1"}], "queryInfos": [{"nope": 1}]},
    ]
    found = di.consumers_from_lineage_entries(entries)
    assert [(c["type"], c["id"]) for c in found] == [
        ("notebook", "42"), ("job", "7"), ("dashboard", "d1"), ("mystery", "m1"),
    ]
    assert found[0]["workspace_id"] == "1"


def test_system_rows_map_entity_types_and_skip_unknown():
    rows = [["NOTEBOOK", "42", "1", "2026-11-02"], ["DBSQL_QUERY", "q1", None, None], ["GENIE", "g", None, None]]
    assert [(c["type"], c["id"]) for c in di.consumers_from_system_rows(rows)] == [("notebook", "42"), ("query", "q1")]


def test_finalize_dedupes_merges_sync_dashboards_links_home_and_drops_hidden():
    client = MagicMock()
    client.config.host = "https://ws.example.com/"
    client.get_workspace_id.return_value = 1
    found = [
        di._consumer("notebook", 42, 1, last_seen="2026-11-02"),
        di._consumer("notebook", 42, 1),
        di._consumer("job", 7, 999),  # another workspace: no guessed link
        di._consumer("dashboard", "d1", 1),
        di._consumer("dashboard", "secret", 1),
    ]
    cached = [{"id": "d1", "name": "Revenue", "url": "https://ws.example.com/dashboardsv3/d1/published"},
              {"id": "d2", "name": "Ops", "url": None, "workspace_id": "1"}]

    out = {(c["type"], c["id"]): c for c in di.finalize_consumers(found, cached, client, {"secret"})}

    assert set(out) == {("notebook", "42"), ("job", "7"), ("dashboard", "d1"), ("dashboard", "d2")}
    assert out[("notebook", "42")]["url"] == "https://ws.example.com/#notebook/42"
    assert out[("job", "7")]["url"] is None and out[("job", "7")]["name"] == "Job 7"
    assert out[("dashboard", "d1")]["name"] == "Revenue"
    assert out[("dashboard", "d2")]["url"] == "https://ws.example.com/dashboardsv3/d2/published"


# --- metric views built on a table ------------------------------------------------------

def _definition(yaml_text):
    from app.workers.tasks.sync_data_assets import derive_metric_view_enrichments

    return {"available": True, "upstream_tables": derive_metric_view_enrichments("METRIC_VIEW", yaml_text)["upstream_tables"]}


def test_modeled_in_reads_definitions_as_the_user_nearest_first(db_session):
    for a in (_asset("main.sales.orders"), _asset("main.sales.mv_orders", "METRIC_VIEW"),
              _asset("other.kpi.mv_joined", "METRIC_VIEW"), _asset("other.kpi.mv_unrelated", "METRIC_VIEW"),
              _asset("main.kpi.mv_secret", "METRIC_VIEW")):
        db_session.add(a)
    db_session.flush()
    seen = []

    async def _load(asset, token, viewer):
        seen.append((asset.id, token, viewer))
        return {
            "main.sales.mv_orders": _definition(YAML_ORDERS),
            "other.kpi.mv_joined": _definition(YAML_JOIN),
            "other.kpi.mv_unrelated": _definition("version: 1.1\nsource: x.y.z\n"),
        }.get(asset.id, {"available": False, "reason": "permission_denied"})

    with patch.object(data_assets, "load_metric_view_definition", _load):
        out = asyncio.run(di.modeled_in_metric_views(db_session, "Main.Sales.Orders", "tok", "u@x.com", limit=10))

    assert [m["id"] for m in out["metric_views"]] == ["main.sales.mv_orders", "other.kpi.mv_joined"]
    assert seen[0][0] == "main.sales.mv_orders"  # same schema first
    assert {s[1:] for s in seen} == {("tok", "u@x.com")}
    assert out["checked"] == 3 and out["unreadable"] == 1 and out["candidates"] == 4 and out["complete"]


def test_modeled_in_reports_a_cut_short_scan_and_no_obo(db_session):
    for name in ("a", "b", "c"):
        db_session.add(_asset(f"main.kpi.{name}", "METRIC_VIEW"))
    db_session.flush()

    async def _ok(asset, token, viewer):
        return _definition(YAML_ORDERS)

    with patch.object(data_assets, "load_metric_view_definition", _ok):
        out = asyncio.run(di.modeled_in_metric_views(db_session, "main.sales.orders", "tok", "v", limit=2))
    assert out["checked"] == 2 and not out["complete"] and len(out["metric_views"]) == 2

    async def _no_obo(asset, token, viewer):
        return {"available": False, "reason": "no_obo"}

    with patch.object(data_assets, "load_metric_view_definition", _no_obo):
        out = asyncio.run(di.modeled_in_metric_views(db_session, "main.sales.orders", None, "v", limit=5))
    assert out["available"] is False and out["reason"] == "no_obo" and out["metric_views"] == []

    out = asyncio.run(di.modeled_in_metric_views(db_session, "main.sales.orders", "tok", "v", limit=0))
    assert out["reason"] == "disabled"


def test_cached_modeled_in_uses_only_this_viewers_live_entries():
    import time

    mv = _asset("main.kpi.mv", "METRIC_VIEW", certified=True)
    future = time.monotonic() + 60
    data_assets._definition_cache[("me@x.com", mv.id)] = (future, YAML_ORDERS)
    data_assets._definition_cache[("other@x.com", "main.kpi.theirs")] = (future, YAML_ORDERS)
    data_assets._definition_cache[("me@x.com", "main.kpi.expired")] = (time.monotonic() - 1, YAML_ORDERS)
    assets = {mv.id: mv, "main.kpi.theirs": _asset("main.kpi.theirs", "METRIC_VIEW"),
              "main.kpi.expired": _asset("main.kpi.expired", "METRIC_VIEW")}

    out = di.cached_modeled_in("me@x.com", assets)

    assert [r["id"] for r in out["main.sales.orders"]] == ["main.kpi.mv"]
    assert out["main.sales.orders"][0]["certified"] is True


# --- table summary ---------------------------------------------------------------------

class SummaryProvider:
    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    async def execute_sql(self, query, **kwargs):
        self.calls.append((query, kwargs))
        section = ("detail" if query.startswith("DESCRIBE DETAIL") else
                   "columns" if "information_schema.columns" in query else
                   "column_tags" if "column_tags" in query else "constraints")
        if section in self.fail:
            raise RuntimeError("[EXPECT_TABLE_NOT_VIEW] DESCRIBE DETAIL is only supported for tables"
                               if section == "detail" else "User does not have USE SCHEMA")
        return {
            "detail": {"rows": [{"format": "delta", "sizeInBytes": "2048", "numFiles": 3,
                                 "lastModified": "2026-11-30T10:00:00Z", "createdAt": "2025-01-01T00:00:00Z",
                                 "partitionColumns": "[\"region\"]", "clusteringColumns": []}]},
            "columns": {"rows": [{"column_count": "12"}]},
            "column_tags": {"rows": [{"column_name": "email", "tag_name": "pii", "tag_value": ""},
                                     {"column_name": "email", "tag_name": "class", "tag_value": "c1"}]},
            "constraints": {"rows": [
                {"constraint_name": "pk", "constraint_type": "PRIMARY KEY", "column_name": "id"},
                {"constraint_name": "fk_c", "constraint_type": "FOREIGN KEY", "column_name": "customer_id",
                 "ref_catalog": "main", "ref_schema": "crm", "ref_table": "customers", "ref_column": "id"},
            ]},
        }[section]


def _summary(provider, table="main.sales.orders", token="tok", fallback=False, warehouse="wh"):
    with patch("app.core.workspaces.get_uc_provider", return_value=provider), \
            patch("app.providers.databricks_mcp.sp_fallback_allowed", return_value=fallback), \
            patch("app.core.config.settings.DATABRICKS_WAREHOUSE_ID", warehouse):
        return asyncio.run(di.table_summary(table, token, "me"))


def test_summary_reads_everything_as_the_user():
    provider = SummaryProvider()
    out = _summary(provider)

    assert all(kw["obo_token"] == "tok" and kw["require_obo"] for _, kw in provider.calls)
    assert provider.calls[0][0] == "DESCRIBE DETAIL `main`.`sales`.`orders`"
    assert out["size_bytes"] == 2048 and out["num_files"] == 3 and out["format"] == "delta"
    assert out["last_modified"] == "2026-11-30T10:00:00Z" and out["partition_columns"] == ["region"]
    assert out["column_count"] == 12
    assert out["column_tags"] == {"email": {"pii": None, "class": "c1"}}
    assert out["primary_key"] == {"name": "pk", "columns": ["id"]}
    assert out["foreign_keys"] == [{"name": "fk_c", "columns": ["customer_id"], "references": "main.crm.customers",
                                   "referenced_columns": ["id"]}]
    assert out["errors"] == {}


def test_summary_quotes_names_and_degrades_per_section():
    provider = SummaryProvider(fail={"detail", "constraints"})
    out = _summary(provider, table="main.sa'les.v")

    assert "'sa\\'les'" in provider.calls[1][0]
    assert out["errors"]["detail"]["error_kind"] == "not_supported"
    assert out["errors"]["constraints"]["error_kind"] == "permission_denied"
    assert out["column_count"] == 12 and out["size_bytes"] is None
    assert ("me", "main.sa'les.v") not in di._summary_cache  # a failed section retries next time


def test_summary_is_cached_per_viewer():
    provider = SummaryProvider(fail={"detail"})  # a view: detail never exists, still cacheable
    _summary(provider)
    _summary(provider)
    assert len(provider.calls) == 4


def test_summary_never_runs_as_the_sp_on_a_deployed_target():
    provider = SummaryProvider()
    assert _summary(provider, token=None)["reason"] == "no_obo"
    assert _summary(provider, warehouse=None)["reason"] == "no_warehouse"
    assert provider.calls == []


# --- built on ------------------------------------------------------------------------

def test_built_on_inverts_dashboard_lineage_metric_views_first():
    assets = [
        _asset("main.sales.orders", downstream_dashboards=[{"id": "d1"}, {"id": "d1"}]),
        _asset("main.kpi.mv", "METRIC_VIEW", downstream_dashboards=[{"id": "d1"}, {"name": "no id"}]),
    ]
    assert di.built_on_by_dashboard(assets) == {"d1": [
        {"id": "main.kpi.mv", "name": "mv", "type": "metric_view"},
        {"id": "main.sales.orders", "name": "orders", "type": "table"},
    ]}

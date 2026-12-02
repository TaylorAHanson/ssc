"""Discover's table routes add consumers, a summary and the metric views built on a table."""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api.v1.data_assets import (
    get_databricks_table_lineage,
    get_databricks_table_summary,
    get_domains_hierarchy,
    get_table_modeled_in,
)
from app.db.data_asset import DataAssetModel


def _req(token="user-token"):
    return SimpleNamespace(state=SimpleNamespace(token=token, user={"email": "Me@X.com"}))


def _asset(fqn, type_="TABLE", **kw):
    c, s, t = fqn.split(".")
    return DataAssetModel(id=fqn, catalog=c, schema=s, table_name=t, type=type_,
                          last_synced_at=datetime(2026, 11, 1), **kw)


def test_lineage_lists_consumers_from_the_api_and_the_sync(db_session):
    db_session.add(_asset("main.sales.orders", downstream_dashboards=[{"id": "d9", "name": "Weekly", "url": "u"}]))
    db_session.flush()
    client = MagicMock()
    client.config.host = "https://ws.example.com"
    client.get_workspace_id.return_value = 1
    client.api_client.do.return_value = {
        "upstreams": [],
        "downstreams": [{"tableInfo": {"name": "main.gold.x"}}, {"notebookInfos": [{"notebook_id": 5, "workspace_id": 1}]}],
    }
    with patch("app.core.workspaces.uc_client_for", return_value=(MagicMock(), client)):
        out = get_databricks_table_lineage("main.sales.orders", _req(), db=db_session)

    assert [d["name"] for d in out["downstreams"]] == ["main.gold.x"]
    by_type = {c["type"]: c for c in out["consumers"]}
    assert by_type["notebook"]["url"] == "https://ws.example.com/#notebook/5"
    assert by_type["dashboard"]["name"] == "Weekly"


def test_cached_lineage_fallback_still_lists_the_syncs_dashboards(db_session):
    db_session.add(_asset("main.sales.orders", downstream_dashboards=[{"id": "d9", "name": "Weekly"}]))
    db_session.flush()
    client = MagicMock()
    client.api_client.do.side_effect = RuntimeError("boom")
    with patch("app.core.workspaces.uc_client_for", return_value=(MagicMock(), client)):
        out = get_databricks_table_lineage("main.sales.orders", _req(), db=db_session)

    assert out["error"] == "boom" and [c["id"] for c in out["consumers"]] == ["d9"]


def test_summary_and_modeled_in_reject_partial_names(db_session):
    for route in (get_databricks_table_summary, get_table_modeled_in):
        with pytest.raises(HTTPException):
            asyncio.run(route("sales.orders", _req(), db=db_session))


def test_summary_passes_the_viewer_and_token(db_session):
    seen = {}

    async def _summary(table, token, viewer):
        seen.update(table=table, token=token, viewer=viewer)
        return {"ok": True}

    with patch("app.services.discover_insights.table_summary", _summary):
        assert asyncio.run(get_databricks_table_summary("main.sales.orders", _req("t1"), db=db_session)) == {"ok": True}
    assert seen == {"table": "main.sales.orders", "token": "t1", "viewer": "me@x.com"}


def test_domain_dashboard_counts_still_come_from_metric_views_only(db_session):
    db_session.add(_asset("main.sales.orders", downstream_dashboards=[{"id": "t-dash"}]))
    db_session.add(_asset("main.kpi.mv", "METRIC_VIEW", downstream_dashboards=[{"id": "mv-dash"}]))
    db_session.flush()

    (other,) = get_domains_hierarchy(db=db_session)

    assert other["dashboard_count"] == 1 and other["table_count"] == 1


def test_assistant_search_lists_metric_views_this_user_read_recently(db_session):
    import time

    from app.api.v1 import data_assets
    from app.tools.self_service.search_data_assets import search_data_assets

    db_session.add(_asset("main.sales.orders", description="orders table"))
    db_session.add(_asset("main.kpi.order_kpis", "METRIC_VIEW"))
    db_session.flush()
    data_assets._definition_cache[("me@x.com", "main.kpi.order_kpis")] = (
        time.monotonic() + 60, "version: 1.1\nsource: main.sales.orders\n")
    try:
        with patch("app.tools.self_service.search_data_assets.get_db", return_value=iter([db_session])):
            mine = search_data_assets._func(query="orders", _user_email="Me@X.com")
        with patch("app.tools.self_service.search_data_assets.get_db", return_value=iter([db_session])):
            theirs = search_data_assets._func(query="orders", _user_email="else@x.com")
    finally:
        data_assets._definition_cache.clear()

    table = next(a for a in mine["assets"] if a["id"] == "main.sales.orders")
    assert [m["id"] for m in table["modeled_in_metric_views"]] == ["main.kpi.order_kpis"]
    assert "modeled_in_metric_views" not in next(a for a in mine["assets"] if a["id"] == "main.kpi.order_kpis")
    assert next(a for a in theirs["assets"] if a["id"] == "main.sales.orders")["modeled_in_metric_views"] == []

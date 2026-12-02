"""What Discover shows about a table beyond its columns: the metric views built on
it, who reads it (dashboards, notebooks, jobs...), its storage summary and keys.

Everything that touches data or definitions runs On-Behalf-Of the signed-in
user, like the rest of Discover's live reads, so a user only learns what their
own grants allow. The data-asset sync's shared cache (``downstream_dashboards``)
is the one exception, and it holds lineage metadata only, as for metric views.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)


# --- Domain dashboard counts ---------------------------------------------------

def counts_toward_domain_dashboards(asset: Any) -> bool:
    """Whether an asset's dashboards count toward its domain's dashboard total.

    The single place to change if dashboards that read a table directly should
    count too. Today only metric views do, as before tables carried dashboards.
    """
    from app.workers.tasks.sync_data_assets import is_metric_view

    return is_metric_view(getattr(asset, "type", None))


# --- Consumers (who reads a table) ------------------------------------------

# Entity infos in the lineage-tracking API's ``downstreams`` entries, and the
# ``entity_type`` values of system.access.table_lineage, mapped to one vocabulary.
_API_INFO_TYPES = {
    "notebookInfos": ("notebook", "notebook_id"),
    "jobInfos": ("job", "job_id"),
    "dashboardV3Infos": ("dashboard", "dashboard_id"),
    "dashboardInfos": ("legacy_dashboard", "dashboard_id"),
    "queryInfos": ("query", "query_id"),
    "pipelineInfos": ("pipeline", "pipeline_id"),
}
_SYSTEM_ENTITY_TYPES = {
    "NOTEBOOK": "notebook",
    "JOB": "job",
    "PIPELINE": "pipeline",
    "DASHBOARD_V3": "dashboard",
    "DBSQL_DASHBOARD": "legacy_dashboard",
    "DBSQL_QUERY": "query",
}
_NAME_KEYS = ("name", "display_name", "dashboard_name", "job_name", "notebook_path", "query_name", "pipeline_name")
# Workspace paths for each consumer type, appended to the home workspace's host.
_URL_PATHS = {
    "dashboard": "/dashboardsv3/{id}/published",
    "legacy_dashboard": "/sql/dashboards/{id}",
    "notebook": "/#notebook/{id}",
    "job": "/jobs/{id}",
    "pipeline": "/pipelines/{id}",
    "query": "/sql/editor/{id}",
}
_TYPE_LABELS = {
    "dashboard": "Dashboard",
    "legacy_dashboard": "Legacy dashboard",
    "notebook": "Notebook",
    "job": "Job",
    "pipeline": "Pipeline",
    "query": "Query",
}
CONSUMER_LIMIT = 200


def _consumer(kind: str, entity_id: Any, workspace_id: Any = None, name: Optional[str] = None,
              last_seen: Any = None) -> Dict[str, Any]:
    return {
        "type": kind,
        "id": str(entity_id),
        "name": name or None,
        "workspace_id": str(workspace_id) if workspace_id not in (None, "") else None,
        "url": None,
        "last_seen": last_seen,
    }


def consumers_from_lineage_entries(entries: Iterable[Any]) -> List[Dict[str, Any]]:
    """Notebooks, jobs, dashboards, queries and pipelines in lineage-API ``downstreams``.

    The API's entity shape isn't in the public reference, so this reads it
    defensively: any ``*Infos`` list of dicts counts, its id taken from the
    expected key or else the first ``*_id`` field.
    """
    out: List[Dict[str, Any]] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        for key, infos in entry.items():
            if not key.endswith("Infos") or not isinstance(infos, list):
                continue
            kind, id_key = _API_INFO_TYPES.get(key, (key[:-5].lower(), None))
            for info in infos:
                if not isinstance(info, dict):
                    continue
                entity_id = info.get(id_key) if id_key else None
                if entity_id in (None, ""):
                    entity_id = next((v for k, v in info.items()
                                      if k.endswith("_id") and k != "workspace_id" and v not in (None, "")), None)
                if entity_id in (None, ""):
                    continue
                name = next((info.get(k) for k in _NAME_KEYS if info.get(k)), None)
                out.append(_consumer(kind, entity_id, info.get("workspace_id"), name))
    return out


def consumers_from_system_rows(rows: Iterable[Any]) -> List[Dict[str, Any]]:
    """Consumers from ``(entity_type, entity_id, workspace_id, last_seen)`` lineage rows."""
    out: List[Dict[str, Any]] = []
    for row in rows or []:
        entity_type, entity_id, workspace_id, last_seen = (list(row) + [None] * 4)[:4]
        kind = _SYSTEM_ENTITY_TYPES.get(str(entity_type or "").upper())
        if kind and entity_id:
            out.append(_consumer(kind, entity_id, workspace_id, last_seen=last_seen))
    return out


def consumers_from_system_table(client: Any, table_name: str, warehouse_id: Optional[str]) -> Optional[List[Dict[str, Any]]]:
    """Who read ``table_name`` in the last year, from ``system.access.table_lineage``, as the user.

    Read-only events (no target table) with an entity are consumers; writes to
    another table are already shown as downstream tables. None when the user
    can't read the system table or no warehouse is configured.
    """
    from databricks.sdk.service.sql import StatementParameterListItem, StatementState

    if not warehouse_id:
        return None
    statement = (
        "SELECT entity_type, entity_id, MAX(workspace_id) AS workspace_id, MAX(event_time) AS last_seen "
        "FROM system.access.table_lineage "
        "WHERE source_table_full_name = :fqn AND target_table_full_name IS NULL "
        "AND entity_type IS NOT NULL AND entity_id IS NOT NULL "
        "AND event_date >= date_sub(current_date(), 365) "
        "GROUP BY entity_type, entity_id ORDER BY last_seen DESC "
        f"LIMIT {CONSUMER_LIMIT}"
    )
    try:
        resp = client.statement_execution.execute_statement(
            statement=statement,
            warehouse_id=warehouse_id,
            parameters=[StatementParameterListItem(name="fqn", value=table_name)],
            wait_timeout="30s",
        )
    except Exception as e:  # noqa: BLE001 - consumers are an enrichment
        logger.info("Lineage consumers unavailable for %s: %s", table_name, e)
        return None
    if not resp.status or resp.status.state != StatementState.SUCCEEDED:
        return None
    return consumers_from_system_rows((resp.result.data_array if resp.result else None) or [])


def _home_workspace_id(client: Any) -> Optional[str]:
    try:
        return str(client.get_workspace_id())
    except Exception:  # noqa: BLE001 - links are a nicety
        return None


def finalize_consumers(consumers: List[Dict[str, Any]], cached_dashboards: Any, client: Any = None,
                       hidden_dashboard_ids: Optional[set] = None) -> List[Dict[str, Any]]:
    """Dedupe consumers, add the sync's dashboards, name and link what's in this workspace.

    A consumer links into the home workspace only when lineage says it lives
    there (or doesn't say); one elsewhere keeps the link the sync gave it, if any.
    Hidden dashboards are dropped.
    """
    hidden = hidden_dashboard_ids or set()
    by_key: Dict[tuple, Dict[str, Any]] = {}
    for c in consumers:
        key = (c["type"], c["id"])
        if key not in by_key:
            by_key[key] = dict(c)
    for d in cached_dashboards or []:
        if not isinstance(d, dict) or not d.get("id"):
            continue
        key = ("dashboard", str(d["id"]))
        entry = by_key.setdefault(key, _consumer("dashboard", d["id"], d.get("workspace_id"),
                                                 last_seen=d.get("updated_at")))
        entry["name"] = entry.get("name") or d.get("name")
        entry["url"] = entry.get("url") or d.get("url")
        entry["workspace_name"] = d.get("workspace_name")

    host = ""
    home_id = None
    if client is not None:
        host = (getattr(getattr(client, "config", None), "host", None) or "").rstrip("/")
        if any(not c.get("url") for c in by_key.values()):
            home_id = _home_workspace_id(client)
    out = []
    for (kind, entity_id), c in by_key.items():
        if kind == "dashboard" and entity_id in hidden:
            continue
        here = not c.get("workspace_id") or (home_id is not None and c["workspace_id"] == home_id)
        if not c.get("url") and host and here and kind in _URL_PATHS:
            c["url"] = host + _URL_PATHS[kind].format(id=entity_id)
        c["name"] = c.get("name") or f"{_TYPE_LABELS.get(kind, kind.replace('_', ' ').title())} {entity_id}"
        c.setdefault("workspace_name", None)
        out.append(c)
    out.sort(key=lambda c: (str(c.get("last_seen") or ""),), reverse=True)
    return out[:CONSUMER_LIMIT]


# --- Metric views built on a table ---------------------------------------------

def _source_fqns(definition: Dict[str, Any]) -> set:
    return {
        str(u.get("fqn")).lower()
        for u in (definition.get("upstream_tables") or [])
        if isinstance(u, dict) and u.get("fqn")
    }


def _metric_view_ref(asset: Any) -> Dict[str, Any]:
    return {
        "id": asset.id,
        "name": asset.table_name,
        "catalog": asset.catalog,
        "schema": asset.schema,
        "description": asset.description,
        "certified": bool(asset.certified),
    }


def _nearest_first(table_name: str, metric_views: List[Any]) -> List[Any]:
    catalog, schema, _ = (table_name.lower().split(".") + ["", "", ""])[:3]

    def _rank(a):
        same_catalog = (a.catalog or "").lower() == catalog
        same_schema = same_catalog and (a.schema or "").lower() == schema
        return (0 if same_schema else 1 if same_catalog else 2, (a.id or "").lower())

    return sorted(metric_views, key=_rank)


async def modeled_in_metric_views(db: Any, table_name: str, obo_token: Optional[str], viewer: str,
                                  limit: Optional[int] = None) -> Dict[str, Any]:
    """Metric views whose definition reads ``table_name``, as far as the user can tell.

    Reads each candidate's definition as the user (cached per user for 10
    minutes, shared with the metric view cards), nearest first, up to the
    admin's ``DISCOVER_MODELED_IN_SCAN_LIMIT``. A view whose definition the user
    can't read isn't listed. ``complete`` is False when the cap cut the scan
    short, so the UI can say "at least".
    """
    from app.api.v1.data_assets import _DEFINITION_BATCH_CONCURRENCY, load_metric_view_definition
    from app.core.config import settings
    from app.db.data_asset import DataAssetModel
    from app.services.discover_visibility import load_visibility
    from app.workers.tasks.sync_data_assets import is_metric_view

    if limit is None:
        try:
            limit = int(getattr(settings, "DISCOVER_MODELED_IN_SCAN_LIMIT", 100))
        except (TypeError, ValueError):
            limit = 100
    limit = max(0, min(limit, 1000))
    response = {"table_name": table_name, "metric_views": [], "checked": 0, "candidates": 0,
                "unreadable": 0, "complete": True, "available": True, "reason": None}

    vis = load_visibility(db)
    wanted = table_name.lower()
    from sqlalchemy import func

    candidates = [
        a for a in vis.visible(db.query(DataAssetModel).filter(func.upper(DataAssetModel.type) == "METRIC_VIEW").all())
        if is_metric_view(a.type) and (a.id or "").lower() != wanted
    ]
    response["candidates"] = len(candidates)
    if limit == 0:
        return {**response, "available": False, "reason": "disabled", "complete": False}
    scan = _nearest_first(table_name, candidates)[:limit]
    response["complete"] = len(scan) == len(candidates)
    sem = asyncio.Semaphore(_DEFINITION_BATCH_CONCURRENCY)

    async def _one(asset):
        async with sem:
            return asset, await load_metric_view_definition(asset, obo_token, viewer)

    results = await asyncio.gather(*(_one(a) for a in scan))
    for asset, definition in results:
        if not definition.get("available"):
            reason = definition.get("reason")
            if reason in ("no_warehouse", "no_obo"):
                # Nothing can be read for anyone; say why rather than "none found".
                return {**response, "available": False, "reason": reason, "complete": False,
                        "checked": 0, "metric_views": []}
            response["unreadable"] += 1
            continue
        response["checked"] += 1
        if wanted in _source_fqns(definition):
            response["metric_views"].append(_metric_view_ref(asset))
    return response


def cached_modeled_in(viewer: str, assets_by_id: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """``{table fqn: [metric view refs]}`` from the definitions this user read recently.

    No warehouse calls: it only reuses the per-user definition cache, so it's
    partial by design (the assistant's catalog search says so).
    """
    from app.api.v1 import data_assets
    from app.workers.tasks.sync_data_assets import derive_metric_view_enrichments

    now = time.monotonic()
    out: Dict[str, List[Dict[str, Any]]] = {}
    for (who, asset_id), (expires, view_text) in list(data_assets._definition_cache.items()):
        asset = assets_by_id.get(asset_id)
        if who != viewer or expires <= now or not view_text or asset is None:
            continue
        for fqn in _source_fqns(derive_metric_view_enrichments(asset.type, view_text)):
            refs = out.setdefault(fqn, [])
            if all(r["id"] != asset.id for r in refs):
                refs.append(_metric_view_ref(asset))
    return out


# --- Table summary ---------------------------------------------------------------

_SUMMARY_TTL_SECONDS = 600
_SUMMARY_CACHE_MAX = 2000
_summary_cache: "dict[tuple[str, str], tuple[float, dict]]" = {}


def _describe_detail_error_kind(message: str) -> str:
    from app.api.v1.data_assets import _classify_uc_error

    m = (message or "").lower()
    # Views, metric views and foreign tables have no Delta detail.
    if "describe detail" in m or "not supported" in m or "only supported" in m or "expect_table_not_view" in m:
        return "not_supported"
    if "table_or_view_not_found" in m:
        return "not_found"
    return _classify_uc_error(message)


def _first_row(result: Dict[str, Any]) -> Dict[str, Any]:
    rows = result.get("rows") or []
    return rows[0] if rows and isinstance(rows[0], dict) else {}


def _as_list(value: Any) -> List[Any]:
    import json

    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return [value] if value else []
    return list(value) if isinstance(value, (list, tuple)) else []


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _constraints(rows: List[Dict[str, Any]], table_name: str) -> Dict[str, Any]:
    primary_key = None
    foreign: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        name, kind, column = r.get("constraint_name"), str(r.get("constraint_type") or "").upper(), r.get("column_name")
        if not name or not column:
            continue
        if kind == "PRIMARY KEY":
            primary_key = primary_key or {"name": name, "columns": []}
            if primary_key["name"] == name:
                primary_key["columns"].append(column)
        elif kind == "FOREIGN KEY":
            fk = foreign.setdefault(name, {"name": name, "columns": [], "references": None, "referenced_columns": []})
            fk["columns"].append(column)
            parts = [r.get("ref_catalog"), r.get("ref_schema"), r.get("ref_table")]
            if all(parts):
                fk["references"] = ".".join(parts)
            if r.get("ref_column"):
                fk["referenced_columns"].append(r["ref_column"])
    return {"primary_key": primary_key, "foreign_keys": list(foreign.values())}


async def table_summary(table_name: str, obo_token: Optional[str], viewer: str = "local") -> Dict[str, Any]:
    """Storage detail, column count, column tags and keys of a table, read as the user.

    Four independent reads on the SQL warehouse, each failing on its own into
    ``errors[<section>]``: ``DESCRIBE DETAIL`` (size, files, when the data last
    changed; views report ``not_supported``), and ``system.information_schema``
    for the column count, column tags and primary / foreign keys. Cached per
    user for 10 minutes. ``available`` is False with a ``reason``
    (``no_warehouse``, ``no_obo``) when nothing can be read as the user.
    """
    from app.api.v1.data_assets import _quote_ident, _run_as_user
    from app.core.config import settings
    from app.core.workspaces import get_uc_provider
    from app.providers.databricks_mcp import sp_fallback_allowed
    from app.tools.sql_safety import quote_literal

    parts = table_name.split(".")
    response: Dict[str, Any] = {
        "table_name": table_name, "available": True, "reason": None,
        "format": None, "size_bytes": None, "num_files": None, "last_modified": None,
        "created_at": None, "partition_columns": [], "clustering_columns": [],
        "column_count": None, "column_tags": {}, "primary_key": None, "foreign_keys": [],
        "errors": {},
    }
    if not settings.DATABRICKS_WAREHOUSE_ID:
        return {**response, "available": False, "reason": "no_warehouse"}
    if not obo_token and not sp_fallback_allowed():
        return {**response, "available": False, "reason": "no_obo"}

    key = (viewer, table_name.lower())
    cached = _summary_cache.get(key)
    if cached and cached[0] > time.monotonic():
        return cached[1]

    catalog, schema, table = (quote_literal(p.lower()) for p in parts)
    where = f"table_catalog = {catalog} AND table_schema = {schema} AND table_name = {table}"
    statements = {
        "detail": f"DESCRIBE DETAIL {'.'.join(_quote_ident(p) for p in parts)}",
        "columns": f"SELECT count(*) AS column_count FROM system.information_schema.columns WHERE {where}",
        "column_tags": (
            "SELECT column_name, tag_name, tag_value FROM system.information_schema.column_tags "
            f"WHERE catalog_name = {catalog} AND schema_name = {schema} AND table_name = {table}"
        ),
        "constraints": (
            "SELECT tc.constraint_name, tc.constraint_type, k.column_name, k.ordinal_position, "
            "r.table_catalog AS ref_catalog, r.table_schema AS ref_schema, r.table_name AS ref_table, "
            "r.column_name AS ref_column "
            "FROM system.information_schema.table_constraints tc "
            "JOIN system.information_schema.key_column_usage k "
            "ON k.constraint_catalog = tc.constraint_catalog AND k.constraint_schema = tc.constraint_schema "
            "AND k.constraint_name = tc.constraint_name "
            "LEFT JOIN system.information_schema.referential_constraints rc "
            "ON rc.constraint_catalog = tc.constraint_catalog AND rc.constraint_schema = tc.constraint_schema "
            "AND rc.constraint_name = tc.constraint_name "
            "LEFT JOIN system.information_schema.key_column_usage r "
            "ON r.constraint_catalog = rc.unique_constraint_catalog "
            "AND r.constraint_schema = rc.unique_constraint_schema "
            "AND r.constraint_name = rc.unique_constraint_name "
            "AND r.ordinal_position = k.position_in_unique_constraint "
            f"WHERE tc.table_catalog = {catalog} AND tc.table_schema = {schema} AND tc.table_name = {table} "
            "AND tc.constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY') "
            "ORDER BY tc.constraint_type, tc.constraint_name, k.ordinal_position"
        ),
    }
    provider = get_uc_provider()

    async def _run(section: str):
        try:
            return section, await provider.execute_sql(statements[section], **_run_as_user(obo_token)), None
        except Exception as e:  # noqa: BLE001 - each section degrades on its own
            logger.info("Table summary %s of %s unavailable to the user: %s", section, table_name, e)
            return section, None, str(e)

    results = await asyncio.gather(*(_run(s) for s in statements))
    for section, result, error in results:
        if error is not None:
            kind = _describe_detail_error_kind(error) if section == "detail" else _error_kind(error)
            response["errors"][section] = {"error": error, "error_kind": kind}
            continue
        if section == "detail":
            row = _first_row(result)
            response.update(
                format=row.get("format"),
                size_bytes=_as_int(row.get("sizeInBytes")),
                num_files=_as_int(row.get("numFiles")),
                last_modified=row.get("lastModified"),
                created_at=row.get("createdAt"),
                partition_columns=_as_list(row.get("partitionColumns")),
                clustering_columns=_as_list(row.get("clusteringColumns")),
            )
        elif section == "columns":
            response["column_count"] = _as_int(_first_row(result).get("column_count"))
        elif section == "column_tags":
            tags: Dict[str, Dict[str, Optional[str]]] = {}
            for r in result.get("rows") or []:
                if isinstance(r, dict) and r.get("column_name") and r.get("tag_name"):
                    # Key-only tags (e.g. a Discover domain) have an empty value.
                    tags.setdefault(r["column_name"], {})[r["tag_name"]] = r.get("tag_value") or None
            response["column_tags"] = tags
        elif section == "constraints":
            response.update(_constraints([r for r in result.get("rows") or [] if isinstance(r, dict)], table_name))

    if len(_summary_cache) >= _SUMMARY_CACHE_MAX:
        _summary_cache.clear()
    # Only cache a read that reached the warehouse for every section but detail
    # (a view never has detail); a transient failure retries on the next open.
    if not any(s in response["errors"] for s in ("columns", "column_tags", "constraints")):
        _summary_cache[key] = (time.monotonic() + _SUMMARY_TTL_SECONDS, response)
    return response


def _error_kind(message: str) -> str:
    from app.api.v1.data_assets import _classify_uc_error

    if "table_or_view_not_found" in (message or "").lower():
        return "not_found"
    return _classify_uc_error(message)


# --- Dashboards' "built on" -----------------------------------------------------

def built_on_by_dashboard(assets: Iterable[Any]) -> Dict[str, List[Dict[str, Any]]]:
    """``{dashboard id: [{id, name, type}]}``: the cached assets each dashboard reads.

    Inverts the sync's ``downstream_dashboards``, so it covers metric views and
    (when table lineage is on) tables and views. Pass only assets the caller may
    show; metric views are listed first.
    """
    from app.workers.tasks.sync_data_assets import is_metric_view

    out: Dict[str, List[Dict[str, Any]]] = {}
    for a in assets:
        for d in getattr(a, "downstream_dashboards", None) or []:
            if not isinstance(d, dict) or not d.get("id"):
                continue
            refs = out.setdefault(str(d["id"]), [])
            if all(r["id"] != a.id for r in refs):
                refs.append({"id": a.id, "name": a.table_name,
                             "type": "metric_view" if is_metric_view(a.type) else "table"})
    for refs in out.values():
        refs.sort(key=lambda r: (r["type"] != "metric_view", r["name"] or ""))
    return out

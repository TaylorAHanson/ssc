import json
import logging
import asyncio
import re

import dateutil.parser
import yaml
from datetime import datetime, timedelta, timezone
from croniter import croniter, CroniterBadCronError
from sqlalchemy import func
from app.db.session import get_lakebase_session
from app.db.data_asset import DataAssetModel
from app.core.config import settings
from app.core.exceptions import AuthenticationError
from app.services.asset_signals import collect_rating_signals

logger = logging.getLogger(__name__)


def _is_certified_in_tags(tags: list) -> bool:
    """Check if any tag indicates certification status, supporting both bare and key=value tags."""
    for t in (tags or []):
        if not isinstance(t, str):
            continue
        key = t.split("=", 1)[0].split(":", 1)[0].strip().lower()
        if key in ("certified", "system.certification_status", "certification_status"):
            val = t.split("=", 1)[1].strip().lower() if "=" in t else (t.split(":", 1)[1].strip().lower() if ":" in t else "")
            if not val or val not in ("false", "no", "0"):
                return True
    return False


def is_metric_view(asset_type: str | None) -> bool:
    """A UC metric view is identified by its table type — never by its name."""
    return str(asset_type or "").upper() == "METRIC_VIEW"


def is_system_managed_table(table_name: str | None) -> bool:
    """Hidden, Databricks-managed tables (e.g. metric view materializations,
    ``__materialization_mat_*`` / ``__<uuid>_metric_view_mat_*``) are prefixed
    with ``__`` and aren't user-facing assets."""
    return (table_name or "").startswith("__")


_FQN_RE = re.compile(r"^`?[\w-]+`?\.`?[\w-]+`?\.`?[\w-]+`?$")
_AGG_RE = re.compile(r"^\s*([A-Za-z_]+)\s*\(")


def _infer_aggregation(expr: str) -> str | None:
    """Best-effort label for a measure expression: RATIO for a division of
    aggregates, else the leading aggregate function (SUM, COUNT, AVG, ...)."""
    if not expr:
        return None
    if "/" in expr:
        return "RATIO"
    m = _AGG_RE.match(expr)
    return m.group(1).upper() if m else None


def _source_tables(spec: dict) -> list[str]:
    """Table FQNs referenced as the metric view's ``source`` or join sources.
    SQL-query sources are skipped — they aren't a single table."""
    sources = []
    stack = [spec]
    while stack:
        node = stack.pop()
        src = node.get("source")
        if isinstance(src, str) and _FQN_RE.match(src.strip()):
            sources.append(src.strip().replace("`", ""))
        stack.extend(j for j in (node.get("joins") or []) if isinstance(j, dict))
    return list(dict.fromkeys(sources))


def derive_metric_view_enrichments(asset_type: str, view_definition: str | None) -> dict:
    """Derive KPIs and upstream source tables from a metric view's YAML definition.

    Returns ``{}`` for anything that isn't a metric view. Called when a user
    opens a metric view, with the definition read On-Behalf-Of that user — never
    by the background sync, whose service principal would otherwise decide (and
    leak) what everyone sees. KPI values are left unset; they're queried live
    right after. Downstream dashboards come from UC lineage (filled in by the
    sync), and legacy mappings have no real source, so both start empty rather
    than invented.
    """
    if not is_metric_view(asset_type):
        return {}

    enrichments = {"kpis": [], "upstream_tables": [], "downstream_dashboards": [], "legacy_mappings": []}
    if not view_definition:
        return enrichments

    try:
        spec = yaml.safe_load(view_definition)
    except yaml.YAMLError as e:
        logger.warning("Could not parse metric view definition: %s", e)
        return enrichments
    if not isinstance(spec, dict):
        return enrichments

    dimensions = [
        d.get("display_name") or d.get("name")
        for d in (spec.get("dimensions") or [])
        if isinstance(d, dict) and (d.get("display_name") or d.get("name"))
    ]
    for m in spec.get("measures") or []:
        if not isinstance(m, dict) or not m.get("name"):
            continue
        expr = str(m.get("expr") or "")
        enrichments["kpis"].append({
            "name": m.get("display_name") or m["name"],
            # The identifier to pass to MEASURE() when querying live values.
            "measure": m["name"],
            "format": m.get("format") if isinstance(m.get("format"), dict) else None,
            "formula": expr,
            "aggregation": _infer_aggregation(expr),
            "value": None,
            "trend": None,
            "dimensions": dimensions,
            "description": m.get("comment"),
        })

    for fqn in _source_tables(spec):
        parts = fqn.split(".")
        enrichments["upstream_tables"].append({
            "name": parts[2],
            "fqn": fqn,
            "schema": parts[1],
            "type": "source",
            "description": None,
        })

    return enrichments


# Metric views per system.access.table_lineage query, so a large catalog can't
# build an unbounded IN (...) list.
_LINEAGE_BATCH = 500


def _workspaces_by_id() -> dict[str, dict]:
    from app.services import workspace_cache

    try:
        return workspace_cache.cached_by_id()
    except Exception as e:  # noqa: BLE001 - names/links are an enrichment
        logger.warning("Could not read the workspace cache to place lineage dashboards: %s", e)
        return {}


def _target_workspace_hosts() -> dict[str, str]:
    """Configured target workspaces' hosts, keyed by normalized host."""
    from app.core.workspaces import get_target_workspace_info
    from app.services.workspace_cache import normalize_host

    return {normalize_host(i.host): i.host for i in get_target_workspace_info(enrich=False) if i.host}


def _target_workspace_client(host: str):
    """A client for a configured target workspace, as its own service principal; None without credentials."""
    from app.core.workspaces import get_workspace_config
    from app.providers.databricks.client import DatabricksProvider

    cfg = get_workspace_config(host)
    if cfg is None or not (cfg.token or (cfg.client_id and cfg.client_secret)):
        return None
    return DatabricksProvider(
        host=cfg.host, token=cfg.token, client_id=cfg.client_id, client_secret=cfg.client_secret,
    ).client


async def _remote_dashboard_names(by_workspace: dict[str, list[str]], workspaces: dict[str, dict]) -> dict[str, str]:
    """Display names of dashboards in other workspaces that are configured target workspaces.

    One ``lakeview.get`` per dashboard, as that workspace's service principal. A
    workspace that isn't configured is skipped; any failure leaves its dashboards
    unnamed and never fails the sync.
    """
    from databricks.sdk.errors import NotFound, PermissionDenied
    from app.services.workspace_cache import normalize_host

    try:
        targets = _target_workspace_hosts()
    except Exception as e:  # noqa: BLE001 - names are an enrichment
        logger.debug("Could not read target workspaces to name lineage dashboards: %s", e)
        return {}

    names: dict[str, str] = {}
    asked = failed = 0
    for workspace_id, dash_ids in by_workspace.items():
        target = targets.get(normalize_host((workspaces.get(workspace_id) or {}).get("workspace_url")))
        if not target:
            continue
        asked += len(dash_ids)
        try:
            client = await asyncio.to_thread(_target_workspace_client, target)
            if client is None:
                continue
            for dash_id in dash_ids:
                try:
                    d = await asyncio.to_thread(client.lakeview.get, dash_id)
                except (NotFound, PermissionDenied) as e:
                    logger.debug("Dashboard %s not readable in %s: %s", dash_id, target, e)
                    continue
                if getattr(d, "display_name", None):
                    names[dash_id] = d.display_name
        except Exception as e:  # noqa: BLE001 - e.g. unreachable host or bad credentials
            failed += 1
            logger.debug("Could not name lineage dashboards in %s: %s", target, e)
    if asked:
        logger.info(
            "Named %d of %d lineage dashboard(s) in other configured workspaces (%d workspace(s) failed).",
            len(names), asked, failed,
        )
    return names


def _workspace_base_url(url: str | None) -> str:
    url = (url or "").strip().rstrip("/")
    if url and not url.lower().startswith(("https://", "http://")):
        url = f"https://{url}"
    return url


def _other_workspace_dashboard(dash_id: str, workspace_id: str, ws: dict | None, name: str | None) -> dict:
    """Name, description and link for a dashboard the home workspace's listing doesn't show.

    The link opens it in its own workspace; whether it loads is down to the
    viewer's access there. Without the workspace in the cache there's no link.
    """
    ws_name = (ws or {}).get("workspace_name")
    base = _workspace_base_url((ws or {}).get("workspace_url"))
    status = str((ws or {}).get("status") or "RUNNING").upper()
    url = None
    if base and status == "RUNNING":
        url = f"{base}/dashboardsv3/{dash_id}/published"
        if workspace_id.isdigit():
            url += f"?o={workspace_id}"
    if ws_name:
        description = f"Lives in the {ws_name} workspace."
        if not name and url:
            description += " Open it there to see its name."
    else:
        description = "Lives in another workspace, so its name and link aren't available here."
    return {
        "name": name or (f"Dashboard in {ws_name}" if ws_name else "Dashboard in another workspace"),
        "description": description,
        "url": url,
        "workspace_name": ws_name,
    }


# Source types whose direct dashboard readers the sync records when
# DATA_ASSET_TABLE_DASHBOARD_LINEAGE is on (metric views are always covered).
_TABLE_SOURCE_TYPES = ("TABLE", "VIEW", "MATERIALIZED_VIEW", "STREAMING_TABLE")


def _table_lineage_scope(catalogs) -> str:
    """The ``source_table_catalog`` filter for the table-dashboards query."""
    from app.tools.sql_safety import quote_literal

    if catalogs:
        return "source_table_catalog IN (" + ", ".join(quote_literal(c) for c in catalogs) + ")"
    return "source_table_catalog NOT IN ('system', 'samples')"


async def _table_dashboard_rows(provider, table_fqns: list[str], catalogs, days: int) -> list[dict]:
    """Lineage rows for dashboards that read a table or view directly.

    One grouped query per sync, scoped by catalog rather than an ``IN`` list (a
    catalog holds far more tables than metric views), then trimmed to the synced
    tables. ``direct_access`` keeps out tables a dashboard only reaches through a
    view or metric view; those reach the table through "Modeled in metric views"
    instead. An older system table without that column is queried without it.
    """
    wanted = {f.lower() for f in table_fqns}
    base = f"""
        SELECT source_table_full_name, entity_id,
               MAX(workspace_id) AS workspace_id, MAX(event_time) AS last_read
        FROM system.access.table_lineage
        WHERE event_date >= current_date() - INTERVAL {days} DAYS
          AND source_type IN ({", ".join("'" + t + "'" for t in _TABLE_SOURCE_TYPES)})
          AND entity_type = 'DASHBOARD_V3'
          AND {_table_lineage_scope(catalogs)}{{direct}}
        GROUP BY source_table_full_name, entity_id
    """
    try:
        result = await provider.execute_sql(base.format(direct="\n          AND direct_access"),
                                            warehouse=settings.DATABRICKS_WAREHOUSE_ID)
    except Exception as e:  # noqa: BLE001 - retry once without the newer column
        if "direct_access" not in str(e).lower():
            raise
        logger.info("system.access.table_lineage has no direct_access column; counting every read.")
        result = await provider.execute_sql(base.format(direct=""), warehouse=settings.DATABRICKS_WAREHOUSE_ID)
    return [r for r in result.get("rows", []) if str(r.get("source_table_full_name") or "").lower() in wanted]


async def _fetch_downstream_dashboards(provider, fqns: list[str], table_fqns: list[str] = (),
                                       table_catalogs=None) -> dict[str, list[dict]]:
    """Dashboards that read each metric view, from ``system.access.table_lineage``.

    With ``table_fqns`` it also covers tables and views, keyed the same way (see
    ``_table_dashboard_rows``); a failure there leaves the tables without
    dashboards and keeps the metric views'.

    One query per batch of views, over the last ``DATA_ASSET_LINEAGE_LOOKBACK_DAYS``.
    This replaced per-view calls to the Catalog Explorer lineage endpoint, which is
    rate-limited: each call retried until the SDK's 2-minute deadline and the
    blocked threads stalled the rest of the poller. See docs/METRIC_VIEW_LINEAGE.md.

    Names come from the home workspace's Lakeview dashboards. A dashboard this
    workspace can't see (e.g. it lives in another workspace) is placed through the
    cached account workspace list: it links into its own workspace and, when that
    workspace is a configured target, is named from there; otherwise it gets a
    "Dashboard in <workspace>" title. If the sync identity can't read the system
    table, every view gets no dashboards and the sync goes on.
    """
    from app.tools.sql_safety import quote_literal

    out: dict[str, list[dict]] = {f: [] for f in (*fqns, *table_fqns)}
    days = max(1, int(getattr(settings, "DATA_ASSET_LINEAGE_LOOKBACK_DAYS", 90) or 90))
    rows: list[dict] = []
    if table_fqns:
        try:
            rows.extend(await _table_dashboard_rows(provider, list(table_fqns), table_catalogs, days))
        except Exception as e:  # noqa: BLE001 - lineage is an enrichment; never fail the sync
            logger.warning("Could not read table dashboard lineage from system.access.table_lineage: %s", e)
    try:
        for start in range(0, len(fqns), _LINEAGE_BATCH):
            names = ", ".join(quote_literal(f) for f in fqns[start:start + _LINEAGE_BATCH])
            result = await provider.execute_sql(
                f"""
                SELECT source_table_full_name, entity_id,
                       MAX(workspace_id) AS workspace_id, MAX(event_time) AS last_read
                FROM system.access.table_lineage
                WHERE event_date >= current_date() - INTERVAL {days} DAYS
                  AND source_type = 'METRIC_VIEW'
                  AND entity_type = 'DASHBOARD_V3'
                  AND source_table_full_name IN ({names})
                GROUP BY source_table_full_name, entity_id
                """,
                warehouse=settings.DATABRICKS_WAREHOUSE_ID,
            )
            rows.extend(result.get("rows", []))
    except Exception as e:  # noqa: BLE001 - lineage is an enrichment; never fail the sync
        logger.warning(
            "Could not read dashboard lineage from system.access.table_lineage (the sync "
            "identity needs USE CATALOG on system, USE SCHEMA on system.access and SELECT): %s", e,
        )
        if not rows:
            return out
    if not rows:
        return out

    try:
        known = {d.dashboard_id: d for d in await asyncio.to_thread(lambda: list(provider.client.lakeview.list()))}
    except Exception as e:  # noqa: BLE001 - fall back to id-only entries
        logger.warning("Could not list Lakeview dashboards to resolve lineage names: %s", e)
        known = {}
    host = (provider.client.config.host or "").rstrip("/")

    def _workspace_id(row) -> str:
        return str(row.get("workspace_id") or "")

    unseen: dict[str, list[str]] = {}
    for row in rows:
        dash_id = row.get("entity_id")
        if dash_id and dash_id not in known:
            ids = unseen.setdefault(_workspace_id(row), [])
            if dash_id not in ids:
                ids.append(dash_id)
    workspaces = await asyncio.to_thread(_workspaces_by_id) if unseen else {}
    remote_names = await _remote_dashboard_names(unseen, workspaces) if unseen else {}

    keys_by_lower = {k.lower(): k for k in out}
    for row in sorted(rows, key=lambda r: str(r.get("last_read") or ""), reverse=True):
        fqn, dash_id = row.get("source_table_full_name"), row.get("entity_id")
        fqn = fqn if fqn in out else keys_by_lower.get(str(fqn or "").lower())
        if fqn not in out or not dash_id or any(d["id"] == dash_id for d in out[fqn]):
            continue
        workspace_id = _workspace_id(row)
        d = known.get(dash_id)
        if d:
            entry = {
                "name": d.display_name,
                "description": None,
                "url": f"{host}/dashboardsv3/{dash_id}/published" if host else None,
            }
        else:
            entry = _other_workspace_dashboard(
                dash_id, workspace_id, workspaces.get(workspace_id), remote_names.get(dash_id),
            )
        out[fqn].append({
            "id": dash_id,
            "type": "dashboard",
            **entry,
            "workspace_id": workspace_id or None,
            "updated_at": row.get("last_read"),
        })
    return out


def _as_list(value) -> list:
    """A ``collect_set`` result, which the SQL API sometimes returns as JSON text."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return [value]
    return [v for v in (value or []) if isinstance(v, str) and v]


async def _fetch_scope_tag_keys(provider, catalogs: list[str]) -> dict[str, dict | None]:
    """Tag keys on catalogs, schemas and columns, for the Discover hide-by-tag filter.

    Returns ``{"catalog": {cat: keys}, "schema": {(cat, sch): keys},
    "column": {(cat, sch, tbl): keys}}``. A level whose query fails maps to None
    so the caller keeps what the last sync stored rather than un-hiding assets.
    """
    from app.tools.sql_safety import quote_literal

    def _where(col: str) -> str:
        if catalogs:
            return f"{col} IN ({', '.join(quote_literal(c) for c in catalogs)})"
        return f"{col} NOT IN ('system', 'samples')"

    queries = {
        "catalog": (
            "SELECT catalog_name, collect_set(tag_name) AS tag_names "
            f"FROM system.information_schema.catalog_tags WHERE {_where('catalog_name')} GROUP BY 1",
            ("catalog_name",),
        ),
        "schema": (
            "SELECT catalog_name, schema_name, collect_set(tag_name) AS tag_names "
            f"FROM system.information_schema.schema_tags WHERE {_where('catalog_name')} GROUP BY 1, 2",
            ("catalog_name", "schema_name"),
        ),
        "column": (
            "SELECT catalog_name, schema_name, table_name, collect_set(tag_name) AS tag_names "
            f"FROM system.information_schema.column_tags WHERE {_where('catalog_name')} GROUP BY 1, 2, 3",
            ("catalog_name", "schema_name", "table_name"),
        ),
    }

    async def _one(level: str):
        sql, cols = queries[level]
        try:
            result = await provider.execute_sql(sql, warehouse=settings.DATABRICKS_WAREHOUSE_ID)
        except Exception as e:  # noqa: BLE001 - keep the previous keys; never fail the sync
            logger.warning("Could not read %s tags from information_schema: %s", level, e)
            return level, None
        out = {}
        for r in result.get("rows", []):
            key = tuple(r.get(c) for c in cols)
            out[key[0] if len(key) == 1 else key] = _as_list(r.get("tag_names"))
        return level, out

    return dict(await asyncio.gather(*(_one(level) for level in queries)))


def merge_scope_tag_keys(previous, scope: dict, catalog: str, schema: str, table: str) -> dict:
    """The ``scope_tag_keys`` to store for one asset; failed levels keep ``previous``."""
    previous = previous if isinstance(previous, dict) else {}
    lookups = {"catalog": catalog, "schema": (catalog, schema), "column": (catalog, schema, table)}
    merged = {}
    for level, key in lookups.items():
        found = scope.get(level)
        merged[level] = list(previous.get(level) or []) if found is None else found.get(key, [])
    return merged


# Track next sync time
_next_sync_time = None
# The first poll after boot syncs immediately unless the cache is this fresh —
# enough to absorb dev auto-reloads without re-syncing on every file save.
_BOOT_SYNC_MIN_AGE = timedelta(minutes=10)
_boot_checked = False


def _cache_is_fresh(now: datetime) -> bool:
    db = get_lakebase_session()
    try:
        # DATA_PRODUCT rows aren't owned by this sync (Sentinel scans stamp them),
        # so they mustn't make the cache look fresh.
        last = (
            db.query(func.max(DataAssetModel.last_synced_at))
            .filter(DataAssetModel.type != "DATA_PRODUCT")
            .scalar()
        )
    finally:
        db.close()
    if last is None:
        return False
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return now - last < _BOOT_SYNC_MIN_AGE


def _workspace_cache_needs_warm() -> bool:
    from app.services import workspace_cache

    if not workspace_cache.enabled():
        return False
    try:
        return workspace_cache.is_empty()
    except Exception as e:  # noqa: BLE001 - the next scheduled sync fills it anyway
        logger.warning("Could not check the workspace cache at boot: %s", e)
        return False


async def _refresh_workspace_cache(provider=None) -> None:
    """Refresh the cached account workspace list as the same identity as the asset sync.

    Has its own error handling so a workspace-list failure never fails the asset
    sync, and an asset-sync failure doesn't skip this.
    """
    from app.services import workspace_cache

    if not workspace_cache.enabled():
        return
    try:
        if provider is None:
            from app.core.workspaces import get_governance_uc_provider
            provider = get_governance_uc_provider()
        await workspace_cache.refresh_workspace_cache(provider)
    except Exception as e:  # noqa: BLE001 - never let the workspace list break the sync
        logger.error(f"Error refreshing the workspace cache: {e}", exc_info=True)


def _refresh_domains(client) -> None:
    """Re-read the Discover domains into the cache, as the same identity as the asset sync."""
    from app.services.discover_domains import refresh_domain_cache

    db = get_lakebase_session()
    try:
        refresh_domain_cache(client, db)
    except Exception as e:  # noqa: BLE001 - the cached list stays; never fail the sync
        logger.error(f"Error caching Discover domains: {e}", exc_info=True)
    finally:
        db.close()


async def sync_data_assets_task(force: bool = False):
    """
    Task to sync data assets from Databricks Information Schema into local Lakebase cache.
    Designed to be called periodically from the poller.
    """
    global _next_sync_time, _boot_checked
    now = datetime.now(timezone.utc)
    
    # Check if we should sync based on cron
    cron_expr = getattr(settings, 'DATA_ASSET_SYNC_CRON', '0 * * * *')
    if not force and cron_expr and not _boot_checked:
        _boot_checked = True
        if not _cache_is_fresh(now):
            force = True
            logger.info("Data asset cache is stale or empty at boot; syncing now.")
        elif _workspace_cache_needs_warm():
            logger.info("Workspace cache is empty at boot; filling it now.")
            await _refresh_workspace_cache()
    if not force:
        if not cron_expr:
            return # Disabled
            
        if _next_sync_time is None:
            try:
                iter = croniter(cron_expr, now)
                _next_sync_time = iter.get_next(datetime)
            except CroniterBadCronError:
                logger.error(f"Invalid DATA_ASSET_SYNC_CRON expression: {cron_expr}")
                return
                
        if now < _next_sync_time:
            logger.debug(
                "Data asset sync skipped — next scheduled run at %s (cron=%s).",
                _next_sync_time.isoformat(), cron_expr,
            )
            return # Too soon to sync again
            
    logger.info("Starting data assets sync%s...", " (forced)" if force else "")
    
    # Calculate next time for the future
    if cron_expr:
        try:
            iter = croniter(cron_expr, now)
            _next_sync_time = iter.get_next(datetime)
        except CroniterBadCronError:
            pass
    
    provider = None
    try:
        # Run as the governance SP (the SENTINEL_DATA_CERT_WORKSPACE target
        # workspace's service principal) rather than the app's own SP. Unity
        # Catalog is metastore-global, so this is the identity that holds BROWSE
        # on the governed catalogs; the app's own SP typically does not. Falls
        # back to the app SP when no governance workspace is configured.
        from app.core.workspaces import get_governance_uc_provider
        provider = get_governance_uc_provider()

        # Log the identity we sync as — like the contract sync, what shows up in
        # system.information_schema.tables is filtered to this principal's grants,
        # so a "missing assets" complaint traces back to this SP's BROWSE grants.
        try:
            _me = provider.client.current_user.me()
            _identity = getattr(_me, "user_name", None) or getattr(_me, "display_name", None) or "unknown"
            logger.info(f"Data asset sync running as identity: {_identity}")
        except Exception as _e:  # noqa: BLE001 - diagnostic only
            logger.warning(f"Could not resolve data asset sync identity: {_e}")
        
        # Restrict to configured catalogs when SCAN_CATALOGS is set; otherwise
        # scan every catalog (minus system/samples) as before.
        from app.core.config import get_scan_catalogs
        _catalogs = get_scan_catalogs()
        if _catalogs:
            _in_list = ", ".join("'" + c.replace("'", "''") + "'" for c in _catalogs)
            catalog_filter = f"t.table_catalog IN ({_in_list})"
            logger.info("Data asset sync restricted to configured catalogs: %s", _catalogs)
        else:
            catalog_filter = "t.table_catalog NOT IN ('system', 'samples')"

        # Query information schema for tables and their tags
        query = f"""
            SELECT 
                t.table_catalog as catalog,
                t.table_schema as schema,
                t.table_name,
                t.table_type as type,
                t.comment as description,
                t.table_owner as owner,
                t.created as created_at,
                t.last_altered as last_altered,
                collect_set(
                    case 
                        when tt.tag_name is null then null
                        when tt.tag_value is not null and tt.tag_value != '' then concat(tt.tag_name, '=', tt.tag_value)
                        else tt.tag_name
                    end
                ) as tags
            FROM system.information_schema.tables t
            LEFT JOIN system.information_schema.table_tags tt 
              ON t.table_catalog = tt.catalog_name 
             AND t.table_schema = tt.schema_name 
             AND t.table_name = tt.table_name
            WHERE {catalog_filter}
            GROUP BY 1, 2, 3, 4, 5, 6, 7, 8
        """
        
        result = await provider.execute_sql(query, warehouse=settings.DATABRICKS_WAREHOUSE_ID)
        # Skip hidden Databricks-managed tables (metric view materializations);
        # they then fall out of the cache via the stale-asset delete below.
        rows = [r for r in result.get("rows", []) if not is_system_managed_table(r.get("table_name"))]

        metric_view_fqns = [
            f"{r.get('catalog')}.{r.get('schema')}.{r.get('table_name')}"
            for r in rows if is_metric_view(r.get("type"))
        ]
        # Tables and views get their direct dashboard readers too, unless an admin
        # turned that off (it's one more lineage query per sync).
        table_fqns = [
            f"{r.get('catalog')}.{r.get('schema')}.{r.get('table_name')}"
            for r in rows if not is_metric_view(r.get("type"))
        ] if getattr(settings, "DATA_ASSET_TABLE_DASHBOARD_LINEAGE", True) else []
        # Dashboards in other workspaces are placed via the workspace cache, which
        # is otherwise refreshed after this sync; fill it first on a fresh install.
        if (metric_view_fqns or table_fqns) and await asyncio.to_thread(_workspace_cache_needs_warm):
            await _refresh_workspace_cache(provider)
        dashboards_by_mv = (
            await _fetch_downstream_dashboards(provider, metric_view_fqns, table_fqns, _catalogs)
            if metric_view_fqns or table_fqns else {}
        )
        scope_tags = await _fetch_scope_tag_keys(provider, _catalogs) if rows else {}
        # Star-rating signals: two batched queries (readers, ADOC quality), each optional.
        rating_signals: dict = {}
        if rows:
            try:
                rating_signals = await collect_rating_signals(
                    provider,
                    [{"id": f"{r.get('catalog')}.{r.get('schema')}.{r.get('table_name')}",
                      "last_altered": r.get("last_altered")} for r in rows],
                    _catalogs,
                    dashboards_by_mv,
                )
            except Exception as e:  # noqa: BLE001 - an enrichment; never fail the sync
                logger.warning("Star rating signals failed this sync; ratings use what's known: %s", e,
                               exc_info=True)

        if rows:
            db = get_lakebase_session()
            try:
                # Upsert records into local SQLite
                # We'll just update existing and insert new
                synced_ids = set()
                for row in rows:
                    asset_id = f"{row.get('catalog')}.{row.get('schema')}.{row.get('table_name')}"
                    synced_ids.add(asset_id)
                    
                    tags = row.get("tags")
                    if isinstance(tags, str): # sometimes returns as stringified array
                        try:
                            tags = json.loads(tags)
                        except ValueError:
                            tags = []
                    if not tags:
                        tags = []

                    certified = _is_certified_in_tags(tags)

                    asset = db.query(DataAssetModel).filter(DataAssetModel.id == asset_id).first()
                    if not asset:
                        asset = DataAssetModel(
                            id=asset_id,
                            catalog=row.get("catalog"),
                            schema=row.get("schema"),
                            table_name=row.get("table_name"),
                            type=row.get("type", "TABLE"),
                        )
                        db.add(asset)

                    asset.description = row.get("description")
                    asset.owner = row.get("owner")
                    asset.tags = tags
                    asset.scope_tag_keys = merge_scope_tag_keys(
                        asset.scope_tag_keys, scope_tags,
                        row.get("catalog"), row.get("schema"), row.get("table_name"),
                    )

                    # KPIs and source tables come from the metric view's definition,
                    # which is read as the viewing user when the view is opened
                    # (/metric_views/detail). The shared cache keeps them unset (None
                    # = "not loaded") and clears anything an earlier sync stored.
                    is_mv = is_metric_view(row.get("type"))
                    asset.kpis = None
                    asset.upstream_tables = None
                    # Metric views always carry a list; tables only while table lineage is on.
                    asset.downstream_dashboards = (
                        dashboards_by_mv.get(asset_id, []) if is_mv or table_fqns else None
                    )
                    asset.legacy_mappings = [] if is_mv else None
                    asset.rating_signals = rating_signals.get(asset_id, asset.rating_signals)

                    if certified:
                        asset.certified = True
                        if asset.contract_url and asset.contract_url.startswith("/requests/"):
                            asset.contract_url = None
                    elif asset.contract_url and asset.contract_url.startswith("/requests/"):
                        # Keep it as is; it might be a pending request or lag in Databricks Information Schema
                        pass
                    else:
                        asset.certified = False
                    
                    created_at_str = row.get("created_at")
                    if created_at_str:
                        try:
                            # Databricks usually returns ISO 8601 timestamps
                            # e.g., '2023-10-24T12:00:00.000Z'
                            asset.created_at = dateutil.parser.isoparse(created_at_str)
                        except Exception as e:
                            logger.warning(f"Could not parse created_at {created_at_str}: {e}")
                            
                    asset.last_synced_at = now
                    
                # Delete physical table assets that no longer exist in Databricks
                deleted = db.query(DataAssetModel).filter(
                    DataAssetModel.id.notin_(synced_ids), DataAssetModel.type != 'DATA_PRODUCT'
                ).delete(synchronize_session=False)
                
                db.commit()
                logger.info(
                    "Successfully synced %d data assets to Lakebase (removed %d stale asset(s)). "
                    "Next scheduled sync: %s.",
                    len(rows), deleted or 0,
                    _next_sync_time.isoformat() if _next_sync_time else "n/a",
                )
            except Exception as e:
                db.rollback()
                logger.error(f"Database error during data asset sync: {e}", exc_info=True)
            finally:
                db.close()
        else:
            logger.warning("No data assets fetched from Databricks")
            # When restricted to specific catalogs and we got nothing, log the
            # catalogs THIS identity can actually see so a zero-row run tells you
            # whether it's a name mismatch in SCAN_CATALOGS or a missing BROWSE
            # grant for the governance SP — instead of a silent empty result.
            if _catalogs:
                try:
                    diag = await provider.execute_sql(
                        "SELECT DISTINCT table_catalog FROM system.information_schema.tables ORDER BY 1",
                        warehouse=settings.DATABRICKS_WAREHOUSE_ID,
                    )
                    visible = [r.get("table_catalog") for r in diag.get("rows", [])]
                    logger.warning(
                        "Data asset sync saw 0 rows for configured catalogs %s. "
                        "Catalogs visible to the sync identity: %s. If your catalog "
                        "isn't listed, it's either a name mismatch in SCAN_CATALOGS "
                        "or the sync SP lacks BROWSE on it.",
                        _catalogs, visible or "(none)",
                    )
                except Exception as _diag_e:  # noqa: BLE001 - diagnostic only
                    logger.warning(
                        "Data asset sync diagnostic (visible catalogs) failed: %s", _diag_e
                    )

        await asyncio.to_thread(_refresh_domains, provider.client)

    except AuthenticationError as e:
        # Expected environmental condition (e.g. the workspace IP access list is
        # blocking this host's egress IP, or the SP lost a grant). Retrying won't
        # help, so log a concise warning instead of a full stack trace every run.
        logger.warning(f"Data asset sync skipped — Databricks access denied: {e}")
    except Exception as e:
        logger.error(f"Error during data asset sync task: {e}", exc_info=True)

    await _refresh_workspace_cache(provider)

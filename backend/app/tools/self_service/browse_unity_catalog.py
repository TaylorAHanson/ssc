"""
Live Unity Catalog browsing, as the signed-in user: catalogs, schemas, tables or volumes.

One tool for every level, so the agent doesn't have to pick between near-identical listings.
UC is metastore-global, so everything is read from the home workspace.
"""
from typing import Callable, Dict, Any, List, Literal, Optional
import asyncio
from pydantic import BaseModel, Field
from app.tools.mcp import tool
from app.tools.sql_safety import quote_literal
from app.core.exceptions import RetryableError
from app.services.data_asset_owner import resolve_data_asset_owner
from app.services import discover_visibility as dv
import fnmatch
import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

# A table with more columns than this lists the first ones and says so.
MAX_COLUMNS = 300
_GLOB_CHARS = set("*?[")


def _is_exact_name(name_pattern: Optional[str]) -> bool:
    """True when ``name_pattern`` names one table rather than a glob."""
    return bool(name_pattern) and not (_GLOB_CHARS & set(name_pattern))


def _iso(epoch_ms: Any) -> Optional[str]:
    """Unity Catalog timestamps are epoch milliseconds."""
    if not isinstance(epoch_ms, (int, float)) or isinstance(epoch_ms, bool):
        return None
    try:
        return datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _enum_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    return str(getattr(value, "value", value)) or None


def _columns(table: Any) -> Dict[str, Any]:
    """The table's columns (name, type, description), capped at ``MAX_COLUMNS``."""
    raw = list(getattr(table, "columns", None) or [])
    columns = [
        {
            "name": getattr(c, "name", None),
            "type": getattr(c, "type_text", None) or _enum_text(getattr(c, "type_name", None)),
            "comment": getattr(c, "comment", None),
        }
        for c in raw[:MAX_COLUMNS]
    ]
    out: Dict[str, Any] = {"columns": columns, "column_count": len(raw)}
    if len(raw) > MAX_COLUMNS:
        out["columns_truncated"] = True
    return out


def _cached_visibility():
    from app.db.session import get_lakebase_session

    db = get_lakebase_session()
    try:
        return dv.load_visibility(db)
    finally:
        db.close()


async def _hidden_table_check(provider, obo_token, catalog_name: str, schema_name: str,
                              table_tag_keys: Dict[str, set]) -> Callable[[str], bool]:
    """Whether a table in this schema is hidden from discovery by ``DISCOVER_HIDDEN_TAG_KEYS``.

    Checks the synced cache plus live catalog / schema / table / column tags,
    read as the user, so tables outside the cache are covered too.
    """
    keys = dv.hidden_tag_keys()
    try:
        vis = _cached_visibility()
    except Exception as e:  # noqa: BLE001 - fall back to the live tags below
        logger.warning("Could not load cached Discover visibility: %s", e)
        vis = dv.DiscoverVisibility(keys=keys)
    if vis.is_hidden_id(f"{catalog_name}.{schema_name}.*"):
        return lambda _name: True

    scope: Dict[str, set] = {"catalog": set(), "schema": set()}
    column_keys: Dict[str, set] = {}
    cat, sch = quote_literal(catalog_name), quote_literal(schema_name)
    query = f"""
    SELECT 'catalog' AS level, NULL AS table_name, tag_name
    FROM system.information_schema.catalog_tags WHERE catalog_name = {cat}
    UNION ALL
    SELECT 'schema', NULL, tag_name
    FROM system.information_schema.schema_tags WHERE catalog_name = {cat} AND schema_name = {sch}
    UNION ALL
    SELECT 'column', table_name, tag_name
    FROM system.information_schema.column_tags WHERE catalog_name = {cat} AND schema_name = {sch}
    """
    try:
        result = await provider.execute_sql(query, obo_token=obo_token)
        for row in result.get("rows", []):
            key = dv.tag_key(row.get("tag_name"))
            if not key:
                continue
            if row.get("level") == "column":
                column_keys.setdefault(row.get("table_name"), set()).add(key)
            else:
                scope.setdefault(row.get("level"), set()).add(key)
    except Exception as e:  # noqa: BLE001 - the cache still covers synced tables
        logger.warning("Could not read catalog/schema/column tags for %s.%s: %s", catalog_name, schema_name, e)
    if not keys.isdisjoint(scope["catalog"] | scope["schema"]):
        return lambda _name: True

    def _is_hidden(name: str) -> bool:
        live = table_tag_keys.get(name, set()) | column_keys.get(name, set())
        return not keys.isdisjoint(live) or vis.is_hidden_id(f"{catalog_name}.{schema_name}.{name}")

    return _is_hidden

def _matches(name: Optional[str], name_pattern: Optional[str]) -> bool:
    return not name_pattern or fnmatch.fnmatch((name or "").lower(), name_pattern.lower())


def _comment(value: Optional[str]) -> str:
    return value or "No description provided"


def _split_names(catalog_name: Optional[str], schema_name: Optional[str],
                 name_pattern: Optional[str]) -> tuple:
    """(catalog, schema, name_pattern) from names that may be dotted.

    A dotted name wins over the separate fields: 'c.s.t' is the table t in c.s, and
    'c.s' with schema_name 't' is the same table (the schema field held the table).
    """
    def parts(value: Optional[str]) -> List[str]:
        return [p.strip().strip("`") for p in (value or "").split(".") if p.strip().strip("`")]

    if not parts(catalog_name):
        return None, schema_name, name_pattern  # a schema needs its catalog; refused by the caller
    names = parts(catalog_name) + parts(schema_name)
    table = names[2] if len(names) > 2 else None
    catalog = names[0] if names else None
    schema = names[1] if len(names) > 1 else None
    return catalog, schema, name_pattern or table


class BrowseUnityCatalogInput(BaseModel):
    catalog_name: Optional[str] = Field(
        None,
        description=(
            "Leave out to list catalogs. Give a catalog to list its schemas. A dotted name such as "
            "'catalog.schema' or 'catalog.schema.table' is split for you."
        ),
    )
    schema_name: Optional[str] = Field(
        None, description="With catalog_name, lists the schema's tables (or volumes, see object_type).")
    name_pattern: Optional[str] = Field(
        None,
        description=(
            "Optional. Exact name or glob pattern (e.g. '*sales*') for the items listed at this level: catalogs, "
            "schemas, tables or volumes."
        ),
    )
    object_type: Literal["tables", "volumes"] = Field(
        "tables", description="Inside a schema, list 'tables' (tables and views, the default) or 'volumes'.")
    include_columns: Optional[bool] = Field(
        None,
        description=(
            "Tables only. Include each table's column names, types and descriptions. Defaults to true "
            "when name_pattern is one exact table name and false for a wider listing."
        ),
    )


@tool(
    name="browse_unity_catalog",
    description=(
        "Live Unity Catalog listing, read as the signed-in user, so it shows exactly what they can see right now. "
        "No catalog_name lists catalogs (only those the user owns or holds USE CATALOG on); a catalog lists its "
        "schemas; a catalog and schema list its tables and views, or its volumes with object_type='volumes'. "
        "Tables come with description, owner, tags and when their definition last changed; one exact table "
        "name (name_pattern) also returns its columns. The owner here is only the Databricks owner: for 'who owns "
        "X?' use find_owner. Use it for catalogs and schemas themselves, for catalogs "
        "search_data_assets doesn't sync, for columns, and to check something exists right now. It calls "
        "Databricks, so it is slower than search_data_assets. Something the user has no privilege on is "
        "absent, so an empty result doesn't prove a name is unused."
    ),
    args_schema=BrowseUnityCatalogInput,
    reuse_in_conversation=True,
)
async def browse_unity_catalog(
    catalog_name: Optional[str] = None,
    schema_name: Optional[str] = None,
    name_pattern: Optional[str] = None,
    object_type: str = "tables",
    include_columns: Optional[bool] = None,
    _obo_token: Optional[str] = None,
) -> Dict[str, Any]:
    """List catalogs, a catalog's schemas, or a schema's tables or volumes, as the user."""
    catalog_name, schema_name, name_pattern = _split_names(catalog_name, schema_name, name_pattern)
    if schema_name and not catalog_name:
        return {"error": "Give catalog_name with schema_name: schemas are listed inside a catalog."}

    # Run On-Behalf-Of the user so the listing reflects the USER's own Unity Catalog
    # grants (a permission error here means the USER lacks access, not the app). UC is
    # metastore-global, so this always reads from the LOCAL/home workspace, never a
    # remote workspace host, which may be unreachable or fail cert validation.
    from app.core.workspaces import uc_client_for
    provider, client = uc_client_for(_obo_token)

    if not catalog_name:
        return await _catalogs(client, name_pattern)
    if not schema_name:
        return await _schemas(client, catalog_name, name_pattern)
    if object_type == "volumes":
        return await _volumes(client, catalog_name, schema_name, name_pattern)
    return await _tables(provider, client, catalog_name, schema_name, name_pattern, include_columns, _obo_token)


async def _catalogs(client: Any, name_pattern: Optional[str]) -> Dict[str, Any]:
    try:
        catalogs = await asyncio.to_thread(lambda: list(client.catalogs.list()))
    except Exception as e:
        raise RetryableError(f"Failed to fetch catalog list: {str(e)}")
    out: List[Dict[str, Any]] = [
        {
            "name": c.name,
            "comment": _comment(c.comment),
            "catalog_type": _enum_text(c.catalog_type),
            "owner": c.owner,
            "properties": c.properties or {},
        }
        for c in catalogs if _matches(c.name, name_pattern)
    ]
    return {"level": "catalogs", "count": len(out), "catalogs": out}


async def _schemas(client: Any, catalog_name: str, name_pattern: Optional[str]) -> Dict[str, Any]:
    try:
        schemas = await asyncio.to_thread(lambda: list(client.schemas.list(catalog_name=catalog_name)))
    except Exception as e:
        raise RetryableError(f"Failed to fetch schema list for catalog '{catalog_name}': {str(e)}")
    out = [
        {
            "name": s.name,
            "catalog_name": s.catalog_name,
            "comment": _comment(s.comment),
            "owner": s.owner,
            "properties": s.properties or {},
        }
        for s in schemas if _matches(s.name, name_pattern)
    ]
    return {"level": "schemas", "catalog_name": catalog_name, "count": len(out), "schemas": out}


async def _volumes(client: Any, catalog_name: str, schema_name: str, name_pattern: Optional[str]) -> Dict[str, Any]:
    try:
        volumes = await asyncio.to_thread(
            lambda: list(client.volumes.list(catalog_name=catalog_name, schema_name=schema_name)))
    except Exception as e:
        raise RetryableError(f"Failed to fetch volume list for {catalog_name}.{schema_name}: {str(e)}")
    out = [
        {
            "name": v.name,
            "catalog_name": v.catalog_name,
            "schema_name": v.schema_name,
            "volume_type": _enum_text(v.volume_type),
            "storage_location": v.storage_location,
            "comment": _comment(v.comment),
            "owner": v.owner,
        }
        for v in volumes if _matches(v.name, name_pattern)
    ]
    return {"level": "volumes", "catalog_name": catalog_name, "schema_name": schema_name,
            "count": len(out), "volumes": out}


async def _tables(provider: Any, client: Any, catalog_name: str, schema_name: str, name_pattern: Optional[str],
                  include_columns: Optional[bool], obo_token: Optional[str]) -> Dict[str, Any]:
    try:
        # tables.list() returns a lazy pager; materialize it in a worker thread so
        # the paging API calls don't block the event loop.
        tables = await asyncio.to_thread(
            lambda: list(client.tables.list(catalog_name=catalog_name, schema_name=schema_name))
        )

        # Fetch tags for all tables in this schema in one query
        tags_by_table: Dict[str, Dict[str, str]] = {}
        # Every tag key per table, valueless ones included, for the hide-by-tag check.
        tag_keys_by_table: Dict[str, set] = {}
        try:
            query = f"""
            SELECT table_name, tag_name, tag_value
            FROM system.information_schema.table_tags
            WHERE catalog_name = {quote_literal(catalog_name)}
              AND schema_name = {quote_literal(schema_name)}
            """
            tag_results = await provider.execute_sql(query, obo_token=obo_token)
            for row in tag_results.get("rows", []):
                if isinstance(row, dict):
                    t_name = row.get("table_name")
                    tag_name = row.get("tag_name")
                    tag_value = row.get("tag_value")
                    if t_name and dv.tag_key(tag_name):
                        tag_keys_by_table.setdefault(t_name, set()).add(dv.tag_key(tag_name))
                    if t_name and tag_name and tag_value is not None:
                        tags_by_table.setdefault(t_name, {})[tag_name] = str(tag_value)
        except Exception as tag_err:  # noqa: BLE001 - tags are optional; the listing still answers
            logger.debug("Could not read table tags for %s.%s: %s", catalog_name, schema_name, tag_err)

        is_hidden = (
            await _hidden_table_check(provider, obo_token, catalog_name, schema_name, tag_keys_by_table)
            if dv.hidden_tag_keys() else (lambda _name: False)
        )

        want_columns = _is_exact_name(name_pattern) if include_columns is None else include_columns
        table_list = []
        for table in tables:
            if not _matches(table.name, name_pattern) or is_hidden(table.name):
                continue
            table_tags = tags_by_table.get(table.name, {})
            table_list.append({
                "name": table.name,
                "catalog_name": table.catalog_name,
                "schema_name": table.schema_name,
                "table_type": table.table_type.value if hasattr(table.table_type, 'value') else str(table.table_type),
                "comment": _comment(table.comment),
                "owner": resolve_data_asset_owner(table.owner, table_tags),
                "tags": table_tags,
                "properties": table.properties or {},
                "created_at": _iso(getattr(table, "created_at", None)),
                # When the table's metadata last changed. Not when its data last changed.
                "updated_at": _iso(getattr(table, "updated_at", None)),
                **(_columns(table) if want_columns else {}),
            })

        return {
            "level": "tables",
            "catalog_name": catalog_name,
            "schema_name": schema_name,
            "count": len(table_list),
            "tables": table_list
        }

    except Exception as e:
        raise RetryableError(f"Failed to fetch table list for {catalog_name}.{schema_name}: {str(e)}")

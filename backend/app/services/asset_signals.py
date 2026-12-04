"""Star-rating signals collected by the data-asset sync.

Two batched queries per sync, each optional:

* **Readers** — distinct people who read each table, view or metric view in the
  last ``DISCOVER_RATING_LOOKBACK_DAYS``, from ``system.access.table_lineage``.
  One grouped query, scoped by catalog like the dashboard lineage query.
* **Quality** — the ADOC pass rate per asset over the same window: the latest
  result of each rule item, counted pass/fail, from the core ADOC
  ``*_history`` tables in ``DATA_QUALITY_ADOC_SCHEMA``. One query, aggregated
  per ADOC asset in SQL, so the result is one row per checked asset.

Either one failing (no grant on the system table, ADOC schema not set or
unreadable) leaves that signal unknown for every asset and the sync goes on.
``last_altered`` comes from the information-schema query the sync already runs.

The stored shape (``DataAssetModel.rating_signals``)::

    {"readers": int | None, "dashboards": int, "popularity": float | None,
     "last_altered": iso | None, "lookback_days": int, "computed_at": iso,
     "quality": {"pass_rate", "rules", "failed", "last_checked", "failing": [...]} | None}
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

from app.core.config import settings
from app.services.asset_rating import popularity_raw, popularity_scores

logger = logging.getLogger(__name__)

# Source types counted as a read of a cached asset.
_READ_SOURCE_TYPES = ("TABLE", "VIEW", "MATERIALIZED_VIEW", "STREAMING_TABLE", "METRIC_VIEW")
# Failing rules kept per asset for the detail panel, worst first.
MAX_FAILING_RULES = 10
_DOTTED_RUN = re.compile(r"[\w-]+(?:\.[\w-]+){2,}")


def lookback_days() -> int:
    try:
        days = int(getattr(settings, "DISCOVER_RATING_LOOKBACK_DAYS", 30) or 30)
    except (TypeError, ValueError):
        days = 30
    return max(1, min(365, days))


def _catalog_scope(column: str, catalogs: Optional[Iterable[str]]) -> str:
    from app.tools.sql_safety import quote_literal

    catalogs = [c for c in (catalogs or []) if c]
    if catalogs:
        return f"{column} IN (" + ", ".join(quote_literal(c) for c in catalogs) + ")"
    return f"{column} NOT IN ('system', 'samples')"


def build_readers_query(catalogs: Optional[Iterable[str]], days: int) -> str:
    """Distinct human readers per asset. Service principals (ids, not emails) are
    left out so a scheduled job reading a table every hour isn't "popular"."""
    types = ", ".join(f"'{t}'" for t in _READ_SOURCE_TYPES)
    return f"""
        SELECT lower(source_table_full_name) AS fqn,
               COUNT(DISTINCT created_by) AS readers
        FROM system.access.table_lineage
        WHERE event_date >= current_date() - INTERVAL {int(days)} DAYS
          AND source_table_full_name IS NOT NULL
          AND source_type IN ({types})
          AND created_by LIKE '%@%'
          AND {_catalog_scope("source_table_catalog", catalogs)}
        GROUP BY 1
    """


def build_quality_query(adoc_schema: str, days: int) -> str:
    """Latest result per (ADOC asset, rule item) in the window, rolled up per asset.

    Reuses the per-table projection the certification check uses (each history
    table's ``items`` struct differs, so arms project scalars before the union).
    Rule items without a score or threshold can't pass or fail, so they don't count.
    """
    from app.providers.databricks.handlers.dataset_handler import _ADOC_HISTORY_TABLES, _ADOC_ITEM_PROJECTION

    explode = "LATERAL VIEW explode(items) exploded AS item"
    arms = "\n    UNION ALL\n    ".join(
        f"SELECT {_ADOC_ITEM_PROJECTION} FROM {adoc_schema}.{t} {explode}" for t in _ADOC_HISTORY_TABLES
    )
    return f"""
WITH exploded AS (
    {arms}
),
latest AS (
    SELECT assetUid, ruleItemId, ruleName, ruleType, columnName, dimension,
           CAST(resultPercent AS DOUBLE) AS resultPercent, CAST(threshold AS DOUBLE) AS threshold,
           processed_at,
           ROW_NUMBER() OVER (PARTITION BY assetUid, ruleItemId ORDER BY processed_at DESC) AS rn
    FROM exploded
    WHERE cast(processed_at AS date) >= date_sub(current_date(), {int(days)})
      AND resultPercent IS NOT NULL AND threshold IS NOT NULL
)
SELECT assetUid,
       COUNT(*) AS rules,
       SUM(CASE WHEN resultPercent < threshold THEN 1 ELSE 0 END) AS failed,
       CAST(MAX(processed_at) AS STRING) AS last_checked,
       to_json(slice(array_sort(collect_list(CASE WHEN resultPercent < threshold THEN named_struct(
           'score', resultPercent, 'threshold', threshold, 'rule', ruleName, 'rule_type', ruleType,
           'column', columnName, 'dimension', dimension) END)), 1, {MAX_FAILING_RULES})) AS failing
FROM latest
WHERE rn = 1
GROUP BY assetUid
"""


def match_asset_uid(uid: Any, wanted: Mapping[str, str]) -> Optional[str]:
    """The cached asset an ADOC ``assetUid`` refers to, or None.

    ADOC uids embed the dotted Unity Catalog name (e.g. ``<source>.cat.sch.tbl``).
    Every run of three consecutive dotted parts is tried against ``wanted``
    (lowercased full name -> asset id). Stricter than the certification
    check's substring match, which would also attribute ``cat.sch.tbl`` rules
    to ``cat.sch.tbl_v2``.
    """
    text = str(uid or "").lower()
    for run in _DOTTED_RUN.findall(text):
        parts = run.split(".")
        for i in range(len(parts) - 2):
            hit = wanted.get(".".join(parts[i:i + 3]))
            if hit:
                return hit
    return None


def _int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _failing(value: Any) -> List[Dict[str, Any]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    out = []
    for item in value or []:
        if not isinstance(item, dict):
            continue
        out.append({
            "rule": item.get("rule") or "Unnamed rule",
            "rule_type": item.get("rule_type"),
            "column": item.get("column"),
            "dimension": item.get("dimension"),
            "score": _float_or_none(item.get("score")),
            "threshold": _float_or_none(item.get("threshold")),
        })
    return out


def _float_or_none(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def quality_by_asset(rows: Iterable[Mapping[str, Any]], wanted: Mapping[str, str]) -> Dict[str, Dict[str, Any]]:
    """Fold per-ADOC-asset rows into per-cached-asset quality summaries.

    One table can appear under several ADOC uids (e.g. registered from two data
    sources); their rules are added together.
    """
    out: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        asset_id = match_asset_uid(row.get("assetUid"), wanted)
        if not asset_id:
            continue
        q = out.setdefault(asset_id, {"rules": 0, "failed": 0, "last_checked": None, "failing": []})
        q["rules"] += _int(row.get("rules"))
        q["failed"] += _int(row.get("failed"))
        checked = row.get("last_checked")
        if checked and (q["last_checked"] is None or str(checked) > str(q["last_checked"])):
            q["last_checked"] = str(checked)
        q["failing"].extend(_failing(row.get("failing")))
    for q in out.values():
        q["failing"] = sorted(q["failing"], key=lambda r: (r["score"] is None, r["score"] or 0))[:MAX_FAILING_RULES]
        q["pass_rate"] = round((q["rules"] - q["failed"]) / q["rules"], 4) if q["rules"] else None
    return {k: v for k, v in out.items() if v["rules"]}


async def _fetch_readers(provider, catalogs, days: int) -> Optional[Dict[str, int]]:
    try:
        result = await provider.execute_sql(build_readers_query(catalogs, days),
                                            warehouse=settings.DATABRICKS_WAREHOUSE_ID)
    except Exception as e:  # noqa: BLE001 - an enrichment; never fail the sync
        logger.warning("Star rating: could not read readers from system.access.table_lineage; "
                       "popularity is unknown this sync: %s", e)
        return None
    return {str(r.get("fqn") or ""): _int(r.get("readers")) for r in result.get("rows", [])}


async def _fetch_quality(provider, wanted: Mapping[str, str], days: int) -> Dict[str, Dict[str, Any]]:
    adoc_schema = (getattr(settings, "DATA_QUALITY_ADOC_SCHEMA", "") or "").strip()
    if not adoc_schema:
        logger.info("Star rating: DATA_QUALITY_ADOC_SCHEMA is not set; quality is unknown for every asset.")
        return {}
    try:
        result = await provider.execute_sql(build_quality_query(adoc_schema, days),
                                            warehouse=settings.DATABRICKS_WAREHOUSE_ID, timeout_seconds=300)
    except Exception as e:  # noqa: BLE001 - an enrichment; never fail the sync
        logger.warning("Star rating: could not read ADOC history from %s; quality is unknown this sync: %s",
                       adoc_schema, e)
        return {}
    return quality_by_asset(result.get("rows", []), wanted)


async def collect_rating_signals(
    provider,
    assets: Iterable[Mapping[str, Any]],
    catalogs: Optional[Iterable[str]],
    dashboards_by_id: Mapping[str, Optional[list]],
) -> Dict[str, Dict[str, Any]]:
    """Signals for each synced asset, keyed by asset id.

    ``assets`` are ``{"id", "last_altered"}`` dicts; ``dashboards_by_id`` is the
    dashboard lineage the sync already fetched.
    """
    assets = list(assets)
    wanted = {a["id"].lower(): a["id"] for a in assets}
    days = lookback_days()
    readers = await _fetch_readers(provider, catalogs, days) if assets else None
    quality = await _fetch_quality(provider, wanted, days) if assets else {}

    raw = {}
    for a in assets:
        dash = dashboards_by_id.get(a["id"])
        n_readers = None if readers is None else readers.get(a["id"].lower(), 0)
        raw[a["id"]] = popularity_raw(n_readers, len(dash or []))
    popularity = popularity_scores(raw)

    now = datetime.now(timezone.utc).isoformat()
    out: Dict[str, Dict[str, Any]] = {}
    for a in assets:
        asset_id = a["id"]
        out[asset_id] = {
            "readers": None if readers is None else readers.get(asset_id.lower(), 0),
            "dashboards": len(dashboards_by_id.get(asset_id) or []),
            "popularity": popularity.get(asset_id),
            "last_altered": a.get("last_altered"),
            "quality": quality.get(asset_id),
            "lookback_days": days,
            "computed_at": now,
        }
    logger.info(
        "Star rating signals: %d asset(s), readers %s, ADOC quality for %d.",
        len(out), "unknown" if readers is None else f"for {sum(1 for v in readers.values() if v)}",
        len(quality),
    )
    return out

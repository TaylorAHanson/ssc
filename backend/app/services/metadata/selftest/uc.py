"""Unity Catalog reads and writes for the self-test, as the caller or as the governance principal.

The write test's own table is created and dropped **as the caller** (their forwarded
token), so the governance principal needs no new grant, and every check that reads
Unity Catalog "directly" reads it as the caller too: it never trusts the app's own
snapshot or the principal it is checking. Grants are read as the principal, since
that's whose grants matter. Everything here blocks; call it from the runner's thread.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from app.core.config import settings
from app.services.metadata.selftest.checks import GrantFacts, norm_privilege
from app.services.metadata.sql import quote_fqn, sql_string_literal
from app.services.metadata.types import ObjectKey

logger = logging.getLogger(__name__)

_GRANT_WORKERS = 8
_INFO = "system.information_schema"


class SqlRunner:
    """Runs statements on the app's SQL warehouse with one identity's client."""

    def __init__(self, client, warehouse_id: Optional[str], label: str):
        self.client = client
        self.warehouse_id = warehouse_id or settings.DATABRICKS_WAREHOUSE_ID
        self.label = label

    def rows(self, sql: str) -> List[list]:
        from app.providers.databricks.uc_metadata import statement_result

        return [list(r) for r in statement_result(self.client, sql, self.warehouse_id, f"self-test {self.label}").rows]

    def execute(self, sql: str) -> None:
        from app.services.metadata.apply import run_statement

        class _P:  # run_statement wants a provider with .client and the warehouse
            def __init__(self, client, warehouse_id):
                self.client = client
                self._wh = warehouse_id

            def get_config(self, key):
                return self._wh if key == "warehouse_id" else None

        run_statement(_P(self.client, self.warehouse_id), sql)


def user_runner(obo_token: Optional[str]) -> SqlRunner:
    """The caller's identity. Refuses to fall back to the app principal outside local dev."""
    from app.core.workspaces import uc_client_for

    provider, client = uc_client_for(obo_token)
    return SqlRunner(client, _warehouse(provider), "as user")


def governance_runner() -> Tuple[Any, SqlRunner]:
    from app.core.workspaces import get_governance_uc_provider

    provider = get_governance_uc_provider()
    return provider, SqlRunner(provider.client, _warehouse(provider), "as governance principal")


def _warehouse(provider) -> Optional[str]:
    getter = getattr(provider, "get_config", None)
    try:
        return getter("warehouse_id") if callable(getter) else None
    except Exception:  # noqa: BLE001 - the app's default warehouse is used
        return None


# --- Identity ------------------------------------------------------------------------------


def identity(client) -> Dict[str, Any]:
    """id, application_id (a principal's name in grants), user_name, display_name, groups."""
    me = client.current_user.me()
    user_name = str(getattr(me, "user_name", "") or "")
    application_id = str(getattr(me, "application_id", "") or "") or user_name
    groups = [str(getattr(g, "display", "") or "") for g in (getattr(me, "groups", None) or [])]
    return {
        "id": str(getattr(me, "id", "") or ""),
        "application_id": application_id,
        "user_name": user_name,
        "display_name": str(getattr(me, "display_name", "") or ""),
        "groups": sorted({g for g in groups if g}),
    }


# --- Grants -----------------------------------------------------------------------------------


def _privileges(effective) -> set:
    out = set()
    for assignment in getattr(effective, "privilege_assignments", None) or []:
        for p in getattr(assignment, "privileges", None) or []:
            out.add(norm_privilege(getattr(p, "privilege", None)))
    out.discard("")
    return out


def _unknown_principal(error: Exception) -> bool:
    """UC can't resolve workspace-local groups (``admins``, ``users``); they hold no UC grants."""
    text = str(error).lower()
    return "could not find principal" in text or "principal_does_not_exist" in text


def _effective(client, securable_type: str, full_name: str, principals: Sequence[str],
               unknown: Optional[set] = None) -> set:
    """Effective privileges of each principal, one lookup each: a group UC can't resolve is
    skipped (and noted in ``unknown``) instead of losing the others' privileges."""
    held: set = set()
    for principal in principals:
        if unknown is not None and principal in unknown:
            continue
        try:
            held |= _privileges(client.grants.get_effective(securable_type, full_name, principal=principal))
        except Exception as e:  # noqa: BLE001
            if unknown is None or not _unknown_principal(e) or principal == principals[0]:
                raise
            unknown.add(principal)
    return held


def grant_facts(client, sql: SqlRunner, who: Dict[str, Any], test_schema: Optional[str] = None) -> GrantFacts:
    """Everything the principal can write, read as the principal (it sees exactly what it could touch).

    Catalog and metastore privileges come from the effective-permissions API, for the
    principal and each of its groups, so inherited and group grants count. Schema and
    table grants and ownership come from ``information_schema``.
    """
    principal = who["application_id"]
    principals = [principal, *who["groups"]]
    facts = GrantFacts(principal=principal, groups=list(who["groups"]))
    unknown: set = set()

    try:
        summary = client.metastores.summary()
        facts.metastore_owner = str(getattr(summary, "owner", "") or "") or None
        metastore_id = str(getattr(summary, "metastore_id", "") or "")
        if metastore_id:
            facts.metastore_privileges = _effective(client, "metastore", metastore_id, principals, unknown)
    except Exception as e:  # noqa: BLE001 - reported, never assumed fine
        facts.unreadable["(metastore)"] = _short_error(e)

    catalogs: List[Tuple[str, str]] = []
    for info in client.catalogs.list(include_browse=True):
        name = str(getattr(info, "name", "") or "").strip().lower()
        if name:
            catalogs.append((name, str(getattr(info, "owner", "") or "")))
    facts.catalog_owners = {n: o for n, o in catalogs}

    def read(name: str) -> Tuple[str, Optional[set], Optional[str]]:
        try:
            return name, _effective(client, "catalog", name, principals, unknown), None
        except Exception as e:  # noqa: BLE001
            return name, None, _short_error(e)

    with ThreadPoolExecutor(max_workers=_GRANT_WORKERS) as pool:
        for name, privs, error in pool.map(read, [n for n, _ in catalogs]):
            if error is not None:
                facts.unreadable[name] = error
            else:
                facts.catalogs[name] = privs or set()

    if test_schema:
        try:
            facts.schemas[test_schema] = _effective(client, "schema", test_schema, principals, unknown)
        except Exception as e:  # noqa: BLE001
            facts.unreadable[test_schema] = _short_error(e)
    if unknown:
        facts.partial.append(
            f"Unity Catalog doesn't know the group(s) {', '.join(sorted(unknown))} (workspace-local groups can't "
            "hold Unity Catalog grants), so they were skipped.")
    grantees = ", ".join(sql_string_literal(p) for p in principals)
    owners = grantees
    reads: List[Tuple[str, str, Callable[[List[list]], None]]] = [
        ("schema grants",
         f"SELECT catalog_name, schema_name, privilege_type FROM {_INFO}.schema_privileges WHERE grantee IN ({grantees})",
         lambda rows: facts.schema_grants.extend((str(r[0]).lower(), str(r[1]).lower(), norm_privilege(r[2]))
                                                 for r in rows)),
        ("table grants",
         f"SELECT table_catalog, table_schema, table_name, privilege_type FROM {_INFO}.table_privileges "
         f"WHERE grantee IN ({grantees})",
         lambda rows: facts.table_grants.extend((str(r[0]).lower(), str(r[1]).lower(), str(r[2]).lower(),
                                                 norm_privilege(r[3])) for r in rows)),
        ("owned schemas",
         f"SELECT catalog_name, schema_name FROM {_INFO}.schemata WHERE schema_owner IN ({owners})",
         lambda rows: facts.owned_schemas.extend((str(r[0]).lower(), str(r[1]).lower()) for r in rows)),
        ("owned tables",
         f"SELECT table_catalog, table_schema, table_name FROM {_INFO}.tables WHERE table_owner IN ({owners})",
         lambda rows: facts.owned_tables.extend((str(r[0]).lower(), str(r[1]).lower(), str(r[2]).lower())
                                                for r in rows)),
    ]
    for label, statement, keep in reads:
        try:
            keep(sql.rows(statement))
        except Exception as e:  # noqa: BLE001
            facts.partial.append(f"Couldn't read {label}: {_short_error(e)}")
    return facts


# --- Direct reads of a schema ------------------------------------------------------------------


def schema_state(sql: SqlRunner, catalog: str, schema: str) -> Dict[str, Dict[str, Any]]:
    """fqn_key -> {"tags": {...}, "comment": ...} for the schema, its relations and their columns."""
    c, s = sql_string_literal(catalog.lower()), sql_string_literal(schema.lower())
    out: Dict[str, Dict[str, Any]] = {}

    def entry(key: ObjectKey) -> Dict[str, Any]:
        return out.setdefault(key.fqn_key, {"tags": {}, "comment": None})

    schema_key = ObjectKey(catalog=catalog, schema_name=schema)
    entry(schema_key)
    for r in sql.rows(f"SELECT comment FROM {_INFO}.schemata WHERE catalog_name = {c} AND schema_name = {s}"):
        entry(schema_key)["comment"] = r[0] or None
    for r in sql.rows(f"SELECT tag_name, tag_value FROM {_INFO}.schema_tags WHERE catalog_name = {c} AND schema_name = {s}"):
        entry(schema_key)["tags"][str(r[0])] = r[1] or None
    for r in sql.rows(
        f"SELECT table_name, comment FROM {_INFO}.tables WHERE table_catalog = {c} AND table_schema = {s}"
    ):
        entry(ObjectKey(catalog=catalog, schema_name=schema, object_name=str(r[0])))["comment"] = r[1] or None
    for r in sql.rows(
        f"SELECT table_name, column_name, comment FROM {_INFO}.columns "
        f"WHERE table_catalog = {c} AND table_schema = {s} AND comment IS NOT NULL AND comment <> ''"
    ):
        entry(ObjectKey(catalog=catalog, schema_name=schema, object_name=str(r[0]), column_name=str(r[1])))[
            "comment"] = r[2] or None
    for r in sql.rows(
        f"SELECT table_name, CAST(NULL AS STRING), tag_name, tag_value FROM {_INFO}.table_tags "
        f"WHERE catalog_name = {c} AND schema_name = {s} "
        f"UNION ALL SELECT table_name, column_name, tag_name, tag_value FROM {_INFO}.column_tags "
        f"WHERE catalog_name = {c} AND schema_name = {s}"
    ):
        key = ObjectKey(catalog=catalog, schema_name=schema, object_name=str(r[0]),
                        column_name=str(r[1]) if r[1] else None)
        entry(key)["tags"][str(r[2])] = r[3] or None
    return out


def table_state(sql: SqlRunner, catalog: str, schema: str, table: str) -> Dict[str, Dict[str, Any]]:
    """The same shape as ``schema_state`` for one table (``exists`` on the relation key)."""
    c, s, t = (sql_string_literal(x.lower()) for x in (catalog, schema, table))
    rel = ObjectKey(catalog=catalog, schema_name=schema, object_name=table)
    out: Dict[str, Dict[str, Any]] = {rel.fqn_key: {"tags": {}, "comment": None, "exists": False}}
    for r in sql.rows(f"SELECT comment, created FROM {_INFO}.tables WHERE table_catalog = {c} AND table_schema = {s} "
                      f"AND table_name = {t}"):
        out[rel.fqn_key].update(comment=r[0] or None, exists=True, created=r[1])
    for r in sql.rows(f"SELECT column_name, comment FROM {_INFO}.columns WHERE table_catalog = {c} "
                      f"AND table_schema = {s} AND table_name = {t}"):
        key = ObjectKey(catalog=catalog, schema_name=schema, object_name=table, column_name=str(r[0])).fqn_key
        out.setdefault(key, {"tags": {}, "comment": None})["comment"] = r[1] or None
    for r in sql.rows(
        f"SELECT CAST(NULL AS STRING), tag_name, tag_value FROM {_INFO}.table_tags WHERE catalog_name = {c} "
        f"AND schema_name = {s} AND table_name = {t} UNION ALL SELECT column_name, tag_name, tag_value "
        f"FROM {_INFO}.column_tags WHERE catalog_name = {c} AND schema_name = {s} AND table_name = {t}"
    ):
        key = (ObjectKey(catalog=catalog, schema_name=schema, object_name=table, column_name=str(r[0])).fqn_key
               if r[0] else rel.fqn_key)
        out.setdefault(key, {"tags": {}, "comment": None})["tags"][str(r[1])] = r[2] or None
    return out


def create_scratch_table(sql: SqlRunner, fqn: str) -> str:
    statement = (
        f"CREATE TABLE {quote_fqn(fqn)} (id INT, label STRING) "
        "TBLPROPERTIES ('metadata_manager.self_test' = 'true')"
    )
    sql.execute(statement)
    return statement


def drop_table(sql: SqlRunner, fqn: str) -> str:
    statement = f"DROP TABLE IF EXISTS {quote_fqn(fqn)}"
    sql.execute(statement)
    return statement


# --- Query history -------------------------------------------------------------------------------


def _ts(at: datetime) -> str:
    """A UTC timestamp literal (``Z``), whatever the warehouse's session time zone."""
    return "TIMESTAMP " + sql_string_literal(at.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))


def statements_by(sql: SqlRunner, who: Dict[str, Any], start: datetime, end: datetime) -> List[Tuple[str, str]]:
    """(start_time, statement_text) of every statement the principal ran in the window (UTC), oldest first."""
    ids = [v for v in {who.get("id"), who.get("application_id"), who.get("user_name")} if v]
    in_list = ", ".join(sql_string_literal(v) for v in ids)
    rows = sql.rows(
        "SELECT CAST(start_time AS STRING), statement_text FROM system.query.history "
        f"WHERE start_time >= {_ts(start)} AND start_time <= {_ts(end)} "
        f"AND (executed_by_user_id IN ({in_list}) OR executed_by IN ({in_list})) "
        "AND upper(ltrim(statement_text)) NOT LIKE 'SELECT%' AND upper(ltrim(statement_text)) NOT LIKE 'WITH%' "
        "ORDER BY start_time LIMIT 20000"
    )
    return [(str(r[0] or ""), str(r[1] or "")) for r in rows]


def history_latest(sql: SqlRunner) -> Optional[datetime]:
    """The newest start_time in system.query.history (naive UTC): how far it has caught up."""
    rows = sql.rows("SELECT CAST(date_format(max(start_time), \"yyyy-MM-dd'T'HH:mm:ss\") AS STRING) "
                    "FROM system.query.history WHERE start_time >= current_timestamp() - INTERVAL 1 DAY")
    value = rows[0][0] if rows and rows[0] else None
    return datetime.fromisoformat(str(value)) if value else None


def _short_error(e: Exception, limit: int = 300) -> str:
    text = " ".join(str(e).split()) or type(e).__name__
    return text if len(text) <= limit else text[: limit - 1] + "…"


short_error = _short_error

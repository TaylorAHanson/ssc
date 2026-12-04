"""
``check_my_access`` tool: can the signed-in user read this table, schema or catalog right now?

The agent used to answer "do I have access?" by writing ``SELECT 1 FROM ... LIMIT 1``
itself and running it through ``run_sql``. That worked, but a permission error
came back as a failed tool call, so the chat showed a red pill for a check that
had succeeded: it had found out the user lacks access. The model also had to read
the meaning out of the raw error text, and once reported a missing privilege the
error never named.

This tool composes the probe itself (no free-form SQL, no rows returned), runs it
as the user through the same read-only DBSQL path as ``run_sql``, and returns the
answer as a fixed field:

* ``access: "granted"``: the read succeeded.
* ``access: "denied"``: Databricks refused it for lack of a privilege.
* ``access: "not_found"``: the name doesn't resolve for this user. Unity Catalog
  answers this way both for a misspelled name and for an object the user can't see.

All three are successful checks. Only a failure to run the check (no sign-in
token, warehouse unreachable, timeout, an unclassified error) is an error, with
``access: "unknown"`` so the agent never claims either way.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from app.tools.data_chat.run_sql import execute_read_only
from app.tools.mcp import tool
from app.tools.sql_safety import quote_identifier

logger = logging.getLogger(__name__)

SecurableType = Literal["catalog", "schema", "table"]

_TYPE_BY_PARTS = {1: "catalog", 2: "schema", 3: "table"}


class CheckMyAccessInput(BaseModel):
    resource_name: str = Field(
        ...,
        description=(
            "Full name of what to check: 'catalog', 'catalog.schema', or 'catalog.schema.table' "
            "(tables, views and metric views)."
        ),
    )


def _parts(resource_name: str) -> List[str]:
    return [p.strip().strip("`").strip() for p in (resource_name or "").split(".")]


def probe_sql(parts: List[str]) -> str:
    """The cheapest statement that needs read access to ``parts`` and returns no data."""
    quoted = ".".join(quote_identifier(p) for p in parts)
    kind = _TYPE_BY_PARTS[len(parts)]
    if kind == "table":
        return f"SELECT 1 AS can_read FROM {quoted} LIMIT 1"
    if kind == "schema":
        return f"SHOW TABLES IN {quoted}"
    return f"SHOW SCHEMAS IN {quoted}"


_NEXT_STEP = {
    "granted": (
        "Tell the user they can read it today, however the access was given. Don't suggest a request."
    ),
    "denied": (
        "Tell the user they don't have access to it today. If `missing_privilege` is set, it names exactly "
        "what is missing (it may be on the schema or catalog, not the table): say that, and never name a "
        "privilege it doesn't. Then offer to request access."
    ),
    "not_found": (
        "Say it either doesn't exist under that name or isn't visible to them. Don't say they lack access "
        "and don't say it doesn't exist. Check the spelling (search_data_assets or browse_unity_catalog) "
        "or offer to request access if they're sure of the name."
    ),
}

_LABEL = {
    "granted": "You can read this",
    "denied": "No access yet",
    "not_found": "Not found or not visible",
}


@tool(
    name="check_my_access",
    description=(
        "Check whether the signed-in user can read a table, view, schema or catalog right now, by trying "
        "the smallest possible read as them. Returns no data. The answer is in `access`: 'granted', "
        "'denied' (with `missing_privilege` when Databricks names it) or 'not_found'; follow `next_step`. "
        "Use it to settle 'do I have access to X?' instead of composing a probe query."
    ),
    args_schema=CheckMyAccessInput,
    feature_flag="run_sql",
    side_effect_class="read",
    friendly_label="Checking your access...",
    friendly_completion_label="Checked your access",
)
async def check_my_access(resource_name: str, **kwargs: Any) -> Dict[str, Any]:
    obo_token: Optional[str] = kwargs.get("_obo_token")
    parts = _parts(resource_name)
    if not 1 <= len(parts) <= 3 or not all(parts):
        return {
            "error": (
                f"'{resource_name}' isn't a full name. Use 'catalog', 'catalog.schema' or "
                "'catalog.schema.table'."
            ),
            "access": "unknown",
        }
    name = ".".join(parts)
    kind = _TYPE_BY_PARTS[len(parts)]
    sql = probe_sql(parts)

    executed = await execute_read_only(sql, obo_token)
    if "error" not in executed:
        access = "granted"
    elif executed.get("error_kind") == "permission_denied":
        access = "denied"
    elif executed.get("error_kind") == "not_found":
        access = "not_found"
    else:
        # Couldn't run the check (auth, warehouse, timeout, an error we can't
        # classify): a real failure, and the agent mustn't claim either way.
        logger.warning(
            "check_my_access could not check %s", name,
            extra={"data": {"resource": name, "error_kind": executed.get("error_kind")}},
        )
        return {
            "error": f"Couldn't check access to {name}: {executed['error']}",
            "access": "unknown",
            "resource_name": name,
            "next_step": "Say you couldn't check right now and don't claim either way. Offer to retry.",
        }

    logger.info("check_my_access %s: %s", name, access, extra={"data": {"resource": name, "access": access}})
    out: Dict[str, Any] = {
        "ok": True,
        "access": access,
        "resource_name": name,
        "resource_type": kind,
        "checked_with": sql,
        "summary_label": _LABEL[access],
        "next_step": _NEXT_STEP[access],
    }
    if access != "granted":
        out["reason"] = executed["error"]
        if executed.get("missing_privilege"):
            out["missing_privilege"] = executed["missing_privilege"]
    return out


__all__ = ["check_my_access", "probe_sql"]

"""
``run_sql`` tool: run a **read-only** SQL query on Databricks SQL, as the user.

The agent uses it to find and check data (access probes, a peek at a table's
shape, counts that answer "is this the right table?"), not for analysis, which
belongs in Genie One. It runs SQL the agent has already composed against a known
table and gets the rows back directly and deterministically.

Identity / governance:
  * The query runs through the **Databricks-managed DBSQL MCP server**
    (``/api/2.0/mcp/sql``) using the ``execute_sql_read_only`` tool, so the
    **read-only guarantee is enforced server-side by Databricks** — there is no
    hand-rolled SQL parsing to bypass.
  * It runs **On-Behalf-Of the user** (their OBO token), so Unity Catalog
    permissions apply — the agent can never read data the user can't. The SP
    fallback is only allowed in true local dev (same policy as Genie).

The server is asynchronous for long queries: ``execute_sql_read_only`` starts the
statement and returns a ``statement_id`` if it doesn't finish immediately; we then
poll ``poll_sql_result`` until it reaches a terminal state. Output is shaped as
``columns`` + ``rows``; the chat charts them (with interactive re-graph controls)
only when the agent sets ``visualize``, and ``render_chart`` can later re-graph
the same rows.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from app.db.session import get_db
from app.providers.databricks_mcp import GenieAuthUnavailableError, call_dbsql_tool
from app.services import sql_provenance
from app.tools.data_chat.sql_errors import classify_sql_error, missing_privilege
from app.tools.mcp import tool

logger = logging.getLogger(__name__)

# Row ceiling shipped back (and surfaced to the chart UI). Keeps the SSE frame and
# the LLM-facing tool message bounded; mirrors the Genie preview cap for parity.
_MAX_ROWS = 5000
# Rows surfaced as readable dict records for the model to reason over; the full
# (capped) row set still rides along under ``rows`` for the chart UI.
_SAMPLE_ROWS = 15
# Total wall-clock budget for polling a long-running statement before giving up.
_POLL_TIMEOUT_SECONDS = 110
_POLL_INTERVAL_SECONDS = 2.0

_SHOWN_TO_USER = (
    "The user already sees these rows as a table under this call. Don't list, restate or re-tabulate "
    "them, in your reply or your reasoning: answer in one or two sentences (what the table holds, "
    "anything notable such as empty columns or the date range), and quote a value only if the user "
    "asked for that value."
)

_STATE_SUCCEEDED = "SUCCEEDED"
_TERMINAL_BAD = {"FAILED", "CANCELED", "CANCELLED", "CLOSED"}

_DESCRIPTION = (
    "Execute a read-only SQL query on Databricks SQL Serverless under the caller's Unity Catalog permissions. "
    "Use when you know the table schema and want precise, fast data. Returns rows directly; set visualize "
    "only when a chart of this final result would help the user."
)


class RunSqlInput(BaseModel):
    """Schema for the ``run_sql`` tool."""

    sql: str = Field(
        ...,
        min_length=6,
        description=(
            "A single read-only SQL statement to execute (SELECT / WITH / SHOW / "
            "DESCRIBE / EXPLAIN). Use fully-qualified table names. The server "
            "rejects any statement that modifies data or objects."
        ),
    )
    visualize: bool = Field(
        False,
        description=(
            "True only when this result is the final answer to a question about a trend, "
            "comparison or distribution and a chart would help the user read it. Leave false "
            "for intermediate lookups, access probes, single values and row listings."
        ),
    )


@tool(
    name="run_sql",
    description=_DESCRIPTION,
    args_schema=RunSqlInput,
    feature_flag="run_sql",
    side_effect_class="read",
    friendly_label="Running SQL...",
    friendly_completion_label="Query complete",
)
async def run_sql(sql: str, visualize: bool = False, **kwargs: Any) -> Dict[str, Any]:
    """Execute a read-only query via the managed DBSQL MCP server and return rows.

    Returns ``{ok, columns, rows, row_count, sample, truncated, visualize, sql,
    statement_id, executed_at, source_tables}`` on success (the chat charts the
    rows only when ``visualize`` is set), or ``{"error": ...}`` on an
    auth/validation/execution failure (surfaced as a failed pill — no false
    success).
    """
    obo_token: Optional[str] = kwargs.get("_obo_token")

    executed = await execute_read_only(sql, obo_token)
    if "error" in executed:
        return executed
    payload = executed["payload"]
    statement_id = executed.get("statement_id")

    columns = _columns(payload)
    rows = _rows(payload, columns)
    total_rows = _total_row_count(payload, len(rows))
    truncated = total_rows > len(rows) or _manifest_truncated(payload) or len(rows) >= _MAX_ROWS
    sample = [dict(zip(columns, r)) for r in rows[:_SAMPLE_ROWS]]

    logger.info(
        "run_sql ok: %d cols, %d rows (truncated=%s, obo=%s)",
        len(columns),
        len(rows),
        truncated,
        bool(obo_token),
    )

    return {
        "ok": True,
        "row_count": len(rows),
        "columns": columns,
        "truncated": truncated,
        "visualize": bool(visualize),
        # The chat renders these rows as a table under the call, so a reply that
        # lists them again shows the user the same data twice.
        "shown_to_user": _SHOWN_TO_USER,
        # Provenance: the exact statement, its id in the warehouse's query
        # history, and the tables it read with what the catalog knows of each.
        # Ahead of the rows so a history replay cut to a few KB still keeps it.
        "sql": sql,
        "statement_id": statement_id or payload.get("statement_id"),
        "executed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_tables": _sources(sql),
        "sample": sample,
        "rows": rows,
    }


def _sql_error(message: str) -> Dict[str, Any]:
    """A failed-query result: the raw text plus what kind of failure it is.

    ``error_kind`` (``permission_denied`` / ``not_found`` / ``other``) is there so
    the model doesn't have to infer the meaning from the text; ``missing_privilege``
    names exactly what a permission error says is missing.
    """
    out: Dict[str, Any] = {"error": message, "error_kind": classify_sql_error(message)}
    privilege = missing_privilege(message)
    if privilege:
        out["missing_privilege"] = privilege
    return out


async def execute_read_only(sql: str, obo_token: Optional[str]) -> Dict[str, Any]:
    """Run ``sql`` read-only as the user and poll it to a terminal state.

    Returns ``{"payload": <StatementResponse>, "statement_id": ...}`` on success,
    or a ``_sql_error`` dict (``error``, ``error_kind``, maybe ``missing_privilege``)
    on any failure. Shared by ``run_sql`` and ``check_my_access``.
    """
    try:
        resp = await call_dbsql_tool(
            "execute_sql_read_only", {"query": sql}, obo_token=obo_token
        )
    except GenieAuthUnavailableError as e:
        return {"error": str(e), "error_kind": "auth"}
    except Exception as e:  # network / MCP protocol / config errors
        logger.warning("run_sql execute_sql_read_only failed: %s", e)
        return {"error": f"SQL execution failed: {e}", "error_kind": "other"}

    if resp.get("is_error"):
        # Server-side rejection (incl. a write attempt blocked by the read-only
        # tool, or a SQL/permission error) — surface it verbatim as a failure.
        return _sql_error(resp.get("content") or "The Databricks SQL server reported an error.")

    payload = _statement_payload(resp)
    if payload is None:
        return {"error": "Could not parse the SQL response from Databricks.", "error_kind": "other"}

    # Poll until the statement reaches a terminal state (or we time out).
    statement_id = payload.get("statement_id")
    state = _state(payload)
    waited = 0.0
    while state != _STATE_SUCCEEDED and state not in _TERMINAL_BAD:
        if not statement_id:
            return {
                "error": (
                    f"SQL is still '{state or 'pending'}' but Databricks returned "
                    "no statement_id to poll."
                ),
                "error_kind": "other",
            }
        if waited >= _POLL_TIMEOUT_SECONDS:
            return {
                "error": (
                    f"SQL query did not finish within {int(_POLL_TIMEOUT_SECONDS)}s "
                    f"(statement {statement_id}). Try a more selective query or a LIMIT."
                ),
                "error_kind": "other",
            }
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)
        waited += _POLL_INTERVAL_SECONDS
        try:
            presp = await call_dbsql_tool(
                "poll_sql_result", {"statement_id": statement_id}, obo_token=obo_token
            )
        except Exception as e:
            logger.warning("run_sql poll_sql_result failed: %s", e)
            return {"error": f"SQL poll failed: {e}", "error_kind": "other"}
        if presp.get("is_error"):
            return _sql_error(presp.get("content") or "SQL poll reported an error.")
        payload = _statement_payload(presp) or payload
        state = _state(payload)

    if state in _TERMINAL_BAD:
        return _sql_error(_failure_message(payload, state))
    return {"payload": payload, "statement_id": statement_id}


def _sources(sql: str) -> List[Dict[str, Any]]:
    """The tables ``sql`` read, enriched from the catalog cache; never fails the query."""
    try:
        names = sql_provenance.source_tables(sql)
        if not names:
            return []
        db = next(get_db())
        try:
            return sql_provenance.describe_sources(db, names)
        finally:
            db.close()
    except Exception as e:
        logger.warning("run_sql: could not describe source tables: %s", e)
        return []


# ---------------------------------------------------------------------------
# Response parsing (defensive: the managed server returns a StatementResponse-
# shaped object, either as structuredContent or a JSON text frame).
# ---------------------------------------------------------------------------
def _statement_payload(resp: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract the StatementResponse dict from a normalized MCP tool response."""
    structured = resp.get("structured")
    if isinstance(structured, dict) and _looks_like_statement(structured):
        return structured
    # Some MCP servers wrap the real payload one level down.
    if isinstance(structured, dict):
        for v in structured.values():
            if isinstance(v, dict) and _looks_like_statement(v):
                return v
    content = resp.get("content")
    if isinstance(content, str) and content.strip():
        try:
            decoded = json.loads(content)
        except json.JSONDecodeError:
            return None
        if isinstance(decoded, dict):
            if _looks_like_statement(decoded):
                return decoded
            for v in decoded.values():
                if isinstance(v, dict) and _looks_like_statement(v):
                    return v
    return None


def _looks_like_statement(obj: Dict[str, Any]) -> bool:
    return any(k in obj for k in ("status", "statement_id", "manifest", "result"))


def _state(payload: Dict[str, Any]) -> str:
    """Normalize the statement state to an upper-case string ('' if unknown)."""
    status = payload.get("status")
    if isinstance(status, dict):
        return str(status.get("state") or "").upper()
    if isinstance(status, str):
        return status.upper()
    return ""


def _failure_message(payload: Dict[str, Any], state: str) -> str:
    status = payload.get("status")
    if isinstance(status, dict):
        err = status.get("error")
        if isinstance(err, dict) and err.get("message"):
            return f"SQL {state.lower()}: {err['message']}"
        if isinstance(err, str) and err:
            return f"SQL {state.lower()}: {err}"
    return f"SQL execution {state.lower()}."


def _columns(payload: Dict[str, Any]) -> List[str]:
    manifest = payload.get("manifest")
    if isinstance(manifest, dict):
        schema = manifest.get("schema")
        if isinstance(schema, dict):
            cols = schema.get("columns")
            if isinstance(cols, list) and cols:
                ordered = sorted(
                    (c for c in cols if isinstance(c, dict)),
                    key=lambda c: c.get("position", 0),
                )
                return [str(c.get("name", f"col_{i}")) for i, c in enumerate(ordered)]
    # Fallback: infer from the first result row if it's a record dict.
    result = payload.get("result")
    if isinstance(result, dict):
        data = result.get("data_array")
        if isinstance(data, list) and data and isinstance(data[0], dict) and "values" not in data[0]:
            return [str(k) for k in data[0].keys()]
    return []


def _rows(payload: Dict[str, Any], columns: List[str]) -> List[List[Any]]:
    result = payload.get("result")
    if not isinstance(result, dict):
        return []
    data = result.get("data_array")
    if not isinstance(data, list):
        # The server's PROTOBUF_ARRAY format carries the same typed rows under a
        # different key. Reading only ``data_array`` made every such result look
        # empty (and "truncated", since the manifest still counted the rows).
        data = result.get("data_typed_array")
    if not isinstance(data, list):
        return []
    rows: List[List[Any]] = []
    for raw in data[:_MAX_ROWS]:
        if isinstance(raw, dict) and isinstance(raw.get("values"), list):
            # Typed proto-JSON form: {"values": [{"string_value": "x"}, ...]}
            rows.append([_cell_scalar(v) for v in raw["values"]])
        elif isinstance(raw, dict):
            # Record form keyed by column name.
            rows.append([raw.get(c) for c in columns])
        elif isinstance(raw, (list, tuple)):
            rows.append(list(raw))
        else:
            rows.append([raw])
    return rows


def _cell_scalar(cell: Any) -> Any:
    """Pull the scalar out of a typed value cell ({"string_value": "x"} → "x")."""
    if isinstance(cell, dict):
        for k, v in cell.items():
            if k in ("null", "null_value", "is_null") and v:
                return None
        for k, v in cell.items():
            if k.endswith("_value") or k == "value":
                return v
        for v in cell.values():  # last-resort: first value present
            return v
        return None
    return cell


def _total_row_count(payload: Dict[str, Any], fallback: int) -> int:
    manifest = payload.get("manifest")
    if isinstance(manifest, dict):
        total = manifest.get("total_row_count")
        if isinstance(total, int):
            return total
    return fallback


def _manifest_truncated(payload: Dict[str, Any]) -> bool:
    manifest = payload.get("manifest")
    if isinstance(manifest, dict):
        if manifest.get("truncated") is True:
            return True
        chunks = manifest.get("total_chunk_count")
        if isinstance(chunks, int) and chunks > 1:
            return True
    return False


__all__ = ["run_sql", "execute_read_only"]

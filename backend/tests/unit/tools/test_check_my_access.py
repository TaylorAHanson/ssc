"""check_my_access: an access check is an answer, not a failed tool call.

The managed DBSQL call is mocked with the shapes the real server returns.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.providers.databricks_mcp import GenieAuthUnavailableError
from app.tools.data_chat.check_my_access import check_my_access, probe_sql
from app.tools.data_chat.sql_errors import classify_sql_error, missing_privilege
from app.tools.tool_executor import is_tool_failure

_PATCH = "app.tools.data_chat.run_sql.call_dbsql_tool"

_DENIED = (
    "SQL failed: [INSUFFICIENT_PERMISSIONS] Insufficient privileges:\n"
    "Principal 'Pat Doe' does not have USE SCHEMA on Schema 'cat.sch'. SQLSTATE: 42501"
)
_NOT_BOUND = (
    "[INSUFFICIENT_PERMISSIONS] Insufficient privileges:\n"
    "Catalog 'cat' is not accessible in current workspace SQLSTATE: 42501"
)
_NOT_FOUND = "[TABLE_OR_VIEW_NOT_FOUND] The table or view `cat`.`sch`.`t` cannot be found. SQLSTATE: 42P01"


def _ok():
    return {"content": "", "is_error": False, "structured": {
        "statement_id": "s1", "status": {"state": "SUCCEEDED"},
        "manifest": {"schema": {"columns": [{"name": "can_read", "position": 0}]}, "total_row_count": 1},
        "result": {"data_array": [{"values": [{"string_value": "1"}]}]},
    }}


def _failed(message):
    return {"content": "", "is_error": False, "structured": {
        "statement_id": "s1", "status": {"state": "FAILED", "error": {"message": message}},
    }}


def test_error_text_is_classified():
    assert classify_sql_error(_DENIED) == "permission_denied"
    assert classify_sql_error(_NOT_BOUND) == "permission_denied"
    assert classify_sql_error("PERMISSION_DENIED: User does not have SELECT on Table 'a.b.c'") == "permission_denied"
    assert classify_sql_error(_NOT_FOUND) == "not_found"
    assert classify_sql_error("[SCHEMA_NOT_FOUND] The schema `cat`.`x` cannot be found.") == "not_found"
    assert classify_sql_error("Warehouse is stopped") == "other"
    assert classify_sql_error(None) == "other"


def test_the_missing_privilege_is_quoted_as_databricks_names_it():
    assert missing_privilege(_DENIED) == "USE SCHEMA on schema 'cat.sch'"
    assert missing_privilege(_NOT_BOUND) is None


def test_the_probe_reads_no_data_and_quotes_every_name_part():
    assert probe_sql(["cat", "sch", "my-table"]) == "SELECT 1 AS can_read FROM `cat`.`sch`.`my-table` LIMIT 1"
    assert probe_sql(["cat", "sch"]) == "SHOW TABLES IN `cat`.`sch`"
    assert probe_sql(["cat"]) == "SHOW SCHEMAS IN `cat`"
    # A backtick in a name can't close the identifier early.
    assert probe_sql(["c`; DROP TABLE x; --"]) == "SHOW SCHEMAS IN `c``; DROP TABLE x; --`"


@pytest.mark.asyncio
async def test_granted():
    with patch(_PATCH, new=AsyncMock(return_value=_ok())) as call:
        out = await check_my_access.execute(resource_name="cat.sch.t", _obo_token="tok")
    assert out["ok"] is True and out["access"] == "granted"
    assert out["summary_label"] == "You can read this"
    assert "rows" not in out and "sample" not in out
    assert call.await_args.args[:2] == ("execute_sql_read_only", {"query": "SELECT 1 AS can_read FROM `cat`.`sch`.`t` LIMIT 1"})
    assert call.await_args.kwargs["obo_token"] == "tok"
    assert is_tool_failure(out) is None


@pytest.mark.asyncio
async def test_denied_is_a_successful_check_not_a_failed_tool():
    with patch(_PATCH, new=AsyncMock(return_value=_failed(_DENIED))):
        out = await check_my_access.execute(resource_name="`cat`.`sch`.`t`", _obo_token="tok")
    assert out["ok"] is True and out["access"] == "denied"
    assert out["resource_name"] == "cat.sch.t"
    assert out["missing_privilege"] == "USE SCHEMA on schema 'cat.sch'"
    assert "error" not in out
    # Neither the executor nor the runner may turn it into a red pill.
    assert is_tool_failure(out) is None


@pytest.mark.asyncio
async def test_a_server_side_rejection_is_classified_too():
    with patch(_PATCH, new=AsyncMock(return_value={"content": _NOT_FOUND, "is_error": True})):
        out = await check_my_access.execute(resource_name="cat.sch.t", _obo_token="tok")
    assert out["ok"] is True and out["access"] == "not_found"
    assert "missing_privilege" not in out


@pytest.mark.asyncio
async def test_a_check_that_could_not_run_is_an_error_and_claims_nothing():
    with patch(_PATCH, new=AsyncMock(return_value=_failed("Warehouse is unavailable"))):
        out = await check_my_access.execute(resource_name="cat.sch.t", _obo_token="tok")
    assert out["access"] == "unknown" and "Warehouse is unavailable" in out["error"]

    with patch(_PATCH, new=AsyncMock(side_effect=GenieAuthUnavailableError("no token"))):
        out = await check_my_access.execute(resource_name="cat.sch.t")
    assert out["access"] == "unknown" and out["error"]


@pytest.mark.asyncio
async def test_a_name_that_isnt_full_is_rejected_without_a_query():
    with patch(_PATCH, new=AsyncMock()) as call:
        out = await check_my_access.execute(resource_name="a.b.c.d", _obo_token="tok")
    assert out["access"] == "unknown" and out["error"]
    call.assert_not_awaited()

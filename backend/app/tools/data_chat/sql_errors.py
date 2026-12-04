"""Classify a Databricks SQL error message.

The DBSQL server reports failures as text such as
``[INSUFFICIENT_PERMISSIONS] Insufficient privileges: Principal 'x' does not have
USE SCHEMA on Schema 'c.s'. SQLSTATE: 42501``. The agent used to get that text
alone and had to work out what it meant, so it sometimes reported a missing
privilege the error never named, or treated a missing table as no access. Tools
attach the classification next to the raw text so the model reads a fixed value
instead.
"""
from __future__ import annotations

import re
from typing import Literal, Optional

SqlErrorKind = Literal["permission_denied", "not_found", "other"]

# Error classes and SQLSTATEs Databricks uses when the caller lacks a privilege,
# or when the object sits in a catalog not bound to this workspace.
_PERMISSION_PATTERNS = (
    r"\bINSUFFICIENT_PERMISSIONS\b",
    r"\bPERMISSION_DENIED\b",
    r"\bInsufficient privileges\b",
    r"\bdoes not have [A-Z_ ]+ (on|privilege)",
    r"\bis not accessible in current workspace\b",
    r"\bSQLSTATE:?\s*42501\b",
    r"\bUNAUTHORIZED_ACCESS\b",
)

# Error classes for a name that doesn't resolve. Unity Catalog also answers this
# way when the caller can't see the object at all, so callers must not read it
# as "the object certainly doesn't exist".
_NOT_FOUND_PATTERNS = (
    r"\bTABLE_OR_VIEW_NOT_FOUND\b",
    r"\bSCHEMA_NOT_FOUND\b",
    r"\bCATALOG_NOT_FOUND\b",
    r"\bNO_SUCH_CATALOG_EXCEPTION\b",
    r"\bNO_SUCH_SCHEMA_EXCEPTION\b",
    r"\bNO_SUCH_TABLE_EXCEPTION\b",
    r"\bSQLSTATE:?\s*42P01\b",
    r"\bSQLSTATE:?\s*42704\b",
)

_PRIVILEGE_RE = re.compile(r"does not have ([A-Z][A-Z_ ]*?[A-Z]) on (\w+) '([^']+)'")


def classify_sql_error(message: Optional[str]) -> SqlErrorKind:
    """``permission_denied``, ``not_found`` or ``other`` for an error message."""
    text = message or ""
    if any(re.search(p, text, re.IGNORECASE) for p in _PERMISSION_PATTERNS):
        return "permission_denied"
    if any(re.search(p, text, re.IGNORECASE) for p in _NOT_FOUND_PATTERNS):
        return "not_found"
    return "other"


def missing_privilege(message: Optional[str]) -> Optional[str]:
    """The privilege and securable a permission error names, e.g. "USE SCHEMA on schema 'c.s'".

    ``None`` when the message doesn't say. Lets the agent quote what is actually
    missing rather than assume it is SELECT on the table.
    """
    m = _PRIVILEGE_RE.search(message or "")
    if not m:
        return None
    return f"{m.group(1)} on {m.group(2).lower()} '{m.group(3)}'"


__all__ = ["SqlErrorKind", "classify_sql_error", "missing_privilege"]

"""Export and import the Tool Registry's configuration, to move it between environments.

The same pattern as Workflow Studio's bundles (``WorkflowService.export_bundle``): a
versioned, environment-agnostic JSON document with no row ids, matched by name on
import. It differs in two ways because this is configuration, not definitions:

- Tools come from code (or an MCP server's discovery), so an import only updates
  rows that already exist. A tool the target doesn't have is reported as skipped,
  never created, and nothing is ever deleted.
- An import is all-or-nothing: every entry is validated first, and one bad entry
  means nothing is written. ``dry_run`` reports the changes without writing them.

MCP sources travel by name. A source the target lacks is created from the bundle;
an existing one keeps its own server URL, which is usually specific to the
environment, and takes the rest of its settings from the bundle.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.db.tool_registry import (
    IDENTITY_OBO,
    IDENTITY_SP,
    MCP_SOURCE_KINDS,
    TOOL_ORIGIN_MCP,
    McpSourceModel,
    ToolRegistryModel,
)
from app.services.tool_registry_service import SURFACE_FIELDS, _normalize_roles
from app.tools.mcp import SIDE_EFFECT_CLASSES

BUNDLE_FORMAT = "selfservice.tool_registry/v1"

# The admin-set fields of a tool row, in the order they're exported.
TOOL_FIELDS: Tuple[str, ...] = (
    "enabled",
    *SURFACE_FIELDS,
    "allowed_roles",
    "identity_mode",
    "is_mutating",
    "side_effect_class",
    "success_predicate",
)
_BOOL_FIELDS = {"enabled", *SURFACE_FIELDS, "is_mutating"}
SOURCE_FIELDS: Tuple[str, ...] = ("kind", "enabled", "default_identity_mode")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def export_bundle(db: Session) -> Dict[str, Any]:
    """Every tool's configuration and every MCP source, keyed by name."""
    sources = db.query(McpSourceModel).order_by(McpSourceModel.name.asc()).all()
    name_by_id = {s.id: s.name for s in sources}
    rows = (db.query(ToolRegistryModel)
            .order_by(ToolRegistryModel.origin.asc(), ToolRegistryModel.tool_name.asc()).all())
    tools = []
    for r in rows:
        entry: Dict[str, Any] = {"tool_name": r.tool_name, "origin": r.origin}
        if r.origin == TOOL_ORIGIN_MCP:
            entry["source"] = name_by_id.get(r.source_id)
        for f in TOOL_FIELDS:
            value = getattr(r, f, None)
            entry[f] = list(value or []) if f == "allowed_roles" else value
        tools.append(entry)
    return {
        "format": BUNDLE_FORMAT,
        "exported_at": _now(),
        "sources": [
            {"name": s.name, "server_url": s.server_url, **{f: getattr(s, f) for f in SOURCE_FIELDS}}
            for s in sources
        ],
        "tools": tools,
    }


def _label(entry: Dict[str, Any]) -> str:
    name = entry.get("tool_name") or "?"
    return f"{entry['source']}/{name}" if entry.get("origin") == TOOL_ORIGIN_MCP and entry.get("source") else name


def _clean_tool_fields(entry: Dict[str, Any]) -> Dict[str, Any]:
    """The entry's settable fields, validated. Raises ValueError on a bad value."""
    from app.workflows.expr import ExprError, validate as validate_expr

    out: Dict[str, Any] = {}
    for f in TOOL_FIELDS:
        if f not in entry:
            continue
        value = entry[f]
        if f in _BOOL_FIELDS:
            if not isinstance(value, bool):
                raise ValueError(f"{f} must be true or false")
        elif f == "allowed_roles":
            if not isinstance(value, list):
                raise ValueError("allowed_roles must be a list")
            value = _normalize_roles(value)
        elif f == "identity_mode":
            if value not in (IDENTITY_SP, IDENTITY_OBO):
                raise ValueError(f"identity_mode must be '{IDENTITY_SP}' or '{IDENTITY_OBO}'")
        elif f == "side_effect_class":
            if value not in SIDE_EFFECT_CLASSES:
                raise ValueError(f"side_effect_class must be one of {sorted(SIDE_EFFECT_CLASSES)}")
        elif f == "success_predicate":
            if value in (None, "", {}):
                value = None
            else:
                try:
                    validate_expr(value)
                except ExprError as e:
                    raise ValueError(f"invalid success_predicate: {e}")
        out[f] = value
    if out.get("enabled") is False:
        # Same rule as the page's master switch: off clears every surface.
        out.update({k: False for k in SURFACE_FIELDS})
    return out


def _clean_source(entry: Dict[str, Any]) -> Dict[str, Any]:
    if not entry.get("name"):
        raise ValueError("missing name")
    out: Dict[str, Any] = {"name": entry["name"], "server_url": (entry.get("server_url") or "").strip()}
    if "kind" in entry:
        if entry["kind"] not in MCP_SOURCE_KINDS:
            raise ValueError(f"kind must be one of {list(MCP_SOURCE_KINDS)}")
        out["kind"] = entry["kind"]
    if "enabled" in entry:
        if not isinstance(entry["enabled"], bool):
            raise ValueError("enabled must be true or false")
        out["enabled"] = entry["enabled"]
    if "default_identity_mode" in entry:
        if entry["default_identity_mode"] not in (IDENTITY_SP, IDENTITY_OBO):
            raise ValueError(f"default_identity_mode must be '{IDENTITY_SP}' or '{IDENTITY_OBO}'")
        out["default_identity_mode"] = entry["default_identity_mode"]
    return out


def import_bundle(db: Session, bundle: Dict[str, Any], *, dry_run: bool = False,
                  created_by: Optional[str] = None) -> Dict[str, Any]:
    """Apply a bundle's configuration here. Returns what changed (or would, with ``dry_run``)."""
    if not isinstance(bundle, dict) or bundle.get("format") != BUNDLE_FORMAT:
        raise ValueError(f"Unrecognized bundle format (expected {BUNDLE_FORMAT})")
    source_entries = bundle.get("sources") or []
    tool_entries = bundle.get("tools")
    if not isinstance(source_entries, list) or not isinstance(tool_entries, list):
        raise ValueError("Bundle 'sources' and 'tools' must be lists")

    report: Dict[str, Any] = {
        "dry_run": dry_run, "updated": [], "unchanged": 0, "skipped": [],
        "sources_created": [], "sources_updated": [], "errors": [],
    }

    # Validate everything first: one bad entry means nothing is written.
    sources: List[Dict[str, Any]] = []
    for entry in source_entries:
        try:
            sources.append(_clean_source(entry or {}))
        except ValueError as e:
            report["errors"].append({"key": f"source {(entry or {}).get('name') or '?'}", "error": str(e)})
    tools: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for entry in tool_entries:
        entry = entry or {}
        if not entry.get("tool_name"):
            report["errors"].append({"key": None, "error": "missing tool_name"})
            continue
        try:
            tools.append((entry, _clean_tool_fields(entry)))
        except ValueError as e:
            report["errors"].append({"key": _label(entry), "error": str(e)})
    by_name = {s.name: s for s in db.query(McpSourceModel).all()}
    for src in sources:
        if src["name"] not in by_name and not src["server_url"]:
            report["errors"].append({"key": f"source {src['name']}", "error": "a new source needs server_url"})
    if report["errors"]:
        return report

    # Nothing below can fail, so a dry run simply never writes.
    for src in sources:
        existing = by_name.get(src["name"])
        if existing is None:
            row = McpSourceModel(
                id=str(uuid.uuid4()), name=src["name"], server_url=src["server_url"],
                kind=src.get("kind", "managed_functions"), enabled=src.get("enabled", True),
                default_identity_mode=src.get("default_identity_mode", IDENTITY_OBO), created_by=created_by,
            )
            if not dry_run:
                db.add(row)
            by_name[src["name"]] = row
            report["sources_created"].append(src["name"])
            continue
        changed = [f for f in SOURCE_FIELDS if f in src and getattr(existing, f) != src[f]]
        if changed:
            if not dry_run:
                for f in changed:
                    setattr(existing, f, src[f])
            report["sources_updated"].append({"name": src["name"], "fields": changed})

    rows = db.query(ToolRegistryModel).all()
    source_name = {s.id: n for n, s in by_name.items()}
    index = {
        (r.origin == TOOL_ORIGIN_MCP, source_name.get(r.source_id) if r.origin == TOOL_ORIGIN_MCP else None,
         r.tool_name): r
        for r in rows
    }
    for entry, fields in tools:
        is_mcp = entry.get("origin") == TOOL_ORIGIN_MCP
        row = index.get((is_mcp, entry.get("source") if is_mcp else None, entry["tool_name"]))
        if row is None:
            why = ("not discovered here yet: sync its source, then import again" if is_mcp
                   else "this environment doesn't have this tool")
            report["skipped"].append({"tool": _label(entry), "reason": why})
            continue
        changes = []
        for f, value in fields.items():
            current = getattr(row, f, None)
            if f == "allowed_roles":
                current = list(current or [])
            if current != value:
                changes.append({"field": f, "from": current, "to": value})
                if not dry_run:
                    setattr(row, f, value)
        if changes:
            report["updated"].append({"tool": _label(entry), "changes": changes})
        else:
            report["unchanged"] += 1

    if not dry_run:
        db.commit()
    return report

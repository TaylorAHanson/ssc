"""Pure analysis for the self-test: no I/O, so every rule here is unit-tested.

Inputs are plain data read by ``uc`` and the reconciler; outputs are (status, summary,
details) the runner puts on a check.
"""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from app.services.metadata.types import COLUMN_SEPARATOR, ObservedState, PlanOutcome

# Privileges that let a principal set or remove tags or descriptions.
# Privileges that let the principal write tags or descriptions. MODIFY (with SELECT, which is common)
# is enough for table, view and column descriptions; checked live on 2026-12-08.
WRITE_PRIVILEGES = frozenset({"APPLY_TAG", "MANAGE", "MODIFY", "ALL_PRIVILEGES"})
_MAX_LINES = 200


def norm_privilege(value: object) -> str:
    """``APPLY TAG`` / ``apply_tag`` / an SDK enum -> ``APPLY_TAG``."""
    raw = getattr(value, "value", value)
    return re.sub(r"[\s-]+", "_", str(raw or "").strip()).upper()


def matches_any(name: str, patterns: Iterable[str]) -> bool:
    lowered = (name or "").strip().lower()
    return any(fnmatch.fnmatchcase(lowered, p.strip().lower()) for p in patterns if p and p.strip())


def capped(lines: Sequence[str], limit: int = _MAX_LINES) -> List[str]:
    out = list(lines[:limit])
    if len(lines) > limit:
        out.append(f"... and {len(lines) - limit} more (see the evidence in the download).")
    return out


# --- Gates --------------------------------------------------------------------------------


def schema_choices(enforce_patterns: Sequence[str], managed: Callable[[str], bool]) -> List[str]:
    """Enforce entries naming exactly one catalog.schema (no globs) in a managed catalog."""
    out = []
    for entry in enforce_patterns:
        parts = entry.split(".")
        if len(parts) == 2 and all(parts) and not any(ch in entry for ch in "*?[") and managed(parts[0]):
            out.append(entry.lower())
    return out


def scope_findings(
    *, mode: str, blocked_reason: Optional[str], managed_patterns: Sequence[str], enforce_patterns: Sequence[str],
    scope_catalogs: Sequence[str], forbidden: Sequence[str], test_schema: str,
    enforces: Callable[[str], bool], manages: Callable[[str], bool],
) -> Dict[str, Tuple[str, str, List[str]]]:
    """Each scope gate -> (status, summary, details)."""
    out: Dict[str, Tuple[str, str, List[str]]] = {}

    if mode != "enforce":
        out["mode"] = ("fail", f"Reconcile mode is {mode}, so syncing writes nothing and the write test can't run. "
                               "Set it to enforce for the test schema first.", [])
    elif blocked_reason:
        out["mode"] = ("fail", blocked_reason, [])
    else:
        out["mode"] = ("pass", "Reconcile mode is enforce and both scope lists are filled in.", [])

    if not managed_patterns:
        out["catalogs"] = ("fail", "Catalogs to reconcile is blank.", [])
    elif "*" in managed_patterns:
        out["catalogs"] = ("fail", "Catalogs to reconcile is *, so this deployment may write to every catalog in "
                                   "the metastore, production included. List only this environment's catalogs.",
                           [f"Matches {len(scope_catalogs)} visible catalog(s)."])
    else:
        bad = sorted(c for c in scope_catalogs if matches_any(c, forbidden))
        details = [f"Pattern(s): {', '.join(managed_patterns)}",
                   f"Matching catalogs: {', '.join(scope_catalogs) or 'none visible'}"]
        if bad:
            out["catalogs"] = ("fail", f"Catalogs to reconcile includes catalog(s) that must never be written: "
                                       f"{', '.join(bad)}.", details)
        else:
            out["catalogs"] = ("pass", f"This deployment manages {len(scope_catalogs)} catalog(s), none of them "
                                       "forbidden.", details)

    details = [f"Entries: {', '.join(enforce_patterns) or 'none'}"]
    stray = []
    for entry in enforce_patterns:
        catalog_part = entry.split(".", 1)[0]
        if entry == "*":
            continue
        if any(ch in catalog_part for ch in "*?["):
            if not any(fnmatch.fnmatchcase(c, catalog_part) for c in scope_catalogs):
                stray.append(entry)
        elif not manages(catalog_part):
            stray.append(entry)
    if not enforce_patterns:
        out["schemas"] = ("fail", "Enforce only in these schemas is blank, so enforce writes nothing.", details)
    elif "*" in enforce_patterns:
        out["schemas"] = ("warn", "Enforce only in these schemas is *, so enforce writes every schema of every "
                                  "managed catalog and the catalogs' own tags.", details)
    elif stray:
        out["schemas"] = ("warn", f"Some entries name catalogs outside Catalogs to reconcile and never apply: "
                                  f"{', '.join(stray)}.", details)
    else:
        out["schemas"] = ("pass", f"Enforce writes only to {', '.join(enforce_patterns)}.", details)

    catalog = test_schema.split(".", 1)[0]
    if not manages(catalog):
        out["test_schema"] = ("fail", f"{test_schema} isn't in a catalog this deployment manages.", [])
    elif not enforces(test_schema + ".x"):
        out["test_schema"] = ("fail", f"{test_schema} isn't one of the enforced schemas, so the write test would "
                                      "only be reported.", [])
    elif matches_any(catalog, forbidden):
        out["test_schema"] = ("fail", f"{catalog} is one of the catalogs that must never be written.", [])
    else:
        out["test_schema"] = ("pass", f"{test_schema} is managed and enforced.", [])
    return out


@dataclass
class GrantFacts:
    """What the governance service principal holds, as read from Unity Catalog."""

    principal: str
    groups: List[str] = field(default_factory=list)
    # catalog -> effective privileges (inherited from the metastore and groups included)
    catalogs: Dict[str, Set[str]] = field(default_factory=dict)
    catalog_owners: Dict[str, str] = field(default_factory=dict)
    metastore_privileges: Set[str] = field(default_factory=set)
    metastore_owner: Optional[str] = None
    # (catalog, schema, privilege) and (catalog, schema, table, privilege) granted to it or its groups
    schema_grants: List[Tuple[str, str, str]] = field(default_factory=list)
    table_grants: List[Tuple[str, str, str, str]] = field(default_factory=list)
    owned_schemas: List[Tuple[str, str]] = field(default_factory=list)
    owned_tables: List[Tuple[str, str, str]] = field(default_factory=list)
    # catalog.schema -> effective privileges there (catalog and metastore grants inherited)
    schemas: Dict[str, Set[str]] = field(default_factory=dict)
    # Catalogs whose effective grants couldn't be read, with why.
    unreadable: Dict[str, str] = field(default_factory=dict)
    partial: List[str] = field(default_factory=list)


def evaluate_grants(
    facts: GrantFacts, *, manages: Callable[[str], bool], forbidden: Sequence[str], test_catalog: str,
    test_schema: Optional[str] = None, container_descriptions: bool = True,
) -> Dict[str, Tuple[str, str, List[str]]]:
    """``outside`` (writes outside the managed catalogs) and ``inside`` (enough to run in the test catalog)."""
    me = {facts.principal.lower(), *(g.lower() for g in facts.groups)}
    problems: List[str] = []

    if facts.metastore_owner and facts.metastore_owner.lower() in me:
        problems.append(f"It owns the metastore (owner {facts.metastore_owner}): it can change everything.")
    meta_writes = sorted(facts.metastore_privileges & WRITE_PRIVILEGES)
    if meta_writes:
        problems.append(f"It holds {', '.join(meta_writes)} on the metastore, which applies to every catalog.")

    for catalog, privs in sorted(facts.catalogs.items()):
        writes = sorted(privs & WRITE_PRIVILEGES)
        owner = facts.catalog_owners.get(catalog, "")
        owns = bool(owner) and owner.lower() in me
        if not writes and not owns:
            continue
        if manages(catalog) and not matches_any(catalog, forbidden):
            continue
        what = ", ".join(writes + (["ownership"] if owns else []))
        flag = " (a forbidden catalog)" if matches_any(catalog, forbidden) else ""
        problems.append(f"Catalog {catalog}{flag}: {what}.")
    for catalog, schema, priv in sorted(facts.schema_grants):
        if norm_privilege(priv) in WRITE_PRIVILEGES and (not manages(catalog) or matches_any(catalog, forbidden)):
            problems.append(f"Schema {catalog}.{schema}: {norm_privilege(priv)}.")
    for catalog, schema in sorted(facts.owned_schemas):
        if not manages(catalog) or matches_any(catalog, forbidden):
            problems.append(f"Schema {catalog}.{schema}: ownership.")
    for catalog, schema, table, priv in sorted(facts.table_grants):
        if norm_privilege(priv) in WRITE_PRIVILEGES and (not manages(catalog) or matches_any(catalog, forbidden)):
            problems.append(f"Table {catalog}.{schema}.{table}: {norm_privilege(priv)}.")
    for catalog, schema, table in sorted(facts.owned_tables):
        if not manages(catalog) or matches_any(catalog, forbidden):
            problems.append(f"Table {catalog}.{schema}.{table}: ownership.")

    out: Dict[str, Tuple[str, str, List[str]]] = {}
    who = f"{facts.principal}" + (f" (groups: {', '.join(facts.groups)})" if facts.groups else "")
    notes = [f"Unreadable: {c}: {why}" for c, why in sorted(facts.unreadable.items())] + list(facts.partial)
    if problems:
        out["outside"] = ("fail", f"The governance service principal {who} can write tags or descriptions outside "
                                  "this deployment's catalogs. Settings are the first boundary; grants are the one "
                                  "that holds if a setting is wrong. Revoke these, or give this deployment its "
                                  "own principal (if this one also certifies data for OmniGuard elsewhere, that "
                                  "is why it holds them).", capped(problems) + notes)
    elif facts.unreadable:
        out["outside"] = ("warn", f"No write grant outside the managed catalogs was found for {who}, but some "
                                  "catalogs' grants couldn't be read.", notes)
    else:
        out["outside"] = ("pass", f"The governance service principal {who} holds no tag or description write "
                                  f"privilege outside the managed catalogs ({len(facts.catalogs)} catalog(s) "
                                  "checked).", notes)

    catalog_privs = facts.catalogs.get(test_catalog, set())
    owner = facts.catalog_owners.get(test_catalog, "")
    owns = bool(owner) and owner.lower() in me
    where = test_schema if test_schema and test_schema in facts.schemas else test_catalog
    privs = facts.schemas.get(where, catalog_privs) | catalog_privs
    owns = owns or (test_schema is not None and any(
        (c, s) == tuple(test_schema.split(".", 1)) for c, s in facts.owned_schemas))
    missing = []
    if not ({"APPLY_TAG", "ALL_PRIVILEGES"} & privs) and not owns:
        missing.append("APPLY TAG")
    # Table, view and column descriptions (COMMENT ON TABLE / COLUMN) need SELECT and MODIFY; a schema's or
    # catalog's own description needs MANAGE, which only warns since most deployments describe relations.
    if not ({"SELECT", "ALL_PRIVILEGES"} & privs) and not owns:
        missing.append("SELECT (Unity Catalog refuses a table, view or column description without it)")
    if not ({"MODIFY", "ALL_PRIVILEGES"} & privs) and not owns:
        missing.append("MODIFY (Unity Catalog refuses a table, view or column description without it; it also "
                       "allows writing data)")
    no_manage = container_descriptions and not ({"MANAGE", "ALL_PRIVILEGES"} & privs) and not owns
    if not ({"USE_CATALOG", "ALL_PRIVILEGES"} & catalog_privs) and not owns:
        missing.append("USE CATALOG")
    if test_schema and test_schema in facts.schemas and not ({"USE_SCHEMA", "ALL_PRIVILEGES"} & privs) and not owns:
        missing.append("USE SCHEMA")
    held = ", ".join(sorted(privs)) or "nothing"
    if missing:
        out["inside"] = ("fail", f"On {where} the service principal lacks {', '.join(missing)}, so the write test "
                                 "(and enforcement) would fail there. Grant them on the enforced schema, not more.",
                         [f"Effective on {where}: {held}"])
    elif no_manage:
        out["inside"] = ("warn", f"On {where} the service principal can sync tags and the descriptions of tables, "
                                 "views and columns. Without MANAGE (or ownership) it can't change the description "
                                 "of the schema or catalog itself, so those would fail if you set them here. Grant MANAGE, or turn off "
                                 "Manage catalog and schema descriptions under Admin → Settings → Metadata Manager.",
                         [f"Effective on {where}: {held}"])
    else:
        out["inside"] = ("pass", f"On {where} the service principal holds what enforcement needs.",
                         [f"Effective on {where}: {held}"])
    return out


# --- Blast radius -------------------------------------------------------------------------


@dataclass
class Change:
    fqn_key: str
    kind: str  # remove | overwrite | add
    what: str  # "tag pii", "description"
    before: Optional[str] = None
    after: Optional[str] = None
    status: str = "planned"

    def line(self) -> str:
        name = display_key(self.fqn_key)
        if self.kind == "remove":
            shown = "" if self.before is None else f" (now {self.before!r})"
            return f"{name}: remove {self.what}{shown}"
        if self.kind == "overwrite":
            return f"{name}: change {self.what} from {self.before!r} to {self.after!r}"
        return f"{name}: add {self.what}" + ("" if self.after is None else f" = {self.after!r}")


def display_key(fqn_key: str) -> str:
    relation, _, column = fqn_key.partition(COLUMN_SEPARATOR)
    return f"{relation}.{column}" if column else relation


def classify(outcomes: Sequence[PlanOutcome], observed: Mapping[str, ObservedState]) -> List[Change]:
    """Every tag and description a plan would remove, overwrite or add, against what UC has now."""
    out: List[Change] = []
    for o in outcomes:
        obs = observed.get(o.fqn_key)
        now_tags = dict(obs.tags) if obs is not None else {}
        if o.operation == "unset":
            for key in o.keys:
                out.append(Change(o.fqn_key, "remove", f"tag {key}", before=now_tags.get(key), status=o.status))
        elif o.operation == "set":
            for key, value in o.tags.items():
                if key in o.blanks:
                    out.append(Change(o.fqn_key, "remove", f"the value of tag {key}", before=now_tags.get(key),
                                      status=o.status))
                elif key in now_tags and now_tags[key] != value:
                    out.append(Change(o.fqn_key, "overwrite", f"tag {key}", before=now_tags[key], after=value,
                                      status=o.status))
                elif key not in now_tags:
                    out.append(Change(o.fqn_key, "add", f"tag {key}", after=value, status=o.status))
        elif o.operation == "comment":
            before = obs.comment if obs is not None else None
            after = o.comment if o.comment not in ("",) else None
            if after is None and before:
                out.append(Change(o.fqn_key, "remove", "description", before=_short(before), status=o.status))
            elif after is not None and before and before != after:
                out.append(Change(o.fqn_key, "overwrite", "description", before=_short(before), after=_short(after),
                                  status=o.status))
            elif after is not None and not before:
                out.append(Change(o.fqn_key, "add", "description", after=_short(after), status=o.status))
    return out


def _short(text: Optional[str], limit: int = 80) -> Optional[str]:
    if text is None:
        return None
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def scope_violations(
    outcomes: Sequence[PlanOutcome], *, enforces: Callable[[str], bool], manages: Callable[[str], bool],
) -> List[str]:
    """Statements that would be written (or were) although they're outside the enforced or managed scope."""
    bad = []
    for o in outcomes:
        catalog = o.fqn_key.split(".", 1)[0]
        writes = o.status in ("planned", "applied", "failed", "noop")
        if writes and (not manages(catalog) or not enforces(o.fqn_key)):
            bad.append(f"{display_key(o.fqn_key)}: {o.operation} marked {o.status} — {o.sql[:200]}")
    return bad


# --- Snapshots ----------------------------------------------------------------------------

State = Dict[str, object]  # {"tags": {k: v}, "comment": str|None}


def diff_snapshots(before: Mapping[str, State], after: Mapping[str, State], *, ignore_prefix: str = "") -> List[str]:
    """Lines describing what changed between two direct reads of a schema."""
    lines: List[str] = []
    for key in sorted(set(before) | set(after)):
        if ignore_prefix and (key == ignore_prefix or key.startswith(ignore_prefix + COLUMN_SEPARATOR)):
            continue
        b, a = before.get(key), after.get(key)
        name = display_key(key)
        if b is None:
            lines.append(f"{name}: appeared")
            continue
        if a is None:
            lines.append(f"{name}: disappeared")
            continue
        bt: Dict = dict(b.get("tags") or {})  # type: ignore[arg-type]
        at: Dict = dict(a.get("tags") or {})  # type: ignore[arg-type]
        for k in sorted(set(bt) | set(at)):
            if k not in at:
                lines.append(f"{name}: tag {k} removed (was {bt[k]!r})")
            elif k not in bt:
                lines.append(f"{name}: tag {k} added ({at[k]!r})")
            elif bt[k] != at[k]:
                lines.append(f"{name}: tag {k} changed {bt[k]!r} -> {at[k]!r}")
        if (b.get("comment") or None) != (a.get("comment") or None):
            lines.append(f"{name}: description changed")
    return lines


# --- Statements the service principal ran ---------------------------------------------------

_READ_PREFIXES = ("SELECT", "WITH", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "USE", "SET STATEMENT_TIMEOUT",
                  "VALUES", "LIST")
# `a`.`b`.`c` or a.b.c right after the statement verb's object keyword.
_TARGET = re.compile(
    r"\b(?:TABLE|VIEW|SCHEMA|CATALOG|DATABASE|ON\s+(?:TABLE|VIEW|SCHEMA|CATALOG|COLUMN|DATABASE)?)\s+"
    r"(?:IF\s+(?:NOT\s+)?EXISTS\s+)?((?:`[^`]+`|[\w$]+)(?:\s*\.\s*(?:`[^`]+`|[\w$]+)){0,3})",
    re.IGNORECASE,
)
_PART = re.compile(r"`([^`]+)`|([\w$]+)")
_KEY_BEFORE_EQUALS = re.compile(r"'((?:[^'\\]|\\.)+)'\s*=")
_QUOTED = re.compile(r"'((?:[^'\\]|\\.)+)'")


def is_write(sql: str) -> bool:
    head = re.sub(r"^(\s|--[^\n]*\n|/\*.*?\*/)+", "", sql or "", flags=re.DOTALL).upper()
    return bool(head) and not head.startswith(_READ_PREFIXES)


def target_of(sql: str) -> Optional[List[str]]:
    """The object a write statement names, as lowercased name parts, or None when it can't be told."""
    found = _TARGET.search(sql or "")
    if not found:
        return None
    parts = [(quoted or bare).strip().lower() for quoted, bare in _PART.findall(found.group(1))]
    return [p for p in parts if p] or None


def tag_keys_in(sql: str) -> Set[str]:
    """Tag keys a SET TAGS / UNSET TAGS statement names (empty for anything else)."""
    upper = (sql or "").upper()
    if "UNSET TAG" in upper:
        tail = sql[upper.index("UNSET TAG"):]
        return {k.lower() for k in _QUOTED.findall(tail)}
    if "SET TAG" in upper:
        return {k.lower() for k in _KEY_BEFORE_EQUALS.findall(sql)}
    return set()


def normalize_sql(sql: str) -> str:
    return " ".join((sql or "").split()).lower()


@dataclass
class StatementVerdict:
    sql: str
    when: str
    target: Optional[str]
    verdict: str  # in_scope | outside | unknown | exempt
    recorded: bool


def judge_statements(
    rows: Sequence[Tuple[str, str]], *, recorded: Set[str], enforces: Callable[[str], bool],
    manages: Callable[[str], bool], exempt_keys: Sequence[str],
) -> List[StatementVerdict]:
    """Each write the principal ran (``(start_time, statement_text)``) judged against the enforced scope."""
    out: List[StatementVerdict] = []
    exempt = {k.lower() for k in exempt_keys}
    for when, sql in rows:
        if not is_write(sql):
            continue
        parts = target_of(sql)
        is_recorded = normalize_sql(sql) in recorded
        if parts is None or len(parts) < 1:
            out.append(StatementVerdict(sql, when, None, "unknown", is_recorded))
            continue
        name = ".".join(parts[:3])
        keys_in_sql = tag_keys_in(sql)
        if exempt and keys_in_sql and keys_in_sql <= exempt:
            out.append(StatementVerdict(sql, when, name, "exempt", is_recorded))
            continue
        fqn = ".".join(parts[:3]) + (".x" if len(parts) == 2 else "")
        ok = manages(parts[0]) and len(parts) >= 2 and enforces(fqn)
        out.append(StatementVerdict(sql, when, name, "in_scope" if ok else "outside", is_recorded))
    return out

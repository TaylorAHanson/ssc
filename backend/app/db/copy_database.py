"""Copy every row of the app's Postgres schema from one database to another.

Used to move an environment onto a new Lakebase project (for example one created
after customer-managed keys were turned on, since an existing project can't be
converted in place). The CLI wrapper is ``backend/scripts/migrate_lakebase.py``;
this module holds the database logic so it can be tested against a local Postgres.

It copies **rows only**, never schema. The target's tables must already exist,
created by the app itself on its first boot against the new database. That keeps
every table owned by the app's own Postgres role: in Lakebase no other role can
transfer ownership to it, and the app needs to own its tables to run its startup
migrations (``ALTER TABLE``, ``CREATE INDEX``) on later deploys.

How a copy runs:

* :func:`build_plan` compares the two schemas and counts rows. It reports
  blocking problems (a table or column that exists only in the source, so its
  data would be lost; a required target column the source can't fill; a foreign
  key cycle) and orders the tables so parents load before children.
* :func:`execute_plan` empties the target's copied tables (the rows the app
  seeded on first boot) and streams each table across with ``COPY``, all in ONE
  target transaction: if anything fails, the target is left exactly as it was.
  The source is read in a single repeatable-read, read-only snapshot. Sequences
  are then moved past the highest copied id.
* :func:`verify` compares per-table row counts afterwards.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from psycopg import Connection, errors, sql

logger = logging.getLogger(__name__)


@dataclass
class Column:
    name: str
    type: str
    not_null: bool
    has_default: bool


@dataclass
class TablePlan:
    name: str
    columns: List[str]
    source_rows: int
    target_rows: int
    target_only_columns: List[str] = field(default_factory=list)


@dataclass
class MigrationPlan:
    schema: str
    tables: List[TablePlan]
    source_only_tables: List[str]
    target_only_tables: List[str]
    skipped_tables: List[str]
    problems: List[str]
    warnings: List[str]

    @property
    def ok(self) -> bool:
        return not self.problems


# ---------------------------------------------------------------- introspection

def list_tables(conn: Connection, schema: str) -> List[str]:
    """Ordinary and partitioned tables in ``schema`` (partitions are copied via their parent)."""
    rows = conn.execute(
        """
        SELECT c.relname
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relkind IN ('r', 'p') AND NOT c.relispartition
        ORDER BY c.relname
        """,
        (schema,),
    ).fetchall()
    return [r[0] for r in rows]


def list_columns(conn: Connection, schema: str, table: str) -> List[Column]:
    """Writable columns in table order. Generated columns are left out: Postgres computes them."""
    rows = conn.execute(
        """
        SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
               (a.atthasdef OR a.attidentity <> '')
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = %s
          AND a.attnum > 0 AND NOT a.attisdropped AND a.attgenerated = ''
        ORDER BY a.attnum
        """,
        (schema, table),
    ).fetchall()
    return [Column(name=r[0], type=r[1], not_null=r[2], has_default=r[3]) for r in rows]


def count_rows(conn: Connection, schema: str, table: str) -> int:
    return conn.execute(
        sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, table))
    ).fetchone()[0]


def foreign_keys(conn: Connection, schema: str) -> List[Tuple[str, str]]:
    """``(child, parent)`` pairs for foreign keys between tables in ``schema``."""
    rows = conn.execute(
        """
        SELECT ch.relname, pa.relname
        FROM pg_constraint k
        JOIN pg_class ch ON ch.oid = k.conrelid
        JOIN pg_class pa ON pa.oid = k.confrelid
        JOIN pg_namespace chn ON chn.oid = ch.relnamespace
        JOIN pg_namespace pan ON pan.oid = pa.relnamespace
        WHERE k.contype = 'f' AND chn.nspname = %s AND pan.nspname = %s
        """,
        (schema, schema),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def load_order(tables: Iterable[str], fks: Iterable[Tuple[str, str]]) -> List[str]:
    """Tables ordered so every parent loads before its children (alphabetical among equals).

    Self-references are ignored (``COPY`` checks them at the end of the statement).
    Raises ``ValueError`` naming the tables in a cycle.
    """
    names = set(tables)
    parents: Dict[str, Set[str]] = {t: set() for t in names}
    for child, parent in fks:
        if child in names and parent in names and child != parent:
            parents[child].add(parent)
    order: List[str] = []
    ready = sorted(t for t, p in parents.items() if not p)
    while ready:
        t = ready.pop(0)
        order.append(t)
        for child in sorted(names):
            if t in parents[child]:
                parents[child].discard(t)
                if not parents[child] and child not in order and child not in ready:
                    ready.append(child)
        ready.sort()
    if len(order) != len(names):
        stuck = sorted(names - set(order))
        raise ValueError(f"foreign keys form a cycle between: {', '.join(stuck)}")
    return order


def schema_exists(conn: Connection, schema: str) -> bool:
    return conn.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,)).fetchone() is not None


# ---------------------------------------------------------------- plan

def build_plan(
    source: Connection,
    target: Connection,
    schema: str,
    *,
    skip_tables: Sequence[str] = (),
    allow_dropped_columns: bool = False,
) -> MigrationPlan:
    """Compare the two schemas and decide what to copy. Reads only; writes nothing."""
    problems: List[str] = []
    warnings: List[str] = []
    skip = set(skip_tables)

    for label, conn in (("source", source), ("target", target)):
        if not schema_exists(conn, schema):
            problems.append(
                f"The {label} database has no '{schema}' schema."
                + (" Start the app once against the new database so it creates its tables, then stop it."
                   if label == "target" else "")
            )
    if problems:
        return MigrationPlan(schema, [], [], [], sorted(skip), problems, warnings)

    src_tables = set(list_tables(source, schema))
    dst_tables = set(list_tables(target, schema))
    unknown_skips = sorted(skip - src_tables - dst_tables)
    if unknown_skips:
        problems.append(f"--skip-table names tables that don't exist: {', '.join(unknown_skips)}")

    source_only = sorted(src_tables - dst_tables - skip)
    target_only = sorted(dst_tables - src_tables - skip)
    if source_only:
        problems.append(
            "Tables exist in the source but not the target, so their rows would be lost: "
            f"{', '.join(source_only)}. Start the app once against the new database (on the same code "
            "version as the source) so it creates them, or pass --skip-table for each one you mean to drop."
        )
    if target_only:
        warnings.append(
            f"Tables only in the target are left as they are (not emptied): {', '.join(target_only)}"
        )

    to_copy = sorted((src_tables & dst_tables) - skip)
    fks = foreign_keys(target, schema)
    for child, parent in fks:
        if parent in to_copy and child not in to_copy and child != parent:
            problems.append(
                f"Target table '{child}' (not copied) has a foreign key to '{parent}', which is emptied "
                "before the copy. Copy it too, or empty it first."
            )
    try:
        ordered = load_order(to_copy, fks)
    except ValueError as e:
        problems.append(f"Can't order the copy: {e}.")
        ordered = to_copy

    plans: List[TablePlan] = []
    for t in ordered:
        src_cols = list_columns(source, schema, t)
        dst_cols = list_columns(target, schema, t)
        src_by = {c.name: c for c in src_cols}
        dst_by = {c.name: c for c in dst_cols}
        dropped = [c.name for c in src_cols if c.name not in dst_by]
        if dropped:
            msg = f"{t}: columns only in the source would be lost: {', '.join(dropped)}"
            (warnings if allow_dropped_columns else problems).append(
                msg if allow_dropped_columns else msg + " (pass --allow-dropped-columns to accept)"
            )
        extra = [c for c in dst_cols if c.name not in src_by]
        required = [c.name for c in extra if c.not_null and not c.has_default]
        if required:
            problems.append(
                f"{t}: required target columns have no source value and no default: {', '.join(required)}"
            )
        for c in dst_cols:
            s = src_by.get(c.name)
            if s is not None and s.type != c.type:
                warnings.append(f"{t}.{c.name}: type differs (source {s.type}, target {c.type})")
        plans.append(
            TablePlan(
                name=t,
                columns=[c.name for c in dst_cols if c.name in src_by],
                source_rows=count_rows(source, schema, t),
                target_rows=count_rows(target, schema, t),
                target_only_columns=[c.name for c in extra],
            )
        )

    # Leaving the source and target outside a transaction keeps execute_plan's
    # snapshot (source) and its single transaction (target) clean.
    source.rollback()
    target.rollback()
    return MigrationPlan(schema, plans, source_only, target_only, sorted(skip), problems, warnings)


# ---------------------------------------------------------------- execute

def _qualified(schema: str, table: str) -> sql.Composed:
    return sql.Identifier(schema, table)


def _column_list(cols: Sequence[str]) -> sql.Composed:
    return sql.SQL(", ").join(sql.Identifier(c) for c in cols)


def _empty_target(target: Connection, schema: str, tables: Sequence[TablePlan]) -> None:
    """Remove the target's existing rows. TRUNCATE when allowed, else DELETE child-first."""
    names = sql.SQL(", ").join(_qualified(schema, t.name) for t in tables)
    try:
        with target.transaction():  # savepoint: a refused TRUNCATE mustn't abort the copy
            target.execute(sql.SQL("TRUNCATE {}").format(names))
    except errors.InsufficientPrivilege:
        logger.info("TRUNCATE not permitted on the target; deleting rows instead")
        for t in reversed(tables):
            target.execute(sql.SQL("DELETE FROM {}").format(_qualified(schema, t.name)))


def _copy_table(source: Connection, target: Connection, schema: str, plan: TablePlan) -> None:
    qname = _qualified(schema, plan.name)
    cols = _column_list(plan.columns)
    out_sql = sql.SQL("COPY {} ({}) TO STDOUT").format(qname, cols)
    in_sql = sql.SQL("COPY {} ({}) FROM STDIN").format(qname, cols)
    with source.cursor() as sc, target.cursor() as tc:
        with sc.copy(out_sql) as out, tc.copy(in_sql) as inp:
            for chunk in out:
                inp.write(chunk)


def _reset_sequences(target: Connection, schema: str, tables: Sequence[TablePlan]) -> int:
    """Move each column-owned sequence (serial / identity) past the highest copied value."""
    copied = {t.name for t in tables}
    rows = target.execute(
        """
        SELECT s.oid::regclass::text, c.relname, a.attname
        FROM pg_class s
        JOIN pg_depend d ON d.objid = s.oid AND d.classid = 'pg_class'::regclass
             AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i')
        JOIN pg_class c ON c.oid = d.refobjid
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = d.refobjsubid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE s.relkind = 'S' AND n.nspname = %s
        """,
        (schema,),
    ).fetchall()
    count = 0
    for seq, table, column in rows:
        if table not in copied:
            continue
        target.execute(
            sql.SQL("SELECT setval(%s, COALESCE((SELECT max({}) FROM {}), 0) + 1, false)").format(
                sql.Identifier(column), _qualified(schema, table)
            ),
            (seq,),
        )
        count += 1
    return count


def execute_plan(
    source: Connection,
    target: Connection,
    plan: MigrationPlan,
    progress: Optional[Callable[[str], None]] = None,
) -> None:
    """Replace the target's rows with the source's, atomically. Raises if the plan has problems."""
    if not plan.ok:
        raise ValueError("The migration plan has problems; fix them before executing.")
    say = progress or (lambda m: logger.info(m))
    schema = plan.schema
    for conn in (source, target):
        conn.rollback()
        conn.autocommit = False

    # One consistent snapshot of the source, even if something still writes to it.
    source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    source.execute("SET LOCAL statement_timeout = 0")
    try:
        with target.transaction():
            target.execute("SET LOCAL statement_timeout = 0")
            say(f"Emptying {len(plan.tables)} target table(s)")
            _empty_target(target, schema, plan.tables)
            for i, t in enumerate(plan.tables, 1):
                say(f"[{i}/{len(plan.tables)}] {t.name}: copying {t.source_rows} row(s)")
                _copy_table(source, target, schema, t)
            n = _reset_sequences(target, schema, plan.tables)
            say(f"Reset {n} sequence(s); committing")
    finally:
        source.rollback()


def verify(source: Connection, target: Connection, plan: MigrationPlan) -> List[Tuple[str, int, int]]:
    """``(table, source_rows, target_rows)`` for every copied table whose counts differ."""
    mismatches = []
    for t in plan.tables:
        s = count_rows(source, plan.schema, t.name)
        d = count_rows(target, plan.schema, t.name)
        if s != d:
            mismatches.append((t.name, s, d))
    source.rollback()
    target.rollback()
    return mismatches

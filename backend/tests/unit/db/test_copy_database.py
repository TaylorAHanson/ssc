"""The Lakebase data migration (app/db/copy_database.py) against a real bundled Postgres.

Skipped where ``pixeltable-pgserver`` (backend/requirements-dev.txt) isn't installed.
"""
import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.conninfo import make_conninfo  # noqa: E402

from app.db.copy_database import build_plan, execute_plan, load_order, verify  # noqa: E402

SCHEMA = "selfservice"

# Shared by source and target. ``a_child`` sorts before its parent ``z_parent``,
# so a correct copy has to follow the foreign key, not the alphabet.
BASE_DDL = f"""
CREATE SCHEMA {SCHEMA};
CREATE TABLE {SCHEMA}.z_parent (
    id serial PRIMARY KEY,
    name text NOT NULL,
    meta jsonb,
    tags text[],
    blob bytea,
    created_at timestamptz DEFAULT now(),
    name_upper text GENERATED ALWAYS AS (upper(name)) STORED
);
CREATE TABLE {SCHEMA}.a_child (
    id serial PRIMARY KEY,
    parent_id integer NOT NULL REFERENCES {SCHEMA}.z_parent(id),
    sibling_id integer REFERENCES {SCHEMA}.a_child(id),
    note text
);
"""


@pytest.fixture(scope="module")
def pg_server(tmp_path_factory):
    pgserver = pytest.importorskip("pixeltable_pgserver")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata_copy"), cleanup_mode="delete")
    yield server


_counter = {"n": 0}


@pytest.fixture
def dbs(pg_server):
    """A fresh (source, target) pair of databases with the base schema in both."""
    _counter["n"] += 1
    n = _counter["n"]
    uri = pg_server.get_uri()
    with psycopg.connect(uri, autocommit=True) as admin:
        for name in (f"src{n}", f"dst{n}"):
            admin.execute(f"DROP DATABASE IF EXISTS {name}")
            admin.execute(f"CREATE DATABASE {name}")
    src = psycopg.connect(make_conninfo(uri, dbname=f"src{n}"))
    dst = psycopg.connect(make_conninfo(uri, dbname=f"dst{n}"))
    for conn in (src, dst):
        conn.execute(BASE_DDL)
        conn.commit()
    yield src, dst
    src.close()
    dst.close()


def _seed_source(src):
    src.execute(
        f"""INSERT INTO {SCHEMA}.z_parent (name, meta, tags, blob) VALUES
            ('alpha', '{{"k": [1, 2]}}', ARRAY['x', 'y,z'], '\\x00ff'),
            ('beta "quoted"', NULL, NULL, NULL),
            (E'multi\\nline\\ttab', '{{}}', ARRAY[]::text[], '\\x')"""
    )
    src.execute(f"INSERT INTO {SCHEMA}.a_child (parent_id, note) VALUES (1, 'first'), (3, NULL)")
    src.execute(f"INSERT INTO {SCHEMA}.a_child (parent_id, sibling_id, note) VALUES (2, 1, 'points at 1')")
    src.commit()


def _seed_target_like_first_boot(dst):
    # What the app writes on its first boot: rows the migration must replace.
    dst.execute(f"INSERT INTO {SCHEMA}.z_parent (name) VALUES ('seeded-1'), ('seeded-2')")
    dst.execute(f"INSERT INTO {SCHEMA}.a_child (parent_id, note) VALUES (1, 'seeded')")
    dst.commit()


def _rows(conn, sql):
    rows = conn.execute(sql).fetchall()
    conn.rollback()
    return rows


def test_load_order_parents_first_and_cycles_rejected():
    assert load_order(["a_child", "z_parent"], [("a_child", "z_parent"), ("a_child", "a_child")]) == [
        "z_parent",
        "a_child",
    ]
    with pytest.raises(ValueError, match="cycle"):
        load_order(["a", "b"], [("a", "b"), ("b", "a")])


def test_copy_replaces_target_rows_and_keeps_everything_exact(dbs):
    src, dst = dbs
    _seed_source(src)
    _seed_target_like_first_boot(dst)
    # A table only the target has (newer code): left alone, not emptied.
    dst.execute(f"CREATE TABLE {SCHEMA}.only_new (id int PRIMARY KEY)")
    dst.execute(f"INSERT INTO {SCHEMA}.only_new VALUES (7)")
    dst.commit()

    plan = build_plan(src, dst, SCHEMA)
    assert plan.ok, plan.problems
    assert [t.name for t in plan.tables] == ["z_parent", "a_child"]
    assert plan.target_only_tables == ["only_new"]
    parent = plan.tables[0]
    assert "name_upper" not in parent.columns  # generated: Postgres recomputes it
    assert (parent.source_rows, parent.target_rows) == (3, 2)

    execute_plan(src, dst, plan)
    assert verify(src, dst, plan) == []

    query = f"SELECT id, name, meta, tags, blob, created_at, name_upper FROM {SCHEMA}.z_parent ORDER BY id"
    assert _rows(dst, query) == _rows(src, query)
    child_q = f"SELECT id, parent_id, sibling_id, note FROM {SCHEMA}.a_child ORDER BY id"
    assert _rows(dst, child_q) == _rows(src, child_q)
    assert _rows(dst, f"SELECT id FROM {SCHEMA}.only_new") == [(7,)]

    # Sequences moved past the copied ids: the app's next insert doesn't collide.
    dst.execute(f"INSERT INTO {SCHEMA}.z_parent (name) VALUES ('after')")
    dst.commit()
    assert _rows(dst, f"SELECT id FROM {SCHEMA}.z_parent WHERE name = 'after'") == [(4,)]


def test_source_only_table_blocks_until_skipped(dbs):
    src, dst = dbs
    src.execute(f"CREATE TABLE {SCHEMA}.legacy (id int)")
    src.commit()

    plan = build_plan(src, dst, SCHEMA)
    assert not plan.ok
    assert any("legacy" in p for p in plan.problems)
    with pytest.raises(ValueError):
        execute_plan(src, dst, plan)

    plan = build_plan(src, dst, SCHEMA, skip_tables=["legacy"])
    assert plan.ok, plan.problems
    assert plan.skipped_tables == ["legacy"]

    assert not build_plan(src, dst, SCHEMA, skip_tables=["legacy", "nope"]).ok


def test_source_only_column_blocks_unless_allowed(dbs):
    src, dst = dbs
    src.execute(f"ALTER TABLE {SCHEMA}.a_child ADD COLUMN old_col text")
    src.commit()

    plan = build_plan(src, dst, SCHEMA)
    assert any("old_col" in p for p in plan.problems)

    plan = build_plan(src, dst, SCHEMA, allow_dropped_columns=True)
    assert plan.ok, plan.problems
    assert any("old_col" in w for w in plan.warnings)


def test_required_target_only_column_blocks(dbs):
    src, dst = dbs
    dst.execute(f"ALTER TABLE {SCHEMA}.a_child ADD COLUMN must_have text NOT NULL")
    dst.execute(f"ALTER TABLE {SCHEMA}.a_child ADD COLUMN optional text DEFAULT 'x'")
    dst.commit()

    plan = build_plan(src, dst, SCHEMA)
    assert any("must_have" in p for p in plan.problems)
    assert not any("optional" in p for p in plan.problems)


def test_missing_target_schema_says_to_boot_the_app(dbs):
    src, dst = dbs
    dst.execute(f"DROP SCHEMA {SCHEMA} CASCADE")
    dst.commit()
    plan = build_plan(src, dst, SCHEMA)
    assert not plan.ok
    assert "Start the app once" in plan.problems[0]


def test_failed_copy_leaves_target_untouched(dbs):
    src, dst = dbs
    _seed_source(src)
    _seed_target_like_first_boot(dst)
    # Same column, incompatible type: COPY fails on the second table.
    dst.execute(f"ALTER TABLE {SCHEMA}.a_child ALTER COLUMN note TYPE integer USING NULL")
    dst.commit()

    plan = build_plan(src, dst, SCHEMA)
    assert plan.ok, plan.problems
    assert any("a_child.note" in w for w in plan.warnings)

    before = _rows(dst, f"SELECT id, name FROM {SCHEMA}.z_parent ORDER BY id")
    with pytest.raises(psycopg.Error):
        execute_plan(src, dst, plan)
    dst.rollback()
    assert _rows(dst, f"SELECT id, name FROM {SCHEMA}.z_parent ORDER BY id") == before
    assert _rows(dst, f"SELECT count(*) FROM {SCHEMA}.a_child") == [(1,)]

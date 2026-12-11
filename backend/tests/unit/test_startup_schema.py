"""Startup schema setup: retried with backoff, and a final failure is reported instead of buried."""
import asyncio

import pytest

import app.main as main
from app.core.config import settings


@pytest.fixture
def no_sleep(monkeypatch):
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(main.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(settings, "DB_STARTUP_ATTEMPTS", 4)
    monkeypatch.setattr(settings, "DB_STARTUP_RETRY_SECONDS", 2.0)
    return waits


def test_a_database_that_comes_up_late_is_set_up_after_retries(monkeypatch, no_sleep):
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("not accepting connections yet")

    monkeypatch.setattr(main, "_prepare_schema", flaky)

    assert asyncio.run(main._prepare_schema_with_retries()) is None
    assert len(calls) == 3 and no_sleep == [2.0, 4.0]


def test_the_last_error_is_returned_after_every_attempt_fails(monkeypatch, no_sleep):
    def broken():
        raise PermissionError("permission denied for schema selfservice")

    diagnosed = []
    monkeypatch.setattr(main, "_prepare_schema", broken)
    monkeypatch.setattr(main, "_log_db_diagnosis", lambda: diagnosed.append(1))

    error = asyncio.run(main._prepare_schema_with_retries())

    assert isinstance(error, PermissionError)
    assert no_sleep == [2.0, 4.0, 8.0] and diagnosed == [1]


def test_health_reports_a_failed_schema_setup(monkeypatch):
    monkeypatch.setattr(main, "_db_setup_error", "PermissionError: permission denied for schema selfservice")

    out = asyncio.run(main.health())

    assert out["status"] == "degraded"
    assert "permission denied" in out["database_error"]


def test_the_diagnosis_query_runs_on_postgres_and_logs_one_line(tmp_path, monkeypatch, caplog):
    pgserver = pytest.importorskip("pixeltable_pgserver")
    from sqlalchemy import create_engine
    import app.db.session as session

    server = pgserver.get_server(tmp_path / "pg", cleanup_mode="delete")
    try:
        engine = create_engine(server.get_uri())
        monkeypatch.setattr(session, "get_engine", lambda: engine)
        monkeypatch.setattr(session, "get_db_schema", lambda: "selfservice")
        with caplog.at_level("ERROR", logger="app.main"):
            main._log_db_diagnosis()
        line = next(r.getMessage() for r in caplog.records if "Database diagnosis" in r.getMessage())
        assert "schema=selfservice" in line and "can_create_schemas=True" in line and "schema_exists=False" in line
        engine.dispose()
    finally:
        server.cleanup()


# --- Login identity and schema owner (real Postgres) ------------------------------------


@pytest.fixture(scope="module")
def pg(tmp_path_factory):
    pgserver = pytest.importorskip("pixeltable_pgserver")
    server = pgserver.get_server(tmp_path_factory.mktemp("pg"), cleanup_mode="delete")
    yield server
    server.cleanup()


@pytest.fixture
def pg_admin(pg):
    from sqlalchemy import create_engine, text

    engine = create_engine(pg.get_uri(), isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS selfservice CASCADE"))
        for role in ("app_sp", "ci_sp"):
            if not conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar():
                conn.execute(text(f"CREATE ROLE {role} LOGIN"))
        conn.execute(text("GRANT CREATE ON DATABASE postgres TO app_sp, ci_sp"))
    yield engine
    with engine.connect() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS selfservice CASCADE"))
    engine.dispose()


def _engine_as(pg, role):
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    return create_engine(make_url(pg.get_uri()).set(username=role))


@pytest.fixture
def in_app(monkeypatch):
    """Running as a Databricks App whose service principal is app_sp."""
    import app.db.session as session

    monkeypatch.setenv("DATABRICKS_APP_NAME", "edh-test")
    monkeypatch.setenv("DATABRICKS_CLIENT_ID", "app_sp")
    monkeypatch.delenv("DB_IDENTITY_CHECK", raising=False)
    monkeypatch.setattr(settings, "DATABASE_URL", "", raising=False)
    monkeypatch.setattr(settings, "DATABASE_PASSWORD", "", raising=False)
    monkeypatch.setattr(session, "get_db_schema", lambda: "selfservice")
    monkeypatch.setattr(session, "_identity_mismatch_logged", False)


def _schema_owner(admin):
    from sqlalchemy import text

    with admin.connect() as conn:
        return conn.execute(text("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'selfservice'")).scalar()


def test_a_first_boot_under_another_login_creates_nothing(pg, pg_admin, in_app):
    import app.db.session as session

    engine = _engine_as(pg, "ci_sp")
    with engine.connect() as conn:
        session.ensure_schema(conn.connection.dbapi_connection, "selfservice")
    with pytest.raises(main._SetupRefused, match="Logged in to Postgres as ci_sp"):
        main._check_db_identity(engine)
    assert _schema_owner(pg_admin) is None
    engine.dispose()


def test_the_apps_own_login_creates_and_owns_its_schema(pg, pg_admin, in_app):
    import app.db.session as session

    engine = _engine_as(pg, "app_sp")
    with engine.connect() as conn:
        session.ensure_schema(conn.connection.dbapi_connection, "selfservice")
    main._check_db_identity(engine)
    assert _schema_owner(pg_admin) == "app_sp"
    engine.dispose()


def test_a_schema_owned_by_another_role_the_app_cant_use_is_refused_with_the_fix(pg, pg_admin, in_app):
    from sqlalchemy import text

    with pg_admin.connect() as conn:
        conn.execute(text("CREATE SCHEMA selfservice AUTHORIZATION ci_sp"))
    engine = _engine_as(pg, "app_sp")
    with pytest.raises(main._SetupRefused, match="belongs to ci_sp.*DB_SCHEMA"):
        main._check_db_identity(engine)
    engine.dispose()


def test_a_schema_owned_by_another_role_the_app_may_use_is_only_a_warning(pg, pg_admin, in_app, caplog):
    from sqlalchemy import text

    with pg_admin.connect() as conn:
        conn.execute(text("CREATE SCHEMA selfservice AUTHORIZATION ci_sp"))
        conn.execute(text("GRANT USAGE, CREATE ON SCHEMA selfservice TO app_sp"))
    engine = _engine_as(pg, "app_sp")
    with caplog.at_level("WARNING", logger="app.main"):
        main._check_db_identity(engine)
    assert any("belongs to ci_sp" in r.getMessage() for r in caplog.records)
    engine.dispose()


def test_outside_an_app_the_login_isnt_checked(pg, pg_admin, monkeypatch):
    import app.db.session as session

    monkeypatch.delenv("DATABRICKS_APP_NAME", raising=False)
    monkeypatch.setattr(session, "get_db_schema", lambda: "selfservice")
    engine = _engine_as(pg, "ci_sp")
    with engine.connect() as conn:
        session.ensure_schema(conn.connection.dbapi_connection, "selfservice")
    main._check_db_identity(engine)
    assert _schema_owner(pg_admin) == "ci_sp"
    engine.dispose()


def test_a_refused_setup_isnt_retried(monkeypatch, no_sleep):
    calls = []

    def refused():
        calls.append(1)
        raise main._SetupRefused("wrong login")

    monkeypatch.setattr(main, "_prepare_schema", refused)
    monkeypatch.setattr(main, "_log_db_diagnosis", lambda: None)

    assert isinstance(asyncio.run(main._prepare_schema_with_retries()), main._SetupRefused)
    assert len(calls) == 1 and no_sleep == []

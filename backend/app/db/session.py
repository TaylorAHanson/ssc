"""
Database session management for Lakebase (PostgreSQL) and SQLite (Dev).
"""
import re
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, Session
from sqlalchemy.pool import NullPool, StaticPool
from app.core.config import settings
from typing import Generator, Optional
from urllib.parse import quote_plus
import os
import logging

logger = logging.getLogger(__name__)

# Bare SQL identifier (letters/digits/underscore, not starting with a digit).
_SCHEMA_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


_DEFAULT_DB_SCHEMA = "selfservice"


class LakebaseUnavailable(RuntimeError):
    """Lakebase is configured but unreachable right now.

    Raised instead of falling back to SQLite: a deployed app on a local file would lose
    every write at the next restart, and its advisory locks and leader election would be no-ops.
    """


def get_db_schema() -> str:
    """Resolve the configured Postgres schema, guarding against injection.

    The value is interpolated into ``search_path`` / ``CREATE SCHEMA`` (which
    can't be parameterized), so anything that isn't a bare identifier falls
    back to the default app schema rather than risking a malformed/unsafe
    statement. We deliberately do NOT fall back to ``public`` (PG 15+ revokes
    CREATE on it for non-owner roles, which the app needs).
    """
    schema = (getattr(settings, "DB_SCHEMA", "") or _DEFAULT_DB_SCHEMA).strip()
    if not _SCHEMA_IDENT_RE.match(schema):
        logger.warning(
            "Invalid DB_SCHEMA %r; falling back to '%s'.", schema, _DEFAULT_DB_SCHEMA
        )
        return _DEFAULT_DB_SCHEMA
    return schema

# Lazy initialization - only create engine when needed
_engine = None
_SessionLocal = None
_connection_verified = False

# get_database_url() is called on a hot path (the LangGraph checkpointer mints a
# fresh Lakebase OAuth token per advance), so its connection summary would spam
# the logs every few seconds. Remember the last summary and only emit it at INFO
# when it actually changes; unchanged repeats go to DEBUG.
_last_logged_conn_summary = None


def _log_conn_summary(summary: str) -> None:
    """Log the resolved DB connection summary once (re-log only if it changes)."""
    global _last_logged_conn_summary
    if summary != _last_logged_conn_summary:
        logger.info(summary)
        _last_logged_conn_summary = summary
    else:
        logger.debug(summary)


def reset_database_connection():
    """Reset database engine and session factory (useful if credentials change)."""
    global _engine, _SessionLocal, _connection_verified
    logger.warning("Resetting database connection...")
    if _engine:
        _engine.dispose()
    _engine = None
    _SessionLocal = None
    _connection_verified = False


def get_lakebase_token() -> Optional[str]:
    """Fetch a fresh Databricks OAuth token for Lakebase."""
    pg_host = os.environ.get("PGHOST")
    if pg_host:
        try:
            from databricks.sdk import WorkspaceClient
            sdk = WorkspaceClient()
            auth_headers = sdk.config.authenticate()
            if auth_headers and "Authorization" in auth_headers:
                return auth_headers["Authorization"].replace("Bearer ", "")
            elif hasattr(sdk.config, "token") and sdk.config.token:
                return sdk.config.token
        except Exception as e:
            logger.error(f"Failed to fetch Databricks OAuth token: {type(e).__name__}: {e}")
            return None

    host = settings.DATABASE_HOST or ""
    is_databricks = (
        os.environ.get("DATABRICKS_RUNTIME_VERSION") or 
        os.environ.get("DATABRICKS_HOST") or
        os.environ.get("DATABRICKS_INSTANCE_POOL_ID") or
        os.path.exists("/databricks") or
        "database.cloud.databricks.com" in host
    )
    
    if is_databricks:
        try:
            from databricks.sdk import WorkspaceClient
            sdk = WorkspaceClient()
            
            projects_res = sdk.api_client.do("GET", "/api/2.0/postgres/projects")
            projects = projects_res.get("projects", [])
            
            target_project_name = settings.DATABASE_INSTANCE_NAME
            matched_project = None
            
            if target_project_name:
                matched_project = next((p for p in projects if p.get("name", "").endswith(target_project_name)), None)
            elif projects:
                matched_project = projects[0]
                target_project_name = matched_project.get("name")
            
            if matched_project and target_project_name:
                endpoint_path = f"projects/{target_project_name}/branches/production/endpoints/primary"
                res = sdk.api_client.do(
                    "POST", 
                    "/api/2.0/postgres/credentials",
                    body={"endpoint": endpoint_path}
                )
                return res.get("token")
        except Exception as e:
            logger.error(f"Failed to fetch Lakebase OAuth credentials: {type(e).__name__}: {e}")
            
    return None


def get_database_url() -> str:
    """
    Get database URL, constructing it if needed.
    
    For Lakebase (Databricks PostgreSQL), we use native postgres roles
    with password from Databricks Secret Scope.
    """
    # If a full DATABASE_URL is provided, use it directly
    # WARNING: This bypasses all our logic - log it prominently
    if settings.DATABASE_URL:
        logger.warning(f"DATABASE_URL env var is set - using it directly!")
        logger.warning(f"First 50 chars: {settings.DATABASE_URL[:50]}...")
        return settings.DATABASE_URL
    
    # Check for Postgres/Lakebase config
    # 1. First, check if Databricks Apps auto-injected PG variables
    pg_host = os.environ.get("PGHOST")
    pg_user = os.environ.get("PGUSER")
    pg_name = os.environ.get("PGDATABASE")
    pg_port = os.environ.get("PGPORT", "5432")
    
    host = pg_host or settings.DATABASE_HOST
    user = pg_user or settings.DATABASE_USER or "app_user"  # Native Postgres role
    name = pg_name or settings.DATABASE_NAME
    port = pg_port or settings.DATABASE_PORT
    password = settings.DATABASE_PASSWORD
    
    # DEBUG: Print what we're using
    logger.debug(f"=== DATABASE SETTINGS DEBUG ===")
    logger.debug(f"FORCING DB USER = {user}")
    logger.debug(f"HOST = {host}")
    logger.debug(f"NAME = {name}")
    
    db_id = None
    if host and user and name:
        if pg_host:
            logger.debug("Using Databricks Apps auto-injected PG variables for Lakebase connection.")
            password = get_lakebase_token()
            if password:
                logger.debug("Successfully acquired Databricks OAuth token for Lakebase password.")
            else:
                logger.error("Failed to acquire OAuth token from WorkspaceClient.")
        elif settings.DATABASE_PASSWORD:
            logger.debug("Using injected DATABASE_PASSWORD from environment (Resource Binding).")
            password = settings.DATABASE_PASSWORD
            # When a resource is bound, Databricks injects the specific DATABASE_USER and DATABASE_NAME too
            user = settings.DATABASE_USER
            name = settings.DATABASE_NAME
        else:
            # Detect if running in Databricks (Apps, Notebooks, or Jobs)
            is_databricks = (
                os.environ.get("DATABRICKS_RUNTIME_VERSION") or 
                os.environ.get("DATABRICKS_HOST") or
                os.environ.get("DATABRICKS_INSTANCE_POOL_ID") or
                os.path.exists("/databricks") or  # Databricks Apps run in /databricks
                "database.cloud.databricks.com" in host  # Lakebase host indicates Databricks
            )
            
            # Method 1: Fetch short-lived OAuth token via Databricks API for Postgres
            if is_databricks:
                try:
                    from databricks.sdk import WorkspaceClient
                    
                    sdk = WorkspaceClient()
                    
                    # The user is the Databricks Service Principal / User running the app
                    # This overrides the default 'app_user' native role
                    user = sdk.current_user.me().user_name
                    logger.debug(f"Using Databricks Workspace user for Lakebase: {user}")
                    
                    # Fetch all autoscaling projects
                    projects_res = sdk.api_client.do("GET", "/api/2.0/postgres/projects")
                    projects = projects_res.get("projects", [])
                    
                    target_project_name = settings.DATABASE_INSTANCE_NAME
                    matched_project = None
                    
                    if target_project_name:
                        matched_project = next((p for p in projects if p.get("name", "").endswith(target_project_name)), None)
                    elif projects:
                        # Auto-discover if only one project or just grab the first one
                        matched_project = projects[0]
                        target_project_name = matched_project.get("name")
                        logger.warning(f"DATABASE_INSTANCE_NAME not set in environment. Auto-discovered project: {target_project_name}")
                    
                    if matched_project and target_project_name:
                        # Fetch databases in this branch to use the database ID as dbname
                        try:
                            db_res = sdk.api_client.do("GET", f"/api/2.0/postgres/projects/{target_project_name}/branches/production/databases")
                            databases = db_res.get("databases", [])
                            db_id = None
                            if databases:
                                # Extract the actual database ID (e.g. db-xxxxxxxx)
                                # Name format is usually "projects/.../databases/db-xxxx"
                                db_name_full = databases[0].get("name", "")
                                db_id = db_name_full.split("/")[-1]
                                logger.info(f"Auto-discovered Database ID: {db_id}")
                            else:
                                logger.warning("Could not find any databases in the production branch!")
                        except Exception as db_e:
                            logger.warning(f"Failed to auto-discover database ID, falling back to name. Error: {db_e}")
                            db_id = None
                        
                        password = get_lakebase_token()
                        if password:
                            logger.debug("Successfully acquired short-lived OAuth token for Lakebase.")
                        else:
                            logger.error("API returned success but no token was found in the response.")
                    else:
                        logger.error(f"Could not find any Lakebase projects to connect to.")
                        
                except Exception as e:
                    logger.error(f"Failed to fetch Lakebase OAuth credentials: {type(e).__name__}: {e}")
                
        # Log final configuration (per-call debug; the once-only summary is
        # emitted below via _log_conn_summary once we've built the URL).
        logger.debug(f"Final DB config - Host: {host}, User: {user}, Password set: {password is not None}")
        
        # If we have all required params, build the PostgreSQL URL
        if password:
            # URL-encode user and password to handle special characters like '@'
            safe_user = quote_plus(user)
            safe_password = quote_plus(password)
            
            # The database name MUST be the database_id for autoscaling Lakebase!
            # If the API returned it above, use it; otherwise fallback to DATABASE_NAME
            db_name_to_use = db_id if db_id else name
            
            url = f"postgresql://{safe_user}:{safe_password}@{host}:{settings.DATABASE_PORT}/{db_name_to_use}?sslmode=require"
            
            # Log the final URL structure (without password). This runs on a hot
            # path (per checkpointer open), so only announce it at INFO when the
            # resolved connection target changes; unchanged repeats go to DEBUG.
            safe_url = f"postgresql://{safe_user}:***@{host}:{settings.DATABASE_PORT}/{db_name_to_use}?sslmode=require"
            _log_conn_summary(f"Lakebase connection: {safe_url}")
            return url
        elif not pg_host:
            logger.warning("No valid password/token found for Lakebase. Falling back to SQLite.")

    if pg_host:
        raise LakebaseUnavailable(
            "Lakebase is configured (PGHOST) but no connection could be built (no OAuth token, or PGUSER/PGDATABASE "
            "missing). Not falling back to SQLite; the next connection attempt retries."
        )

    # Local dev (./dev.sh sets LOCAL_POSTGRES): a bundled Postgres so local runs the same engine as
    # production, and pgvector-backed semantic search works. Any problem keeps the SQLite fallback.
    from app.db import localpg

    if localpg.enabled():
        try:
            local_url = localpg.local_uri()
        except Exception as e:  # noqa: BLE001 - a broken local server must not stop the app from starting
            local_url = None
            logger.warning("Bundled local Postgres failed to start (%s: %s); using SQLite.", type(e).__name__, e)
        if local_url:
            _log_conn_summary("Bundled local PostgreSQL (backend/.pgdata)")
            return local_url
        logger.warning(
            "LOCAL_POSTGRES is set but pixeltable-pgserver isn't installed; using SQLite (semantic "
            "search off). Install it with: pip install -r backend/requirements-dev.txt"
        )

    # Fallback to SQLite
    base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    
    # If running in Databricks, try to use a persistent path
    if os.environ.get("DATABRICKS_RUNTIME_VERSION") or os.environ.get("DATABRICKS_HOST"):
        persistent_dir = "/tmp/app_hub_data"  # Default fallback
        
                # Try to find the user's workspace path
        for env_var in ["USER", "DATABRICKS_USER", "OWNER"]:
            db_user = os.environ.get(env_var)
            if db_user:
                persistent_dir = f"/Workspace/Users/{db_user}/app_hub_data"
                break
        
        try:
            os.makedirs(persistent_dir, exist_ok=True)
            db_path = os.path.join(persistent_dir, "app_hub.db")
            logger.info(f"Using persistent SQLite database at: {db_path}")
            return f"sqlite:///{db_path}"
        except Exception as e:
            logger.warning(f"Could not create persistent directory {persistent_dir}: {e}. Falling back to local.")
            
    db_path = os.path.join(base_dir, "app_hub.db")
    return f"sqlite:///{db_path}"


_IDENTITY_CHECK_OFF = frozenset({"off", "false", "0", "no"})
_identity_mismatch_logged = False


def expected_db_role() -> Optional[str]:
    """The Postgres role this process should log in as, when it can be known; else None.

    In a Databricks App that logs in to Lakebase with its own OAuth token, that's the app's
    service principal (``DATABRICKS_CLIENT_ID``, which is also its Postgres role name). Not
    known locally, with a native Postgres login (``DATABASE_PASSWORD``) or a ``DATABASE_URL``.
    ``DB_IDENTITY_CHECK=off`` turns the check off.
    """
    if (os.environ.get("DB_IDENTITY_CHECK") or "on").strip().lower() in _IDENTITY_CHECK_OFF:
        return None
    if not os.environ.get("DATABRICKS_APP_NAME") or settings.DATABASE_URL or settings.DATABASE_PASSWORD:
        return None
    return (os.environ.get("DATABRICKS_CLIENT_ID") or "").strip() or None


def ensure_schema(dbapi_connection, schema: str) -> None:
    """Create the app schema if it's missing, but only when logged in as the role that should own it.

    A schema created under another login (for example the deployer's, during a first boot)
    would own every app table, and the app's own role couldn't even see them. So with a
    mismatched login nothing is created; startup then reports why (main._check_db_identity).
    """
    global _identity_mismatch_logged
    cursor = dbapi_connection.cursor()
    try:
        expected = expected_db_role()
        if expected:
            cursor.execute("SELECT current_user")
            login = cursor.fetchone()[0]
            if login != expected:
                dbapi_connection.rollback()
                if not _identity_mismatch_logged:
                    logger.error(
                        "Logged in to Postgres as %s, but this app's service principal is %s; not creating "
                        "schema '%s' under the wrong owner.", login, expected, schema,
                    )
                    _identity_mismatch_logged = True
                return
        cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}";')
        dbapi_connection.commit()
    except Exception as e:
        logger.warning(f"Failed to ensure '{schema}' schema exists: {e}")
    finally:
        cursor.close()


def get_engine():
    """Get or create database engine (lazy initialization)."""
    global _engine
    if _engine is None:
        database_url = get_database_url()
        
        if database_url.startswith("sqlite"):
            is_memory = ":memory:" in database_url
            _engine = create_engine(
                database_url,
                connect_args={"check_same_thread": False},
                poolclass=StaticPool if is_memory else NullPool,
                echo=False
            )
        else:
            # search_path is set via libpq connection options (not a SQL `SET`
            # statement) so it survives transaction rollbacks issued by the
            # connection pool. Previously we set it inside an on_connect event
            # listener, but that ran inside an implicit transaction, and
            # SQLAlchemy's pool-return rollback would un-set it — leaving
            # subsequent queries to default to `public` and fail with
            # `relation "..." does not exist`.
            _schema = get_db_schema()
            _engine = create_engine(
                database_url,
                pool_size=10,
                max_overflow=20,
                pool_pre_ping=True,  # checks connection is alive before using it
                # Recycle connections well before Lakebase's short-lived OAuth
                # token expires (and to drop long-idle connections), so we never
                # hand out a connection whose server-side auth has lapsed.
                pool_recycle=settings.DB_POOL_RECYCLE_SECONDS,
                echo=False,
                # Pin the Postgres session timezone to UTC. Our timestamp columns
                # are naive `DateTime` (TIMESTAMP WITHOUT TIME ZONE) and are written
                # inconsistently: some via Python `datetime.utcnow()` (always UTC)
                # and some via `server_default=func.now()` / tz-aware inserts (cast
                # to the *session* timezone when stored into a naive column). If the
                # session zone isn't UTC those two groups drift apart — and because a
                # DST-observing zone shifts by exactly one hour, the offset looks
                # "random" (it depends which column you compare) and moves by an hour
                # across DST boundaries. Forcing UTC makes every write land as true
                # UTC wall-clock, which is what the frontend assumes when it appends
                # "Z" before rendering in Pacific time.
                connect_args={
                    "options": f"-csearch_path={_schema},public -ctimezone=UTC",
                    # TCP keepalives so a connection that sits idle during a long
                    # unit of work (e.g. a multi-workspace Enforcement Sentinel
                    # scan) isn't silently dropped by Lakebase / a NAT / firewall.
                    # pool_pre_ping only validates a connection at *checkout*; it
                    # can't save one that dies while already held, which surfaced
                    # as "SSL connection has been closed unexpectedly" mid-scan.
                    # Probe after 30s idle, every 10s, drop after 5 missed.
                    "keepalives": 1,
                    "keepalives_idle": 30,
                    "keepalives_interval": 10,
                    "keepalives_count": 5,
                },
            )

            @event.listens_for(_engine, "connect")
            def on_connect(dbapi_connection, connection_record):
                """Ensure the app schema exists. search_path itself is set
                via connect_args above (persistent across rollbacks)."""
                ensure_schema(dbapi_connection, _schema)
                    
            @event.listens_for(_engine, "do_connect")
            def receive_do_connect(dialect, conn_rec, cargs, cparams):
                """
                Refresh the OAuth token dynamically when creating a new connection.
                This prevents 'password authentication failed' errors when the initial
                token expires after a few hours/days.
                """
                # Only fetch a fresh token if we are using Databricks OAuth
                # (i.e. we didn't provide a hardcoded DATABASE_PASSWORD or DATABASE_URL).
                # The bundled local Postgres has no OAuth: skip, or every new connection
                # would call the Databricks API (DATABRICKS_HOST is usually set locally).
                from app.db import localpg

                if localpg.is_active():
                    return
                if not settings.DATABASE_PASSWORD and not settings.DATABASE_URL:
                    fresh_token = get_lakebase_token()
                    if fresh_token:
                        cparams["password"] = fresh_token
                    
    return _engine


def get_session_local():
    """Get or create session factory (lazy initialization)."""
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            autocommit=False, 
            autoflush=False, 
            bind=get_engine()
        )
    return _SessionLocal


def get_db() -> Generator[Session, None, None]:
    """
    Dependency for getting database session.
    Use this in FastAPI route dependencies.
    """
    SessionLocal = get_session_local()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_lakebase_session() -> Session:
    """
    Get a database session for use in workers/tasks.
    Caller is responsible for closing the session.
    """
    SessionLocal = get_session_local()
    return SessionLocal()

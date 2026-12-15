"""
Application configuration settings.

All secrets and sensitive configuration should be set in the .env file.
See .env.example for required variables.

The Settings class uses pydantic-settings which automatically loads from:
1. Environment variables
2. .env file (if present)
3. Default values (if provided)

Structured, non-secret application config (feature flags, navigation tabs, the
agent tool registry, branding, the Self-Service Center / Community Links
catalogs, banner, etc.) is defined in code in ``default_config.py`` and exposed
here as ``_yaml_config``. There is no external ``configuration.yaml``: a Platform
Admin edits the change-on-the-fly subset live under Admin -> Settings (persisted
as DB overrides applied at startup by ``settings_store.load_overrides``).
"""
from pydantic_settings import BaseSettings
from pydantic import field_validator, model_validator, Field
from typing import List, Union, Any, Optional
import os
import re
import json
import copy

from app.core.default_config import DEFAULT_CONFIG

# Process-wide live config. A deep copy of the in-code defaults so the settings
# store can mutate this in place (applying DB overrides) without touching the
# pristine defaults.
_yaml_config = copy.deepcopy(DEFAULT_CONFIG)
_branding = _yaml_config.get("branding", {})
_notifications = _yaml_config.get("notifications", {})
_web_search = _yaml_config.get("web_search", {}) or {}
_app_code_review = _yaml_config.get("app_code_review", {}) or {}
_duplicate_check = _yaml_config.get("duplicate_check", {}) or {}
_rbac = _yaml_config.get("rbac", {}) or {}
_metadata = _yaml_config.get("metadata", {}) or {}
_context_catalog_git = _yaml_config.get("context_catalog_git", {}) or {}
_context_catalog_review = _yaml_config.get("context_catalog_review", {}) or {}


def _slugify_brand(value: str) -> str:
    """Identifier-safe slug of a brand name (lowercase, hyphen-separated).

    Used for the contexts where the brand surfaces as an identifier rather than
    display text (git author, repo-name prefixes, etc.) so nothing is hardcoded
    to a single deployment's name.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return slug or "app"


def _normalize_app_url(value: Any) -> str:
    """``https://host[/path]`` with no trailing slash; ``""`` when unset.

    Databricks Apps' ``DATABRICKS_APP_URL`` is a full URL, but a bare host is
    accepted too so a link never comes out as a relative ``host/approvals``.
    """
    url = str(value or "").strip().rstrip("/")
    if url and "://" not in url:
        url = f"https://{url}"
    return url


# Resolved once at import: the configurable brand the whole app renders. Falls
# back to env then a neutral default so an unbranded deploy still works.
_brand_name = _branding.get("name", os.getenv("BRAND_NAME", "Self Service Hub"))
# Short form for identifier-y contexts (repo prefixes, git bot). Defaults to the
# full name when not separately configured.
_brand_short_name = _branding.get("short_name", os.getenv("BRAND_SHORT_NAME", _brand_name))
_brand_slug = _slugify_brand(_brand_short_name)

class Settings(BaseSettings):
    """
    Application settings.
    
    IMPORTANT: All secrets should be set in .env file, not hardcoded here.
    Copy .env.example to .env and fill in your values.
    """
    
    # Environment
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "production")
    # Startup: how many times to try creating/upgrading the database schema before giving up, and the
    # first wait between tries (doubling, at most 30 s). A new Lakebase database can take a few seconds to
    # accept connections. When every try fails, the API starts without background jobs and /health says why.
    DB_STARTUP_ATTEMPTS: int = int(os.getenv("DB_STARTUP_ATTEMPTS", "5"))
    DB_STARTUP_RETRY_SECONDS: float = float(os.getenv("DB_STARTUP_RETRY_SECONDS", "2"))
    
    # Legacy admin contact address (not read anywhere).
    # The person seeded as Super Admin at first start. Blank = the Databricks App's creator
    # (or, in local dev, the mock user). See app/db/init_db.py.
    PLATFORM_ADMIN_EMAIL: str | None = os.getenv("PLATFORM_ADMIN_EMAIL") or None

    # Public base URL of this app (e.g. https://edh-ssc-....databricksapps.com).
    # Used to build absolute links in outbound emails and Teams cards (e.g. the
    # Enforcement Sentinel "Review" button in the governance digest). Deploy-time
    # only, never editable in Admin -> Settings: Databricks Apps injects the app's
    # own URL as DATABRICKS_APP_URL, so a hand-typed value could only be wrong.
    # APP_BASE_URL in the environment takes precedence (a custom domain in front
    # of the app, or local dev). Blank (local dev without it) omits the links.
    APP_BASE_URL: str = Field(default_factory=lambda: _normalize_app_url(os.getenv("DATABRICKS_APP_URL", "")))

    # Optional contact (team name, email, or DL) shown in the "Questions?" line of
    # automated enforcement emails to app owners. Blank omits the line entirely so
    # we never ship a placeholder to real inboxes.
    GOVERNANCE_CONTACT: str = os.getenv("GOVERNANCE_CONTACT", "")

    # API Settings
    API_V1_PREFIX: str = "/api/v1"
    PROJECT_NAME: str = f"{_brand_name} API"
    DESCRIPTION: str = "Agentic Control Tower for Lakehouse Automation & Self-Service Experience"
    VERSION: str = "1.0.0"
    LOG_LEVEL: str = "INFO"
    
    # Branding Settings
    # In-code defaults (default_config.py) with fallback to environment variables
    BRAND_NAME: str = _brand_name
    # Short, identifier-friendly brand used where the name appears as a slug
    # rather than display text (e.g. provisioned repo-name prefixes, git author).
    BRAND_SHORT_NAME: str = _brand_short_name
    BRAND_LOGO_URL: str = _branding.get("logo_url", os.getenv("BRAND_LOGO_URL", ""))
    BRAND_LOGO_POSITION: str = _branding.get("logo_position", os.getenv("BRAND_LOGO_POSITION", "above"))
    BRAND_COLOR_PRIMARY: str = _branding.get("primary_color", os.getenv("BRAND_COLOR_PRIMARY", "#FF3621"))
    BRAND_COLOR_SECONDARY: str = _branding.get("secondary_color", os.getenv("BRAND_COLOR_SECONDARY", "#1B5162"))
    BRAND_COLOR_NAV: str = _branding.get("nav_color", os.getenv("BRAND_COLOR_NAV", "#001E3C"))
    BRAND_COLOR_INFO: str = _branding.get("info_color", os.getenv("BRAND_COLOR_INFO", "#1B5162"))
    BRAND_COLOR_ALERT: str = _branding.get("alert_color", os.getenv("BRAND_COLOR_ALERT", "#98102A"))
    BRAND_COLOR_WARNING: str = _branding.get("warning_color", os.getenv("BRAND_COLOR_WARNING", "#FFAB00"))
    BRAND_COLOR_SUCCESS: str = _branding.get("success_color", os.getenv("BRAND_COLOR_SUCCESS", "#00A972"))

    # Context Catalog
    # Curated knowledge base the agent retrieves from. Retrieval is keyword search
    # over chunked document text, plus a semantic (embedding) leg when the database
    # is Postgres with pgvector; without it search stays keyword-only
    # (app/services/context_search_index.py).
    CONTEXT_CATALOG_CHUNK_SIZE: int = int(os.getenv("CONTEXT_CATALOG_CHUNK_SIZE", "1200"))
    CONTEXT_CATALOG_SEARCH_LIMIT: int = int(os.getenv("CONTEXT_CATALOG_SEARCH_LIMIT", "6"))
    # Semantic search. The model is a Unity Catalog model reference called through the AI Gateway
    # (system.ai.gte-large-en) or a serving-endpoint name called directly; it must return
    # 1024-dimension vectors and the app must be allowed to use it. Both are editable in Admin -> Settings.
    CONTEXT_CATALOG_SEMANTIC_SEARCH: bool = (
        os.getenv("CONTEXT_CATALOG_SEMANTIC_SEARCH", "true").lower() == "true"
    )
    CONTEXT_CATALOG_EMBEDDING_MODEL: str = os.getenv("CONTEXT_CATALOG_EMBEDDING_MODEL", "system.ai.gte-large-en")
    CONTEXT_CATALOG_MAX_UPLOAD_MB: int = int(os.getenv("CONTEXT_CATALOG_MAX_UPLOAD_MB", "20"))
    # Optional UC Volume path for storing uploaded originals (docx/pdf/pptx).
    # When empty, originals are not persisted (only the extracted text is kept).
    CONTEXT_CATALOG_VOLUME_PATH: str = os.getenv("CONTEXT_CATALOG_VOLUME_PATH", "")
    # Document freshness review (app/services/context_catalog_staleness.py). A
    # published document is stale once neither its content nor a "Mark reviewed"
    # has moved in STALE_AFTER_DAYS. Reminders post to a Microsoft Teams channel
    # (off by default); editable in Admin -> Settings -> Context Catalog.
    CONTEXT_CATALOG_STALE_AFTER_DAYS: int = int(os.getenv("CONTEXT_CATALOG_STALE_AFTER_DAYS", "90"))
    CONTEXT_CATALOG_STALE_REMINDERS_ENABLED: bool = (
        os.getenv("CONTEXT_CATALOG_STALE_REMINDERS_ENABLED", "false").lower() == "true"
    )
    CONTEXT_CATALOG_STALE_REMINDER_CRON: str = os.getenv("CONTEXT_CATALOG_STALE_REMINDER_CRON", "0 15 * * 1")
    CONTEXT_CATALOG_STALE_RENOTIFY_DAYS: int = int(os.getenv("CONTEXT_CATALOG_STALE_RENOTIFY_DAYS", "7"))
    CONTEXT_CATALOG_STALE_MAX_DOCS_PER_OWNER: int = int(
        os.getenv("CONTEXT_CATALOG_STALE_MAX_DOCS_PER_OWNER", "15")
    )
    # Teams Workflows webhook URL. Anyone holding it can post to the channel, so
    # it is a secret: set CONTEXT_CATALOG_TEAMS_WEBHOOK_URL in .env locally, or
    # store it in a Databricks secret scope (deployed) — scope via databricks.yml,
    # key name by convention below. Never editable in Admin -> Settings.
    CONTEXT_CATALOG_TEAMS_WEBHOOK_URL: str = ""  # SECRET: Set in .env
    CONTEXT_CATALOG_TEAMS_WEBHOOK_SECRET_SCOPE: str = os.getenv("CONTEXT_CATALOG_TEAMS_WEBHOOK_SECRET_SCOPE", "")
    CONTEXT_CATALOG_TEAMS_WEBHOOK_SECRET_KEY: str = os.getenv(
        "CONTEXT_CATALOG_TEAMS_WEBHOOK_SECRET_KEY", "context_catalog_teams_webhook_url"
    )
    # Git sync (app/services/context_catalog_git.py). Defaults and their
    # rationale live in default_config.py; editable in Admin -> Settings.
    CONTEXT_CATALOG_GIT_ENABLED: bool = _context_catalog_git.get("enabled", False)
    CONTEXT_CATALOG_GIT_REPO: str = _context_catalog_git.get("repo", "")
    CONTEXT_CATALOG_GIT_BRANCHES: List[dict] = copy.deepcopy(_context_catalog_git.get("branches", []))
    CONTEXT_CATALOG_GIT_BASE_PATH: str = _context_catalog_git.get("base_path", "context-catalog")
    CONTEXT_CATALOG_GIT_POLL_CRON: str = _context_catalog_git.get("poll_cron", "*/15 * * * *")
    CONTEXT_CATALOG_DIRECT_EDITING_ENABLED: bool = _context_catalog_git.get("direct_editing_enabled", True)
    # Token with contents read/write on the repo. A secret, never editable:
    # CONTEXT_CATALOG_GIT_TOKEN in .env locally; deployed, the key named here in
    # GIT_TOKEN_SECRET_SCOPE. Blank = reuse the GitHub PAT (GIT_TOKEN_SECRET_KEY).
    CONTEXT_CATALOG_GIT_TOKEN: str = ""  # SECRET: Set in .env
    CONTEXT_CATALOG_GIT_TOKEN_SECRET_KEY: str = os.getenv("CONTEXT_CATALOG_GIT_TOKEN_SECRET_KEY", "")
    # AI review (app/services/context_catalog_review). Defaults and their
    # rationale live in default_config.py; editable in Admin -> Settings.
    CONTEXT_CATALOG_REVIEW_RUBRIC: str = _context_catalog_review.get("rubric", "")
    CONTEXT_CATALOG_REVIEW_MODEL: str = _context_catalog_review.get("model", "")
    CONTEXT_CATALOG_REVIEW_REASONING_EFFORT: str = _context_catalog_review.get("reasoning_effort", "")
    CONTEXT_CATALOG_REVIEW_MAX_TURNS: int = _context_catalog_review.get("max_turns", 12)
    CONTEXT_CATALOG_REVIEW_TIME_LIMIT_SECONDS: int = _context_catalog_review.get("time_limit_seconds", 300)
    CONTEXT_CATALOG_REVIEW_CONCURRENCY: int = _context_catalog_review.get("concurrency", 2)
    CONTEXT_CATALOG_CONFLUENCE_CONNECTION: str = os.getenv(
        "CONTEXT_CATALOG_CONFLUENCE_CONNECTION", _context_catalog_review.get("confluence_connection", "")
    )
    CONTEXT_CATALOG_CONFLUENCE_SITE: str = _context_catalog_review.get("confluence_site", "")

    # Training / lightweight LMS
    # Admin-authored learning tracks + courses, with media/docs stored on a UC
    # Volume (never in the DB) and per-learner consumption tracked in Postgres.
    # TRAINING_VOLUME_PATH is the UC Volume root under which uploaded media is
    # written (e.g. /Volumes/main/default/training_media). When empty, uploads
    # fall back to a local directory (TRAINING_LOCAL_MEDIA_DIR) for development.
    TRAINING_VOLUME_PATH: str = os.getenv("TRAINING_VOLUME_PATH", "")
    TRAINING_LOCAL_MEDIA_DIR: str = os.getenv("TRAINING_LOCAL_MEDIA_DIR", "backend/training_media")
    TRAINING_MAX_UPLOAD_MB: int = int(os.getenv("TRAINING_MAX_UPLOAD_MB", "512"))
    # Fraction of a video that must be watched for it to count as "completed".
    TRAINING_COMPLETION_THRESHOLD: float = float(os.getenv("TRAINING_COMPLETION_THRESHOLD", "0.9"))
    # Databricks Academy catalog (Docebo's public /learn/v1/courses JSON), synced
    # into training_catalog_courses so admins pick real courses and linked
    # courses keep current codes, links and durations. Blank cron = manual sync.
    TRAINING_ACADEMY_URL: str = os.getenv("TRAINING_ACADEMY_URL", "https://customer-academy.databricks.com")
    TRAINING_ACADEMY_SYNC_CRON: str = os.getenv("TRAINING_ACADEMY_SYNC_CRON", "0 5 * * *")
    TRAINING_ACADEMY_LANGUAGES: List[str] = [
        s.strip() for s in os.getenv("TRAINING_ACADEMY_LANGUAGES", "english").split(",") if s.strip()
    ]

    # Agent Skills (author-once, governed, OBO-discovered)
    # A "skill" is a folder containing a SKILL.md (YAML frontmatter + markdown
    # instructions) that the agent can load. Skills live in two OBO-scoped
    # places: (1) the user's personal Databricks Workspace folder, and (2) any
    # ``.skills`` directory inside a UC Volume the user can read/write — so
    # skills can be shared/domain-scoped by where they're stored.
    SKILLS_DIR_NAME: str = os.getenv("SKILLS_DIR_NAME", ".skills")
    # Personal workspace root for skills. Empty -> derived per user as
    # ``/Workspace/Users/<email>/.skills``.
    SKILLS_PERSONAL_WORKSPACE_DIR: str = os.getenv("SKILLS_PERSONAL_WORKSPACE_DIR", "")
    SKILLS_MAX_BYTES: int = int(os.getenv("SKILLS_MAX_BYTES", str(512 * 1024)))
    # Bounds on the cross-schema UC Volume scan that discovers shared ``.skills``
    # folders (the scan runs OBO, so a user only ever sees what they can access;
    # these caps keep the metastore walk from being unbounded at enterprise
    # scale). Optionally restrict to specific catalogs via SKILLS_SCAN_CATALOGS.
    SKILLS_SCAN_CATALOGS: str = os.getenv("SKILLS_SCAN_CATALOGS", "")
    SKILLS_SCAN_MAX_CATALOGS: int = int(os.getenv("SKILLS_SCAN_MAX_CATALOGS", "25"))
    SKILLS_SCAN_MAX_SCHEMAS: int = int(os.getenv("SKILLS_SCAN_MAX_SCHEMAS", "50"))
    SKILLS_SCAN_MAX_VOLUMES: int = int(os.getenv("SKILLS_SCAN_MAX_VOLUMES", "50"))

    # CORS (can be overridden in .env as JSON array or comma-separated)
    # Example in .env: CORS_ORIGINS=["http://localhost:5173","http://localhost:3000"]
    # Or: CORS_ORIGINS=http://localhost:5173,http://localhost:3000
    # Using str type to prevent pydantic-settings from auto-parsing as JSON
    CORS_ORIGINS: str = Field(
        default='["http://localhost:5173","http://localhost:3000","http://127.0.0.1:5173"]',
        description="CORS allowed origins as JSON array or comma-separated string"
    )
    
    @field_validator('CORS_ORIGINS', mode='before')
    @classmethod
    def parse_cors_origins(cls, v: Any) -> str:
        """Parse CORS_ORIGINS from various formats and return as JSON string."""
        # If already a list, convert to JSON string
        if isinstance(v, list):
            return json.dumps([str(item) for item in v])
        
        # If None or empty string, return default as JSON string
        if not v or (isinstance(v, str) and not v.strip()):
            return json.dumps([
                "http://localhost:5173",
                "http://localhost:3000",
                "http://127.0.0.1:5173",
            ])
        
        # If string, validate and return as-is (or normalize)
        if isinstance(v, str):
            v = v.strip()
            # If it's already JSON, validate it
            if v.startswith('[') and v.endswith(']'):
                try:
                    parsed = json.loads(v)
                    if isinstance(parsed, list):
                        return json.dumps([str(item) for item in parsed])
                except (json.JSONDecodeError, ValueError):
                    # Invalid JSON, treat as comma-separated
                    pass
            
            # If comma-separated, convert to JSON
            if ',' in v:
                origins = [origin.strip() for origin in v.split(',') if origin.strip()]
                if origins:
                    return json.dumps(origins)
            
            # Single value, wrap in JSON array
            if v:
                return json.dumps([v])
        
        # Default fallback
        return json.dumps([
            "http://localhost:5173",
            "http://localhost:3000",
            "http://127.0.0.1:5173",
        ])
    
    # Origins added to CORS_ORIGINS without replacing it, comma-separated. ``./dev.sh`` sets this when it
    # has to serve the frontend on a port other than 5173, so the browser's calls to the API still pass.
    CORS_EXTRA_ORIGINS: str = Field(
        default="",
        description="Extra allowed CORS origins, comma-separated, added to CORS_ORIGINS",
    )

    @property
    def cors_origins_list(self) -> List[str]:
        """CORS_ORIGINS plus any CORS_EXTRA_ORIGINS, without repeats."""
        origins = self._configured_cors_origins()
        extras = [o.strip() for o in (self.CORS_EXTRA_ORIGINS or "").split(",") if o.strip()]
        return origins + [o for o in extras if o not in origins]

    def _configured_cors_origins(self) -> List[str]:
        """Get CORS_ORIGINS as a list."""
        try:
            parsed = json.loads(self.CORS_ORIGINS)
            if isinstance(parsed, list):
                return [str(item) for item in parsed]
        except (json.JSONDecodeError, ValueError):
            pass
        
        # Fallback: try comma-separated
        if ',' in self.CORS_ORIGINS:
            origins = [origin.strip() for origin in self.CORS_ORIGINS.split(',') if origin.strip()]
            if origins:
                return origins
        
        # Final fallback
        return [
            "http://localhost:5173",
            "http://localhost:3000",
            "http://127.0.0.1:5173",
        ]
    
    # Database (Lakebase - PostgreSQL)
    DATABASE_URL: str = ""  # Full connection string (alternative to individual components below)
    DATABASE_HOST: str = ""  # SECRET: Set in .env
    DATABASE_INSTANCE_NAME: str = "" # From databricks.yml
    DATABASE_PORT: int = 5432
    DATABASE_NAME: str = "databricks_postgres"
    DATABASE_USER: str = "app_user"  # Native Postgres role (override via env/binding)
    DATABASE_PASSWORD: str = ""  # SECRET: Set in .env
    # Postgres schema the app's tables live in (search_path + auto-created on
    # connect). Defaults to a dedicated app-owned schema rather than "public"
    # because PG 15+ revokes CREATE on "public" for non-owner roles (Lakebase
    # roles hit this), so the app creates/owns its own schema. Override per
    # deployment (e.g. DB_SCHEMA=edh_ssc). Must be a bare SQL identifier.
    DB_SCHEMA: str = "selfservice"
    # App tables to mark REPLICA IDENTITY FULL at startup so a Lakebase Change
    # Data Feed on DB_SCHEMA captures them: "none", "default" (see
    # app.db.migrate.DEFAULT_CDF_TABLES) and/or table names, comma-separated.
    # Postgres only. The feed skips every table in the schema that isn't listed.
    LAKEBASE_CDF_TABLES: str = ""
    
    # Databricks Settings
    # SECRET: Set in .env file
    DATABRICKS_HOST: str = ""
    DATABRICKS_TOKEN: str = ""  # SECRET: Set in .env
    DATABRICKS_WORKSPACE_URL: str = ""
    DATABRICKS_WAREHOUSE_ID: str = "" # SQL Warehouse ID for running queries
    DATA_QUALITY_TABLE: str = "" # Table with ADOC DQ history
    # catalog.schema that holds the ADOC `*_history` tables (adoc_dq_history,
    # adoc_freshness_history, adoc_data_drift_history, adoc_profile_anomaly_history,
    # adoc_schema_drift_history, adoc_reconciliation_history). Intentionally BLANK by default: this is an
    # environment-specific catalog, and a shipped default (it used to be a stage
    # catalog) silently makes every other environment certify against the wrong
    # DQ history. Set it per target in databricks.yml or Admin -> Settings; while
    # blank the DQ fetch is skipped and certification fails closed.
    DATA_QUALITY_ADOC_SCHEMA: str = os.getenv("DATA_QUALITY_ADOC_SCHEMA", "")
    
    # Databricks MWS (Account-level) Settings for Workspace Provisioning
    # SECRET: Set in .env file
    DATABRICKS_ACCOUNT_ID: str = ""  # SECRET: Set in .env - Account ID for MWS workspace provisioning
    DATABRICKS_CLIENT_ID: str = ""  # SECRET: Set in .env - Service principal client ID for MWS
    DATABRICKS_CLIENT_SECRET: str = ""  # SECRET: Set in .env - Service principal client secret for MWS

    # Hard timeouts applied to EVERY Databricks SDK WorkspaceClient. The SDK
    # ships with NO default http_timeout_seconds, so a stalled connection to an
    # unreachable/slow workspace (PrivateLink/VPC/firewall hiccup) hangs the call
    # *forever*. Because every SDK call runs in a shared thread-pool worker
    # (asyncio.to_thread), enough infinite hangs exhaust the pool and freeze the
    # WHOLE app — sentinel scans AND ordinary state-machine requests — with no
    # further logs. A bounded timeout turns those hangs into fast, retryable
    # errors so a worker thread is always returned to the pool.
    DATABRICKS_HTTP_TIMEOUT_SECONDS: int = int(os.getenv("DATABRICKS_HTTP_TIMEOUT_SECONDS", "60"))
    DATABRICKS_RETRY_TIMEOUT_SECONDS: int = int(os.getenv("DATABRICKS_RETRY_TIMEOUT_SECONDS", "120"))

    # The single, install-wide secret scope holding every named service
    # principal's credentials (Admin -> Settings -> Service Principals). Settable
    # in databricks.yml or edited live in the admin Settings page; read at runtime
    # (never injected as plaintext). Blank => workspaces fall back to the app's own SP.
    TARGET_WORKSPACE_SP_SECRET_SCOPE: str = ""

    # Named service principals, credentials in the scope above (Admin -> Settings
    # -> Service Principals). See app/core/service_principals.py.
    SERVICE_PRINCIPALS: List[dict] = copy.deepcopy(_yaml_config.get("service_principals", []) or [])

    # The workspaces the app works in and the named service principal each one
    # uses (Admin -> Settings -> Service Principals -> Workspaces). Each row:
    # {name, host, environment, type, service_principal, workspace_id}. A blank
    # service_principal means the app's own SP. See app/core/workspaces.py.
    WORKSPACE_SERVICE_PRINCIPALS: List[dict] = copy.deepcopy(
        _yaml_config.get("workspace_service_principals", []) or []
    )

    # Databricks Job Runner (classic compute) — used by BaseDatabricksJobStateMachine
    # for workloads that need control-plane network connectivity (email, LDAP, etc.).
    # The defaults below describe a small single-node job cluster. Override the node
    # type and spark version for your cloud/region. To skip cold-starts entirely,
    # set DATABRICKS_JOB_CLUSTER_ID (always-on) or DATABRICKS_JOB_INSTANCE_POOL_ID
    # (warm pool). Precedence: cluster_id > instance_pool_id > new job cluster.
    DATABRICKS_JOB_SPARK_VERSION: str = "15.4.x-scala2.12"
    DATABRICKS_JOB_NODE_TYPE_ID: str = "i3.xlarge"
    DATABRICKS_JOB_NUM_WORKERS: int = 0  # 0 = single-node
    DATABRICKS_JOB_CLUSTER_ID: str = ""  # Optional: pin to an always-on cluster
    DATABRICKS_JOB_INSTANCE_POOL_ID: str = ""  # Optional: pull from instance pool
    
    # Model Serving (Databricks)
    # SECRET: Set in .env file
    MODEL_SERVING_CLASSIFIER_ENDPOINT: str = ""
    MODEL_SERVING_API_KEY: str = ""  # SECRET: Set in .env
    MODEL_SERVING_TIMEOUT_SECONDS: float = 300.0

    # Databricks AI Gateway: the ONE model setting for every agent LLM call
    # (chat, judges, generators, the code reviewer, metadata descriptions); the
    # old direct Model Serving endpoint (MODEL_SERVING_AGENT_LLM_ENDPOINT) is
    # retired. The gateway is where model routing / A-B traffic split,
    # centralized rate + cost limits, and INPUT guardrails (PII/safety) are
    # configured by an admin -- no app code change to swap models.
    # Blank = the agent and every LLM step report "no model configured".
    # A local .env or older deploy that still only sets the retired variable has
    # it carried over here at startup (see _adopt_legacy_agent_llm_endpoint).
    # NOTE: output guardrails are intentionally NOT used so SSE token streaming
    # stays always-on (a blocking output filter would buffer the stream).
    # This is the model reference sent (in the request body) to the
    # AI Gateway's MLflow chat/completions route -- e.g. "system.ai.gpt-5-6-luna".
    # Prefer the "system.ai.*" model references over the legacy pay-per-token
    # "databricks-*" serving-endpoint names.
    AI_GATEWAY_ENDPOINT: str = ""
    # Retired MODEL_SERVING_AGENT_LLM_ENDPOINT, read ONLY to seed a blank
    # AI_GATEWAY_ENDPOINT so an un-migrated .env keeps working. Nothing else
    # reads it; startup logs a warning asking for the rename.
    LEGACY_AGENT_LLM_ENDPOINT: str = Field(default="", validation_alias="MODEL_SERVING_AGENT_LLM_ENDPOINT")

    # Reasoning effort for the agent LLM (reasoning models only, e.g. gpt-5-*).
    # Reasoning models reject function tools combined with a non-"none"
    # reasoning_effort on /v1/chat/completions -- set this to "none" for
    # gpt-5-6-luna so the agent's tool calls work. Blank => the parameter is
    # omitted entirely, which is correct for non-reasoning models (e.g. Claude,
    # Llama) that would 400 on an unexpected reasoning_effort.
    AGENT_LLM_REASONING_EFFORT: str = ""  # "" | none | low | medium | high

    # MLflow tracing / observability (best practice).
    MLFLOW_TRACING_ENABLED: bool = False
    MLFLOW_TRACKING_URI: str = "databricks"  # "databricks" in-workspace; "" disables remote
    MLFLOW_EXPERIMENT: str = ""  # e.g. /Shared/selfservice-agent; blank => default
    # Delta table (catalog.schema.table) for agent feedback keyed by trace_id.
    MLFLOW_FEEDBACK_TABLE: str = ""
    
    # Poller Settings
    POLLER_INTERVAL_SECONDS: int = 5  # How often to poll for new requests
    POLLER_BATCH_SIZE: int = 50  # Max requests to process per poll cycle
    POLLER_MAX_CONCURRENT: int = 10  # Max parallel request processing
    POLLER_LOCK_TIMEOUT_MINUTES: int = 5  # Lock timeout for normal operations
    POLLER_LOCK_TIMEOUT_LONG_RUNNING_MINUTES: int = 30  # Lock timeout for provisioning
    POLLER_HEARTBEAT_INTERVAL_SECONDS: int = 300  # How often to heartbeat locks (5 minutes)
    # When True, elect a single poller leader cluster-wide via a Postgres
    # advisory lock so only one replica processes work (no thundering herd /
    # double cron spawns). No-op on SQLite (single process). Set False to force
    # every replica to poll (legacy behavior; correctness still held by locks).
    POLLER_LEADER_ELECTION: bool = True

    # Recycle pooled DB connections after this many seconds. Default 30 min,
    # comfortably under Lakebase's OAuth token lifetime so connections are
    # refreshed (with a new token) before the server-side auth lapses.
    DB_POOL_RECYCLE_SECONDS: int = 1800
    
    # Agent Settings
    AGENT_ENABLED: bool = True
    AGENT_MAX_ITERATIONS: int = 10
    # Knowledge lookups (context catalog, docs search) are cheap for the model
    # to fan out. Cap distinct calls per tool per turn; duplicates are skipped
    # even under the cap. After the budget is hit the runner synthesizes an
    # answer from results already in hand instead of looping.
    AGENT_MAX_LOOKUP_CALLS: int = 3
    # The authoring studio needs a bigger budget than a runtime turn: one design
    # turn legitimately spends ~9 calls (building blocks, research, preview,
    # validate, save draft, save tests, run tests, then a fix + re-save), so the
    # runtime cap of 10 left no room to finish and the agent stopped after saving.
    AGENT_AUTHORING_MAX_ITERATIONS: int = 18
    # Output ceiling for one LLM turn, INCLUDING tool-call arguments. Authoring a
    # workflow emits a whole graph_spec plus the runtime playbook inside a single
    # `save_workflow_draft` call, which blew past the old 2000-token default; the
    # arguments came back cut off mid-JSON and reached the tool as {} ("Field
    # required: key, graph_spec"). Raise this if a big save still truncates.
    AGENT_MAX_RESPONSE_TOKENS: int = 12000
    AGENT_TIMEOUT_SECONDS: int = 60
    # Per-tool output cap (chars). Prevents a single chatty tool (e.g. system
    # tables, audit logs, table lists) from blowing the model's context window.
    # ~25k chars ≈ ~6-8k tokens, generous enough for most "get_*" responses.
    AGENT_MAX_TOOL_OUTPUT_CHARS: int = 25000
    # Soft cap for total prompt size across all messages. When exceeded, the
    # runner replaces the oldest tool messages with placeholders before the
    # next LLM call. ~600k chars ≈ ~150k tokens, well under typical 1M limits.
    AGENT_MAX_PROMPT_CHARS: int = 600000
    # V2 ToolExecutor: when False (default) the agent-tool OPA package
    # (`data.agent.tools`) runs in SHADOW mode — decisions are evaluated and
    # logged but never block a tool call. Flip to True to ENFORCE (deny +
    # approval gates actually halt mutating tools). Kept off until the
    # `data.agent.tools` policy is tuned against real traffic.
    AGENT_TOOL_OPA_ENFORCE: bool = False

    # --- User context ("the user model") -------------------------------
    # The agent reads a cached per-user context blob on every turn so it doesn't
    # have to ask who the caller is. Assembly is too slow to run inline (the
    # identity-group lookup alone can take 30s+), so it is cached in
    # ``user_profiles`` and served stale-while-revalidate.
    USER_CONTEXT_TTL_MINUTES: int = 30
    # Refresh once a row is older than this share of the TTL, rather than waiting
    # for expiry. Without it, warming on page load would usually be a no-op (the
    # row is still technically valid) and the user's first message would be the
    # thing that triggers the refresh — exactly what we're trying to avoid.
    USER_CONTEXT_REFRESH_AHEAD_PCT: int = 50
    # Floor between two refreshes of the same profile. Warming fires from several
    # places (app boot, chat mount, poller); this keeps a reload-mashing user from
    # triggering one identity-provider round trip per page load.
    USER_CONTEXT_MIN_REFRESH_SECONDS: int = 60
    # A refresh that started longer ago than this is presumed dead (replica
    # restarted mid-flight) and its lock is reclaimed.
    USER_CONTEXT_REFRESH_LOCK_MINUTES: int = 10
    # The poller pre-warms profiles for users seen within this many days, so a
    # returning user is hot before they even open the app.
    USER_CONTEXT_PREWARM_DAYS: int = 7
    # Cap for the rendered prompt block. A user in hundreds of groups must not
    # crowd out the rest of the system prompt.
    USER_CONTEXT_MAX_CHARS: int = 2000
    # How many recent requests / approvals / chat asks to summarize per section.
    USER_CONTEXT_ACTIVITY_LIMIT: int = 5
    # Which sections to assemble, in render order. Trim this to drop an expensive
    # or irrelevant one without a code change.
    USER_CONTEXT_SECTIONS: str = "identity,activity,groups"

    @property
    def user_context_sections(self) -> list:
        raw = (self.USER_CONTEXT_SECTIONS or "").strip()
        if not raw:
            return []
        return [s.strip() for s in raw.split(",") if s.strip()]

    # Chat transcripts are persisted server-side (``chat_sessions``); prune rows
    # older than this so the table doesn't grow without bound.
    CHAT_SESSION_RETENTION_DAYS: int = 90

    # No-code workflow (Workflow) authoring lock. When True, all in-place authoring
    # of workflows is disabled — create/update/publish/unpublish/delete/rollback
    # via the API, and the agent's `save_workflow_draft`/`publish_workflow` tools.
    # The ONLY way to change workflows in a locked environment is an all-or-nothing
    # bundle IMPORT (the env-promotion path); reads, export, validate, and dry-run
    # stay available. Set True in production so workflows are built+proven in lower
    # envs and promoted as a vetted bundle, never hand-edited live.
    WORKFLOW_AUTHORING_LOCKED: bool = False

    # Workflow tests (Workflow Studio -> Tests). A test run starts the real agent
    # against a workflow's own instructions with the ToolExecutor in dry_run, so it
    # is an agent-invocation surface: it costs model calls and it is rate-limited
    # and role-gated on top of the sandbox.
    WORKFLOW_TESTS_ENABLED: bool = True
    # When True the authoring assistant runs the cases it writes and waits for
    # verdicts in the same turn. False = it saves them and stops; the admin runs
    # them from the Tests tab (handy for demos, where a run takes minutes).
    WORKFLOW_TESTS_AUTO_RUN: bool = True
    # Cases executed concurrently within one run group. Each case is a full agent
    # conversation, so this multiplies model load — keep it small.
    WORKFLOW_TEST_CONCURRENCY: int = 2
    # Hard ceiling per case (agent + judge). A wedged case must not hold a run
    # group open forever; it is recorded as an error instead.
    WORKFLOW_TEST_TIMEOUT_SECONDS: int = 180
    # Judge score at or above which a case counts as passing.
    WORKFLOW_TEST_PASS_THRESHOLD: int = 70
    # Cases one admin may launch per hour (counted across run groups).
    WORKFLOW_TEST_RUNS_PER_HOUR: int = 60
    # When True, publishing is *blocked* while any enabled test case is failing or
    # has never run. Default warns instead: a hard block on a non-deterministic
    # judge would strand authors whose workflow is actually fine.
    WORKFLOW_TESTS_BLOCK_PUBLISH: bool = False

    # Open Policy Agent (governance / Rego)
    # Empty OPA_URL → app starts an embedded `opa run --server` child process
    # (see `app.providers.opa.server_manager`) and routes evaluations there.
    # Set OPA_URL (e.g. http://opa:8181) to disable the embedded server and
    # talk to an externally managed OPA. Set OPA_EMBEDDED_ENABLED=false to
    # opt out of the embedded server entirely and force per-call CLI mode.
    OPA_URL: str = ""
    OPA_BINARY_PATH: str = ""
    OPA_EMBEDDED_ENABLED: bool = True
    OPA_POLICIES_DIR: str = "policies"
    # Require a reachable OPA server (embedded or remote) — refuse to fall back
    # to per-call CLI evaluation. Leave False for local dev; set True in any
    # non-dev environment so a missing/failed OPA server fails loudly instead of
    # silently degrading to a slow, event-loop-blocking per-call CLI.
    OPA_REQUIRE_SERVER: bool = False
    
    # Calendar Settings
    EVENT_CALENDAR_URL: str = ""
    EVENT_SYNC_CRON: str = "0 * * * *"
    
    # Data Asset Settings
    # Comma-separated list of Unity Catalog catalogs to scan for governed data
    # (dataset-tag discovery + the data-asset cache sync). BLANK = scan every
    # catalog the service principal can see (minus system/samples), which is the
    # historical behavior. Set this to pin scanning to specific catalogs, e.g.
    # "enterprise_prod, finance_prod". Whitespace around each name is trimmed.
    # Editable in Admin -> Settings.
    SCAN_CATALOGS: str = os.getenv("SCAN_CATALOGS", "")
    # Tag name used to resolve human/team data owner instead of the service principal owner.
    # Default is "data_owner". If blank or not present on an asset, falls back to the direct owner.
    # Editable in Admin -> Settings.
    DATA_ASSET_OWNER_TAG: str = os.getenv("DATA_ASSET_OWNER_TAG", "data_owner")
    # Tag naming the system a table's data comes from (e.g. "SAP"), shown with
    # answers the assistant computes from it. Editable in Admin -> Settings.
    DATA_ASSET_SOURCE_SYSTEM_TAG: str = os.getenv("DATA_ASSET_SOURCE_SYSTEM_TAG", "source_system")
    DATA_ASSET_SYNC_CRON: str = "0 * * * *"
    # How far back the sync looks in system.access.table_lineage for dashboards
    # that read each metric view (lineage keeps a rolling year). A dashboard
    # nobody opened in this window isn't listed. Editable in Admin -> Settings.
    DATA_ASSET_LINEAGE_LOOKBACK_DAYS: int = int(os.getenv("DATA_ASSET_LINEAGE_LOOKBACK_DAYS", "90"))
    # Also record the dashboards that read each table or view directly (one more
    # lineage query per sync). Editable in Admin -> Settings.
    DATA_ASSET_TABLE_DASHBOARD_LINEAGE: bool = os.getenv("DATA_ASSET_TABLE_DASHBOARD_LINEAGE", "true").lower() == "true"
    # Discover star rating (app/services/asset_rating.py). Relative weights of
    # each signal; 0 leaves a signal out. Editable in Admin -> Settings.
    DISCOVER_RATING_WEIGHT_CERTIFIED: int = int(os.getenv("DISCOVER_RATING_WEIGHT_CERTIFIED", "30"))
    DISCOVER_RATING_WEIGHT_QUALITY: int = int(os.getenv("DISCOVER_RATING_WEIGHT_QUALITY", "25"))
    DISCOVER_RATING_WEIGHT_POPULARITY: int = int(os.getenv("DISCOVER_RATING_WEIGHT_POPULARITY", "25"))
    DISCOVER_RATING_WEIGHT_FRESHNESS: int = int(os.getenv("DISCOVER_RATING_WEIGHT_FRESHNESS", "20"))
    DISCOVER_RATING_WEIGHT_DOCUMENTED: int = int(os.getenv("DISCOVER_RATING_WEIGHT_DOCUMENTED", "0"))
    DISCOVER_RATING_WEIGHT_OWNER: int = int(os.getenv("DISCOVER_RATING_WEIGHT_OWNER", "0"))
    # Window for the readers count and the ADOC pass rate, read at each sync.
    DISCOVER_RATING_LOOKBACK_DAYS: int = int(os.getenv("DISCOVER_RATING_LOOKBACK_DAYS", "30"))
    # Days after which a table's freshness score halves.
    DISCOVER_RATING_FRESHNESS_HALF_LIFE_DAYS: int = int(os.getenv("DISCOVER_RATING_FRESHNESS_HALF_LIFE_DAYS", "30"))
    # Most metric view definitions Discover reads, as the user, to find the metric
    # views built on a table ("Modeled in metric views"). Editable in Admin -> Settings.
    DISCOVER_MODELED_IN_SCAN_LIMIT: int = int(os.getenv("DISCOVER_MODELED_IN_SCAN_LIMIT", "100"))
    # Most rows the Discover "Data preview" reads (as the user, via the SQL
    # warehouse) for a table or view; clamped to 1..5000 at read time.
    # Editable in Admin -> Settings.
    DISCOVER_PREVIEW_ROW_LIMIT: int = int(os.getenv("DISCOVER_PREVIEW_ROW_LIMIT", "500"))
    # Most assets one user can pin in Discover. Editable in Admin -> Settings.
    DISCOVER_MAX_PINS: int = int(os.getenv("DISCOVER_MAX_PINS", "50"))
    # Who approves a "Claim this data" / "Release claim" request when the domain it
    # lands in names no business owner in Databricks Discover. Blank = the metadata
    # governance approver group. Editable in Admin -> Settings; see
    # app/services/discover_claims.py.
    DISCOVER_CLAIM_APPROVER_GROUP: str = os.getenv("DISCOVER_CLAIM_APPROVER_GROUP", "")
    # Tag keys that hide an asset from Discover and the agent's catalog search
    # when present (any value, case-insensitive) on its catalog, schema, the
    # asset itself or any column. Empty = nothing hidden. Editable in Admin ->
    # Settings; see app/services/discover_visibility.py.
    DISCOVER_HIDDEN_TAG_KEYS: List[str] = Field(default_factory=list)
    # The data-asset sync also caches the account's workspace list
    # (system.access.workspaces_latest), read as the same governance SP, so
    # list_workspaces answers without a warehouse round trip. Older than the max
    # age, the tool goes back to its live OBO query. Keep the max age above the
    # sync interval. Editable in Admin -> Settings.
    WORKSPACE_CACHE_ENABLED: bool = os.getenv("WORKSPACE_CACHE_ENABLED", "true").lower() == "true"
    WORKSPACE_CACHE_MAX_AGE_MINUTES: int = int(os.getenv("WORKSPACE_CACHE_MAX_AGE_MINUTES", "180"))
    # Data contract (ODCS) sync. Rediscovers 'dataset'-tagged tables and redrafts
    # their ODCS contracts. This calls the LLM once per dataset, so it is heavier
    # than the data-asset cache sync — default OFF (empty = manual "Sync Data
    # Contracts" button only). Set a cron (e.g. "0 6 * * *" for daily 6am UTC) to
    # keep contracts fresh automatically. Editable in Admin -> Settings.
    CONTRACT_SYNC_CRON: str = os.getenv("CONTRACT_SYNC_CRON", "")

    # Preview features tracker. A daily sync reads each target workspace's
    # Settings v2 metadata (Beta / Public Preview / Private Preview) and values,
    # plus the docs release-notes feed for account-level previews and docs
    # links. Empty cron = sync only when "Sync now" is clicked. Editable in
    # Admin -> Settings -> Preview Features.
    PREVIEW_FEATURE_SYNC_CRON: str = os.getenv("PREVIEW_FEATURE_SYNC_CRON", "0 6 * * *")
    PREVIEW_FEATURE_FEED_URL: str = os.getenv(
        "PREVIEW_FEATURE_FEED_URL", "https://docs.databricks.com/aws/en/feed.xml"
    )
    PREVIEW_FEATURE_SITEMAP_URL: str = os.getenv(
        "PREVIEW_FEATURE_SITEMAP_URL", "https://docs.databricks.com/aws/en/sitemap.xml"
    )
    # Parallel setting reads per workspace (a workspace lists ~150 previews).
    PREVIEW_FEATURE_SYNC_CONCURRENCY: int = int(os.getenv("PREVIEW_FEATURE_SYNC_CONCURRENCY", "8"))
    # A feature no workspace lists for this many syncs in a row is archived as retired.
    PREVIEW_FEATURE_RETIRE_AFTER_SYNCS: int = int(os.getenv("PREVIEW_FEATURE_RETIRE_AFTER_SYNCS", "3"))
    # Who is emailed (and assigned the approval) when a preview is requested.
    # Blank = no email; the approval stays in the Application Admin inbox only.
    PREVIEW_FEATURE_WORKSPACE_APPROVER_EMAIL: str = os.getenv(
        "PREVIEW_FEATURE_WORKSPACE_APPROVER_EMAIL", ""
    )
    PREVIEW_FEATURE_ACCOUNT_APPROVER_EMAIL: str = os.getenv(
        "PREVIEW_FEATURE_ACCOUNT_APPROVER_EMAIL", ""
    )

    # Sentinel Settings
    ENFORCEMENT_SENTINEL_CRON: str = "*/30 * * * *"  # Cron schedule to automatically run sentinel (empty = disabled)
    # Safeguard: a scheduled sentinel run is skipped while a prior run is still
    # in flight (PENDING/PROCESSING). If a run gets orphaned (worker died, lock
    # expired) it would otherwise stall scheduling forever. A run whose lock has
    # expired AND that hasn't been updated within this many minutes is treated as
    # stale and no longer blocks new scheduled runs.
    ENFORCEMENT_SENTINEL_STALE_MINUTES: int = int(os.getenv("ENFORCEMENT_SENTINEL_STALE_MINUTES", "45"))
    # Delete OmniGuard scan runs (with their findings, audit rows and checkpoints) older than this many
    # days; 0 keeps every run. See app.services.sentinel_retention.
    ENFORCEMENT_SENTINEL_RETENTION_DAYS: int = int(os.getenv("ENFORCEMENT_SENTINEL_RETENTION_DAYS", "0"))
    # Governance digest: HIGH-severity violations email governance admins
    # immediately (on transition); everything else is rolled into a once-per-day
    # digest. The digest is "anchored" — it goes out on the first sentinel run at or
    # after this local hour on a new calendar day (in ENFORCEMENT_DIGEST_TIMEZONE),
    # so cadence changes (e.g. */30) don't produce duplicate or skipped digests.
    ENFORCEMENT_DIGEST_HOUR_LOCAL: int = int(os.getenv("ENFORCEMENT_DIGEST_HOUR_LOCAL", "7"))
    ENFORCEMENT_DIGEST_TIMEZONE: str = os.getenv("ENFORCEMENT_DIGEST_TIMEZONE", "America/Los_Angeles")
    # Max concurrent units of work during a sentinel scan (resource handler
    # discovery + per-resource OPA evaluation). Bounds fan-out so we don't spawn
    # an unbounded number of OPA subprocesses / SDK calls at once. Set to 1 to
    # fully serialize (the pre-parallelization behavior).
    SENTINEL_SCAN_CONCURRENCY: int = int(os.getenv("SENTINEL_SCAN_CONCURRENCY", "5"))
    # How many target workspaces to scan CONCURRENTLY. Workspaces are independent
    # (own client, own dedicated thread pool), so scanning them in parallel makes
    # a run's wall-clock ~= the slowest workspace instead of the SUM of all of
    # them. Kept modest by default to bound peak memory (findings from several
    # workspaces held at once) and simultaneous SDK load. 1 = serial (old
    # behavior).
    SENTINEL_WORKSPACE_CONCURRENCY: int = int(os.getenv("SENTINEL_WORKSPACE_CONCURRENCY", "3"))
    # Notebook discovery walks the ENTIRE workspace tree (/Users + /Shared,
    # recursive) — by far the most expensive handler on a large workspace and,
    # in practice, the dominant cost of a whole scan. OFF by default: the scan
    # skips the notebook handler entirely. An Application Admin can flip this on under
    # Admin -> Settings (no redeploy) if notebook-targeting policies are needed.
    SENTINEL_SCAN_NOTEBOOKS: bool = os.getenv("SENTINEL_SCAN_NOTEBOOKS", "false").lower() == "true"
    # Hard cap on how long a SINGLE workspace's scan (auth probe + resource
    # discovery + OPA evaluation) may run before the sentinel gives up on it,
    # records a structured "timeout" failure, and moves on to the next workspace.
    # DISABLED BY DEFAULT (0). This wall-clock cap abandons a workspace whose scan
    # exceeds it, contributing ZERO findings for that workspace — which on a large
    # workspace (many notebooks/jobs) that legitimately takes many minutes looks
    # like the sentinel suddenly "detecting <1% of failures". Before this cap
    # existed the scan simply ran to completion (slow but correct). True infinite
    # hangs are ALREADY prevented by SENTINEL_SDK_HTTP_TIMEOUT_SECONDS (every SDK
    # call is individually bounded), so the wall-clock cap is not needed to keep
    # the app alive and only causes false-negative "timeout" failures. Leave it 0
    # unless you have a specific runaway workspace to bound; set a generous value
    # (e.g. 3600) as a pure backstop if so.
    SENTINEL_WORKSPACE_SCAN_TIMEOUT_SECONDS: int = int(
        os.getenv("SENTINEL_WORKSPACE_SCAN_TIMEOUT_SECONDS", "0")
    )
    # Per-HTTP-call timeout for the sentinel's OWN workspace clients — separate
    # from (and longer than) the app-wide DATABRICKS_HTTP_TIMEOUT_SECONDS. A
    # sentinel scan runs many calls against remote/locked-down workspaces where a
    # single list/get can legitimately be slow, so it gets more headroom. This is
    # safe ONLY because sentinel discovery runs on its OWN dedicated thread pool
    # (see sentinel.py) — a slow sentinel call can't starve the shared pool that
    # ordinary state-machine requests use. This bounds ONE call; the whole
    # workspace scan is still capped by SENTINEL_WORKSPACE_SCAN_TIMEOUT_SECONDS.
    # 0 = fall back to the app-wide default.
    SENTINEL_SDK_HTTP_TIMEOUT_SECONDS: int = int(
        os.getenv("SENTINEL_SDK_HTTP_TIMEOUT_SECONDS", "300")
    )
    # A single sentinel run scans every configured target workspace for
    # workspace-scoped resources (compute, jobs, apps, ...). Data certification is
    # catalog/metastore-scoped (Unity Catalog is not workspace-specific), so it
    # runs ONCE against a single "certification" workspace rather than per
    # workspace. This names the target workspace whose client runs that pass;
    # blank = the app's own home workspace (settings.DATABRICKS_*). The DQ
    # warehouse + ADOC schema always come from the global settings.
    SENTINEL_DATA_CERT_WORKSPACE: str = os.getenv("SENTINEL_DATA_CERT_WORKSPACE", "")
    # Names of the workspaces OmniGuard scans, picked from the workspaces on
    # Admin -> Settings -> Service Principals (Admin -> Settings -> OmniGuard).
    # Empty = every one of those workspaces.
    SENTINEL_MONITORED_WORKSPACES: List[str] = []
    # Automated App policy enforcement
    SENTINEL_AUTO_ENFORCE_APPS: bool = os.getenv("SENTINEL_AUTO_ENFORCE_APPS", "false").lower() == "true"
    SENTINEL_AUTO_ENFORCE_MAX_APPS_PER_RUN: int = int(os.getenv("SENTINEL_AUTO_ENFORCE_MAX_APPS_PER_RUN", "3"))
    SENTINEL_PROTECTED_APP_NAMES: str = os.getenv("SENTINEL_PROTECTED_APP_NAMES", "")
    # New-app approval (apps policy rule ``new_app_not_allowlisted``): apps created
    # on or after SENTINEL_NEW_APPS_SINCE (YYYY-MM-DD, UTC; blank = rule off) must
    # be on the allowlist in ANY environment. The toggle lets OmniGuard stop such
    # apps' compute automatically, separately from SENTINEL_AUTO_ENFORCE_APPS.
    SENTINEL_NEW_APPS_SINCE: str = os.getenv("SENTINEL_NEW_APPS_SINCE", "")
    SENTINEL_AUTO_ENFORCE_NEW_APPS: bool = os.getenv("SENTINEL_AUTO_ENFORCE_NEW_APPS", "false").lower() == "true"
    # Owner notices (app/services/omniguard_notice.py). The From address for every
    # OmniGuard email (owner notices, HIGH alerts, digest); blank = the platform's
    # notification sender. With SES it must be a verified identity.
    SENTINEL_NOTIFY_FROM: str = os.getenv("SENTINEL_NOTIFY_FROM", "")
    # When a resource's creator isn't an email address (a service principal's
    # application id), its owner notice goes to the address in this tag instead.
    SENTINEL_TECHNICAL_CONTACT_TAG: str = os.getenv("SENTINEL_TECHNICAL_CONTACT_TAG", "technical_contact")
    SENTINEL_OWNER_NOTICE_SUBJECT: str = _notifications.get(
        "omniguard_notice_subject", os.getenv("SENTINEL_OWNER_NOTICE_SUBJECT", "")
    )
    SENTINEL_OWNER_NOTICE_BODY: str = _notifications.get(
        "omniguard_notice_body", os.getenv("SENTINEL_OWNER_NOTICE_BODY", "")
    )

    # Retry Settings
    DEFAULT_MAX_RETRIES: int = 3
    TERRAFORM_MAX_RETRIES: int = 2
    API_MAX_RETRIES: int = 3
    DB_MAX_RETRIES: int = 5

    # Terramate API Provisioning Settings
    TERRAMATE_API_URL: str = os.getenv("TERRAMATE_API_URL", "http://localhost:8000")
    TERRAMATE_HTTP_TIMEOUT_SECONDS: int = int(os.getenv("TERRAMATE_HTTP_TIMEOUT_SECONDS", "30"))
    
    # Terraform Settings
    TERRAFORM_WORKSPACE_BASE_DIR: str = "/tmp/terraform"  # Base directory for Terraform workspaces
    TERRAFORM_TEMPLATE_DIR: str = ""  # Path to Terraform template directory (defaults to project root/terrarform_temp)
    
    # Terraform GitOps Settings
    INFRA_REPO_URL: str = "" # URL of the infrastructure git repository (used for direct Git mode)
    INFRA_REPO_BRANCH: str = "main" # Main branch for infrastructure repo
    DEFAULT_ENVIRONMENT: str = "dev" # Default environment for GitOps (dev, staging, prod)
    # Git commit author for bot-authored PRs/commits (visible to customers in
    # their git history). Defaults are brand-derived so nothing hardcodes a name.
    GIT_USERNAME: str = _branding.get("git_username", os.getenv("GIT_USERNAME", f"{_brand_short_name} Bot"))
    GIT_EMAIL: str = _branding.get("git_email", os.getenv("GIT_EMAIL", f"{_brand_slug}-bot@databricks.com"))
    GIT_SSH_KEY_PATH: str = "" # Path to SSH key for git operations
    GIT_TOKEN: str = "" # GitHub personal access token for HTTPS auth (fallback)
    GIT_TOKEN_SECRET_SCOPE: str = ""  # Databricks secret scope for PAT
    GIT_TOKEN_SECRET_KEY: str = ""  # Secret key name for PAT
    
    # Volume-based GitOps Settings (recommended - avoids IP allowlist issues)
    # When GITOPS_MODE is "volume", requests are written to a Unity Catalog Volume
    # and a GitHub Actions workflow polls the volume to create PRs
    GITOPS_MODE: str = "volume"  # "volume" (recommended) or "direct" (requires Git access)
    # Use a UC path (e.g. /Volumes/catalog/schema/gitops_requests) when running ON Databricks.
    # For local dev or non-Databricks runs, use a local directory (e.g. ./gitops_volume or /tmp/gitops_volume).
    GITOPS_VOLUME_PATH: str = "/Volumes/main/default/gitops_requests"  # UC or local path

    # IDP (Identity Provider) Settings
    # SECRET: Set in .env file
    IDP_BASE_URL: str = ""  # Base URL for IDP API
    IDP_API_KEY: str = ""  # SECRET: Set in .env

    # Identity-group provider (vendor-neutral membership management).
    # noop (default, records-only) | rest (SCIM/REST) | lmws (legacy LMWS/FWS-API).
    IDENTITY_PROVIDER: str = "noop"
    # UC tag keys that map an asset to its access/approver group (configurable so
    # customers use their own tagging conventions instead of hardcoded names).
    ACCESS_GROUP_TAG_KEY: str = "access_group"
    APPROVER_GROUP_TAG_KEY: str = "approver_group"
    # Generic REST/SCIM identity backend (used when IDENTITY_PROVIDER=rest).
    IDENTITY_REST_BASE_URL: str = ""
    IDENTITY_REST_TOKEN: str = ""
    IDENTITY_REST_ADD_PATH: str = ""
    IDENTITY_REST_REMOVE_PATH: str = ""
    IDENTITY_REST_GROUP_PATH: str = ""
    IDENTITY_REST_MEMBER_PATH: str = ""

    # LMWS / FWS-API Group Management (legacy; only used when IDENTITY_PROVIDER=lmws)
    # Group/user management runs as a Databricks job (classic compute) against
    # the vendored LMWS notebook. The notebook reads the service-account
    # credentials from this Databricks secret scope (keys: username/password)
    # cluster-side; the app never reads these creds itself. See
    # app/providers/lmws/.
    LMWS_SECRET_SCOPE: str = "lmws"  # Databricks secret scope (keys: username, password)
    # LMWS / FWS-API base URLs. Optional and NOT hardcoded in the notebook — the
    # app passes them to the job as widgets. Empty by default; set per deployment
    # via databricks.yml (see the dev target). When blank the LMWS actions that
    # need them fail with a clear "not configured" error.
    LMWS_AUTHN_URL: str = ""   # e.g. https://<gateway>/iam/v1/lmwsrest-authn
    LMWS_REST_URL: str = ""    # e.g. https://<gateway>/iam/v1/lmws-rest/publicAPIrest
    LMWS_CACHE_URL: str = ""   # e.g. https://<gateway>/iam/v1/lmws-rest/listCacheInfo
    LMWS_FWS_URL: str = ""     # e.g. https://<gateway>/iam/v1/fws-api/entitlement
    # Compute target for LMWS jobs. The notebook is API-only (no Spark), so
    # serverless is the cheaper, faster default and avoids classic cold-starts.
    # Flip to False (runtime-editable in Admin -> Settings) to force classic
    # compute — e.g. if the LMWS/FWS-API gateway is only reachable from a
    # network-pinned classic cluster. When False, the DATABRICKS_JOB_* settings
    # (cluster id / instance pool / node type) select the classic target.
    LMWS_USE_SERVERLESS: bool = True
    LMWS_JOB_TIMEOUT_SECONDS: int = 1800  # Job-level timeout for an LMWS action run
    LMWS_DEFAULT_JUSTIFICATION: str = "Automated via Databricks job"
    LMWS_DEFAULT_CLONE_SOURCE: str = ""  # Default clone source for createSPGroup (set per-deployment)
    # Domain appended to the requester CN for createSPGroup's notificationCallBack
    # email (e.g. "example.com"; set per-deployment). Required for createSPGroup.
    LMWS_NOTIFICATION_EMAIL_DOMAIN: str = ""
    # Inline (agent-tool) read path polling: how long a stateless tool will
    # wait for a job-backed read (list_retrieve / member_retrieve) before
    # giving up. State-machine writes poll across ticks instead.
    LMWS_INLINE_POLL_INTERVAL_SECONDS: int = 5
    LMWS_INLINE_MAX_WAIT_SECONDS: int = 300

    # --- Native (in-app) LMWS read path (experimental) ------------------
    # When the LMWS/FWS-API gateway is reachable directly from the app's
    # runtime (not only from a job cluster), the read-only lookup tools can
    # call it in-process instead of submitting a Databricks job. This removes
    # the job cold-start/poll latency for `member_lookup` / `group_lookup`.
    #
    # Credentials: the username matches the vendored notebook; the PASSWORD is
    # read at runtime from the SAME Databricks secret scope the notebook uses
    # (``LMWS_SECRET_SCOPE`` / key ``LMWS_PASSWORD_SECRET_KEY``) via the app's
    # own service principal — the exact pattern already used for the GitHub PAT
    # and SES creds (see ``app.core.workspaces._read_secret``). So no plaintext
    # injection and no new secret: the app SP just needs READ on that scope
    # (which it already has). ``LMWS_SERVICE_PASSWORD`` is an OPTIONAL escape
    # hatch (e.g. local dev where the scope isn't reachable); when set it wins.
    # Master switch (runtime-editable): when True (default), ALL LMWS operations
    # — reads (member/list retrieve), membership writes (add/remove/update), and
    # the group/SPAC lifecycle actions — run via the in-app native client
    # (direct HTTP to the gateway) instead of submitting a Databricks job. Flip
    # to False to fall back to the serverless (job-backed) harness — no redeploy,
    # instant revert — for gateways only reachable from a network-pinned cluster.
    LMWS_NATIVE: bool = True
    LMWS_SERVICE_USERNAME: str = os.getenv("LMWS_SERVICE_USERNAME", "edhapisvc")
    LMWS_PASSWORD_SECRET_KEY: str = os.getenv("LMWS_PASSWORD_SECRET_KEY", "edhapisvc")
    LMWS_SERVICE_PASSWORD: str = os.getenv("LMWS_SERVICE_PASSWORD", "")  # optional override
    # TLS verification for the direct calls. Defaults to False to match the
    # vendored notebook (the internal gateway presents an internal CA);
    # flip on where the gateway chain is trusted by the app runtime.
    LMWS_NATIVE_VERIFY_TLS: bool = False
    LMWS_NATIVE_TIMEOUT_SECONDS: int = 30  # Per-request HTTP timeout for direct calls
    
    # Notification Settings
    GOVERNANCE_EMAIL_GROUP: str = _notifications.get("governance_email_group", os.getenv("GOVERNANCE_EMAIL_GROUP", "data-governance@example.com"))

    # Rejection notice to the requester. Nothing else closes this loop: a denied
    # request ends on the graph's terminal rejection node, which writes a fact and
    # stops. Admin -> Settings can reword or disable it.
    REJECTION_NOTIFY_REQUESTER: bool = _notifications.get("rejection_notify_requester", True)
    REJECTION_NOTIFY_SUBJECT: str = _notifications.get(
        "rejection_notify_subject", os.getenv("REJECTION_NOTIFY_SUBJECT", "")
    )
    REJECTION_NOTIFY_BODY: str = _notifications.get(
        "rejection_notify_body", os.getenv("REJECTION_NOTIFY_BODY", "")
    )
    
    # Email Provider Selection
    NOTIFICATION_EMAIL_PROVIDER: str = "smtp" # "smtp", "ses", "mock"
    
    # SMTP Settings
    NOTIFICATION_EMAIL_SMTP_HOST: str = ""  # SMTP host for email notifications
    NOTIFICATION_EMAIL_SMTP_PORT: int = 587
    NOTIFICATION_EMAIL_SMTP_USER: str = ""  # SECRET: Set in .env
    NOTIFICATION_EMAIL_SMTP_PASSWORD: str = ""  # SECRET: Set in .env
    
    # SES Settings
    # Email is sent in-process via boto3. Authentication uses IAM credentials
    # (access key id + secret access key) stored in a Databricks secret scope —
    # NOT dbutils service credentials, which are unavailable from a serverless
    # Databricks App. See get_ses_aws_credentials() below.
    NOTIFICATION_EMAIL_SES_REGION: str = "us-west-2"
    NOTIFICATION_EMAIL_SES_SOURCE: str = "" # Source email address (must be SES-verified)
    # Databricks secret scope holding the AWS IAM credentials. Only the SCOPE is
    # environment-specific (passed via databricks.yml per target); the key names
    # follow a fixed convention so they never have to be configured.
    NOTIFICATION_EMAIL_SES_SECRET_SCOPE: str = ""  # Databricks secret scope
    NOTIFICATION_EMAIL_SES_ACCESS_KEY_ID_SECRET_KEY: str = "aws_access_key_id"  # convention
    NOTIFICATION_EMAIL_SES_SECRET_ACCESS_KEY_SECRET_KEY: str = "aws_secret_access_key"  # convention
    NOTIFICATION_EMAIL_SES_SESSION_TOKEN_SECRET_KEY: str = ""  # optional key for AWS session token (temp creds)
    # Legacy: Databricks service credential name (dbutils-based). No longer used
    # by the in-app boto3 path; kept for backward compatibility / reference.
    NOTIFICATION_EMAIL_SES_CREDENTIAL: str = ""
    
    NOTIFICATION_SLACK_WEBHOOK_URL: str = ""  # SECRET: Set in .env
    NOTIFICATION_TEAMS_WEBHOOK_URL: str = ""  # SECRET: Set in .env
    
    # GitHub Settings
    # SECRET: Set in .env file
    GITHUB_TOKEN: str = ""  # SECRET: Set in .env
    GITHUB_ORG: str = ""  # GitHub organization name
    # Web base URL for user-facing GitHub deep-links (native "request access" /
    # "request to join team" pages). Enterprise Cloud = https://github.com;
    # override for a self-hosted GitHub Enterprise Server host.
    GITHUB_WEB_BASE_URL: str = "https://github.com"

    # review_databricks_app_code workflow tool (Admin -> Settings -> App Code
    # Review). Defaults and their rationale live in default_config.py.
    APP_CODE_REVIEW_RUBRIC: str = _app_code_review.get("rubric", "")
    APP_CODE_REVIEW_MAX_ARCHIVE_MB: int = _app_code_review.get("max_archive_mb", 25)
    APP_CODE_REVIEW_MAX_TOTAL_KB: int = _app_code_review.get("max_total_kb", 3000)
    APP_CODE_REVIEW_MAX_FILE_KB: int = _app_code_review.get("max_file_kb", 200)
    APP_CODE_REVIEW_MAX_TURNS: int = _app_code_review.get("max_turns", 20)
    APP_CODE_REVIEW_TIME_LIMIT_SECONDS: int = _app_code_review.get("time_limit_seconds", 900)
    APP_CODE_REVIEW_MODEL: str = _app_code_review.get("model", "")
    APP_CODE_REVIEW_REASONING_EFFORT: str = _app_code_review.get("reasoning_effort", "")

    # Duplicate-request check before a workflow is submitted (Admin -> Settings ->
    # Agent). Defaults and their rationale live in default_config.py.
    DUPLICATE_CHECK_ENABLED: bool = _duplicate_check.get("enabled", True)
    DUPLICATE_CHECK_LOOKBACK_DAYS: int = _duplicate_check.get("lookback_days", 14)
    DUPLICATE_CHECK_STATUSES: List[str] = list(_duplicate_check.get("statuses", []))

    # Access Rules (Admin -> Settings -> Access Rules). Defaults and their
    # rationale live in default_config.py.
    RBAC_ENVIRONMENTS: List[dict] = copy.deepcopy(_rbac.get("environments", []))
    RBAC_UC_SHEET_PATTERN: str = _rbac.get("uc_sheet_pattern", "UC_Securables_RBAC_{suffix}")
    RBAC_WS_SHEET_PATTERN: str = _rbac.get("ws_sheet_pattern", "WS_Securables_RBAC_{suffix}")
    RBAC_METASTORE_SHEET: str = _rbac.get("metastore_sheet", "UC_metastore_RBAC")
    RBAC_METASTORE_EXPORT_PATH: str = _rbac.get("metastore_export_path", "")
    RBAC_EXPORT_CRON: str = _rbac.get("export_cron", "0 * * * *")
    RBAC_EXPORT_ON_CHANGE: bool = _rbac.get("export_on_change", False)
    RBAC_CSV_BOM: bool = _rbac.get("csv_bom", False)
    RBAC_CSV_LINE_ENDING: str = _rbac.get("csv_line_ending", "crlf")
    RBAC_FILES_API_HOST: str = _rbac.get("files_api_host", "")
    RBAC_EXPORT_SERVICE_PRINCIPAL: str = _rbac.get("export_service_principal", "")
    RBAC_EXPORT_ARCHIVE_DAYS: int = _rbac.get("export_archive_days", 90)
    RBAC_UC_APPROVER_GROUP: str = _rbac.get("uc_approver_group", "")
    RBAC_METASTORE_APPROVER_GROUP: str = _rbac.get("metastore_approver_group", "")
    RBAC_WS_APPROVER_GROUP: str = _rbac.get("ws_approver_group", "")
    RBAC_VIEWER_ROLES: List[str] = list(_rbac.get("viewer_roles", []))
    RBAC_ALLOW_RESET: bool = _rbac.get("allow_reset", False)
    RBAC_IMPORT_REMOVE_DUPLICATES: bool = _rbac.get("import_remove_duplicates", True)
    RBAC_MAX_CHANGES_PER_COMMIT: int = _rbac.get("max_changes_per_commit", 200)
    RBAC_MIN_REASON_LENGTH: int = _rbac.get("min_reason_length", 10)
    RBAC_MIN_JUSTIFICATION_LENGTH: int = _rbac.get("min_justification_length", 20)
    RBAC_ALLOWED_PRIVILEGES: List[dict] = copy.deepcopy(_rbac.get("allowed_privileges", []))
    RBAC_SYSTEM_GROUPS: List[str] = list(_rbac.get("system_groups", []))
    RBAC_DEFAULT_OWNER: str = _rbac.get("default_owner", "")
    RBAC_NAMING_RULES: List[dict] = copy.deepcopy(_rbac.get("naming_rules", []))
    RBAC_HEADER_ALIASES: List[dict] = copy.deepcopy(_rbac.get("header_aliases", []))
    # Metadata Manager (Admin -> Settings -> Metadata Manager; ADR-0006). Defaults
    # and their rationale live in default_config.py.
    METADATA_RECONCILE_MODE: str = _metadata.get("reconcile_mode", "plan")
    METADATA_RECONCILE_CRON: str = _metadata.get("reconcile_cron", "30 * * * *")
    METADATA_RECONCILE_CATALOGS: List[str] = list(_metadata.get("reconcile_catalogs", []))
    METADATA_ENFORCE_SCHEMAS: List[str] = list(_metadata.get("enforce_schemas", []))
    METADATA_NEW_OBJECT_POLL_SECONDS: int = _metadata.get("new_object_poll_seconds", 60)
    METADATA_NEW_OBJECT_POLICY: str = _metadata.get("new_object_policy", "adopt")
    METADATA_NEW_OBJECT_QUIET_MINUTES: int = _metadata.get("new_object_quiet_minutes", 10)
    METADATA_EXEMPT_KEYS: List[str] = list(_metadata.get("exempt_keys", ["system.certification_status"]))
    METADATA_MAX_REMOVALS_PER_RUN: int = _metadata.get("max_removals_per_run", 50)
    METADATA_APPLY_CONCURRENCY: int = _metadata.get("apply_concurrency", 8)
    METADATA_ORPHAN_RETENTION_DAYS: int = _metadata.get("orphan_retention_days", 30)
    METADATA_RUN_HISTORY_DAYS: int = _metadata.get("run_history_days", 30)
    METADATA_MAX_MISSING_PERCENT: int = _metadata.get("max_missing_percent", 5)
    METADATA_MAX_ROWS_PER_READ: int = _metadata.get("max_rows_per_read", 2_000_000)
    METADATA_ADOPT_MAX_READ_AGE_MINUTES: int = _metadata.get("adopt_max_read_age_minutes", 30)
    METADATA_OWNER_TAG_KEY: str = _metadata.get("owner_tag_key", "data_owner")
    METADATA_UC_OWNER_IS_AUTHORITY: bool = _metadata.get("uc_owner_is_authority", False)
    METADATA_EDITOR_ROLES: List[str] = list(_metadata.get("editor_roles", ["Governance Admin"]))
    METADATA_BROWSE_ROLES: List[str] = list(_metadata.get("browse_roles", ["Governance Admin"]))
    METADATA_KEY_MODE: str = _metadata.get("key_mode", "open")
    METADATA_KEY_POLICIES: List[dict] = copy.deepcopy(_metadata.get("key_policies", []))
    METADATA_CLASSIFICATION_KEY: str = _metadata.get("classification_key", "classification")
    METADATA_CLASSIFICATION_LEVELS: List[str] = list(
        _metadata.get("classification_levels", ["public", "internal", "confidential", "restricted"])
    )
    METADATA_PII_KEYS: List[str] = list(_metadata.get("pii_keys", ["pii"]))
    METADATA_ENVIRONMENTS: List[dict] = copy.deepcopy(_metadata.get("environments", []))
    METADATA_PUSH_DOWN_DEFAULT: bool = _metadata.get("push_down_default", True)
    METADATA_PROMOTE_IN_ORDER: bool = _metadata.get("promote_in_order", True)
    METADATA_CONTAINER_DESCRIPTIONS: bool = _metadata.get("container_descriptions", True)
    METADATA_MAX_OBJECTS_PER_CHANGE: int = _metadata.get("max_objects_per_change", 5000)
    METADATA_ABAC_CHECK: bool = _metadata.get("abac_check", True)
    METADATA_LINT_CHECK: bool = _metadata.get("lint_check", True)
    METADATA_MIN_REASON_LENGTH: int = _metadata.get("min_reason_length", 0)
    METADATA_MIN_JUSTIFICATION_LENGTH: int = _metadata.get("min_justification_length", 10)
    METADATA_GOVERNANCE_APPROVER_GROUP: str = _metadata.get("governance_approver_group", "")
    METADATA_AI_DESCRIPTIONS: bool = _metadata.get("ai_descriptions", True)
    METADATA_AI_DESCRIPTION_ENDPOINT: str = _metadata.get("ai_description_endpoint", "")
    METADATA_AI_DESCRIPTION_MAX_COLUMNS: int = _metadata.get("ai_description_max_columns", 200)
    METADATA_AI_DESCRIPTION_BATCH_SIZE: int = _metadata.get("ai_description_batch_size", 50)
    METADATA_AI_DESCRIPTION_GUIDANCE: str = _metadata.get("ai_description_guidance", "")
    METADATA_AI_AUTO_DESCRIBE: bool = _metadata.get("ai_auto_describe", False)
    METADATA_AI_AUTO_DESCRIBE_PER_HOUR: int = _metadata.get("ai_auto_describe_per_hour", 60)

    # Requesters can't approve their own requests (any workflow). Platform-wide.
    APPROVALS_DENY_SELF_APPROVAL: bool = True

    # Break-glass: Super Admins may act on any pending approval, whoever it's
    # addressed to. Off = approvals go only to their designated approvers.
    APPROVALS_SUPER_ADMIN_BREAK_GLASS: bool = False

    # Mock User Settings (for local dev when auth headers are missing)
    MOCK_USER_EMAIL: str = "dev@example.com"
    MOCK_USER_NAME: str = "dev_user"
    MOCK_USER_ID: str = "dev_user_id"
    MOCK_USER_TOKEN: str = "" # SECRET: Set in .env (for testing OBO/PAT locally)
    
    # Cache for runtime-fetched secrets
    _git_token_cached: str = ""
    _ses_aws_credentials_cached: Optional[dict] = None

    def get_ses_aws_credentials(self) -> Optional[dict]:
        """
        Fetch AWS IAM credentials for SES from a Databricks secret scope.

        Returns a dict suitable for boto3.client(...) / boto3.Session(...):
            {
                "aws_access_key_id": "...",
                "aws_secret_access_key": "...",
                "aws_session_token": "...",   # only if a session-token key is configured
            }
        or None if the scope/keys aren't configured or the secrets can't be read.

        Replaces the dbutils service-credential provider shown in notebooks,
        which is unavailable from a serverless Databricks App.
        """
        if self._ses_aws_credentials_cached:
            return self._ses_aws_credentials_cached

        import logging
        logger = logging.getLogger(__name__)

        scope = self.NOTIFICATION_EMAIL_SES_SECRET_SCOPE
        access_key_id_key = self.NOTIFICATION_EMAIL_SES_ACCESS_KEY_ID_SECRET_KEY
        secret_access_key_key = self.NOTIFICATION_EMAIL_SES_SECRET_ACCESS_KEY_SECRET_KEY

        if not (scope and access_key_id_key and secret_access_key_key):
            logger.warning(
                "SES IAM credential lookup skipped: scope/keys not fully configured "
                "(NOTIFICATION_EMAIL_SES_SECRET_SCOPE=%r, ACCESS_KEY_ID_SECRET_KEY=%r, "
                "SECRET_ACCESS_KEY_SECRET_KEY=%r). boto3 will use the ambient AWS "
                "credential chain, which typically fails on a serverless App with "
                "'Unable to locate credentials'.",
                scope or "", access_key_id_key or "", secret_access_key_key or "",
            )
            return None

        try:
            from databricks.sdk import WorkspaceClient
            import base64

            def _read(key: str) -> str:
                secret = WorkspaceClient().secrets.get_secret(scope=scope, key=key)
                if not secret or not secret.value:
                    return ""
                # Databricks SDK returns secret values base64-encoded.
                return base64.b64decode(secret.value).decode("utf-8").strip()

            creds = {
                "aws_access_key_id": _read(access_key_id_key),
                "aws_secret_access_key": _read(secret_access_key_key),
            }

            session_token_key = self.NOTIFICATION_EMAIL_SES_SESSION_TOKEN_SECRET_KEY
            if session_token_key:
                token = _read(session_token_key)
                if token:
                    creds["aws_session_token"] = token

            if not (creds["aws_access_key_id"] and creds["aws_secret_access_key"]):
                logger.warning(
                    f"SES IAM credentials in secrets/{scope} are incomplete; "
                    "falling back to ambient AWS credentials."
                )
                return None

            self._ses_aws_credentials_cached = creds
            logger.info(f"Fetched SES IAM credentials from secrets/{scope}")
            return self._ses_aws_credentials_cached
        except Exception as e:
            logger.warning(f"Failed to fetch SES IAM credentials from secrets: {e}")
            return None
    
    def get_git_token(self) -> str:
        """
        Get GitHub PAT, fetching from Databricks secrets at runtime if needed.
        """
        # If already set via env var, use it
        if self.GIT_TOKEN:
            return self.GIT_TOKEN
        
        # If we already fetched it, return cached value
        if self._git_token_cached:
            return self._git_token_cached
        
        # Try to fetch from Databricks secrets at runtime
        if self.GIT_TOKEN_SECRET_SCOPE and self.GIT_TOKEN_SECRET_KEY:
            try:
                from databricks.sdk import WorkspaceClient
                import base64
                import logging
                logger = logging.getLogger(__name__)
                
                w = WorkspaceClient()
                secret = w.secrets.get_secret(
                    scope=self.GIT_TOKEN_SECRET_SCOPE,
                    key=self.GIT_TOKEN_SECRET_KEY
                )
                if secret and secret.value:
                    # Databricks SDK returns secrets base64 encoded
                    token_value = base64.b64decode(secret.value).decode('utf-8').strip()
                    self._git_token_cached = token_value
                    logger.info(
                        f"Fetched GitHub PAT from secrets/{self.GIT_TOKEN_SECRET_SCOPE}/{self.GIT_TOKEN_SECRET_KEY}"
                    )
                    return self._git_token_cached
            except Exception as e:
                import logging
                logging.getLogger(__name__).warning(f"Failed to fetch GitHub PAT from secrets: {e}")
        
        return ""
    
    # ------------------------------------------------------------------
    # Web lookup (search_databricks_docs)
    # ------------------------------------------------------------------
    # docs.databricks.com is always permitted so the docs tools work even
    # if an operator leaves `allowed_domains` empty.
    WEB_SEARCH_DEFAULT_DOMAIN: str = "docs.databricks.com"

    def web_search_config(self) -> dict:
        """Normalized web-lookup config from the in-code defaults.

        Returns a dict with always-sane defaults so callers don't have to
        guard against missing keys. ``allowed_domains`` always includes the
        Databricks docs host.
        """
        cfg = _web_search or {}
        domains = [
            str(d).strip().lower()
            for d in (cfg.get("allowed_domains") or [])
            if str(d).strip()
        ]
        if self.WEB_SEARCH_DEFAULT_DOMAIN not in domains:
            domains.append(self.WEB_SEARCH_DEFAULT_DOMAIN)

        sitemaps = [
            str(s).strip()
            for s in (cfg.get("sitemaps") or [])
            if str(s).strip()
        ]
        if not sitemaps:
            sitemaps = [f"https://{self.WEB_SEARCH_DEFAULT_DOMAIN}/aws/en/sitemap.xml"]

        return {
            "allowed_domains": domains,
            "sitemaps": sitemaps,
            "max_results": int(cfg.get("max_results", 8) or 8),
            "fetch_timeout_seconds": float(cfg.get("fetch_timeout_seconds", 15) or 15),
            "max_fetch_chars": int(cfg.get("max_fetch_chars", 20000) or 20000),
        }

    def opa_policy_settings(self) -> dict:
        """Admin-configured values the .rego policies read as ``input.policy_settings``.

        ``new_app_cutoff`` is SENTINEL_NEW_APPS_SINCE as an RFC 3339 timestamp
        (midnight UTC) so the policy can compare it with an app's ``create_time``;
        blank, or a value that isn't a YYYY-MM-DD date, turns the new-app rule off.
        """
        import logging
        from datetime import datetime

        cutoff = ""
        raw = (self.SENTINEL_NEW_APPS_SINCE or "").strip()
        if raw:
            try:
                cutoff = datetime.strptime(raw, "%Y-%m-%d").strftime("%Y-%m-%dT00:00:00Z")
            except ValueError:
                logging.getLogger(__name__).warning(
                    "SENTINEL_NEW_APPS_SINCE is not a YYYY-MM-DD date; the new-app rule is off",
                    extra={"data": {"value": raw}},
                )
        return {"new_app_cutoff": cutoff}

    def opa_provider_config(self) -> dict:
        """Build kwargs for OpaProvider from application settings.

        Resolution order for the OPA endpoint:
          1. Explicit ``OPA_URL`` setting (user-managed external server)
          2. Embedded OPA server URL if it's running (started in main.lifespan)
          3. Fall back to local CLI per-call evaluation
        """
        explicit_url = (self.OPA_URL or "").strip()
        embedded_url = None
        if not explicit_url:
            # Imported lazily to avoid pulling httpx into config import paths
            # in unit tests that don't need the embedded server.
            try:
                from app.providers.opa.server_manager import get_opa_url
                embedded_url = get_opa_url()
            except Exception:
                embedded_url = None

        url = explicit_url or embedded_url or None
        return {
            "opa_url": url,
            "opa_binary": (self.OPA_BINARY_PATH or "").strip() or None,
            "use_local_binary": not bool(url),
            "policies_dir": (self.OPA_POLICIES_DIR or "policies").strip(),
            "require_server": bool(self.OPA_REQUIRE_SERVER),
        }

    @property
    def brand_slug(self) -> str:
        """Identifier-safe slug of the (short) brand name."""
        return _slugify_brand(self.BRAND_SHORT_NAME or self.BRAND_NAME)

    def apply_brand_tokens(self, text: Optional[str]) -> Optional[str]:
        """Substitute brand placeholders in served text (e.g. workflow instructions).

        Lets bundled, customer-editable content stay brand-neutral: authors write
        ``{{brand_name}}`` / ``{{brand_short_name}}`` / ``{{brand_slug}}`` and the
        configured brand is filled in at serve time, so no deployment's name is
        baked into the defaults.
        """
        if not text:
            return text
        return (
            text.replace("{{brand_name}}", self.BRAND_NAME)
            .replace("{{brand_short_name}}", self.BRAND_SHORT_NAME or self.BRAND_NAME)
            .replace("{{brand_slug}}", self.brand_slug)
        )

    @model_validator(mode="after")
    def _adopt_legacy_agent_llm_endpoint(self) -> "Settings":
        if not (self.AI_GATEWAY_ENDPOINT or "").strip() and (self.LEGACY_AGENT_LLM_ENDPOINT or "").strip():
            self.AI_GATEWAY_ENDPOINT = self.LEGACY_AGENT_LLM_ENDPOINT.strip()
        return self

    @field_validator("APP_BASE_URL", mode="before")
    @classmethod
    def _normalize_app_base_url(cls, value: Any) -> str:
        return _normalize_app_url(value)

    model_config = {
        "env_file": ".env",
        "case_sensitive": True,
        "extra": "ignore"
    }


settings = Settings()


def _install_sdk_timeout_defaults() -> None:
    """Give EVERY Databricks SDK ``Config`` a default HTTP + retry timeout.

    The SDK ships no default ``http_timeout_seconds``, so a stalled connection to
    an unreachable/slow workspace hangs the call *forever*. Every SDK call runs in
    a shared ``asyncio.to_thread`` worker; enough infinite hangs exhaust the pool
    and freeze the WHOLE app (sentinel scans AND ordinary state-machine requests)
    with no further logs.

    There is no env var for these attributes and there are many bare
    ``WorkspaceClient()`` call sites (secret reads, deps, DB bootstrap) — some of
    which run synchronously on the event loop — so the single robust fix is to
    default the timeout on ``Config`` construction. We only set values the caller
    left unset, and read them live from ``settings`` so Admin -> Settings tuning
    applies without a code change. A non-positive setting leaves the SDK default
    (unbounded) as an intentional escape hatch. Idempotent.
    """
    try:
        from databricks.sdk.core import Config
    except Exception:  # noqa: BLE001 - SDK optional at import time
        return
    if getattr(Config, "_ssc_timeout_patched", False):
        return
    _orig_init = Config.__init__

    def _patched_init(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        _orig_init(self, *args, **kwargs)
        try:
            if getattr(self, "http_timeout_seconds", None) is None:
                http_t = int(getattr(settings, "DATABRICKS_HTTP_TIMEOUT_SECONDS", 60) or 0)
                if http_t > 0:
                    self.http_timeout_seconds = http_t
            if getattr(self, "retry_timeout_seconds", None) is None:
                retry_t = int(getattr(settings, "DATABRICKS_RETRY_TIMEOUT_SECONDS", 120) or 0)
                if retry_t > 0:
                    self.retry_timeout_seconds = retry_t
        except Exception:  # noqa: BLE001 - never let defaulting break client init
            pass

    Config.__init__ = _patched_init  # type: ignore[assignment]
    Config._ssc_timeout_patched = True


_install_sdk_timeout_defaults()


# Environments where dev-only conveniences (the "Dev Persona Mode" role override,
# mock entitlements, auto Super Admin fallback) are permitted. This is an
# ALLOWLIST of local/dev-flavored names, NOT a denylist of prod spellings: a
# denylist misses the many prod tokens in the wild ("prod", "prd", "production"),
# which is exactly how role override once leaked into a prod deploy. Anything not
# listed here (incl. stage/prod and any unknown value) is treated as non-dev.
DEV_FEATURE_ENVIRONMENTS = frozenset(
    {"development", "dev", "local", "test", "testing", "tst"}
)


def dev_features_allowed() -> bool:
    """True only in an explicitly local/dev-flavored ``ENVIRONMENT``.

    Single source of truth for gating dev-only conveniences (role override,
    mock/admin fallbacks, and hiding the frontend toggle) so they can never fire
    in stage/prod regardless of how the environment token is spelled. Read at
    call time so an Admin -> Settings override takes effect without a restart.
    """
    return (settings.ENVIRONMENT or "").strip().lower() in DEV_FEATURE_ENVIRONMENTS


def get_scan_catalogs() -> list:
    """Parse ``SCAN_CATALOGS`` into a clean list of catalog names.

    Splits on commas and trims surrounding whitespace, dropping empties. Returns
    ``[]`` when unset/blank — callers treat that as "scan everything the service
    principal can see". Read at call time so Admin -> Settings overrides take
    effect without a restart.
    """
    raw = getattr(settings, "SCAN_CATALOGS", "") or ""
    return [c.strip() for c in raw.split(",") if c.strip()]


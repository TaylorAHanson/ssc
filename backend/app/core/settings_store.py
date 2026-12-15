"""Runtime, admin-editable settings overrides.

This module turns a curated subset of configuration into "change-on-the-fly"
settings backed by the ``app_settings`` table. The design goals:

* **Service, not codebase.** An Application Admin edits these in the UI; no code
  edit, file sync, or redeploy is required for them to take effect.
* **DB overrides layered over deploy-time defaults.** databricks.yml env vars
  and the in-code defaults (default_config.py) stay as the *defaults*; a DB row
  overrides one.
* **Live application.** Every editable field is one that consumers read at call
  time (``settings.X`` attributes or the live ``_yaml_config`` dicts), so
  applying an override mutates those in place and the change is visible without
  a restart. Restart-required settings (crons, providers) and secrets/infra are
  deliberately excluded and only surfaced read-only.

The single source of truth for what is editable is ``EDITABLE_FIELDS`` plus the
dynamic feature-flag and navigation-tab toggles (arranged by ``CAPABILITIES``).
``SECTIONS`` lays the pages out to mirror the app sidebar. Everything the API
and the frontend render is derived from here.
"""
from __future__ import annotations

import base64
import binascii
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.core import navigation
from app.core.config import settings, _yaml_config
from app.core.default_config import DEFAULT_CONFIG
from app.services.omniguard_notice import TEMPLATE_TOKENS as OMNIGUARD_NOTICE_TOKENS
from app.services.rbac.layout import SECURABLE_TYPES as RBAC_SECURABLE_TYPES

logger = logging.getLogger(__name__)

# The workspaces the app works in, each with its assigned service principal
# (Service Principals page), and the subset OmniGuard scans (OmniGuard page).
WORKSPACE_ASSIGNMENTS_KEY = "WORKSPACE_SERVICE_PRINCIPALS"
MONITORED_WORKSPACES_KEY = "SENTINEL_MONITORED_WORKSPACES"
# Retired: workspaces with their SP key names inline (the old Target Workspaces
# page). A saved one is migrated once by ``migrate_target_workspaces``.
LEGACY_TARGET_WORKSPACES_KEY = "collection:target_workspaces"


# ---------------------------------------------------------------------------
# Field specifications
# ---------------------------------------------------------------------------
# Each editable scalar field maps to a storage ``key`` whose prefix determines
# how it is applied and read:
#   * "features.<name>"  -> _yaml_config features flag (bool)
#   * "ui.tabs.<name>"   -> _yaml_config ui.tabs flag (bool)
#   * "yaml:<dot.path>"  -> arbitrary _yaml_config path
#   * "<ATTR>"           -> a Settings attribute (settings.<ATTR>)
#
# ``type`` drives the input widget and coercion: bool | int | string | color.
# Optional ``section`` is a sub-heading within the group's page. Optional
# ``requires`` lists feature/tab keys that must be on for the field to matter;
# the UI shows it read-only under "Inactive settings" otherwise.

# Groups other code or tests refer to by name. A group's name is its id (used in
# ``?group=`` links); the name the Settings page shows can follow the sidebar's
# (see ``GROUP_NAV_PAGES``).
DISCOVER_GROUP = "Discover"
SIDEBAR_GROUP = "Sidebar"

EDITABLE_FIELDS: List[Dict[str, Any]] = [
    # ===================================================================
    # General
    # ===================================================================
    # --- Appearance -----------------------------------------------------
    {"group": "Appearance", "section": "Brand", "key": "BRAND_NAME", "label": "Brand name",
     "type": "string", "help": "Display name shown in the header, page title, and emails."},
    {"group": "Appearance", "section": "Brand", "key": "BRAND_SHORT_NAME", "label": "Short name",
     "type": "string", "help": "Compact identifier used for the header logo label and generated slugs."},
    {"group": "Appearance", "section": "Brand", "key": "BRAND_LOGO_URL", "label": "Logo",
     "type": "image",
     "help": "Upload an SVG (or PNG, JPEG, WebP) up to 256 KB, or paste the URL of a hosted image. "
             "An uploaded file is stored with the settings, so it survives redeploys. Also used as the "
             "browser tab icon. Emails show the logo only when it is a hosted URL. Leave blank to show "
             "the name only."},
    {"group": "Appearance", "section": "Brand", "key": "BRAND_LOGO_POSITION", "label": "Logo position",
     "type": "select", "options": ["above", "left"],
     "help": "Where the sidebar shows the logo: 'above' stacks it over the brand name, which suits a wide "
             "wordmark; 'left' puts it beside the name on one line, which suits a square icon."},
    {"group": "Appearance", "section": "Colors", "key": "BRAND_COLOR_PRIMARY", "label": "Primary color", "type": "color"},
    {"group": "Appearance", "section": "Colors", "key": "BRAND_COLOR_SECONDARY", "label": "Secondary color", "type": "color"},
    {"group": "Appearance", "section": "Colors", "key": "BRAND_COLOR_NAV", "label": "Sidebar color", "type": "color",
     "help": "Background of the left navigation sidebar. Hover, border, and selected-item shades are "
             "derived from it automatically. Pick a dark color — sidebar text is white."},
    {"group": "Appearance", "section": "Colors", "key": "BRAND_COLOR_INFO", "label": "Info color", "type": "color"},
    {"group": "Appearance", "section": "Colors", "key": "BRAND_COLOR_ALERT", "label": "Alert color", "type": "color"},
    {"group": "Appearance", "section": "Colors", "key": "BRAND_COLOR_WARNING", "label": "Warning color", "type": "color"},
    {"group": "Appearance", "section": "Colors", "key": "BRAND_COLOR_SUCCESS", "label": "Success color", "type": "color"},
    {"group": "Appearance", "section": "System banner", "key": "yaml:banner.active", "label": "Show banner",
     "type": "bool", "help": "Display the banner at the top of every page for all users."},
    {"group": "Appearance", "section": "System banner", "key": "yaml:banner.type", "label": "Banner style",
     "type": "select", "options": ["info", "warning", "alert", "success"],
     "help": "info = blue, warning = yellow, alert = red, success = green."},
    {"group": "Appearance", "section": "System banner", "key": "yaml:banner.message", "label": "Banner message",
     "type": "textarea", "help": "The message shown in the banner. Keep it short; shown verbatim."},

    # --- Sidebar --------------------------------------------------------
    {"group": SIDEBAR_GROUP, "key": navigation.SETTING_KEY, "label": "Sidebar layout",
     "type": "catalog", "kind": "navigation",
     "help": "The sections of the left navigation, which pages sit in each and in what order, and what "
             "each section and page is called. Settings pages that belong to a section or page use the "
             "same names. Moving a page doesn't change who sees it: that still follows Features & "
             "Navigation and each page's own access check. Applies on the next page load."},

    # --- Notifications --------------------------------------------------
    {"group": "Notifications", "section": "Email delivery", "key": "NOTIFICATION_EMAIL_PROVIDER",
     "label": "Email provider", "type": "select", "options": ["ses", "smtp", "mock"],
     "help": "How notification emails are delivered. ses = AWS SES (IAM creds from the deploy-time "
             "secret scope); smtp = the SMTP host set in the environment; mock = log only, nothing is sent."},
    {"group": "Notifications", "section": "Email delivery", "key": "NOTIFICATION_EMAIL_SES_SOURCE",
     "label": "SES sender address", "type": "string",
     "help": "From address for all notification emails when the provider is ses. Must be a verified "
             "identity in SES for the region below, or sends will fail."},
    {"group": "Notifications", "section": "Email delivery", "key": "NOTIFICATION_EMAIL_SES_REGION",
     "label": "SES region", "type": "string", "help": "AWS region of the SES identity, e.g. us-west-2."},
    {"group": "Notifications", "section": "Rejection emails", "key": "REJECTION_NOTIFY_REQUESTER",
     "label": "Tell requesters when a request is denied", "type": "bool",
     "help": "On (recommended) = when an approver denies a request, the requester is emailed the "
             "reason. A workflow's rejection path ends the request, so nothing else closes this "
             "loop. Off = the denial is recorded and visible in the app, but nobody is told."},
    {"group": "Notifications", "section": "Rejection emails", "key": "REJECTION_NOTIFY_SUBJECT",
     "label": "Rejection email subject", "type": "string",
     "help": "Supports {{request_title}}, {{request_id}}, {{request_type}}, {{reason}}, "
             "{{rejected_by}}, {{brand_name}}, and {{app_url}}."},
    {"group": "Notifications", "section": "Rejection emails", "key": "REJECTION_NOTIFY_BODY",
     "label": "Rejection email body (HTML)", "type": "html",
     "default": DEFAULT_CONFIG["notifications"]["rejection_notify_body"],
     "preview_values": {
         "request_title": "Read access to sales.gold.orders", "request_id": "3f6c2a9e-0000-4000-8000-000000000000",
         "request_type": "rbac_access_change", "reason": "Please request this for your team's group instead.",
         "rejected_by": "approver@example.com", "brand_name": "the platform", "app_url": "https://example.invalid",
     },
     "help": "Sent as HTML, with the same {{...}} tokens as the subject. {{reason}} is the note the "
             "approver typed; it reads 'No reason was recorded.' when they left it blank."},

    # ===================================================================
    # Discover & Request
    # ===================================================================
    # --- Agent ----------------------------------------------------------
    {"group": "Agent", "section": "Model", "key": "AI_GATEWAY_ENDPOINT", "label": "AI Gateway model",
     "type": "string",
     "help": "The model every assistant and AI step uses, called through the AI Gateway's chat/completions "
             "route (/ai-gateway/mlflow/v1/chat/completions) with this value sent as the model — use a "
             "'system.ai.*' reference such as 'system.ai.gpt-5-6-luna' (preferred over the legacy 'databricks-*' "
             "names). Required: blank leaves the assistant with no model. Read per turn — applies to the next "
             "request."},
    {"group": "Agent", "section": "Model", "key": "AGENT_LLM_REASONING_EFFORT", "label": "Reasoning effort",
     "type": "select", "options": ["", "none", "low", "medium", "high"],
     "help": "For reasoning models only (e.g. gpt-5-6-luna). Set to 'none' so the agent's function tools work — "
             "these models reject tools combined with any other reasoning effort on chat/completions. Leave BLANK "
             "for non-reasoning models (Claude, Llama), which would error on an unexpected reasoning_effort."},
    {"group": "Agent", "section": "Limits & guardrails", "key": "AGENT_MAX_ITERATIONS",
     "label": "Max tool iterations", "type": "int", "min": 1,
     "help": "Max reasoning/tool loops the agent runs per turn."},
    {"group": "Agent", "section": "Limits & guardrails", "key": "AGENT_MAX_LOOKUP_CALLS",
     "label": "Max lookup calls per tool", "type": "int", "min": 1,
     "help": "Per-turn cap on lookups (internal guidance search, Databricks docs, catalog search, "
             "owner and access-rule lookups). A repeated call with the same arguments gets the "
             "earlier result instead of running again. When the cap is reached "
             "the agent answers from results it already has instead of searching again."},
    {"group": "Agent", "section": "Limits & guardrails", "key": "AGENT_MAX_RESPONSE_TOKENS",
     "label": "Max response tokens per turn", "type": "int", "min": 256,
     "help": "Output ceiling for one LLM turn, including tool-call arguments. Saving a "
             "workflow sends the whole graph plus its playbook in one call — if this is "
             "too low the arguments arrive cut off and the tool reports missing fields."},
    {"group": "Agent", "section": "Limits & guardrails", "key": "AGENT_TIMEOUT_SECONDS",
     "label": "Turn timeout (seconds)", "type": "int", "min": 1,
     "help": "Wall-clock cap for a single agent turn."},
    {"group": "Agent", "section": "Limits & guardrails", "key": "AGENT_MAX_TOOL_OUTPUT_CHARS",
     "label": "Max tool output (chars)", "type": "int", "min": 1000,
     "help": "Per-tool output cap so one chatty tool can't blow the context window."},
    {"group": "Agent", "section": "Limits & guardrails", "key": "AGENT_TOOL_OPA_ENFORCE",
     "label": "Enforce agent-tool OPA policy", "type": "bool",
     "help": "On = deny/approval gates halt mutating tools. Off = shadow (log only)."},
    {"group": "Agent", "section": "Limits & guardrails", "key": "CHAT_SESSION_RETENTION_DAYS",
     "label": "Chat history retention (days)", "type": "int", "min": 1,
     "help": "Server-side chat transcripts older than this are pruned by the background poller."},
    {"group": "Agent", "section": "User context", "key": "USER_CONTEXT_SECTIONS", "label": "User context sections",
     "type": "string", "requires": ["features.user_context"],
     "help": "Comma-separated sections of the user model to assemble and show the agent, in order. "
             "'identity' (roles, persona) and 'activity' (open requests, pending approvals, recent asks) are "
             "fast database reads; 'groups' calls the identity provider and is the slow one. Remove a section "
             "to stop collecting it entirely."},
    {"group": "Agent", "section": "User context", "key": "USER_CONTEXT_TTL_MINUTES",
     "label": "User context TTL (minutes)", "type": "int", "min": 1, "requires": ["features.user_context"],
     "help": "How long a cached user profile stays valid before it is rebuilt in the background."},
    {"group": "Agent", "section": "User context", "key": "USER_CONTEXT_REFRESH_AHEAD_PCT",
     "label": "Refresh-ahead (% of TTL)", "type": "int", "min": 1, "max": 100,
     "requires": ["features.user_context"],
     "help": "Rebuild a profile once it is older than this share of the TTL instead of waiting for it to expire. "
             "This is what lets a page load leave the profile fresh before the user's first message. "
             "100 = only refresh after expiry."},
    {"group": "Agent", "section": "User context", "key": "USER_CONTEXT_MIN_REFRESH_SECONDS",
     "label": "Min seconds between refreshes", "type": "int", "min": 0, "requires": ["features.user_context"],
     "help": "Floor between two rebuilds of the same profile. Warming fires from app boot, chat mount, and the "
             "poller, so this stops a reload-happy user from hammering the identity provider."},
    {"group": "Agent", "section": "User context", "key": "USER_CONTEXT_PREWARM_DAYS",
     "label": "Pre-warm window (days)", "type": "int", "min": 0, "requires": ["features.user_context"],
     "help": "The background poller refreshes profiles for users seen within this many days, so returning users "
             "are already warm at login. 0 = no pre-warm sweep."},
    {"group": "Agent", "section": "User context", "key": "USER_CONTEXT_ACTIVITY_LIMIT",
     "label": "Activity items per section", "type": "int", "min": 1, "requires": ["features.user_context"],
     "help": "How many recent requests, pending approvals, and recent chat topics to summarize for the agent."},
    {"group": "Agent", "section": "User context", "key": "USER_CONTEXT_MAX_CHARS",
     "label": "Max user context (chars)", "type": "int", "min": 200, "requires": ["features.user_context"],
     "help": "Cap on the user-context block added to the system prompt, so a user in hundreds of groups can't "
             "crowd out the rest of the prompt. Overflow is truncated and the agent is told to call "
             "get_user_context for the full picture."},
    {"group": "Agent", "section": "Web lookup", "key": "yaml:web_search.allowed_domains", "label": "Allowed domains",
     "type": "string_list", "add_label": "Add domain", "requires": ["features.web_search"],
     "help": "Domains the agent may fetch pages from (suffix-matched). docs.databricks.com is always allowed."},
    {"group": "Agent", "section": "Web lookup", "key": "yaml:web_search.sitemaps", "label": "Sitemaps",
     "type": "string_list", "add_label": "Add sitemap", "requires": ["features.web_search"],
     "help": "Sitemap URLs the documentation search ranks pages from. Each must be on an allowed domain."},
    {"group": "Agent", "section": "Web lookup", "key": "yaml:web_search.max_results", "label": "Max results",
     "type": "int", "min": 1, "requires": ["features.web_search"],
     "help": "Max search hits returned per query."},
    {"group": "Agent", "section": "Web lookup", "key": "yaml:web_search.fetch_timeout_seconds",
     "label": "Fetch timeout (seconds)", "type": "int", "min": 1, "requires": ["features.web_search"],
     "help": "Per-request HTTP timeout when reading a page."},
    {"group": "Agent", "section": "Web lookup", "key": "yaml:web_search.max_fetch_chars", "label": "Max fetch chars",
     "type": "int", "min": 1000, "requires": ["features.web_search"],
     "help": "Cap on extracted page text handed to the model."},
    {"group": "Agent", "section": "Duplicate requests", "key": "DUPLICATE_CHECK_ENABLED",
     "label": "Check for duplicate requests", "type": "bool",
     "help": "On (recommended) = before the agent submits a request it looks for open or recently finished "
             "requests of the same workflow for the same resource, by this user or anyone else. If it finds "
             "one it shows it and only submits once the user says to go ahead anyway. Other people's "
             "requests are described without their ID or requester unless the user can see every request. "
             "Off = requests are submitted without the check."},
    {"group": "Agent", "section": "Duplicate requests", "key": "DUPLICATE_CHECK_LOOKBACK_DAYS",
     "label": "Finished-request lookback (days)", "type": "int", "min": 0,
     "help": "How long a finished request (completed, or rejected/failed if listed below) still counts as a "
             "duplicate after its last update. Open requests count at any age. 0 = only open requests count."},
    {"group": "Agent", "section": "Duplicate requests", "key": "DUPLICATE_CHECK_STATUSES",
     "label": "Statuses that count as duplicates", "type": "string_list", "add_label": "Add status",
     "help": "Request statuses that count as a possible duplicate. Options: pending, manager_approval, "
             "data_owner_approval, training_pending, manual_task_pending, provisioning, completed, rejected, "
             "failed. Rejected and failed are left out by default because resubmitting is the usual next step."},

    # --- Discover -------------------------------------------------------
    {"group": DISCOVER_GROUP, "key": "SCAN_CATALOGS", "label": "Scanned catalogs",
     "type": "string",
     "help": "Comma-separated Unity Catalog allowlist that scopes governed data, "
             "e.g. 'enterprise_prod, finance_prod'. This one list drives data certification "
             "(dataset-tag discovery) AND the data-asset cache sync that powers the Discover page — "
             "so only these catalogs' assets show up there. "
             "Spaces around each name are trimmed. Leave BLANK to include every catalog the service "
             "principal can see (excluding system/samples). Applies on the next scan/sync — no restart needed."},
    {"group": DISCOVER_GROUP, "key": "DATA_ASSET_OWNER_TAG", "label": "Data owner tag",
     "type": "string", "requires": ["features.data_discovery"],
     "help": "Tag name used to identify the human or team owner of a data asset (e.g. 'data_owner'). "
             "When this tag is present on an asset, its value is displayed as the owner instead of "
             "the direct Unity Catalog object owner. If the tag is not set or this setting is blank, "
             "falls back to the direct owner. Applies immediately — no restart needed."},
    {"group": DISCOVER_GROUP, "key": "DATA_ASSET_SOURCE_SYSTEM_TAG", "label": "Source system tag",
     "type": "string", "requires": ["features.data_discovery"],
     "help": "Tag name that records which system a table's data comes from (e.g. 'source_system' "
             "with a value such as 'SAP'). When the assistant answers from a query, it shows each "
             "table's source system from this tag alongside its owner, certification and data quality. "
             "Blank = don't show a source system. Applies immediately."},
    {"group": DISCOVER_GROUP, "key": "DATA_ASSET_LINEAGE_LOOKBACK_DAYS",
     "label": "Dashboard lineage lookback (days)", "type": "int", "min": 1, "max": 365,
     "requires": ["features.data_discovery"],
     "help": "How many days of system.access.table_lineage the data-asset sync searches for "
             "dashboards that read each metric view, table or view. A dashboard nobody opened in this "
             "window isn't listed. Lineage keeps up to 365 days. Applies on the next sync."},
    {"group": DISCOVER_GROUP, "key": "DATA_ASSET_TABLE_DASHBOARD_LINEAGE",
     "label": "Find dashboards for tables and views", "type": "bool",
     "requires": ["features.data_discovery"],
     "help": "When on, the data-asset sync also lists the dashboards that read each table or view "
             "directly, so a table's page in Discover can show what uses it. Dashboards that only reach a "
             "table through a metric view are shown on that metric view instead. Costs one more "
             "lineage query per sync. Domain dashboard counts still only count dashboards built on "
             "metric views. Applies on the next sync."},
    {"group": DISCOVER_GROUP, "section": "Star rating", "key": "DISCOVER_RATING_WEIGHT_CERTIFIED",
     "label": "Weight: certified", "type": "int", "min": 0, "max": 100,
     "requires": ["features.data_discovery"],
     "help": "How much being certified counts toward an asset's star rating in Discover. Weights are "
             "relative: each signal's share is its weight over the total. 0 leaves the signal out. Applies immediately."},
    {"group": DISCOVER_GROUP, "section": "Star rating", "key": "DISCOVER_RATING_WEIGHT_QUALITY",
     "label": "Weight: data quality", "type": "int", "min": 0, "max": 100,
     "requires": ["features.data_discovery"],
     "help": "How much the ADOC data-quality pass rate counts toward the star rating. Needs the ADOC history "
             "schema set; an asset with no ADOC rules in the window is rated on its other signals, not as zero. "
             "0 leaves it out. Applies immediately."},
    {"group": DISCOVER_GROUP, "section": "Star rating", "key": "DISCOVER_RATING_WEIGHT_POPULARITY",
     "label": "Weight: popularity", "type": "int", "min": 0, "max": 100,
     "requires": ["features.data_discovery"],
     "help": "How much use counts toward the star rating: distinct people who read the asset in the rating "
             "window, plus the dashboards built on it, ranked across the catalog. 0 leaves it out. Applies immediately."},
    {"group": DISCOVER_GROUP, "section": "Star rating", "key": "DISCOVER_RATING_WEIGHT_FRESHNESS",
     "label": "Weight: freshness", "type": "int", "min": 0, "max": 100,
     "requires": ["features.data_discovery"],
     "help": "How much recent data changes count toward the star rating. Scored from when the table's data "
             "last changed, halving every freshness half-life. Not used for views and metric views. 0 leaves it out. "
             "Applies immediately."},
    {"group": DISCOVER_GROUP, "section": "Star rating", "key": "DISCOVER_RATING_WEIGHT_DOCUMENTED",
     "label": "Weight: documented", "type": "int", "min": 0, "max": 100,
     "requires": ["features.data_discovery"],
     "help": "How much having a description and tags counts toward the star rating. Off (0) by default. "
             "Applies immediately."},
    {"group": DISCOVER_GROUP, "section": "Star rating", "key": "DISCOVER_RATING_WEIGHT_OWNER",
     "label": "Weight: has owner", "type": "int", "min": 0, "max": 100,
     "requires": ["features.data_discovery"],
     "help": "How much a named owner (a domain business owner or the data owner tag) counts toward the star "
             "rating; only a Unity Catalog object owner counts half. Off (0) by default. Applies immediately."},
    {"group": DISCOVER_GROUP, "section": "Star rating", "key": "DISCOVER_RATING_LOOKBACK_DAYS",
     "label": "Rating window (days)", "type": "int", "min": 1, "max": 365,
     "requires": ["features.data_discovery"],
     "help": "How many days of reads (system.access.table_lineage) and ADOC rule results the data-asset "
             "sync uses for popularity and quality. Applies on the next sync."},
    {"group": DISCOVER_GROUP, "section": "Star rating", "key": "DISCOVER_RATING_FRESHNESS_HALF_LIFE_DAYS",
     "label": "Freshness half-life (days)", "type": "int", "min": 1, "max": 365,
     "requires": ["features.data_discovery"],
     "help": "Days after which a table's freshness score halves: data changed today scores full marks, "
             "one half-life ago half, two half-lives ago a quarter. Applies immediately."},
    {"group": DISCOVER_GROUP, "key": "DISCOVER_MODELED_IN_SCAN_LIMIT",
     "label": "Metric views checked per table", "type": "int", "min": 0, "max": 1000,
     "requires": ["features.data_discovery"],
     "help": "To show which metric views are built on a table, Discover reads metric view "
             "definitions as the signed-in user, nearest first (same schema, then same catalog), up "
             "to this many. Reads are cached for 10 minutes. 0 turns the lookup off. Applies "
             "immediately."},
    {"group": DISCOVER_GROUP, "key": "DISCOVER_PREVIEW_ROW_LIMIT",
     "label": "Data preview rows", "type": "int", "min": 1, "max": 5000,
     "requires": ["features.data_discovery"],
     "help": "Most rows a user sees when they load the Data preview of a table or view in Discover. "
             "The preview runs SELECT ... LIMIT on the SQL warehouse as the signed-in user, so "
             "it only shows rows they're allowed to read; search, sort and filter then work on just "
             "these rows in the browser. Higher values make previews slower and use more warehouse "
             "time. Applies immediately."},
    {"group": DISCOVER_GROUP, "key": "DISCOVER_MAX_PINS",
     "label": "Pinned assets per user", "type": "int", "min": 1, "max": 500,
     "requires": ["features.data_discovery"],
     "help": "Most tables, views, metric views and dashboards one person can pin to the top of the "
             "Discover page. Existing pins over a lowered limit are kept; the user just can't add "
             "more until they unpin some. Applies immediately."},
    {"group": DISCOVER_GROUP, "key": "DISCOVER_CLAIM_APPROVER_GROUP",
     "label": "Claim approver group (fallback)", "type": "string",
     "requires": ["features.data_discovery"],
     "help": "Who approves a 'Claim this data' or 'Release claim' request in Discover when the "
             "Databricks Discover domain it concerns has no business owner. Normally the domain's business "
             "owners approve (set them in Databricks under Discover → Domains). A Databricks group name or an "
             "email. Blank = the metadata governance approver group; with that blank too, the claim has no "
             "approver (only a Super Admin using break-glass can act on it). Applies to requests filed after "
             "you save."},
    {"group": DISCOVER_GROUP, "key": "DISCOVER_HIDDEN_TAG_KEYS",
     "label": "Hide from Discover tag keys", "type": "string_list", "add_label": "Add tag key",
     "requires": ["features.data_discovery"],
     "help": "Tag keys that keep an asset out of the Discover page and the agent's catalog search, e.g. "
             "'hide_from_discover'. An asset is hidden when one of these keys is on its catalog, its schema, "
             "the table, view or metric view itself, or any of its columns; dashboards, Genie spaces and "
             "apps are checked against their own workspace tags, and jobs against their job tags. Only the "
             "key matters (any value, any case). Hidden assets leave browse, search, domain counts, pins "
             "and lineage. Hiding isn't access control: anyone with access can still open the asset in "
             "Databricks. Empty = nothing hidden. Changing this list applies immediately; tags added or "
             "removed in Unity Catalog apply after the next data asset sync."},
    {"group": DISCOVER_GROUP, "key": "DATA_ASSET_SYNC_CRON", "label": "Data asset sync cron",
     "type": "cron", "requires": ["features.data_discovery"],
     "help": "How often the local data-asset cache (and the cached workspace list, if on) is refreshed "
             "from Unity Catalog (5-field cron, UTC). Leave BLANK to disable."},
    {"group": DISCOVER_GROUP, "key": "WORKSPACE_CACHE_ENABLED", "label": "Cache the account's workspace list",
     "type": "bool", "requires": ["features.data_discovery"],
     "help": "On = each data asset sync also saves the account's workspace list (system.access.workspaces_latest, "
             "read by the same service principal), so the agent can list workspaces or check whether one already "
             "exists instantly. Off = every lookup queries that table live as the signed-in user, which can take "
             "a minute or more while the SQL warehouse starts. Applies immediately."},
    {"group": DISCOVER_GROUP, "key": "WORKSPACE_CACHE_MAX_AGE_MINUTES", "label": "Workspace list max age (minutes)",
     "type": "int", "min": 5, "requires": ["features.data_discovery"],
     "help": "How old the cached workspace list may get before the agent ignores it and queries live. Keep this "
             "above the data asset sync interval (hourly by default) so the normal gap between syncs never "
             "triggers a slow live query. Applies immediately."},

    # ===================================================================
    # Requests & Approvals
    # ===================================================================
    # --- Group Management (LMWS) ----------------------------------------
    {"group": "Group Management (LMWS)", "key": "LMWS_NATIVE", "label": "Run LMWS natively (in-app)",
     "type": "bool",
     "help": "On (recommended) = all LMWS operations (lookups, membership add/remove/update, and group/SPAC "
             "lifecycle) call the FWS-API gateway directly from the app — no Databricks job, lower latency. "
             "Off = fall back to the serverless (job-backed) notebook harness, for gateways only reachable from a "
             "network-pinned cluster. Read per call, so a change here applies immediately without a redeploy. "
             "When off, the 'Run LMWS jobs on serverless' setting below selects the job's compute."},
    {"group": "Group Management (LMWS)", "key": "LMWS_USE_SERVERLESS", "label": "Run LMWS jobs on serverless",
     "type": "bool",
     "help": "On (recommended) = LMWS group/user jobs run on serverless compute — cheaper and no cold-start, "
             "since the notebook is API-only (no Spark). Off = run on classic compute using the Databricks "
             "Job settings (cluster id / instance pool / node type) — use this only if the LMWS/FWS-API "
             "gateway is reachable solely from a network-pinned classic cluster. Applies to the next LMWS run."},
    {"group": "Group Management (LMWS)", "key": "LMWS_AUTHN_URL", "label": "LMWS authn URL",
     "type": "string",
     "help": "FWS-API authentication base URL passed into the LMWS job "
             "(e.g. https://<gateway>/iam/v1/lmwsrest-authn). Blank = LMWS actions fail with a clear "
             "'not configured' error. Read per run, so a change here applies to the next LMWS run without a redeploy."},
    {"group": "Group Management (LMWS)", "key": "LMWS_REST_URL", "label": "LMWS REST URL",
     "type": "string",
     "help": "FWS-API REST base URL for list/member operations "
             "(e.g. https://<gateway>/iam/v1/lmws-rest/publicAPIrest). Applies to the next LMWS run."},
    {"group": "Group Management (LMWS)", "key": "LMWS_CACHE_URL", "label": "LMWS list-cache URL",
     "type": "string",
     "help": "FWS-API list-cache-info base URL "
             "(e.g. https://<gateway>/iam/v1/lmws-rest/listCacheInfo). Applies to the next LMWS run."},
    {"group": "Group Management (LMWS)", "key": "LMWS_FWS_URL", "label": "LMWS FWS entitlement URL",
     "type": "string",
     "help": "FWS-API entitlement base URL "
             "(e.g. https://<gateway>/iam/v1/fws-api/entitlement). Applies to the next LMWS run."},
    {"group": "Group Management (LMWS)", "key": "LMWS_NOTIFICATION_EMAIL_DOMAIN", "label": "LMWS notification email domain",
     "type": "string",
     "help": "Email domain appended to the requester's CN for the FWS-API notificationCallBack "
             "(e.g. example.com). Required to create SP groups. Applies to the next LMWS run."},
    {"group": "Group Management (LMWS)", "key": "LMWS_SERVICE_USERNAME", "label": "Native LMWS service account",
     "type": "string",
     "help": "Service-account username used when LMWS runs natively (in-app) — see 'Run LMWS natively' above. "
             "The matching password is read at runtime from the same secret scope the notebook uses (below) via "
             "the app's own service principal — no plaintext, no separate secret."},
    {"group": "Group Management (LMWS)", "key": "LMWS_PASSWORD_SECRET_KEY", "label": "Native LMWS password key",
     "type": "string",
     "help": "Key name (within the LMWS secret scope, LMWS_SECRET_SCOPE) holding the service-account password "
             "the native LMWS path reads at runtime. Defaults to 'edhapisvc' to match the vendored notebook. "
             "The app's service principal needs READ on that scope; nothing is injected as plaintext."},
    {"group": "Group Management (LMWS)", "key": "LMWS_NATIVE_VERIFY_TLS", "label": "Verify TLS for native LMWS",
     "type": "bool",
     "help": "On = verify the gateway's TLS certificate for the native (in-app) LMWS calls. Off (default) "
             "matches the vendored notebook, which trusts the internal gateway CA without verification. Turn on "
             "where the app runtime trusts the gateway's certificate chain."},

    # --- App Code Review ------------------------------------------------
    {"group": "App Code Review", "key": "APP_CODE_REVIEW_RUBRIC", "label": "Reviewer rubric",
     "type": "textarea",
     "help": "What the review_databricks_app_code step judges and how strictly. Reword freely: the "
             "report format and the rule that repository content is untrusted are fixed in code. "
             "Whatever this says, a service principal reading data, or a committed secret, is "
             "always flagged for discussion."},
    {"group": "App Code Review", "key": "APP_CODE_REVIEW_MODEL", "label": "Reviewer model",
     "type": "string",
     "help": "AI Gateway model reference the reviewer uses (e.g. 'system.ai.claude-sonnet-5'), called the "
             "same way as the agent's model. BLANK = the agent's model and reasoning effort. Pick a model that "
             "can reason while calling tools; a fast chat model with reasoning off reviews shallowly."},
    {"group": "App Code Review", "key": "APP_CODE_REVIEW_REASONING_EFFORT", "label": "Reviewer reasoning effort",
     "type": "select", "options": ["", "none", "low", "medium", "high"],
     "help": "Only used when a Reviewer model is set. For reasoning models that accept tools with "
             "reasoning on. BLANK omits the parameter (right for Claude and Llama). gpt-5-6-luna rejects "
             "tools with anything but 'none'."},
    {"group": "App Code Review", "key": "APP_CODE_REVIEW_MAX_TURNS", "label": "Reviewer tool rounds",
     "type": "int", "min": 4, "max": 60,
     "help": "Upper bound on rounds of reading files (several files can be read per round). The "
             "verdict is held back until the files that bear on the decision are read; if this runs "
             "out first, the unread files are listed and lower confidence."},
    {"group": "App Code Review", "key": "APP_CODE_REVIEW_TIME_LIMIT_SECONDS", "label": "Reviewer time limit (s)",
     "type": "int", "min": 60, "max": 3600,
     "help": "Safety net for a stuck or slow model: after this long the reviewer must give its verdict "
             "with what it has read. A normal review finishes well before it."},
    {"group": "App Code Review", "key": "APP_CODE_REVIEW_MAX_ARCHIVE_MB", "label": "Max repository archive (MB)",
     "type": "int", "min": 1,
     "help": "Larger repositories fail the step rather than being partly reviewed."},
    {"group": "App Code Review", "key": "APP_CODE_REVIEW_MAX_TOTAL_KB", "label": "Max source reviewed (KB)",
     "type": "int", "min": 100,
     "help": "Text kept for review after skipping dependencies, build output, and binaries. Past this, "
             "files are left out and the report says so (and confidence drops)."},
    {"group": "App Code Review", "key": "APP_CODE_REVIEW_MAX_FILE_KB", "label": "Max single file (KB)",
     "type": "int", "min": 10,
     "help": "Files larger than this are skipped (listed in the report), usually generated or vendored code."},

    # ===================================================================
    # Learn & Share
    # ===================================================================
    # --- Links & Embedded Apps -----------------------------------------
    {"group": "Links & Embedded Apps", "key": "yaml:community_links", "label": "Community Links",
     "type": "catalog", "kind": "community_links", "add_label": "Add category",
     "requires": ["ui.tabs.community_links"],
     "help": "The Community Links page — categories of curated external resources and tools."},
    {"group": "Links & Embedded Apps", "section": "Support contact", "key": "yaml:support.name",
     "label": "Contact name", "type": "string",
     "help": "The person or team to contact for day-to-day help, for example 'Data Platform Support'."},
    {"group": "Links & Embedded Apps", "section": "Support contact", "key": "yaml:support.email",
     "label": "Contact email", "type": "string",
     "help": "Shown to users on a dataset's Team & Support tab, and given to the assistant to answer "
             "'who do I contact for support?'. Leave the name and email blank to show nothing."},
    {"group": "Links & Embedded Apps", "section": "Support contact", "key": "yaml:support.notes",
     "label": "Hours or channel", "type": "textarea",
     "help": "Optional: support hours, a chat channel, or a link to the support portal. Shown verbatim."},
    {"group": "Links & Embedded Apps", "key": "yaml:links.genie_one_url", "label": "Genie One link",
     "type": "string", "placeholder": "https://...",
     "help": "The address of account-level Genie One, where people analyze data across every workspace "
             "they can use. Open Genie One at the account level and copy the address from the browser. "
             "Shown as Talk to Your Data in the sidebar, and the assistant sends data-analysis questions there. "
             "Blank hides the link."},
    {"group": "Links & Embedded Apps", "key": "yaml:links.genie_one_prefill",
     "label": "Pre-fill the question in Genie One links", "type": "bool",
     "help": "When the assistant suggests a question to ask in Genie One, its Ask in Genie One button opens "
             "Genie One with that question already asked. Account-level Genie One can't be opened that way, so "
             "the button opens a workspace's own Genie One, chosen below. This uses a Genie One link format "
             "Databricks hasn't documented, so it could stop working. If the button opens Genie One without the "
             "question, or a page that won't load, turn this off to show only a Copy button next to the question."},
    {"group": "Links & Embedded Apps", "key": "yaml:links.genie_one_ask_workspaces",
     "label": "Workspace for Ask in Genie One", "type": "string_list", "add_label": "Add workspace",
     "help": "Which workspace's Genie One the Ask in Genie One button opens, by workspace name, most preferred "
             "first. Each person gets the first one their Access Rules give them a workspace or workspace "
             "entitlement rule on. If they have none of these, any production workspace they can use is picked "
             "instead; with no production workspace they get only the Copy button. Empty means any production "
             "workspace."},
    {"group": "Links & Embedded Apps", "key": "yaml:links.command_center_url", "label": "Command Center link",
     "type": "string", "placeholder": "https://...", "requires": ["features.command_center_widgets"],
     "help": "The address of the Command Center app. Discover's Create widget in Command Center button "
             "opens it in a new tab with the asset's name filled in. Only names and a link back here are "
             "sent, never data. Blank uses the embedded app with id command_center, if there is one; with "
             "neither, the button is hidden."},
    {"group": "Links & Embedded Apps", "key": "yaml:embedded_apps", "label": "Embedded Apps",
     "type": "catalog", "kind": "embedded_apps", "add_label": "Add app",
     "help": "Other web apps reachable from the sidebar. Each opens either embedded in this app (in a frame, at /embedded/<id>) or as a link in a new tab. Embed only sites that allow it: one that sends X-Frame-Options or a CSP frame-ancestors rule shows blank in a frame, so open it as a link."},

    # --- Calendar -------------------------------------------------------
    # All schedules are standard 5-field cron in UTC and applied by the in-process
    # poller thread, which re-reads them every cycle — edits take effect on the
    # next poll (no redeploy). Blank disables a schedule. A bad expression is
    # rejected on save so a typo can't silently break a schedule.
    {"group": "Calendar", "key": "EVENT_CALENDAR_URL", "label": "Calendar feed URL",
     "type": "string",
     "help": "A published ICS (iCalendar) feed the app can download without signing in; the Event Calendar "
             "page is built from it. Outlook: in Outlook on the web open Calendar → Settings → Shared calendars, "
             "under 'Publish a calendar' pick the calendar and 'Can view all details', select Publish, and copy "
             "the ICS link (ends in calendar.ics) — not the HTML link. If Publish is missing, your Microsoft 365 "
             "admin has turned off calendar publishing. Google Calendar: use the calendar's 'Secret address in "
             "iCal format'. webcal:// links work too. Blank = no events are synced. Applies on the next sync — "
             "use Sync on the Event Calendar page to pull it now."},
    {"group": "Calendar", "key": "EVENT_SYNC_CRON", "label": "Calendar sync cron",
     "type": "cron",
     "help": "How often calendar/events are synced (5-field cron, UTC). Leave BLANK to disable."},

    # --- Training (Academy catalog) ---------------------------------------
    {"group": "Training", "section": "Academy catalog", "key": "TRAINING_ACADEMY_URL", "label": "Academy URL",
     "type": "string",
     "help": "The Databricks Academy site whose public course catalog is synced. Must be on databricks.com. "
             "Training Studio's course picker and linked courses use this catalog."},
    {"group": "Training", "section": "Academy catalog", "key": "TRAINING_ACADEMY_SYNC_CRON",
     "label": "Catalog sync cron", "type": "cron",
     "help": "How often the Academy catalog is re-read and linked courses refreshed (5-field cron, UTC). "
             "Leave BLANK to sync only when Sync Academy catalog is clicked in Training Studio."},
    {"group": "Training", "section": "Academy catalog", "key": "TRAINING_ACADEMY_LANGUAGES",
     "label": "Languages", "type": "string_list", "add_label": "Add language",
     "help": "Which course languages to keep, as Academy names them (english, japanese, korean, spanish, "
             "french, pt-br, simplified_chinese). Empty keeps every language."},

    # ===================================================================
    # Watch Tower
    # ===================================================================
    # --- OmniGuard ------------------------------------------------------
    # Which workspaces it scans; their service principals are assigned on the
    # Service Principals page, so this only picks names from that list.
    {"group": "OmniGuard", "section": "Workspaces", "key": "SENTINEL_MONITORED_WORKSPACES",
     "label": "Monitored workspaces", "type": "string_list", "options_from": "WORKSPACE_SERVICE_PRINCIPALS",
     "requires": ["features.sentinel"],
     "placeholder": "None ticked: OmniGuard scans every workspace listed.",
     "help": "The workspaces OmniGuard scans on its schedule and by default when you run a scan. The list is "
             "the workspaces under Service Principals → Workspaces, and each is scanned as the service principal "
             "assigned to it there; add a workspace there first. Leave every box unticked to scan all of them. "
             "Data certification is separate: it always runs once, as the data certification workspace's service "
             "principal. Applies to the next scan."},
    {"group": "OmniGuard", "section": "Alerts & digest", "key": "GOVERNANCE_EMAIL_GROUP",
     "label": "Governance admin recipients", "type": "string",
     "help": "Who receives OmniGuard alerts + the daily digest. Separate multiple addresses with commas or "
             "semicolons. Also the "
             "default recipient for workflow notification steps that don't name one."},
    {"group": "OmniGuard", "section": "Alerts & digest", "key": "GOVERNANCE_CONTACT",
     "label": "Governance contact (for enforcement emails)", "type": "string",
     "requires": ["features.sentinel"],
     "help": "Team name, email, or DL shown in the 'Questions? Contact ...' line of automated enforcement emails to app owners. Blank omits the line."},
    {"group": "OmniGuard", "section": "Alerts & digest", "key": "ENFORCEMENT_DIGEST_HOUR_LOCAL",
     "label": "Daily digest hour (0-23)", "type": "int", "min": 0, "max": 23,
     "requires": ["features.sentinel"],
     "help": "Local hour the once-per-day governance digest is sent (anchored to the timezone below)."},
    {"group": "OmniGuard", "section": "Alerts & digest", "key": "ENFORCEMENT_DIGEST_TIMEZONE",
     "label": "Digest timezone", "type": "string", "requires": ["features.sentinel"],
     "help": "IANA timezone the digest hour is evaluated in, e.g. America/Los_Angeles."},
    {"group": "OmniGuard", "section": "Alerts & digest", "key": "SENTINEL_NOTIFY_FROM",
     "label": "Send OmniGuard email from", "type": "string", "requires": ["features.sentinel"],
     "placeholder": "Blank: the notification sender",
     "help": "The From address on every OmniGuard email: owner notices, HIGH-severity alerts and the daily "
             "digest. Leave BLANK to use the sender under Notifications → Email delivery. With SES this "
             "address must be a verified identity in the SES region, or the emails won't send. Applies to the "
             "next email."},
    # --- Owner notices: the email an owner gets after OmniGuard acts ------
    {"group": "OmniGuard", "section": "Owner notices", "key": "SENTINEL_TECHNICAL_CONTACT_TAG",
     "label": "Technical contact tag", "type": "string", "requires": ["features.sentinel"],
     "help": "Who is told when OmniGuard acts on a resource: its creator, when the creator is an email "
             "address. When it isn't (a service principal, shown as an ID), the notice goes to the address in "
             "this tag on the resource instead, e.g. technical_contact = data-team@example.com. Several "
             "addresses can be separated with commas. With no usable creator or tag nobody is emailed, and the "
             "enforcement audit says so. Applies to the next scan."},
    {"group": "OmniGuard", "section": "Owner notices", "key": "SENTINEL_OWNER_NOTICE_SUBJECT",
     "label": "Owner notice subject", "type": "string", "requires": ["features.sentinel"],
     "help": "Plain text, with the same {{...}} tokens as the body, e.g. {{resource_type}} "
             "'{{resource_name}}' {{action_title}}. Blank uses the built-in subject."},
    {"group": "OmniGuard", "section": "Owner notices", "key": "SENTINEL_OWNER_NOTICE_BODY",
     "label": "Owner notice body (HTML)", "type": "html", "requires": ["features.sentinel"],
     "default": DEFAULT_CONFIG["notifications"]["omniguard_notice_body"],
     # Example token values: the editor lists these tokens and previews with them.
     "preview_values": OMNIGUARD_NOTICE_TOKENS,
     "help": "The email a resource's owner gets after OmniGuard stops an app or otherwise acts on a "
             "resource; warnings alone don't send it. {{what_happened}} and {{next_steps}} hold the wording "
             "for the action taken, and {{chat_link}} opens a chat with the assistant about this notice. Wrap "
             "optional text as {{#chat_link}}...{{/chat_link}} or {{#contact}}...{{/contact}} and it's left "
             "out when that value is empty (no app URL, or no governance contact). Values are HTML-escaped. "
             "Blank uses the built-in template."},
    {"group": "OmniGuard", "section": "Schedule", "key": "ENFORCEMENT_SENTINEL_CRON", "label": "OmniGuard scan cron",
     "type": "cron", "requires": ["features.sentinel"],
     "help": "How often OmniGuard scans every target workspace (5-field cron, UTC). "
             "Leave BLANK to disable the scheduled scan — manual runs from the OmniGuard page still work."},
    {"group": "OmniGuard", "section": "Schedule", "key": "ENFORCEMENT_SENTINEL_STALE_MINUTES",
     "label": "Stale-run threshold (min)", "type": "int", "min": 1, "requires": ["features.sentinel"],
     "help": "A stuck OmniGuard run older than this no longer blocks the schedule."},
    {"group": "OmniGuard", "section": "Retention", "key": "ENFORCEMENT_SENTINEL_RETENTION_DAYS",
     "label": "Keep scan results (days)", "type": "int", "min": 0, "requires": ["features.sentinel"],
     "help": "Scan runs older than this are deleted, with their findings, enforcement audit rows and "
             "workflow checkpoints. Checked hourly; a large backlog is cleared over a few hours. 0 (the "
             "default) keeps every run. The newest completed run and any run still in progress are always "
             "kept. Deleted rows free space for new scans; the database files only shrink after a "
             "VACUUM FULL."},
    {"group": "OmniGuard", "section": "Scanning", "key": "SENTINEL_SCAN_CONCURRENCY",
     "label": "Scan concurrency", "type": "int", "min": 1, "requires": ["features.sentinel"],
     "help": "Max concurrent units of work WITHIN one workspace scan (resource "
             "handlers + per-resource OPA evaluation). 1 = fully serialized."},
    {"group": "OmniGuard", "section": "Scanning", "key": "SENTINEL_WORKSPACE_CONCURRENCY",
     "label": "Workspace concurrency", "type": "int", "min": 1, "requires": ["features.sentinel"],
     "help": "How many target workspaces to scan at the SAME TIME. Higher makes a "
             "run's wall-clock closer to the slowest single workspace instead of "
             "the sum of all of them, at the cost of more peak memory and "
             "simultaneous Databricks API load. 1 = scan workspaces one at a time."},
    {"group": "OmniGuard", "section": "Scanning", "key": "SENTINEL_SCAN_NOTEBOOKS", "label": "Scan notebooks",
     "type": "bool", "requires": ["features.sentinel"],
     "help": "OFF by default. Notebook discovery recursively walks the entire "
             "workspace tree (/Users + /Shared) and is by far the most expensive "
             "part of a scan. Turn on only if you have policies that evaluate "
             "notebooks; expect substantially longer scans."},
    {"group": "OmniGuard", "section": "Scanning", "key": "SENTINEL_WORKSPACE_SCAN_TIMEOUT_SECONDS",
     "label": "Per-workspace scan timeout (sec)", "type": "int", "min": 0, "requires": ["features.sentinel"],
     "help": "Wall-clock cap (seconds) on one workspace's scan before it's "
             "ABANDONED as a timeout failure — contributing ZERO findings for that "
             "workspace. DEFAULT 0 (no limit): a large workspace can legitimately "
             "take many minutes, and a cap that's too low makes OmniGuard report "
             "a fraction of real violations. True hangs are already bounded per-call "
             "by the OmniGuard SDK timeout, so leave this 0 unless you must bound a "
             "specific runaway workspace (then use a generous value like 3600)."},
    {"group": "OmniGuard", "section": "Scanning", "key": "SENTINEL_SDK_HTTP_TIMEOUT_SECONDS",
     "label": "Per-call SDK timeout (sec)", "type": "int", "min": 0, "requires": ["features.sentinel"],
     "help": "Per-HTTP-call timeout for OmniGuard's own workspace clients — "
             "longer than the app-wide Databricks SDK timeout because remote "
             "workspaces can be slow. Bounds ONE call, not the whole scan (that's "
             "the per-workspace timeout above). Safe because OmniGuard runs on its "
             "own thread pool. 0 = use the app-wide default."},
    {"group": "OmniGuard", "section": "Auto-enforcement", "key": "SENTINEL_AUTO_ENFORCE_APPS",
     "label": "Auto-enforce App policy", "type": "bool", "requires": ["features.sentinel"],
     "help": "OFF by default. When enabled, non-compliant Databricks Apps in production enterprise workspaces are automatically stopped and have their permissions revoked to admins only. All other resource types remain manual Review & Act only. New apps that aren't on the approval list have their own toggle below."},
    {"group": "OmniGuard", "section": "Auto-enforcement", "key": "SENTINEL_NEW_APPS_SINCE",
     "label": "New apps created on or after", "type": "date", "requires": ["features.sentinel"],
     "help": "Turns on the new-app approval rule: any Databricks App created on or after this date (UTC), in ANY "
             "environment, must be on the Enforcement Allowlist. Older apps are left alone. Leave BLANK to turn the "
             "rule off. Without the toggle below, a new app that isn't approved is reported and its owner warned, "
             "but it keeps running."},
    {"group": "OmniGuard", "section": "Auto-enforcement", "key": "SENTINEL_AUTO_ENFORCE_NEW_APPS",
     "label": "Auto-stop new apps not on the approval list", "type": "bool", "requires": ["features.sentinel"],
     "help": "OFF by default. When enabled, OmniGuard stops the compute of any new app (see the date above) that "
             "isn't on the Enforcement Allowlist, in any environment, and emails its owner how to get it approved. "
             "Access is left intact, so the owner can restart it once the exception is approved. Uses the same "
             "safety rails as the App policy: protected apps are never stopped, the per-run cap below applies, and "
             "each app is re-checked just before it's stopped. Separate from 'Auto-enforce App policy'."},
    {"group": "OmniGuard", "section": "Auto-enforcement", "key": "SENTINEL_AUTO_ENFORCE_MAX_APPS_PER_RUN",
     "label": "Max auto-stopped apps per run", "type": "int", "min": 1, "max": 20,
     "requires": ["features.sentinel"],
     "help": "Circuit breaker cap on how many non-compliant apps can be stopped automatically in a single OmniGuard run. Prevents mass outages if a policy or allowlist misfires."},
    {"group": "OmniGuard", "section": "Auto-enforcement", "key": "SENTINEL_PROTECTED_APP_NAMES",
     "label": "Protected app names/patterns", "type": "string", "requires": ["features.sentinel"],
     "help": "Comma-separated list of app names or glob patterns (e.g. 'edh-ssc*, mcp-server*, custom-app') that are protected and can never be stopped or revoked by automated enforcement."},

    # --- Data Certification ---------------------------------------------
    {"group": "Data Certification", "key": "DATA_QUALITY_TABLE", "label": "Data quality table",
     "type": "string", "requires": ["features.governance"],
     "help": "Fully-qualified table (catalog.schema.table) holding the ADOC data-quality history used "
             "for certification checks. Applies on the next scan — no restart needed."},
    {"group": "Data Certification", "key": "DATA_QUALITY_ADOC_SCHEMA", "label": "ADOC history schema",
     "type": "string", "requires": ["features.governance"],
     "help": "The catalog.schema holding THIS environment's ADOC *_history tables (adoc_dq_history, "
             "adoc_freshness_history, ...), e.g. 'enterprise_prod.data_quality'. Must point at the same "
             "environment you are certifying — reading another environment's history would certify on the "
             "wrong data. Leave BLANK to skip data-quality checks entirely; datasets then report DQ as "
             "'not fetched' and cannot be certified. Applies on the next scan — no restart needed."},
    {"group": "Data Certification", "key": "CONTRACT_SYNC_CRON", "label": "Data contract sync cron",
     "type": "cron", "requires": ["features.governance", "features.data_discovery"],
     "help": "Auto-rediscovers 'dataset'-tagged tables and redrafts their ODCS contracts on this schedule "
             "(5-field cron, UTC). Leave BLANK to disable (contracts then only refresh when you click "
             "'Sync Data Contracts'). This drafts a contract per dataset via the LLM, so prefer an off-peak, "
             "low frequency such as '0 6 * * *' (daily 06:00 UTC). The scheduled run also needs the data "
             "catalog turned on."},
    {"group": "Data Certification", "key": "SENTINEL_DATA_CERT_WORKSPACE",
     "label": "Data certification workspace",
     "type": "select", "options_from": "WORKSPACE_SERVICE_PRINCIPALS",
     "placeholder": "The app's own (home workspace)",
     "help": "OmniGuard scans each monitored workspace for compute/apps/jobs, but data certification is Unity Catalog (metastore) scoped, so it runs ONCE as a single workspace's service principal. Pick the workspace (from Service Principals → Workspaces) whose service principal should run it, or leave blank to use the app's own. It doesn't need to be monitored by OmniGuard. This workspace's service principal is ALSO the governance identity for other metastore-global reads — notably the data-asset cache sync that powers Discover — so it must have BROWSE on the scanned catalogs and CAN USE on the SQL warehouse. The DQ table + ADOC schema always come from the settings above."},

    # --- Metadata Manager -----------------------------------------------
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_RECONCILE_MODE",
     "label": "Reconcile mode", "type": "select", "options": ["off", "plan", "enforce"],
     "requires": ["features.metadata_v2"],
     "help": "What the reconciler does with the difference between the desired tags and descriptions and what "
             "Unity Catalog holds. Plan (default) works out every statement and shows it on the Drift and Runs "
             "tabs without changing anything. Enforce applies them, including removing tags that aren't in the "
             "desired state, but only once Catalogs to reconcile lists the catalogs this deployment manages. Off "
             "stops it entirely. Review the drift report in plan before switching to enforce."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_RECONCILE_CRON",
     "label": "Full sweep schedule", "type": "cron", "requires": ["features.metadata_v2"],
     "help": "When the whole snapshot is re-read from information_schema and every managed object is "
             "reconciled (5-field cron, UTC). Saved changes don't wait for this: they are applied within a poll "
             "cycle. Leave BLANK to run sweeps only with Check now under Sync history."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_RECONCILE_CATALOGS",
     "label": "Catalogs to reconcile", "type": "string_list", "add_label": "Add catalog",
     "requires": ["features.metadata_v2"],
     "help": "The catalogs this deployment manages: the only ones it changes, adopts new tables in, or accepts "
             "edits to. Names or patterns, such as sales_dev or *_dev; * means every catalog. Blank = it reads "
             "and plans every governed catalog but changes none, and enforce doesn't run. On a dev or stage "
             "deployment that shares the metastore with production, list only that environment's catalogs."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_ENFORCE_SCHEMAS",
     "label": "Enforce only in these schemas", "type": "string_list", "add_label": "Add schema",
     "requires": ["features.metadata_v2"],
     "item_check": "catalog_schema",
     "help": "What enforce writes to: catalog.schema names or patterns from the catalogs above, such as "
             "sales_dev.bronze or sales_dev.*_raw, or * for every schema and the catalogs' own tags. Everything "
             "else in those catalogs is still checked and can still be edited here, but is only reported, as if "
             "syncing were set to plan; a catalog's own tags are outside every named schema. Blank = enforce "
             "writes nothing."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_NEW_OBJECT_POLL_SECONDS",
     "label": "New-table check interval (seconds)", "type": "int", "min": 0,
     "requires": ["features.metadata_v2"],
     "help": "How often newly created or altered tables and views are looked for, so tags declared before a "
             "table existed are applied soon after it's created. 0 = only the sweep and explicit reconcile "
             "calls pick them up."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_NEW_OBJECT_POLICY",
     "label": "New objects with no desired state", "type": "select", "options": ["adopt", "ignore"],
     "requires": ["features.metadata_v2"],
     "help": "Adopt (default) = a new table's create-time tags and description become its desired state, so tags "
             "a pipeline sets in CREATE ... TAGS are kept. Ignore = the table stays unmanaged until someone edits "
             "it here. Only applies in the catalogs listed under Catalogs to reconcile."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_NEW_OBJECT_QUIET_MINUTES",
     "label": "Wait after a new table changes (minutes)", "type": "int", "min": 0, "max": 1440,
     "requires": ["features.metadata_v2"],
     "help": "A new table, or one dropped and recreated, is left alone until it has gone this long without "
             "changing, then adopted or synced. Pipelines often create a table and tag it a moment later; "
             "taking it over in between would treat those tags as drift and remove them. When a table that "
             "already has desired state is created or recreated, tags it was created with that its desired "
             "state doesn't set are kept. 0 = no wait. Default 10."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_EXEMPT_KEYS",
     "label": "Exempt tag keys", "type": "string_list", "add_label": "Add key",
     "requires": ["features.metadata_v2"],
     "help": "Keys the reconciler never sets or removes and that edits can't change. Keep "
             "system.certification_status here: OmniGuard owns it."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_MAX_REMOVALS_PER_RUN",
     "label": "Max removals per hour", "type": "int", "min": 0,
     "requires": ["features.metadata_v2"],
     "help": "How many tags or descriptions syncing may remove or blank out in an hour, counted across every "
             "run. A run that would go over applies nothing, is marked paused under Sync history, and alerts "
             "governance. Guards against an import or adopt gone wrong stripping tags in bulk. Removals an admin "
             "approved by resuming a paused run don't count, and clearing a pause starts the count again. 0 = every "
             "removal waits for review, so syncing only adds unless an admin resumes the run. Default 50."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_APPLY_CONCURRENCY",
     "label": "Statements in parallel", "type": "int", "min": 1, "max": 32,
     "requires": ["features.metadata_v2"],
     "help": "How many tag and description statements the reconciler runs at once, each on a different table. "
             "Higher applies large changes faster but puts more load on the SQL warehouse."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_ORPHAN_RETENTION_DAYS",
     "label": "Keep dropped objects (days)", "type": "int", "min": 1,
     "requires": ["features.metadata_v2"],
     "help": "Desired state for a dropped table is kept this long, and re-applied if the table is recreated "
             "(tags the new table was created with that it doesn't set are kept too). After that it is removed "
             "(still visible in History), but only once a later full check of its catalog has read it "
             "successfully and still not found the table, and only while syncing is set to enforce."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_RUN_HISTORY_DAYS",
     "label": "Keep sync history (days)", "type": "int", "min": 0,
     "requires": ["features.metadata_v2"],
     "help": "Sync history runs, and the statements each listed, are deleted after this many days, a little "
             "at a time after each full check. Report-only checks list the same statements every hour, so "
             "history otherwise grows without end. Paused runs and the newest run of each kind are always "
             "kept; tag and description changes stay in History regardless. 0 = keep everything. Default 30."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_MAX_MISSING_PERCENT",
     "label": "Max share missing per check (%)", "type": "int", "min": 0, "max": 100,
     "requires": ["features.metadata_v2"],
     "help": "A full check that would mark more than this percent of a catalog's objects as dropped (and more "
             "than 500 of them) isn't trusted: nothing from it is saved and the catalog shows as Couldn't read. "
             "Losing access to part of a catalog looks exactly like a mass drop. If a large drop is real, raise "
             "this, run Check now, then set it back. 100 = never refuse. Default 5."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_MAX_ROWS_PER_READ",
     "label": "Largest catalog read (rows)", "type": "int", "min": 0,
     "requires": ["features.metadata_v2"],
     "help": "A full check holds each catalog's tables, columns and tags in memory while it saves them. A "
             "catalog with more rows than this in any one of those reads is skipped and shows as Couldn't "
             "read, instead of running the app out of memory and stopping every check. Raise it only if the "
             "app has memory to spare. 0 = no limit. Default 2,000,000."},
    {"group": "Metadata Manager", "section": "Reconciler", "key": "METADATA_ADOPT_MAX_READ_AGE_MINUTES",
     "label": "Freshest copy to start managing from (minutes)", "type": "int", "min": 0,
     "requires": ["features.metadata_v2"],
     "help": "Starting to manage an object copies the tags and description Unity Catalog had at the last check, "
             "and syncing then removes anything the copy is missing. Start managing, and an import that starts "
             "managing objects, are refused unless the catalog was last read in full within this many minutes; "
             "the message says to run Check now under Sync history. A first edit of up to 200 tables re-reads "
             "them from Unity Catalog itself, and is refused if that read fails. 0 = no check."},
    {"group": "Metadata Manager", "section": "Permissions", "key": "METADATA_OWNER_TAG_KEY",
     "label": "Owner tag key", "type": "string", "requires": ["features.metadata_v2"],
     "help": "Members of the group named by this tag may edit the object's tags and description. When the object "
             "has no such tag, its table's, schema's or catalog's applies. Several groups may be listed, "
             "comma-separated. Changing the tag itself always needs approval."},
    {"group": "Metadata Manager", "section": "Permissions", "key": "METADATA_UC_OWNER_IS_AUTHORITY",
     "label": "Unity Catalog owner can edit", "type": "bool", "requires": ["features.metadata_v2"],
     "help": "On = the object's owner in Unity Catalog (a user or group) may also edit it."},
    {"group": "Metadata Manager", "section": "Permissions", "key": "METADATA_EDITOR_ROLES",
     "label": "Editor roles", "type": "string_list", "add_label": "Add role",
     "requires": ["features.metadata_v2"],
     "help": "App roles, besides Super Admin, that may edit every object. Their sensitive changes still need "
             "approval."},
    {"group": "Metadata Manager", "section": "Permissions", "key": "METADATA_BROWSE_ROLES",
     "label": "Browse roles", "type": "string_list", "add_label": "Add role",
     "requires": ["features.metadata_v2"],
     "help": "App roles that may search and view every object's tags and descriptions. Super Admins and "
             "editor roles always can. Anyone else sees only the objects they own (by owner tag, or Unity Catalog "
             "owner when that counts); with nothing owned, they can't open it. Blank = admins and editor roles "
             "only."},
    {"group": "Metadata Manager", "section": "Permissions", "key": "METADATA_GOVERNANCE_APPROVER_GROUP",
     "label": "Governance approver group", "type": "string", "requires": ["features.metadata_v2"],
     "help": "Exact display name of the Databricks group that approves sensitive changes and changes to objects "
             "with no owner tag. Blank = no group: Application Admins approve the sensitive-change step, and a "
             "change to an object with no owner tag has no approver (only a Super Admin can act on it, and only "
             "while break-glass approvals are on), so set a group."},
    {"group": "Metadata Manager", "section": "Tag policy", "key": "METADATA_KEY_MODE",
     "label": "Allowed keys", "type": "select", "options": ["open", "known_only"],
     "requires": ["features.metadata_v2"],
     "help": "Open (default) = any key may be set; the key field accepts free text and suggests keys already in "
             "use. Known only = only keys listed under Key policies may be set, and the key field becomes a "
             "dropdown of those keys (only the ones that apply to the object being edited). Tags already on an "
             "object with other keys can still be removed."},
    {"group": "Metadata Manager", "section": "Tag policy", "key": "METADATA_KEY_POLICIES",
     "label": "Key policies", "type": "collection", "unique": "key", "add_label": "Add key",
     "requires": ["features.metadata_v2"],
     "help": "Rules per tag key, checked on every preview and save. Applies to: comma-separated catalog, schema, "
             "table, column (blank = all); put just catalog (or just schema) to reserve a key for that level, so "
             "it can't be set on tables, views or columns. Allowed values: comma-separated (blank = any). Pattern: a regular "
             "expression the whole value must match. Editor groups: comma-separated; when set, only those groups "
             "and admins may change the key. Sensitive: every change to the key needs approval. Required: once "
             "set on an object of the listed kinds, the tag can't be removed (its value can still be changed); "
             "it's marked with a shield in the editor. It doesn't add the tag to objects that lack it. Value required: "
             "the tag can't be added or saved without a value. The two are independent: turn both on for a tag "
             "that must always carry a value.",
     "columns": [
         {"key": "key", "label": "Key", "type": "string", "required": True, "placeholder": "classification"},
         {"key": "applies_to", "label": "Applies to", "type": "string", "placeholder": "table, column",
          "help": "catalog or schema alone reserves the key for that level"},
         {"key": "allowed_values", "label": "Allowed values", "type": "string", "placeholder": "public, internal"},
         {"key": "pattern", "label": "Pattern", "type": "string", "placeholder": "^[a-z_]+$"},
         {"key": "editor_groups", "label": "Editor groups", "type": "string", "placeholder": "data-stewards"},
         {"key": "sensitive", "label": "Sensitive", "type": "bool"},
         {"key": "required", "label": "Required", "type": "bool",
          "help": "Can't be removed once set"},
         {"key": "value_required", "label": "Value required", "type": "bool",
          "help": "A blank or key-only value is refused"},
         {"key": "description", "label": "Description", "type": "string"},
     ]},
    {"group": "Metadata Manager", "section": "Tag policy", "key": "METADATA_CLASSIFICATION_KEY",
     "label": "Classification key", "type": "string", "requires": ["features.metadata_v2"],
     "help": "Lowering or removing this key's value needs approval. Blank = no downgrade check."},
    {"group": "Metadata Manager", "section": "Tag policy", "key": "METADATA_CLASSIFICATION_LEVELS",
     "label": "Classification levels", "type": "string_list", "add_label": "Add level",
     "requires": ["features.metadata_v2"],
     "help": "The classification values from least to most sensitive. Moving a value down this list is a "
             "downgrade."},
    {"group": "Metadata Manager", "section": "Tag policy", "key": "METADATA_PII_KEYS",
     "label": "PII flag keys", "type": "string_list", "add_label": "Add key",
     "requires": ["features.metadata_v2"],
     "help": "Removing one of these tags, or setting it to false, no or 0, needs approval."},
    {"group": "Metadata Manager", "section": "Environments", "key": "METADATA_ENVIRONMENTS",
     "label": "Environments", "type": "collection", "unique": "key", "add_label": "Add environment",
     "requires": ["features.metadata_v2"],
     "help": "Which catalogs belong to which environment. A catalog belongs to the first row that lists it in "
             "Catalogs (comma-separated) or whose pattern matches it. {base} in the pattern also finds the same "
             "object in other environments, so a change can be copied or promoted (sales_dev under {base}_dev "
             "becomes sales_prd under {base}_prd). Approval: sensitive = only sensitive changes need approval; "
             "all = every change in this environment does.",
     "columns": [
         {"key": "key", "label": "Key", "type": "string", "required": True, "placeholder": "dev"},
         {"key": "catalog_pattern", "label": "Catalog pattern", "type": "string", "placeholder": "{base}_dev"},
         {"key": "catalogs", "label": "Catalogs", "type": "string", "placeholder": "sandbox, scratch"},
         {"key": "approval", "label": "Approval", "type": "select", "required": True,
          "options": ["sensitive", "all"]},
     ]},
    {"group": "Metadata Manager", "section": "Environments", "key": "METADATA_PUSH_DOWN_DEFAULT",
     "label": "Copy production changes down", "type": "bool", "requires": ["features.metadata_v2"],
     "help": "The environment rows run from lowest to highest, and the last one is production. On = a change "
             "made in production is also made in every lower environment: Review and save starts with them "
             "ticked, and the editor can untick any of them for that change. API and assistant changes that "
             "don't name environments are copied down too (send push_down=false or an environments list to "
             "choose). Only what the change sets is copied, so other differences in lower environments stay."},
    {"group": "Metadata Manager", "section": "Environments", "key": "METADATA_PROMOTE_IN_ORDER",
     "label": "Move changes up one environment at a time", "type": "bool", "requires": ["features.metadata_v2"],
     "help": "On = a change copied to a higher environment must also be copied to every environment in "
             "between: from dev, stg can only be ticked once tst is, and prd once stg is. Applies to tags and "
             "descriptions, on Review and save, Copy to another environment, the API and the assistant. "
             "Copying down to a lower environment is never limited."},
    {"group": "Metadata Manager", "section": "Tag policy", "key": "METADATA_CONTAINER_DESCRIPTIONS",
     "label": "Manage catalog and schema descriptions", "type": "bool", "requires": ["features.metadata_v2"],
     "help": "On = the description of a catalog or schema itself is managed here like any other, which needs "
             "MANAGE (or ownership) for the governance service principal. Off = only table, view and column "
             "descriptions are managed: catalog and schema descriptions are left as Unity Catalog has them, "
             "aren't reported as out of sync, and can't be edited here. Their tags are still managed either "
             "way (tags need only APPLY TAG). Table, view and column descriptions need SELECT and MODIFY."},
    {"group": "Metadata Manager", "section": "Limits", "key": "METADATA_MAX_OBJECTS_PER_CHANGE",
     "label": "Max objects per change", "type": "int", "min": 1, "max": 100000,
     "requires": ["features.metadata_v2"],
     "help": "The most objects (tables, columns, schemas, catalogs) one change can touch. A system principal's "
             "own limit can be higher."},
    {"group": "Metadata Manager", "section": "Tag policy", "key": "METADATA_ABAC_CHECK",
     "label": "Check access policies in previews", "type": "bool",
     "requires": ["features.metadata_v2"],
     "help": "A preview reads the column masks and row filters on the changed objects and warns when a tag "
             "they key on changes, since that changes who can see the data. Needs READ METADATA for the "
             "governance service principal; turn off if previews are slow or it can't read them."},
    {"group": "Metadata Manager", "section": "Tag policy", "key": "METADATA_LINT_CHECK",
     "label": "Warn about suspected typos in previews", "type": "bool",
     "requires": ["features.metadata_v2"],
     "help": "A preview compares the tag keys and values you set with the ones already in use and warns about "
             "near-misses (such as `clasification` for `classification`), differences only in capitalisation, "
             "stray spaces and unusual characters. It only warns; it never blocks a change."},
    {"group": "Metadata Manager", "section": "Limits", "key": "METADATA_MIN_REASON_LENGTH",
     "label": "Minimum reason length (direct changes)", "type": "int", "min": 0,
     "requires": ["features.metadata_v2"],
     "help": "Characters required in the reason for a change saved directly. 0 = optional."},
    {"group": "Metadata Manager", "section": "Limits", "key": "METADATA_MIN_JUSTIFICATION_LENGTH",
     "label": "Minimum justification length (approvals)", "type": "int", "min": 0,
     "requires": ["features.metadata_v2"],
     "help": "Characters required in the justification of a change that needs approval."},
    {"group": "Metadata Manager", "section": "AI descriptions", "key": "METADATA_AI_DESCRIPTIONS",
     "label": "AI-generated descriptions", "type": "bool", "requires": ["features.metadata_v2"],
     "help": "On = a table's page offers AI generate, which drafts descriptions for the table and its columns "
             "with the model set below. The model is sent the catalog, schema and table names, the table type "
             "and description, each column's name, data type and description, and the tag keys and values on "
             "the table and its columns. It is never sent row data or sample values. Suggestions are only "
             "staged as unsaved edits: nothing is saved until the person reviews and saves them, and they go "
             "through the same approval rules as a typed edit. Off hides the buttons and refuses the API call."},
    {"group": "Metadata Manager", "section": "AI descriptions", "key": "METADATA_AI_DESCRIPTION_ENDPOINT",
     "label": "Description model", "type": "string", "requires": ["features.metadata_v2"],
     "help": "The AI Gateway model that writes the suggestions (e.g. 'system.ai.claude-sonnet-5'). "
             "Blank = the assistant's model."},
    {"group": "Metadata Manager", "section": "AI descriptions", "key": "METADATA_AI_DESCRIPTION_MAX_COLUMNS",
     "label": "Max columns per request", "type": "int", "min": 1, "max": 2000,
     "requires": ["features.metadata_v2"],
     "help": "The most columns one AI generate click describes. Columns past this are listed as skipped; "
             "click again after saving to describe the rest. Default 200."},
    {"group": "Metadata Manager", "section": "AI descriptions", "key": "METADATA_AI_DESCRIPTION_BATCH_SIZE",
     "label": "Columns per model call", "type": "int", "min": 1, "max": 200,
     "requires": ["features.metadata_v2"],
     "help": "A wide table is described in several model calls of this many columns, run a few at a time. "
             "Lower it if the model cuts its answer short. Default 50."},
    {"group": "Metadata Manager", "section": "AI descriptions", "key": "METADATA_AI_DESCRIPTION_GUIDANCE",
     "label": "House style", "type": "textarea", "requires": ["features.metadata_v2"],
     "help": "Optional style notes added to the model's instructions, such as 'Use British spelling' or "
             "'Start with a noun phrase, no trailing full stop'. Blank = concise plain-English descriptions."},
    {"group": "Metadata Manager", "section": "AI descriptions", "key": "METADATA_AI_AUTO_DESCRIBE",
     "label": "Describe new tables automatically", "type": "bool", "requires": ["features.metadata_v2"],
     "help": "On = when a table starts being managed here (adopted) without a description, one is written for "
             "it and for each of its columns without one, and saved straight away, marked as AI-generated in "
             "its Activity. If the same table in another environment already has a description, that one is "
             "copied instead. Needs AI-generated descriptions on. Descriptions typed by a person are never "
             "replaced. Off by default."},
    {"group": "Metadata Manager", "section": "AI descriptions", "key": "METADATA_AI_AUTO_DESCRIBE_PER_HOUR",
     "label": "Tables described automatically per hour", "type": "int", "min": 1, "max": 10000,
     "requires": ["features.metadata_v2"],
     "help": "The most tables the automatic descriptions call the model for in an hour, so adopting a whole "
             "catalog doesn't send thousands of calls at once. The rest wait their turn. Default 60."},

    # ===================================================================
    # Control Tower
    # ===================================================================
    # --- Workflow Studio ------------------------------------------------
    {"group": "Workflow Studio", "key": "WORKFLOW_AUTHORING_LOCKED", "label": "Lock workflow authoring",
     "type": "bool",
     "help": "On = no in-place workflow editing; workflows change only via bundle import. Usually locked in prod."},
    {"group": "Workflow Studio", "key": "AGENT_AUTHORING_MAX_ITERATIONS",
     "label": "Assistant max tool iterations", "type": "int", "min": 1,
     "help": "Separate, larger budget for the workflow-authoring assistant. One design turn "
             "spends ~9 calls (research, preview, validate, save, save tests, run tests, fix, "
             "re-save); too low and it stops mid-design after saving."},
    {"group": "Workflow Studio", "section": "Tests", "key": "WORKFLOW_TESTS_ENABLED", "label": "Enable workflow tests",
     "type": "bool",
     "help": "On = admins can run a workflow's test cases from Workflow Studio. Each case starts a real agent "
             "conversation with every mutating tool sandboxed (nothing is provisioned), so it costs model calls. "
             "Off = the Tests tab is read-only."},
    {"group": "Workflow Studio", "section": "Tests", "key": "WORKFLOW_TESTS_AUTO_RUN",
     "label": "Assistant runs tests automatically", "type": "bool",
     "help": "On (default) = after the Workflow Studio assistant writes test cases it runs them and waits for the "
             "verdicts before replying, then fixes what fails — thorough, but a run can take several minutes. "
             "Off = it writes and saves the cases and replies right away; run them yourself with Run all in the "
             "Tests tab. Useful for demos."},
    {"group": "Workflow Studio", "section": "Tests", "key": "WORKFLOW_TEST_CONCURRENCY", "label": "Cases run in parallel",
     "type": "int", "min": 1, "max": 10,
     "help": "How many cases of one 'Run all' execute at the same time. Each is a full agent turn, so raising "
             "this multiplies load on the model endpoint."},
    {"group": "Workflow Studio", "section": "Tests", "key": "WORKFLOW_TEST_TIMEOUT_SECONDS",
     "label": "Per-case timeout (seconds)", "type": "int", "min": 30,
     "help": "Wall-clock cap for one case (agent run plus judge). A case that exceeds it is recorded as an error "
             "rather than holding the run open."},
    {"group": "Workflow Studio", "section": "Tests", "key": "WORKFLOW_TEST_PASS_THRESHOLD",
     "label": "Pass threshold (score)", "type": "int", "min": 0, "max": 100,
     "help": "Judge score at or above which a case counts as passing. The judge also returns its own verdict; "
             "this is the numeric bar applied to it."},
    {"group": "Workflow Studio", "section": "Tests", "key": "WORKFLOW_TEST_RUNS_PER_HOUR",
     "label": "Max cases per admin per hour", "type": "int", "min": 1,
     "help": "Rate limit on this agent-invocation surface, counted per admin across run groups."},
    {"group": "Workflow Studio", "section": "Tests", "key": "WORKFLOW_TESTS_BLOCK_PUBLISH",
     "label": "Block publish on failing tests", "type": "bool",
     "help": "On = a workflow with a failing or never-run enabled case cannot be published. Off (default) = the "
             "publish confirmation warns instead, since the judge is non-deterministic."},

    # --- Context Catalog: search (app/services/context_search_index.py) ---
    {"group": "Context Catalog", "section": "Search", "key": "CONTEXT_CATALOG_SEMANTIC_SEARCH",
     "label": "Semantic search", "type": "bool",
     "help": "On (default) = the assistant finds passages by meaning as well as by words, so a question phrased "
             "differently from the document still matches. Needs a PostgreSQL database with the pgvector "
             "extension; without it, or if the embedding model is unreachable, search quietly uses words only. "
             "Off = words only."},
    {"group": "Context Catalog", "section": "Search", "key": "CONTEXT_CATALOG_EMBEDDING_MODEL",
     "label": "Embedding model", "type": "string", "placeholder": "system.ai.gte-large-en",
     "help": "The model that turns passages and questions into vectors, called through the AI Gateway. Use a "
             "Unity Catalog model reference such as system.ai.gte-large-en, system.ai.bge-large-en or "
             "system.ai.qwen3-embedding-0-6b; it must return 1024-dimension vectors, and the app's service "
             "principal must be allowed to use it. A bare serving-endpoint name (a custom endpoint) is called "
             "directly instead. The older databricks-* endpoint names are being retired. Changing the model "
             "re-embeds the whole catalog in the background; words-only search keeps working meanwhile."},

    # --- Context Catalog: document freshness ------------------------------
    {"group": "Context Catalog", "section": "Document freshness", "key": "CONTEXT_CATALOG_STALE_AFTER_DAYS",
     "label": "Stale after (days)", "type": "int", "min": 1,
     "help": "A published document is marked Stale when it hasn't been edited or marked reviewed for this many "
             "days. Drives the Stale badge in the Context Catalog and the Teams reminders. Applies immediately."},
    {"group": "Context Catalog", "section": "Teams reminders", "key": "CONTEXT_CATALOG_STALE_REMINDERS_ENABLED",
     "label": "Send stale-document reminders", "type": "bool",
     "help": "On = on the schedule below, post the stale published documents to a Microsoft Teams channel, "
             "mentioning each owner (the document owner, else the domain's primary owner). Needs the Teams "
             "webhook secret — see Platform Administration. Off (default) = nothing is posted."},
    {"group": "Context Catalog", "section": "Teams reminders", "key": "CONTEXT_CATALOG_STALE_REMINDER_CRON",
     "label": "Reminder schedule", "type": "cron",
     "help": "When reminders are posted (5-field cron, UTC). Default: Mondays 15:00 UTC. Leave BLANK to post only "
             "with Run now in the Context Catalog."},
    {"group": "Context Catalog", "section": "Teams reminders", "key": "CONTEXT_CATALOG_STALE_RENOTIFY_DAYS",
     "label": "Re-remind after (days)", "type": "int", "min": 1,
     "help": "A document that was in a reminder isn't mentioned again until this many days have passed, so a "
             "schedule more frequent than this doesn't repeat itself. Editing or marking it reviewed resets it."},
    {"group": "Context Catalog", "section": "Teams reminders", "key": "CONTEXT_CATALOG_STALE_MAX_DOCS_PER_OWNER",
     "label": "Documents listed per owner", "type": "int", "min": 1, "max": 50,
     "help": "Longer lists end with '…and N more'; the unlisted documents are listed first next time."},

    # --- Context Catalog: Git sync (app/services/context_catalog_git.py) --
    {"group": "Context Catalog", "section": "Git sync", "key": "CONTEXT_CATALOG_GIT_ENABLED",
     "label": "Sync with Git", "type": "bool",
     "help": "On = this environment's catalog syncs with its branch below: saves are committed by the editor "
             "within seconds, and changes merged in Git are imported on the schedule or with Sync from Git. "
             "Needs a GitHub token with contents read/write on the repo (see Platform Administration). "
             "Off (default) = the catalog lives only in this environment's database."},
    {"group": "Context Catalog", "section": "Git sync", "key": "CONTEXT_CATALOG_GIT_REPO",
     "label": "Repository", "type": "string", "placeholder": "my-org/context-catalog",
     "help": "owner/repo, or the repo's https URL (GitHub Enterprise Server hosts work too)."},
    {"group": "Context Catalog", "section": "Git sync", "key": "CONTEXT_CATALOG_GIT_BRANCHES",
     "label": "Branch per environment", "type": "collection", "unique": "environment",
     "add_label": "Add environment",
     "help": "Which branch each environment syncs with. Environment is the deployment's ENVIRONMENT value; "
             "aliases are other spellings of it, comma-separated. Push on = saves in that environment are "
             "committed to the branch. Push off = it only reads the branch and mirrors it, discarding edits "
             "made in the app (stage reads prod this way, so it can never commit to prod). An environment "
             "with no row doesn't sync.",
     "columns": [
         {"key": "environment", "label": "Environment", "type": "string", "required": True, "placeholder": "dev"},
         {"key": "aliases", "label": "Aliases", "type": "string", "placeholder": "development"},
         {"key": "branch", "label": "Branch", "type": "string", "required": True, "placeholder": "dev"},
         {"key": "push", "label": "Push", "type": "bool"},
     ]},
    {"group": "Context Catalog", "section": "Git sync", "key": "CONTEXT_CATALOG_GIT_BASE_PATH",
     "label": "Folder in the repo", "type": "string", "placeholder": "context-catalog",
     "help": "Repo folder holding the catalog: one sub-folder per domain, one markdown file per document. "
             "Blank = the repo root. Changing it (or the repo or branch) starts a fresh first sync."},
    {"group": "Context Catalog", "section": "Git sync", "key": "CONTEXT_CATALOG_GIT_POLL_CRON",
     "label": "Pull schedule", "type": "cron",
     "help": "How often the branch is checked for changes merged in Git (5-field cron, UTC). Saves in the app "
             "are pushed within seconds regardless. Leave BLANK to pull only with Sync from Git."},
    {"group": "Context Catalog", "section": "Git sync", "key": "CONTEXT_CATALOG_DIRECT_EDITING_ENABLED",
     "label": "Allow editing in the app", "type": "bool",
     "help": "Off = documents and domains can't be created, edited, uploaded, imported or deleted in this "
             "environment; admins see a link to the branch and make changes through pull requests instead. "
             "Sync from Git keeps working. On (default) = edit in the app as usual."},

    # --- Context Catalog: AI review (app/services/context_catalog_review) ---
    {"group": "Context Catalog", "section": "AI review", "key": "CONTEXT_CATALOG_REVIEW_RUBRIC",
     "label": "Reviewer rubric", "type": "textarea",
     "help": "How Review grades a document. Reword freely: the five metrics (completeness, newcomer clarity, "
             "accuracy, actionability, findability), the report format and the rule that document and "
             "Confluence text is untrusted are fixed in code."},
    {"group": "Context Catalog", "section": "AI review", "key": "CONTEXT_CATALOG_REVIEW_MODEL",
     "label": "Reviewer model", "type": "string",
     "help": "AI Gateway model reference the reviewer uses, called the same way as the agent's model. BLANK = "
             "the agent's model and reasoning effort. The rewrite is a long answer, so pick a model with a large "
             "output limit."},
    {"group": "Context Catalog", "section": "AI review", "key": "CONTEXT_CATALOG_REVIEW_REASONING_EFFORT",
     "label": "Reviewer reasoning effort", "type": "select", "options": ["", "none", "low", "medium", "high"],
     "help": "Only used when a Reviewer model is set. BLANK omits the parameter (right for Claude and Llama). "
             "gpt-5-6-luna rejects tools with anything but 'none'."},
    {"group": "Context Catalog", "section": "AI review", "key": "CONTEXT_CATALOG_REVIEW_MAX_TURNS",
     "label": "Reviewer tool rounds", "type": "int", "min": 2, "max": 40,
     "help": "Upper bound on rounds of searching the catalog and Confluence for one document. When it runs "
             "out, the reviewer submits with what it has found."},
    {"group": "Context Catalog", "section": "AI review", "key": "CONTEXT_CATALOG_REVIEW_TIME_LIMIT_SECONDS",
     "label": "Reviewer time limit per document (s)", "type": "int", "min": 30, "max": 1800,
     "help": "Safety net for a slow model: after this long the reviewer must submit with what it has."},
    {"group": "Context Catalog", "section": "AI review", "key": "CONTEXT_CATALOG_REVIEW_CONCURRENCY",
     "label": "Documents reviewed at once", "type": "int", "min": 1, "max": 8,
     "help": "How many documents Review all works on in parallel. Raise it for a large catalog if the model's "
             "rate limit allows; lower it if reviews fail with rate-limit errors."},
    {"group": "Context Catalog", "section": "AI review", "key": "CONTEXT_CATALOG_CONFLUENCE_CONNECTION",
     "label": "Confluence MCP connection", "type": "string", "placeholder": "atlassian_mcp",
     "help": "Name of the Unity Catalog HTTP connection to the Atlassian MCP server. The reviewer reaches it "
             "through Databricks' external MCP proxy as the admin who selected Review, so it only sees pages "
             "that admin can see, and can only call read-only Confluence tools. Needs the app's mcp.external "
             "user scope and USE CONNECTION on the connection (see Platform Administration). BLANK = review "
             "against the catalog alone."},
    {"group": "Context Catalog", "section": "AI review", "key": "CONTEXT_CATALOG_CONFLUENCE_SITE",
     "label": "Confluence site", "type": "string", "placeholder": "https://your-org.atlassian.net",
     "help": "Only needed when the Atlassian account can reach several sites: the site URL or cloudId to "
             "search. BLANK = the first site the account can reach."},

    # --- Preview Features -----------------------------------------------
    {"group": "Preview Features", "key": "PREVIEW_FEATURE_SYNC_CRON", "label": "Sync cron",
     "type": "cron", "requires": ["features.preview_features"],
     "help": "How often previews are re-read from every target workspace and the docs feed, and approved "
             "requests re-verified (5-field cron, UTC). Leave BLANK to sync only when Sync now is clicked."},
    {"group": "Preview Features", "key": "PREVIEW_FEATURE_FEED_URL", "label": "Release-notes feed URL",
     "type": "string", "requires": ["features.preview_features"],
     "help": "The Databricks docs RSS feed used for account-level previews, announcements and docs links. "
             "Use your cloud's feed (aws, azure or gcp in the path). Must be on docs.databricks.com. "
             "Blank skips the feed."},
    {"group": "Preview Features", "key": "PREVIEW_FEATURE_SITEMAP_URL", "label": "Docs sitemap URL",
     "type": "string", "requires": ["features.preview_features"],
     "help": "The docs sitemap used to suggest a documentation page for previews that have none. "
             "Must be on docs.databricks.com. Blank skips suggestions."},
    {"group": "Preview Features", "key": "PREVIEW_FEATURE_SYNC_CONCURRENCY", "label": "Reads in parallel per workspace",
     "type": "int", "min": 1, "max": 32, "requires": ["features.preview_features"],
     "help": "How many preview values are read at the same time from one workspace (each workspace lists "
             "around 150 previews)."},
    {"group": "Preview Features", "key": "PREVIEW_FEATURE_RETIRE_AFTER_SYNCS", "label": "Retire after missed syncs",
     "type": "int", "min": 1, "requires": ["features.preview_features"],
     "help": "A preview no workspace lists for this many syncs in a row is removed from the list (kept "
             "for history), and any open request for it is closed."},
    {"group": "Preview Features", "section": "Approvals", "key": "PREVIEW_FEATURE_WORKSPACE_APPROVER_EMAIL",
     "label": "Workspace preview approvers", "type": "string", "requires": ["features.preview_features"],
     "help": "Who is emailed, and assigned the approval, when someone requests a workspace-level preview. "
             "Comma-separate addresses (a distribution list is fine). Blank = no email; Application Admins "
             "still see it in Pending Approvals. Takes effect on the next request."},
    {"group": "Preview Features", "section": "Approvals", "key": "PREVIEW_FEATURE_ACCOUNT_APPROVER_EMAIL",
     "label": "Account preview approvers", "type": "string", "requires": ["features.preview_features"],
     "help": "Who is emailed, and assigned the approval, when someone requests an account-level preview. "
             "Comma-separate addresses (a distribution list is fine). Blank = no email; Application Admins "
             "still see it in Pending Approvals. Takes effect on the next request."},

    # --- Access Rules ----------------------------------------------------
    {"group": "Access Rules", "section": "Environments & export", "key": "RBAC_ENVIRONMENTS",
     "label": "Environments", "type": "collection", "unique": "key", "add_label": "Add environment",
     "help": "One row per environment in the access-rules workbook. The sheet suffix builds that environment's "
             "sheet names from the patterns below (e.g. Dev → UC_Securables_RBAC_Dev). Aliases are other "
             "spellings of the environment, comma-separated. The export path is the folder its CSVs are "
             "written to (a UC Volume or Workspace path); blank = its sheets are not exported. Workspaces "
             "(comma-separated) are the names offered for WorkspaceName, and for SecurableName on workspace and "
             "workspace entitlement rows, on its workspace sheet; Catalogs (comma-separated) are the names "
             "offered for Catalog on its UC sheet. When set, a request or edit can add only those names "
             "(requests are blocked, direct edits warned); blank = typed freely. Self-service "
             "off = requests can't change it. Write privileges off = requests can't add MODIFY or other write "
             "privileges. Service principals off = only groups can be granted. Two-person rule on = a direct "
             "edit becomes a request another approver must approve.",
     "columns": [
         {"key": "key", "label": "Key", "type": "string", "required": True, "placeholder": "dev"},
         {"key": "aliases", "label": "Aliases", "type": "string", "placeholder": "development"},
         {"key": "sheet_suffix", "label": "Sheet suffix", "type": "string", "required": True, "placeholder": "Dev"},
         {"key": "export_path", "label": "Export path", "type": "string",
          "placeholder": "/Volumes/catalog/schema/volume/rbac/dev"},
         {"key": "workspaces", "label": "Workspaces", "type": "string", "placeholder": "ws-dev, ws-dev-analytics"},
         {"key": "catalogs", "label": "Catalogs", "type": "string", "placeholder": "sales_dev, finance_dev"},
         {"key": "self_service", "label": "Self-service", "type": "bool"},
         {"key": "write_privileges", "label": "Write privileges", "type": "bool"},
         {"key": "service_principals", "label": "Service principals", "type": "bool"},
         {"key": "two_person_rule", "label": "Two-person rule", "type": "bool"},
     ]},
    {"group": "Access Rules", "section": "Environments & export", "key": "RBAC_UC_SHEET_PATTERN",
     "label": "UC sheet name pattern", "type": "string",
     "help": "Name of each environment's UC securables sheet. {suffix} is the environment's sheet suffix."},
    {"group": "Access Rules", "section": "Environments & export", "key": "RBAC_WS_SHEET_PATTERN",
     "label": "Workspace sheet name pattern", "type": "string",
     "help": "Name of each environment's workspace securables sheet. {suffix} is the environment's sheet suffix."},
    {"group": "Access Rules", "section": "Environments & export", "key": "RBAC_METASTORE_SHEET",
     "label": "Metastore sheet name", "type": "string",
     "help": "Name of the single sheet that holds metastore-level rules for every environment."},
    {"group": "Access Rules", "section": "Environments & export", "key": "RBAC_METASTORE_EXPORT_PATH",
     "label": "Metastore export path", "type": "string",
     "help": "Folder the metastore sheet's CSV is written to. It belongs to no single environment, so it has "
             "its own path. Blank = not exported."},
    {"group": "Access Rules", "section": "Environments & export", "key": "RBAC_EXPORT_CRON",
     "label": "Export schedule", "type": "cron",
     "help": "When every sheet is written to its CSV (5-field cron, UTC). A run is skipped when nothing has "
             "changed since the last successful export. Leave BLANK to export only with Export now."},
    {"group": "Access Rules", "section": "Environments & export", "key": "RBAC_EXPORT_ON_CHANGE",
     "label": "Also export after every change", "type": "bool",
     "help": "On = an export also runs shortly after any change is recorded, instead of waiting for the schedule."},
    {"group": "Access Rules", "section": "Environments & export", "key": "RBAC_CSV_BOM",
     "label": "Write a byte-order mark", "type": "bool",
     "help": "Off (default) matches Excel's 'CSV UTF-8' export without a byte-order mark. Turn on only if "
             "Compare with a manual export reports a missing byte-order mark."},
    {"group": "Access Rules", "section": "Environments & export", "key": "RBAC_CSV_LINE_ENDING",
     "label": "Line ending", "type": "select", "options": ["crlf", "lf"],
     "help": "CRLF (default) is what Excel writes, after every row including the last. Change only if "
             "Compare with a manual export reports a line-ending difference."},
    {"group": "Access Rules", "section": "Environments & export", "key": "RBAC_FILES_API_HOST",
     "label": "Files API host", "type": "string",
     "help": "Volume exports are uploaded with Files API 3.0 so each file is stored as text/csv; the workspace "
             "needs the 'Files API V3 with Large File Upload Support' preview turned on. Blank (default) = the "
             "workspace's regional host, <workspace-id>.storage.<region>.<domain>. Set it only if that host "
             "can't be worked out or reached."},
    {"group": "Access Rules", "section": "Environments & export", "key": "RBAC_EXPORT_SERVICE_PRINCIPAL",
     "label": "Export service principal", "type": "select", "options_from": "SERVICE_PRINCIPALS",
     "placeholder": "The app's service principal",
     "help": "Which service principal writes the exported files, for every environment and the metastore sheet, "
             "and runs Test on the Exports tab. Pick one from Admin → Settings → Service Principals and grant it "
             "write access to the export folders, so the app's own service principal doesn't need it. Blank = the "
             "app's own service principal. If the one picked can't sign in, exports fail and say why; they never "
             "fall back to the app's."},
    {"group": "Access Rules", "section": "Environments & export", "key": "RBAC_EXPORT_ARCHIVE_DAYS",
     "label": "Keep exported files (days)", "type": "int", "min": 0,
     "help": "How long each exported CSV stays downloadable from the Exports tab. 0 = forever."},
    {"group": "Access Rules", "section": "Approvers & access", "key": "RBAC_UC_APPROVER_GROUP",
     "label": "UC securables approver group", "type": "string",
     "help": "Exact display name of the Databricks group that approves requests for UC securables (catalogs, "
             "schemas, tables, views, volumes, functions) and edits those rows directly. Add approvers to this "
             "group directly; membership through a nested group may not be recognised. Blank = Application Admins "
             "approve and only Governance Admins edit. Takes effect on the next request."},
    {"group": "Access Rules", "section": "Approvers & access", "key": "RBAC_METASTORE_APPROVER_GROUP",
     "label": "Metastore approver group", "type": "string",
     "help": "Exact display name of the Databricks group that approves requests for metastore-level objects "
             "(connections, external locations, storage credentials) and edits the metastore sheet directly. "
             "Add approvers to this group directly; membership through a nested group may not be recognised. "
             "Blank = Application Admins approve and only Governance Admins edit."},
    {"group": "Access Rules", "section": "Approvers & access", "key": "RBAC_WS_APPROVER_GROUP",
     "label": "Workspace securables approver group", "type": "string",
     "help": "Exact display name of the Databricks group that approves requests for workspace assignments, "
             "entitlements and other workspace securables, and edits those rows directly. Add approvers to this "
             "group directly; membership through a nested group may not be recognised. Blank = Application Admins "
             "approve and only Governance Admins edit."},
    {"group": "Access Rules", "section": "Approvers & access", "key": "RBAC_VIEWER_ROLES",
     "label": "Viewer roles", "type": "string_list", "add_label": "Add role",
     "help": "App roles that can see every sheet, its history and its exports without editing."},
    {"group": "Access Rules", "section": "Approvers & access", "key": "RBAC_MAX_CHANGES_PER_COMMIT",
     "label": "Max row changes per save", "type": "int", "min": 1, "max": 5000,
     "help": "The most rows a single direct edit, revert or request can change."},
    {"group": "Access Rules", "section": "Approvers & access", "key": "RBAC_MIN_REASON_LENGTH",
     "label": "Minimum reason length (direct edits)", "type": "int", "min": 0,
     "help": "Characters required in the reason for a direct edit or a revert."},
    {"group": "Access Rules", "section": "Policy", "key": "RBAC_MIN_JUSTIFICATION_LENGTH",
     "label": "Minimum justification length (requests)", "type": "int", "min": 0,
     "help": "Characters required in a request's business justification."},
    {"group": "Access Rules", "section": "Policy", "key": "RBAC_ALLOWED_PRIVILEGES",
     "label": "Allowed privileges (allow only)", "type": "collection", "unique": "securable_type",
     "add_label": "Add securable type",
     "help": "The only privileges a request or direct edit can add, per securable type (comma-separated). A "
             "type with no row can't be granted anything new, and a privilege Databricks adds later can't be "
             "granted until an Application Admin adds it here. The Access Rules grid offers these as its choices. "
             "Removing privileges is always allowed, and existing rows are left as they are, even where they "
             "hold a privilege that isn't listed.",
     "columns": [
         {"key": "securable_type", "label": "Securable type", "type": "select", "required": True,
          "options": list(RBAC_SECURABLE_TYPES)},
         {"key": "privileges", "label": "Privileges", "type": "string", "placeholder": "USE_SCHEMA, SELECT"},
     ]},
    {"group": "Access Rules", "section": "Policy", "key": "RBAC_SYSTEM_GROUPS",
     "label": "System groups", "type": "string_list", "add_label": "Add group",
     "help": "Groups no request or direct edit may add to or remove from any rule (case-insensitive)."},
    {"group": "Access Rules", "section": "Policy", "key": "RBAC_DEFAULT_OWNER",
     "label": "Default owner", "type": "string",
     "help": "Owner written on new UC and metastore rows. Blank = the owner already used on that catalog, "
             "otherwise the sheet's most common owner."},
    {"group": "Access Rules", "section": "Policy", "key": "RBAC_NAMING_RULES",
     "label": "Naming rules", "type": "collection", "add_label": "Add rule",
     "help": "Checks on new or changed values. The pattern is a regular expression the whole value must match; "
             "{env} stands for the row's environment key. Securable types limits the rule (comma-separated, "
             "blank = all). Exceptions are values that always pass (comma-separated). Deny blocks requests and "
             "edits; warn only flags them. Imports are always flagged, never blocked.",
     "columns": [
         {"key": "field", "label": "Field", "type": "select", "required": True,
          "options": ["principal_name", "catalog", "schema_name", "object_name", "workspace_name", "owner"]},
         {"key": "pattern", "label": "Pattern", "type": "string", "required": True,
          "placeholder": "^grp_.*_{env}$"},
         {"key": "securable_types", "label": "Securable types", "type": "string", "placeholder": "schema,view"},
         {"key": "exceptions", "label": "Exceptions", "type": "string"},
         {"key": "severity", "label": "Severity", "type": "select", "required": True,
          "options": ["warn", "deny"]},
         {"key": "message", "label": "Message", "type": "string"},
     ]},
    {"group": "Access Rules", "section": "Import", "key": "RBAC_HEADER_ALIASES",
     "label": "Header aliases", "type": "collection", "add_label": "Add alias",
     "help": "Other header spellings the workbook import should recognise, if a column is ever renamed. The "
             "export always writes the header text captured at import.",
     "columns": [
         {"key": "field", "label": "Field", "type": "select", "required": True,
          "options": ["environment_value", "securable_type", "catalog", "schema_name", "object_name",
                      "workspace_name", "owner", "principal_type", "principal_name", "privilege"]},
         {"key": "header", "label": "Header text", "type": "string", "required": True},
     ]},
    {"group": "Access Rules", "section": "Import", "key": "RBAC_IMPORT_REMOVE_DUPLICATES",
     "label": "Remove duplicate rows on import", "type": "bool",
     "help": "On (default) = a row identical to an earlier row on the same sheet isn't imported; the preview "
             "lists each one removed. Off = identical rows are kept, so the export matches the workbook byte for "
             "byte (Compare with a manual export otherwise shows each removed row as only in the manual file). "
             "Applies to the next preview."},
    {"group": "Access Rules", "section": "Import", "key": "RBAC_ALLOW_RESET",
     "label": "Allow reset and re-import", "type": "bool",
     "help": "On = a Governance Admin can replace every rule with a fresh workbook import. That discards every "
             "change made in the app since the seed import (it can be reverted from History). Keep off in "
             "production."},

    # --- Approvals --------------------------------------------------------
    {"group": "Approvals", "key": "APPROVALS_DENY_SELF_APPROVAL",
     "label": "Block approving your own request", "type": "bool",
     "help": "On (default) = nobody can approve a request they submitted, in any workflow, including Super "
             "Admins using break-glass; another approver must. Rejecting your own request (withdrawing it) is still allowed."},
    {"group": "Approvals", "key": "APPROVALS_SUPER_ADMIN_BREAK_GLASS",
     "label": "Super Admins can act on any approval (break-glass)", "type": "bool",
     "help": "Off (default) = each approval goes only to its designated approvers: the person, group or role "
             "its step names. Admins still see approvals their role can view, read-only. On = a Super Admin "
             "can also approve or reject any pending approval, for emergencies such as an approver who has "
             "left. Each use is marked break-glass on the request and in its history. \"Block approving "
             "your own request\" still applies."},

    # ===================================================================
    # Platform
    # ===================================================================
    # --- Service Principals ----------------------------------------------
    # One place for every identity the app can act as besides its own: the
    # install-wide secret scope, the named SPs (key NAMES only; values stay in
    # the scope), and the workspaces the app works in, each assigned one of
    # those SPs. Secret VALUES, scope grants and workspace permissions stay in
    # Databricks — those cannot be self-served.
    {"group": "Service Principals", "key": "TARGET_WORKSPACE_SP_SECRET_SCOPE",
     "label": "Secret scope",
     "type": "string",
     "help": "The single Databricks secret scope for this installation. It holds the client ID and client secret "
             "of every service principal below. The app's own service principal needs READ on this scope. A value "
             "here overrides databricks.yml at runtime (no redeploy)."},
    {"group": "Service Principals", "key": "SERVICE_PRINCIPALS",
     "label": "Service principals",
     "type": "collection", "unique": "name", "add_label": "Add service principal",
     "help": "Each service principal the app can act as, besides its own. Give it a name, and the names of the "
             "keys holding its client ID and client secret in the secret scope above (never the values). "
             "Workspaces below and other settings then pick it by name, such as Access Rules → Export service "
             "principal. Adding one here grants nothing: give the service principal its permissions in "
             "Databricks. Save before picking a new one on another page.",
     "columns": [
         {"key": "name", "label": "Name", "type": "string", "required": True, "placeholder": "rbac-export-writer"},
         {"key": "client_id_key", "label": "Client ID secret key", "type": "string", "required": True,
          "placeholder": "rbac_writer_client_id", "help": "Secret key NAME — not the value"},
         {"key": "client_secret_key", "label": "Client secret key", "type": "string", "required": True,
          "placeholder": "rbac_writer_client_secret", "help": "Secret key NAME — not the value"},
         {"key": "purpose", "label": "What it's for", "type": "string",
          "placeholder": "Writes Access Rules exports to the RBAC volume"},
     ]},
    # Rendered by the client's workspace editor ("editor"), which lists the
    # cached account workspace list (services/workspace_cache.py) to pick from.
    {"group": "Service Principals", "section": "Workspaces", "key": WORKSPACE_ASSIGNMENTS_KEY,
     "label": "Workspaces",
     "type": "collection", "editor": "workspaces", "unique": "name", "add_label": "Add a workspace that isn't listed",
     "help": "The workspaces the app works in, and the service principal it signs in as in each: OmniGuard scans "
             "(pick which under OmniGuard → Monitored workspaces), preview features, workspace checks and "
             "dashboard names. The list comes from the account's workspace list, which the data catalog sync "
             "saves. Add a workspace that isn't in it, such as one in another account, by its address. A "
             "workspace with no service principal picked isn't used; \"The app's own\" signs in as the app, which "
             "only works in the app's own account. Assigning one grants nothing: the service principal must "
             "already have access to the workspace in Databricks. Workspace type Enterprise turns on the "
             "stricter OmniGuard rules (no apps, Genie spaces or Lakebase in enterprise prod); Auto treats a "
             "workspace as enterprise only if its name contains 'enterprise'.",
     "columns": [
         {"key": "name", "label": "Name", "type": "string", "required": True, "placeholder": "prod-domain-a"},
         {"key": "host", "label": "Host URL", "type": "string", "required": True,
          "placeholder": "https://adb-123....azuredatabricks.net"},
         {"key": "environment", "label": "Environment", "type": "string", "required": True, "placeholder": "prod"},
         {"key": "type", "label": "Workspace type", "type": "select",
          "options": ["", "enterprise", "domain"], "placeholder": "Auto (from name)",
          "help": "Enterprise = stricter rules"},
         {"key": "service_principal", "label": "Service principal", "type": "select",
          "options_from": "SERVICE_PRINCIPALS", "placeholder": "The app's own"},
         {"key": "workspace_id", "label": "Workspace ID", "type": "string"},
     ]},

    # --- Infrastructure (editable part; the read-only deploy-time panel is
    # READONLY_FIELDS, rendered below these on the same page) -------------
    {"group": "Infrastructure", "section": "Logging", "key": "yaml:logging.client_events",
     "label": "Log page views and browser errors", "type": "bool",
     "help": "Each page a person opens, and any error their browser hits, is written to the app's own "
             "log with their email and app roles, so you can follow a session or a bug report. Nothing "
             "is sent outside the app, and no page content, chat text or query result is included."},
    {"group": "Infrastructure", "section": "Terramate provisioning", "key": "TERRAMATE_API_URL",
     "label": "Terramate API URL", "type": "string",
     "help": "Base URL of the Terramate Provisioning API (Databricks App or local dev URL) that opens "
             "GitOps pull requests for infrastructure changes."},
    {"group": "Infrastructure", "section": "Terramate provisioning", "key": "TERRAMATE_HTTP_TIMEOUT_SECONDS",
     "label": "HTTP timeout (sec)", "type": "int", "min": 1,
     "help": "Timeout in seconds for Terramate API HTTP requests."},
]


# Whole groups that only matter while a capability is on. Merged into every
# field's ``requires`` in the group (on top of any per-field ``requires``).
GROUP_REQUIRES: Dict[str, List[str]] = {
    "Calendar": ["features.calendar"],
    "Metadata Manager": ["features.governance"],
    "Workflow Studio": ["features.workflow_authoring"],
    "Preview Features": ["features.preview_features"],
    "Access Rules": ["features.rbac"],
    "Context Catalog": ["features.context_catalog"],
    # Mappings are only shown in Discover and the agent's data-asset search.
    "Legacy Dashboards": ["features.data_discovery"],
}


# Read-only, deploy-time settings shown for visibility. These are managed via
# databricks.yml (and take effect only on redeploy/restart) or are secret-scope
# names — never editable here. Secret *values* are never included. Rendered
# below the editable fields on the Infrastructure page.
READONLY_FIELDS: List[Dict[str, Any]] = [
    {"group": "Environment", "key": "ENVIRONMENT", "label": "Environment"},
    {"group": "Environment", "key": "DB_SCHEMA", "label": "Postgres schema"},
    {"group": "Environment", "key": "LAKEBASE_CDF_TABLES", "label": "Lakebase CDF tables",
     "help": "Tables given REPLICA IDENTITY FULL at startup so a Lakebase Change Data Feed "
             "on the Postgres schema captures them. \"none\" = off; \"default\" = requests, "
             "events, approvals, enforcement audit, the access-rule ledger and the Metadata "
             "Manager's desired tags, descriptions and change log."},
    {"group": "Databricks", "key": "DATABRICKS_WORKSPACE_URL", "label": "Workspace URL"},
    {"group": "Databricks", "key": "DATABRICKS_HOST", "label": "Databricks host"},
    {"group": "Databricks", "key": "DATABRICKS_WAREHOUSE_ID", "label": "SQL warehouse id"},
    {"group": "Databricks", "key": "DATABRICKS_JOB_CLUSTER_ID", "label": "Job cluster id"},
    {"group": "Databricks", "key": "DATABRICKS_HTTP_TIMEOUT_SECONDS", "label": "SDK HTTP timeout (sec)",
     "type": "int", "min": 0,
     "help": "Per-request timeout applied to every Databricks SDK call. The SDK "
             "has no default, so a stalled connection otherwise hangs forever and "
             "can exhaust the worker pool, freezing the whole app. 0 = SDK default "
             "(unbounded); 60 is a safe value."},
    {"group": "Databricks", "key": "DATABRICKS_RETRY_TIMEOUT_SECONDS", "label": "SDK retry timeout (sec)",
     "type": "int", "min": 0,
     "help": "Max total seconds the SDK will keep retrying a transient failure "
             "before giving up. 0 = SDK default."},
    {"group": "Identity & Email", "key": "IDENTITY_PROVIDER", "label": "Identity provider"},
    {"group": "Identity & Email", "key": "NOTIFICATION_EMAIL_SES_SECRET_SCOPE", "label": "SES IAM secret scope"},
    {"group": "Identity & Email", "key": "APP_BASE_URL", "label": "App URL (for links in emails)",
     "help": "This app's own address, used for the links in emails and Teams messages. Supplied by "
             "Databricks Apps (DATABRICKS_APP_URL); APP_BASE_URL in the environment overrides it, e.g. "
             "for a custom domain. Blank (local dev) leaves the links out."},
    {"group": "Context Catalog", "key": "CONTEXT_CATALOG_TEAMS_WEBHOOK_SECRET_SCOPE",
     "label": "Teams webhook secret scope",
     "help": "Secret scope holding the Teams Workflows webhook URL for stale-document reminders. "
             "CONTEXT_CATALOG_TEAMS_WEBHOOK_URL in the environment takes precedence (local dev)."},
    {"group": "Context Catalog", "key": "CONTEXT_CATALOG_TEAMS_WEBHOOK_SECRET_KEY",
     "label": "Teams webhook secret key", "help": "Key NAME within the scope above — not the URL."},
    {"group": "Context Catalog", "key": "CONTEXT_CATALOG_GIT_TOKEN_SECRET_KEY",
     "label": "Git sync token secret key",
     "help": "Key NAME, in the GitHub PAT's secret scope (GIT_TOKEN_SECRET_SCOPE), of the token Git sync uses. "
             "Blank = the shared GitHub PAT. CONTEXT_CATALOG_GIT_TOKEN in the environment takes precedence "
             "(local dev)."},
    {"group": "GitOps", "key": "GITOPS_MODE", "label": "GitOps mode"},
    {"group": "GitOps", "key": "INFRA_REPO_URL", "label": "Infra repo URL"},
    {"group": "GitOps", "key": "INFRA_REPO_BRANCH", "label": "Infra repo branch"},
    {"group": "GitOps", "key": "GITHUB_ORG", "label": "GitHub org"},
]

_EDITABLE_BY_KEY = {f["key"]: f for f in EDITABLE_FIELDS}


# Settings that used to be editable and were retired. A leftover DB override
# for one of these is skipped quietly at startup (and dropped from a save),
# rather than failing, so removing a setting never breaks boot or the page.
RETIRED_KEYS = frozenset({
    "yaml:self_service_center",
    "features.self_service",
    "features.finops",
    "features.workflows",
    "ui.tabs.training_upload",
    "yaml:web_search.algolia.app_id",
    "yaml:web_search.algolia.api_key",
    "yaml:web_search.algolia.index_name",
    "yaml:links.genie_full_experience_url",
    "yaml:tools.ask_your_data.default_genie_space_id",
    # Ask Your Data (Genie in the chat); data analysis now happens in Genie One.
    "yaml:tools.ask_your_data.poll_timeout_seconds",
    "features.ask_your_data",
    "features.genie_summarize_answer",
    "ui.tabs.ask_your_data",
    # Replaced by the RBAC_ALLOWED_PRIVILEGES allow list.
    "RBAC_HARD_DENIED_PRIVILEGES",
    # Workspace links come from the synced account workspace list.
    "RBAC_WORKSPACE_ADDRESSES",
    # GitOps tag changes, replaced by the Metadata Manager's desired-state tables (ADR-0006).
    "GOVERNANCE_TAGS_LOCAL_MODE",
    "GOVERNANCE_TAGS_REPO",
    "GOVERNANCE_TAGS_BASE_BRANCH",
    "GOVERNANCE_TAGS_PATH",
    "GOVERNANCE_TAGS_LEDGER_TABLE",
    # Catalog claim markers; Catalogs to reconcile bounds each deployment instead.
    "METADATA_CLAIM_ENABLED",
    "METADATA_CLAIM_TAG_KEY",
    "METADATA_INSTANCE_ID",
    # Supplied by Databricks Apps (DATABRICKS_APP_URL); a typed value could only break email links.
    "APP_BASE_URL",
    # The agent calls its model only through the AI Gateway (AI_GATEWAY_ENDPOINT).
    "MODEL_SERVING_AGENT_LLM_ENDPOINT",
    # Target Workspaces (workspaces with inline SP key names); now workspaces are
    # assigned a named SP under Service Principals, and OmniGuard picks which to
    # scan. migrate_target_workspaces moves a saved list over once at startup.
    LEGACY_TARGET_WORKSPACES_KEY,
})


# ---------------------------------------------------------------------------
# Page layout
# ---------------------------------------------------------------------------
# The Settings sub-nav mirrors the app sidebar: each section holds pages
# (groups). CLIENT_GROUPS are rendered by the client rather than from fields
# (the capability switches below, the role mappings, the role permissions grid,
# the legacy dashboard mappings and the training-completion upload);
# "Infrastructure" also shows READONLY_FIELDS under its editable fields.
FEATURES_GROUP = "Features & Navigation"
ROLE_MAPPINGS_GROUP = "Role Mappings"
ROLE_PERMISSIONS_GROUP = "Role Permissions"
LEGACY_DASHBOARDS_GROUP = "Legacy Dashboards"
TRAINING_GROUP = "Training"
CLIENT_GROUPS = frozenset({
    FEATURES_GROUP, ROLE_MAPPINGS_GROUP, ROLE_PERMISSIONS_GROUP, LEGACY_DASHBOARDS_GROUP, TRAINING_GROUP,
})

#
# A section with ``nav_section`` is that sidebar section: it takes the sidebar
# section's name and order, so renaming or reordering the sidebar (the Sidebar
# page) does the same here. ``follows`` keeps a section with no sidebar
# counterpart right after one that has; any other such section stays at the
# start or the end. ``resolved_sections`` applies all of this.
SECTIONS: List[Dict[str, Any]] = [
    {"title": "General", "groups": [
        "Appearance", FEATURES_GROUP, SIDEBAR_GROUP, ROLE_MAPPINGS_GROUP, ROLE_PERMISSIONS_GROUP, "Notifications",
    ]},
    {"title": "Discover & Request", "nav_section": "discover",
     "groups": ["Agent", DISCOVER_GROUP, LEGACY_DASHBOARDS_GROUP]},
    {"title": "Requests & Approvals", "follows": "discover",
     "groups": ["Approvals", "Group Management (LMWS)", "App Code Review"]},
    {"title": "Learn & Share", "nav_section": "learn", "groups": ["Links & Embedded Apps", "Calendar", TRAINING_GROUP]},
    {"title": "Watch Tower", "nav_section": "watch_tower",
     "groups": ["OmniGuard", "Data Certification", "Metadata Manager", "Access Rules"]},
    {"title": "Control Tower", "nav_section": "control_tower",
     "groups": ["Workflow Studio", "Context Catalog", "Preview Features"]},
    {"title": "Platform", "groups": ["Service Principals", "Infrastructure"]},
]

# Settings pages that configure one sidebar page. Each follows that page: it is
# listed under the page's sidebar section, and once an admin renames the page the
# Settings page shows the new name too (the group's id stays the same).
GROUP_NAV_PAGES: Dict[str, str] = {
    "Agent": "home",
    DISCOVER_GROUP: "data_discovery",
    "Calendar": "event_calendar",
    TRAINING_GROUP: "training",
    "OmniGuard": "sentinel",
    "Data Certification": "certification",
    "Metadata Manager": "tag_management",
    "Access Rules": "access_rules",
    "Workflow Studio": "workflows",
    "Context Catalog": "context_catalog",
    "Preview Features": "preview_features",
}


# Short "what is this group" blurbs shown under the page heading in the UI.
# Every key must be a group in SECTIONS (enforced by a unit test).
GROUP_DESCRIPTIONS: Dict[str, str] = {
    "Appearance": "How the app presents itself — name, logo, accent colors, and the optional site-wide banner.",
    FEATURES_GROUP: (
        "Turn capabilities on or off and choose what appears in the sidebar, organized the same way as the "
        "sidebar. Turning a capability off disables its pages, API, background jobs, and agent tools, and "
        "hides it from the sidebar. Changes apply on the next page load."
    ),
    ROLE_MAPPINGS_GROUP: "Which Databricks groups, roles and users hold each app role.",
    ROLE_PERMISSIONS_GROUP: "What each role can see and do. Read-only; change who holds a role under Role Mappings.",
    SIDEBAR_GROUP: (
        "How the left navigation is laid out: its sections, the pages in each and their order, and what "
        "each is called. Renaming a section or page here renames it on these Settings pages too. To show "
        "or hide a page, use Features & Navigation."
    ),
    "Notifications": "How email is delivered and what a requester is told when a request is denied.",
    "Agent": "The AI agent's model, limits and guardrails, what it knows about the user up front, where it may look things up on the web, and how it checks for duplicate requests.",
    DISCOVER_GROUP: (
        "Which Unity Catalog catalogs are governed, how often Discover is refreshed from them, and what "
        "people can preview, pin and see there."
    ),
    LEGACY_DASHBOARDS_GROUP: (
        "Map dashboards people used before (e.g. in Tableau) to the metric views that replace them. People see "
        "these in Discover under Legacy Dashboards, on each metric view, and when they search by the old "
        "dashboard name. A temporary aid for the migration."
    ),
    "Group Management (LMWS)": (
        "How the app runs LMWS/FWS-API group & user management — natively in-app, or as a Databricks job "
        "against a vendored notebook on serverless or classic compute. Applies to the next run."
    ),
    "App Code Review": "How the automated Databricks App code-review step judges a repository, and its size and time limits.",
    "Approvals": "Rules that apply to every approval, in every workflow.",
    "Access Rules": (
        "The group-to-securable access rules that replace the RBAC workbook: which environments and sheets "
        "exist, where and when each sheet's CSV is written for the Terraform pipeline, which Databricks group "
        "approves and edits each type of rule, and the policy every request and direct edit is checked against."
    ),
    "Links & Embedded Apps": "The Community Links resource page, the other apps in the sidebar (embedded here or opened as links), and who users contact for day-to-day support. Edits apply immediately.",
    "Calendar": "Where the event calendar's events come from, and how often they are synced.",
    TRAINING_GROUP: (
        "Where course details come from and how people's completions get in. Courses linked to the Databricks "
        "Academy catalog keep their codes, links and durations current on every sync. Completions exported from "
        "your learning system as a CSV update progress on the Training page and satisfy any workflow step that "
        "requires a course."
    ),
    "OmniGuard": (
        "The policy scanner for your workspaces: which workspaces it monitors, who is alerted, when scans run, "
        "how hard they work, and what may be remediated automatically. Each workspace's service principal is "
        "assigned under Service Principals."
    ),
    "Data Certification": "Where data-quality history comes from, how often data contracts are redrafted, and which workspace runs certification.",
    "Metadata Manager": (
        "Tag changes are committed as SQL to a governance repo and applied by that repo's workflow on merge "
        "(or applied directly in local mode). Point the app at the repo, this environment's branch, and the "
        "ledger table it reads to confirm each apply. Column, catalog and schema tags, and catalog and schema "
        "descriptions, can only be changed in local mode."
    ),
    "Workflow Studio": "Whether workflows can be edited in place, the authoring assistant's budget, and how workflow test cases run.",
    "Context Catalog": (
        "When a published document counts as stale, and the Microsoft Teams reminders that ask each "
        "document's owner to update it or mark it reviewed. Git sync keeps each environment's catalog in "
        "a branch of a GitHub repository, so changes can be reviewed and promoted with pull requests."
    ),
    "Preview Features": (
        "How often Databricks Beta and Public Preview features are re-read from your target workspaces, "
        "where announcements and docs links come from, and who is emailed for workspace-level vs "
        "account-level preview requests. The two approval gates themselves live on the Preview Feature "
        "Request workflow in Workflow Studio."
    ),
    "Service Principals": (
        "The service principals the app can act as besides its own, the workspaces it works in and which "
        "service principal it uses in each, and which identity each part of the app uses. Only key names are "
        "stored here: credentials are read from the secret scope, and permissions are granted in Databricks. "
        "Changes apply immediately."
    ),
    "Infrastructure": (
        "Runtime timeouts, what the browser writes to the app log, and the Terramate provisioning "
        "connection, followed by the deploy-time settings managed in databricks.yml."
    ),
}


# ---------------------------------------------------------------------------
# Capabilities (the Features & Navigation page)
# ---------------------------------------------------------------------------
# Each capability is one row on the page, placed under the sidebar section it
# belongs to. ``feature`` is the ``features.<name>`` flag that turns it on/off;
# ``tabs`` are the ``ui.tabs.<name>`` keys for the sidebar items it owns. The
# row's main switch is the feature (or its only tab when it has no feature);
# tabs become nested "show in sidebar" switches. A tab whose capability's
# feature is off is hidden from the sidebar (see ``effective_ui_tabs``).
#
# Any flag or tab not listed here still appears, under "Other".
OTHER_SECTION = "Other"

CAPABILITIES: List[Dict[str, Any]] = [
    # --- Discover & Request --------------------------------------------
    # ``nav_page``: the row follows that sidebar page's section and, once renamed, its
    # name. ``nav_label``: the name only (the row keeps its section here).
    {"id": "agent", "section": "Discover & Request", "group": "Pages", "label": "Agent",
     "nav_page": "home", "tabs": ["home"],
     "description": "The chat agent's sidebar link. The landing page always opens the chat, even when this is hidden."},
    {"id": "data_discovery", "section": "Discover & Request", "group": "Pages",
     "label": "Discover", "nav_page": "data_discovery", "feature": "data_discovery", "tabs": ["data_discovery"],
     "description": "Browse and search the Unity Catalog assets synced into Discover, the agent's data-asset "
                    "search, and the background data-asset sync."},
    {"id": "workspaces", "section": "Discover & Request", "group": "Pages", "label": "Workspaces",
     "nav_label": "workspaces", "tabs": ["workspaces"],
     "description": "Explains the lakehouse and lists the workspaces each person can use, with links to open "
                    "each one and its Genie One."},
    {"id": "reports", "section": "Discover & Request", "group": "Pages", "label": "Reports",
     "nav_page": "reports", "tabs": ["reports"], "description": "The Reports page."},
    {"id": "home_data_catalog", "section": "Discover & Request", "group": "Home page",
     "label": "Data sections on the home page", "feature": "home_data_catalog"},
    {"id": "enhanced_landing_page", "section": "Discover & Request", "group": "Home page",
     "label": "Welcome header", "feature": "enhanced_landing_page"},
    {"id": "command_center_widgets", "section": "Discover & Request", "group": "Pages",
     "label": "Create widget in Command Center", "feature": "command_center_widgets"},
    {"id": "run_sql", "section": "Discover & Request", "group": "Agent capabilities",
     "label": "Run SQL", "feature": "run_sql"},
    {"id": "user_context", "section": "Discover & Request", "group": "Agent capabilities",
     "label": "User context", "feature": "user_context"},
    {"id": "web_search", "section": "Discover & Request", "group": "Agent capabilities",
     "label": "Web lookup", "feature": "web_search"},
    {"id": "skills", "section": "Discover & Request", "group": "Agent capabilities",
     "label": "Skills", "feature": "skills"},
    {"id": "onboarding_suggestions", "section": "Discover & Request", "group": "Agent capabilities",
     "label": "Starter prompts", "feature": "onboarding_suggestions"},
    {"id": "next_step_suggestions", "section": "Discover & Request", "group": "Agent capabilities",
     "label": "Suggest next steps", "feature": "next_step_suggestions"},

    # --- Requests & Approvals ------------------------------------------
    {"id": "my_requests", "section": "Requests & Approvals", "label": "My Requests",
     "tabs": ["my_requests"], "description": "The requester's list of their own requests."},
    {"id": "pending_approvals", "section": "Requests & Approvals", "label": "Pending Approvals",
     "tabs": ["pending_approvals"],
     "description": "The approver's queue. The notifications bell still links to it when hidden."},

    # --- Learn & Share --------------------------------------------------
    {"id": "training", "section": "Learn & Share", "label": "Training", "nav_page": "training", "tabs": ["training"],
     "description": "The learner Training page."},
    {"id": "calendar", "section": "Learn & Share", "label": "Event Calendar", "nav_page": "event_calendar",
     "feature": "calendar", "tabs": ["event_calendar"]},
    {"id": "templates_assets", "section": "Learn & Share", "label": "Templates & Assets",
     "nav_page": "templates_assets", "tabs": ["templates_assets"], "description": "The Templates & Assets page."},
    {"id": "community_links", "section": "Learn & Share", "label": "Community Links",
     "nav_page": "community_links", "tabs": ["community_links"],
     "description": "The Community Links page. Its content is edited under Links & Embedded Apps."},
    {"id": "guide", "section": "Learn & Share", "label": "Guide", "tabs": ["guide"],
     "description": "The in-app user guide, opened from the account menu. Hiding it removes the Guide link "
                    "in the account menu and the help links on other pages; the page stays reachable at /guide."},

    # --- Watch Tower ----------------------------------------------------
    {"id": "governance", "section": "Watch Tower", "label": "Data governance", "feature": "governance",
     "tabs": [
         # "{page}" is the page's sidebar label.
         {"key": "certification", "label": "Show {page}"},
         {"key": "odps", "label": "Show {page}"},
         {"key": "allowlist", "label": "Show {page}"},
     ]},
    {"id": "sentinel", "section": "Watch Tower", "label": "OmniGuard", "nav_page": "sentinel", "feature": "sentinel",
     "tabs": ["sentinel"]},
    {"id": "rbac", "section": "Watch Tower", "label": "Access Rules", "nav_page": "access_rules", "feature": "rbac",
     "tabs": ["access_rules"]},
    {"id": "metadata_v2", "section": "Watch Tower", "label": "Metadata Manager", "nav_page": "tag_management",
     "feature": "metadata_v2", "tabs": [{"key": "tag_management", "label": "Show {page}"}],
     "description": "Desired tags and descriptions kept in the app's database, applied to Unity Catalog by the "
                    "reconciler, with owner-based editing, the metadata API and its agent and MCP tools."},
    {"id": "metadata_self_test", "section": "Watch Tower", "label": "Metadata Manager self-test",
     "feature": "metadata_self_test",
     "description": "A Run self-test button under Metadata Manager → Sync & admin, for Super Admins only. It "
                    "checks this deployment's scope, grants and what enforcement would change, then creates, "
                    "tags, checks and drops a scratch table in one enforced schema."},

    # --- Control Tower --------------------------------------------------
    {"id": "admin", "section": "Control Tower", "label": "Admin", "nav_page": "admin", "tabs": ["admin"],
     "warning": "Hiding Admin removes the sidebar link to these settings. They stay reachable at /admin/settings."},
    {"id": "analytics", "section": "Control Tower", "label": "Analytics", "nav_page": "analytics",
     "tabs": ["analytics"],
     "description": "Charts of requests over time, by status and by type, how long they take, and the requests "
                    "that need attention. Only Super and Application Admins see it."},
    {"id": "context_catalog", "section": "Control Tower", "label": "Context Catalog", "nav_page": "context_catalog",
     "feature": "context_catalog", "tabs": ["context_catalog"]},
    {"id": "workflow_studio", "section": "Control Tower", "label": "Workflow Studio", "nav_page": "workflows",
     "feature": "workflow_authoring", "tabs": ["workflows"]},
    {"id": "tool_registry", "section": "Control Tower", "label": "Tool Registry", "nav_page": "tool_registry",
     "feature": "tool_registry", "tabs": ["tool_registry"]},
    {"id": "training_studio", "section": "Control Tower", "label": "Training Studio", "nav_page": "training_admin",
     "feature": "training_admin", "tabs": ["training_admin"]},
    {"id": "preview_features", "section": "Control Tower", "label": "Preview Features",
     "nav_page": "preview_features", "feature": "preview_features", "tabs": ["preview_features"]},
    {"id": "feedback", "section": "Control Tower", "label": "Feedback", "feature": "feedback",
     "tabs": [{"key": "feedback", "label": "Show 'Send feedback' in the account menu",
               "help": "Also shows the Feedback tab in Admin."}]},

    # --- Platform -------------------------------------------------------
    {"id": "core", "section": "Platform", "label": "Core platform tools", "feature": "core",
     "warning": "Keep this on. Off removes the agent's built-in platform tools (workspace and URL checks, "
                "LMWS probes, feedback capture) after the next restart."},
]

CAPABILITY_SECTIONS: List[str] = [
    "Discover & Request", "Requests & Approvals", "Learn & Share", "Watch Tower",
    "Control Tower", "Platform", OTHER_SECTION,
]


# Per-feature descriptions surfaced as helper text next to each feature toggle.
# Keyed by the feature flag name. A flag with no entry simply renders without a
# description (safe for flags added later).
FEATURE_DESCRIPTIONS: Dict[str, str] = {
    "core": "Base platform capabilities. Keep this on — turning it off disables the core app experience.",
    "governance": "The data governance pages: data certification (ODCS), data products (ODPS) and the allowlist.",
    "metadata_v2": (
        "Metadata Manager: desired tags and descriptions kept in the app's database and applied to Unity Catalog "
        "by the reconciler, with owner-based editing, approvals for sensitive changes, the metadata API and its "
        "agent and MCP tools. Off = no reconciler runs and the API refuses requests."
    ),
    "metadata_self_test": (
        "Metadata Manager self-test: Super Admins can prove, in this deployment, that syncing writes only to the "
        "enforced schemas. It creates and drops one scratch table as the admin who runs it and never changes a "
        "setting. Off = the button and its API are gone."
    ),
    "data_discovery": "Discover: browse and search the synced Unity Catalog assets. Also enables the background data-asset sync.",
    "calendar": "The event calendar page and its background calendar sync.",
    "sentinel": (
        "OmniGuard: policy scans of your target workspaces, safe auto-remediation, and the governance digest. "
        "Off = no scheduled scans and the page is hidden. For manual scans only, leave this on and blank the "
        "scan schedule under OmniGuard settings."
    ),
    "run_sql": "Lets the agent run read-only SQL it composes itself, on-behalf-of the user, to check access "
               "and look around the data while finding it. Data analysis is sent to Genie One.",
    "context_catalog": "Context Catalog: a curated knowledge base the agent retrieves from.",
    "workflow_authoring": "No-code, database-backed workflow authoring in the admin Workflow Studio.",
    "onboarding_suggestions": "Personalized, clickable starter prompts on the home page at login.",
    "next_step_suggestions": "After each agent reply, show 2\u20134 clickable next steps tailored to the conversation (for example, the options of a question the agent just asked). Clicking one sends it as the user's next message. Off = no chips and no extra instruction in the agent prompt.",
    "home_data_catalog": "The Pinned Items, Data Products, and Datasets sections below the chat on the home / new chat page. Off = a chat-only landing. The Discover page is unaffected.",
    "user_context": "Tells the agent up front who the user is \u2014 their roles, open requests, pending approvals, and group memberships \u2014 so it asks fewer questions. Cached per user and refreshed in the background.",
    "web_search": "Lets the agent search and cite Databricks documentation (and any approved domains).",
    "feedback": "In-app feedback / feature-request / bug-report capture, triaged in the admin panel.",
    "tool_registry": "Data-driven agent-tool governance: enable tools per surface, set allowed roles, and pick SP/OBO identity.",
    "training_admin": "Admin authoring of Training tracks and courses (the learner Training page is always available).",
    "skills": "Agent Skills the agent can load at runtime from the user's Workspace folder and readable UC Volumes.",
    "preview_features": (
        "Tracks Databricks Beta and Public Preview features across your target workspaces, and lets admins "
        "request turning them on or off through an approval workflow. Off = no sync and the page is hidden."
    ),
    "rbac": (
        "Access Rules: the group-to-securable rules (UC, metastore and workspace) that replace the RBAC "
        "workbook, the access-change request workflow, direct edits by each type's approver group, and the "
        "scheduled CSV export the Terraform pipeline reads. Off = no export, no requests, and the page is hidden."
    ),
    "command_center_widgets": (
        "Adds a Create widget in Command Center button to tables, views and metric views in Discover. It opens "
        "the Command Center's widget builder in a new tab with the asset's name filled in, and nothing is sent "
        "until the person reviews the request there. Needs the Command Center link under Links & Embedded Apps."
    ),
    "enhanced_landing_page": "Shows a welcome header (brand title and greeting) above the chat on the landing page. Off = a clean, minimal landing page.",
}

# Descriptions for tabs that land in "Other" (not owned by any capability).
TAB_DESCRIPTIONS: Dict[str, str] = {}


_ACRONYMS = {"sql", "api", "ai", "odcs", "odps", "llm", "mcp", "obo", "ui", "sp"}

# Flag/tab keys whose display name differs from the key itself.
_DISPLAY_NAMES = {"sentinel": "OmniGuard"}


def _prettify(name: str) -> str:
    """Turn a snake_case flag/tab key into a human label (with acronym casing)."""
    if name in _DISPLAY_NAMES:
        return _DISPLAY_NAMES[name]
    words = name.replace("-", " ").replace("_", " ").split()
    return " ".join(w.upper() if w.lower() in _ACRONYMS else w.capitalize() for w in words)


# ---------------------------------------------------------------------------
# Nested-dict helpers (operate in place on the live config dicts)
# ---------------------------------------------------------------------------

def _dig_get(root: Dict[str, Any], path: str) -> Any:
    node: Any = root
    for part in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _dig_set(root: Dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    node = root
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def _feature_flags_config() -> Optional[Dict[str, Any]]:
    """The ``_yaml_config`` dict feature_flags reads (or None).

    feature_flags now imports the same live ``_yaml_config`` object from
    config, so this is the same dict we mutate directly — the mirror writes
    below are harmless no-ops kept defensively in case that ever diverges.
    """
    try:
        import app.core.feature_flags as ff
        return ff._yaml_config
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Coercion + validation
# ---------------------------------------------------------------------------

def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _coerce_collection(
    field: Dict[str, Any], value: Any, batch: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Validate + normalize a list-of-rows field against its ``columns`` schema.

    Required columns must be non-empty; empty optional columns are dropped so the
    stored config stays tidy. Unknown columns are ignored. An optional
    ``unique`` column key enforces no duplicate values across rows. A select
    column with ``options_from`` takes its choices from that collection's names
    (read from ``batch`` on a save); loading a saved value (``batch`` None) keeps
    it as is, like a select field.
    """
    label = field.get("label", field["key"])
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list of rows")

    columns = field.get("columns") or []
    unique_key = field.get("unique")
    seen: set = set()
    cleaned: List[Dict[str, Any]] = []

    for idx, row in enumerate(value, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"{label}: row {idx} must be an object")
        out: Dict[str, Any] = {}
        for col in columns:
            ck = col["key"]
            ctype = col.get("type", "string")
            raw = row.get(ck)
            if ctype == "bool":
                cval: Any = _coerce_bool(raw)
            elif ctype == "int":
                if raw in (None, ""):
                    cval = None
                else:
                    try:
                        cval = int(raw)
                    except (TypeError, ValueError):
                        raise ValueError(f"{label}: '{col['label']}' must be an integer (row {idx})")
            elif ctype == "select":
                cval = "" if raw is None else str(raw).strip()
                if col.get("options_from") and batch is None:
                    pass  # A saved name whose row has gone is kept; the feature reports it.
                elif cval not in _select_options(col, batch):
                    raise ValueError(
                        f"{label}: '{col['label']}' must be one of "
                        f"{[o for o in _select_options(col, batch) if o]} (row {idx})"
                    )
            else:
                cval = "" if raw is None else str(raw).strip()

            is_empty = cval is None or (isinstance(cval, str) and cval == "")
            if col.get("required") and is_empty:
                named = _s(row.get(unique_key)) if unique_key and ck != unique_key else ""
                raise ValueError(f"{label}: '{col['label']}' is required (row {idx}{': ' + named if named else ''})")
            # Keep required cells (even if bool/0) and non-empty optional cells.
            if col.get("required") or not is_empty:
                out[ck] = cval

        if unique_key:
            uval = out.get(unique_key)
            if uval in seen:
                raise ValueError(f"{label}: duplicate '{unique_key}' value '{uval}'")
            seen.add(uval)
        cleaned.append(out)

    if field.get("key") == WORKSPACE_ASSIGNMENTS_KEY:
        _normalize_workspace_rows(label, cleaned, check_duplicates=batch is not None)
    return cleaned


def _normalize_workspace_rows(label: str, rows: List[Dict[str, Any]], check_duplicates: bool) -> None:
    """Give each workspace's host a scheme and no trailing slash; on a save, refuse a host listed twice.

    A duplicate saved before this check (the old Target Workspaces allowed one) is
    kept at startup, so loading never drops a workspace.
    """
    from app.services.workspace_cache import normalize_host

    seen: Dict[str, str] = {}
    for row in rows:
        host = str(row.get("host") or "").strip().rstrip("/")
        if host and "://" not in host:
            host = f"https://{host}"
        row["host"] = host
        key = normalize_host(host)
        if check_duplicates and key in seen:
            raise ValueError(f"{label}: {row.get('name')} and {seen[key]} have the same host ({host})")
        seen.setdefault(key, str(row.get("name") or ""))


def _s(value: Any) -> str:
    """Trimmed string ("" for None)."""
    return "" if value is None else str(value).strip()


def _coerce_string_list(
    field: Dict[str, Any], value: Any, batch: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """A flat list of non-empty, trimmed, de-duplicated strings.

    With ``options_from``, each item must be one of that collection's names when
    saving; a saved list is loaded as is (``batch`` None).
    """
    label = field.get("label", field["key"])
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    out: List[str] = []
    for item in value:
        s = _s(item)
        if s and s not in out:
            out.append(s)
    if field.get("options_from") and batch is not None:
        options = [o for o in _select_options(field, batch) if o]
        unknown = [s for s in out if s not in options]
        if unknown:
            raise ValueError(
                f"{label}: {', '.join(unknown)} {'is' if len(unknown) == 1 else 'are'} not one of: "
                f"{', '.join(options) or '(none yet)'}"
            )
    if field.get("item_check") == "catalog_schema":
        from app.services.metadata.scope import schema_pattern_problem

        problems = [p for p in (schema_pattern_problem(s) for s in out) if p]
        if problems:
            raise ValueError(f"{label}: {problems[0]}")
    return out


def _coerce_personas(value: Any) -> List[str]:
    """Normalize an allowed_personas value (list or comma string) to a list."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        parts = [p.strip() for p in value.split(",")]
    elif isinstance(value, list):
        parts = [_s(p) for p in value]
    else:
        return []
    return [p for p in parts if p]


def _coerce_catalog(field: Dict[str, Any], value: Any) -> Any:
    """Validate + normalize a catalog to the exact shape the frontend consumes.

    Kept lenient (drops blank rows, supplies defaults) but enforces the few
    fields that make an entry usable. Empty optional fields are dropped.
    """
    kind = field.get("kind")
    label = field.get("label", field["key"])

    if kind == "community_links":
        value = value or {}
        if not isinstance(value, dict):
            raise ValueError(f"{label} must be an object")
        categories = []
        for cat in (value.get("categories") or []):
            if not isinstance(cat, dict):
                continue
            name = _s(cat.get("name"))
            if not name:
                continue
            links = []
            for link in (cat.get("links") or []):
                # Accept structured objects (preferred) or "Title | URL | icon | desc".
                if isinstance(link, str):
                    parts = [p.strip() for p in link.split("|")]
                    link = {
                        "title": parts[0] if len(parts) > 0 else "",
                        "url": parts[1] if len(parts) > 1 else "",
                        "icon": parts[2] if len(parts) > 2 else "",
                        "description": parts[3] if len(parts) > 3 else "",
                    }
                if not isinstance(link, dict):
                    continue
                lt = _s(link.get("title"))
                lu = _s(link.get("url"))
                if not lt or not lu:
                    continue
                lrow: Dict[str, Any] = {"title": lt, "url": lu}
                licon = _s(link.get("icon"))
                ldesc = _s(link.get("description"))
                if licon:
                    lrow["icon"] = licon
                if ldesc:
                    lrow["description"] = ldesc
                links.append(lrow)
            cat_out: Dict[str, Any] = {"name": name, "links": links}
            icon = _s(cat.get("icon"))
            if icon:
                cat_out["icon"] = icon
            categories.append(cat_out)
        return {"enabled": _coerce_bool(value.get("enabled", True)), "categories": categories}

    if kind == "embedded_apps":
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError(f"{label} must be a list")
        apps = []
        seen_ids: set = set()
        for raw in value:
            if not isinstance(raw, dict):
                continue
            url = _s(raw.get("url"))
            app_id = _s(raw.get("id")) or _s(raw.get("title"))
            if not url or not app_id:
                continue
            if app_id in seen_ids:
                raise ValueError(f"{label}: duplicate id '{app_id}'")
            seen_ids.add(app_id)
            app: Dict[str, Any] = {"id": app_id, "url": url, "title": _s(raw.get("title")) or app_id}
            for opt in ("icon", "group", "description"):
                v = _s(raw.get(opt))
                if v:
                    app[opt] = v
            # How it opens: framed in this app (the default, so it's left out) or as a plain link.
            open_as = (_s(raw.get("open_as")) or "embed").lower()
            if open_as not in ("embed", "link"):
                raise ValueError(f"{label}: '{app_id}' open_as must be 'embed' or 'link'")
            if open_as == "link":
                app["open_as"] = "link"
            personas = _coerce_personas(raw.get("allowed_personas"))
            if personas:
                app["allowed_personas"] = personas
            apps.append(app)
        return apps

    if kind == "navigation":
        return navigation.normalize(value)

    raise ValueError(f"Unknown catalog kind: {kind}")


def _select_options(field: Dict[str, Any], batch: Optional[Dict[str, Any]] = None) -> List[str]:
    """A select's choices. ``options_from`` names a collection setting whose rows' ``name`` are the
    choices (plus blank), read from ``batch`` when the same save changes that collection."""
    source = field.get("options_from")
    if not source:
        return list(field.get("options") or [])
    rows = (batch or {}).get(source, _current_value(source)) or []
    return [""] + [str(r.get("name")) for r in rows if isinstance(r, dict) and r.get("name")]


def _option_sources(field: Dict[str, Any]) -> List[str]:
    """The settings a field takes choices from: its own ``options_from`` and its columns'."""
    sources = [field["options_from"]] if field.get("options_from") else []
    sources += [c["options_from"] for c in field.get("columns") or [] if c.get("options_from")]
    return sources


def _dependency_depth(field: Dict[str, Any], _seen: frozenset = frozenset()) -> int:
    """0 for a field that picks from nothing; else one more than the deepest setting it picks from.

    A save coerces fields in this order, so a pick can name a row added in the
    same save even through a chain (monitored workspace -> workspace -> SP).
    """
    depth = 0
    for source in _option_sources(field):
        spec = _EDITABLE_BY_KEY.get(source)
        if spec is not None and source not in _seen:
            depth = max(depth, 1 + _dependency_depth(spec, _seen | {source}))
    return depth


def _names(rows: Any) -> List[str]:
    return [str(r.get("name")) for r in rows or [] if isinstance(r, dict) and r.get("name")]


def _check_workspace_references(coerced: Dict[str, Any]) -> None:
    """Refuse a save that would leave another setting picking a workspace or SP that no longer exists.

    A field that picks from a list is checked when it is saved itself; this
    covers the other direction, removing or renaming the row it picks, which
    would otherwise quietly stop OmniGuard scanning a workspace or switch a
    workspace (or the governance identity) to the app's own service principal.
    """
    if WORKSPACE_ASSIGNMENTS_KEY in coerced:
        before = _names(_current_value(WORKSPACE_ASSIGNMENTS_KEY))
        after = _names(coerced[WORKSPACE_ASSIGNMENTS_KEY])
        if MONITORED_WORKSPACES_KEY not in coerced:
            gone = [n for n in (_current_value(MONITORED_WORKSPACES_KEY) or []) if n not in after]
            if gone:
                raise ValueError(
                    f"{', '.join(gone)} {'is' if len(gone) == 1 else 'are'} monitored by OmniGuard. Untick "
                    "it under OmniGuard → Monitored workspaces before removing or renaming it here."
                )
        if "SENTINEL_DATA_CERT_WORKSPACE" not in coerced:
            cert = _s(_current_value("SENTINEL_DATA_CERT_WORKSPACE"))
            if cert and cert in before and cert not in after:
                raise ValueError(
                    f"{cert} is the data certification workspace. Pick another under Data Certification → "
                    "Data certification workspace before removing or renaming it here."
                )
    if "SERVICE_PRINCIPALS" in coerced and WORKSPACE_ASSIGNMENTS_KEY not in coerced:
        sps = _names(coerced["SERVICE_PRINCIPALS"])
        using = [
            f"{r.get('name')} ({r.get('service_principal')})"
            for r in _current_value(WORKSPACE_ASSIGNMENTS_KEY) or []
            if isinstance(r, dict) and r.get("service_principal") and r.get("service_principal") not in sps
        ]
        if using:
            raise ValueError(
                f"Workspaces still use a service principal you removed or renamed: {', '.join(using)}. "
                "Pick another for them under Workspaces in the same save."
            )


def _coerce(field: Dict[str, Any], value: Any, batch: Optional[Dict[str, Any]] = None) -> Any:
    ftype = field.get("type", "string")
    if ftype == "collection":
        return _coerce_collection(field, value, batch)
    if ftype == "string_list":
        return _coerce_string_list(field, value, batch)
    if ftype == "catalog":
        return _coerce_catalog(field, value)
    if ftype == "bool":
        return _coerce_bool(value)
    if ftype == "int":
        try:
            ivalue = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{field['key']} must be an integer")
        if "min" in field and ivalue < field["min"]:
            raise ValueError(f"{field['label']} must be >= {field['min']}")
        if "max" in field and ivalue > field["max"]:
            raise ValueError(f"{field['label']} must be <= {field['max']}")
        return ivalue
    if ftype == "select":
        sval = "" if value is None else str(value)
        if field.get("options_from") and batch is None:
            # Loading a saved value at startup: keep it even if its row has since gone, so the feature
            # reports the missing name instead of quietly using a different identity.
            return sval
        options = _select_options(field, batch)
        if options and sval not in options:
            raise ValueError(f"{field.get('label', field['key'])} must be one of: {', '.join(options)}")
        return sval
    if ftype == "cron":
        # Blank is allowed and disables the schedule; a non-blank value must be a
        # valid 5-field cron expression so a typo can't silently break a schedule.
        sval = "" if value is None else str(value).strip()
        if sval:
            from croniter import croniter

            if not croniter.is_valid(sval):
                raise ValueError(
                    f"{field.get('label', field['key'])} is not a valid cron expression "
                    "(expected 5 fields, e.g. '*/30 * * * *'). Leave blank to disable."
                )
        return sval
    if ftype == "date":
        # Blank is allowed (turns the dependent rule off); anything else must be a
        # real YYYY-MM-DD calendar date.
        sval = "" if value is None else str(value).strip()
        if sval:
            try:
                datetime.strptime(sval, "%Y-%m-%d")
            except ValueError:
                raise ValueError(
                    f"{field.get('label', field['key'])} must be a date in YYYY-MM-DD form, or blank."
                )
        return sval
    if ftype == "image":
        return _coerce_image(field, value)
    # string / color / textarea / html
    return "" if value is None else str(value)


# Uploaded images are stored inline as a base64 data URL, so the bytes live in
# app_settings (the app's files are replaced on every deploy) and ride along in
# GET /branding. Keep them small: that payload loads on every page.
IMAGE_MAX_BYTES = 256 * 1024
_IMAGE_DATA_URL_RE = re.compile(
    r"^data:(image/(?:svg\+xml|png|jpeg|webp));base64,([A-Za-z0-9+/=\s]+)$"
)


def _coerce_image(field: Dict[str, Any], value: Any) -> str:
    """A hosted image URL (kept as typed) or an uploaded image as a base64 data URL.

    A data URL must be a base64 SVG/PNG/JPEG/WebP within ``IMAGE_MAX_BYTES``.
    The app only ever renders it through ``<img>`` / the favicon, where an SVG's
    scripts don't run, so the markup itself isn't sanitized.
    """
    sval = "" if value is None else str(value).strip()
    if not sval.lower().startswith("data:"):
        return sval
    label = field.get("label", field["key"])
    match = _IMAGE_DATA_URL_RE.match(sval)
    if not match:
        raise ValueError(f"{label} must be an SVG, PNG, JPEG or WebP image")
    try:
        raw = base64.b64decode(match.group(2), validate=False)
    except (binascii.Error, ValueError):
        raise ValueError(f"{label} is not a readable image file")
    if not raw:
        raise ValueError(f"{label} is empty")
    if len(raw) > IMAGE_MAX_BYTES:
        raise ValueError(f"{label} must be {IMAGE_MAX_BYTES // 1024} KB or smaller")
    if match.group(1) == "image/svg+xml" and b"<svg" not in raw.lower():
        raise ValueError(f"{label} is not an SVG file")
    return sval


def _validate_key(key: str) -> Dict[str, Any]:
    """Resolve a storage key to its field spec, allowing dynamic groups."""
    if key in _EDITABLE_BY_KEY:
        return _EDITABLE_BY_KEY[key]
    if key in RETIRED_KEYS:
        raise ValueError(f"Setting {key} has been retired and is no longer editable")
    if key.startswith("features.") or key.startswith("ui.tabs."):
        # Dynamic bool toggles — only accept keys that already exist in config
        # so we don't let arbitrary flags be invented.
        name = key.split(".")[-1]
        if key.startswith("features."):
            known = (_yaml_config.get("features") or {})
        else:
            known = ((_yaml_config.get("ui") or {}).get("tabs") or {})
        if name in known:
            return {"key": key, "type": "bool"}
    raise ValueError(f"Unknown or non-editable setting: {key}")


# ---------------------------------------------------------------------------
# Apply / read
# ---------------------------------------------------------------------------

# Cron settings whose scheduler caches a "next run" time. When the expression is
# edited we invalidate that cache so the new schedule is honored on the very next
# poll cycle instead of only after the currently-scheduled run fires. Maps the
# setting key to the (module, module-global) holding the cached next-run.
_CRON_SCHEDULE_TARGETS: Dict[str, tuple] = {
    "ENFORCEMENT_SENTINEL_CRON": ("app.workers.poller", "_next_sentinel_time"),
    "DATA_ASSET_SYNC_CRON": ("app.workers.tasks.sync_data_assets", "_next_sync_time"),
    "EVENT_SYNC_CRON": ("app.workers.tasks.sync_calendar", "_next_sync_time"),
    "CONTRACT_SYNC_CRON": ("app.workers.tasks.sync_contracts", "_next_contract_sync_time"),
    "PREVIEW_FEATURE_SYNC_CRON": ("app.services.preview_features.sync", "_next_preview_sync_time"),
    "RBAC_EXPORT_CRON": ("app.services.rbac.csv_export", "_next_export_time"),
    "METADATA_RECONCILE_CRON": ("app.services.metadata.reconciler", "_next_sweep_time"),
    "TRAINING_ACADEMY_SYNC_CRON": ("app.services.training_catalog", "_next_sync_time"),
    "CONTEXT_CATALOG_STALE_REMINDER_CRON": ("app.workers.tasks.context_catalog_reminders", "_next_reminder_time"),
    "CONTEXT_CATALOG_GIT_POLL_CRON": ("app.services.context_catalog_git", "_next_poll_time"),
}


def _reset_cron_schedule(key: str) -> None:
    """Invalidate a scheduler's cached next-run so an edited cron applies now.

    Only touches modules already imported (the poller thread is running by the
    time settings are edited); a not-yet-imported module has no cached value to
    clear, and would recompute correctly on first use anyway.
    """
    target = _CRON_SCHEDULE_TARGETS.get(key)
    if not target:
        return
    import sys

    mod_name, attr = target
    mod = sys.modules.get(mod_name)
    if mod is not None:
        try:
            setattr(mod, attr, None)
            logger.info("Cron schedule '%s' changed. The next run will be recomputed immediately.", key)
        except Exception as e:  # noqa: BLE001 - best effort; applies after next fire regardless
            logger.debug("Could not reset cron schedule cache for %s: %s", key, e)


def _apply(key: str, coerced: Any) -> None:
    """Apply a coerced value to the live in-process config so it takes effect."""
    if key.startswith("features."):
        name = key[len("features."):]
        features = _yaml_config.setdefault("features", {})
        features[name] = coerced
        ff = _feature_flags_config()
        if ff is not None:
            ff.setdefault("features", {})[name] = coerced
        return
    if key.startswith("ui.tabs."):
        name = key[len("ui.tabs."):]
        ui = _yaml_config.setdefault("ui", {})
        ui.setdefault("tabs", {})[name] = coerced
        return
    if key.startswith("yaml:"):
        path = key[len("yaml:"):]
        _dig_set(_yaml_config, path, coerced)
        if path.startswith("tools."):
            ff = _feature_flags_config()
            if ff is not None:
                _dig_set(ff, path, coerced)
        return
    # Plain Settings attribute.
    setattr(settings, key, coerced)
    _reset_cron_schedule(key)


def _current_value(key: str) -> Any:
    if key.startswith("features."):
        return (_yaml_config.get("features") or {}).get(key[len("features."):])
    if key.startswith("ui.tabs."):
        return ((_yaml_config.get("ui") or {}).get("tabs") or {}).get(key[len("ui.tabs."):])
    if key.startswith("yaml:"):
        return _dig_get(_yaml_config, key[len("yaml:"):])
    return getattr(settings, key, None)


# ---------------------------------------------------------------------------
# Capabilities + requirements
# ---------------------------------------------------------------------------

def _features_cfg() -> Dict[str, Any]:
    return _yaml_config.get("features") or {}


def _tabs_cfg() -> Dict[str, Any]:
    return (_yaml_config.get("ui") or {}).get("tabs") or {}


def _capability_tabs(cap: Dict[str, Any], layout: Optional["navigation.Layout"] = None) -> List[Dict[str, Any]]:
    """A capability's tabs as ``{name, label, help}`` dicts (spec allows bare names).

    ``{page}`` in a label becomes the tab's sidebar label (from ``layout``, else the default).
    """
    out = []
    for t in cap.get("tabs") or []:
        if isinstance(t, str):
            out.append({"name": t, "label": "Show in sidebar", "help": ""})
            continue
        label = t.get("label") or "Show in sidebar"
        if "{page}" in label:
            page = navigation.PAGES_BY_ID.get(t["key"])
            name = (layout.page_label(t["key"]) if layout else None) or (page.label if page else _prettify(t["key"]))
            label = label.replace("{page}", name)
        out.append({"name": t["key"], "label": label, "help": t.get("help", "")})
    return out


# ---------------------------------------------------------------------------
# Section layout that follows the sidebar
# ---------------------------------------------------------------------------

def _layout_slots(layout: "navigation.Layout") -> List[Dict[str, Any]]:
    """Every Settings section in display order, empty ones included.

    Each slot is ``{key, title, groups}``. ``key`` is ``nav:<sidebar section id>``
    for a section that is a sidebar section, else ``static:<index in SECTIONS>``.
    A group in ``GROUP_NAV_PAGES`` moves to the section holding its page.
    """
    kept: List[List[str]] = []
    moved: Dict[str, List[str]] = {}
    for sec in SECTIONS:
        keep: List[str] = []
        for group in sec["groups"]:
            page = GROUP_NAV_PAGES.get(group)
            target = layout.page_section(page) if page else None
            if target and target != sec.get("nav_section"):
                moved.setdefault(target, []).append(group)
            else:
                keep.append(group)
        kept.append(keep)

    static_by_nav = {sec["nav_section"]: i for i, sec in enumerate(SECTIONS) if sec.get("nav_section")}
    leading: List[int] = []
    trailing: List[int] = []
    followers: Dict[str, List[int]] = {}
    seen_nav = False
    for i, sec in enumerate(SECTIONS):
        if sec.get("nav_section"):
            seen_nav = True
        elif sec.get("follows"):
            followers.setdefault(sec["follows"], []).append(i)
        elif seen_nav:
            trailing.append(i)
        else:
            leading.append(i)

    slots: List[Dict[str, Any]] = []
    emitted: set = set()

    def add_static(i: int) -> None:
        if i not in emitted:
            emitted.add(i)
            slots.append({"key": f"static:{i}", "title": SECTIONS[i]["title"], "groups": kept[i]})

    def add_followers(nav_id: str) -> None:
        for j in followers.get(nav_id, []):
            add_static(j)

    for i in leading:
        add_static(i)
    for nav_id in layout.section_ids:
        i = static_by_nav.get(nav_id)
        if i is not None:
            emitted.add(i)
        slots.append({
            "key": f"nav:{nav_id}",
            "title": layout.section_title(nav_id),
            "groups": (kept[i] if i is not None else []) + moved.get(nav_id, []),
        })
        add_followers(nav_id)
    # A sidebar section an admin removed: the Settings pages left in it keep its
    # default name and place.
    for nav_id, i in static_by_nav.items():
        if nav_id not in layout.section_ids:
            add_static(i)
            add_followers(nav_id)
    # Anything not placed yet (a ``follows`` naming no sidebar section), then the end.
    for i in range(len(SECTIONS)):
        if i not in trailing:
            add_static(i)
    for i in trailing:
        add_static(i)
    return slots


def resolved_sections(layout: Optional["navigation.Layout"] = None) -> List[Dict[str, Any]]:
    """``SECTIONS`` with the sidebar's current names, order and page placement applied."""
    layout = layout or navigation.current()
    return [
        {"key": s["key"], "title": s["title"], "groups": s["groups"]}
        for s in _layout_slots(layout) if s["groups"]
    ]


def group_labels(layout: Optional["navigation.Layout"] = None) -> Dict[str, str]:
    """Display names for Settings pages whose sidebar page an admin renamed (group -> name)."""
    layout = layout or navigation.current()
    out: Dict[str, str] = {}
    for group, page in GROUP_NAV_PAGES.items():
        renamed = layout.renamed_page_label(page)
        if renamed:
            out[group] = renamed
    return out


def _capability_slot_titles(layout: "navigation.Layout") -> tuple:
    """(slot key -> title, ordered titles, static section title -> slot key)."""
    slots = _layout_slots(layout)
    titles = {s["key"]: s["title"] for s in slots}
    by_static_title: Dict[str, str] = {}
    for i, sec in enumerate(SECTIONS):
        nav_id = sec.get("nav_section")
        by_static_title[sec["title"]] = f"nav:{nav_id}" if nav_id in layout.section_ids else f"static:{i}"
    ordered: List[str] = []
    for s in slots:
        if s["title"] not in ordered:
            ordered.append(s["title"])
    return titles, ordered, by_static_title


def capability_sections(layout: Optional["navigation.Layout"] = None) -> List[str]:
    """Section order for the Features & Navigation page (the Settings order, then "Other")."""
    layout = layout or navigation.current()
    _, ordered, _ = _capability_slot_titles(layout)
    return [t for t in ordered if t != OTHER_SECTION] + [OTHER_SECTION]


def effective_ui_tabs() -> Dict[str, Any]:
    """``ui.tabs`` as the sidebar should apply them.

    A tab owned by a capability whose feature flag is off is reported hidden,
    so turning a capability off also removes its sidebar item and route. The
    stored tab value is untouched, so turning the feature back on restores it.
    """
    tabs = dict(_tabs_cfg())
    features = _features_cfg()
    for cap in CAPABILITIES:
        feature = cap.get("feature")
        if not feature or feature not in features or _coerce_bool(features[feature]):
            continue
        for t in _capability_tabs(cap):
            if t["name"] in tabs:
                tabs[t["name"]] = False
    return tabs


def capability_state(layout: Optional["navigation.Layout"] = None) -> List[Dict[str, Any]]:
    """Rows for the Features & Navigation page, in display order.

    Flags/tabs missing from the live config are dropped from their capability
    (and a capability left with nothing is skipped). Every flag or tab that no
    capability claims is appended under ``OTHER_SECTION``.

    Names and sections follow the sidebar layout: a row with a ``nav_page`` sits
    under that page's sidebar section and, once an admin renames the page, takes
    its new name; other rows sit under their section's current name.
    """
    layout = layout or navigation.current()
    slot_titles, _, by_static_title = _capability_slot_titles(layout)
    features = _features_cfg()
    tabs_cfg = _tabs_cfg()
    claimed_features: set = set()
    claimed_tabs: set = set()
    rows: List[Dict[str, Any]] = []

    def section_of(cap: Dict[str, Any]) -> str:
        nav_section = layout.page_section(cap.get("nav_page") or "")
        slot = f"nav:{nav_section}" if nav_section else by_static_title.get(cap["section"])
        return slot_titles.get(slot or "", cap["section"])

    for cap in CAPABILITIES:
        feature = cap.get("feature")
        if feature and feature not in features:
            feature = None
        tabs = [t for t in _capability_tabs(cap, layout) if t["name"] in tabs_cfg]
        if not feature and not tabs:
            continue
        if feature:
            claimed_features.add(feature)
            primary = f"features.{feature}"
            nested = tabs
        else:
            primary = f"ui.tabs.{tabs[0]['name']}"
            nested = tabs[1:]
        claimed_tabs.update(t["name"] for t in tabs)
        rows.append({
            "id": cap["id"],
            "section": section_of(cap),
            "group": cap.get("group", ""),
            "label": layout.renamed_page_label(cap.get("nav_page") or cap.get("nav_label") or "") or cap["label"],
            "description": cap.get("description") or FEATURE_DESCRIPTIONS.get(feature or "", ""),
            "warning": cap.get("warning", ""),
            "primary": primary,
            "feature": f"features.{feature}" if feature else None,
            "tabs": [{"key": f"ui.tabs.{t['name']}", "label": t["label"], "help": t["help"]} for t in nested],
            "keys": [primary] + [f"ui.tabs.{t['name']}" for t in nested],
        })

    for name in sorted(n for n in features if n not in claimed_features):
        rows.append({
            "id": f"feature:{name}", "section": OTHER_SECTION, "group": "", "label": _prettify(name),
            "description": FEATURE_DESCRIPTIONS.get(name, ""), "warning": "",
            "primary": f"features.{name}", "feature": f"features.{name}", "tabs": [],
            "keys": [f"features.{name}"],
        })
    for name in sorted(n for n in tabs_cfg if n not in claimed_tabs):
        rows.append({
            "id": f"tab:{name}", "section": OTHER_SECTION, "group": "",
            "label": f"{_prettify(name)} (navigation tab)",
            "description": TAB_DESCRIPTIONS.get(name, ""), "warning": "",
            "primary": f"ui.tabs.{name}", "feature": None, "tabs": [],
            "keys": [f"ui.tabs.{name}"],
        })
    return rows


def _field_requires(field: Dict[str, Any]) -> List[str]:
    """Group-level plus per-field requirements, de-duplicated, in order."""
    out: List[str] = []
    for key in GROUP_REQUIRES.get(field.get("group", ""), []) + list(field.get("requires") or []):
        if key not in out:
            out.append(key)
    return out


# ---------------------------------------------------------------------------
# One-time migration: Target Workspaces -> Service Principals + OmniGuard
# ---------------------------------------------------------------------------

MIGRATED_BY = "migration: Target Workspaces moved to Service Principals"
_KEY_SUFFIXES = ("_client_id", "-client-id", "_clientid", "-clientid", "_id", "-id")


def _sp_name_for_keys(client_id_key: str, fallback: str, taken: set) -> str:
    """A name for a migrated SP: its client-ID key without the "_client_id" ending, made unique."""
    base = client_id_key
    for suffix in _KEY_SUFFIXES:
        if base.lower().endswith(suffix) and len(base) > len(suffix):
            base = base[: -len(suffix)]
            break
    base = base.strip("_- ") or fallback
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


def plan_target_workspace_migration(
    legacy_rows: List[Any], service_principals: List[Any],
) -> Dict[str, Any]:
    """How a saved Target Workspaces list maps onto the new settings. Pure; reads no settings.

    Each legacy row named its SP's secret KEYS inline. Every distinct key pair
    becomes one named service principal (reusing a listed one with the same
    keys), each workspace is assigned it by name, and every workspace is
    monitored, so OmniGuard scans exactly what it scanned before. A row with no
    keys keeps using the app's own SP. A row with only one of the two keys never
    authenticated (OAuth needs both); it is moved without an SP, and a warning
    says so. Returns ``{service_principals, workspaces, monitored, added}``.
    """
    sps = [dict(r) for r in service_principals or [] if isinstance(r, dict)]
    taken = set(_names(sps))
    by_keys = {(_s(r.get("client_id_key")), _s(r.get("client_secret_key"))): _s(r.get("name")) for r in sps}
    users: Dict[str, List[str]] = {}
    added: List[Dict[str, Any]] = []
    workspaces: List[Dict[str, Any]] = []
    for raw in legacy_rows or []:
        if not isinstance(raw, dict) or not _s(raw.get("name")) or not _s(raw.get("host")):
            logger.warning("Target workspace migration: skipping a row without a name or host: %r",
                           {k: v for k, v in (raw or {}).items() if "key" not in k} if isinstance(raw, dict) else raw)
            continue
        name = _s(raw["name"])
        if any(w["name"] == name for w in workspaces):
            logger.warning("Target workspace migration: skipping a second workspace named %r.", name)
            continue
        cid, csec = _s(raw.get("client_id_key")), _s(raw.get("client_secret_key"))
        sp_name = ""
        if cid and csec:
            sp_name = by_keys.get((cid, csec)) or ""
            if not sp_name:
                sp_name = _sp_name_for_keys(cid, name, taken)
                taken.add(sp_name)
                by_keys[(cid, csec)] = sp_name
                new_sp = {"name": sp_name, "client_id_key": cid, "client_secret_key": csec}
                sps.append(new_sp)
                added.append(new_sp)
            users.setdefault(sp_name, []).append(name)
        elif cid or csec:
            logger.warning(
                "Target workspace migration: workspace %r had only one of its two service principal keys, "
                "so it could never sign in as that SP. It is moved with no service principal (the app's own); "
                "assign one under Admin -> Settings -> Service Principals.", name,
            )
        row: Dict[str, Any] = {
            "name": name,
            "host": _s(raw["host"]),
            "environment": _s(raw.get("environment")) or "unknown",
        }
        if _s(raw.get("type")).lower() in ("enterprise", "domain"):
            row["type"] = _s(raw.get("type")).lower()
        if sp_name:
            row["service_principal"] = sp_name
        workspaces.append(row)
    for sp in added:
        sp["purpose"] = f"Moved from Target Workspaces; used by {', '.join(users.get(sp['name'], []))}"
    return {
        "service_principals": sps,
        "workspaces": workspaces,
        "monitored": [w["name"] for w in workspaces],
        "added": added,
    }


def migrate_target_workspaces(db: Session) -> bool:
    """Move a saved Target Workspaces list to Service Principals + OmniGuard, once. Never raises.

    Runs at startup, before overrides load. Skipped when there is no saved list
    or the workspaces under Service Principals have been saved (by this
    migration or an admin), so it never overwrites newer settings. Writes the
    named SPs, the workspace assignments and, unless an admin already picked
    some, the monitored workspaces, in one commit. The old row is left in place
    (ignored as retired), so rolling back to an earlier release still finds it.
    """
    from app.db.app_setting import AppSettingModel

    def _row(key: str):
        return db.query(AppSettingModel).filter(AppSettingModel.key == key).first()

    try:
        legacy = _row(LEGACY_TARGET_WORKSPACES_KEY)
        if legacy is None or not isinstance(legacy.value, list) or not legacy.value:
            return False
        if _row(WORKSPACE_ASSIGNMENTS_KEY) is not None:
            return False
        sp_row = _row("SERVICE_PRINCIPALS")
        existing = sp_row.value if sp_row is not None and isinstance(sp_row.value, list) else (
            getattr(settings, "SERVICE_PRINCIPALS", None) or [])
        plan = plan_target_workspace_migration(legacy.value, existing)
        # Coerced exactly as startup loads them, so no migrated row is later skipped as invalid.
        sps = _coerce(_EDITABLE_BY_KEY["SERVICE_PRINCIPALS"], plan["service_principals"])
        workspaces = _coerce(_EDITABLE_BY_KEY[WORKSPACE_ASSIGNMENTS_KEY], plan["workspaces"])
        monitored = _coerce(_EDITABLE_BY_KEY[MONITORED_WORKSPACES_KEY], plan["monitored"])

        if plan["added"]:
            if sp_row is None:
                db.add(AppSettingModel(key="SERVICE_PRINCIPALS", value=sps, updated_by=MIGRATED_BY))
            else:
                sp_row.value = sps
                sp_row.updated_by = MIGRATED_BY
        db.add(AppSettingModel(key=WORKSPACE_ASSIGNMENTS_KEY, value=workspaces, updated_by=MIGRATED_BY))
        monitored_saved = _row(MONITORED_WORKSPACES_KEY) is not None
        if not monitored_saved:
            db.add(AppSettingModel(key=MONITORED_WORKSPACES_KEY, value=monitored, updated_by=MIGRATED_BY))
        db.commit()
    except Exception as e:  # noqa: BLE001 - never block boot; the old list stays for a retry next start
        db.rollback()
        logger.warning(
            "Could not move the saved Target Workspaces to Service Principals (another replica may have "
            "done it first): %s", e,
        )
        return False

    logger.info(
        "Moved %d target workspace(s) to Admin -> Settings -> Service Principals -> Workspaces, adding %d "
        "named service principal(s)%s.",
        len(workspaces), len(plan["added"]),
        "" if monitored_saved else f" and marking {len(monitored)} as monitored by OmniGuard",
        extra={"data": {
            "workspaces": [w["name"] for w in workspaces],
            "service_principals_added": [sp["name"] for sp in plan["added"]],
            "monitored": [] if monitored_saved else monitored,
        }},
    )
    return True


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def load_overrides(db: Session) -> int:
    """Apply every persisted override to the live config. Call once at startup.

    Returns the number of overrides applied. Never raises — a bad row is logged
    and skipped so a single malformed override can't block boot. Rows for
    retired settings (``RETIRED_KEYS``) are left in the table but ignored.
    A saved Target Workspaces list is first moved to its replacement settings
    (:func:`migrate_target_workspaces`).
    """
    from app.db.app_setting import AppSettingModel

    migrate_target_workspaces(db)
    applied = 0
    try:
        rows = db.query(AppSettingModel).all()
    except Exception as e:  # noqa: BLE001 - table may not exist yet on first boot
        logger.warning("Settings override load skipped: %s", e)
        return 0

    retired: List[str] = []
    for row in rows:
        if row.key.startswith("_"):
            continue  # Internal markers (e.g. init_db's role seed), not settings.
        if row.key in RETIRED_KEYS:
            retired.append(row.key)
            continue
        try:
            field = _validate_key(row.key)
            _apply(row.key, _coerce(field, row.value))
            applied += 1
        except Exception as e:  # noqa: BLE001
            logger.warning("Skipping invalid settings override %s: %s", row.key, e)

    if retired:
        logger.info(
            "Ignoring %d settings override(s) for retired settings: %s",
            len(retired), ", ".join(sorted(retired)),
        )
    if applied:
        logger.info("Applied %d settings override(s) from the database.", applied)
    return applied


def refresh_overrides(db: Session, prefix: str) -> List[str]:
    """Re-apply persisted overrides whose key starts with ``prefix`` where they differ from the live value.

    A save in Admin -> Settings only reaches the process that handled it, so a worker
    on another replica calls this to pick it up. Never raises; returns the keys changed.
    """
    from app.db.app_setting import AppSettingModel

    try:
        rows = db.query(AppSettingModel).filter(AppSettingModel.key.startswith(prefix, autoescape=True)).all()
    except Exception as e:  # noqa: BLE001
        db.rollback()
        logger.warning("Settings override refresh skipped: %s", e)
        return []
    changed: List[str] = []
    for row in rows:
        if row.key in RETIRED_KEYS:
            continue
        try:
            value = _coerce(_validate_key(row.key), row.value)
        except Exception as e:  # noqa: BLE001
            logger.warning("Skipping invalid settings override %s: %s", row.key, e)
            continue
        if _current_value(row.key) != value:
            _apply(row.key, value)
            changed.append(row.key)
    if changed:
        logger.info("Picked up settings saved on another replica: %s", ", ".join(sorted(changed)))
    return changed


def set_many(db: Session, changes: Dict[str, Any], updated_by: Optional[str] = None) -> Dict[str, Any]:
    """Validate, apply live, and persist a batch of overrides. Returns new state.

    Retired keys (e.g. from a browser tab opened before an upgrade) are dropped
    rather than failing the whole save.
    """
    from app.db.app_setting import AppSettingModel

    retired = sorted(k for k in changes if k in RETIRED_KEYS)
    if retired:
        logger.info("Ignoring retired setting(s) in save: %s", ", ".join(retired))
        changes = {k: v for k, v in changes.items() if k not in RETIRED_KEYS}

    # Validate + coerce everything first so a bad value fails the whole batch
    # (no partial application).
    coerced: Dict[str, Any] = {}
    fields = {key: _validate_key(key) for key in changes}
    # Fields whose choices come from another setting go after it, so they can pick a row added in this save.
    for key in sorted(changes, key=lambda k: _dependency_depth(fields[k])):
        coerced[key] = _coerce(fields[key], changes[key], coerced)
    _check_workspace_references(coerced)

    for key, value in coerced.items():
        _apply(key, value)
        row = db.query(AppSettingModel).filter(AppSettingModel.key == key).first()
        if row is None:
            db.add(AppSettingModel(key=key, value=value, updated_by=updated_by))
        else:
            row.value = value
            row.updated_by = updated_by
    db.commit()
    return get_state()


def _column_state(col: Dict[str, Any], rows: Any) -> Dict[str, Any]:
    """A collection column for the page, with an ``options_from`` column's choices filled in."""
    if not col.get("options_from"):
        return col
    options = _select_options(col)
    saved = [_s(r.get(col["key"])) for r in rows or [] if isinstance(r, dict)]
    return {**col, "options": options + [v for v in dict.fromkeys(saved) if v and v not in options]}


def get_state() -> Dict[str, Any]:
    """Return the full editable spec + current values + read-only fields.

    Feature flags and navigation tabs are emitted as dynamic bool fields in the
    Features & Navigation group, built from the current configuration so
    newly-added flags appear automatically; ``capabilities`` says how the page
    arranges them. Each field carries its resolved ``requires`` list.
    """
    layout = navigation.current()
    fields: List[Dict[str, Any]] = []
    for f in EDITABLE_FIELDS:
        entry = {**f, "requires": _field_requires(f), "value": _current_value(f["key"])}
        if f.get("options_from") and f.get("type") == "string_list":
            # Listed names only; the page flags a saved name that's no longer listed.
            entry["options"] = [o for o in _select_options(f) if o]
        elif f.get("options_from"):
            options = _select_options(f)
            current = entry["value"] or ""
            entry["options"] = options + ([current] if current and current not in options else [])
        if any(c.get("options_from") for c in f.get("columns") or []):
            entry["columns"] = [_column_state(c, entry["value"]) for c in f["columns"]]
        if f.get("kind") == "navigation":
            # The editor works on the full layout, with every name filled in, and
            # offers the default for "Reset to default".
            entry["value"] = navigation.expand(entry["value"])
            entry["default"] = navigation.expand(None)
        fields.append(entry)

    for name, val in sorted(_features_cfg().items()):
        fields.append({
            "group": FEATURES_GROUP, "key": f"features.{name}", "label": _prettify(name),
            "type": "bool", "value": _coerce_bool(val), "requires": [],
            "help": FEATURE_DESCRIPTIONS.get(name, ""),
        })

    for name, val in sorted(_tabs_cfg().items()):
        fields.append({
            "group": FEATURES_GROUP, "key": f"ui.tabs.{name}", "label": _prettify(name),
            "type": "bool", "value": _coerce_bool(val), "requires": [],
            "help": TAB_DESCRIPTIONS.get(name, ""),
        })

    readonly = [{**f, "value": getattr(settings, f["key"], "")} for f in READONLY_FIELDS]

    return {
        "fields": fields,
        "readonly": readonly,
        "sections": resolved_sections(layout),
        "group_labels": group_labels(layout),
        "group_descriptions": GROUP_DESCRIPTIONS,
        "group_requires": GROUP_REQUIRES,
        "capabilities": capability_state(layout),
        "capability_sections": capability_sections(layout),
    }

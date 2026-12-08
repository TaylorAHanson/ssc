import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter
from app.core import navigation
from app.core.config import settings, _yaml_config, dev_features_allowed
from app.core.settings_store import effective_ui_tabs
from app.core.links import command_center_url, genie_one_prefill, genie_one_url
from app.core.support import get_support_contact
from app.api.v1.client_events import client_events_enabled

router = APIRouter()

# Sidebar group an embedded app lands in when its entry omits `group`.
_DEFAULT_EMBEDDED_APP_GROUP = "Data & AI"
_DEFAULT_EMBEDDED_APP_ICON = "LayoutDashboard"
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")


def _slug(value: str) -> str:
    """Identifier-safe slug for an embedded-app id (lowercase, [a-z0-9_-])."""
    return _SLUG_RE.sub("-", (value or "").strip().lower()).strip("-_")


def _normalize_embedded_app(raw: Dict[str, Any]) -> Dict[str, Any] | None:
    """Coerce one raw `embedded_apps` entry into the frontend contract.

    Returns ``None`` for entries missing the two things that make an embed
    usable: a stable ``id`` and a ``url`` to frame. Everything else has a
    sane default so a minimal ``{id, title, url}`` entry just works.
    """
    if not isinstance(raw, dict):
        return None
    url = str(raw.get("url") or "").strip()
    app_id = _slug(str(raw.get("id") or raw.get("title") or ""))
    if not url or not app_id:
        return None
    personas = raw.get("allowed_personas")
    if isinstance(personas, str):
        personas = [personas]
    if not isinstance(personas, list):
        personas = None
    return {
        "id": app_id,
        "title": str(raw.get("title") or app_id).strip(),
        "url": url,
        "icon": str(raw.get("icon") or _DEFAULT_EMBEDDED_APP_ICON).strip(),
        "group": str(raw.get("group") or _DEFAULT_EMBEDDED_APP_GROUP).strip()
        or _DEFAULT_EMBEDDED_APP_GROUP,
        "description": str(raw.get("description") or "").strip(),
        # "link" opens the URL in a new tab instead of framing it at /embedded/<id>.
        # Anything else (or nothing) embeds, as every app did before the option existed.
        "open_as": "link" if str(raw.get("open_as") or "").strip().lower() == "link" else "embed",
        # Omit the key entirely (rather than null) when ungated so the
        # frontend's "no personas = everyone" default applies cleanly.
        **({"allowed_personas": [str(p) for p in personas]} if personas else {}),
    }


def _embedded_apps(layout: Optional[navigation.Layout] = None) -> List[Dict[str, Any]]:
    """Resolve the configured embedded apps for the frontend.

    Reads the generic ``embedded_apps:`` list, preserving its order (apps
    render in the order listed, within their sidebar group) and dropping
    malformed/duplicate entries. ``section`` is the id of the sidebar section
    the app's ``group`` names (by id, current or default name), so an app keeps
    its place when an admin renames that section; it is omitted when ``group``
    names no section, and the sidebar then gives the app a section of its own.
    """
    layout = layout or navigation.current()
    raw_list = _yaml_config.get("embedded_apps") or []
    apps: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    if isinstance(raw_list, list):
        for raw in raw_list:
            app = _normalize_embedded_app(raw)
            if app and app["id"] not in seen_ids:
                section = layout.resolve_section(app["group"])
                if section:
                    app["section"] = section
                apps.append(app)
                seen_ids.add(app["id"])
    return apps


def _normalize_workspace_url(raw: str) -> str:
    """Return a clean ``https://<host>`` workspace URL with no trailing slash.

    Accepts inputs like ``adb-123.cloud.databricks.com``, ``https://adb-123…/``,
    or empty strings (returns empty). Used by the frontend to deep-link into
    Databricks (Catalog Explorer, Dashboards, Jobs, Apps, Genie).
    """
    if not raw:
        return ""
    url = raw.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
    return url


@router.get("")
@router.get("/")
async def get_branding():
    """Get brand-specific settings and feature flags for the frontend."""
    workspace_url = _normalize_workspace_url(
        settings.DATABRICKS_HOST or settings.DATABRICKS_WORKSPACE_URL
    )
    return {
        "brand_name": settings.BRAND_NAME,
        "brand_short_name": settings.BRAND_SHORT_NAME or settings.BRAND_NAME,
        "brand_logo_url": settings.BRAND_LOGO_URL,
        "brand_logo_position": "left" if settings.BRAND_LOGO_POSITION == "left" else "above",
        "brand_color_primary": settings.BRAND_COLOR_PRIMARY,
        "brand_color_secondary": settings.BRAND_COLOR_SECONDARY,
        "brand_color_nav": settings.BRAND_COLOR_NAV,
        "brand_color_info": settings.BRAND_COLOR_INFO,
        "brand_color_alert": settings.BRAND_COLOR_ALERT,
        "brand_color_warning": settings.BRAND_COLOR_WARNING,
        "brand_color_success": settings.BRAND_COLOR_SUCCESS,
        "databricks_workspace_url": workspace_url,
        # Day-to-day support contact ({name, email, notes}); {} until an admin sets one.
        "support_contact": get_support_contact(),
        # Whether the browser reports page views and errors to the server log.
        "client_events_enabled": client_events_enabled(),
        # Config-driven list of iframe-embedded apps. Each renders a sidebar
        # link that opens the app in-page at /embedded/<id>, in list order.
        "embedded_apps": _embedded_apps(),
        # Account-level Genie One (the sidebar's Genie One link); "" hides it.
        "genie_one_url": genie_one_url(),
        # Whether chat's "Ask in Genie One" link pre-fills the question; off = Copy only.
        "genie_one_prefill": genie_one_prefill(),
        # Command Center base address for Discover's "Create widget" handoff;
        # the button also needs features.command_center_widgets. "" hides it.
        "command_center_url": command_center_url(),
        "features": _yaml_config.get("features", {}),
        "tools": _yaml_config.get("tools", {}),
        # Tabs owned by a capability whose feature flag is off are reported
        # hidden, so the sidebar and routes drop them along with the feature.
        # ``navigation`` is the sidebar layout (sections, page order, names) with
        # every name filled in; visibility still comes from ``tabs`` and roles.
        "ui": {
            **(_yaml_config.get("ui") or {}),
            "tabs": effective_ui_tabs(),
            "navigation": navigation.expand(navigation.stored_value()),
        },
        # Config-driven Community Links page (categories of external resources).
        "community_links": _yaml_config.get("community_links", {}),
        # When true, this environment locks in-place workflow (Workflow) authoring;
        # the frontend hides edit/publish/delete and steers admins to bundle import.
        "workflow_authoring_locked": settings.WORKFLOW_AUTHORING_LOCKED,
        # Global site-wide banner ({active, type, message}). Edited live under
        # Admin -> Settings -> Appearance; the frontend shows it when active.
        "system_banner": _yaml_config.get("banner") or {},
        # True only in local/dev-flavored envs. Gates the "Dev Persona Mode"
        # role-override toggle in the UI (defense-in-depth; the real boundary is
        # backend deps.py, which ignores X-Dev-Role-Override outside dev envs).
        "dev_features_enabled": dev_features_allowed(),
    }

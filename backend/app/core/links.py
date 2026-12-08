"""
Configured links to Databricks experiences outside this app.

Set under Admin -> Settings -> Links & Embedded Apps. ``links.genie_one_url`` is
account-level Genie One: the sidebar's Genie One link, and where the assistant
sends people who want to analyze data. Blank by default, which hides the link.
"""
from app.core.config import _yaml_config


def genie_one_url() -> str:
    """The account-level Genie One address with a scheme, or "" when unset."""
    links = _yaml_config.get("links") or {}
    raw = str(links.get("genie_one_url") or "").strip() if isinstance(links, dict) else ""
    if not raw:
        return ""
    return raw if raw.startswith(("http://", "https://")) else f"https://{raw}"


def genie_one_prefill() -> bool:
    """Whether Genie One links may carry the agent's question (on unless set false)."""
    links = _yaml_config.get("links") or {}
    value = links.get("genie_one_prefill", True) if isinstance(links, dict) else True
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off", "")
    return value is not False and value is not None


def genie_one_ask_workspaces() -> list[str]:
    """Workspace names to open "Ask in Genie One" in, most preferred first."""
    links = _yaml_config.get("links") or {}
    raw = links.get("genie_one_ask_workspaces") if isinstance(links, dict) else None
    if isinstance(raw, str):
        raw = raw.split(",")
    return [str(n).strip() for n in (raw or []) if str(n or "").strip()]


def command_center_url() -> str:
    """The Command Center app's base address, or "" when none is configured.

    ``links.command_center_url`` wins; when it's blank, the embedded app with id
    ``command_center`` (Links & Embedded Apps) is used, so an app that's already
    embedded needn't be entered twice. Returned without a trailing slash.
    """
    links = _yaml_config.get("links") or {}
    raw = str(links.get("command_center_url") or "").strip() if isinstance(links, dict) else ""
    if not raw:
        apps = _yaml_config.get("embedded_apps") or []
        if isinstance(apps, list):
            for app in apps:
                if isinstance(app, dict) and str(app.get("id") or "").strip() == "command_center":
                    raw = str(app.get("url") or "").strip()
                    break
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"
    return raw.rstrip("/")

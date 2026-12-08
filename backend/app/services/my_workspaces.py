"""
The Databricks workspaces a person can use, read from the Access Rules.

A workspace counts when one of the person's groups holds a ``workspace`` or
``workspace entitlement`` rule on it. Built-in groups everyone is in
(``RBAC_SYSTEM_GROUPS``) never count, as in ``find_access``. Each workspace's
address comes from the cached account workspace list (synced from
``system.access.workspaces_latest``) or the configured target workspaces, matching names
loosely (case, spaces, hyphens and underscores ignored, and a workspace's URL
subdomain counts as a name). A workspace with no match is still listed, without
links.
"""
import logging
import re
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from app.core.config import settings

logger = logging.getLogger(__name__)

WORKSPACE_SECURABLE_TYPES = ("workspace", "workspace entitlement")
_RULE_LIMIT = 1000


def _fold(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _name_key(value: Any) -> str:
    """A workspace name with case, spaces, hyphens and underscores ignored."""
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _subdomain(url: str) -> str:
    host = urlparse(url).hostname or ""
    return host.split(".", 1)[0]


def user_groups(entitlements: Iterable[str], email: Optional[str]) -> List[str]:
    """The person's groups: their entitlements minus their own email and built-in groups."""
    me = _fold(email)
    system = {_fold(g) for g in (settings.RBAC_SYSTEM_GROUPS or []) if g}
    out: List[str] = []
    for group in entitlements or []:
        folded = _fold(group)
        if folded and folded != me and folded not in system and group not in out:
            out.append(str(group).strip())
    return out


def _normalize_host(raw: Optional[str]) -> str:
    url = (raw or "").strip().rstrip("/")
    if not url:
        return ""
    return url if url.startswith(("http://", "https://")) else f"https://{url}"


def _hosts_by_name(db: Session, counts: Optional[Dict[str, int]] = None) -> Dict[str, str]:
    """Name key -> address. The account workspace list overwrites the target workspaces.

    ``counts``, when given, is filled with how many workspaces each source supplied
    ("targets", "account_list"), so a miss can say which source was missing.
    """
    hosts: Dict[str, str] = {}
    counts = counts if counts is not None else {}
    counts.update(targets=0, account_list=0)

    def add(name: Any, url: Any, *, with_subdomain: bool = False) -> None:
        host = _normalize_host(url)
        if not host:
            return
        if with_subdomain and _name_key(_subdomain(host)):
            hosts[_name_key(_subdomain(host))] = host
        if _name_key(name):
            hosts[_name_key(name)] = host

    try:
        from app.core.workspaces import get_target_workspace_info

        for ws in get_target_workspace_info(enrich=False):
            add(ws.name, ws.host, with_subdomain=True)
            counts["targets"] += 1
    except Exception as e:  # noqa: BLE001 - a missing address only drops the links
        logger.warning("Could not read the target workspaces for workspace links: %s", e)
    try:
        from app.db.workspace_cache import CachedWorkspaceModel

        rows = db.query(CachedWorkspaceModel.workspace_name, CachedWorkspaceModel.workspace_url,
                        CachedWorkspaceModel.status).all()
        # One name can have many rows (each cancelled attempt keeps its own); add running
        # workspaces last so their address is the one kept, never a cancelled one's.
        for name, url, _status in sorted(rows, key=lambda r: (r[2] or "").upper() == "RUNNING"):
            add(name, url, with_subdomain=True)
            counts["account_list"] += 1
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not read the cached workspace list for workspace links: %s", e)
    return hosts


def environment_options() -> Dict[str, Any]:
    """The Access Rules environments for the page's filter, and the production one to start on."""
    options: List[Dict[str, str]] = []
    default = ""
    for env in settings.RBAC_ENVIRONMENTS or []:
        key = str((env or {}).get("key") or "").strip()
        if not key:
            continue
        options.append({"key": key, "label": key.upper()})
        spellings = {_fold(key), *(_fold(a) for a in str(env.get("aliases") or "").split(","))}
        if not default and spellings & {"prd", "prod", "production"}:
            default = key
    return {"environments": options, "default_environment": default}


_PROD_SPELLINGS = {"prd", "prod", "production"}


def _prod_environments() -> set:
    """Every spelling of the production environment: its Access Rules key and aliases, plus the usual ones."""
    out = set(_PROD_SPELLINGS)
    for env in settings.RBAC_ENVIRONMENTS or []:
        spellings = {_fold((env or {}).get("key")), *(_fold(a) for a in str((env or {}).get("aliases") or "").split(","))}
        if spellings & _PROD_SPELLINGS:
            out |= {s for s in spellings if s}
    return out


def _is_prod(workspace: Dict[str, Any], prod: set) -> bool:
    """Production by its Access Rules environment, or by a prd/prod/production word in its name."""
    if any(_fold(e) in prod for e in workspace.get("environments") or []):
        return True
    return bool(set(re.split(r"[^a-z0-9]+", str(workspace.get("name") or "").lower())) & _PROD_SPELLINGS)


def genie_one_ask_workspace(
    workspaces: List[Dict[str, Any]], preferred: Iterable[str],
) -> Optional[Dict[str, Any]]:
    """The workspace whose Genie One "Ask in Genie One" opens, from the person's own workspaces.

    The first ``preferred`` name they can use (names matched loosely), else their first
    production workspace by name, else None. Only workspaces with a known address count.
    """
    usable = [w for w in workspaces if w.get("host")]
    by_key = {_name_key(w["name"]): w for w in usable}
    for name in preferred:
        hit = by_key.get(_name_key(name))
        if hit:
            return hit
    prod = _prod_environments()
    return next((w for w in usable if _is_prod(w, prod)), None)


def workspaces_for(db: Session, groups: List[str]) -> List[Dict[str, Any]]:
    """One entry per workspace a group in ``groups`` holds a rule on, sorted by name."""
    if not groups:
        return []
    from app.services.rbac import ledger

    found: Dict[str, Dict[str, Any]] = {}
    for securable_type in WORKSPACE_SECURABLE_TYPES:
        result = ledger.find_access(
            db, securable_type=securable_type, principals_in=groups, limit=_RULE_LIMIT,
        )
        if result.truncated:
            logger.warning("Workspace list for %d group(s) hit the %d-rule cap", len(groups), _RULE_LIMIT)
        for match in result.matches:
            name = (match.workspace_name or "").strip()
            if not name:
                continue
            entry = found.setdefault(_fold(name), {
                "name": name, "environments": [], "groups": [], "privileges": [],
            })
            for key, values in (
                ("environments", [match.environment] if match.environment else []),
                ("groups", [match.principal_name]),
                ("privileges", match.privileges),
            ):
                for value in values:
                    if value and value not in entry[key]:
                        entry[key].append(value)

    counts: Dict[str, int] = {}
    hosts = _hosts_by_name(db, counts) if found else {}
    out: List[Dict[str, Any]] = []
    for key, entry in sorted(found.items()):
        host = hosts.get(_name_key(entry["name"]), "")
        out.append({
            **entry,
            "is_admin": any(_fold(p) == "admin" for p in entry["privileges"]),
            "host": host,
            "lakehouse_url": host,
            "genie_one_url": f"{host}/one" if host else "",
        })
    missing = [w["name"] for w in out if not w["host"]]
    if missing:
        _log_missing_addresses(missing, hosts, counts)
    return out


def _log_missing_addresses(missing: List[str], hosts: Dict[str, str], counts: Dict[str, int]) -> None:
    """Say why these workspaces have no links: which source of names was empty, or the nearest names."""
    import difflib

    if not counts.get("account_list"):
        why = ("the account workspace list is empty: the data asset sync fills it from "
               "system.access.workspaces_latest, so look for 'Workspace cache not refreshed' in the logs "
               "(usually the sync identity can't read that table)")
    else:
        near = {}
        for name in missing:
            close = difflib.get_close_matches(_name_key(name), list(hosts), n=1, cutoff=0.6)
            if close:
                near[name] = close[0]
        why = ("their names in the access rules match no workspace name"
               + (f"; closest: {', '.join(f'{k} ~ {v}' for k, v in near.items())}" if near else ""))
    logger.info(
        "Workspaces page: no address for %s; %s. Names compared: %d workspace(s) from the account workspace "
        "list, %d target workspace(s).",
        ", ".join(missing), why, counts.get("account_list", 0), counts.get("targets", 0),
        extra={"data": {"missing": missing, **counts}},
    )

"""
The Workspaces page: the Databricks workspaces the caller can use.

Read from the Access Rules for the caller's own groups, so it always describes
the signed-in user and never anyone else.
"""
import logging
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api import deps
from app.core.feature_flags import is_feature_enabled
from app.core.links import genie_one_ask_workspaces, genie_one_prefill, genie_one_url
from app.models.user import User
from app.services import my_workspaces

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/mine")
def list_my_workspaces(
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """The caller's workspaces, each with links to open it and its Genie One.

    ``environments`` and ``default_environment`` drive the page's environment
    filter, which starts on production when one is configured.

    ``access_rules_enabled`` is false when the Access Rules feature is off, and
    ``groups_known`` is false when the caller's groups weren't available, so the
    page can say why the list is empty instead of showing a bare "none".
    """
    base = {"genie_one_url": genie_one_url(), **my_workspaces.environment_options()}
    if not is_feature_enabled("rbac"):
        return {**base, "workspaces": [], "access_rules_enabled": False, "groups_known": True}
    me = (current_user.email or "").strip().lower()
    groups_known = any(str(e or "").strip().lower() not in ("", me) for e in current_user.entitlements or [])
    groups = my_workspaces.user_groups(current_user.entitlements, current_user.email)
    workspaces = my_workspaces.workspaces_for(db, groups)
    logger.info(
        "Listed %d workspace(s) for %s from %d group(s)",
        len(workspaces), current_user.email, len(groups),
    )
    return {
        **base,
        "workspaces": workspaces,
        "access_rules_enabled": True,
        "groups_known": groups_known,
    }


@router.get("/genie-one-ask")
def genie_one_ask_target(
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
) -> Any:
    """Where the chat's "Ask in Genie One" button sends the caller: one workspace's own Genie One.

    Account-level Genie One has no address that asks a question, so the button opens
    the Genie One of a workspace the caller can use: the first of
    ``links.genie_one_ask_workspaces`` they hold, else a production one. ``url`` is
    blank when they have neither (or Access Rules are off); the card then offers Copy only.
    """
    none = {"workspace": "", "url": ""}
    if not genie_one_prefill() or not is_feature_enabled("rbac"):
        return none
    groups = my_workspaces.user_groups(current_user.entitlements, current_user.email)
    picked = my_workspaces.genie_one_ask_workspace(
        my_workspaces.workspaces_for(db, groups), genie_one_ask_workspaces(),
    )
    if not picked:
        return none
    return {"workspace": picked["name"], "url": _with_workspace_id(picked["genie_one_url"], picked["host"])}


def _with_workspace_id(url: str, host: str) -> str:
    """``url`` with ``?o=<workspace id>`` when the cached workspace list knows it, as Genie One's own links have."""
    try:
        from app.services import workspace_cache

        hit = workspace_cache.cached_by_host().get(workspace_cache.normalize_host(host))
    except Exception as e:  # noqa: BLE001 - the address works without it
        logger.debug("No workspace ID for %s's Genie One link: %s", host, e)
        hit = None
    workspace_id = (hit or {}).get("workspace_id")
    return f"{url}?o={workspace_id}" if workspace_id else url

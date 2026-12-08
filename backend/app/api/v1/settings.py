"""Admin runtime-settings API.

Exposes the curated, change-on-the-fly configuration overrides backed by the
``app_settings`` table. Needs ``settings.manage``. See ``core.settings_store`` for the
field spec and how overrides are applied to the live process.
"""
import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.api.deps import require_capability
from app.models.user import User
from app.core import settings_store

logger = logging.getLogger(__name__)

router = APIRouter()


class SettingsUpdate(BaseModel):
    changes: Dict[str, Any]


@router.get("")
@router.get("/")
def get_settings(user: User = Depends(require_capability("settings.manage"))):
    """Return the editable settings spec + current values and read-only fields."""
    return settings_store.get_state()


@router.put("")
@router.put("/")
def update_settings(
    payload: SettingsUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_capability("settings.manage")),
):
    """Apply and persist a batch of setting overrides (takes effect immediately)."""
    if not payload.changes:
        raise HTTPException(status_code=400, detail="No changes provided")
    try:
        return settings_store.set_many(db, payload.changes, updated_by=user.email)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- Service principals ----------------------------------------------------------

class ServicePrincipalCheckIn(BaseModel):
    name: str


@router.get("/service-principals/usage")
def service_principal_usage(user: User = Depends(require_capability("settings.manage"))):
    """Which identity each part of the app runs as, from the saved settings (no secrets are read)."""
    from app.core import service_principals

    return {"rows": service_principals.usage(), "names": service_principals.names()}


@router.get("/service-principals/workspaces")
def assignable_workspaces(user: User = Depends(require_capability("settings.manage"))):
    """The account's workspaces to assign service principals to, from the cached workspace list.

    Reuses the cache the data asset sync fills (``services.workspace_cache``);
    it never queries Databricks. Names, addresses and status only. One entry per
    address: the account list keeps cancelled and failed attempts at a workspace
    under the same address as the one that's running.
    """
    from app.services import workspace_cache

    enabled = workspace_cache.enabled()
    rows, synced_at, error = [], None, ""
    if enabled:
        try:
            rows, synced_at = workspace_cache.read_cached_workspaces()
        except Exception as e:  # noqa: BLE001 - the page still lists assigned workspaces
            logger.warning("Could not read the cached workspace list: %s", e)
            error = "The cached workspace list couldn't be read."
    return {
        "cache_enabled": enabled,
        "synced_at": synced_at.isoformat() if synced_at else None,
        "error": error,
        "workspaces": [
            {
                "workspace_id": r.get("workspace_id"),
                "workspace_name": r.get("workspace_name"),
                "workspace_url": r.get("workspace_url"),
                "status": r.get("status"),
            }
            for r in workspace_cache.one_per_host(rows)
        ],
    }


@router.post("/service-principals/check")
def check_service_principal(
    body: ServicePrincipalCheckIn, user: User = Depends(require_capability("settings.manage")),
):
    """Read a named SP's secrets and sign in as it on the home workspace. Saved settings only."""
    from dataclasses import asdict

    from app.core import service_principals

    if service_principals.get(body.name) is None:
        raise HTTPException(status_code=404, detail=(
            f'There\'s no saved service principal named "{body.name}". Save the list first.'))
    return asdict(service_principals.check(body.name))

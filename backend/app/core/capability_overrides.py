"""Persisted edits to the role/capability grid, applied to ``app.core.capabilities``.

A Super Admin ticks and unticks roles on Settings -> Role Permissions; each capability that then
differs from its in-code default gets a ``role_capability_overrides`` row, and every
save or reset leaves a ``role_capability_changes`` row naming who made it.

The overrides live in memory in ``capabilities`` so a permission check never touches
the database. A save updates the replica that handled it at once; every other replica
re-reads the table when a request arrives and its copy is older than
``REFRESH_SECONDS`` (``refresh_if_stale``, called while the caller is resolved).

Guards (``PermissionChangeError``) keep the grid from locking people out:

* Super Admin always holds everything; its column isn't stored or editable.
* Removing a role from ``roles.manage`` must leave someone who can still manage
  permissions: a group or user mapped to Super Admin or to a role that keeps it.
* Someone who isn't a Super Admin can't take ``roles.manage`` away from themselves.
* Every role that holds ``roles.manage`` must also hold ``roles.view`` (the page
  needs it), and the everyone-signed-in ``User`` role can never hold ``roles.manage``.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Dict, Iterable, List, Optional, Sequence

from sqlalchemy.orm import Session

from app.core import capabilities

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 30.0
MANAGE = "roles.manage"
VIEW = "roles.view"

ACTION_SET = "set"
ACTION_RESET = "reset"

_lock = threading.Lock()
_loaded_at: Optional[float] = None


class PermissionChangeError(ValueError):
    """A grid change that is invalid or would lock people out; the message is for the admin."""


def load(db: Session) -> int:
    """Read every override row and make it live. Never raises; returns how many applied.

    On a failed read the overrides already in memory stay in force.
    """
    from app.db.role_capability import RoleCapabilityOverrideModel

    global _loaded_at
    try:
        rows = db.query(RoleCapabilityOverrideModel).all()
    except Exception as e:  # noqa: BLE001 - table may not exist yet, or the DB blipped
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.warning("Role permission overrides not re-read; keeping the current ones: %s", e)
        _loaded_at = time.monotonic()
        return 0

    mapping: Dict[str, tuple] = {}
    skipped: List[str] = []
    for row in rows:
        if row.capability_id not in capabilities.CAPABILITIES or capabilities.edit_locked_reason(row.capability_id):
            skipped.append(row.capability_id)
            continue
        mapping[row.capability_id] = (list(row.granted or []), list(row.revoked or []))
    clean = capabilities.normalize_overrides(mapping)
    changed = clean != capabilities.current_overrides()
    capabilities.set_overrides(clean)
    _loaded_at = time.monotonic()
    if skipped:
        logger.info(
            "Ignoring role permission overrides for unknown or fixed capabilities",
            extra={"data": {"capability_ids": sorted(skipped)}},
        )
    if changed:
        logger.info(
            "Role permission overrides loaded",
            extra={"data": {"capability_ids": sorted(capabilities.current_overrides())}},
        )
    return len(capabilities.current_overrides())


def refresh_if_stale(db: Session) -> None:
    """Re-read the overrides when this process's copy is older than ``REFRESH_SECONDS``."""
    if _loaded_at is not None and time.monotonic() - _loaded_at < REFRESH_SECONDS:
        return
    if not _lock.acquire(blocking=False):
        return  # another request on this replica is already re-reading
    try:
        load(db)
    finally:
        _lock.release()


def reset_state() -> None:
    """Forget every override and force a re-read on the next request (tests)."""
    global _loaded_at
    capabilities.set_overrides({})
    _loaded_at = None


def _mapped_roles(db: Session, *, without_mapping_id: Optional[int] = None) -> set:
    from app.db.role_mapping import RoleMappingModel

    return {
        capabilities.canonical_role(r.internal_role)
        for r in db.query(RoleMappingModel).all()
        if without_mapping_id is None or r.id != without_mapping_id
    }


def _has_manager(mapped_roles: set, manage_roles: Iterable[str]) -> bool:
    return bool({capabilities.SUPER_ADMIN, *manage_roles} & mapped_roles)


def check_mapping_change(db: Session, mapping_id: int, new_internal_role: Optional[str]) -> None:
    """Refuse to change or delete (``new_internal_role=None``) the last mapping that lets anyone manage roles."""
    manage = capabilities.granted_roles(MANAGE)
    if not _has_manager(_mapped_roles(db), manage):
        return  # nobody could manage before either; don't block repairs
    after = _mapped_roles(db, without_mapping_id=mapping_id)
    if new_internal_role:
        after.add(capabilities.canonical_role(new_internal_role))
    if not _has_manager(after, manage):
        raise PermissionChangeError(
            "This is the last mapping to a role that can manage role mappings (Super Admin or a "
            "role holding 'Manage role mappings'). Map someone else to Super Admin first."
        )


def _validate(db: Session, proposed: Dict[str, List[str]], actor_roles: Sequence[str]) -> None:
    """Raise ``PermissionChangeError`` if the proposed holders would lock people out."""
    def holders(capability_id: str) -> List[str]:
        if capability_id in proposed:
            return proposed[capability_id]
        return capabilities.granted_roles(capability_id)

    manage_after = holders(MANAGE)
    if capabilities.USER in manage_after:
        raise PermissionChangeError(
            "The User role can't manage role mappings: everyone signed in holds it, so anyone "
            "could make themselves a Super Admin."
        )

    view_after = set(holders(VIEW)) | set(capabilities.setting_roles(VIEW))
    missing_view = [r for r in manage_after if r not in view_after]
    if missing_view:
        raise PermissionChangeError(
            f"{', '.join(missing_view)} can manage role mappings, so it must also be able to "
            "view them. Keep 'View role mappings' ticked for it."
        )

    manage_before = capabilities.granted_roles(MANAGE)
    if MANAGE in proposed and set(manage_before) - set(manage_after):
        if not capabilities.is_super_admin(actor_roles):
            had = any(capabilities.has_role(actor_roles, r) for r in manage_before)
            keeps = any(capabilities.has_role(actor_roles, r) for r in manage_after)
            if had and not keeps:
                raise PermissionChangeError(
                    "This would take 'Manage role mappings' away from you. Ask a Super Admin to "
                    "make this change."
                )
        if not _has_manager(_mapped_roles(db), manage_after):
            raise PermissionChangeError(
                "Nobody would be left who can manage permissions: no group or user is mapped to "
                "Super Admin or to a role that keeps 'Manage role mappings'. Map someone to Super "
                "Admin first."
            )


def _apply_changes(
    db: Session,
    changes: Dict[str, Iterable[object]],
    *,
    action: str,
    actor_email: Optional[str],
    actor_roles: Sequence[str],
) -> List[str]:
    from app.db.role_capability import RoleCapabilityChangeModel, RoleCapabilityOverrideModel

    # Work from what's stored, not a copy another replica may have overtaken.
    load(db)

    deltas: Dict[str, tuple] = {}
    proposed: Dict[str, List[str]] = {}
    before: Dict[str, List[str]] = {}
    for capability_id, roles in changes.items():
        if capability_id not in capabilities.CAPABILITIES:
            raise PermissionChangeError(f"Unknown permission '{capability_id}'.")
        try:
            granted, revoked = capabilities.override_delta(capability_id, roles)
        except ValueError as e:
            raise PermissionChangeError(str(e)) from None
        default = capabilities.default_roles(capability_id)
        after = [r for r in capabilities.EDITABLE_ROLES if (r in default and r not in revoked) or r in granted]
        current = capabilities.granted_roles(capability_id)
        stored = capabilities.override_for(capability_id)
        if after == current and (action != ACTION_RESET or stored is None):
            continue
        deltas[capability_id] = (granted, revoked)
        proposed[capability_id] = after
        before[capability_id] = current

    if not deltas:
        return []
    _validate(db, proposed, actor_roles)

    for capability_id, (granted, revoked) in deltas.items():
        row = db.get(RoleCapabilityOverrideModel, capability_id)
        if not granted and not revoked:
            if row is not None:
                db.delete(row)
        elif row is None:
            db.add(RoleCapabilityOverrideModel(
                capability_id=capability_id, granted=list(granted), revoked=list(revoked),
                updated_by=actor_email,
            ))
        else:
            row.granted = list(granted)
            row.revoked = list(revoked)
            row.updated_by = actor_email
        db.add(RoleCapabilityChangeModel(
            capability_id=capability_id, action=action, roles_before=before[capability_id],
            roles_after=proposed[capability_id], changed_by=actor_email,
        ))
    db.commit()
    load(db)

    for capability_id in deltas:
        logger.info(
            "Role permission %s: %s",
            "reset to default" if action == ACTION_RESET else "changed", capability_id,
            extra={"data": {
                "capability_id": capability_id,
                "action": action,
                "roles_before": before[capability_id],
                "roles_after": proposed[capability_id],
                "changed_by": actor_email,
            }},
        )
    return list(deltas)


def save(
    db: Session,
    changes: Dict[str, Iterable[object]],
    *,
    actor_email: Optional[str],
    actor_roles: Sequence[str],
) -> List[str]:
    """Set the roles (besides Super Admin) holding each capability in ``changes``, all or nothing.

    Returns the capability ids that actually changed. Raises ``PermissionChangeError``.
    """
    return _apply_changes(db, changes, action=ACTION_SET, actor_email=actor_email, actor_roles=actor_roles)


def reset(
    db: Session,
    capability_ids: Optional[Iterable[str]] = None,
    *,
    actor_email: Optional[str],
    actor_roles: Sequence[str],
) -> List[str]:
    """Put capabilities (every customised one when ``capability_ids`` is None) back to their defaults."""
    from app.db.role_capability import RoleCapabilityOverrideModel

    if capability_ids is None:
        load(db)
        ids = sorted(set(capabilities.current_overrides()) | {
            r.capability_id for r in db.query(RoleCapabilityOverrideModel).all()
            if r.capability_id in capabilities.CAPABILITIES
            and not capabilities.edit_locked_reason(r.capability_id)
        })
    else:
        ids = list(capability_ids)
    changes = {}
    for capability_id in ids:
        if capability_id not in capabilities.CAPABILITIES:
            raise PermissionChangeError(f"Unknown permission '{capability_id}'.")
        changes[capability_id] = capabilities.default_roles(capability_id)
    return _apply_changes(db, changes, action=ACTION_RESET, actor_email=actor_email, actor_roles=actor_roles)


def recent_changes(db: Session, limit: int = 50) -> List[dict]:
    """The newest grid changes first."""
    from app.db.role_capability import RoleCapabilityChangeModel

    rows = (
        db.query(RoleCapabilityChangeModel)
        .order_by(RoleCapabilityChangeModel.id.desc())
        .limit(limit)
        .all()
    )
    out = []
    for r in rows:
        cap = capabilities.CAPABILITIES.get(r.capability_id)
        out.append({
            "id": r.id,
            "capability_id": r.capability_id,
            "capability_label": cap.label if cap else r.capability_id,
            "action": r.action,
            "roles_before": list(r.roles_before or []),
            "roles_after": list(r.roles_after or []),
            "changed_by": r.changed_by,
            "changed_at": r.changed_at.isoformat() if r.changed_at else None,
        })
    return out

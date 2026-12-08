"""Startup seeding of role mappings: the app owner as Super Admin, and nothing else.

Who the owner is, in order:

1. ``PLATFORM_ADMIN_EMAIL`` when set (an explicit override, e.g. when a CI service
   principal deployed the app and a person should own it);
2. on Databricks Apps, the app's creator (``apps.get(DATABRICKS_APP_NAME).creator``);
3. in local dev, the mock user every unauthenticated local request runs as.

The owner is added once, the first time the app starts with this scheme, and again only
if no Super Admin mapping is left (so a deployment can't be locked out). Every other
mapping is the Super Admins' to manage: one deleted in the UI stays deleted.

That first start also removes the placeholder mappings older versions seeded on every
boot (``LEGACY_SEEDS``), exact matches only. With no owner known it removes nothing, so
nobody loses access before someone else can manage roles.
"""
import logging
import os
from typing import List, Optional

from sqlalchemy.orm import Session

from app.core import capabilities
from app.core.config import settings
from app.db.role_mapping import RoleMappingModel

logger = logging.getLogger(__name__)

# What earlier versions seeded on every start; removed once, then never re-added.
LEGACY_SEEDS = [
    ("srikanth.anumula@databricks.com", "Super Admin"),
    ("admin@example.com", "Super Admin"),
    ("super_admin", "Super Admin"),
    ("platform_admin", "Application Admin"),
    ("platform_admin", "Platform Admin"),
    ("governance_admin", "Governance Admin"),
    ("security_admin", "Security Admin"),
    ("ops_admin", "Ops Admin"),
    ("users", "User"),
]

# Recorded in app_settings once the legacy seeds are gone and the owner was added.
SEED_MARKER_KEY = "_ROLE_MAPPINGS_OWNER_SEEDED"


def _app_creator() -> Optional[str]:
    name = (os.environ.get("DATABRICKS_APP_NAME") or "").strip()
    if not name:
        return None
    try:
        from databricks.sdk import WorkspaceClient

        creator = WorkspaceClient().apps.get(name=name).creator
    except Exception as e:  # noqa: BLE001 - the app's identity may not be allowed to read its own app
        logger.warning("Couldn't read the creator of app %s to make them Super Admin: %s", name, e)
        return None
    return (creator or "").strip() or None


def resolve_app_owner() -> Optional[str]:
    """The identity to make Super Admin, or None when it can't be determined."""
    explicit = (settings.PLATFORM_ADMIN_EMAIL or "").strip()
    if explicit:
        return explicit
    creator = _app_creator()
    if creator:
        return creator
    from app.core.local_identity import is_local_dev

    if is_local_dev():
        return settings.MOCK_USER_EMAIL
    return None


def _is_super_admin(row: RoleMappingModel) -> bool:
    return capabilities.canonical_role(row.internal_role) == capabilities.SUPER_ADMIN


def _ensure_owner(db: Session, owner: str) -> bool:
    exists = db.query(RoleMappingModel).filter(RoleMappingModel.external_role == owner).all()
    if any(_is_super_admin(r) for r in exists):
        return False
    db.add(RoleMappingModel(external_role=owner, internal_role=capabilities.SUPER_ADMIN))
    return True


def _remove_legacy(db: Session, owner: str) -> List[str]:
    removed: List[str] = []
    for external, internal in LEGACY_SEEDS:
        if external.lower() == owner.lower() and capabilities.canonical_role(internal) == capabilities.SUPER_ADMIN:
            continue
        rows = db.query(RoleMappingModel).filter(RoleMappingModel.external_role == external,
                                                 RoleMappingModel.internal_role == internal).all()
        for row in rows:
            db.delete(row)
            removed.append(f"{external} -> {internal}")
    return removed


def _marked(db: Session) -> bool:
    from app.db.app_setting import AppSettingModel

    return db.query(AppSettingModel).filter(AppSettingModel.key == SEED_MARKER_KEY).first() is not None


def _mark(db: Session, owner: str) -> None:
    from app.db.app_setting import AppSettingModel

    db.add(AppSettingModel(key=SEED_MARKER_KEY, value=owner, updated_by="system"))


def init_db(db: Session) -> None:
    """Seed the app owner as Super Admin (see the module docstring). Commits."""
    owner = resolve_app_owner()
    if not _marked(db):
        if owner is None:
            logger.error(
                "Couldn't determine the app owner, so no Super Admin was seeded and the old default role "
                "mappings were left in place. Set PLATFORM_ADMIN_EMAIL to the person who should be Super Admin "
                "and restart."
            )
            return
        removed = _remove_legacy(db, owner)
        added = _ensure_owner(db, owner)
        _mark(db, owner)
        db.commit()
        if removed:
            logger.info("Removed %d placeholder role mapping(s) earlier versions seeded: %s", len(removed),
                        ", ".join(removed))
        logger.info("Role mappings: %s is Super Admin as the app owner%s.", owner,
                    "" if added else " (already mapped)")
        return
    if owner and not any(_is_super_admin(r) for r in db.query(RoleMappingModel).all()):
        _ensure_owner(db, owner)
        db.commit()
        logger.warning("No Super Admin role mapping was left; restored %s as Super Admin (the app owner).", owner)

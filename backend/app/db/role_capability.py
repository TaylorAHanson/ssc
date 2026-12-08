"""Super Admin edits to which roles hold each capability, and the history of those edits.

The in-code registry (``app.core.capabilities``) holds the defaults. A row in
``role_capability_overrides`` records how one capability differs from its default:
the roles added (``granted``) and the roles taken away (``revoked``). Storing the
difference rather than the full list means a role a later release adds to a default
still reaches people, unless an admin removed that very role. A capability back at
its default has no row.

Every save or reset also writes one ``role_capability_changes`` row per capability
it touched, with the holders before and after and who made the change.
"""
from sqlalchemy import JSON, Column, DateTime, Index, Integer, String, func

from app.db.base import Base


class RoleCapabilityOverrideModel(Base):
    __tablename__ = "role_capability_overrides"

    capability_id = Column(String, primary_key=True)
    granted = Column(JSON, nullable=False, default=list)
    revoked = Column(JSON, nullable=False, default=list)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
    updated_by = Column(String, nullable=True)


class RoleCapabilityChangeModel(Base):
    __tablename__ = "role_capability_changes"

    __table_args__ = (Index("ix_role_capability_changes_changed_at", "changed_at"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    capability_id = Column(String, nullable=False)
    # "set" (an edit) or "reset" (back to the default).
    action = Column(String, nullable=False)
    # Holders besides Super Admin, not counting roles a setting adds.
    roles_before = Column(JSON, nullable=False, default=list)
    roles_after = Column(JSON, nullable=False, default=list)
    changed_by = Column(String, nullable=True)
    changed_at = Column(DateTime, server_default=func.now())

"""
Role mapping administration endpoints, plus the role/capability grid.

Anyone with ``roles.view`` reads the grid; ``roles.manage`` (Super Admins by default)
changes which roles hold each capability. Those edits are stored as overrides on top
of the in-code defaults by ``app.core.capability_overrides``.
"""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from typing import Dict, List, Optional
from pydantic import BaseModel, ConfigDict
from app.db.session import get_db
from app.api.deps import get_current_user, require_capability
from app.core import capabilities, capability_overrides
from app.db.role_mapping import RoleMappingModel
from app.models.user import User

router = APIRouter()

class RoleMappingBase(BaseModel):
    external_role: str
    internal_role: str

class RoleMappingCreate(RoleMappingBase):
    pass

class RoleMappingUpdate(RoleMappingBase):
    pass

class RoleMapping(RoleMappingBase):
    id: int
    model_config = ConfigDict(from_attributes=True)


class CurrentUser(User):
    """The caller, with the capability ids their roles hold (drives the UI's nav and routes)."""
    capabilities: List[str] = []


class RoleInfo(BaseModel):
    key: str
    label: str
    description: str
    mapped_identities: List[str]


class SettingRoles(BaseModel):
    key: str
    label: str
    current_roles: List[str]


class CapabilityInfo(BaseModel):
    id: str
    label: str
    description: str
    group: str
    # Roles holding it now (Super Admin first), not counting roles a setting adds.
    roles: List[str]
    # The in-code default, in the same form.
    default_roles: List[str] = []
    customized: bool = False
    # Why the row can't be edited here, or None when it can.
    locked_reason: Optional[str] = None
    also_from_setting: Optional[SettingRoles] = None
    note: Optional[str] = None


class CapabilityChange(BaseModel):
    id: int
    capability_id: str
    capability_label: str
    action: str
    roles_before: List[str]
    roles_after: List[str]
    changed_by: Optional[str] = None
    changed_at: Optional[str] = None


class CapabilityGrid(BaseModel):
    roles: List[RoleInfo]
    groups: List[str]
    capabilities: List[CapabilityInfo]
    can_manage_roles: bool
    # Roles whose column may be ticked (every role but Super Admin).
    editable_roles: List[str] = []
    recent_changes: List[CapabilityChange] = []


class CapabilityChanges(BaseModel):
    """Capability id -> the roles (besides Super Admin) that should hold it."""
    capabilities: Dict[str, List[str]]


class CapabilityReset(BaseModel):
    """Capabilities to put back to their defaults; omit for every customised one."""
    capability_ids: Optional[List[str]] = None


@router.get("/me", response_model=CurrentUser)
async def read_users_me(current_user: User = Depends(get_current_user)):
    """Get current user, their calculated roles and the capabilities those roles hold."""
    return CurrentUser(**current_user.model_dump(), capabilities=current_user.capability_ids())


def _grid(db: Session, current_user: User) -> CapabilityGrid:
    mapped: Dict[str, List[str]] = {label: [] for label in capabilities.ROLE_LABELS}
    for row in db.query(RoleMappingModel).order_by(RoleMappingModel.external_role).all():
        label = capabilities.canonical_role(row.internal_role)
        bucket = mapped.setdefault(label, [])
        if row.external_role not in bucket:
            bucket.append(row.external_role)

    roles = [
        RoleInfo(key=r.key, label=r.label, description=r.description, mapped_identities=mapped.get(r.label, []))
        for r in capabilities.ROLES
    ]
    caps = []
    for cap in capabilities.all_capabilities():
        extra = None
        if cap.also_from_setting:
            extra = SettingRoles(
                key=cap.also_from_setting,
                label=cap.also_from_setting_label or cap.also_from_setting,
                current_roles=capabilities.setting_roles(cap.id),
            )
        current = capabilities.granted_roles(cap.id)
        default = capabilities.default_roles(cap.id)
        caps.append(CapabilityInfo(
            id=cap.id, label=cap.label, description=cap.description, group=cap.group,
            # Super Admin is listed only where it holds the permission: approval steps aren't implicit for it.
            roles=([capabilities.SUPER_ADMIN] if capabilities.super_admin_holds(cap.id) else []) + current,
            default_roles=([capabilities.SUPER_ADMIN] if capabilities.super_admin_holds(cap.id) else []) + default,
            customized=capabilities.override_for(cap.id) is not None,
            locked_reason=capabilities.edit_locked_reason(cap.id),
            also_from_setting=extra, note=cap.note,
        ))
    return CapabilityGrid(
        roles=roles,
        groups=list(capabilities.GROUP_ORDER),
        capabilities=caps,
        can_manage_roles=current_user.can("roles.manage"),
        editable_roles=list(capabilities.EDITABLE_ROLES),
        recent_changes=[CapabilityChange(**c) for c in capability_overrides.recent_changes(db, limit=20)],
    )


@router.get("/capabilities", response_model=CapabilityGrid)
def read_capability_grid(
    current_user: User = Depends(require_capability("roles.view")),
    db: Session = Depends(get_db),
):
    """Every role (with the identities mapped to it) and every capability with the roles that hold it."""
    return _grid(db, current_user)


@router.put("/capabilities", response_model=CapabilityGrid)
def update_capability_roles(
    body: CapabilityChanges,
    current_user: User = Depends(require_capability("roles.manage")),
    db: Session = Depends(get_db),
):
    """Set which roles (besides Super Admin) hold each listed capability. All or nothing."""
    try:
        capability_overrides.save(
            db, body.capabilities, actor_email=current_user.email, actor_roles=current_user.roles,
        )
    except capability_overrides.PermissionChangeError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    return _grid(db, current_user)


@router.post("/capabilities/reset", response_model=CapabilityGrid)
def reset_capability_roles(
    body: CapabilityReset,
    current_user: User = Depends(require_capability("roles.manage")),
    db: Session = Depends(get_db),
):
    """Put the listed capabilities (or every customised one) back to their in-code defaults."""
    try:
        capability_overrides.reset(
            db, body.capability_ids, actor_email=current_user.email, actor_roles=current_user.roles,
        )
    except capability_overrides.PermissionChangeError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    return _grid(db, current_user)


def _guard_mapping_change(db: Session, mapping_id: int, new_internal_role: Optional[str]) -> None:
    try:
        capability_overrides.check_mapping_change(db, mapping_id, new_internal_role)
    except capability_overrides.PermissionChangeError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


def _clean(mapping_in: RoleMappingBase) -> Dict[str, str]:
    external = mapping_in.external_role.strip()
    internal = capabilities.canonical_role(mapping_in.internal_role)
    if not external or not internal:
        raise HTTPException(status_code=422, detail="Both the group or identity and the app role are required.")
    return {"external_role": external, "internal_role": internal}


@router.get("/mapping", response_model=List[RoleMapping], dependencies=[Depends(require_capability("roles.view"))])
def read_role_mappings(
    skip: int = 0, 
    limit: int = 100, 
    db: Session = Depends(get_db)
):
    """List all role mappings."""
    mappings = db.query(RoleMappingModel).offset(skip).limit(limit).all()
    return mappings

@router.post("/mapping", response_model=RoleMapping, dependencies=[Depends(require_capability("roles.manage"))])
def create_role_mapping(
    mapping_in: RoleMappingCreate,
    db: Session = Depends(get_db)
):
    """Create a new role mapping."""
    new_mapping = RoleMappingModel(**_clean(mapping_in))
    db.add(new_mapping)
    db.commit()
    db.refresh(new_mapping)
    return new_mapping

@router.put("/mapping/{mapping_id}", response_model=RoleMapping, dependencies=[Depends(require_capability("roles.manage"))])
def update_role_mapping(
    mapping_id: int,
    mapping_in: RoleMappingUpdate,
    db: Session = Depends(get_db)
):
    """Update an existing role mapping."""
    mapping = db.query(RoleMappingModel).filter(RoleMappingModel.id == mapping_id).first()
    if not mapping:
        raise HTTPException(status_code=404, detail="Role mapping not found")

    cleaned = _clean(mapping_in)
    _guard_mapping_change(db, mapping_id, cleaned["internal_role"])
    mapping.external_role = cleaned["external_role"]
    mapping.internal_role = cleaned["internal_role"]
    
    db.commit()
    db.refresh(mapping)
    return mapping

@router.delete("/mapping/{mapping_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_capability("roles.manage"))])
def delete_role_mapping(
    mapping_id: int,
    db: Session = Depends(get_db)
):
    """Delete a role mapping."""
    mapping = db.query(RoleMappingModel).filter(RoleMappingModel.id == mapping_id).first()
    if not mapping:
        raise HTTPException(status_code=404, detail="Role mapping not found")
    _guard_mapping_change(db, mapping_id, None)
    db.delete(mapping)
    db.commit()

"""
Who is allowed to see, and who to act on, which approval — in one place.

Seeing and acting are separate. Admin roles see every approval of the types they
own (Super Admin sees them all), but only an approval's **designated approvers**
act on it: the person or group its step names, or, when the step names nobody,
the role that owns its type (Application Admins for an Application Admin step or
a manual task). Super Admin is not an implicit approver. It acts on an approval
addressed to someone else only through the break-glass override, which needs the
``APPROVALS_SUPER_ADMIN_BREAK_GLASS`` setting (off by default), and each such
decision is recorded on the request.

This filter used to be written out three times (the approvals API, the
``search_requests`` agent tool (its approver side), and now the user-context builder). The copies
had already drifted: one matched roles via ``User.has_role`` (which normalizes
case and underscores) while the other lowercased a comma-separated string, so a
role spelled ``platform_admin`` resolved in one path and not the other. Callers
now normalize their identity into plain strings and share the rules below.
"""
from typing import Any, Iterable, List, Optional, Sequence

from sqlalchemy import and_, func, or_

from app.core import capabilities
from app.core.config import settings
from app.db import ApprovalModel

# Every approval type a role owns outright (sees in its inbox whoever it's addressed to).
# Super Admin owns them all. The ``platform_admin`` type key is stored in workflow
# JSON and on approval rows and is shown as "Application Admin"; it is not renamed.
ALL_APPROVAL_TYPES = (
    "platform_admin", "manager", "data_owner", "security",
    "security_admin", "governance_admin", "manual_task",
)

ROLE_APPROVAL_TYPES = {
    "super admin": ALL_APPROVAL_TYPES,
    "application admin": ("platform_admin",),
    "governance admin": ("governance_admin",),
    "security admin": ("security", "security_admin"),
}

# ``manual_task`` with nobody on it. A gate that names no approver resolves to none
# at all, so without a role that owns these the row is addressed to nobody, appears
# in nobody's inbox, and the request waits at the gate forever. Application Admins
# see (and may complete) them, as Platform Admins did; Super Admins see every manual
# task via ALL_APPROVAL_TYPES (read-only, unless break-glass is on).
UNASSIGNED_TASK_TYPE = "manual_task"
UNASSIGNED_TASK_CAPABILITY = "approvals.application"

# Who acts on an approval whose step names no approver: the role that owns its type.
# Types not listed here (``manager``, ``data_owner``) have no default approver, so an
# unassigned one waits for its step to be given an approver, or for break-glass.
DEFAULT_APPROVER_CAPABILITY = {
    "platform_admin": "approvals.application",
    UNASSIGNED_TASK_TYPE: "approvals.application",
    "governance_admin": "approvals.governance",
    "security": "approvals.security",
    "security_admin": "approvals.security",
}

BREAK_GLASS_CAPABILITY = "approvals.break_glass"

# How a user may act on an approval (``approval_authority``).
DESIGNATED = "designated"
BREAK_GLASS = "break_glass"


def normalize_role(role: Any) -> str:
    """Fold a role to the canonical lowercase, space-separated form.

    ``Governance Admin``, ``governance_admin`` and ``GOVERNANCE ADMIN`` are the
    same role; they arrive in all three spellings depending on whether the value
    came from ``role_mappings``, an OPA input, or an injected tool kwarg. The old
    name ``Platform Admin`` folds to ``application admin``.
    """
    return capabilities.canonical_role(role).strip().lower().replace("_", " ")


def parse_csv(value: Optional[str]) -> List[str]:
    """Split an injected ``_user_roles`` / ``_user_entitlements`` kwarg.

    The ToolExecutor flattens these to comma-separated strings, while the API
    layer has real lists — this is the adapter for the former.
    """
    if not value:
        return []
    return [part.strip() for part in str(value).split(",") if part.strip()]


def normalize_roles(roles: Optional[Iterable[Any]]) -> List[str]:
    return [normalize_role(r) for r in (roles or []) if normalize_role(r)]


def normalize_group(name: Any) -> str:
    """Fold a Databricks group display name for comparison (trimmed, case-insensitive)."""
    return str(name or "").strip().lower()


def in_group(entitlements: Optional[Iterable[Any]], group: Any) -> bool:
    """Whether ``group`` is among the user's entitlements (email + Databricks groups).

    A gate routes an approval to a group by storing its display name in
    ``assigned_to_role``; this is the membership test for seeing and acting on it.
    """
    wanted = normalize_group(group)
    return bool(wanted) and any(normalize_group(e) == wanted for e in (entitlements or []))


def allowed_approval_types(roles: Optional[Iterable[Any]]) -> List[str]:
    """Approval types the given roles own outright, deduplicated."""
    out: List[str] = []
    for role in normalize_roles(roles):
        for approval_type in ROLE_APPROVAL_TYPES.get(role, ()):
            if approval_type not in out:
                out.append(approval_type)
    return out


def sees_unassigned_tasks(roles: Optional[Iterable[Any]]) -> bool:
    return capabilities.has_capability(roles, UNASSIGNED_TASK_CAPABILITY)


def is_unassigned_task(approval: Any) -> bool:
    return (
        getattr(approval, "approval_type", None) == UNASSIGNED_TASK_TYPE
        and not getattr(approval, "assigned_to_email", None)
        and not getattr(approval, "assigned_to_role", None)
    )


def type_visible(approval: Any, roles: Optional[Iterable[Any]]) -> bool:
    """Whether the roles see ``approval`` by its type alone (not by assignment)."""
    if getattr(approval, "approval_type", None) in allowed_approval_types(roles):
        return True
    return is_unassigned_task(approval) and sees_unassigned_tasks(roles)


def approval_visibility_filter(
    email: Optional[str],
    roles: Optional[Iterable[Any]] = None,
    entitlements: Optional[Sequence[str]] = None,
):
    """SQLAlchemy filter for the approvals one user is entitled to see.

    Visible when the approval is assigned to them, delegated to them, addressed
    to a group they belong to, or of a type their role owns. Apply to a query
    that already joins ``ApprovalModel``.

    Group names match case-insensitively, as ``in_group`` does for acting on the
    approval. The exact-match arm stays because SQLite's ``lower()`` folds ASCII only.
    """
    roles = list(roles or [])
    groups = [str(e) for e in (entitlements or []) if e]
    folded = sorted({normalize_group(g) for g in groups if normalize_group(g)})
    arms = [
        ApprovalModel.assigned_to_email == email,
        ApprovalModel.delegated_to_email == email,
        ApprovalModel.assigned_to_role.in_(groups),
        func.lower(func.trim(ApprovalModel.assigned_to_role)).in_(folded),
        ApprovalModel.approval_type.in_(allowed_approval_types(roles)),
    ]
    if sees_unassigned_tasks(roles):
        arms.append(and_(
            ApprovalModel.approval_type == UNASSIGNED_TASK_TYPE,
            or_(ApprovalModel.assigned_to_email.is_(None), ApprovalModel.assigned_to_email == ""),
            or_(ApprovalModel.assigned_to_role.is_(None), ApprovalModel.assigned_to_role == ""),
        ))
    return or_(*arms)


# --- Acting on an approval -----------------------------------------------------------


def has_assignee(approval: Any) -> bool:
    return bool(
        (getattr(approval, "assigned_to_email", None) or "").strip()
        or (getattr(approval, "assigned_to_role", None) or "").strip()
    )


def is_designated_approver(
    approval: Any,
    *,
    email: Optional[str],
    roles: Optional[Iterable[Any]] = None,
    entitlements: Optional[Iterable[Any]] = None,
) -> bool:
    """Whether the user is one of the approval's designated approvers.

    An approval addressed to a person (``assigned_to_email``) or to a group or role
    (``assigned_to_role``, matched against the user's own roles and Databricks groups)
    goes only to them; Super Admin doesn't stand in for another role here. An approval
    addressed to nobody goes to the role that owns its type
    (``DEFAULT_APPROVER_CAPABILITY``), if there is one.
    """
    if has_assignee(approval):
        assignee_email = (getattr(approval, "assigned_to_email", None) or "").strip().lower()
        if assignee_email and (email or "").strip().lower() == assignee_email:
            return True
        assignee_role = (getattr(approval, "assigned_to_role", None) or "").strip()
        return bool(assignee_role) and (
            capabilities.holds_role_explicitly(roles, assignee_role) or in_group(entitlements, assignee_role)
        )
    capability = DEFAULT_APPROVER_CAPABILITY.get(getattr(approval, "approval_type", None) or "")
    return bool(capability) and capabilities.has_capability(roles, capability)


def break_glass_enabled() -> bool:
    return bool(getattr(settings, "APPROVALS_SUPER_ADMIN_BREAK_GLASS", False))


def may_break_glass(roles: Optional[Iterable[Any]]) -> bool:
    """A Super Admin (``approvals.break_glass``) while the break-glass setting is on."""
    return break_glass_enabled() and capabilities.has_capability(roles, BREAK_GLASS_CAPABILITY)


def approval_authority(
    approval: Any,
    *,
    email: Optional[str],
    roles: Optional[Iterable[Any]] = None,
    entitlements: Optional[Iterable[Any]] = None,
) -> Optional[str]:
    """``DESIGNATED``, ``BREAK_GLASS`` or None: whether, and how, the user may act on ``approval``.

    Being a designated approver wins over break-glass, so a Super Admin who is also the
    assignee isn't recorded as overriding anyone. Self-approval
    (``APPROVALS_DENY_SELF_APPROVAL``) is checked separately and applies to both.
    """
    if is_designated_approver(approval, email=email, roles=roles, entitlements=entitlements):
        return DESIGNATED
    if may_break_glass(roles):
        return BREAK_GLASS
    return None


def designated_label(approval: Any) -> str:
    """Who the approval is addressed to, in words (the break-glass audit record, error messages)."""
    named = (getattr(approval, "assigned_to_email", None) or "").strip() or (
        getattr(approval, "assigned_to_role", None) or ""
    ).strip()
    if named:
        return named
    capability = DEFAULT_APPROVER_CAPABILITY.get(getattr(approval, "approval_type", None) or "")
    holders = capabilities.roles_for(capability) if capability else []
    return ", ".join(f"{r}s" for r in holders) if holders else "nobody"

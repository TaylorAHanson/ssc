"""Chat tools for explaining OmniGuard policy violations to the people they affect.

``explain_policy_violation`` answers "why did OmniGuard stop my app?": it finds
the owner notice (from the email's chat link) or the latest finding for a named
resource, and returns what OmniGuard did, which rules failed, what the policy
says, any exception on file, and the organization's own guidance from the
Context Catalog. Only the resource's owner, whoever its notice was sent to, and
OmniGuard viewers see a resource's details; anyone else gets the policy alone.

``get_governance_policy`` lists the policies OmniGuard enforces, or one policy's
rules, for general questions that aren't about a specific resource.

Both are read-only lookups.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, Iterable, List, Optional

from pydantic import BaseModel, Field

from app.tools.mcp import tool

logger = logging.getLogger(__name__)

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_MAX_GUIDANCE = 4
_GUIDANCE_CHARS = 1200

# What each executed action means to the owner, in words.
_ACTION_WORDS = {
    "automated_stop_and_revoke": (
        "stopped it and restricted its access to workspace administrators (its previous permissions were "
        "recorded so an admin can restore them)"
    ),
    "automated_stop": "stopped its compute; its code, settings and permissions were left unchanged",
    "manual_kill": "an administrator removed or stopped it",
    "manual_stop": "an administrator stopped it",
    "manual_stop_and_revoke": "an administrator stopped it and restricted its access",
    "manual_reinstate": "an administrator restored its permissions",
    "already_enforced": "it was already stopped from an earlier scan, so nothing more was done",
    "warn": "reported the violation; nothing on the resource was changed",
    "warn_circuit_breaker": "reported the violation without stopping it (the per-scan stop limit was reached)",
    "skipped_protected": "left it alone because it is on the protected list",
    "aborted_revalidated": "didn't act, because the violation was gone when it re-checked",
    "aborted_revalidate_inconclusive": "didn't act, because it couldn't confirm the violation when it re-checked",
}


def _roles(value: Any) -> List[str]:
    if isinstance(value, (list, tuple, set)):
        return [str(v) for v in value if v]
    from app.services.approval_scope import parse_csv

    return parse_csv(value)


def _action_words(executed_action: Optional[str]) -> str:
    action = executed_action or ""
    if action in _ACTION_WORDS:
        return _ACTION_WORDS[action]
    if action.startswith("error"):
        return "tried to act but couldn't, so nothing was changed"
    return action.replace("_", " ") or "reported the violation"


def _iso(value: Any) -> Optional[str]:
    return value.isoformat() if hasattr(value, "isoformat") else (str(value) if value else None)


def _organization_guidance(db: Any, queries: Iterable[str]) -> Dict[str, Any]:
    """Context Catalog passages for the policy and for the exception process.

    Run here, not left to the model, so every conversation about a violation is
    grounded in the organization's own guidance when it has any.
    """
    from app.core.feature_flags import is_feature_enabled

    if not is_feature_enabled("context_catalog"):
        return {"consulted": False, "passages": [], "note": "The Context Catalog is turned off here."}
    from app.services.context_catalog_service import ContextCatalogService

    passages: List[Dict[str, Any]] = []
    seen = set()
    for query in queries:
        if not query.strip():
            continue
        try:
            hits = ContextCatalogService.search(db, query, limit=3, track_usage=True)
        except Exception as e:  # noqa: BLE001 - guidance is a bonus; the explanation still stands
            logger.warning("explain_policy_violation: context catalog search failed: %s", e)
            continue
        for hit in hits:
            key = (hit.get("document_id"), (hit.get("content") or "")[:80])
            if key in seen:
                continue
            seen.add(key)
            passages.append({
                "content": (hit.get("content") or "")[:_GUIDANCE_CHARS],
                "domain": hit.get("domain_name"),
                "source_url": hit.get("source_url"),
            })
            if len(passages) >= _MAX_GUIDANCE:
                break
        if len(passages) >= _MAX_GUIDANCE:
            break
    note = (
        "The organization's own guidance on this policy and on exceptions. Ground your explanation in it and "
        "relay it in your own words; don't name documents or the Context Catalog. Link a source_url only if "
        "one is given."
        if passages
        else "No organization guidance matched. Explain from the policy rules alone, and don't invent internal "
             "process; you may call search_context_catalog once with a different angle if the user asks "
             "something the rules don't answer."
    )
    return {"consulted": True, "passages": passages, "note": note}


def _guidance_queries(policy_name: str, rules: List[Dict[str, Any]]) -> List[str]:
    topic = " ".join(r.get("summary") or "" for r in rules[:3])
    return [
        f"{policy_name.replace('_', ' ')} governance policy {topic}".strip(),
        "governance policy exception request allowlist approval",
    ]


def _policy_block(policy_name: str) -> Optional[Dict[str, Any]]:
    from app.services.governance_policies import get_policy

    policy = get_policy(policy_name)
    return policy.to_dict() if policy else None


def _exception_status(db: Any, resource_id: str, workspace: Optional[str]) -> Dict[str, Any]:
    from app.db.allowlist import AllowlistModel

    q = db.query(AllowlistModel).filter(AllowlistModel.resource_id == resource_id)
    if workspace:
        q = q.filter(AllowlistModel.workspace == workspace)
    rows = q.order_by(AllowlistModel.created_at.desc()).limit(5).all()
    if not rows:
        return {"status": "none", "note": "No exception has been requested for this resource."}
    from datetime import datetime

    entries = []
    for r in rows:
        expired = bool(r.expires_at and r.expires_at < datetime.utcnow())
        entries.append({
            "status": "expired" if expired and r.status == "approved" else r.status,
            "expires_at": _iso(r.expires_at),
            "requested_at": _iso(r.created_at),
        })
    return {"status": entries[0]["status"], "entries": entries}


def _latest_finding(db: Any, resource_id: str, workspace: Optional[str], policy: Optional[str],
                    request_id: Optional[str] = None):
    from app.db.sentinel_finding import SentinelFindingModel

    q = db.query(SentinelFindingModel).filter(
        SentinelFindingModel.kind == "violation",
        SentinelFindingModel.resource_id == resource_id,
    )
    if request_id:
        q = q.filter(SentinelFindingModel.request_id == request_id)
    if workspace:
        q = q.filter(SentinelFindingModel.workspace == workspace)
    if policy:
        q = q.filter(SentinelFindingModel.policy == policy)
    return q.order_by(SentinelFindingModel.created_at.desc()).first()


def _failed_rules(data: Dict[str, Any], policy: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_id = {r["id"]: r for r in (policy or {}).get("rules", [])}
    ids = list(data.get("failed_rules") or [])
    if not ids:
        ids = [r.get("id") for r in data.get("rule_results") or [] if not r.get("passed") and r.get("id")]
    out = []
    for rid in ids:
        rule = by_id.get(rid) or {"id": rid, "summary": "", "messages": []}
        out.append({"id": rid, "summary": rule.get("summary", ""), "messages": rule.get("messages", [])})
    return out


def _find_notice(db: Any, notice_id: Optional[str], resource_id: Optional[str], workspace: Optional[str]):
    from app.db.enforcement_audit import EnforcementAuditModel

    if notice_id:
        return db.query(EnforcementAuditModel).filter(EnforcementAuditModel.id == notice_id).first()
    q = db.query(EnforcementAuditModel).filter(
        EnforcementAuditModel.resource_id == resource_id,
        EnforcementAuditModel.executed_action.like("automated_%"),
    )
    if workspace:
        q = q.filter(EnforcementAuditModel.workspace == workspace)
    return q.order_by(EnforcementAuditModel.created_at.desc()).first()


_NEXT_STEP = (
    "Explain in plain words, in this order: what OmniGuard did and when; which rule(s) it failed and what each "
    "requires (rules_failed, then policy); what the user can do now, grounded in organization_guidance when it "
    "has passages. If the user believes this resource should be allowed, offer to start an exception request "
    "(the allowlist_exception workflow) and ask for their justification in their own words; don't file it "
    "without their yes. If exception.status is pending or approved, say so instead of offering a new one. "
    "Never promise an exception will be approved, and never say OmniGuard was wrong unless the facts here show "
    "it (e.g. what_omniguard_did says the violation was gone on re-check)."
)


class ExplainPolicyViolationInput(BaseModel):
    notice_id: Optional[str] = Field(
        default=None,
        description=(
            "The OmniGuard notice reference (a UUID) from the owner's email or the chat link. Pass it whenever "
            "the user's message quotes one."
        ),
    )
    resource_id: Optional[str] = Field(
        default=None,
        description="The resource's name or ID (e.g. an app name) when there's no notice reference.",
    )
    workspace: Optional[str] = Field(
        default=None, description="Optional workspace name, to tell apart resources with the same name.",
    )


@tool(
    name="explain_policy_violation",
    description=(
        "Explain an OmniGuard governance notice or policy violation to the person it affects: what OmniGuard "
        "did to the resource and why, which policy rules it failed, any exception on file, and the "
        "organization's guidance on the policy. Use it for 'why was my app stopped/flagged?' and whenever a "
        "message quotes an OmniGuard notice reference. Look up by notice_id, or by resource_id (+ workspace)."
    ),
    args_schema=ExplainPolicyViolationInput,
    feature_flag="sentinel",
    friendly_label="Looking up the OmniGuard notice...",
    is_lookup=True,
)
def explain_policy_violation(
    notice_id: Optional[str] = None,
    resource_id: Optional[str] = None,
    workspace: Optional[str] = None,
    _user_email: Optional[str] = None,
    _user_roles: Optional[Any] = None,
) -> Dict[str, Any]:
    from app.db.session import get_lakebase_session
    from app.services.omniguard_notice import can_read_notice, resource_label

    notice_id = (notice_id or "").strip() or None
    resource_id = (resource_id or "").strip() or None
    workspace = (workspace or "").strip() or None
    if notice_id and not _UUID_RE.match(notice_id):
        return {"found": False, "note": "That isn't a valid notice reference. Ask for the resource's name instead."}
    if not notice_id and not resource_id:
        return {"found": False, "note": "Ask which resource (and workspace) the user means, or for the notice "
                                        "reference in their email."}

    db = get_lakebase_session()
    try:
        audit = _find_notice(db, notice_id, resource_id, workspace)
        if notice_id and audit is None:
            return {
                "found": False,
                "note": (
                    "No OmniGuard notice has that reference; it may be older than the scan history kept here. "
                    "Ask for the resource's name and workspace and look it up by resource_id. Don't guess why "
                    "it was flagged."
                ),
            }
        rid = audit.resource_id if audit else resource_id
        ws = (audit.workspace if audit else workspace) or None
        policy_name = audit.policy_name if audit else None
        finding = _latest_finding(db, rid, ws, policy_name, audit.request_id if audit else None) \
            or _latest_finding(db, rid, ws, policy_name)
        if audit is None and finding is None:
            return {
                "found": False,
                "note": (
                    f"OmniGuard has no recorded violation or action for '{rid}'"
                    + (f" in {ws}" if ws else "")
                    + ". It may be compliant, named differently, or in a workspace OmniGuard doesn't scan. "
                      "Say so; you can still explain a policy with get_governance_policy."
                ),
            }
        data = dict(finding.data or {}) if finding else {}
        policy_name = policy_name or (finding.policy if finding else None) or data.get("policy") or ""
        owner = (finding.owner if finding else None) or data.get("owner")
        policy = _policy_block(policy_name)

        if not can_read_notice(_user_email, _roles(_user_roles), owner, audit.notified_to if audit else None):
            # Not even the policy: its name says what kind of resource this is, and
            # its rules invite guessing which one was broken.
            return {
                "found": True,
                "restricted": True,
                "note": (
                    "This notice is about a resource the user isn't recorded as owning or as its technical "
                    "contact, so its details are private. Don't reveal or guess which resource it is, what "
                    "kind of resource, its workspace, which policy or rule applied, or why it was flagged, and "
                    "don't list possible causes. Say that the resource's owner, its technical contact or an "
                    "OmniGuard administrator can look it up; the person the notice was emailed to is one of "
                    "them, since notices go only to a resource's owner or technical contact. If you describe "
                    "OmniGuard at all, say only that it checks resources against governance policies and emails "
                    "a resource's owner when it takes action, with no examples of resources, actions or "
                    "policies. If the user then asks about a specific policy by name, use get_governance_policy."
                ),
            }

        executed = audit.executed_action if audit else None
        if audit is None and finding is not None:
            from app.db.enforcement_audit import EnforcementAuditModel

            latest = (
                db.query(EnforcementAuditModel)
                .filter(EnforcementAuditModel.request_id == finding.request_id,
                        EnforcementAuditModel.resource_id == rid)
                .order_by(EnforcementAuditModel.created_at.desc())
                .first()
            )
            executed = latest.executed_action if latest else "warn"
        resource_type = (audit.resource_type if audit else None) or (finding.resource_type if finding else "")
        ws_name = ws or (finding.workspace if finding else None)
        rules_failed = _failed_rules(data, policy)
        result: Dict[str, Any] = {
            "found": True,
            "notice": {
                "notice_id": audit.id if audit else None,
                "acted_at": _iso(audit.created_at) if audit else None,
                "resource": rid,
                "resource_type": resource_label(resource_type),
                "workspace": ws_name,
                "policy": policy_name,
                "severity": (audit.severity if audit else None) or (finding.severity if finding else None),
                "what_omniguard_did": _action_words(executed),
                # The finding's reason, not the audit row's: that one carries the
                # app's previous permission list.
                "reason": data.get("reason") or "",
                "last_flagged_at": _iso(finding.created_at) if finding else None,
                "owner_notified": (audit.notified_to or None) if audit else None,
            },
            "rules_failed": rules_failed,
            "policy": policy,
            "exception": _exception_status(db, rid, ws_name),
            "organization_guidance": _organization_guidance(
                db, _guidance_queries(policy_name, rules_failed or (policy or {}).get("rules", []))
            ),
            "next_step": _NEXT_STEP,
        }
        return result
    finally:
        db.close()


class GetGovernancePolicyInput(BaseModel):
    policy: Optional[str] = Field(
        default=None,
        description=(
            "The policy name (e.g. 'apps', 'jobs', 'compute', 'sql_warehouses'). Leave it out to list every "
            "policy OmniGuard enforces with its rules."
        ),
    )


@tool(
    name="get_governance_policy",
    description=(
        "What OmniGuard's governance policies require. With no policy, lists every policy and its rules; with "
        "one, returns its rules, the message each violation carries, and the organization's guidance on it. "
        "Use for general policy questions; for a specific resource or notice use explain_policy_violation."
    ),
    args_schema=GetGovernancePolicyInput,
    feature_flag="sentinel",
    friendly_label="Reading the governance policy...",
    is_lookup=True,
)
def get_governance_policy(policy: Optional[str] = None) -> Dict[str, Any]:
    from app.services.governance_policies import get_policy, list_policies

    if not (policy or "").strip():
        return {
            "policies": [
                {"policy": p.name, "rules": [{"id": r.id, "summary": r.summary} for r in p.rules]}
                for p in list_policies()
                if p.rules
            ],
            "note": "Pass one policy name to see its rules' messages and the organization's guidance on it.",
        }
    found = get_policy(policy)
    if found is None:
        return {
            "found": False,
            "policies": [p.name for p in list_policies() if p.rules],
            "note": f"There is no policy '{policy}'. Pick one of these names.",
        }
    from app.db.session import get_lakebase_session

    db = get_lakebase_session()
    try:
        body = found.to_dict()
        return {
            "found": True,
            **body,
            "organization_guidance": _organization_guidance(db, _guidance_queries(found.name, body["rules"])),
        }
    finally:
        db.close()

"""
"Claim this data" and "Release claim" on the Discover page (the ``data_claim`` workflow).

In Databricks Discover, ownership lives on domains: a subdomain's business owners
own what is tagged into it. Data that sits directly in a domain (or in no domain,
"Other") has no subdomain, so nobody below the domain owner answers for it.

- **Claim** puts such an asset into a subdomain the claimer owns, by adding that
  subdomain's key-only governed tag to it. A subdomain with no business owner can
  be claimed into too: the claimer then becomes its business owner, set through the
  Domains API (Public Preview). A subdomain someone else owns can't be claimed into.
- **Release** removes a subdomain tag the asset carries itself (not one inherited
  from its schema or catalog), so it falls back to the parent domain. It doesn't
  change the subdomain's owners, which may own other data.

Both are requests: filed from the Discover page (:func:`file_request`, which checks
ownership with the user's groups and records what it found in a filing fact), then
the workflow prepares (:func:`prepare`), waits for the parent domain's business
owners (skipped when the requester is one, or releases their own subdomain), and
records the tag in the metadata desired state (:func:`record`), which the metadata
reconciler applies to Unity Catalog. Nothing the requester typed is trusted after
filing: each step re-reads the request row and the filing fact.
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy.orm import Session

from app.core.exceptions import PermanentError
from app.services.discover_domains import (
    Domain,
    DomainIndex,
    Owner,
    load_domain_index,
)
from app.services.discover_visibility import tag_keys

logger = logging.getLogger(__name__)

WORKFLOW_ID = "data_claim"
FILED_FACT = "data_claim_filed"
PREPARED_FACT = "data_claim_prepared"
PREPARED_CONTEXT_KEY = "data_claim_prepared"
ACTIONS = ("claim", "release")
_DONE_STATUSES = {"completed", "rejected", "failed", "cancelled"}
# Unity Catalog securables the metadata reconciler can tag.
_CLAIMABLE_TYPES = {"MANAGED", "EXTERNAL", "VIEW", "METRIC_VIEW", "MATERIALIZED_VIEW", "STREAMING_TABLE"}
# How many recent claim requests are scanned for one asset's pending claim.
_RECENT_LIMIT = 500


class ClaimError(Exception):
    """A claim or release the API refuses; ``status`` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# --- Who owns what -------------------------------------------------------------------


@dataclass(frozen=True)
class Identity:
    """The user filing a claim: email plus the Databricks groups they're in."""

    email: str
    groups: tuple = ()

    @classmethod
    def from_user(cls, user: Any) -> "Identity":
        email = (getattr(user, "email", None) or "").strip()
        groups = tuple(str(g).strip().lower() for g in (getattr(user, "entitlements", None) or [])
                       if str(g).strip() and str(g).strip().lower() != email.lower())
        return cls(email=email, groups=groups)


def is_owner(identity: Identity, owners: Iterable[Owner]) -> bool:
    """Whether the user is one of these owners: by email, or as a member of an owning group."""
    me = identity.email.lower()
    for o in owners:
        if o.email and o.email.lower() == me:
            return True
        if o.kind == "group" and o.name and o.name.strip().lower() in identity.groups:
            return True
    return False


def _owner_labels(owners: Sequence[Owner]) -> List[str]:
    return [o.name or o.email or str(o.id) for o in owners if o.name or o.email or o.id is not None]


def _all_owners(d: Domain) -> tuple:
    return (*d.business_owner_refs, *d.technical_owner_refs)


def domain_approvers(parent: Optional[Domain]) -> List[str]:
    """Who approves a claim in ``parent``: its business owners, else the fallback group setting."""
    from app.core.config import settings

    out = [a for a in (o.approver for o in (parent.business_owner_refs if parent else ())) if a]
    if out:
        return list(dict.fromkeys(out))
    fallback = (getattr(settings, "DISCOVER_CLAIM_APPROVER_GROUP", "") or "").strip() \
        or (getattr(settings, "METADATA_GOVERNANCE_APPROVER_GROUP", "") or "").strip()
    return [fallback] if fallback else []


# --- What can be done with an asset ----------------------------------------------------


def _is_claimable_type(asset: Any) -> bool:
    return str(getattr(asset, "type", "") or "").upper() in _CLAIMABLE_TYPES and str(asset.id).count(".") == 2


def _target(d: Domain, parent: Domain, identity: Identity) -> dict:
    yours = is_owner(identity, _all_owners(d))
    unowned = not d.business_owner_refs
    why = None if yours or unowned else f"Owned by {', '.join(_owner_labels(d.business_owner_refs))}."
    return {
        "tag_key": d.tag_key,
        "name": d.name,
        "domain": parent.tag_key,
        "domain_label": parent.name,
        "owners": _owner_labels(d.business_owner_refs),
        "yours": yours,
        "unowned": unowned,
        "claimable": yours or unowned,
        "why_not": why,
    }


def _claim_targets(index: DomainIndex, domain_keys: Sequence[str], identity: Identity) -> List[dict]:
    parents = [index.get(k) for k in domain_keys] if domain_keys else index.top_level
    out = []
    for parent in sorted((p for p in parents if p is not None), key=lambda p: p.name.lower()):
        for sub in sorted(index.children(parent.id), key=lambda s: s.name.lower()):
            out.append(_target(sub, parent, identity))
    # Yours first, then ones nobody owns, then the rest (shown, but not selectable).
    out.sort(key=lambda t: (not t["yours"], not t["unowned"]))
    return out


def _requests_for(db: Session, asset_id: str) -> List[Any]:
    from app.db import RequestModel

    rows = (
        db.query(RequestModel)
        .filter(RequestModel.type == WORKFLOW_ID)
        .order_by(RequestModel.created_at.desc())
        .limit(_RECENT_LIMIT)
        .all()
    )
    return [r for r in rows if (r.state_context or {}).get("_asset_id") == asset_id]


def _request_summary(r: Any) -> dict:
    ctx = r.state_context or {}
    return {"request_id": r.id, "action": ctx.get("action"), "subdomain": ctx.get("subdomain"),
            "status": r.status, "requested_by": r.requester_email}


def options(db: Session, asset: Any, user: Any, index: Optional[DomainIndex] = None) -> dict:
    """What the signed-in user can do about this asset's claim, for the Discover page."""
    index = index if index is not None else load_domain_index(db)
    identity = Identity.from_user(user)
    membership = index.for_asset(asset)
    out: Dict[str, Any] = {
        "asset_id": asset.id,
        "action": None,
        "reason": None,
        "domains": [{"tag_key": k, "label": index.get(k).name} for k in membership.domains if index.get(k)],
        "subdomains": [],
        "targets": [],
        "pending": None,
        "awaiting_sync": None,
    }
    recent = _requests_for(db, asset.id)
    open_rows = [r for r in recent if r.status not in _DONE_STATUSES]
    if open_rows:
        out["pending"] = _request_summary(open_rows[0])
    if not _is_claimable_type(asset):
        out["reason"] = "Only tables, views and metric views can be claimed."
        return out
    if not index:
        out["reason"] = ("No Databricks Discover domains have been read yet, so there is no subdomain to claim "
                         "this into. They're read by the data asset sync.")
        return out
    own_keys = tag_keys(getattr(asset, "tags", None))
    if membership.subdomains:
        subs = []
        for key in membership.subdomains:
            sub = index.get(key)
            if sub is None:
                continue
            direct = sub.tag_key.strip().lower() in own_keys
            yours = is_owner(identity, _all_owners(sub))
            subs.append({
                "tag_key": sub.tag_key,
                "name": sub.name,
                "domain": index.parent(sub).tag_key if index.parent(sub) else None,
                "owners": _owner_labels(sub.business_owner_refs),
                "yours": yours,
                "direct": direct,
                "releasable": direct and yours,
                "why_not": None if direct and yours else (
                    "It's in this subdomain through its schema's or catalog's tag, so it's released there."
                    if not direct else "Only the subdomain's owners can release it."),
            })
        out["subdomains"] = subs
        out["action"] = "release"
    else:
        out["targets"] = _claim_targets(index, membership.domains, identity)
        out["action"] = "claim"
        if not out["targets"]:
            out["reason"] = ("This domain has no subdomains yet. Ask its owner to add one in Databricks under "
                             "Discover → Domains.")
    done = next((r for r in recent if r.status == "completed"), None)
    if done is not None and out["pending"] is None:
        ctx = done.state_context or {}
        key = (ctx.get("subdomain") or "").lower()
        in_it = key in {k.lower() for k in membership.subdomains}
        if (ctx.get("action") == "claim" and not in_it) or (ctx.get("action") == "release" and in_it):
            out["awaiting_sync"] = {**_request_summary(done), **_apply_state(db, asset.id)}
    return out


def _apply_state(db: Session, asset_id: str) -> dict:
    """Whether the metadata reconciler has applied the asset's desired tags to Unity Catalog yet.

    ``apply_status`` is pending, applied, failed or skipped (None before its first pass);
    ``apply_error`` is what Unity Catalog said when it refused the change.
    """
    from app.db.metadata import MetadataObjectModel
    from app.services.metadata.types import ObjectKey

    try:
        row = (db.query(MetadataObjectModel)
               .filter(MetadataObjectModel.fqn_key == ObjectKey.parse(asset_id).fqn_key).first())
    except Exception as exc:  # noqa: BLE001 - a status hint; never fail the page for it
        logger.debug("Data claim: couldn't read the apply state of %s: %s", asset_id, exc)
        return {"apply_status": None, "apply_error": None}
    if row is None:
        return {"apply_status": None, "apply_error": None}
    return {"apply_status": row.last_apply_status,
            "apply_error": (row.last_apply_error or None) if row.last_apply_status == "failed" else None}


# --- Filing ----------------------------------------------------------------------------


def _digest(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _filed_payload(ctx: Dict[str, Any]) -> dict:
    return {"asset_id": ctx.get("_asset_id"), "action": ctx.get("action"), "subdomain": ctx.get("subdomain")}


def file_request(db: Session, *, asset: Any, user: Any, action: str, subdomain: str,
                 reason: Optional[str] = None) -> Any:
    """File a claim or release as the signed-in user. Raises :class:`ClaimError` when it can't be."""
    from app.models.request import RequestCreate
    from app.services.request_service import RequestService
    from app.state_machines.facts import add_fact

    if action not in ACTIONS:
        raise ClaimError("Choose claim or release.")
    index = load_domain_index(db)
    opts = options(db, asset, user, index)
    if opts["pending"]:
        raise ClaimError(f"There's already an open claim request for this data ({opts['pending']['request_id']}).",
                         status=409)
    if opts["reason"] and not opts["targets"] and not opts["subdomains"]:
        raise ClaimError(opts["reason"])
    if opts["action"] != action:
        raise ClaimError("This data is already in a subdomain, so it can only be released." if action == "claim"
                         else "This data isn't in a subdomain, so there's no claim to release.", status=409)
    wanted = (subdomain or "").strip().lower()
    identity = Identity.from_user(user)
    sub = index.get(subdomain)
    parent = index.parent(sub) if sub is not None else None
    if action == "claim":
        target = next((t for t in opts["targets"] if t["tag_key"].lower() == wanted), None)
        if target is None:
            raise ClaimError("That subdomain isn't one this data can be claimed into.")
        if not target["claimable"]:
            raise ClaimError(f"You can't claim data into {target['name']}: {target['why_not']} Choose a "
                             "subdomain you own, or one with no owner.", status=403)
        owns_target = target["yours"]
    else:
        held = next((s for s in opts["subdomains"] if s["tag_key"].lower() == wanted), None)
        if held is None:
            raise ClaimError("This data isn't in that subdomain.")
        if not held["releasable"]:
            raise ClaimError(f"You can't release this from {held['name']}: {held['why_not']}", status=403)
        owns_target = True
    owns_parent = parent is not None and is_owner(identity, parent.business_owner_refs)

    name = asset.id
    verb = "Claim data" if action == "claim" else "Release claim"
    metadata = {
        "asset": name,
        "asset_type": asset.type,
        "action": action,
        "subdomain": sub.tag_key,
        "domain": parent.tag_key if parent else None,
        "reason": (reason or "").strip() or None,
        "_asset_id": asset.id,
        "requested_by": getattr(user, "full_name", None) or identity.email,
        "requested_by_email": identity.email,
    }
    try:
        row = RequestService.create_request(db, RequestCreate(
            type=WORKFLOW_ID, title=f"{verb}: {name} → {sub.tag_key}"[:200],
            requester_email=identity.email, metadata=metadata,
        ))
    except ValueError as exc:
        logger.warning("Data claim not filed: %s", exc)
        raise ClaimError("Claiming data isn't set up here yet. Ask an admin to publish the data claim workflow.",
                         status=503) from None
    add_fact(db, row.id, FILED_FACT, {
        "digest": _digest(_filed_payload(metadata)),
        "actor": identity.email,
        "owns_target": owns_target,
        "owns_parent": owns_parent,
    }, actor=identity.email)
    add_fact(db, row.id, "request_submitted", {}, actor=identity.email)
    logger.info("Data claim filed", extra={"data": {"request_id": row.id, "asset": name, "action": action,
                                                     "subdomain": sub.tag_key}})
    return row


# --- Workflow steps ----------------------------------------------------------------------


def _session() -> Session:
    from app.db.session import get_lakebase_session

    return get_lakebase_session()


def _sp_client():
    from app.core.workspaces import get_governance_uc_provider

    return get_governance_uc_provider().client


def _request_row(db: Session, request_id: Optional[str]):
    from app.db import RequestModel

    request = db.get(RequestModel, request_id) if request_id else None
    if request is None:
        raise PermanentError(f"Request {request_id} doesn't exist, so its data claim can't be processed.")
    return request


def _filed(db: Session, request) -> dict:
    from app.state_machines.facts import get_latest_fact

    fact = get_latest_fact(db, request.id, FILED_FACT)
    if fact is None:
        raise PermanentError("This data claim wasn't filed from the catalog page, so it can't be processed. "
                             "Use Claim this data on the asset there.")
    data = fact.event_data or {}
    if data.get("digest") != _digest(_filed_payload(request.state_context or {})) \
            or data.get("actor") != request.requester_email:
        raise PermanentError("This request's claim was edited after it was filed, so it won't be processed. "
                             "File it again from the catalog page.")
    return data


def _live_owners(sub: Domain) -> tuple:
    """The subdomain's business owners as Databricks has them now; the cached ones if that can't be read."""
    from app.services.discover_domains import fetch_domain, owners_from_ids

    try:
        client = _sp_client()
        live = fetch_domain(client, sub.id)
        return owners_from_ids(client, live.get("business_owner_ids") or []), True
    except Exception as exc:  # noqa: BLE001 - fall back to the last sync's view
        logger.warning("Data claim: couldn't read subdomain %s's owners live, using the cached ones: %s",
                       sub.tag_key, exc)
        return sub.business_owner_refs, False


def _ops(asset_id: str, action: str, key: str):
    from app.services.metadata.types import ChangeOp

    if action == "claim":
        return [ChangeOp(op="set_tags", name=asset_id, tags={key: None})]
    return [ChangeOp(op="unset_tags", name=asset_id, keys=[key])]


def _report(*, asset_id: str, action: str, sub: Domain, parent: Optional[Domain], requester: str,
            owners: Sequence[Owner], owner_change: bool, reason: Optional[str], sensitive: Sequence[str],
            metadata_report: str) -> str:
    from app.services.app_code_review.report import safe_code, safe_text

    lines = []
    if action == "claim":
        lines.append(f"{safe_text(requester)} claims {safe_code(asset_id)} for the subdomain "
                     f"{safe_code(sub.tag_key)}.")
        lines.append("")
        lines.append(f"- **What changes:** the key-only tag {safe_code(sub.tag_key)} is added to the asset, so "
                     "Discover shows it in that subdomain and names the subdomain's owners as its owner.")
        if owner_change:
            lines.append(f"- **Ownership:** {safe_code(sub.tag_key)} has no business owner, so approving also "
                         f"makes {safe_text(requester)} its business owner.")
        else:
            lines.append(f"- **Subdomain owners:** {safe_text(', '.join(_owner_labels(owners)) or 'none')}")
    else:
        lines.append(f"{safe_text(requester)} releases {safe_code(asset_id)} from the subdomain "
                     f"{safe_code(sub.tag_key)}.")
        lines.append("")
        lines.append(f"- **What changes:** the tag {safe_code(sub.tag_key)} is removed from the asset, so it goes "
                     f"back to {safe_code(parent.tag_key if parent else 'its domain')} with no subdomain. The "
                     "subdomain's owners don't change.")
    if parent is not None:
        lines.append(f"- **Domain:** {safe_code(parent.tag_key)}")
    if reason:
        lines.append(f"- **Reason given:** {safe_text(reason)}")
    if sensitive:
        lines.append(f"- **Needs governance approval:** {safe_text(' '.join(sensitive))}")
    if metadata_report:
        lines += ["", metadata_report]
    return "\n".join(lines)


def prepare(db: Session, request_id: str) -> Dict[str, Any]:
    """Re-check the filed claim against what's true now and work out who approves it."""
    from app.core.config import settings
    from app.db.data_asset import DataAssetModel
    from app.services.metadata import changes
    from app.services.metadata.errors import MetadataError
    from app.services.metadata.types import Actor, ChangeRequest
    from app.state_machines.facts import add_fact

    request = _request_row(db, request_id)
    filed = _filed(db, request)
    ctx = request.state_context or {}
    action, key, asset_id = ctx.get("action"), ctx.get("subdomain") or "", ctx.get("_asset_id")
    if action not in ACTIONS:
        raise PermanentError("This data claim has no valid action.")
    asset = db.get(DataAssetModel, asset_id) if asset_id else None
    if asset is None:
        raise PermanentError(f"{asset_id} isn't in the catalog any more, so it can't be claimed or released.")
    index = load_domain_index(db)
    sub = index.get(key)
    if sub is None or not sub.is_subdomain:
        raise PermanentError(f"The subdomain {key} no longer exists in Databricks Discover.")
    parent = index.parent(sub)
    membership = index.for_asset(asset)
    if action == "claim":
        if membership.subdomains:
            raise PermanentError(f"{asset_id} is already in the subdomain {membership.subdomains[0]}, so it can't "
                                 "be claimed. Its owners can release it first.")
        if membership.domains and (parent is None or parent.tag_key not in membership.domains):
            raise PermanentError(f"{key} isn't a subdomain of the domain {asset_id} is in.")
    elif sub.tag_key.strip().lower() not in tag_keys(asset.tags):
        raise PermanentError(f"{asset_id} doesn't carry the tag {key} itself any more, so there's nothing to "
                             "release.")

    owners, live = _live_owners(sub) if action == "claim" else (sub.business_owner_refs, False)
    owner_change = action == "claim" and not owners
    if action == "claim" and owners and not filed.get("owns_target"):
        raise PermanentError(f"{key} now has a business owner ({', '.join(_owner_labels(owners))}), so it can only "
                             "be claimed into by its owners.")

    requester = request.requester_email or "unknown"
    try:
        preview = changes.preview(db, ChangeRequest(ops=_ops(asset.id, action, sub.tag_key),
                                                    reason=ctx.get("reason") or ""),
                                  Actor(id=requester, actor_type="user", email=requester))
    except MetadataError as exc:
        raise PermanentError(exc.message) from None
    if preview.blocked:
        denies = [f.message for f in preview.findings if f.severity == "deny"]
        denies += [f.message for d in preview.items for f in d.findings if f.severity == "deny"]
        raise PermanentError("This claim is blocked by a tag policy. "
                             + (" ".join(dict.fromkeys(denies)) or "A metadata policy blocks it."))
    sensitive = list(dict.fromkeys(r for d in preview.items for r in d.decision.sensitive_reasons))

    # The domain owner decides what is placed in their domain. They needn't approve their own claim, nor a
    # subdomain owner releasing their own data.
    if action == "claim":
        approval_needed = not filed.get("owns_parent")
    else:
        approval_needed = not (filed.get("owns_target") or filed.get("owns_parent"))
    approvers = domain_approvers(parent)
    governance_group = (getattr(settings, "METADATA_GOVERNANCE_APPROVER_GROUP", "") or "").strip()
    governance = [governance_group] if governance_group else []

    prepared = {
        "asset_id": asset.id,
        "action": action,
        "subdomain": sub.tag_key,
        "subdomain_id": sub.id,
        "owner_change": owner_change,
        "owners_read_live": live,
        "reason": ctx.get("reason") or "",
    }
    stored = dict(ctx)
    stored[PREPARED_CONTEXT_KEY] = prepared
    request.state_context = stored
    db.commit()
    db.refresh(request)
    add_fact(db, request.id, PREPARED_FACT, {"digest": _digest((request.state_context or {})[PREPARED_CONTEXT_KEY])},
             actor="system")
    logger.info("Data claim prepared", extra={"data": {
        "request_id": request.id, "action": action, "subdomain": sub.tag_key,
        "domain_approval": approval_needed, "owner_change": owner_change, "sensitive": bool(sensitive)}})
    return {
        "nothing_to_change": not preview.items,
        "domain_approval_needed": approval_needed,
        "domain_approvers": approvers,
        "sensitive": bool(sensitive),
        "governance_approvers": governance,
        "owner_change_needed": owner_change,
        "report_title": "Claim data" if action == "claim" else "Release claim",
        "report_markdown": _report(asset_id=asset.id, action=action, sub=sub, parent=parent, requester=requester,
                                   owners=owners, owner_change=owner_change, reason=ctx.get("reason"),
                                   sensitive=sensitive, metadata_report=preview.report_markdown),
    }


def _prepared(db: Session, request) -> dict:
    from app.state_machines.facts import get_latest_fact

    prepared = (request.state_context or {}).get(PREPARED_CONTEXT_KEY)
    if not prepared:
        raise PermanentError("This request has no prepared claim, so there's nothing approved to record.")
    fact = get_latest_fact(db, request.id, PREPARED_FACT)
    if fact is None or (fact.event_data or {}).get("digest") != _digest(prepared):
        raise PermanentError("This request's prepared claim was edited after it was prepared, so it won't be "
                             "recorded. File it again from the catalog page.")
    return prepared


def _approver(db: Session, request_id: str) -> Optional[str]:
    from app.state_machines.facts import get_latest_fact

    fact = get_latest_fact(db, request_id, "approval_received")
    data = (fact.event_data or {}) if fact is not None else {}
    return data.get("approved_by") or data.get("actor")


def record(db: Session, request_id: str) -> Dict[str, Any]:
    """Write the approved tag change into the metadata desired state; the reconciler applies it.

    Written as the app (the approval was this workflow's), with the request id as the
    idempotency key, so a retried step returns the first result rather than writing twice.
    Tag policies are checked again; a change that a policy now blocks fails the request.
    """
    from app.services.metadata import authz, changes, errors
    from app.services.metadata.types import ChangeRequest

    request = _request_row(db, request_id)
    prepared = _prepared(db, request)
    approver = _approver(db, request.id)
    who = request.requester_email or "unknown"
    verb = "Claimed" if prepared["action"] == "claim" else "Released"
    reason = f"{verb} for {prepared['subdomain']} by {who} (request {request.id}"
    reason += f", approved by {approver})" if approver else ")"
    if prepared.get("reason"):
        reason = f"{prepared['reason']} — {reason}"
    ask = ChangeRequest(ops=_ops(prepared["asset_id"], prepared["action"], prepared["subdomain"]), reason=reason,
                        idempotency_key=f"data-claim:{request.id}")
    try:
        result = changes.submit(db, ask, authz.system_actor(), source="system")
    except errors.ChangeBlocked as exc:
        raise PermanentError(f"A tag policy now blocks this claim. {exc.message}") from None
    except errors.MetadataError as exc:
        raise PermanentError(exc.message) from None
    change_set = result.change_set.id if result.change_set else None
    logger.info("Data claim recorded", extra={"data": {"request_id": request.id, "status": result.status,
                                                       "change_set": change_set}})
    if result.status == "noop":
        message = "Nothing to change: the asset already had the subdomain tag it should have."
    else:
        message = (f"{verb} {prepared['asset_id']} ({'into' if prepared['action'] == 'claim' else 'from'} "
                   f"{prepared['subdomain']}). The tag change is saved as change set {change_set}; Unity Catalog "
                   "gets it on the metadata sync's next pass, and the catalog page shows it after the next data "
                   "asset sync.")
    return {"status": result.status, "change_set_id": change_set, "message": message}


def set_owner(db: Session, request_id: str) -> Dict[str, Any]:
    """Make the claimer a business owner of the (unowned) subdomain, through the Domains API.

    Never removes anyone: the requester is added to whatever owners the subdomain has
    now. When the API call fails (the preview is off, or the service principal can't
    manage domains) the result sets ``needs_manual``, so a manual task follows.
    """
    from app.services.discover_domains import fetch_domain, find_user_id, set_business_owners

    request = _request_row(db, request_id)
    prepared = _prepared(db, request)
    if prepared.get("action") != "claim" or not prepared.get("owner_change"):
        return {"needs_manual": False, "message": "No owner change was approved."}
    email = request.requester_email or ""
    try:
        client = _sp_client()
        live = fetch_domain(client, prepared["subdomain_id"])
        user_id = find_user_id(client, email)
        if user_id is None:
            raise LookupError(f"no workspace user has the email {email}")
        current = [int(i) for i in (live.get("business_owner_ids") or [])]
        if user_id in current:
            return {"needs_manual": False, "message": f"{email} is already a business owner of "
                                                      f"{prepared['subdomain']}."}
        set_business_owners(client, prepared["subdomain_id"], live.get("tag_key") or prepared["subdomain"],
                            [*current, user_id])
    except Exception as exc:  # noqa: BLE001 - a person can still make the change by hand
        logger.warning("Data claim: couldn't set %s as owner of %s through the Domains API: %s", email,
                       prepared["subdomain"], exc)
        return {"needs_manual": True,
                "message": (f"Couldn't make {email} a business owner of {prepared['subdomain']} automatically "
                            f"({exc}). A manual task asks an admin to do it in Databricks.")}
    logger.info("Data claim: set subdomain owner", extra={"data": {"request_id": request.id,
                                                                    "subdomain": prepared["subdomain"]}})
    return {"needs_manual": False, "message": f"{email} is now a business owner of {prepared['subdomain']}."}


def prepare_step(request_id: Optional[str]) -> Dict[str, Any]:
    db = _session()
    try:
        return prepare(db, request_id)
    finally:
        db.close()


def record_step(request_id: Optional[str]) -> Dict[str, Any]:
    db = _session()
    try:
        return record(db, request_id)
    finally:
        db.close()


def set_owner_step(request_id: Optional[str]) -> Dict[str, Any]:
    db = _session()
    try:
        return set_owner(db, request_id)
    finally:
        db.close()

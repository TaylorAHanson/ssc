"""The email OmniGuard sends a resource's owner after it acts on the resource.

Owners hear from OmniGuard only when it actually did something (stopped an app,
revoked its access, ...): a "we did a thing" notice. Warnings that change nothing
are left to the governance digest. Every notice:

* goes to the **owner**, resolved in tiers (:func:`resolve_owner_contacts`):
  the resource's creator when that is an email address; otherwise (a service
  principal's application id, a blank, "unknown") whatever the resource's
  technical-contact tag names. The tag key is a setting
  (``SENTINEL_TECHNICAL_CONTACT_TAG``, default ``technical_contact``);
* is sent **from** the OmniGuard sender when one is set
  (``SENTINEL_NOTIFY_FROM``), else the platform's notification sender;
* is rendered from **one admin-editable HTML template** (subject + body) with
  ``{{token}}`` placeholders, and optional ``{{#token}}...{{/token}}`` sections
  that drop out when the token is empty (a deployment without an app URL has no
  chat link to offer);
* links to a chat with the assistant about **this notice**. The link carries
  only the notice id (the enforcement audit row's UUID), never free text, so a
  crafted link can't put words in the user's mouth; the assistant looks the
  notice up with ``explain_policy_violation`` and checks the reader may see it.
"""
from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional
from urllib.parse import urlencode

from app.core.config import settings
from app.core.default_config import DEFAULT_CONFIG

logger = logging.getLogger(__name__)

# The query parameter the chat page reads to open a conversation about a notice.
CHAT_NOTICE_PARAM = "omniguard_notice"

DEFAULT_TECHNICAL_CONTACT_TAG = "technical_contact"

_EMAIL_RE = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")
_SECTION_RE = re.compile(r"\{\{#(\w+)\}\}(.*?)\{\{/\1\}\}", re.DOTALL)

# Workspace entity types whose tags live outside the object (entity tag
# assignments), keyed by OmniGuard resource type. Clusters, jobs, warehouses,
# Lakebase and Genie spaces return their tags during discovery already.
_ENTITY_TAG_TYPES = {
    "app": "apps",
    "dashboard": "dashboards",
    "genie_space": "geniespaces",
    "notebook": "notebooks",
}

_RESOURCE_LABELS = {
    "app": "Databricks App",
    "cluster": "cluster",
    "job": "job",
    "sql_warehouse": "SQL warehouse",
    "dashboard": "dashboard",
    "genie_space": "Genie space",
    "lakebase": "Lakebase instance",
    "notebook": "notebook",
    "volume": "volume",
    "dataset": "dataset",
    "service_principal": "service principal",
}


# The short noun for mid-sentence use ("your app"), where the label differs.
_RESOURCE_NOUNS = {"app": "app", "lakebase": "Lakebase instance"}


def resource_label(resource_type: Optional[str]) -> str:
    """``app`` -> ``Databricks App``; an unknown type reads as itself."""
    key = (resource_type or "").strip().lower()
    return _RESOURCE_LABELS.get(key) or (key.replace("_", " ") if key else "resource")


def resource_noun(resource_type: Optional[str]) -> str:
    """``app`` -> ``app``, ``sql_warehouse`` -> ``SQL warehouse``: for "your <noun>"."""
    key = (resource_type or "").strip().lower()
    return _RESOURCE_NOUNS.get(key) or resource_label(key)


def is_email(value: Any) -> bool:
    return bool(value) and bool(_EMAIL_RE.match(str(value).strip()))


# ---------------------------------------------------------------------------
# Owner resolution
# ---------------------------------------------------------------------------
@dataclass
class OwnerContacts:
    """Who a notice goes to, and how they were found (shown in the audit trail)."""

    recipients: List[str] = field(default_factory=list)
    # "creator" | "technical_contact" | "none"
    source: str = "none"
    detail: str = ""

    @property
    def to(self) -> str:
        return ", ".join(self.recipients)

    def describe(self) -> str:
        """One line for the audit reason: who was told, or why nobody was."""
        if self.recipients and self.source == "technical_contact":
            return f"Owner notice sent to {self.to} (the resource's {technical_contact_tag()} tag)."
        if self.recipients:
            return f"Owner notice sent to {self.to} (the resource's creator)."
        return f"Owner not notified: {self.detail}"


def technical_contact_tag() -> str:
    return (getattr(settings, "SENTINEL_TECHNICAL_CONTACT_TAG", "") or DEFAULT_TECHNICAL_CONTACT_TAG).strip()


def _tag_value(tags: Optional[Mapping[str, Any]], key: str) -> Optional[str]:
    """A tag's value by key, ignoring case. ``None`` when it isn't set."""
    if not isinstance(tags, Mapping):
        return None
    want = key.strip().lower()
    for k, v in tags.items():
        if str(k).strip().lower() == want:
            return "" if v is None else str(v)
    return None


def resolve_owner_contacts(
    creator: Any,
    tags: Optional[Mapping[str, Any]] = None,
    fetch_tags: Optional[Callable[[], Optional[Mapping[str, Any]]]] = None,
) -> OwnerContacts:
    """Tiered owner resolution for an OmniGuard notice.

    1. The creator, when it's an email address (a person).
    2. Otherwise (a service principal's application id, blank or "unknown"), the
       address(es) in the resource's technical-contact tag. ``tags`` are the tags
       discovery saw; ``fetch_tags`` reads them live for resource types whose tags
       aren't on the object (apps), and is only called when it's needed.
    3. Nobody, with the reason, so the audit trail says why no one was told.
    """
    from app.providers.notifications.email import split_recipients

    who = "" if creator is None else str(creator).strip()
    if is_email(who):
        return OwnerContacts([who], "creator")

    key = technical_contact_tag()
    value = _tag_value(tags, key)
    if value is None and fetch_tags is not None:
        try:
            value = _tag_value(fetch_tags(), key)
        except Exception as e:  # noqa: BLE001 - an unreadable tag must not stop enforcement
            logger.warning("OmniGuard notice: could not read the %s tag: %s", key, e)
            value = None

    creator_desc = f"the creator ({who}) is not an email address" if who and who.lower() != "unknown" \
        else "the creator is unknown"
    if value is None:
        return OwnerContacts([], "none", f"{creator_desc} and the resource has no {key} tag.")
    recipients = split_recipients(value)
    if not recipients:
        return OwnerContacts(
            [], "none", f"{creator_desc} and its {key} tag ({value!r}) holds no email address."
        )
    return OwnerContacts(recipients, "technical_contact")


def entity_tag_fetcher(workspace_client: Any, resource_type: Optional[str], resource_id: Optional[str]):
    """A ``fetch_tags`` callable for resources tagged through entity tag assignments.

    ``None`` when the type carries its tags on the object (discovery has them).
    """
    entity_type = _ENTITY_TAG_TYPES.get((resource_type or "").lower())
    if not entity_type or workspace_client is None or not resource_id:
        return None

    def _fetch() -> Dict[str, str]:
        assignments = workspace_client.workspace_entity_tag_assignments.list_tag_assignments(
            entity_type=entity_type, entity_id=str(resource_id)
        )
        return {
            str(getattr(a, "tag_key", "") or ""): str(getattr(a, "tag_value", "") or "")
            for a in assignments
            if getattr(a, "tag_key", None)
        }

    return _fetch


# ---------------------------------------------------------------------------
# Template
# ---------------------------------------------------------------------------
def _portal(app_url: str) -> str:
    return f'<a href="{html.escape(app_url, quote=True)}">Governance portal</a>' if app_url else "Governance portal"


def _migrate_or_exception_steps(app_url: str) -> str:
    return (
        "<p><strong>Next steps</strong></p>"
        "<p><strong>Option 1 (recommended): Migrate to a Command Center widget.</strong> "
        "For governance and cost reasons, we encourage moving this app into Command Center "
        "as a widget. We're building an automated way to handle the migration and will share "
        "details as soon as it's available.</p>"
        "<p><strong>Option 2: Request an exception.</strong> If this app can't be migrated to a "
        f"widget, you'll need to submit an exception request through the {_portal(app_url)}.</p>"
    )


def _approval_steps(app_url: str) -> str:
    return (
        "<p><strong>Next steps</strong></p>"
        f"<p>Request an exception for this app through the {_portal(app_url)}. Once it's approved, you can "
        "start the app again and OmniGuard will leave it running. If you start it before then, it will be "
        "stopped again on the next scan.</p>"
    )


def _generic_steps(app_url: str) -> str:
    return (
        "<p><strong>Next steps</strong></p>"
        "<p>If this resource needs to keep running as it was, request an exception through the "
        f"{_portal(app_url)}.</p>"
    )


@dataclass(frozen=True)
class NoticeKind:
    """What OmniGuard did, in the words each part of the email needs."""

    action_title: str  # completes the subject: "... 'name' <action_title>"
    what_happened: str  # HTML; {resource}, {workspace}, {label} are pre-escaped
    default_reason: str
    next_steps: Callable[[str], str]


NOTICE_KINDS: Dict[str, NoticeKind] = {
    "stop_and_revoke": NoticeKind(
        action_title="stopped due to policy non-compliance",
        what_happened=(
            "Your {label} <strong>{resource}</strong> in workspace <strong>{workspace}</strong> has been "
            "automatically stopped and its permissions restricted by OmniGuard enforcement. Only workspace "
            "administrators currently have access to this app."
        ),
        default_reason="Enterprise policy non-compliance",
        next_steps=_migrate_or_exception_steps,
    ),
    "idle_stop": NoticeKind(
        action_title="stopped due to inactivity",
        what_happened=(
            "Your {label} <strong>{resource}</strong> in workspace <strong>{workspace}</strong> has been "
            "automatically stopped by OmniGuard enforcement because it has been idle. Your access to the app "
            "is unchanged, so you can restart it at any time."
        ),
        default_reason="App idle beyond the allowed threshold",
        next_steps=_migrate_or_exception_steps,
    ),
    "new_app_stop": NoticeKind(
        action_title="stopped: not on the approval list",
        what_happened=(
            "Your {label} <strong>{resource}</strong> in workspace <strong>{workspace}</strong> has been "
            "automatically stopped by OmniGuard enforcement because it is a new app that isn't on the approval "
            "list. Only the app's compute was stopped. Its code, settings and permissions are unchanged."
        ),
        default_reason="New apps must be on the approval list before they run.",
        next_steps=_approval_steps,
    ),
    # Any automated action without wording of its own yet.
    "action": NoticeKind(
        action_title="changed by OmniGuard enforcement",
        what_happened=(
            "OmniGuard enforcement took an automated action on your {label} <strong>{resource}</strong> in "
            "workspace <strong>{workspace}</strong>: {action}."
        ),
        default_reason="Enterprise policy non-compliance",
        next_steps=_generic_steps,
    ),
}

# In-code defaults live with the other notification copy (Admin -> Settings
# can override both); an override saved blank falls back to these.
DEFAULT_SUBJECT: str = DEFAULT_CONFIG["notifications"]["omniguard_notice_subject"]
DEFAULT_BODY: str = DEFAULT_CONFIG["notifications"]["omniguard_notice_body"]

# Every token a template may use, with an example; the Settings page previews with these.
TEMPLATE_TOKENS: Dict[str, str] = {
    "resource_name": "sales-forecast",
    "resource_type": "Databricks App",
    "resource_kind": "app",
    "workspace": "enterprise-prod",
    "policy": "apps",
    "reason": "Apps must not be hosted in enterprise prod unless they are on a centrally managed allowlist.",
    "action_title": "stopped due to policy non-compliance",
    "what_happened": (
        "Your Databricks App <strong>sales-forecast</strong> in workspace <strong>enterprise-prod</strong> has "
        "been automatically stopped and its permissions restricted by OmniGuard enforcement."
    ),
    "next_steps": _migrate_or_exception_steps("https://example.invalid"),
    "chat_link": "https://example.invalid/?omniguard_notice=3f6c2a9e-0000-4000-8000-000000000000",
    "contact": "platform-governance@example.com",
    "why_you": "You're receiving this because you created this app.",
    "notice_id": "3f6c2a9e-0000-4000-8000-000000000000",
    "brand_name": "the platform",
    "app_url": "https://example.invalid",
}


def render_template(template: str, tokens: Mapping[str, str]) -> str:
    """Fill ``{{token}}`` placeholders and resolve ``{{#token}}...{{/token}}`` sections.

    A section is kept (markers removed) when its token is non-empty and dropped
    otherwise. Plain replacement, not ``str.format``: values are human-written and
    may contain braces. Callers escape values for the medium (HTML body vs subject).
    """
    out = _SECTION_RE.sub(lambda m: m.group(2) if (tokens.get(m.group(1)) or "").strip() else "", template or "")
    for key, value in tokens.items():
        out = out.replace("{{" + key + "}}", value)
    return out


def chat_link(notice_id: str) -> str:
    """The link that opens a chat about this notice; blank without an app URL."""
    base = (getattr(settings, "APP_BASE_URL", "") or "").strip().rstrip("/")
    if not base or not notice_id:
        return ""
    return f"{base}/?{urlencode({CHAT_NOTICE_PARAM: notice_id})}"


def _why_you(contacts: OwnerContacts, noun: str) -> str:
    if contacts.source == "technical_contact":
        return f"You're receiving this because this {noun}'s {technical_contact_tag()} tag names you."
    return f"You're receiving this because you created this {noun}."


def render_owner_notice(
    kind: str,
    *,
    resource_id: str,
    resource_type: str,
    workspace: str,
    policy: str,
    reason: str,
    notice_id: str,
    contacts: OwnerContacts,
    executed_action: str = "",
) -> tuple[str, str]:
    """Subject (plain text) and HTML body for one owner notice."""
    spec = NOTICE_KINDS.get(kind) or NOTICE_KINDS["action"]
    app_url = (getattr(settings, "APP_BASE_URL", "") or "").strip()
    label = resource_label(resource_type)
    noun = resource_noun(resource_type)
    raw = {
        "resource_name": resource_id or "unknown",
        "resource_type": label,
        "resource_kind": noun,
        "workspace": workspace or "Databricks",
        "policy": policy or "",
        "reason": (reason or "").strip() or spec.default_reason,
        "action_title": spec.action_title,
        "contact": (getattr(settings, "GOVERNANCE_CONTACT", "") or "").strip(),
        "why_you": _why_you(contacts, noun),
        "notice_id": notice_id,
        "brand_name": settings.BRAND_NAME,
        "app_url": app_url,
        "chat_link": chat_link(notice_id),
    }
    esc = {k: html.escape(v, quote=True) for k, v in raw.items()}
    esc["what_happened"] = spec.what_happened.format(
        label=html.escape(label),
        resource=esc["resource_name"],
        workspace=esc["workspace"],
        action=html.escape(executed_action.replace("_", " ") or "an automated action"),
    )
    esc["next_steps"] = spec.next_steps(app_url)

    subject_tpl = (getattr(settings, "SENTINEL_OWNER_NOTICE_SUBJECT", "") or "").strip() or DEFAULT_SUBJECT
    body_tpl = (getattr(settings, "SENTINEL_OWNER_NOTICE_BODY", "") or "").strip() or DEFAULT_BODY
    # The subject is plain text: no escaping, and no HTML-only tokens.
    subject_tokens = {**raw, "what_happened": "", "next_steps": ""}
    subject = " ".join(render_template(subject_tpl, subject_tokens).split())
    body = render_template(body_tpl, esc)
    return subject, body


def omniguard_sender() -> Optional[str]:
    """The From address for OmniGuard email, or ``None`` for the platform default."""
    return (getattr(settings, "SENTINEL_NOTIFY_FROM", "") or "").strip() or None


async def send_owner_notice(
    kind: str,
    *,
    contacts: OwnerContacts,
    resource_id: str,
    resource_type: str,
    workspace: str,
    policy: str,
    reason: str,
    notice_id: str,
    executed_action: str = "",
) -> Dict[str, Any]:
    """Email the owner. Never raises: enforcement has already happened either way."""
    if not contacts.recipients:
        logger.warning(
            "OmniGuard notice: nobody to tell about %s %s: %s",
            resource_type, resource_id, contacts.detail,
            extra={"data": {"resource_id": resource_id, "notice_id": notice_id, "kind": kind}},
        )
        return {"sent": False, "reason": "no_recipient"}
    subject, body = render_owner_notice(
        kind,
        resource_id=resource_id,
        resource_type=resource_type,
        workspace=workspace,
        policy=policy,
        reason=reason,
        notice_id=notice_id,
        contacts=contacts,
        executed_action=executed_action,
    )
    try:
        from app.providers.notifications.client import NotificationProvider

        await NotificationProvider().send_email(
            to=contacts.to, subject=subject, body=body, is_html=True, from_email=omniguard_sender()
        )
    except Exception as e:  # noqa: BLE001 - a failed email must not undo or fail enforcement
        logger.warning("OmniGuard notice: email to %s about %s failed: %s", contacts.to, resource_id, e)
        return {"sent": False, "reason": "send_failed", "to": contacts.to}
    logger.info(
        "OmniGuard notice sent to %s for %s %s (%s)",
        contacts.to, resource_type, resource_id, kind,
        extra={"data": {"resource_id": resource_id, "notice_id": notice_id, "kind": kind,
                        "owner_source": contacts.source}},
    )
    return {"sent": True, "to": contacts.to, "source": contacts.source}


# ---------------------------------------------------------------------------
# Who may read a notice in chat
# ---------------------------------------------------------------------------
def notice_readers(owner: Any, notified_to: Optional[str]) -> List[str]:
    """Lower-cased addresses recorded as owning or having been told about a resource."""
    from app.providers.notifications.email import split_recipients

    out = [a.lower() for a in split_recipients(notified_to or "")]
    if is_email(owner):
        out.append(str(owner).strip().lower())
    return out


def can_read_notice(email: Optional[str], roles: Iterable[str], owner: Any, notified_to: Optional[str]) -> bool:
    """The resource's owner, whoever the notice went to, and OmniGuard viewers."""
    from app.core.capabilities import has_capability

    if has_capability(list(roles or []), "sentinel.view"):
        return True
    me = (email or "").strip().lower()
    return bool(me) and me in notice_readers(owner, notified_to)

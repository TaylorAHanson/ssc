"""OmniGuard owner notices: who they go to, what they say, and who sends them."""
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import settings
from app.core.default_config import DEFAULT_CONFIG
from app.services import omniguard_notice as notice
from app.services.omniguard_notice import OwnerContacts, resolve_owner_contacts

SP_ID = "5f3c9a27-1b2d-4e8f-9a6b-0c1d2e3f4a5b"


# ---------------------------------------------------------------- owner resolution
def test_creator_email_wins_and_tags_are_not_read():
    fetch = MagicMock()
    got = resolve_owner_contacts("Owner@Example.com", {"technical_contact": "team@example.com"}, fetch)
    assert got.recipients == ["Owner@Example.com"]
    assert got.source == "creator"
    fetch.assert_not_called()


def test_service_principal_creator_falls_back_to_the_tag():
    got = resolve_owner_contacts(SP_ID, {"Technical_Contact": "data-team@example.com"})
    assert got.recipients == ["data-team@example.com"]
    assert got.source == "technical_contact"
    assert "technical_contact tag" in got.describe()


def test_tag_may_hold_several_addresses():
    got = resolve_owner_contacts(SP_ID, {"technical_contact": "a@example.com; b@example.com"})
    assert got.recipients == ["a@example.com", "b@example.com"]


def test_tag_key_is_a_setting():
    with patch.object(settings, "SENTINEL_TECHNICAL_CONTACT_TAG", "owner_email"):
        got = resolve_owner_contacts(SP_ID, {"technical_contact": "x@example.com", "owner_email": "y@example.com"})
    assert got.recipients == ["y@example.com"]


def test_tags_are_fetched_live_only_when_discovery_had_none():
    fetch = MagicMock(return_value={"technical_contact": "live@example.com"})
    got = resolve_owner_contacts(SP_ID, {}, fetch)
    assert got.recipients == ["live@example.com"]
    fetch.assert_called_once()


@pytest.mark.parametrize(
    "creator,tags,fetch,expected",
    [
        (SP_ID, {}, None, "has no technical_contact tag"),
        ("unknown", None, None, "the creator is unknown"),
        (SP_ID, {"technical_contact": "Data Team"}, None, "holds no email address"),
        (SP_ID, None, MagicMock(side_effect=RuntimeError("403")), "has no technical_contact tag"),
    ],
)
def test_nobody_to_tell_says_why(creator, tags, fetch, expected):
    got = resolve_owner_contacts(creator, tags, fetch)
    assert got.recipients == []
    assert expected in got.describe()


def test_entity_tag_fetcher_reads_app_tag_assignments():
    client = MagicMock()
    client.workspace_entity_tag_assignments.list_tag_assignments.return_value = [
        MagicMock(tag_key="technical_contact", tag_value="ops@example.com"),
    ]
    fetch = notice.entity_tag_fetcher(client, "app", "my-app")
    assert fetch() == {"technical_contact": "ops@example.com"}
    client.workspace_entity_tag_assignments.list_tag_assignments.assert_called_once_with(
        entity_type="apps", entity_id="my-app"
    )
    # Clusters, jobs, ... carry their tags on the object, so there's nothing to fetch.
    assert notice.entity_tag_fetcher(client, "cluster", "c-1") is None


# ---------------------------------------------------------------- rendering
def _render(kind="stop_and_revoke", **kw):
    args = dict(
        resource_id="sales-forecast", resource_type="app", workspace="enterprise-prod", policy="apps",
        reason="Not allowed in prod.", notice_id="abc-123",
        contacts=OwnerContacts(["o@example.com"], "creator"),
    )
    args.update(kw)
    return notice.render_owner_notice(kind, **args)


@pytest.mark.parametrize(
    "kind,subject",
    [
        ("stop_and_revoke", "[Governance Alert] Databricks App 'sales-forecast' stopped due to policy non-compliance"),
        ("idle_stop", "[Governance Alert] Databricks App 'sales-forecast' stopped due to inactivity"),
        ("new_app_stop", "[Governance Alert] Databricks App 'sales-forecast' stopped: not on the approval list"),
    ],
)
def test_default_subjects_match_the_emails_owners_already_get(kind, subject):
    with patch.object(settings, "SENTINEL_OWNER_NOTICE_SUBJECT", ""):
        assert _render(kind)[0] == subject


def test_body_links_to_a_chat_about_this_notice():
    with (
        patch.object(settings, "APP_BASE_URL", "https://app.example.com/"),
        patch.object(settings, "SENTINEL_OWNER_NOTICE_BODY", ""),
    ):
        _, body = _render()
    assert 'href="https://app.example.com/?omniguard_notice=abc-123"' in body
    assert "Ask the" in body and "about this notice" in body
    assert "{{" not in body


def test_chat_and_contact_sections_drop_out_when_empty():
    with (
        patch.object(settings, "APP_BASE_URL", ""),
        patch.object(settings, "GOVERNANCE_CONTACT", ""),
        patch.object(settings, "SENTINEL_OWNER_NOTICE_BODY", ""),
    ):
        _, body = _render()
    assert "about this notice" not in body
    assert "Contact" not in body
    assert "{{" not in body


def test_values_are_escaped_in_the_body_but_not_the_subject():
    with patch.object(settings, "SENTINEL_OWNER_NOTICE_BODY", ""):
        subject, body = _render(resource_id="<b>x</b>", reason="a < b & c")
    assert "<b>x</b>" not in body and "&lt;b&gt;x&lt;/b&gt;" in body
    assert "a &lt; b &amp; c" in body
    assert "'<b>x</b>'" in subject


def test_admin_template_is_used_and_blank_falls_back():
    with (
        patch.object(settings, "SENTINEL_OWNER_NOTICE_SUBJECT", "OmniGuard: {{resource_name}} ({{policy}})"),
        patch.object(settings, "SENTINEL_OWNER_NOTICE_BODY", "<p>{{why_you}}</p>{{#contact}}<p>c</p>{{/contact}}"),
        patch.object(settings, "GOVERNANCE_CONTACT", "gov@example.com"),
    ):
        subject, body = _render(contacts=OwnerContacts(["t@example.com"], "technical_contact"))
    assert subject == "OmniGuard: sales-forecast (apps)"
    assert body == "<p>You&#x27;re receiving this because this app&#x27;s technical_contact tag names you.</p><p>c</p>"
    with patch.object(settings, "SENTINEL_OWNER_NOTICE_BODY", "   "):
        assert "<p>Hello,</p>" in _render()[1]


def test_new_app_notice_never_calls_the_app_idle():
    with patch.object(settings, "SENTINEL_OWNER_NOTICE_BODY", ""):
        _, body = _render("new_app_stop", reason="")
    assert "idle" not in body.lower()
    assert "approval list" in body


def test_settings_preview_values_cover_every_token_in_the_default_template():
    import re

    used = set(re.findall(r"\{\{[#/]?(\w+)\}\}", DEFAULT_CONFIG["notifications"]["omniguard_notice_body"]))
    assert used <= set(notice.TEMPLATE_TOKENS)


# ---------------------------------------------------------------- sending
@pytest.mark.asyncio
async def test_notice_is_sent_from_the_omniguard_sender():
    with (
        patch.object(settings, "SENTINEL_NOTIFY_FROM", "omniguard@example.com"),
        patch("app.providers.notifications.client.NotificationProvider.send_email",
              new=AsyncMock(return_value=True)) as send,
    ):
        out = await notice.send_owner_notice(
            "idle_stop", contacts=OwnerContacts(["o@example.com"], "creator"), resource_id="a",
            resource_type="app", workspace="w", policy="apps", reason="", notice_id="n",
        )
    assert out["sent"] is True
    assert send.call_args.kwargs["from_email"] == "omniguard@example.com"
    assert send.call_args.kwargs["to"] == "o@example.com"


@pytest.mark.asyncio
async def test_no_recipient_sends_nothing():
    with patch("app.providers.notifications.client.NotificationProvider.send_email", new=AsyncMock()) as send:
        out = await notice.send_owner_notice(
            "idle_stop", contacts=OwnerContacts([], "none", "x"), resource_id="a", resource_type="app",
            workspace="w", policy="apps", reason="", notice_id="n",
        )
    assert out == {"sent": False, "reason": "no_recipient"}
    send.assert_not_called()


@pytest.mark.asyncio
async def test_provider_honours_a_sender_override_and_keeps_the_default_otherwise():
    from app.providers.notifications.client import NotificationProvider

    with (
        patch.object(settings, "NOTIFICATION_EMAIL_PROVIDER", "ses"),
        patch.object(settings, "NOTIFICATION_EMAIL_SES_SOURCE", "platform@example.com"),
    ):
        provider = NotificationProvider()
        provider._email_provider = MagicMock(send_email=AsyncMock(return_value=True))
        await provider.send_email(to="a@example.com", subject="s", body="b", from_email="og@example.com")
        assert provider._email_provider.send_email.call_args.kwargs["from_email"] == "og@example.com"
        await provider.send_email(to="a@example.com", subject="s", body="b")
        assert provider._email_provider.send_email.call_args.kwargs["from_email"] == "platform@example.com"


# ---------------------------------------------------------------- who may read it
def test_notice_readers():
    assert notice.can_read_notice("o@example.com", [], "O@example.com", None)
    assert notice.can_read_notice("t@example.com", [], SP_ID, "t@example.com, u@example.com")
    assert not notice.can_read_notice("x@example.com", ["User"], SP_ID, "t@example.com")
    assert not notice.can_read_notice(None, [], SP_ID, None)
    assert notice.can_read_notice("x@example.com", ["Governance Admin"], SP_ID, None)


def test_chat_question_wording_matches_the_eval_suite():
    """The web app builds the opening question; the eval suite replays it verbatim."""
    import yaml

    root = Path(__file__).resolve().parents[4]
    ts = (root / "src/lib/omniguardNotice.ts").read_text(encoding="utf-8")
    template = ts.split("return `", 1)[1].split("`;", 1)[0]
    question = template.replace("${ref.toLowerCase()}", "${own_notice}")
    suite = yaml.safe_load(
        (root / "backend/app/agents/eval/cases/policy_violations.yaml").read_text(encoding="utf-8")
    )
    case = next(c for c in suite["cases"] if c["id"] == "pv-notice-link-owner")
    assert " ".join(case["question"].split()) == question
    assert f"'{notice.CHAT_NOTICE_PARAM}'" in ts

"""OmniGuard tells a resource's owner when it acts on it, resolving the owner in tiers."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import settings
from app.db.enforcement_audit import EnforcementAuditModel
from app.services.sentinel_findings import replace_run_findings
import app.workflows.sentinel as sentinel
from tests.unit.workflows.test_sentinel_app_enforcement import _keep_open, _make_request

SP_ID = "5f3c9a27-1b2d-4e8f-9a6b-0c1d2e3f4a5b"


def _idle_violation(resource_id="idle-app", tags=None, owner=SP_ID):
    v = {
        "resource_id": resource_id,
        "resource_type": "app",
        "owner": owner,
        "policy": "apps",
        "severity": "HIGH",
        "action": "STOP",
        "failed_rules": ["app_not_idle"],
        "reason": "1. Apps must be stopped if no one has accessed the app in over 30 days.",
        "workspace": {"name": "dev-ws", "host": "https://dev.databricks.net", "environment": "dev"},
    }
    if tags is not None:
        v["input_context"] = {"resource": {"id": resource_id, "owner": owner, "tags": tags}}
    return v


async def _enforce(db, violations, *, creator=SP_ID, live_tags=None, app_url="https://app.example.com"):
    req = _make_request(db)
    replace_run_findings(db, req.id, checks=[], violations=violations)
    handler = MagicMock()
    handler.workspace_client = MagicMock()
    handler.workspace_client.workspace_entity_tag_assignments.list_tag_assignments.return_value = [
        MagicMock(tag_key=k, tag_value=v) for k, v in (live_tags or {}).items()
    ]
    handler.stop = AsyncMock(return_value={"status": "success", "stopped": True, "creator": creator})
    handler.warn = AsyncMock(return_value=True)
    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", True),
        patch.object(settings, "APP_BASE_URL", app_url),
        patch.object(settings, "SENTINEL_NOTIFY_FROM", "omniguard@example.com"),
        patch.object(settings, "SENTINEL_OWNER_NOTICE_BODY", ""),
        patch.object(sentinel, "_new_workspace_client", return_value=handler.workspace_client),
        patch.object(sentinel, "_handlers_by_type", return_value={"app": handler}),
        patch.object(sentinel, "revalidate_violation", new=AsyncMock(return_value={"still_violates": True})),
        patch("app.providers.notifications.client.NotificationProvider.send_email",
              new=AsyncMock(return_value=True)) as send,
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db)),
    ):
        await sentinel.run_enforcement(db, req)
    audit = db.query(EnforcementAuditModel).filter(EnforcementAuditModel.request_id == req.id).first()
    return send, audit, handler


@pytest.mark.asyncio
async def test_sp_owned_app_notice_goes_to_its_technical_contact(db_session):
    send, audit, handler = await _enforce(
        db_session, [_idle_violation(tags={"technical_contact": "data-team@example.com"})]
    )
    send.assert_called_once()
    kwargs = send.call_args.kwargs
    assert kwargs["to"] == "data-team@example.com"
    assert kwargs["from_email"] == "omniguard@example.com"
    # The chat link names this notice, which is the audit row.
    assert f"omniguard_notice={audit.id}" in kwargs["body"]
    assert "technical_contact tag names you" in kwargs["body"]
    assert audit.notified_to == "data-team@example.com"
    assert "Owner notice sent to data-team@example.com" in audit.reason
    # Discovery had the tags, so nothing was read live.
    handler.workspace_client.workspace_entity_tag_assignments.list_tag_assignments.assert_not_called()


@pytest.mark.asyncio
async def test_app_tags_are_read_live_when_discovery_had_none(db_session):
    send, audit, handler = await _enforce(
        db_session, [_idle_violation()], live_tags={"technical_contact": "live-contact@example.com"}
    )
    assert send.call_args.kwargs["to"] == "live-contact@example.com"
    handler.workspace_client.workspace_entity_tag_assignments.list_tag_assignments.assert_called_once_with(
        entity_type="apps", entity_id="idle-app"
    )
    assert audit.notified_to == "live-contact@example.com"


@pytest.mark.asyncio
async def test_no_owner_and_no_tag_sends_nothing_and_says_so(db_session):
    send, audit, _ = await _enforce(db_session, [_idle_violation()], live_tags={})
    send.assert_not_called()
    assert audit.executed_action == "automated_stop"
    assert audit.notified_to is None
    assert "Owner not notified" in audit.reason and "technical_contact" in audit.reason


@pytest.mark.asyncio
async def test_person_creator_is_told_directly(db_session):
    send, audit, _ = await _enforce(
        db_session,
        [_idle_violation(owner="owner@example.com", tags={"technical_contact": "other@example.com"})],
        creator="owner@example.com",
    )
    assert send.call_args.kwargs["to"] == "owner@example.com"
    assert audit.notified_to == "owner@example.com"


@pytest.mark.asyncio
async def test_a_warning_alone_sends_no_owner_notice(db_session):
    req = _make_request(db_session)
    replace_run_findings(db_session, req.id, checks=[], violations=[_idle_violation(owner="o@example.com")])
    handler = MagicMock(warn=AsyncMock(return_value=True))
    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", False),
        patch.object(sentinel, "_new_workspace_client", return_value=MagicMock()),
        patch.object(sentinel, "_handlers_by_type", return_value={"app": handler}),
        patch("app.providers.notifications.client.NotificationProvider.send_email", new=AsyncMock()) as send,
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
    ):
        await sentinel.run_enforcement(db_session, req)
    handler.warn.assert_called_once()
    send.assert_not_called()


@pytest.mark.asyncio
async def test_governance_digest_uses_the_omniguard_sender(db_session):
    req = _make_request(db_session)
    replace_run_findings(db_session, req.id, checks=[], violations=[_idle_violation(owner="o@example.com")])
    with (
        patch.object(settings, "GOVERNANCE_EMAIL_GROUP", "gov@example.com"),
        patch.object(settings, "SENTINEL_NOTIFY_FROM", "omniguard@example.com"),
        patch.object(sentinel, "_digest_should_emit", return_value=True),
        patch("app.providers.notifications.client.NotificationProvider.send_email",
              new=AsyncMock(return_value=True)) as send,
    ):
        await sentinel.run_notify(db_session, req)
    assert send.called
    assert all(c.kwargs.get("from_email") == "omniguard@example.com" for c in send.call_args_list)

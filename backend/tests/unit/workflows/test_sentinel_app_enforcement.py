import json
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from databricks.sdk.service.apps import (
    App,
    AppAccessControlResponse,
    AppPermissions,
    AppPermissionsDescription,
    ComputeState,
    ComputeStatus,
)

from app.core.config import settings
from app.core.workspaces import WorkspaceConfig
from app.db.enforcement_audit import EnforcementAuditModel
from app.db.request import RequestModel
from app.providers.databricks.handlers.app_handler import (
    AppResourceHandler,
    is_protected_app,
)
from app.services.sentinel_findings import replace_run_findings
import app.workflows.sentinel as sentinel


def _make_request(db, state_context=None):
    req = RequestModel(
        id=f"req-{uuid.uuid4()}",
        type="enforcement_sentinel",
        title="Test Sentinel Run",
        status="processing",
        current_state="processing",
        state_context=state_context or {},
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    db.add(req)
    db.commit()
    return req


def _keep_open(session):
    session.close = lambda: None
    return session


# ---------------------------------------------------------------------------
# 1. Protected App Detection Tests
# ---------------------------------------------------------------------------
def test_is_protected_app_builtins():
    assert is_protected_app("edh-ssc") is True
    assert is_protected_app("edh-ssc-prod") is True
    assert is_protected_app("edh-ssc-local-user") is True
    assert is_protected_app("my-edh-ssc-app") is True
    assert is_protected_app("mcp-server") is True
    assert is_protected_app("mcp-server-dev") is True
    assert is_protected_app("") is True  # Safe default on empty
    assert is_protected_app("rogue-unauthorized-app") is False


def test_is_protected_app_env_and_settings(monkeypatch):
    monkeypatch.setenv("DATABRICKS_APP_NAME", "my-custom-platform")
    assert is_protected_app("my-custom-platform") is True

    with patch.object(settings, "SENTINEL_PROTECTED_APP_NAMES", "critical-dash*,finance-bi"):
        assert is_protected_app("critical-dashboard") is True
        assert is_protected_app("finance-bi") is True
        assert is_protected_app("other-random-app") is False


# ---------------------------------------------------------------------------
# 2. Step Determination and Mode Gating Tests
# ---------------------------------------------------------------------------
def test_determine_intended_step():
    # Apps map KILL to stop_and_revoke
    assert sentinel.determine_intended_step("HIGH", "KILL", "app") == "stop_and_revoke"
    assert sentinel.determine_intended_step("HIGH", "STOP_AND_REVOKE", "app") == "stop_and_revoke"

    # Non-apps map KILL to kill
    assert sentinel.determine_intended_step("HIGH", "KILL", "cluster") == "kill"
    assert sentinel.determine_intended_step("HIGH", "KILL", "job") == "kill"

    # Idle apps map STOP to a non-revoking stop (app-only)
    assert sentinel.determine_intended_step("HIGH", "STOP", "app") == "stop"
    # STOP has no meaning off-apps; a stray STOP falls back to kill (-> warn later)
    assert sentinel.determine_intended_step("HIGH", "STOP", "cluster") == "kill"
    # A MEDIUM STOP is downgraded to warn like other destructive actions
    assert sentinel.determine_intended_step("MEDIUM", "STOP", "app") == "warn"

    # Non-destructive / lower severity actions
    assert sentinel.determine_intended_step("MEDIUM", "KILL", "app") == "warn"
    assert sentinel.determine_intended_step("LOW", "KILL", "app") == "warn"
    assert sentinel.determine_intended_step("HIGH", "WARN", "app") == "warn"


def test_resolve_automated_step_toggle():
    # Toggle OFF (default): apps are downgraded to warn
    with patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", False):
        assert sentinel.resolve_automated_step("HIGH", "KILL", "app") == "warn"
        assert sentinel.resolve_automated_step("HIGH", "STOP", "app") == "warn"
        assert sentinel.resolve_automated_step("HIGH", "KILL", "cluster") == "warn"

    # Toggle ON: apps get stop_and_revoke, while clusters/jobs STAY downgraded to warn!
    with patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", True):
        assert sentinel.resolve_automated_step("HIGH", "KILL", "app") == "stop_and_revoke"
        assert sentinel.resolve_automated_step("HIGH", "STOP_AND_REVOKE", "app") == "stop_and_revoke"
        # Idle apps auto-stop (no revoke) when the toggle is on
        assert sentinel.resolve_automated_step("HIGH", "STOP", "app") == "stop"
        # Non-app resources MUST remain manual-only
        assert sentinel.resolve_automated_step("HIGH", "KILL", "cluster") == "warn"
        assert sentinel.resolve_automated_step("HIGH", "KILL", "job") == "warn"
        assert sentinel.resolve_automated_step("HIGH", "KILL", "sql_warehouse") == "warn"
        # Genie spaces and Lakebase were previously covered by the combined
        # apps_and_genie policy; the app toggle must NEVER auto-enforce them.
        assert sentinel.resolve_automated_step("HIGH", "KILL", "genie_space") == "warn"
        assert sentinel.resolve_automated_step("HIGH", "STOP_AND_REVOKE", "genie_space") == "warn"
        assert sentinel.resolve_automated_step("HIGH", "KILL", "lakebase") == "warn"


# ---------------------------------------------------------------------------
# 3. AppResourceHandler Tests
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_app_handler_stop_and_revoke_protected():
    mock_ws = MagicMock()
    handler = AppResourceHandler(mock_ws)

    res = await handler.stop_and_revoke("edh-ssc-prod")
    assert res["status"] == "skipped_protected"
    assert res["stopped"] is False
    mock_ws.apps.stop.assert_not_called()
    mock_ws.apps.set_permissions.assert_not_called()


@pytest.mark.asyncio
async def test_app_handler_stop_and_revoke_success():
    mock_ws = MagicMock()
    mock_app = MagicMock(spec=App)
    mock_app.name = "rogue-app"
    mock_app.creator = "rogue-owner@company.com"
    mock_app.compute_status = MagicMock(spec=ComputeStatus)
    mock_app.compute_status.state = ComputeState.ACTIVE

    mock_perms = MagicMock(spec=AppPermissions)
    mock_perms.access_control_list = [
        MagicMock(as_dict=lambda: {"user_name": "rogue-owner@company.com", "permission_level": "CAN_MANAGE"}),
        MagicMock(as_dict=lambda: {"group_name": "users", "permission_level": "CAN_USE"}),
    ]

    mock_ws.apps.get.return_value = mock_app
    mock_ws.apps.get_permissions.return_value = mock_perms
    mock_ws.config.client_id = "test-sp-client-id"

    handler = AppResourceHandler(mock_ws)
    res = await handler.stop_and_revoke("rogue-app")

    assert res["status"] == "success"
    assert res["already_enforced"] is False
    assert res["stopped"] is True
    assert res["permissions_revoked"] is True
    assert res["creator"] == "rogue-owner@company.com"
    assert len(res["previous_acl"]) == 2

    # Verify stop was called
    mock_ws.apps.stop.assert_called_once_with(name="rogue-app")

    # Verify permissions were locked down to admins group + SP
    mock_ws.apps.set_permissions.assert_called_once()
    call_args = mock_ws.apps.set_permissions.call_args
    assert call_args.kwargs["app_name"] == "rogue-app"
    new_acl = call_args.kwargs["access_control_list"]
    assert any(req.group_name == "admins" for req in new_acl)
    assert any(req.service_principal_name == "test-sp-client-id" for req in new_acl)
    # Ensure rogue owner is stripped from new ACL
    assert not any(req.user_name == "rogue-owner@company.com" for req in new_acl)


@pytest.mark.asyncio
async def test_app_handler_stop_without_revoke():
    """handler.stop() stops the app but must NOT touch its ACLs (no revoke)."""
    mock_ws = MagicMock()
    mock_app = MagicMock(spec=App)
    mock_app.name = "idle-app"
    mock_app.creator = "owner@company.com"
    mock_app.compute_status = MagicMock(spec=ComputeStatus)
    mock_app.compute_status.state = ComputeState.ACTIVE
    mock_ws.apps.get.return_value = mock_app

    handler = AppResourceHandler(mock_ws)
    res = await handler.stop("idle-app")

    assert res["status"] == "success"
    assert res["already_enforced"] is False
    assert res["stopped"] is True
    assert res["permissions_revoked"] is False
    assert res["creator"] == "owner@company.com"
    mock_ws.apps.stop.assert_called_once_with(name="idle-app")
    # Crucially, ACLs are left intact.
    mock_ws.apps.set_permissions.assert_not_called()
    mock_ws.apps.get_permissions.assert_not_called()


@pytest.mark.asyncio
async def test_app_handler_stop_protected():
    mock_ws = MagicMock()
    handler = AppResourceHandler(mock_ws)

    res = await handler.stop("edh-ssc-prod")
    assert res["status"] == "skipped_protected"
    assert res["stopped"] is False
    mock_ws.apps.stop.assert_not_called()
    mock_ws.apps.set_permissions.assert_not_called()


@pytest.mark.asyncio
async def test_app_handler_stop_already_stopped_is_noop():
    """An idle app that is already stopped is a no-op: already_enforced=True and
    the stop API is not called again (so the caller can skip email + breaker)."""
    mock_ws = MagicMock()
    mock_app = MagicMock(spec=App)
    mock_app.name = "idle-app"
    mock_app.creator = "owner@company.com"
    mock_app.compute_status = MagicMock(spec=ComputeStatus)
    mock_app.compute_status.state = ComputeState.STOPPED
    mock_ws.apps.get.return_value = mock_app

    handler = AppResourceHandler(mock_ws)
    res = await handler.stop("idle-app")

    assert res["status"] == "success"
    assert res["already_enforced"] is True
    mock_ws.apps.stop.assert_not_called()
    mock_ws.apps.set_permissions.assert_not_called()


@pytest.mark.asyncio
async def test_app_handler_stop_and_revoke_already_enforced_is_noop():
    """Already stopped AND already locked to admins-only -> stop_and_revoke is a
    pure no-op: no stop call and no permission write."""
    mock_ws = MagicMock()
    mock_app = MagicMock(spec=App)
    mock_app.name = "rogue-app"
    mock_app.creator = "owner@company.com"
    mock_app.compute_status = MagicMock(spec=ComputeStatus)
    mock_app.compute_status.state = ComputeState.STOPPED

    mock_perms = MagicMock(spec=AppPermissions)
    mock_perms.access_control_list = [
        MagicMock(as_dict=lambda: {"group_name": "admins", "permission_level": "CAN_MANAGE"}),
        MagicMock(as_dict=lambda: {"service_principal_name": "sp-123", "permission_level": "CAN_MANAGE"}),
    ]
    mock_ws.apps.get.return_value = mock_app
    mock_ws.apps.get_permissions.return_value = mock_perms

    handler = AppResourceHandler(mock_ws)
    res = await handler.stop_and_revoke("rogue-app")

    assert res["status"] == "success"
    assert res["already_enforced"] is True
    mock_ws.apps.stop.assert_not_called()
    mock_ws.apps.set_permissions.assert_not_called()


@pytest.mark.asyncio
async def test_app_handler_stop_and_revoke_relocks_when_acl_reopened():
    """Stopped but ACL reopened (a user regained access) -> NOT a no-op: the ACL
    is re-locked (already_enforced=False, set_permissions called)."""
    mock_ws = MagicMock()
    mock_app = MagicMock(spec=App)
    mock_app.name = "rogue-app"
    mock_app.creator = "owner@company.com"
    mock_app.compute_status = MagicMock(spec=ComputeStatus)
    mock_app.compute_status.state = ComputeState.STOPPED

    mock_perms = MagicMock(spec=AppPermissions)
    mock_perms.access_control_list = [
        MagicMock(as_dict=lambda: {"user_name": "someone@company.com", "permission_level": "CAN_MANAGE"}),
    ]
    mock_ws.apps.get.return_value = mock_app
    mock_ws.apps.get_permissions.return_value = mock_perms
    mock_ws.config.client_id = "sp-abc"

    handler = AppResourceHandler(mock_ws)
    res = await handler.stop_and_revoke("rogue-app")

    assert res["status"] == "success"
    assert res["already_enforced"] is False
    mock_ws.apps.stop.assert_not_called()  # already stopped, no stop needed
    mock_ws.apps.set_permissions.assert_called_once()  # but ACL is re-locked


@pytest.mark.asyncio
async def test_app_handler_reinstate_permissions():
    mock_ws = MagicMock()
    handler = AppResourceHandler(mock_ws)

    original_acl = [
        {"user_name": "reinstated-owner@company.com", "permission_level": "CAN_MANAGE"},
        {"group_name": "analysts", "permission_level": "CAN_USE"},
    ]

    ok = await handler.reinstate_permissions("rogue-app", original_acl=original_acl)
    assert ok is True

    mock_ws.apps.set_permissions.assert_called_once()
    reinstated_acl = mock_ws.apps.set_permissions.call_args.kwargs["access_control_list"]
    assert any(req.user_name == "reinstated-owner@company.com" for req in reinstated_acl)
    assert any(req.group_name == "admins" for req in reinstated_acl)


# ---------------------------------------------------------------------------
# 4. End-to-End Sentinel Enforcement Workflow Tests
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_sentinel_run_enforcement_app_auto_stopped(db_session):
    req = _make_request(db_session)

    # Insert findings into DB
    replace_run_findings(
        db_session,
        req.id,
        checks=[],
        violations=[
            {
                "rule_id": "no_apps_enterprise_prod",
                "resource_id": "unauthorized-prod-app",
                "resource_type": "app",
                "policy": "apps",
                "severity": "HIGH",
                "action": "KILL",
                "reason": "App not permitted in prod enterprise workspace without allowlist.",
                "workspace": {"name": "prod-ws", "host": "https://prod.databricks.net", "environment": "prod"},
            }
        ],
    )

    mock_handler = MagicMock()
    mock_handler.workspace_client = MagicMock()
    mock_handler.stop_and_revoke = AsyncMock(return_value={
        "status": "success",
        "stopped": True,
        "permissions_revoked": True,
        "previous_acl": [{"user_name": "app-owner@databricks.com", "permission_level": "CAN_MANAGE"}],
        "creator": "app-owner@databricks.com",
    })

    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", True),
        patch.object(sentinel, "_new_workspace_client", return_value=mock_handler.workspace_client),
        patch.object(sentinel, "_handlers_by_type", return_value={"app": mock_handler}),
        patch.object(sentinel, "revalidate_violation", new=AsyncMock(return_value={"still_violates": True})),
        patch("app.providers.notifications.client.NotificationProvider.send_email", new=AsyncMock(return_value=True)) as mock_email,
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
    ):
        result = await sentinel.run_enforcement(db_session, req)

    assert result["enforced"] is True
    assert result["apps_auto_stopped"] == 1
    mock_handler.stop_and_revoke.assert_called_once_with("unauthorized-prod-app")
    mock_email.assert_called_once()
    assert "app-owner@databricks.com" in mock_email.call_args.kwargs["to"]

    # Verify audit row was persisted with previous ACL snapshot
    audit_row = db_session.query(EnforcementAuditModel).filter(
        EnforcementAuditModel.request_id == req.id,
        EnforcementAuditModel.resource_id == "unauthorized-prod-app",
    ).first()
    assert audit_row is not None
    assert audit_row.executed_action == "automated_stop_and_revoke"
    assert "Previous ACL snapshot:" in audit_row.reason


@pytest.mark.asyncio
async def test_sentinel_run_enforcement_idle_app_auto_stopped_without_revoke(db_session):
    """An idle-app violation (action STOP) auto-stops the app but does NOT revoke:
    handler.stop is called (not stop_and_revoke) and the audit records automated_stop."""
    req = _make_request(db_session)

    replace_run_findings(
        db_session,
        req.id,
        checks=[],
        violations=[
            {
                "rule_id": "app_not_idle",
                "resource_id": "idle-domain-app",
                "resource_type": "app",
                "policy": "apps",
                "severity": "HIGH",
                "action": "STOP",
                "reason": "Apps must be stopped if no one has accessed the app in over 30 days.",
                "workspace": {"name": "domain-ws", "host": "https://domain.databricks.net", "environment": "dev"},
            }
        ],
    )

    mock_handler = MagicMock()
    mock_handler.workspace_client = MagicMock()
    mock_handler.stop = AsyncMock(return_value={
        "status": "success",
        "stopped": True,
        "permissions_revoked": False,
        "creator": "idle-owner@databricks.com",
    })
    mock_handler.stop_and_revoke = AsyncMock()

    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", True),
        patch.object(sentinel, "_new_workspace_client", return_value=mock_handler.workspace_client),
        patch.object(sentinel, "_handlers_by_type", return_value={"app": mock_handler}),
        patch.object(sentinel, "revalidate_violation", new=AsyncMock(return_value={"still_violates": True})),
        patch("app.providers.notifications.client.NotificationProvider.send_email", new=AsyncMock(return_value=True)) as mock_email,
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
    ):
        result = await sentinel.run_enforcement(db_session, req)

    assert result["apps_auto_stopped"] == 1
    mock_handler.stop.assert_called_once_with("idle-domain-app")
    # The idle path must NEVER revoke access.
    mock_handler.stop_and_revoke.assert_not_called()
    mock_email.assert_called_once()

    audit_row = db_session.query(EnforcementAuditModel).filter(
        EnforcementAuditModel.request_id == req.id,
        EnforcementAuditModel.resource_id == "idle-domain-app",
    ).first()
    assert audit_row is not None
    assert audit_row.executed_action == "automated_stop"
    assert audit_row.intended_action == "stop"
    assert "Previous ACL snapshot:" not in (audit_row.reason or "")


@pytest.mark.asyncio
async def test_sentinel_run_enforcement_already_enforced_is_noop(db_session):
    """A standing hosting violation whose app is already stopped + locked is a
    no-op: no owner email, not counted as an auto-stop (so it can't consume the
    circuit breaker), not flagged as manual-required, audited as already_enforced."""
    req = _make_request(db_session)
    replace_run_findings(
        db_session,
        req.id,
        checks=[],
        violations=[
            {
                "rule_id": "no_apps_enterprise_prod",
                "resource_id": "already-stopped-app",
                "resource_type": "app",
                "policy": "apps",
                "severity": "HIGH",
                "action": "KILL",
                "reason": "App not permitted in prod enterprise workspace without allowlist.",
                "workspace": {"name": "prod-ws", "host": "https://prod.databricks.net", "environment": "prod"},
            }
        ],
    )

    mock_handler = MagicMock()
    mock_handler.workspace_client = MagicMock()
    mock_handler.stop_and_revoke = AsyncMock(return_value={
        "status": "success",
        "already_enforced": True,
        "stopped": True,
        "permissions_revoked": True,
        "previous_acl": [],
        "creator": "owner@databricks.com",
    })

    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", True),
        patch.object(sentinel, "_new_workspace_client", return_value=mock_handler.workspace_client),
        patch.object(sentinel, "_handlers_by_type", return_value={"app": mock_handler}),
        patch.object(sentinel, "revalidate_violation", new=AsyncMock(return_value={"still_violates": True})),
        patch("app.providers.notifications.client.NotificationProvider.send_email", new=AsyncMock(return_value=True)) as mock_email,
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
    ):
        result = await sentinel.run_enforcement(db_session, req)

    assert result["apps_auto_stopped"] == 0
    assert result["manual_required"] == 0
    mock_handler.stop_and_revoke.assert_called_once_with("already-stopped-app")
    mock_email.assert_not_called()

    audit_row = db_session.query(EnforcementAuditModel).filter(
        EnforcementAuditModel.request_id == req.id,
        EnforcementAuditModel.resource_id == "already-stopped-app",
    ).first()
    assert audit_row is not None
    assert audit_row.executed_action == "already_enforced"


@pytest.mark.asyncio
async def test_sentinel_run_enforcement_idle_already_stopped_is_noop(db_session):
    """An idle-app violation whose app is already stopped is a no-op: no email,
    not counted, audited as already_enforced. (A later restart -> running -> the
    next scan re-enforces; that path is covered by the auto-stop test above.)"""
    req = _make_request(db_session)
    replace_run_findings(
        db_session,
        req.id,
        checks=[],
        violations=[
            {
                "rule_id": "app_not_idle",
                "resource_id": "idle-already-stopped",
                "resource_type": "app",
                "policy": "apps",
                "severity": "HIGH",
                "action": "STOP",
                "reason": "Apps must be stopped if no one has accessed the app in over 30 days.",
                "workspace": {"name": "domain-ws", "host": "https://domain.databricks.net", "environment": "dev"},
            }
        ],
    )

    mock_handler = MagicMock()
    mock_handler.workspace_client = MagicMock()
    mock_handler.stop = AsyncMock(return_value={
        "status": "success",
        "already_enforced": True,
        "stopped": True,
        "permissions_revoked": False,
        "creator": "idle-owner@databricks.com",
    })
    mock_handler.stop_and_revoke = AsyncMock()

    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", True),
        patch.object(sentinel, "_new_workspace_client", return_value=mock_handler.workspace_client),
        patch.object(sentinel, "_handlers_by_type", return_value={"app": mock_handler}),
        patch.object(sentinel, "revalidate_violation", new=AsyncMock(return_value={"still_violates": True})),
        patch("app.providers.notifications.client.NotificationProvider.send_email", new=AsyncMock(return_value=True)) as mock_email,
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
    ):
        result = await sentinel.run_enforcement(db_session, req)

    assert result["apps_auto_stopped"] == 0
    assert result["manual_required"] == 0
    mock_handler.stop.assert_called_once_with("idle-already-stopped")
    mock_handler.stop_and_revoke.assert_not_called()
    mock_email.assert_not_called()

    audit_row = db_session.query(EnforcementAuditModel).filter(
        EnforcementAuditModel.request_id == req.id,
        EnforcementAuditModel.resource_id == "idle-already-stopped",
    ).first()
    assert audit_row is not None
    assert audit_row.executed_action == "already_enforced"


@pytest.mark.asyncio
async def test_sentinel_run_enforcement_circuit_breaker(db_session):
    req = _make_request(db_session)

    # Insert 2 violating apps
    replace_run_findings(
        db_session,
        req.id,
        checks=[],
        violations=[
            {
                "rule_id": "no_apps_enterprise_prod",
                "resource_id": "app-1",
                "resource_type": "app",
                "policy": "apps",
                "severity": "HIGH",
                "action": "KILL",
                "reason": "Violating app 1",
                "workspace": {"name": "prod-ws", "host": "https://prod.databricks.net", "environment": "prod"},
            },
            {
                "rule_id": "no_apps_enterprise_prod",
                "resource_id": "app-2",
                "resource_type": "app",
                "policy": "apps",
                "severity": "HIGH",
                "action": "KILL",
                "reason": "Violating app 2",
                "workspace": {"name": "prod-ws", "host": "https://prod.databricks.net", "environment": "prod"},
            },
        ],
    )

    mock_handler = MagicMock()
    mock_handler.workspace_client = MagicMock()
    mock_handler.stop_and_revoke = AsyncMock(return_value={
        "status": "success",
        "stopped": True,
        "permissions_revoked": True,
        "previous_acl": [],
        "creator": "owner@company.com",
    })
    mock_handler.warn = AsyncMock(return_value=True)

    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", True),
        # Set max apps per run to 1 -> second app must trip the breaker!
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_MAX_APPS_PER_RUN", 1),
        patch.object(sentinel, "_new_workspace_client", return_value=mock_handler.workspace_client),
        patch.object(sentinel, "_handlers_by_type", return_value={"app": mock_handler}),
        patch.object(sentinel, "revalidate_violation", new=AsyncMock(return_value={"still_violates": True})),
        patch("app.providers.notifications.client.NotificationProvider.send_email", new=AsyncMock(return_value=True)),
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
    ):
        result = await sentinel.run_enforcement(db_session, req)

    assert result["apps_auto_stopped"] == 1
    mock_handler.stop_and_revoke.assert_called_once_with("app-1")
    # Second app was warned due to circuit breaker trip
    mock_handler.warn.assert_called_once()
    assert "app-2" in mock_handler.warn.call_args[0][0]

    # Verify audit entries
    audits = {
        r.resource_id: r.executed_action
        for r in db_session.query(EnforcementAuditModel).filter(EnforcementAuditModel.request_id == req.id).all()
    }
    assert audits["app-1"] == "automated_stop_and_revoke"
    assert audits["app-2"] == "warn_circuit_breaker"


@pytest.mark.asyncio
async def test_sentinel_run_enforcement_self_preservation(db_session):
    req = _make_request(db_session)

    replace_run_findings(
        db_session,
        req.id,
        checks=[],
        violations=[
            {
                "rule_id": "no_apps_enterprise_prod",
                "resource_id": "edh-ssc-prod",
                "resource_type": "app",
                "policy": "apps",
                "severity": "HIGH",
                "action": "KILL",
                "reason": "Platform app flagged mistakenly",
                "workspace": {"name": "prod-ws", "host": "https://prod.databricks.net", "environment": "prod"},
            }
        ],
    )

    mock_handler = MagicMock()
    mock_handler.workspace_client = MagicMock()
    mock_handler.stop_and_revoke = AsyncMock()

    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", True),
        patch.object(sentinel, "_new_workspace_client", return_value=mock_handler.workspace_client),
        patch.object(sentinel, "_handlers_by_type", return_value={"app": mock_handler}),
        patch.object(sentinel, "revalidate_violation", new=AsyncMock(return_value={"still_violates": True})),
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
    ):
        result = await sentinel.run_enforcement(db_session, req)

    assert result["apps_auto_stopped"] == 0
    mock_handler.stop_and_revoke.assert_not_called()

    audit_row = db_session.query(EnforcementAuditModel).filter(
        EnforcementAuditModel.request_id == req.id,
        EnforcementAuditModel.resource_id == "edh-ssc-prod",
    ).first()
    assert audit_row.executed_action == "skipped_protected"


@pytest.mark.asyncio
async def test_sentinel_run_enforcement_revalidate_abort(db_session):
    req = _make_request(db_session)

    replace_run_findings(
        db_session,
        req.id,
        checks=[],
        violations=[
            {
                "rule_id": "no_apps_enterprise_prod",
                "resource_id": "already-fixed-app",
                "resource_type": "app",
                "policy": "apps",
                "severity": "HIGH",
                "action": "KILL",
                "reason": "Violation was resolved just after discovery",
                "workspace": {"name": "prod-ws", "host": "https://prod.databricks.net", "environment": "prod"},
            }
        ],
    )

    mock_handler = MagicMock()
    mock_handler.workspace_client = MagicMock()
    mock_handler.stop_and_revoke = AsyncMock()

    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", True),
        patch.object(sentinel, "_new_workspace_client", return_value=mock_handler.workspace_client),
        patch.object(sentinel, "_handlers_by_type", return_value={"app": mock_handler}),
        # Live re-validation returns False (no longer violates!)
        patch.object(sentinel, "revalidate_violation", new=AsyncMock(return_value={"still_violates": False, "reason": "Allowlist exception approved"})),
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
    ):
        result = await sentinel.run_enforcement(db_session, req)

    assert result["apps_auto_stopped"] == 0
    mock_handler.stop_and_revoke.assert_not_called()

    audit_row = db_session.query(EnforcementAuditModel).filter(
        EnforcementAuditModel.request_id == req.id,
        EnforcementAuditModel.resource_id == "already-fixed-app",
    ).first()
    assert audit_row.executed_action == "aborted_revalidated"


# ---------------------------------------------------------------------------
# 5. Manual Endpoint Enforcement Tests
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_manual_enforce_protected_app_rejected(db_session):
    from fastapi import HTTPException
    from app.api.v1.requests import execute_enforcement_action, EnforcementActionRequest
    from app.models.user import User

    admin_user = User(
        id="usr-admin",
        email="admin@company.com",
        full_name="Admin User",
        roles=["Platform Admin", "Governance Admin"],
        groups=["admins"],
    )

    req = _make_request(db_session)
    body = EnforcementActionRequest(
        resource_id="edh-ssc-prod",
        resource_type="app",
        action="STOP_AND_REVOKE",
        policy_name="apps",
        reason="Manual enforcement test",
    )

    with pytest.raises(HTTPException) as exc_info:
        await execute_enforcement_action(
            request_id=req.id,
            body=body,
            current_user=admin_user,
            db=db_session,
        )

    assert exc_info.value.status_code == 400
    assert "protected" in exc_info.value.detail.lower()


@pytest.mark.asyncio
async def test_manual_enforce_stop_and_revoke_success(db_session):
    from app.api.v1.requests import execute_enforcement_action, EnforcementActionRequest
    from app.models.user import User

    admin_user = User(
        id="usr-admin",
        email="admin@company.com",
        full_name="Admin User",
        roles=["Platform Admin", "Governance Admin"],
        groups=["admins"],
    )

    req = _make_request(db_session)
    body = EnforcementActionRequest(
        resource_id="unauthorized-manual-app",
        resource_type="app",
        action="STOP_AND_REVOKE",
        policy_name="apps",
        reason="Violates enterprise prod policy",
    )

    mock_handler = MagicMock()
    mock_handler.stop_and_revoke = AsyncMock(return_value={
        "status": "success",
        "stopped": True,
        "permissions_revoked": True,
        "previous_acl": [{"user_name": "owner@company.com", "permission_level": "CAN_MANAGE"}],
        "creator": "owner@company.com",
    })

    with (
        patch("app.workflows.sentinel._new_workspace_client", return_value=MagicMock()),
        patch("app.workflows.sentinel.revalidate_violation", new=AsyncMock(return_value={"still_violates": True})),
        patch("app.providers.databricks.handlers.AppResourceHandler", return_value=mock_handler),
    ):
        res = await execute_enforcement_action(
            request_id=req.id,
            body=body,
            current_user=admin_user,
            db=db_session,
        )

    assert res["status"] == "success"
    assert "STOP_AND_REVOKE" in res["message"]
    mock_handler.stop_and_revoke.assert_called_once_with("unauthorized-manual-app")

    audit_row = db_session.query(EnforcementAuditModel).filter(
        EnforcementAuditModel.request_id == req.id,
        EnforcementAuditModel.resource_id == "unauthorized-manual-app",
    ).first()
    assert audit_row is not None
    assert audit_row.executed_action == "manual_stop_and_revoke"
    assert "Previous ACL snapshot:" in audit_row.reason


@pytest.mark.asyncio
async def test_manual_enforce_stop_without_revoke_success(db_session):
    """Manual STOP on an idle app stops it without revoking (calls handler.stop)."""
    from app.api.v1.requests import execute_enforcement_action, EnforcementActionRequest
    from app.models.user import User

    admin_user = User(
        id="usr-admin",
        email="admin@company.com",
        full_name="Admin User",
        roles=["Platform Admin", "Governance Admin"],
        groups=["admins"],
    )

    req = _make_request(db_session)
    body = EnforcementActionRequest(
        resource_id="idle-manual-app",
        resource_type="app",
        action="STOP",
        policy_name="apps",
        reason="Idle beyond threshold",
    )

    mock_handler = MagicMock()
    mock_handler.stop = AsyncMock(return_value={
        "status": "success",
        "stopped": True,
        "permissions_revoked": False,
        "creator": "owner@company.com",
    })
    mock_handler.stop_and_revoke = AsyncMock()

    with (
        patch("app.workflows.sentinel._new_workspace_client", return_value=MagicMock()),
        patch("app.workflows.sentinel.revalidate_violation", new=AsyncMock(return_value={"still_violates": True})),
        patch("app.providers.databricks.handlers.AppResourceHandler", return_value=mock_handler),
    ):
        res = await execute_enforcement_action(
            request_id=req.id,
            body=body,
            current_user=admin_user,
            db=db_session,
        )

    assert res["status"] == "success"
    mock_handler.stop.assert_called_once_with("idle-manual-app")
    mock_handler.stop_and_revoke.assert_not_called()

    audit_row = db_session.query(EnforcementAuditModel).filter(
        EnforcementAuditModel.request_id == req.id,
        EnforcementAuditModel.resource_id == "idle-manual-app",
    ).first()
    assert audit_row is not None
    assert audit_row.executed_action == "manual_stop"
    assert "Previous ACL snapshot:" not in (audit_row.reason or "")


@pytest.mark.asyncio
async def test_manual_enforce_reinstate_success(db_session):
    from app.api.v1.requests import execute_enforcement_action, EnforcementActionRequest
    from app.models.user import User

    admin_user = User(
        id="usr-admin",
        email="admin@company.com",
        full_name="Admin User",
        roles=["Platform Admin", "Governance Admin"],
        groups=["admins"],
    )

    req = _make_request(db_session)

    # Seed prior audit record with previous ACL snapshot
    prior_audit = EnforcementAuditModel(
        id=str(uuid.uuid4()),
        request_id=req.id,
        resource_id="reinstated-app",
        resource_type="app",
        workspace="prod-ws",
        policy_name="apps",
        severity="MANUAL",
        intended_action="STOP_AND_REVOKE",
        executed_action="manual_stop_and_revoke",
        reason='Manually executed stop_and_revoke. Previous ACL snapshot: [{"user_name": "owner@company.com", "permission_level": "CAN_MANAGE"}].',
    )
    db_session.add(prior_audit)
    db_session.commit()

    body = EnforcementActionRequest(
        resource_id="reinstated-app",
        resource_type="app",
        action="REINSTATE",
        policy_name="apps",
        reason="Exception was granted",
    )

    mock_handler = MagicMock()
    mock_handler.reinstate_permissions = AsyncMock(return_value=True)

    with (
        patch("app.workflows.sentinel._new_workspace_client", return_value=MagicMock()),
        patch("app.workflows.sentinel.revalidate_violation", new=AsyncMock(return_value={"still_violates": True})),
        patch("app.providers.databricks.handlers.AppResourceHandler", return_value=mock_handler),
    ):
        res = await execute_enforcement_action(
            request_id=req.id,
            body=body,
            current_user=admin_user,
            db=db_session,
        )

    assert res["status"] == "success"
    assert "REINSTATE" in res["message"]
    mock_handler.reinstate_permissions.assert_called_once()
    assert mock_handler.reinstate_permissions.call_args[0][0] == "reinstated-app"
    assert mock_handler.reinstate_permissions.call_args.kwargs["original_acl"] == [
        {"user_name": "owner@company.com", "permission_level": "CAN_MANAGE"}
    ]

    audit_row = db_session.query(EnforcementAuditModel).filter(
        EnforcementAuditModel.request_id == req.id,
        EnforcementAuditModel.executed_action == "manual_reinstate",
    ).first()
    assert audit_row is not None



# ---------------------------------------------------------------------------
# 6. New-app approval rule: its own auto-enforcement toggle + owner email
# ---------------------------------------------------------------------------
NEW = [sentinel.NEW_APP_RULE]


def test_new_app_rule_is_gated_by_its_own_toggle():
    # Both toggles off: new-app violations are only warned.
    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", False),
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_NEW_APPS", False),
    ):
        assert sentinel.resolve_automated_step("HIGH", "STOP", "app", NEW) == "warn"

    # The App-policy toggle alone must NOT stop new apps (separate toggle).
    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", True),
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_NEW_APPS", False),
    ):
        assert sentinel.resolve_automated_step("HIGH", "STOP", "app", NEW) == "warn"
        # ...but it still covers the idle + hosting rules, including when the
        # new-app rule fails alongside them.
        assert sentinel.resolve_automated_step("HIGH", "STOP", "app", ["app_not_idle", *NEW]) == "stop"
        assert sentinel.resolve_automated_step(
            "HIGH", "KILL", "app", [*NEW, "no_apps_enterprise_prod"]
        ) == "stop_and_revoke"
        # Findings that predate failed_rules keep the old behaviour.
        assert sentinel.resolve_automated_step("HIGH", "KILL", "app", None) == "stop_and_revoke"

    # The new-app toggle alone stops new apps, never revokes, and never acts on
    # the other app rules or non-app resources.
    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", False),
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_NEW_APPS", True),
    ):
        assert sentinel.resolve_automated_step("HIGH", "STOP", "app", NEW) == "stop"
        assert sentinel.resolve_automated_step(
            "HIGH", "KILL", "app", [*NEW, "no_apps_enterprise_prod"]
        ) == "stop"
        assert sentinel.resolve_automated_step("HIGH", "STOP", "app", ["app_not_idle"]) == "warn"
        assert sentinel.resolve_automated_step("HIGH", "KILL", "app", ["no_apps_enterprise_prod"]) == "warn"
        assert sentinel.resolve_automated_step("HIGH", "KILL", "app", None) == "warn"
        assert sentinel.resolve_automated_step("HIGH", "KILL", "cluster", NEW) == "warn"
        # A pending/approved exception never reaches enforcement as STOP, and a
        # MEDIUM finding is downgraded like any other destructive action.
        assert sentinel.resolve_automated_step("MEDIUM", "STOP", "app", NEW) == "warn"


def _new_app_violation(resource_id="new-unapproved-app", env="dev"):
    return {
        "resource_id": resource_id,
        "resource_type": "app",
        "policy": "apps",
        "severity": "HIGH",
        "action": "STOP",
        "failed_rules": NEW,
        "reason": "1. New apps must be on the approval list before they run.",
        "workspace": {"name": f"{env}-ws", "host": f"https://{env}.databricks.net", "environment": env},
    }


@pytest.mark.asyncio
async def test_sentinel_run_enforcement_new_app_stopped_and_owner_emailed(db_session):
    req = _make_request(db_session)
    replace_run_findings(db_session, req.id, checks=[], violations=[_new_app_violation()])

    mock_handler = MagicMock()
    mock_handler.workspace_client = MagicMock()
    mock_handler.stop = AsyncMock(return_value={
        "status": "success",
        "stopped": True,
        "permissions_revoked": False,
        "creator": "new-owner@databricks.com",
    })
    mock_handler.stop_and_revoke = AsyncMock()

    with (
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", False),
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_NEW_APPS", True),
        patch.object(sentinel, "_new_workspace_client", return_value=mock_handler.workspace_client),
        patch.object(sentinel, "_handlers_by_type", return_value={"app": mock_handler}),
        patch.object(sentinel, "revalidate_violation", new=AsyncMock(return_value={"still_violates": True})),
        patch("app.providers.notifications.client.NotificationProvider.send_email", new=AsyncMock(return_value=True)) as mock_email,
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
    ):
        result = await sentinel.run_enforcement(db_session, req)

    assert result["apps_auto_stopped"] == 1
    assert result["manual_required"] == 0
    mock_handler.stop.assert_called_once_with("new-unapproved-app")
    mock_handler.stop_and_revoke.assert_not_called()

    mock_email.assert_called_once()
    kwargs = mock_email.call_args.kwargs
    assert kwargs["to"] == "new-owner@databricks.com"
    assert "not on the approval list" in kwargs["subject"]
    assert "exception" in kwargs["body"].lower()
    assert "idle" not in kwargs["body"].lower()

    audit_row = db_session.query(EnforcementAuditModel).filter(
        EnforcementAuditModel.request_id == req.id,
        EnforcementAuditModel.resource_id == "new-unapproved-app",
    ).first()
    assert audit_row.executed_action == "automated_stop"
    assert "not on the approval list" in audit_row.reason


@pytest.mark.asyncio
async def test_sentinel_run_enforcement_new_app_only_warned_when_toggle_off(db_session):
    req = _make_request(db_session)
    replace_run_findings(db_session, req.id, checks=[], violations=[_new_app_violation()])

    mock_handler = MagicMock()
    mock_handler.workspace_client = MagicMock()
    mock_handler.stop = AsyncMock()
    mock_handler.warn = AsyncMock(return_value=True)

    with (
        # The App-policy toggle on is not enough: the new-app rule has its own.
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_APPS", True),
        patch.object(settings, "SENTINEL_AUTO_ENFORCE_NEW_APPS", False),
        patch.object(sentinel, "_new_workspace_client", return_value=mock_handler.workspace_client),
        patch.object(sentinel, "_handlers_by_type", return_value={"app": mock_handler}),
        patch("app.providers.notifications.client.NotificationProvider.send_email", new=AsyncMock(return_value=True)) as mock_email,
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
    ):
        result = await sentinel.run_enforcement(db_session, req)

    assert result["apps_auto_stopped"] == 0
    assert result["manual_required"] == 1
    mock_handler.stop.assert_not_called()
    mock_handler.warn.assert_called_once()
    mock_email.assert_not_called()


def test_opa_policy_settings_new_app_cutoff():
    with patch.object(settings, "SENTINEL_NEW_APPS_SINCE", "2026-12-01"):
        assert settings.opa_policy_settings() == {"new_app_cutoff": "2026-12-01T00:00:00Z"}
    for blank_or_bad in ("", "   ", "12/01/2026", "2026-13-01"):
        with patch.object(settings, "SENTINEL_NEW_APPS_SINCE", blank_or_bad):
            assert settings.opa_policy_settings() == {"new_app_cutoff": ""}


def test_new_apps_since_setting_validates_date():
    from app.core.settings_store import _coerce

    field = {"key": "SENTINEL_NEW_APPS_SINCE", "label": "New apps created on or after", "type": "date"}
    assert _coerce(field, "2026-12-01") == "2026-12-01"
    assert _coerce(field, "") == ""
    assert _coerce(field, None) == ""
    with pytest.raises(ValueError):
        _coerce(field, "2026-02-30")
    with pytest.raises(ValueError):
        _coerce(field, "next week")

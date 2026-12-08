"""End-to-end smoke tests for the multi-workspace Enforcement Sentinel scan.

These exercise :func:`run_discovery` against the in-memory test DB with the
Databricks/OPA boundaries stubbed, verifying that:
  * every configured target workspace is scanned (workspace-scoped handlers),
  * each violation/check is tagged with the workspace it came from,
  * a requested subset scopes the scan to just those workspaces,
  * the data-certification pass runs once (Unity Catalog scoped).
"""
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.workspaces import WorkspaceConfig
from app.db.request import RequestModel
import app.workflows.sentinel as sentinel


class _FakeComputeHandler:
    """Stand-in workspace-scoped handler; yields one cluster per workspace."""

    _counter = 0

    def __init__(self, client):
        self.client = client  # a per-workspace marker string

    async def discover(self):
        _FakeComputeHandler._counter += 1
        return [
            {
                "id": f"cluster-{self.client}",
                "type": "cluster",
                "name": f"cluster on {self.client}",
                "owner": "sp-123",
            }
        ]


class _FakeDatasetHandler:
    def __init__(self, client):
        self.client = client

    async def discover(self):
        return []  # keep the data-cert pass empty for these tests


class _FakeOpa:
    def __init__(self, *_a, **_k):
        pass

    async def evaluate_namespace(self, input_data):
        # One HIGH violation under a real policy name so it survives the
        # allowed_policy_names filter (compute.rego exists).
        return {
            "compute": {
                "is_violation": True,
                "action": "WARN",
                "severity": "HIGH",
                "reason": "unmanaged cluster",
                "violation_reasons": ["no auto-termination"],
                "rule_results": [{"id": "autotermination", "passed": False}],
            }
        }


def _make_request(db, state_context):
    req = RequestModel(
        id=f"req-{uuid.uuid4()}",
        type="enforcement_sentinel",
        title="Test Sentinel Run",
        status="processing",
        current_state="processing",
        state_context=state_context,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    db.add(req)
    db.commit()
    return req


def _ws(name, host, env="prod"):
    return WorkspaceConfig(name=name, host=host, environment=env)


def _keep_open(session):
    """Return the test session with a no-op ``close()``.

    ``run_discovery`` and ``_scan_and_evaluate`` take no session at all — every
    DB touch (allowlist read, certification writes, final persist) opens a FRESH
    ``get_lakebase_session()``, which in production sees the already-committed
    request row. The in-memory test DB lives on a different engine, so we point
    that fresh session at the test's own session. We neutralize ``close()``
    because those short-lived sessions are closed immediately, which would
    otherwise detach the very ``request`` row the assertions read back.
    """
    session.close = lambda: None  # type: ignore[method-assign]
    return session


def _patches(workspaces, session):
    """Common patch set: workspace list, client factory, handlers, OPA, DB."""
    return [
        patch("app.core.workspaces.get_target_workspaces", return_value=workspaces),
        # _new_workspace_client returns a per-host marker string used as the
        # "client" so we can assert which workspace each handler ran against.
        patch.object(sentinel, "_new_workspace_client", side_effect=lambda host=None: host or "home"),
        # The marker-string "client" has no real SDK, so stub the auth probe as
        # a success (probe wiring is covered by its own tests below).
        patch.object(
            sentinel,
            "_probe_workspace_auth",
            new=AsyncMock(return_value={
                "ok": True, "network_reachable": True, "category": None,
                "identity": "sp-test", "detail": "authenticated",
            }),
        ),
        patch.object(sentinel, "_workspace_scoped_handler_classes", return_value=[_FakeComputeHandler]),
        patch("app.providers.databricks.handlers.DatasetResourceHandler", _FakeDatasetHandler),
        patch("app.providers.opa.client.OpaProvider", _FakeOpa),
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(session)),
    ]


@pytest.mark.asyncio
async def test_scans_all_configured_workspaces(db_session):
    workspaces = [
        _ws("prod-domain-a", "https://a.databricks.net"),
        _ws("prod-domain-b", "https://b.databricks.net"),
    ]
    req = _make_request(db_session, {})  # empty => scan all

    ctx = None
    plist = _patches(workspaces, db_session)
    for p in plist:
        p.start()
    try:
        result = await sentinel.run_discovery(req)
    finally:
        for p in plist:
            p.stop()

    ctx = req.state_context
    # One violation per workspace, each tagged with its own workspace name.
    ws_names = sorted(v["workspace"]["name"] for v in result["violations"])
    assert ws_names == ["prod-domain-a", "prod-domain-b"]
    assert set(ctx["workspaces_scanned"]) == {"prod-domain-a", "prod-domain-b"}
    assert result["violation_count"] == 2
    # Every check carries a workspace tag.
    assert all(c.get("workspace", {}).get("name") for c in result["checks"])


@pytest.mark.asyncio
async def test_requested_subset_scopes_the_scan(db_session):
    workspaces = [
        _ws("prod-domain-a", "https://a.databricks.net"),
        _ws("prod-domain-b", "https://b.databricks.net"),
    ]
    req = _make_request(db_session, {"workspaces": ["prod-domain-b"]})

    plist = _patches(workspaces, db_session)
    for p in plist:
        p.start()
    try:
        result = await sentinel.run_discovery(req)
    finally:
        for p in plist:
            p.stop()

    ws_names = [v["workspace"]["name"] for v in result["violations"]]
    assert ws_names == ["prod-domain-b"]
    assert req.state_context["workspaces_scanned"] == ["prod-domain-b"]


def _registered(monkeypatch, monitored):
    """Register prod-domain-a/b under Service Principals and tick ``monitored`` under OmniGuard."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "WORKSPACE_SERVICE_PRINCIPALS", [
        {"name": "prod-domain-a", "host": "https://a.databricks.net", "environment": "prod"},
        {"name": "prod-domain-b", "host": "https://b.databricks.net", "environment": "prod"},
    ])
    monkeypatch.setattr(settings, "SENTINEL_MONITORED_WORKSPACES", monitored)


async def _discover(db_session, state_context):
    workspaces = [
        _ws("prod-domain-a", "https://a.databricks.net"),
        _ws("prod-domain-b", "https://b.databricks.net"),
    ]
    req = _make_request(db_session, state_context)
    plist = _patches(workspaces, db_session)
    for p in plist:
        p.start()
    try:
        result = await sentinel.run_discovery(req)
    finally:
        for p in plist:
            p.stop()
    return req, result


@pytest.mark.asyncio
async def test_a_default_scan_covers_only_the_monitored_workspaces(db_session, monkeypatch):
    _registered(monkeypatch, ["prod-domain-a"])
    req, result = await _discover(db_session, {})
    assert [v["workspace"]["name"] for v in result["violations"]] == ["prod-domain-a"]
    assert req.state_context["workspaces_scanned"] == ["prod-domain-a"]


@pytest.mark.asyncio
async def test_nothing_ticked_scans_every_registered_workspace(db_session, monkeypatch):
    _registered(monkeypatch, [])
    req, _ = await _discover(db_session, {})
    assert set(req.state_context["workspaces_scanned"]) == {"prod-domain-a", "prod-domain-b"}


@pytest.mark.asyncio
async def test_a_named_scan_may_pick_a_registered_but_unmonitored_workspace(db_session, monkeypatch):
    _registered(monkeypatch, ["prod-domain-a"])
    req, _ = await _discover(db_session, {"workspaces": ["prod-domain-b"]})
    assert req.state_context["workspaces_scanned"] == ["prod-domain-b"]


@pytest.mark.asyncio
async def test_monitored_names_that_are_all_gone_scan_nothing_rather_than_everything(db_session, monkeypatch):
    # Auto-enforcement must never reach a workspace nobody picked.
    _registered(monkeypatch, ["removed-workspace"])
    req, result = await _discover(db_session, {})
    assert result["violations"] == []
    assert req.state_context.get("workspaces_scanned") in ([], None)


@pytest.mark.asyncio
async def test_run_deleted_mid_scan_stops_before_data_certification(db_session):
    """An admin deleting a run mid-scan stops it at the next phase boundary, so
    it neither rewrites data-asset certification nor persists any results."""
    workspaces = [_ws("prod-domain-a", "https://a.databricks.net")]
    req = _make_request(db_session, {})
    request_id = req.id

    class _DeletingComputeHandler(_FakeComputeHandler):
        async def discover(self):
            db_session.query(RequestModel).filter(RequestModel.id == request_id).delete()
            db_session.commit()
            return await super().discover()

    cert_pass = MagicMock(side_effect=AssertionError("data certification ran for a deleted run"))

    class _TrackingDatasetHandler(_FakeDatasetHandler):
        async def discover(self):
            cert_pass()
            return []

    plist = _patches(workspaces, db_session) + [
        patch.object(sentinel, "_workspace_scoped_handler_classes", return_value=[_DeletingComputeHandler]),
        patch("app.providers.databricks.handlers.DatasetResourceHandler", _TrackingDatasetHandler),
    ]
    for p in plist:
        p.start()
    try:
        result = await sentinel.run_discovery(req)
    finally:
        for p in reversed(plist):
            p.stop()

    cert_pass.assert_not_called()
    assert result["violations"] == [] and result["checks"] == []
    assert "deleted mid-scan" in result["summary"]
    assert db_session.query(RequestModel).filter(RequestModel.id == request_id).first() is None


@pytest.mark.asyncio
async def test_run_deleted_before_workspace_scan_skips_it(db_session):
    workspaces = [_ws("prod-domain-a", "https://a.databricks.net")]
    req = _make_request(db_session, {})
    db_session.refresh(req)
    db_session.expunge(req)
    db_session.query(RequestModel).filter(RequestModel.id == req.id).delete()
    db_session.commit()

    _FakeComputeHandler._counter = 0
    plist = _patches(workspaces, db_session)
    for p in plist:
        p.start()
    try:
        result = await sentinel.run_discovery(req)
    finally:
        for p in plist:
            p.stop()

    assert _FakeComputeHandler._counter == 0
    assert result["total_resources_scanned"] == 0


def test_deleted_check_survives_a_session_that_fails_to_close(db_session):
    req = _make_request(db_session, {})

    class _DeadOnClose:
        def query(self, *args):
            return db_session.query(*args)

        def close(self):
            raise RuntimeError("SSL connection has been closed unexpectedly")

    with patch("app.db.session.get_lakebase_session", side_effect=_DeadOnClose):
        assert sentinel._run_was_deleted(req.id) is False
        assert sentinel._run_was_deleted("req-gone") is True


def test_prior_severity_is_scoped_by_workspace(db_session):
    """The same resource_id+policy in two workspaces must not be conflated, but
    legacy audit rows (workspace NULL) still dedup by (resource, policy)."""
    from app.db.enforcement_audit import EnforcementAuditModel

    def _audit(rid, policy, sev, ws, run):
        db_session.add(
            EnforcementAuditModel(
                id=str(uuid.uuid4()),
                request_id=run,
                resource_id=rid,
                resource_type="job",
                workspace=ws,
                policy_name=policy,
                severity=sev,
                intended_action="kill",
                executed_action="warn",
                reason="x",
            )
        )
        db_session.commit()

    # Prior HIGH recorded for workspace A only.
    _audit("job-1", "p", "HIGH", "ws-a", "run-old")
    # Same id+policy in workspace B is a *distinct* finding -> no prior.
    assert sentinel._prior_severity(db_session, "run-new", "job-1", "p", "ws-b") is None
    # Workspace A sees its own prior HIGH.
    assert sentinel._prior_severity(db_session, "run-new", "job-1", "p", "ws-a") == "HIGH"

    # Legacy row (workspace NULL) still matches any workspace lookup.
    _audit("job-2", "p", "HIGH", None, "run-old")
    assert sentinel._prior_severity(db_session, "run-new", "job-2", "p", "ws-b") == "HIGH"


@pytest.mark.asyncio
async def test_probe_enriches_auth_failure_with_oauth_reason():
    """When the SDK call fails on auth, the probe runs a direct OIDC token
    exchange and surfaces the precise OAuth error instead of a generic one."""
    client = MagicMock()
    client.current_user.me.side_effect = Exception("invalid_client: Client authentication failed")

    diag = {"ok": False, "status": 401, "error": "invalid_client",
            "error_description": "Client credentials not found for this account"}
    with patch.object(sentinel, "_oauth_token_diagnostic", return_value=diag):
        result = await sentinel._probe_workspace_auth(
            client, "ws-a", host="https://a.databricks.net",
            client_id="abc", client_secret="shh",
        )

    assert result["ok"] is False
    assert result["category"] == "authentication"
    assert result["network_reachable"] is True
    assert result["oauth_error"] == "invalid_client"
    assert "not found" in result["detail"].lower()


@pytest.mark.asyncio
async def test_probe_detects_valid_sp_without_entitlement():
    """OAuth succeeds but the API call fails -> a valid SP that just isn't
    entitled on the workspace (authorization, not bad credentials)."""
    client = MagicMock()
    client.current_user.me.side_effect = Exception("PERMISSION_DENIED: not authorized")

    with patch.object(sentinel, "_oauth_token_diagnostic", return_value={"ok": True, "status": 200}):
        result = await sentinel._probe_workspace_auth(
            client, "ws-a", host="https://a.databricks.net",
            client_id="abc", client_secret="shh",
        )

    assert result["ok"] is False
    assert result["category"] == "authorization"
    assert result.get("oauth_ok") is True
    assert "not entitled" in result["detail"].lower()


def test_oauth_diagnostic_no_creds_returns_none():
    """No SP creds -> nothing to test, returns None (no network call)."""
    assert sentinel._oauth_token_diagnostic("https://a.databricks.net", None, None) is None
    assert sentinel._oauth_token_diagnostic(None, "id", "secret") is None


def test_classify_databricks_error_categories():
    """The classifier must definitively separate access from network problems."""
    assert sentinel._classify_databricks_error(
        Exception("invalid_client: Client authentication failed")
    ) == "authentication"
    assert sentinel._classify_databricks_error(
        Exception("PERMISSION_DENIED: user does not have access")
    ) == "authorization"
    assert sentinel._classify_databricks_error(
        Exception("Max retries exceeded: Failed to establish a new connection")
    ) == "network"
    assert sentinel._classify_databricks_error(
        Exception("429 Too Many Requests")
    ) == "rate_limited"
    assert sentinel._classify_databricks_error(Exception("weird")) == "unknown"


@pytest.mark.asyncio
async def test_auth_probe_failure_records_workspace_failure(db_session):
    """A workspace whose auth probe fails must be recorded as a FAILURE (not a
    clean 0) with the definitive category surfaced to the run summary — even
    though the resource handlers would otherwise swallow the error."""
    workspaces = [_ws("prod-domain-a", "https://a.databricks.net")]
    req = _make_request(db_session, {})

    failing_probe = AsyncMock(return_value={
        "ok": False, "network_reachable": True, "category": "authentication",
        "identity": None, "detail": "invalid_client: Client authentication failed",
    })

    plist = [
        patch("app.core.workspaces.get_target_workspaces", return_value=workspaces),
        patch.object(sentinel, "_new_workspace_client", side_effect=lambda host=None: host or "home"),
        patch.object(sentinel, "_probe_workspace_auth", new=failing_probe),
        patch.object(sentinel, "_workspace_scoped_handler_classes", return_value=[_FakeComputeHandler]),
        patch("app.providers.databricks.handlers.DatasetResourceHandler", _FakeDatasetHandler),
        patch("app.providers.opa.client.OpaProvider", _FakeOpa),
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
    ]
    for p in plist:
        p.start()
    try:
        result = await sentinel.run_discovery(req)
    finally:
        for p in plist:
            p.stop()

    ctx = req.state_context
    # No violations because auth failed — but it's flagged, not silently "clean".
    assert result["violation_count"] == 0
    # (The data-cert pass shares the failing probe, so it's flagged too; we assert
    # on the workspace-scoped failure specifically.)
    failures = {f["workspace"]: f for f in (ctx.get("workspace_failures") or [])}
    assert "prod-domain-a" in failures
    f = failures["prod-domain-a"]
    assert f["category"] == "authentication"
    assert f["network_reachable"] is True
    assert f["partial"] is False
    assert ctx["scan_stats"]["workspaces_failed"] >= 1
    assert "NOT confirmed clean" in ctx["summary"]


@pytest.mark.asyncio
async def test_data_certification_runs_as_cert_sp_against_the_home_workspace(db_session, monkeypatch):
    """DATABRICKS_WAREHOUSE_ID is a home-workspace warehouse, so a certification
    workspace on another host must lend its credentials, not its host."""
    home = "https://home.databricks.net"
    workspaces = [_ws("home-ws", home), _ws("cert-ws", "https://cert.databricks.net")]
    monkeypatch.setattr(sentinel.settings, "DATABRICKS_HOST", home)
    monkeypatch.setattr(sentinel.settings, "SENTINEL_DATA_CERT_WORKSPACE", "cert-ws")
    req = _make_request(db_session, {})

    dataset_clients = []

    class _RecordingDatasetHandler(_FakeDatasetHandler):
        def __init__(self, client):
            super().__init__(client)
            dataset_clients.append(client)

    probe = AsyncMock(return_value={
        "ok": True, "network_reachable": True, "category": None,
        "identity": "sp-test", "detail": "authenticated",
    })
    plist = [
        patch("app.core.workspaces.get_target_workspaces", return_value=workspaces),
        patch.object(
            sentinel, "_new_workspace_client",
            side_effect=lambda host=None, connect_host=None: f"creds={host or 'home'} via={connect_host or host or 'home'}",
        ),
        patch.object(sentinel, "_probe_workspace_auth", new=probe),
        patch.object(sentinel, "_workspace_scoped_handler_classes", return_value=[]),
        patch("app.providers.databricks.handlers.DatasetResourceHandler", _RecordingDatasetHandler),
        patch("app.providers.opa.client.OpaProvider", _FakeOpa),
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
    ]
    for p in plist:
        p.start()
    try:
        await sentinel.run_discovery(req)
    finally:
        for p in plist:
            p.stop()

    assert dataset_clients == [f"creds=https://cert.databricks.net via={home}"]
    cert_probe = next(c for c in probe.await_args_list if c.args[0] == dataset_clients[0])
    assert cert_probe.kwargs["host"] == home


@pytest.mark.asyncio
async def test_active_violations_surfaces_workspace(db_session):
    workspaces = [_ws("prod-domain-a", "https://a.databricks.net")]
    req = _make_request(db_session, {})

    plist = _patches(workspaces, db_session)
    for p in plist:
        p.start()
    try:
        await sentinel.run_discovery(req)
    finally:
        for p in plist:
            p.stop()

    from app.services.sentinel_findings import load_run_violations

    rows = sentinel._active_violations(load_run_violations(db_session, req))
    assert rows and rows[0]["workspace"] == "prod-domain-a"

import pytest
from app.providers.opa.client import OpaProvider

@pytest.mark.asyncio
async def test_opa_provider_local_eval():
    provider = OpaProvider({"use_local_binary": True, "policies_dir": "policies"})
    
    # Check if OPA is installed locally. If not, skip test.
    if not provider.health_check():
        pytest.skip("OPA binary not found on path, skipping local eval test")
        
    input_data = {
        "workspace": {"name": "ws-enterprise-prod", "type": "enterprise", "environment": "prod"},
        "resource": {"id": "test-app", "type": "app", "idle_days": 40},
        "request_time": "2026-03-18T00:00:00Z",
        "allowlist_records": []
    }
    
    result = await provider.evaluate(
        policy_path="policies/apps.rego",
        query="data.databricks.governance.apps",
        input_data=input_data
    )
    
    assert result.get("is_violation") is True
    assert result.get("action") == "KILL"
    assert result.get("severity") == "HIGH"
    
    # Test with approved exception
    input_data["allowlist_records"] = [
        {
            "resource_id": "test-app",
            "status": "approved",
            "justification": "Approved app"
        }
    ]
    
    result = await provider.evaluate(
        policy_path="policies/apps.rego",
        query="data.databricks.governance.apps",
        input_data=input_data
    )
    
    assert result.get("is_violation") is True
    assert result.get("action") == "SKIPPED_ALLOWLIST"
    assert result.get("reason") == "Approved app"
    assert result.get("severity") == "NONE"
    
    # Test with pending exception
    input_data["allowlist_records"] = [
        {
            "resource_id": "test-app",
            "status": "pending",
            "justification": "Pending app"
        }
    ]
    
    result = await provider.evaluate(
        policy_path="policies/apps.rego",
        query="data.databricks.governance.apps",
        input_data=input_data
    )
    
    assert result.get("is_violation") is True
    assert result.get("action") == "PENDING_EXCEPTION"
    assert result.get("severity") == "MEDIUM"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "expires_at, suppressed",
    [
        pytest.param("__omit__", True, id="key-absent"),
        # The regression: the app ALWAYS emits this key and sets it to null for a
        # never-expiring exception (see sentinel.py's allowlist_records builder).
        # Rego's `not exception.expires_at` doesn't catch null, so every "Never"
        # exception was silently discarded and the resource stayed KILL/HIGH.
        pytest.param(None, True, id="null-never-expires"),
        pytest.param("2099-01-01T00:00:00", True, id="future-date"),
        pytest.param("2020-01-01T00:00:00", False, id="past-date-expired"),
    ],
)
async def test_approved_exception_applies_unless_actually_expired(expires_at, suppressed):
    """An approved exception must suppress enforcement whenever it hasn't expired,
    including when it never expires — however "never" is encoded on the wire."""
    provider = OpaProvider({"use_local_binary": True, "policies_dir": "policies"})

    if not provider.health_check():
        pytest.skip("OPA binary not found on path, skipping local eval test")

    record = {"resource_id": "test-app", "status": "approved", "justification": "Approved app"}
    if expires_at != "__omit__":
        record["expires_at"] = expires_at

    result = await provider.evaluate(
        policy_path="policies/apps.rego",
        query="data.databricks.governance.apps",
        input_data={
            "workspace": {"name": "ws-enterprise-prod", "type": "enterprise", "environment": "prod"},
            "resource": {"id": "test-app", "type": "app"},
            "request_time": "2026-03-18T00:00:00+00:00",
            "allowlist_records": [record],
        },
    )

    if suppressed:
        assert result.get("action") == "SKIPPED_ALLOWLIST"
        assert result.get("severity") == "NONE"
    else:
        assert result.get("action") == "KILL"
        assert result.get("severity") == "HIGH"


@pytest.mark.asyncio
async def test_exception_for_a_different_resource_does_not_suppress():
    """Guards the fix above from over-correcting into blanket suppression."""
    provider = OpaProvider({"use_local_binary": True, "policies_dir": "policies"})

    if not provider.health_check():
        pytest.skip("OPA binary not found on path, skipping local eval test")

    result = await provider.evaluate(
        policy_path="policies/apps.rego",
        query="data.databricks.governance.apps",
        input_data={
            "workspace": {"name": "ws-enterprise-prod", "type": "enterprise", "environment": "prod"},
            "resource": {"id": "test-app", "type": "app"},
            "request_time": "2026-03-18T00:00:00+00:00",
            "allowlist_records": [
                {"resource_id": "some-other-app", "status": "approved", "expires_at": None}
            ],
        },
    )
    assert result.get("action") == "KILL"
    assert result.get("severity") == "HIGH"


@pytest.mark.asyncio
async def test_genie_space_requires_allowlist_in_enterprise_prod():
    """A Genie space in enterprise prod must be allowlisted, exactly like an app:
    no exception -> KILL/HIGH; approved -> SKIPPED_ALLOWLIST/NONE; pending ->
    PENDING_EXCEPTION/MEDIUM."""
    provider = OpaProvider({"use_local_binary": True, "policies_dir": "policies"})

    if not provider.health_check():
        pytest.skip("OPA binary not found on path, skipping local eval test")

    input_data = {
        "workspace": {"name": "ws-enterprise-prod", "type": "enterprise", "environment": "prod"},
        "resource": {"id": "test-genie", "type": "genie_space"},
        "request_time": "2026-03-18T00:00:00Z",
        "allowlist_records": [],
    }

    result = await provider.evaluate(
        policy_path="policies/genie_spaces.rego",
        query="data.databricks.governance.genie_spaces",
        input_data=input_data,
    )
    assert result.get("is_violation") is True
    assert result.get("action") == "KILL"
    assert result.get("severity") == "HIGH"

    # Approved allowlist exception suppresses the kill.
    input_data["allowlist_records"] = [
        {"resource_id": "test-genie", "status": "approved", "justification": "Approved genie space"}
    ]
    result = await provider.evaluate(
        policy_path="policies/genie_spaces.rego",
        query="data.databricks.governance.genie_spaces",
        input_data=input_data,
    )
    assert result.get("is_violation") is True
    assert result.get("action") == "SKIPPED_ALLOWLIST"
    assert result.get("reason") == "Approved genie space"
    assert result.get("severity") == "NONE"

    # Pending exception holds enforcement.
    input_data["allowlist_records"] = [
        {"resource_id": "test-genie", "status": "pending", "justification": "Pending genie space"}
    ]
    result = await provider.evaluate(
        policy_path="policies/genie_spaces.rego",
        query="data.databricks.governance.genie_spaces",
        input_data=input_data,
    )
    assert result.get("is_violation") is True
    assert result.get("action") == "PENDING_EXCEPTION"
    assert result.get("severity") == "MEDIUM"


@pytest.mark.asyncio
async def test_genie_space_outside_enterprise_prod_is_allowed():
    """Genie spaces are only gated in enterprise prod; elsewhere they pass."""
    provider = OpaProvider({"use_local_binary": True, "policies_dir": "policies"})

    if not provider.health_check():
        pytest.skip("OPA binary not found on path, skipping local eval test")

    input_data = {
        "workspace": {"name": "ws-domain-dev", "type": "domain", "environment": "dev"},
        "resource": {"id": "test-genie", "type": "genie_space"},
        "request_time": "2026-03-18T00:00:00Z",
        "allowlist_records": [],
    }
    result = await provider.evaluate(
        policy_path="policies/genie_spaces.rego",
        query="data.databricks.governance.genie_spaces",
        input_data=input_data,
    )
    assert result.get("is_violation") is False
    assert result.get("action") == "ALLOW"


@pytest.mark.asyncio
async def test_lakebase_requires_allowlist_in_enterprise_prod():
    """A Lakebase database instance in enterprise prod must be allowlisted, like
    apps/genie: no exception -> KILL/HIGH; approved -> SKIPPED_ALLOWLIST/NONE;
    pending -> PENDING_EXCEPTION/MEDIUM."""
    provider = OpaProvider({"use_local_binary": True, "policies_dir": "policies"})

    if not provider.health_check():
        pytest.skip("OPA binary not found on path, skipping local eval test")

    input_data = {
        "workspace": {"name": "ws-enterprise-prod", "type": "enterprise", "environment": "prod"},
        "resource": {"id": "edh-ssc-prod-v5", "type": "lakebase"},
        "request_time": "2026-03-18T00:00:00Z",
        "allowlist_records": [],
    }

    result = await provider.evaluate(
        policy_path="policies/lakebase.rego",
        query="data.databricks.governance.lakebase",
        input_data=input_data,
    )
    assert result.get("is_violation") is True
    assert result.get("action") == "KILL"
    assert result.get("severity") == "HIGH"

    # Approved allowlist exception suppresses the kill.
    input_data["allowlist_records"] = [
        {"resource_id": "edh-ssc-prod-v5", "status": "approved", "justification": "Approved lakebase"}
    ]
    result = await provider.evaluate(
        policy_path="policies/lakebase.rego",
        query="data.databricks.governance.lakebase",
        input_data=input_data,
    )
    assert result.get("is_violation") is True
    assert result.get("action") == "SKIPPED_ALLOWLIST"
    assert result.get("reason") == "Approved lakebase"
    assert result.get("severity") == "NONE"

    # Pending exception holds enforcement.
    input_data["allowlist_records"] = [
        {"resource_id": "edh-ssc-prod-v5", "status": "pending", "justification": "Pending lakebase"}
    ]
    result = await provider.evaluate(
        policy_path="policies/lakebase.rego",
        query="data.databricks.governance.lakebase",
        input_data=input_data,
    )
    assert result.get("is_violation") is True
    assert result.get("action") == "PENDING_EXCEPTION"
    assert result.get("severity") == "MEDIUM"


@pytest.mark.asyncio
async def test_lakebase_outside_enterprise_prod_is_allowed():
    """Lakebase instances are only gated in enterprise prod; elsewhere they pass."""
    provider = OpaProvider({"use_local_binary": True, "policies_dir": "policies"})

    if not provider.health_check():
        pytest.skip("OPA binary not found on path, skipping local eval test")

    input_data = {
        "workspace": {"name": "ws-domain-prod", "type": "domain", "environment": "prod"},
        "resource": {"id": "edh-ssc-prod-v5", "type": "lakebase"},
        "request_time": "2026-03-18T00:00:00Z",
        "allowlist_records": [],
    }
    result = await provider.evaluate(
        policy_path="policies/lakebase.rego",
        query="data.databricks.governance.lakebase",
        input_data=input_data,
    )
    assert result.get("is_violation") is False
    assert result.get("action") == "ALLOW"


@pytest.mark.asyncio
async def test_idle_app_outside_enterprise_prod_stops_without_revoke():
    """An idle app (>30 days) in a dev/test/domain workspace violates the idle rule
    and its remedy is a non-revoking STOP (not KILL) — the owner keeps access."""
    provider = OpaProvider({"use_local_binary": True, "policies_dir": "policies"})

    if not provider.health_check():
        pytest.skip("OPA binary not found on path, skipping local eval test")

    input_data = {
        "workspace": {"name": "ws-domain-dev", "type": "domain", "environment": "dev"},
        "resource": {"id": "idle-dev-app", "name": "idle-dev-app", "type": "app", "idle_days": 90},
        "request_time": "2026-03-18T00:00:00Z",
        "allowlist_records": [],
    }

    result = await provider.evaluate(
        policy_path="policies/apps.rego",
        query="data.databricks.governance.apps",
        input_data=input_data,
    )

    assert result.get("is_violation") is True
    assert result.get("action") == "STOP"
    assert result.get("severity") == "HIGH"


@pytest.mark.asyncio
async def test_non_idle_app_outside_enterprise_prod_is_allowed():
    """A non-idle app in a dev/test/domain workspace has nothing to enforce."""
    provider = OpaProvider({"use_local_binary": True, "policies_dir": "policies"})

    if not provider.health_check():
        pytest.skip("OPA binary not found on path, skipping local eval test")

    input_data = {
        "workspace": {"name": "ws-domain-dev", "type": "domain", "environment": "dev"},
        "resource": {"id": "active-dev-app", "name": "active-dev-app", "type": "app", "idle_days": 5},
        "request_time": "2026-03-18T00:00:00Z",
        "allowlist_records": [],
    }

    result = await provider.evaluate(
        policy_path="policies/apps.rego",
        query="data.databricks.governance.apps",
        input_data=input_data,
    )

    assert result.get("is_violation") is False
    assert result.get("action") == "ALLOW"
    assert result.get("severity") == "NONE"


@pytest.mark.asyncio
async def test_idle_app_in_enterprise_prod_is_killed_hosting_rule_wins():
    """In enterprise prod an idle app trips BOTH the hosting rule and the idle rule.
    The stricter KILL (stop + revoke) must win over the idle STOP."""
    provider = OpaProvider({"use_local_binary": True, "policies_dir": "policies"})

    if not provider.health_check():
        pytest.skip("OPA binary not found on path, skipping local eval test")

    input_data = {
        "workspace": {"name": "ws-enterprise-prod", "type": "enterprise", "environment": "prod"},
        "resource": {"id": "idle-prod-app", "name": "idle-prod-app", "type": "app", "idle_days": 90},
        "request_time": "2026-03-18T00:00:00Z",
        "allowlist_records": [],
    }

    result = await provider.evaluate(
        policy_path="policies/apps.rego",
        query="data.databricks.governance.apps",
        input_data=input_data,
    )

    assert result.get("is_violation") is True
    assert result.get("action") == "KILL"
    assert result.get("severity") == "HIGH"


@pytest.mark.asyncio
async def test_app_normal_name_dev_workspace_is_allowed():
    """An app with a normal name in a dev workspace passes all rules."""
    provider = OpaProvider({"use_local_binary": True, "policies_dir": "policies"})

    if not provider.health_check():
        pytest.skip("OPA binary not found on path, skipping local eval test")

    input_data = {
        "workspace": {"name": "ws-domain-dev", "type": "domain", "environment": "dev"},
        "resource": {"id": "my-normal-app", "name": "my-normal-app", "type": "app", "idle_days": 5},
        "request_time": "2026-03-18T00:00:00Z",
        "allowlist_records": [],
    }

    result = await provider.evaluate(
        policy_path="policies/apps.rego",
        query="data.databricks.governance.apps",
        input_data=input_data,
    )

    assert result.get("is_violation") is False
    assert result.get("action") == "ALLOW"
    assert result.get("severity") == "NONE"


# ---------------------------------------------------------------------------
# New-app approval rule (new_app_not_allowlisted): any environment, apps created
# on or after the admin-set cutoff must be on the allowlist.
# ---------------------------------------------------------------------------
_NEW_APP_CUTOFF = "2026-12-01T00:00:00Z"


def _new_app_input(env="dev", ws_type="domain", create_time="2026-12-05T10:00:00.123Z",
                   cutoff=_NEW_APP_CUTOFF, allowlist=None):
    return {
        "workspace": {"name": f"ws-{ws_type}-{env}", "type": ws_type, "environment": env},
        "resource": {"id": "brand-new-app", "name": "brand-new-app", "type": "app", "create_time": create_time},
        "request_time": "2026-12-07T00:00:00Z",
        "allowlist_records": allowlist or [],
        "policy_settings": {"new_app_cutoff": cutoff},
    }


async def _eval_apps(input_data):
    provider = OpaProvider({"use_local_binary": True, "policies_dir": "policies"})
    if not provider.health_check():
        pytest.skip("OPA binary not found on path, skipping local eval test")
    return await provider.evaluate(
        policy_path="policies/apps.rego",
        query="data.databricks.governance.apps",
        input_data=input_data,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["dev", "test", "prod"])
async def test_new_app_not_on_allowlist_is_stopped_in_any_domain_environment(env):
    result = await _eval_apps(_new_app_input(env=env))
    assert result.get("is_violation") is True
    assert result.get("action") == "STOP"
    assert result.get("severity") == "HIGH"
    assert result.get("failed_rules") == ["new_app_not_allowlisted"]


@pytest.mark.asyncio
async def test_new_app_in_enterprise_prod_hosting_kill_still_wins():
    result = await _eval_apps(_new_app_input(env="prod", ws_type="enterprise"))
    assert result.get("action") == "KILL"
    assert result.get("failed_rules") == ["new_app_not_allowlisted", "no_apps_enterprise_prod"]


@pytest.mark.asyncio
async def test_app_created_before_cutoff_is_not_a_new_app():
    result = await _eval_apps(_new_app_input(create_time="2026-11-30T23:59:59Z"))
    assert result.get("is_violation") is False
    assert result.get("action") == "ALLOW"
    assert "new_app_not_allowlisted" not in (result.get("applies") or [])


@pytest.mark.asyncio
@pytest.mark.parametrize("cutoff,create_time", [("", "2026-12-05T10:00:00Z"), (_NEW_APP_CUTOFF, "")])
async def test_new_app_rule_off_without_cutoff_or_create_time(cutoff, create_time):
    result = await _eval_apps(_new_app_input(cutoff=cutoff, create_time=create_time))
    assert result.get("is_violation") is False
    assert result.get("action") == "ALLOW"


@pytest.mark.asyncio
async def test_new_app_rule_off_when_policy_settings_absent():
    data = _new_app_input()
    del data["policy_settings"]
    result = await _eval_apps(data)
    assert result.get("action") == "ALLOW"


@pytest.mark.asyncio
async def test_new_app_on_allowlist_is_left_running():
    approved = [{"resource_id": "brand-new-app", "status": "approved", "expires_at": None, "justification": "Reviewed"}]
    result = await _eval_apps(_new_app_input(allowlist=approved))
    assert result.get("action") == "SKIPPED_ALLOWLIST"
    assert result.get("severity") == "NONE"

    pending = [{"resource_id": "brand-new-app", "status": "pending", "expires_at": None, "justification": "Asked"}]
    result = await _eval_apps(_new_app_input(allowlist=pending))
    assert result.get("action") == "PENDING_EXCEPTION"

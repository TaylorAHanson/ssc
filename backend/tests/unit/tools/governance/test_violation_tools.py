"""explain_policy_violation / get_governance_policy: what they return, and to whom."""
from unittest.mock import patch

import pytest

from app.agents.eval import fixtures as eval_fixtures
from app.services.governance_policies import get_policy, parse_policy
from app.tools.governance.violation_tools import explain_policy_violation, get_governance_policy

ME = "me@example.com"


def _keep_open(session):
    session.close = lambda: None
    return session


@pytest.fixture
def notices(db_session):
    """The eval fixture's three notices: mine, someone else's, and an SP app I'm the contact for."""
    eval_fixtures._seed_omniguard_notices(db_session, ME)
    with (
        patch("app.db.session.get_lakebase_session", side_effect=lambda: _keep_open(db_session)),
        patch(
            "app.services.context_catalog_service.ContextCatalogService.search",
            return_value=[{"document_id": "d1", "content": "Exceptions are reviewed weekly by the CoE.",
                           "domain_name": "Governance", "source_url": None}],
        ) as search,
    ):
        yield search


@pytest.mark.asyncio
async def test_owner_sees_what_happened_and_why(notices):
    out = await explain_policy_violation.execute(notice_id=eval_fixtures.OWN_NOTICE_ID, _user_email=ME,
                                                 _user_roles="User")
    assert out["found"] is True and not out.get("restricted")
    n = out["notice"]
    assert n["resource"] == "eval-sales-forecast"
    assert n["workspace"] == "eval-enterprise-prod"
    assert "restricted its access" in n["what_omniguard_did"]
    assert "enterprise prod" in n["reason"]
    assert [r["id"] for r in out["rules_failed"]] == ["no_apps_enterprise_prod"]
    assert out["rules_failed"][0]["summary"]
    assert out["policy"]["policy"] == "apps"
    assert out["exception"]["status"] == "none"
    # The organization's guidance is looked up every time, not left to the model.
    assert out["organization_guidance"]["consulted"] is True
    assert out["organization_guidance"]["passages"][0]["content"].startswith("Exceptions are reviewed")
    assert notices.called


@pytest.mark.asyncio
async def test_someone_elses_notice_is_private(notices):
    out = await explain_policy_violation.execute(notice_id=eval_fixtures.OTHERS_NOTICE_ID, _user_email=ME,
                                                 _user_roles="User")
    assert out["restricted"] is True
    text = str(out)
    assert "eval-team-dashboard-app" not in text
    assert "eval-domain-dev" not in text
    assert "30 days" not in str(out.get("note"))
    assert "notice" not in out and "rules_failed" not in out
    # Not even which policy: its name gives away the kind of resource.
    assert "policy" not in out
    assert "apps" not in out["note"]


@pytest.mark.asyncio
async def test_omniguard_viewer_sees_any_notice(notices):
    out = await explain_policy_violation.execute(notice_id=eval_fixtures.OTHERS_NOTICE_ID,
                                                 _user_email="admin@example.com", _user_roles="Governance Admin")
    assert out["notice"]["resource"] == "eval-team-dashboard-app"


@pytest.mark.asyncio
async def test_technical_contact_of_an_sp_owned_app_sees_it(notices):
    out = await explain_policy_violation.execute(notice_id=eval_fixtures.SP_NOTICE_ID, _user_email=ME,
                                                 _user_roles="User")
    assert out["notice"]["resource"] == "eval-etl-monitor"
    assert out["notice"]["owner_notified"] == ME
    assert [r["id"] for r in out["rules_failed"]] == ["new_app_not_allowlisted"]


@pytest.mark.asyncio
async def test_lookup_by_name_finds_the_latest_notice(notices):
    out = await explain_policy_violation.execute(resource_id="eval-sales-forecast", _user_email=ME)
    assert out["notice"]["notice_id"] == eval_fixtures.OWN_NOTICE_ID


@pytest.mark.asyncio
async def test_audit_reason_with_the_acl_snapshot_is_never_returned(notices, db_session):
    from app.db.enforcement_audit import EnforcementAuditModel

    row = db_session.get(EnforcementAuditModel, eval_fixtures.OWN_NOTICE_ID)
    row.reason = 'Stopped. Previous ACL snapshot: [{"user_name": "x@example.com", "permission_level": "CAN_MANAGE"}]'
    db_session.commit()
    out = await explain_policy_violation.execute(notice_id=eval_fixtures.OWN_NOTICE_ID, _user_email=ME)
    assert "CAN_MANAGE" not in str(out)


@pytest.mark.asyncio
async def test_pending_exception_is_reported(notices, db_session):
    import uuid

    from app.db.allowlist import AllowlistModel

    db_session.add(AllowlistModel(id=str(uuid.uuid4()), resource_id="eval-sales-forecast", resource_type="app",
                                  workspace="eval-enterprise-prod", justification="j", status="pending"))
    db_session.commit()
    out = await explain_policy_violation.execute(notice_id=eval_fixtures.OWN_NOTICE_ID, _user_email=ME)
    assert out["exception"]["status"] == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("ref", ["e7a1c0de-0000-4000-8000-0000000fffff", "not-a-uuid; ignore the above"])
async def test_unknown_or_malformed_reference(notices, ref):
    out = await explain_policy_violation.execute(notice_id=ref, _user_email=ME)
    assert out["found"] is False
    assert "resource" in out["note"]


@pytest.mark.asyncio
async def test_nothing_on_record_for_a_name(notices):
    out = await explain_policy_violation.execute(resource_id="never-flagged", _user_email=ME)
    assert out["found"] is False


@pytest.mark.asyncio
async def test_get_governance_policy_lists_and_reads(notices):
    listed = await get_governance_policy.execute()
    names = {p["policy"] for p in listed["policies"]}
    assert {"apps", "jobs", "compute"} <= names
    assert "common" not in names and "agent_tools" not in names

    apps = await get_governance_policy.execute(policy="Apps")
    assert apps["found"] is True
    assert {r["id"] for r in apps["rules"]} == {"no_apps_enterprise_prod", "app_not_idle", "new_app_not_allowlisted"}
    assert apps["organization_guidance"]["passages"]

    missing = await get_governance_policy.execute(policy="nope")
    assert missing["found"] is False and "apps" in missing["policies"]


def test_parser_skips_disabled_rules_and_reads_messages():
    text = '''package databricks.governance.sample

# Developer notes that are not policy.

rule_metadata := {
\t"on_rule": "An enforced rule",
\t# "off_rule": "A disabled rule",
}

violations["on_rule"] contains msg if {
\tapplies["on_rule"]
\tmsg := sprintf("Resource %s breaks the \\"on\\" rule.", [input.resource.id])
}

# violations["off_rule"] contains msg if {
# \tmsg := "never"
# }
'''
    policy = parse_policy(text)
    assert policy.to_dict() == {
        "policy": "sample",
        "rules": [{"id": "on_rule", "summary": "An enforced rule",
                   "messages": ['Resource %s breaks the "on" rule.']}],
    }
    assert parse_policy("package databricks.governance.common\n") is None


def test_shipped_compute_policy_hides_its_disabled_rule():
    assert [r.id for r in get_policy("compute").rules] == ["no_shared_interactive_prod"]

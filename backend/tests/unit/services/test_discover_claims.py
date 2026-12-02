"""Claim this data / Release claim: what Discover offers, filing, and the data_claim workflow's steps.

The metadata change service is stubbed (it has its own tests); domains, assets, the
request row and its facts are real, in the test database.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api.v1 import data_assets as routes
from app.core.exceptions import PermanentError
from app.db import RequestModel
from app.db.data_asset import DataAssetModel
from app.services import discover_claims as dc
from app.services import discover_domains as dd
from app.services.metadata.types import (
    AuthzDecision,
    ChangeItem,
    ChangePreview,
    ChangeResult,
    ChangeSet,
    Finding,
    ItemDecision,
)
from app.state_machines.facts import add_fact, get_latest_fact
from app.workflows.graphs.specs import SPECS
from app.workflows.spec_loader import lint_step_tool_args, spec_from_dict
from tests.factories.discover_domain_factory import add_domain


def _user(email="cam@example.com", groups=(), name="Cam Claimer", roles=()):
    return SimpleNamespace(email=email, full_name=name, entitlements=[email, *groups], roles=list(roles))


CAM = _user()
DANA = {"id": 1, "name": "Dana Domain", "email": "dana@example.com", "kind": "user"}
PAT = {"id": 2, "name": "Pat Planner", "email": "pat@example.com", "kind": "user"}
CAM_OWNER = {"id": 3, "name": "Cam Claimer", "email": "cam@example.com", "kind": "user"}
FORECASTERS = {"id": 4, "name": "forecasters", "kind": "group"}


@pytest.fixture
def domains(db_session):
    sc = add_domain(db_session, "supplychain", business_owners=[DANA])
    add_domain(db_session, "supplychain/procurement", parent=sc, business_owners=[CAM_OWNER])
    add_domain(db_session, "supplychain/planning", parent=sc, business_owners=[PAT])
    add_domain(db_session, "supplychain/logistics", parent=sc)
    add_domain(db_session, "supplychain/forecasting", parent=sc, business_owners=[FORECASTERS])
    fin = add_domain(db_session, "finance")
    add_domain(db_session, "finance/revenue", parent=fin)
    return sc


def _asset(db, *, tags=("supplychain",), type_="MANAGED", id_="main.sc.orders", scope=None):
    catalog, schema, table = id_.split(".")
    asset = DataAssetModel(id=id_, catalog=catalog, schema=schema, table_name=table, type=type_,
                           tags=list(tags), scope_tag_keys=scope)
    db.add(asset)
    db.flush()
    return asset


def _targets(opts):
    return {t["tag_key"]: t for t in opts["targets"]}


# --- What Discover offers ----------------------------------------------------------------


def test_an_asset_in_a_domain_but_no_subdomain_can_be_claimed_into_its_subdomains(db_session, domains):
    opts = dc.options(db_session, _asset(db_session), CAM)

    assert opts["action"] == "claim" and opts["reason"] is None
    targets = _targets(opts)
    assert set(targets) == {"supplychain/procurement", "supplychain/planning", "supplychain/logistics",
                            "supplychain/forecasting"}
    assert targets["supplychain/procurement"]["yours"] and targets["supplychain/procurement"]["claimable"]
    assert targets["supplychain/logistics"]["unowned"] and targets["supplychain/logistics"]["claimable"]
    assert not targets["supplychain/planning"]["claimable"]
    assert targets["supplychain/planning"]["why_not"] == "Owned by Pat Planner."
    # Yours first, then unowned ones.
    assert [t["tag_key"] for t in opts["targets"]][:2] == ["supplychain/procurement", "supplychain/logistics"]


def test_a_group_owner_counts_for_its_members(db_session, domains):
    opts = dc.options(db_session, _asset(db_session), _user(groups=["Forecasters"]))
    assert _targets(opts)["supplychain/forecasting"]["yours"]


def test_data_in_other_can_be_claimed_into_any_domains_subdomains(db_session, domains):
    opts = dc.options(db_session, _asset(db_session, tags=()), CAM)
    assert opts["action"] == "claim"
    assert "finance/revenue" in _targets(opts) and "supplychain/procurement" in _targets(opts)


def test_data_in_a_subdomain_offers_release_only_where_the_tag_is_its_own(db_session, domains):
    own = dc.options(db_session, _asset(db_session, tags=["supplychain/procurement"]), CAM)
    assert own["action"] == "release" and own["targets"] == []
    assert own["subdomains"][0]["releasable"]

    inherited = dc.options(db_session, _asset(db_session, tags=[], id_="main.sc.lines",
                                              scope={"schema": ["supplychain/procurement"]}), CAM)
    assert not inherited["subdomains"][0]["releasable"]
    assert "schema's or catalog's tag" in inherited["subdomains"][0]["why_not"]

    someone_else = dc.options(db_session, _asset(db_session, tags=["supplychain/planning"], id_="main.sc.plan"),
                              CAM)
    assert not someone_else["subdomains"][0]["releasable"]


def test_only_unity_catalog_tables_and_views_can_be_claimed(db_session, domains):
    opts = dc.options(db_session, _asset(db_session, type_="dataset"), CAM)
    assert opts["action"] is None and "Only tables" in opts["reason"]


# --- Filing ------------------------------------------------------------------------------


def _file(db, asset, subdomain="supplychain/procurement", action="claim", user=CAM, reason="We build it"):
    return dc.file_request(db, asset=asset, user=user, action=action, subdomain=subdomain, reason=reason)


def test_filing_a_claim_records_what_was_checked(db_session, domains):
    row = _file(db_session, _asset(db_session))

    assert row.type == "data_claim"
    assert row.title == "Claim data: main.sc.orders → supplychain/procurement"
    ctx = row.state_context
    assert ctx["action"] == "claim" and ctx["subdomain"] == "supplychain/procurement"
    assert ctx["_asset_id"] == "main.sc.orders" and ctx["requested_by_email"] == "cam@example.com"
    filed = get_latest_fact(db_session, row.id, dc.FILED_FACT).event_data
    assert filed["owns_target"] is True and filed["owns_parent"] is False


def test_an_open_claim_is_shown_and_blocks_a_second_one(db_session, domains):
    asset = _asset(db_session)
    first = _file(db_session, asset)

    assert dc.options(db_session, asset, CAM)["pending"]["request_id"] == first.id
    with pytest.raises(dc.ClaimError) as err:
        _file(db_session, asset, subdomain="supplychain/logistics")
    assert err.value.status == 409


def test_someone_elses_subdomain_cannot_be_claimed_into(db_session, domains):
    with pytest.raises(dc.ClaimError) as err:
        _file(db_session, _asset(db_session), subdomain="supplychain/planning")
    assert err.value.status == 403 and "Pat Planner" in err.value.message


def test_release_is_refused_for_data_not_in_a_subdomain(db_session, domains):
    with pytest.raises(dc.ClaimError) as err:
        _file(db_session, _asset(db_session), action="release")
    assert err.value.status == 409


# --- prepare -------------------------------------------------------------------------------


def _preview(*, sensitive=(), deny=None, items=1):
    item = ChangeItem(fqn_key="main.sc.orders", name="main.sc.orders", securable_type="table", field="tag",
                      key="supplychain/procurement", action="set")
    findings = [Finding(code="policy", severity="deny", message=deny)] if deny else []
    decisions = [ItemDecision(item=item, decision=AuthzDecision(sensitive_reasons=list(sensitive)),
                              findings=findings)] * items
    return ChangePreview(items=decisions, blocked=bool(deny), report_markdown="| tag | change |")


@pytest.fixture
def cached_owners():
    """The Domains API is out of reach in tests, so prepare uses the owners the sync cached."""
    with patch.object(dc, "_sp_client", side_effect=RuntimeError("no workspace in tests")):
        yield


def test_prepare_routes_a_claim_to_the_domains_business_owners(db_session, domains, cached_owners):
    row = _file(db_session, _asset(db_session), reason="We build it [click](http://evil)")
    with patch("app.services.metadata.changes.preview", return_value=_preview()) as preview:
        out = dc.prepare(db_session, row.id)

    op = preview.call_args.args[1].ops[0]
    assert op.op == "set_tags" and op.tags == {"supplychain/procurement": None}
    assert out["domain_approval_needed"] is True
    assert out["domain_approvers"] == ["dana@example.com"]
    assert out["owner_change_needed"] is False and out["sensitive"] is False
    # What the requester typed can't become a link on the approval card.
    assert "](http://evil)" not in out["report_markdown"]
    assert db_session.get(RequestModel, row.id).state_context[dc.PREPARED_CONTEXT_KEY]["subdomain"] == \
        "supplychain/procurement"


def test_a_domain_owner_claiming_needs_no_approval(db_session, domains, cached_owners):
    dana = _user(email="dana@example.com", name="Dana Domain")
    row = _file(db_session, _asset(db_session), subdomain="supplychain/logistics", user=dana)
    with patch("app.services.metadata.changes.preview", return_value=_preview()):
        out = dc.prepare(db_session, row.id)
    assert out["domain_approval_needed"] is False
    assert out["owner_change_needed"] is True  # logistics has no business owner


def test_with_no_domain_owner_the_fallback_group_approves(db_session, domains, cached_owners, monkeypatch):
    monkeypatch.setattr("app.core.config.settings.DISCOVER_CLAIM_APPROVER_GROUP", "data-stewards")
    row = _file(db_session, _asset(db_session, tags=["finance"]), subdomain="finance/revenue")
    with patch("app.services.metadata.changes.preview", return_value=_preview()):
        out = dc.prepare(db_session, row.id)
    assert out["domain_approvers"] == ["data-stewards"]


def test_prepare_refuses_a_claim_edited_after_filing(db_session, domains, cached_owners):
    row = _file(db_session, _asset(db_session))
    row.state_context = {**row.state_context, "subdomain": "supplychain/planning"}
    db_session.commit()
    with pytest.raises(PermanentError, match="edited after it was filed"):
        dc.prepare(db_session, row.id)


def test_prepare_refuses_a_request_not_filed_from_the_catalog_page(db_session, domains):
    from app.models.request import RequestCreate
    from app.services.request_service import RequestService

    row = RequestService.create_request(db_session, RequestCreate(
        type="data_claim", title="x", requester_email="cam@example.com",
        metadata={"_asset_id": "main.sc.orders", "action": "claim", "subdomain": "supplychain/planning"}))
    with pytest.raises(PermanentError, match="wasn't filed from the catalog page"):
        dc.prepare(db_session, row.id)


def test_prepare_refuses_when_someone_claimed_it_first(db_session, domains, cached_owners):
    asset = _asset(db_session)
    row = _file(db_session, asset)
    asset.tags = ["supplychain", "supplychain/planning"]
    db_session.commit()
    with pytest.raises(PermanentError, match="already in the subdomain"):
        dc.prepare(db_session, row.id)


def test_prepare_refuses_when_an_unowned_subdomain_got_an_owner(db_session, domains):
    row = _file(db_session, _asset(db_session), subdomain="supplychain/logistics")
    with patch.object(dc, "_live_owners", return_value=((dd.Owner(id=2, name="Pat Planner"),), True)):
        with pytest.raises(PermanentError, match="now has a business owner"):
            dc.prepare(db_session, row.id)


def test_a_tag_policy_that_blocks_the_tag_fails_the_claim(db_session, domains, cached_owners):
    row = _file(db_session, _asset(db_session))
    with patch("app.services.metadata.changes.preview", return_value=_preview(deny="Key not allowed here.")):
        with pytest.raises(PermanentError, match="Key not allowed here"):
            dc.prepare(db_session, row.id)


def test_a_sensitive_tag_asks_governance_too(db_session, domains, cached_owners, monkeypatch):
    monkeypatch.setattr("app.core.config.settings.METADATA_GOVERNANCE_APPROVER_GROUP", "governance")
    row = _file(db_session, _asset(db_session))
    with patch("app.services.metadata.changes.preview", return_value=_preview(sensitive=["Production."])):
        out = dc.prepare(db_session, row.id)
    assert out["sensitive"] is True and out["governance_approvers"] == ["governance"]


def test_a_subdomain_owner_releasing_their_own_data_needs_no_approval(db_session, domains):
    row = _file(db_session, _asset(db_session, tags=["supplychain/procurement"]), action="release")
    with patch("app.services.metadata.changes.preview", return_value=_preview()) as preview:
        out = dc.prepare(db_session, row.id)
    op = preview.call_args.args[1].ops[0]
    assert op.op == "unset_tags" and op.keys == ["supplychain/procurement"]
    assert out["domain_approval_needed"] is False and out["owner_change_needed"] is False


# --- record and set_owner -----------------------------------------------------------------


def _prepared(db, asset, **kw):
    row = _file(db, asset, **kw)
    with patch.object(dc, "_sp_client", side_effect=RuntimeError("offline")), \
            patch("app.services.metadata.changes.preview", return_value=_preview()):
        dc.prepare(db, row.id)
    return row


def test_record_writes_the_tag_as_the_app_once_per_request(db_session, domains):
    row = _prepared(db_session, _asset(db_session))
    add_fact(db_session, row.id, "approval_received", {"approved_by": "dana@example.com"})
    result = ChangeResult(status="committed", preview=ChangePreview(),
                          change_set=ChangeSet(id="cs-1", actor="system", source="system"))
    with patch("app.services.metadata.changes.submit", return_value=result) as submit:
        out = dc.record(db_session, row.id)

    ask, actor = submit.call_args.args[1], submit.call_args.args[2]
    assert actor.actor_type == "system"
    assert ask.idempotency_key == f"data-claim:{row.id}"
    assert ask.ops[0].tags == {"supplychain/procurement": None}
    assert "approved by dana@example.com" in ask.reason and "cam@example.com" in ask.reason
    assert out["change_set_id"] == "cs-1" and out["status"] == "committed"


def test_record_refuses_a_prepared_claim_that_was_edited(db_session, domains):
    row = _prepared(db_session, _asset(db_session))
    ctx = dict(row.state_context)
    ctx[dc.PREPARED_CONTEXT_KEY] = {**ctx[dc.PREPARED_CONTEXT_KEY], "subdomain": "supplychain/planning"}
    row.state_context = ctx
    db_session.commit()
    with pytest.raises(PermanentError, match="edited after it was prepared"):
        dc.record(db_session, row.id)


def _client(owner_ids=(), user_id="42"):
    client = MagicMock()
    client.api_client.do.side_effect = lambda method, path, **kw: (
        {"domain_id": "dom-supplychain/logistics", "tag_key": "supplychain/logistics",
         "business_owner_ids": list(owner_ids)} if method == "GET" else {})
    client.users.list.return_value = [SimpleNamespace(id=user_id)]
    return client


def test_set_owner_adds_the_claimer_through_the_domains_api(db_session, domains):
    row = _prepared(db_session, _asset(db_session), subdomain="supplychain/logistics")
    client = _client(owner_ids=["7"])
    with patch.object(dc, "_sp_client", return_value=client):
        out = dc.set_owner(db_session, row.id)

    assert out["needs_manual"] is False
    patch_call = client.api_client.do.call_args_list[-1]
    assert patch_call.args[0] == "PATCH"
    assert patch_call.kwargs["query"] == {"update_mask": "business_owner_ids"}
    assert patch_call.kwargs["body"]["business_owner_ids"] == [7, 42]  # nobody is removed
    assert 'userName eq "cam@example.com"' in client.users.list.call_args.kwargs["filter"]


def test_set_owner_hands_over_to_a_person_when_the_api_says_no(db_session, domains):
    row = _prepared(db_session, _asset(db_session), subdomain="supplychain/logistics")
    client = _client()
    client.api_client.do.side_effect = PermissionError("MANAGE DISCOVER required")
    with patch.object(dc, "_sp_client", return_value=client):
        out = dc.set_owner(db_session, row.id)
    assert out["needs_manual"] is True and "MANAGE DISCOVER" in out["message"]


def test_set_owner_does_nothing_when_no_owner_change_was_approved(db_session, domains):
    row = _prepared(db_session, _asset(db_session))
    with patch.object(dc, "_sp_client") as client:
        assert dc.set_owner(db_session, row.id)["needs_manual"] is False
    client.assert_not_called()


# --- API -------------------------------------------------------------------------------------


def test_the_api_offers_and_files_claims(db_session, domains):
    _asset(db_session)
    opts = routes.get_claim_options(asset_id="main.sc.orders", current_user=CAM, db=db_session)
    assert opts["action"] == "claim"

    body = routes.ClaimDataBody(asset_id="main.sc.orders", action="claim", subdomain="supplychain/procurement")
    out = routes.claim_data(body=body, current_user=CAM, db=db_session)
    assert out["request_id"].startswith("req-")

    with pytest.raises(HTTPException) as err:
        routes.claim_data(body=body, current_user=CAM, db=db_session)
    assert err.value.status_code == 409


def test_the_api_hides_unknown_assets(db_session, domains):
    with pytest.raises(HTTPException) as err:
        routes.get_claim_options(asset_id="main.sc.nope", current_user=CAM, db=db_session)
    assert err.value.status_code == 404


# --- The workflow is data ----------------------------------------------------------------------


def test_the_bundled_workflow_prepares_gates_records_then_sets_the_owner():
    spec = SPECS["data_claim"]
    compiled = spec_from_dict(spec)
    assert [s.name for s in compiled.stages] == [
        "prepare", "domain_owner_approval", "governance_approval", "record", "set_owner", "set_owner_manually"]
    assert lint_step_tool_args(spec) == []
    gate = compiled.stages[1]
    assert gate.auto_approve({"domain_approval_needed": False})
    assert not gate.auto_approve({"domain_approval_needed": True})
    assert not gate.auto_approve({})  # unknown means ask
    assert gate.approvers_from({"domain_approvers": ["dana@example.com"]}) == ["dana@example.com"]
    assert compiled.stages[4].run_if({"owner_change_needed": True})
    assert not compiled.stages[4].run_if({})


# --- Domain owners as the sync caches them -----------------------------------------------------


def test_an_owner_is_approved_by_email_or_group_name():
    assert dd.Owner(id=1, name="Dana", email="dana@example.com", kind="user").approver == "dana@example.com"
    assert dd.Owner(id=4, name="forecasters", kind="group").approver == "forecasters"
    assert dd.Owner(id=5, name="etl-sp", kind="service_principal").approver is None


# --- After approval --------------------------------------------------------------------------


def test_an_approved_claim_waits_for_the_sync_and_shows_a_refused_tag(db_session, domains):
    from app.db.metadata import MetadataObjectModel

    asset = _asset(db_session)
    row = _file(db_session, asset)
    row.status = "completed"
    db_session.add(MetadataObjectModel(
        id="obj-1", fqn_key="main.sc.orders", securable_type="table", catalog="main", schema_name="sc",
        object_name="orders", display_name="main.sc.orders", last_apply_status="failed",
        last_apply_error="INVALID_PARAMETER_VALUE: tag key contains '/'"))
    db_session.commit()

    waiting = dc.options(db_session, asset, CAM)["awaiting_sync"]
    assert waiting["request_id"] == row.id and waiting["apply_status"] == "failed"
    assert "contains '/'" in waiting["apply_error"]

    asset.tags = ["supplychain/procurement"]
    db_session.commit()
    assert dc.options(db_session, asset, CAM)["awaiting_sync"] is None

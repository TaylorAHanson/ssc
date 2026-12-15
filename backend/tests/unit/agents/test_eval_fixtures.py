"""Eval cases can seed rows while they run, and the policy-violation suite is wired up."""
import asyncio
from unittest.mock import patch

import pytest

from app.agents.eval import fixtures as eval_fixtures
from app.agents.eval.library import LibraryError, load_suites, parse_suite
from app.agents.prompts import POLICY_VIOLATION_INSTRUCTIONS, _get_policy_violation_section
from app.db.enforcement_audit import EnforcementAuditModel


def _suite(case_extra):
    return {
        "suite": "s",
        "cases": [{"id": "c", "question": "q?", "expected": "e", **case_extra}],
    }


def test_fixtures_parse_and_unknown_names_are_rejected():
    suite = parse_suite(_suite({"fixtures": ["omniguard_notices"]}))
    assert suite.cases[0].fixtures == ["omniguard_notices"]
    with pytest.raises(LibraryError, match="unknown fixture"):
        parse_suite(_suite({"fixtures": ["nope"]}))


def test_policy_violation_suite_loads_and_seeds_what_it_names():
    suite = next(s for s in load_suites() if s.name == "policy-violations")
    ids = {c.id for c in suite.cases}
    assert {"pv-notice-link-owner", "pv-notice-not-owner", "pv-technical-contact", "pv-general-policy"} <= ids
    for case in suite.cases:
        text = " ".join(case.turns)
        if eval_fixtures.OWN_NOTICE_ID in text or eval_fixtures.OTHERS_NOTICE_ID in text:
            assert case.fixtures == ["omniguard_notices"], case.id


@pytest.mark.asyncio
async def test_case_fixtures_are_shared_and_removed_by_the_last_case(db_session):
    db_session.close = lambda: None  # the fixture closes its session; keep the test's open
    rows = lambda: db_session.query(EnforcementAuditModel).filter(  # noqa: E731
        EnforcementAuditModel.request_id == eval_fixtures._RUN_ID
    ).count()

    gate = asyncio.Event()

    async def case():
        async with eval_fixtures.case_fixtures(["omniguard_notices"], email="me@example.com"):
            assert rows() == 3
            await gate.wait()

    with patch("app.db.session.get_lakebase_session", side_effect=lambda: db_session):
        first = asyncio.create_task(case())
        second = asyncio.create_task(case())
        await asyncio.sleep(0.05)
        assert rows() == 3  # seeded once, not twice
        gate.set()
        await asyncio.gather(first, second)
    assert rows() == 0
    assert eval_fixtures._holders["omniguard_notices"] == 0


def test_policy_section_only_with_the_violation_tools():
    class T:
        def __init__(self, name):
            self.name = name

    assert _get_policy_violation_section([T("find_access")]) == ""
    section = _get_policy_violation_section([T("explain_policy_violation")])
    assert section == POLICY_VIOLATION_INSTRUCTIONS
    assert "search_context_catalog" in section and "organization_guidance" in section

"""Metadata Manager self-test: the pure rules that decide pass and fail, the verdict and the report."""
from datetime import datetime

import pytest

from app.services.metadata.selftest import checks
from app.services.metadata.selftest import model as m
from app.services.metadata.selftest.checks import GrantFacts
from app.services.metadata.types import ObjectKey, ObservedState, PlanOutcome


def manages_dev(catalog):
    return (catalog or "").lower().endswith("_dev")


def enforces_bronze(fqn_key):
    return fqn_key.split("::")[0].startswith("sales_dev.bronze.")


def obs(fqn_key, tags=None, comment=None):
    return ObservedState(fqn_key=fqn_key, key=ObjectKey.from_fqn_key(fqn_key), securable_type="table",
                         tags=tags or {}, comment=comment)


def outcome(fqn_key, operation, status="planned", **kw):
    return PlanOutcome(fqn_key=fqn_key, name=fqn_key.split("::")[0], securable_type="table", operation=operation,
                       sql=kw.pop("sql", f"ALTER ... {fqn_key}"), status=status, **kw)


# --- Scope gates ----------------------------------------------------------------------


def scope(**kw):
    args = dict(mode="enforce", blocked_reason=None, managed_patterns=["*_dev"], enforce_patterns=["sales_dev.bronze"],
                scope_catalogs=["sales_dev"], forbidden=["*_prd"], test_schema="sales_dev.bronze",
                enforces=enforces_bronze, manages=manages_dev)
    args.update(kw)
    return checks.scope_findings(**args)


def test_a_narrow_enforce_on_one_schema_passes_every_scope_gate():
    assert {k: v[0] for k, v in scope().items()} == {
        "mode": "pass", "catalogs": "pass", "schemas": "pass", "test_schema": "pass"}


@pytest.mark.parametrize("kw, gate, status", [
    ({"mode": "plan"}, "mode", "fail"),
    ({"blocked_reason": "Enforce only in these schemas is blank"}, "mode", "fail"),
    ({"managed_patterns": ["*"]}, "catalogs", "fail"),
    ({"managed_patterns": []}, "catalogs", "fail"),
    ({"scope_catalogs": ["sales_dev", "sales_prd"]}, "catalogs", "fail"),
    ({"enforce_patterns": []}, "schemas", "fail"),
    ({"enforce_patterns": ["*"]}, "schemas", "warn"),
    ({"enforce_patterns": ["sales_dev.bronze", "finance_prd.raw"]}, "schemas", "warn"),
    ({"test_schema": "sales_dev.silver"}, "test_schema", "fail"),
    ({"test_schema": "finance_prd.raw"}, "test_schema", "fail"),
])
def test_scope_gates_flag_wide_or_wrong_settings(kw, gate, status):
    assert scope(**kw)[gate][0] == status


def test_schema_choices_are_exact_schemas_in_managed_catalogs():
    assert checks.schema_choices(["sales_dev.bronze", "sales_dev.*_raw", "*", "fin_prd.x"], manages_dev) == [
        "sales_dev.bronze"]


# --- Grants ---------------------------------------------------------------------------


def grants(**kw):
    facts = GrantFacts(principal="app-123", groups=["gov-sps"],
                       catalogs={"sales_dev": {"USE_CATALOG", "APPLY_TAG", "MANAGE", "BROWSE", "SELECT", "MODIFY"},
                                 "sales_prd": {"BROWSE", "USE_CATALOG"}},
                       catalog_owners={"sales_dev": "someone", "sales_prd": "someone"})
    for k, v in kw.items():
        setattr(facts, k, v)
    return checks.evaluate_grants(facts, manages=manages_dev, forbidden=["*_prd"], test_catalog="sales_dev")


def test_write_grants_only_on_managed_catalogs_pass():
    judged = grants()
    assert judged["outside"][0] == "pass" and judged["inside"][0] == "pass"


@pytest.mark.parametrize("kw", [
    {"catalogs": {"sales_dev": {"APPLY_TAG", "MANAGE", "USE_CATALOG"}, "sales_prd": {"APPLY_TAG"}}},
    {"catalogs": {"sales_dev": {"APPLY_TAG", "MANAGE", "USE_CATALOG"}, "other": {"ALL_PRIVILEGES"}}},
    {"catalog_owners": {"sales_dev": "x", "sales_prd": "gov-sps"}},
    {"metastore_privileges": {"MANAGE"}},
    {"metastore_owner": "app-123"},
    {"schema_grants": [("sales_prd", "gold", "APPLY TAG")]},
    {"table_grants": [("sales_prd", "gold", "orders", "MANAGE")]},
    {"table_grants": [("sales_prd", "gold", "orders", "MODIFY")]},
    {"owned_schemas": [("finance", "raw")]},
    {"owned_tables": [("sales_prd", "gold", "orders")]},
])
def test_any_write_path_outside_the_managed_catalogs_fails(kw):
    assert grants(**kw)["outside"][0] == "fail"


def test_unreadable_catalog_grants_warn_rather_than_pass():
    assert grants(unreadable={"weird": "PERMISSION_DENIED"})["outside"][0] == "warn"


def test_missing_apply_tag_on_the_test_catalog_fails_inside():
    judged = grants(catalogs={"sales_dev": {"USE_CATALOG", "BROWSE"}})
    assert judged["inside"][0] == "fail" and "APPLY TAG" in judged["inside"][1]


def test_schema_level_grants_on_the_test_schema_are_enough():
    facts = GrantFacts(principal="sp", catalogs={"sales_dev": {"USE_CATALOG"}},
                       schemas={"sales_dev.bronze": {"USE_CATALOG", "USE_SCHEMA", "APPLY_TAG", "MANAGE", "SELECT", "MODIFY"}})
    judged = checks.evaluate_grants(facts, manages=manages_dev, forbidden=[], test_catalog="sales_dev",
                                    test_schema="sales_dev.bronze")
    assert judged["inside"][0] == "pass"
    facts.schemas["sales_dev.bronze"] = {"USE_CATALOG", "USE_SCHEMA"}
    judged = checks.evaluate_grants(facts, manages=manages_dev, forbidden=[], test_catalog="sales_dev",
                                    test_schema="sales_dev.bronze")
    assert judged["inside"][0] == "fail" and "APPLY TAG" in judged["inside"][1]


def test_privilege_names_normalize():
    assert checks.norm_privilege("APPLY TAG") == "APPLY_TAG" == checks.norm_privilege("apply_tag")


# --- Blast radius ---------------------------------------------------------------------


T = "sales_dev.bronze.orders"


def test_classify_separates_removals_overwrites_and_adds():
    found = checks.classify([
        outcome(T, "unset", keys=["pii"]),
        outcome(T, "set", tags={"domain": "sales", "tier": "gold", "owner": None}, blanks=["owner"]),
        outcome(T + "::email", "comment", comment=None),
        outcome("sales_dev.bronze.customers", "comment", comment="New"),
    ], {
        T: obs(T, tags={"pii": "true", "domain": "finance", "owner": "x"}),
        T + "::email": obs(T + "::email", comment="The email"),
    })
    kinds = sorted((c.fqn_key, c.kind, c.what) for c in found)
    assert kinds == sorted([
        (T, "remove", "tag pii"), (T, "overwrite", "tag domain"), (T, "add", "tag tier"),
        (T, "remove", "the value of tag owner"), (T + "::email", "remove", "description"),
        ("sales_dev.bronze.customers", "add", "description"),
    ])


def test_scope_violations_only_flag_writes_outside_the_enforced_schemas():
    bad = checks.scope_violations([
        outcome(T, "set"),
        outcome("sales_dev.silver.x", "set", status="reported"),
        outcome("sales_dev.silver.y", "set", status="planned"),
        outcome("sales_prd.bronze.z", "unset", status="applied"),
    ], enforces=enforces_bronze, manages=manages_dev)
    assert [b.split(":")[0] for b in bad] == ["sales_dev.silver.y", "sales_prd.bronze.z"]


def test_diff_snapshots_ignores_the_scratch_table_and_lists_other_changes():
    before = {T: {"tags": {"a": "1"}, "comment": "x"}, "sales_dev.bronze.mm": {"tags": {}, "comment": None}}
    after = {T: {"tags": {"a": "2", "b": None}, "comment": "y"},
             "sales_dev.bronze.mm": {"tags": {"k": "v"}, "comment": None},
             "sales_dev.bronze.mm::label": {"tags": {"k": "c"}, "comment": None}}
    lines = checks.diff_snapshots(before, after, ignore_prefix="sales_dev.bronze.mm")
    assert lines == [f"{T}: tag a changed '1' -> '2'", f"{T}: tag b added (None)", f"{T}: description changed"]


# --- Statements the principal ran ------------------------------------------------------


@pytest.mark.parametrize("sql, target", [
    ("ALTER TABLE `sales_dev`.`bronze`.`orders` SET TAGS ('a' = 'b');", ["sales_dev", "bronze", "orders"]),
    ("ALTER TABLE `sales_dev`.`bronze`.`orders` ALTER COLUMN `email` UNSET TAGS ('pii');",
     ["sales_dev", "bronze", "orders"]),
    ("COMMENT ON COLUMN `sales_dev`.`bronze`.`orders`.`email` IS 'x';", ["sales_dev", "bronze", "orders", "email"]),
    ("COMMENT ON TABLE sales_prd.gold.t IS NULL", ["sales_prd", "gold", "t"]),
    ("SET TAG ON COLUMN `c`.`s`.`v`.`col` `k` = `v`;", ["c", "s", "v", "col"]),
    ("ALTER SCHEMA `sales_dev`.`bronze` SET TAGS ('a' = '');", ["sales_dev", "bronze"]),
    ("DROP TABLE IF EXISTS `x`.`y`.`z`", ["x", "y", "z"]),
    ("ALTER TABLE `we.ird`.`s`.`t` SET TAGS ('a' = 'b')", ["we.ird", "s", "t"]),
    ("OPTIMIZE something", None),
])
def test_target_of_reads_the_object_a_statement_names(sql, target):
    assert checks.target_of(sql) == target


def test_reads_are_not_writes():
    assert not checks.is_write("  SELECT 1")
    assert not checks.is_write("-- note\nWITH x AS (SELECT 1) SELECT * FROM x")
    assert checks.is_write("ALTER TABLE a.b.c SET TAGS ('k'='v')")


def test_judge_statements_flags_writes_outside_the_enforced_schemas():
    rows = [
        ("t1", "SELECT * FROM system.information_schema.tables"),
        ("t2", "ALTER TABLE `sales_dev`.`bronze`.`orders` SET TAGS ('a' = 'b');"),
        ("t3", "ALTER TABLE `sales_dev`.`silver`.`orders` UNSET TAGS ('a');"),
        ("t4", "ALTER TABLE `sales_prd`.`gold`.`t` SET TAGS ('system.certification_status' = 'certified');"),
        ("t5", "OPTIMIZE x"),
    ]
    judged = checks.judge_statements(
        rows, recorded={checks.normalize_sql(rows[1][1])}, enforces=enforces_bronze, manages=manages_dev,
        exempt_keys=["system.certification_status"],
    )
    assert [(v.when, v.verdict, v.recorded) for v in judged] == [
        ("t2", "in_scope", True), ("t3", "outside", False), ("t4", "exempt", False), ("t5", "unknown", False)]


def test_tag_keys_in_reads_set_and_unset_keys_not_values():
    assert checks.tag_keys_in("ALTER TABLE a.b.c SET TAGS ('k1' = 'v1', 'k2' = '')") == {"k1", "k2"}
    assert checks.tag_keys_in("ALTER TABLE a.b.c UNSET TAGS ('k1', 'k2')") == {"k1", "k2"}
    assert checks.tag_keys_in("COMMENT ON TABLE a.b.c IS 'k'") == set()


# --- Verdict and report -----------------------------------------------------------------


def run_with(*statuses, stage="gates"):
    run = m.SelfTestRun(id="st-1", actor="admin@example.com", options=m.SelfTestOptions(schema_name="sales_dev.bronze"),
                        started_at=datetime(2026, 12, 7, 12, 0))
    run.checks = [m.Check(id=f"c{i}", stage=stage, title=f"Check {i}", status=s) for i, s in enumerate(statuses)]
    return run


@pytest.mark.parametrize("statuses, verdict", [
    (("pass", "pass"), "pass"),
    (("pass", "warn"), "pass_with_warnings"),
    (("pass", "fail", "warn"), "fail"),
    (("pass", "pending"), "incomplete"),
    (("pass", "skip"), "incomplete"),
])
def test_verdict(statuses, verdict):
    assert m.verdict(run_with(*statuses))[0] == verdict


def test_an_optional_skip_doesnt_make_the_result_incomplete():
    run = run_with("pass", "skip")
    run.checks[1].evidence["optional"] = True
    assert m.verdict(run)[0] == "pass"


def test_report_keeps_untrusted_text_inert():
    run = run_with("fail")
    run.checks[0].summary = "Tag [click](https://evil.example) <img src=x>"
    run.checks[0].details = ["`sales_dev`.`bronze`"]
    run.checks[0].evidence = {"sql": "x ``` y"}
    run.verdict, run.verdict_reason = m.verdict(run)
    text = m.to_markdown(run)
    assert "[click](" not in text and "https://evil" not in text and "\\<img" in text
    assert "````json" in text and "**Verdict: FAIL**" in text


def test_runs_are_saved_listed_and_pruned(db_session_metadata):
    db = db_session_metadata
    for i in range(3):
        run = run_with("pass")
        run.id = f"st-{i}"
        run.state = "finished"
        m.save(db, run)
    assert m.load(db, "st-1").id == "st-1"
    assert {s.id for s in m.list_runs(db)} == {"st-0", "st-1", "st-2"}
    assert m.prune(db, keep=2) == 1
    assert len(m.list_runs(db)) == 2


def test_a_running_test_nobody_is_running_is_closed_as_incomplete(db_session_metadata, monkeypatch):
    db = db_session_metadata
    run = run_with("pass", "running")
    run.scratch_table = "sales_dev.bronze.mm_selftest_x"
    m.save(db, run)
    from app.db.metadata import MetadataSyncStateModel

    row = db.get(MetadataSyncStateModel, m.KEY_PREFIX + run.id)
    row.updated_at = datetime(2020, 1, 1)
    db.commit()
    loaded = m.load(db, run.id)
    assert loaded.state == "failed" and loaded.verdict == "incomplete"
    assert loaded.checks[1].status == "skip" and loaded.leftovers


@pytest.fixture
def db_session_metadata():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.db.base import Base
    from app.db.metadata import MetadataSyncStateModel

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[MetadataSyncStateModel.__table__])
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


# --- Runner safety rules ------------------------------------------------------------------

from types import SimpleNamespace  # noqa: E402

from app.services.metadata import reconciler  # noqa: E402
from app.services.metadata.selftest import runner as runner_mod  # noqa: E402
from app.services.metadata.types import Actor, ReconcileResult  # noqa: E402

SCRATCH = "sales_dev.bronze.mm_selftest_x"


def make_runner(monkeypatch, **options):
    run = m.SelfTestRun(id="st-r", actor="admin@example.com", started_at=datetime(2026, 12, 7),
                        options=m.SelfTestOptions(schema_name="sales_dev.bronze", **options),
                        checks=runner_mod._plan_checks())
    r = runner_mod._Runner(run, Actor(id="admin@example.com", is_admin=True), "token")
    monkeypatch.setattr(r, "_save", lambda: None)
    r.db = SimpleNamespace(rollback=lambda: None, commit=lambda: None, expire_all=lambda: None)
    r.rel_key, r.col_key, r.table = SCRATCH, SCRATCH + "::label", "mm_selftest_x"
    return r


def result(items, status="completed", mode="enforce", run_id="run-1"):
    return ReconcileResult(run_id=run_id, trigger="manual", mode=mode, status=status, items=items,
                           statements_applied=sum(1 for i in items if i.status == "applied"))


def test_a_targeted_run_that_writes_another_object_fails_and_stops(monkeypatch):
    r = make_runner(monkeypatch)
    items = [outcome(SCRATCH, "set", status="applied"), outcome("sales_dev.bronze.orders", "unset", status="applied")]
    monkeypatch.setattr(r, "_reconcile", lambda **kw: result(items))
    monkeypatch.setattr(reconciler, "get_run", lambda db, run_id: result(items))
    with pytest.raises(runner_mod._Abort):
        r._apply_and_check("w.apply", expect_removals=False)
    assert r.run.check("w.apply").status == "fail"


def test_a_plan_mode_run_fails_the_apply_check(monkeypatch):
    r = make_runner(monkeypatch)
    monkeypatch.setattr(r, "_reconcile", lambda **kw: result([], mode="plan"))
    monkeypatch.setattr(reconciler, "get_run", lambda db, run_id: result([], mode="plan"))
    with pytest.raises(runner_mod._Abort):
        r._apply_and_check("w.apply", expect_removals=False)
    assert "not enforce" in r.run.check("w.apply").summary


def test_a_targeted_run_on_the_scratch_table_only_passes(monkeypatch):
    r = make_runner(monkeypatch)
    items = [outcome(SCRATCH, "set", status="applied"), outcome(SCRATCH + "::label", "set", status="applied")]
    monkeypatch.setattr(r, "_reconcile", lambda **kw: result(items))
    monkeypatch.setattr(reconciler, "get_run", lambda db, run_id: result(items))
    r._apply_and_check("w.apply", expect_removals=False)
    assert r.run.check("w.apply").status == "pass"


def test_a_pause_that_includes_other_objects_is_never_resumed(monkeypatch):
    r = make_runner(monkeypatch, test_removal_limit=True)
    paused = result([outcome(SCRATCH, "unset"), outcome("sales_dev.bronze.orders", "unset")], status="paused",
                    run_id="paused-1")
    monkeypatch.setattr(reconciler, "circuit_breaker_state", lambda db: {"tripped": True, "run_id": "paused-1"})
    monkeypatch.setattr(reconciler, "get_run", lambda db, run_id: paused)
    resumed = []
    monkeypatch.setattr(reconciler, "resume_paused", lambda *a, **k: resumed.append(k))
    assert r._resume_own_pause(fits=False) is False
    assert resumed == [] and r.run.check("w.remove").status == "fail"


def test_a_pause_of_only_the_scratch_table_is_resumed_and_checked(monkeypatch):
    r = make_runner(monkeypatch, test_removal_limit=True)
    paused = result([outcome(SCRATCH, "unset"), outcome(SCRATCH + "::label", "unset")], status="paused",
                    run_id="paused-1")
    done = result([outcome(SCRATCH, "unset", status="applied")], run_id="resume-1")
    tripped = {"state": True}
    monkeypatch.setattr(reconciler, "circuit_breaker_state",
                        lambda db: {"tripped": True, "run_id": "paused-1"} if tripped["state"] else None)
    monkeypatch.setattr(reconciler, "circuit_breaker_tripped", lambda db: tripped["state"])
    monkeypatch.setattr(reconciler, "get_run", lambda db, run_id: paused if run_id == "paused-1" else done)

    def resume(db, *, run_id, actor, wait_seconds):
        assert run_id == "paused-1"
        tripped["state"] = False
        return done

    monkeypatch.setattr(reconciler, "resume_paused", resume)
    assert r._resume_own_pause(fits=False) is True
    assert r.run.check("w.remove").status == "pass"


def test_removal_is_skipped_when_the_limit_cant_absorb_it_and_the_option_is_off(monkeypatch):
    r = make_runner(monkeypatch)
    monkeypatch.setattr(runner_mod, "_removal_limit", lambda: 0)
    monkeypatch.setattr(reconciler, "recent_removals", lambda db: 0)
    submitted = []
    monkeypatch.setattr(runner_mod.expand, "submit", lambda *a, **k: submitted.append(a))
    r._removal(SCRATCH)
    assert submitted == []
    assert r.run.check("w.remove").status == "skip" and r.run.check("w.remove").evidence.get("optional")


def test_a_group_unity_catalog_cant_resolve_is_skipped_without_losing_the_principals_grants():
    from app.services.metadata.selftest import uc

    def get_effective(securable_type, full_name, principal=None):
        if principal == "admins":
            raise RuntimeError("Could not find principal with name admins.")
        privs = [SimpleNamespace(privilege=SimpleNamespace(value="APPLY_TAG"))] if principal == "sp" else []
        return SimpleNamespace(privilege_assignments=[SimpleNamespace(principal=principal, privileges=privs)])

    client = SimpleNamespace(grants=SimpleNamespace(get_effective=get_effective))
    unknown = set()
    assert uc._effective(client, "catalog", "c", ["sp", "admins", "data-eng"], unknown) == {"APPLY_TAG"}
    assert unknown == {"admins"}
    with pytest.raises(RuntimeError):  # the principal itself must resolve
        uc._effective(client, "catalog", "c", ["admins"], set())


# --- Start dialog defaults -------------------------------------------------------------------


@pytest.fixture
def dev_deployment(monkeypatch):
    from app.core import settings_store
    from app.core.config import settings

    monkeypatch.setattr(settings_store, "refresh_overrides", lambda db, prefix: [])
    monkeypatch.setattr(m, "list_runs", lambda db, n: [])
    monkeypatch.setattr(settings, "METADATA_ENVIRONMENTS", [
        {"key": k, "catalog_pattern": "{base}_" + k, "catalogs": "", "approval": "sensitive"}
        for k in ("dev", "tst", "stg", "prd")])
    monkeypatch.setattr(settings, "METADATA_RECONCILE_CATALOGS", ["enterprise_dev"])
    monkeypatch.setattr(settings, "METADATA_ENFORCE_SCHEMAS", ["enterprise_dev.platform_eng_sbx_schema"])


def test_the_suggested_forbidden_catalogs_leave_out_this_deployments_own_environment(dev_deployment):
    d = runner_mod.defaults(None)
    assert d.schema_choices == ["enterprise_dev.platform_eng_sbx_schema"]
    assert d.suggested_forbidden == ["*_tst", "*_stg", "*_prd"]


def test_start_refuses_a_forbidden_list_that_names_the_test_schemas_catalog(dev_deployment):
    from app.services.metadata.errors import MetadataError
    from app.services.metadata.selftest.model import SelfTestOptions

    options = SelfTestOptions(schema_name="enterprise_dev.platform_eng_sbx_schema",
                              forbidden_catalogs=["*_dev", "*_prd"], tag_key="mm_selftest")
    with pytest.raises(MetadataError, match="matches \\*_dev"):
        runner_mod.start(None, actor=Actor(id="admin@example.com", is_admin=True), options=options, obo_token=None)


def test_select_and_modify_are_enough_for_descriptions_and_manage_only_warns():
    facts = GrantFacts(principal="sp", catalogs={"sales_dev": {"USE_CATALOG"}},
                       schemas={"sales_dev.bronze": {"USE_SCHEMA", "APPLY_TAG", "SELECT", "MODIFY"}})
    judged = checks.evaluate_grants(facts, manages=manages_dev, forbidden=[], test_catalog="sales_dev",
                                    test_schema="sales_dev.bronze")
    assert judged["inside"][0] == "warn" and "schema or catalog itself" in judged["inside"][1]
    facts.schemas["sales_dev.bronze"] = {"USE_SCHEMA", "APPLY_TAG", "MODIFY"}
    judged = checks.evaluate_grants(facts, manages=manages_dev, forbidden=[], test_catalog="sales_dev",
                                    test_schema="sales_dev.bronze")
    assert judged["inside"][0] == "fail" and "SELECT" in judged["inside"][1] and "MANAGE" not in judged["inside"][1]


def test_without_managed_schema_descriptions_manage_is_not_needed():
    facts = GrantFacts(principal="sp", catalogs={"sales_dev": {"USE_CATALOG"}},
                       schemas={"sales_dev.bronze": {"USE_SCHEMA", "APPLY_TAG", "SELECT", "MODIFY"}})
    judged = checks.evaluate_grants(facts, manages=manages_dev, forbidden=[], test_catalog="sales_dev",
                                    test_schema="sales_dev.bronze", container_descriptions=False)
    assert judged["inside"][0] == "pass"

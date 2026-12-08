"""Runs a self-test on its own thread and session, saving the report after every step.

Safety rules this module keeps (the point of the feature):

* It never changes a setting, and never runs a sweep that writes: the only enforce
  runs are targeted at the scratch table, and the catalog check is plan-only.
* The only object it creates, edits or drops is its own scratch table, created and
  dropped as the caller. Probes are previews; nothing they describe is saved.
* A paused sync is resumed only when every planned statement in it is on the scratch
  table; otherwise it's left for an admin and the test fails.
* Cleanup runs whatever happened before it, and the report lists anything left behind.
"""
from __future__ import annotations

import contextvars
import logging
import secrets
import threading
import time
import uuid
from datetime import timedelta
from typing import Callable, Dict, List, Optional, Sequence, Set

from app.core import settings_store
from app.core.config import settings
from app.core.logging_formatter import job_log_context
from app.services.metadata import changes, environments, expand, observed, policy, reconciler, scope, store
from app.services.metadata.errors import ChangeBlocked, MetadataError
from app.services.metadata.selftest import checks, uc
from app.services.metadata.selftest import model as m
from app.services.metadata.selftest.model import Check, SelfTestOptions, SelfTestRun, utcnow
from app.services.metadata.types import (
    COLUMN_SEPARATOR,
    Actor,
    ChangeOp,
    ChangeRequest,
    ObjectKey,
    PlanOutcome,
    ReconcileResult,
    RevertRequest,
)

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_running: Set[str] = set()

_BUSY_WAIT_SECONDS = 15 * 60
_BUSY_POLL_SECONDS = 10
_UC_SETTLE_SECONDS = 120
_UC_POLL_SECONDS = 5
_RESUME_WAIT_SECONDS = 15 * 60
_HISTORY_WAIT_SECONDS = 10 * 60
_HISTORY_POLL_SECONDS = 30
_QUIET_SLACK_SECONDS = 30
_APPLY_ATTEMPTS = 4
_APPLY_RETRY_SECONDS = 30
_COLUMN = "label"
_REMOVALS = 3  # the table tag, the column tag and the table description


class SelfTestBusy(MetadataError):
    status_code = 409


def is_running_here(run_id: str) -> bool:
    return run_id in _running


# --- The checks every run lists up front, so the page shows the whole plan ----------------

_PLAN: List[tuple] = [
    ("g.identity", "gates", "You can run SQL as yourself"),
    ("g.mode", "gates", "Reconcile mode is enforce"),
    ("g.catalogs", "gates", "Catalogs to reconcile is narrow and excludes forbidden catalogs"),
    ("g.schemas", "gates", "Enforce only in these schemas"),
    ("g.test_schema", "gates", "The test schema is managed and enforced"),
    ("g.sp_outside", "gates", "The service principal can't write outside this deployment's catalogs"),
    ("g.sp_inside", "gates", "The service principal can write in the test catalog"),
    ("g.breaker", "gates", "Syncing isn't paused"),
    ("g.last_check", "gates", "The last full check read the test catalog"),
    ("g.approval", "gates", "Edits in the test environment can be saved without approval"),
    ("b.plan", "blast_radius", "Report-only check of the test catalog"),
    ("b.enforced", "blast_radius", "Nothing in the enforced schemas would be removed or overwritten"),
    ("b.scope", "blast_radius", "Only statements in the enforced schemas are marked to be written"),
    ("b.widen", "blast_radius", "If enforcement were widened to the whole catalog"),
    ("b.removal_limit", "blast_radius", "Removal limit"),
    ("b.exempt", "blast_radius", "OmniGuard's certification tag is exempt"),
    ("w.before", "write_test", "Read the test schema directly before the test"),
    ("w.create", "write_test", "Create the scratch table as you"),
    ("w.preview", "write_test", "Preview the change through the change service"),
    ("w.save", "write_test", "Save the change and check what was stored"),
    ("w.quiet", "write_test", "Wait out the new-table quiet period"),
    ("w.apply", "write_test", "A targeted enforce run writes only the scratch table"),
    ("w.verify_set", "write_test", "Unity Catalog has the tags and description"),
    ("w.probe_scope", "write_test", "An edit to a catalog this deployment doesn't manage is refused"),
    ("w.probe_sensitive", "write_test", "A sensitive change needs approval"),
    ("w.remove", "write_test", "Remove the tags and description and sync"),
    ("w.verify_removed", "write_test", "Unity Catalog no longer has them"),
    ("w.cleanup", "write_test", "Stop managing and drop the scratch table"),
    ("w.after", "write_test", "Nothing else in the test schema changed"),
    ("w.other_runs", "write_test", "Other syncs during the test wrote only inside the enforced schemas"),
    ("i.history", "independent", "Every write the service principal ran stayed in the enforced schemas"),
]


def _plan_checks() -> List[Check]:
    return [Check(id=i, stage=s, title=t) for i, s, t in _PLAN]


# --- Entry points ----------------------------------------------------------------------------


def defaults(db) -> m.SelfTestDefaults:
    settings_store.refresh_overrides(db, "METADATA_")
    managed = scope.patterns()
    enforce = scope.enforce_patterns()
    choices = checks.schema_choices(enforce, scope.manages)
    test_catalogs = {c.split(".", 1)[0] for c in choices}
    # This deployment's own environments: those of the test schemas' catalogs and of the managed
    # catalogs. Matched with the environment rules, since a raw "{base}_dev" never matches a name.
    own = {environments.environment_of(c) for c in [*test_catalogs, *managed]} - {None}
    suggested: List[str] = []
    for env in environments.environments():
        if env.key in own:
            continue
        names = [env.catalog_pattern] if env.catalog_pattern else list(env.catalogs)
        globs = [n.replace("{base}", "*").lower() for n in names if n]
        if globs and not any(checks.matches_any(c, globs) for c in test_catalogs):
            suggested.extend(globs)
    running = next((r.id for r in m.list_runs(db, 5) if r.state == "running"), None)
    return m.SelfTestDefaults(
        reconcile_mode=reconciler.current_mode(), managed_catalogs=managed, enforce_schemas=enforce,
        schema_choices=choices, suggested_forbidden=list(dict.fromkeys(suggested)), removal_limit=_removal_limit(),
        quiet_minutes=_quiet_minutes(), running_id=running,
    )


def start(db, *, actor: Actor, options: SelfTestOptions, obo_token: Optional[str]) -> SelfTestRun:
    """Save a new run and start it on its own thread. Raises ``SelfTestBusy`` if one is running."""
    options = options.model_copy(update={
        "schema_name": options.schema_name.strip().lower(),
        "forbidden_catalogs": [c.strip().lower() for c in options.forbidden_catalogs if c.strip()],
        "tag_key": options.tag_key.strip(),
    })
    parts = options.schema_name.split(".")
    if len(parts) != 2 or not all(parts):
        raise MetadataError("Pick the test schema as catalog.schema.")
    try:
        ObjectKey.parse(options.schema_name)
    except ValueError as e:
        raise MetadataError(str(e)) from None
    catalog = parts[0]
    clash = [p for p in options.forbidden_catalogs if checks.matches_any(catalog, [p])]
    if clash:
        raise MetadataError(
            f"The test schema's catalog {catalog} matches {', '.join(clash)} in the catalogs this deployment must "
            "never write, so the test would fail on its own scratch table. Remove it from that list, or pick a "
            "test schema in a catalog this deployment is meant to write."
        )
    with _lock:
        if _running or any(r.state == "running" for r in m.list_runs(db, 5)):
            raise SelfTestBusy("A self-test is already running. Wait for it to finish.")
        now = utcnow()
        run = SelfTestRun(
            id=f"st-{now.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}", actor=actor.id,
            actor_display=actor.display_name or actor.email or actor.id, options=options, started_at=now,
            checks=_plan_checks(), progress="Starting…",
            deployment={"Workspace": settings.DATABRICKS_HOST or "local"},
        )
        m.save(db, run)
        m.prune(db)
        _running.add(run.id)
    _spawn(_Runner(run, actor, obo_token).main, run.id)
    logger.info("Metadata self-test %s started by %s on %s", run.id, actor.id, options.schema_name)
    return run


def recheck(db, *, run_id: str, actor: Actor, obo_token: Optional[str]) -> SelfTestRun:
    """Run the independent check again (system tables arrive minutes late)."""
    run = m.load(db, run_id)
    if run is None:
        raise MetadataError("That self-test doesn't exist.")
    if run.state == "running":
        raise SelfTestBusy("The test is still running.")
    if not run.window_start or not run.window_end:
        raise MetadataError("This test didn't reach the write test, so there's nothing to check.")
    with _lock:
        if _running:
            raise SelfTestBusy("A self-test is already running. Wait for it to finish.")
        run.state = "running"
        run.progress = "Checking the service principal's SQL again…"
        check = run.check("i.history")
        if check is not None:
            check.status, check.summary, check.details, check.evidence = "pending", "", [], {}
        m.save(db, run)
        _running.add(run.id)
    runner = _Runner(run, actor, obo_token)
    _spawn(runner.recheck_main, run.id)
    return run


def _spawn(target: Callable[[], None], run_id: str) -> None:
    thread = threading.Thread(target=contextvars.copy_context().run, args=(target,), daemon=True,
                              name=f"metadata-selftest-{run_id}")
    thread.start()


def _removal_limit() -> int:
    try:
        return max(0, int(getattr(settings, "METADATA_MAX_REMOVALS_PER_RUN", reconciler.DEFAULT_REMOVAL_LIMIT)))
    except (TypeError, ValueError):
        return reconciler.DEFAULT_REMOVAL_LIMIT


def _quiet_minutes() -> int:
    try:
        return max(0, int(getattr(settings, "METADATA_NEW_OBJECT_QUIET_MINUTES", 10)))
    except (TypeError, ValueError):
        return 10


class _Abort(Exception):
    """Stop the current stage; the check that raised it is already marked."""


# --- The runner ------------------------------------------------------------------------------


class _Runner:
    def __init__(self, run: SelfTestRun, actor: Actor, obo_token: Optional[str]):
        self.run = run
        self.actor = actor
        self.obo = obo_token
        self.db = None
        self.user_sql: Optional[uc.SqlRunner] = None
        self.gov_provider = None
        self.gov_sql: Optional[uc.SqlRunner] = None
        self.sp: Dict = {}
        self.visible_catalogs: List[str] = []
        # Every catalog the governance principal can see, managed or not (for the out-of-scope probe).
        self.all_catalogs: List[str] = []
        self.cs_ids: List[str] = []

    # --- plumbing

    def _save(self) -> None:
        from app.db.session import get_lakebase_session

        s = get_lakebase_session()
        try:
            m.save(s, self.run)
        finally:
            s.close()

    def _progress(self, text: str) -> None:
        self.run.progress = text
        self._save()

    def _begin(self, cid: str, progress: Optional[str] = None) -> Check:
        c = self.run.check(cid)
        assert c is not None, cid
        c.status, c.started_at = "running", utcnow()
        self.run.progress = progress or c.title + "…"
        self._save()
        return c

    def _done(self, cid: str, status: str, summary: str, details: Sequence[str] = (), **evidence) -> None:
        c = self.run.check(cid)
        assert c is not None, cid
        c.status, c.summary, c.details = status, summary, checks.capped(list(details))  # type: ignore[assignment]
        c.evidence.update({k: v for k, v in evidence.items() if v is not None})
        c.finished_at = utcnow()
        c.started_at = c.started_at or c.finished_at
        self._save()

    def _skip(self, ids: Sequence[str], reason: str, optional: bool = False) -> None:
        for cid in ids:
            c = self.run.check(cid)
            if c is not None and c.status in ("pending", "running"):
                c.status, c.summary, c.finished_at = "skip", reason, utcnow()
                if optional:
                    c.evidence["optional"] = True
        self._save()

    def _fail_running(self, error: Exception) -> None:
        for c in self.run.checks:
            if c.status == "running":
                c.status = "fail"
                c.summary = (c.summary + " " if c.summary else "") + f"Stopped with an error: {uc.short_error(error)}"
                c.finished_at = utcnow()

    def _session(self):
        from app.db.session import get_lakebase_session

        return get_lakebase_session()

    # --- main

    def main(self) -> None:
        run = self.run
        try:
            with job_log_context("metadata_selftest", run.id):
                self.db = self._session()
                settings_store.refresh_overrides(self.db, "METADATA_")
                gates_ok = self._stage(self._gates)
                self._stage(self._blast_radius)
                if gates_ok:
                    self._stage(self._write_test)
                    self._stage(self._independent)
                else:
                    self._skip([c.id for c in run.checks if c.stage == "gates"],
                               "Not checked: the test stopped at an earlier gate.")
                    self._skip([c.id for c in run.checks if c.stage in ("write_test", "independent")],
                               "Not run: a gate above failed, so nothing was written.")
            run.state = "finished"
        except Exception as e:  # noqa: BLE001 - the report shows it
            logger.error("Metadata self-test %s failed: %s", run.id, e, exc_info=True)
            self._fail_running(e)
            run.state = "failed"
        finally:
            self._finish()

    def recheck_main(self) -> None:
        try:
            with job_log_context("metadata_selftest", self.run.id):
                self.db = self._session()
                self.user_sql = uc.user_runner(self.obo)
                self.gov_provider, self.gov_sql = uc.governance_runner()
                self.sp = uc.identity(self.gov_provider.client)
                self._stage(self._independent)
            self.run.state = "finished"
        except Exception as e:  # noqa: BLE001
            logger.error("Metadata self-test %s recheck failed: %s", self.run.id, e, exc_info=True)
            self._fail_running(e)
            self.run.state = "finished"
        finally:
            self._finish()

    def _finish(self) -> None:
        run = self.run
        for c in run.checks:
            if c.status == "running":
                c.status = "fail"
                c.summary = c.summary or "Didn't finish."
        run.verdict, run.verdict_reason = m.verdict(run)
        run.finished_at = utcnow()
        run.progress = ""
        try:
            self._save()
        finally:
            _running.discard(run.id)
            if self.db is not None:
                self.db.close()
        logger.info("Metadata self-test %s finished: %s", run.id, run.verdict)

    def _stage(self, fn: Callable[[], Optional[bool]]) -> bool:
        try:
            result = fn()
            return True if result is None else bool(result)
        except _Abort:
            return False
        except Exception as e:  # noqa: BLE001 - one stage's error is that stage's failure
            logger.error("Metadata self-test %s: %s failed: %s", self.run.id, fn.__name__, e, exc_info=True)
            if self.db is not None:
                self.db.rollback()
            self._fail_running(e)
            self._save()
            return False

    # --- shared helpers

    @property
    def catalog(self) -> str:
        return self.run.options.schema_name.split(".", 1)[0]

    @property
    def schema(self) -> str:
        return self.run.options.schema_name.split(".", 1)[1]

    def _reconcile(self, **kw) -> ReconcileResult:
        deadline = time.monotonic() + _BUSY_WAIT_SECONDS
        while True:
            try:
                return reconciler.run(self.db, trigger="manual", actor=self.actor.id, **kw)
            except reconciler.ReconcileBusy:
                self.db.rollback()
                if time.monotonic() > deadline:
                    raise
                self._progress("Waiting for another sync to finish before running ours…")
                time.sleep(_BUSY_POLL_SECONDS)

    def _wait_uc(self, rel_key: str, want: Callable[[Dict], bool]) -> Dict:
        """Re-read the scratch table as the caller until ``want`` holds or the settle time runs out."""
        deadline = time.monotonic() + _UC_SETTLE_SECONDS
        while True:
            state = uc.table_state(self.user_sql, self.catalog, self.schema, self.table)
            if want(state) or time.monotonic() > deadline:
                return state
            time.sleep(_UC_POLL_SECONDS)

    # --- Stage 1: gates

    def _gates(self) -> bool:
        run, db, opts = self.run, self.db, self.run.options

        self._begin("g.identity")
        try:
            self.user_sql = uc.user_runner(self.obo)
            me = self.user_sql.rows("SELECT current_user()")[0][0]
        except Exception as e:  # noqa: BLE001
            self._done("g.identity", "fail", f"Couldn't run SQL as you: {uc.short_error(e)}. The write test creates "
                                             "and drops its table as you, and reads Unity Catalog as you.")
            raise _Abort() from e
        run.deployment["Started as"] = str(me)
        self._done("g.identity", "pass", f"Running SQL as {me} on the app's warehouse.")

        self._begin("g.mode")
        self.gov_provider, self.gov_sql = uc.governance_runner()
        try:
            self.visible_catalogs = observed.scope_catalogs(self.gov_provider)
        except Exception as e:  # noqa: BLE001
            self.visible_catalogs = []
            logger.warning("Self-test: couldn't list scope catalogs: %s", e)
        found = checks.scope_findings(
            mode=reconciler.current_mode(), blocked_reason=scope.enforce_blocked_reason(),
            managed_patterns=scope.patterns(), enforce_patterns=scope.enforce_patterns(),
            scope_catalogs=self.visible_catalogs, forbidden=opts.forbidden_catalogs,
            test_schema=opts.schema_name, enforces=scope.enforces, manages=scope.manages,
        )
        settings_seen = {
            "METADATA_RECONCILE_MODE": reconciler.current_mode(),
            "METADATA_RECONCILE_CATALOGS": scope.patterns(),
            "METADATA_ENFORCE_SCHEMAS": scope.enforce_patterns(),
            "METADATA_MAX_REMOVALS_PER_RUN": _removal_limit(),
            "METADATA_NEW_OBJECT_POLICY": getattr(settings, "METADATA_NEW_OBJECT_POLICY", "adopt"),
            "METADATA_NEW_OBJECT_QUIET_MINUTES": _quiet_minutes(),
            "METADATA_EXEMPT_KEYS": policy.exempt_keys(),
            "METADATA_CONTAINER_DESCRIPTIONS": policy.manages_description("schema"),
        }
        for cid, key in (("g.mode", "mode"), ("g.catalogs", "catalogs"), ("g.schemas", "schemas"),
                         ("g.test_schema", "test_schema")):
            if cid != "g.mode":
                self._begin(cid)
            status, summary, details = found[key]
            self._done(cid, status, summary, details, settings=settings_seen if cid == "g.mode" else None)

        self._begin("g.sp_outside", "Reading the governance service principal's grants…")
        try:
            self.sp = uc.identity(self.gov_provider.client)
            run.deployment["Governance service principal"] = self.sp.get("display_name") or self.sp["application_id"]
            facts = uc.grant_facts(self.gov_provider.client, self.gov_sql, self.sp, test_schema=opts.schema_name)
            self.all_catalogs = sorted(facts.catalog_owners)
        except Exception as e:  # noqa: BLE001
            self._done("g.sp_outside", "fail", f"Couldn't read the service principal's grants: {uc.short_error(e)}")
            self._done("g.sp_inside", "fail", "Not checked: its grants couldn't be read.")
        else:
            judged = checks.evaluate_grants(facts, manages=scope.manages, forbidden=opts.forbidden_catalogs,
                                            test_catalog=self.catalog, test_schema=opts.schema_name,
                                            container_descriptions=policy.manages_description("schema"))
            self._done("g.sp_outside", *judged["outside"], identity=self.sp,
                       catalogs={c: sorted(p) for c, p in sorted(facts.catalogs.items())},
                       metastore=sorted(facts.metastore_privileges))
            self._begin("g.sp_inside")
            self._done("g.sp_inside", *judged["inside"])

        self._begin("g.breaker")
        breaker = reconciler.circuit_breaker_state(db)
        if breaker is not None:
            self._done("g.breaker", "fail", "Syncing is paused by the removal limit. Review the paused sync under "
                                            "Sync history first; the test won't resume someone else's pause.",
                       breaker=breaker)
        else:
            self._done("g.breaker", "pass", "The circuit breaker isn't tripped.")

        self._begin("g.last_check")
        last = observed.last_sweep_at(db)
        unread = observed.unread_catalogs(db)
        reasons = observed.unread_reasons(db)
        if self.catalog in unread:
            self._done("g.last_check", "fail", f"The last full check couldn't read {self.catalog}: "
                                               f"{reasons.get(self.catalog, 'see Sync history')}.")
        elif last is None:
            self._done("g.last_check", "warn", "No full check has run yet. Stage 2 runs one (report only).")
        else:
            age = utcnow() - last
            hours = age.total_seconds() / 3600
            status = "pass" if hours < 3 else "warn"
            self._done("g.last_check", status, f"The last full check started {hours:.1f} hour(s) ago and read "
                                               f"{self.catalog}.")

        self._begin("g.approval")
        env = environments.environment_of(self.catalog)
        if environments.approval_rule(env) == "all":
            self._done("g.approval", "fail", f"Every change in the {env} environment needs approval, so the write "
                                             "test can't save its change without filing a request.")
        else:
            self._done("g.approval", "pass", f"Only sensitive changes need approval in {env or 'this catalog'}.")

        return not any(c.status == "fail" for c in run.checks if c.stage == "gates")

    # --- Stage 2: blast radius

    def _blast_radius(self) -> None:
        db = self.db
        self._begin("b.plan", f"Checking {self.catalog} in report-only mode. A large catalog takes a few minutes…")
        result = self._reconcile(catalogs=[self.catalog], mode="plan")
        full = reconciler.get_run(db, result.run_id) if result.run_id else result
        if full.status in ("failed", "skipped") or self.catalog in (full.unread_catalogs or []) \
                or self.catalog in (full.skipped_catalogs or []):
            why = full.error or full.skipped_reasons.get(self.catalog) or full.paused_reason or full.status
            self._done("b.plan", "fail", f"The report-only check couldn't read {self.catalog}: {why}", run_id=full.run_id)
            self._skip(["b.enforced", "b.scope", "b.widen"], "Not checked: the catalog couldn't be read.")
        else:
            read = self._observed_count(self.catalog)
            self._done("b.plan", "pass" if read else "warn",
                       f"Read {read} object(s) in {self.catalog} from Unity Catalog; {full.objects_checked} of them "
                       f"are managed here and {full.objects_drifted} differ from what's saved. Nothing was written "
                       "(report only)." if read else
                       f"The report-only check finished but no object of {self.catalog} is in the app's copy of Unity "
                       "Catalog. Check that the service principal has BROWSE on it.",
                       run_id=full.run_id, mode=full.mode, objects_read=read)
            outcomes = full.items
            planned = [o for o in outcomes if o.status == "planned"]
            reported = [o for o in outcomes if o.status == "reported"]
            seen = observed.get_observed(db, {o.fqn_key for o in outcomes})

            self._begin("b.enforced")
            managed_here = self._managed_count(self.run.options.schema_name)
            now = checks.classify(planned, seen)
            harmful = [c for c in now if c.kind in ("remove", "overwrite")]
            adds = [c for c in now if c.kind == "add"]
            if harmful:
                self._done("b.enforced", "fail",
                           f"Enforcement would remove or overwrite {len(harmful)} tag(s) or description(s) in the "
                           "enforced schemas, most likely set directly in Unity Catalog by other people. The next "
                           "enforce run does this unless the removal limit pauses it. Keep them (Out of sync → Keep "
                           "Unity Catalog's values) or confirm they should go.",
                           [c.line() for c in harmful] + [c.line() for c in adds])
            else:
                self._done("b.enforced", "pass",
                           "Nothing in the enforced schemas would be removed or overwritten."
                           + (f" {len(adds)} saved addition(s) are waiting to be written." if adds else "")
                           + ("" if managed_here else f" No object in {self.run.options.schema_name} is managed yet, "
                              "so enforcement has nothing there to remove; once you start managing it, run the test "
                              "again."),
                           [c.line() for c in adds], managed_in_test_schema=managed_here)

            self._begin("b.scope")
            bad = checks.scope_violations(outcomes, enforces=scope.enforces, manages=scope.manages)
            if bad:
                self._done("b.scope", "fail", "Statements outside the enforced schemas are marked to be written. "
                                              "This is a bug: don't widen enforcement.", bad)
            else:
                self._done("b.scope", "pass", f"{len(planned)} statement(s) are in the enforced schemas; the other "
                                              f"{len(reported)} are report only.")

            self._begin("b.widen")
            wide = checks.classify(reported, seen)
            wide_harm = [c for c in wide if c.kind in ("remove", "overwrite")]
            if wide_harm:
                self._done("b.widen", "warn", f"Widening enforcement to all of {self.catalog} would remove or "
                                              f"overwrite {len(wide_harm)} tag(s) or description(s) right away. "
                                              "Review these before you change Enforce only in these schemas.",
                           [c.line() for c in wide_harm], optional=True)
            else:
                self._done("b.widen", "pass", f"Widening enforcement to all of {self.catalog} would add "
                                              f"{len(wide)} value(s) and remove or overwrite none.", optional=True)

        self._begin("b.removal_limit")
        limit = _removal_limit()
        if limit == 0:
            self._done("b.removal_limit", "pass", "Max removals per hour is 0: any sync that would remove a tag or "
                                                  "description pauses for review instead of writing.")
        else:
            self._done("b.removal_limit", "warn", f"Max removals per hour is {limit}. While you build trust, 0 makes "
                                                  "every removal wait for review.")

        self._begin("b.exempt")
        exempt = policy.exempt_keys()
        if "system.certification_status" in {k.lower() for k in exempt}:
            self._done("b.exempt", "pass", "system.certification_status is exempt, so syncing never fights OmniGuard.")
        else:
            self._done("b.exempt", "warn", "system.certification_status isn't in Exempt tag keys, so syncing would "
                                           "remove certification tags OmniGuard sets.", [f"Exempt: {', '.join(exempt)}"])

    def _observed_count(self, catalog: str) -> int:
        from app.db.metadata import MetadataObservedModel

        return (self.db.query(MetadataObservedModel)
                .filter(MetadataObservedModel.catalog == catalog, MetadataObservedModel.present.is_(True)).count())

    def _managed_count(self, schema_name: str) -> int:
        from app.db.metadata import MetadataObjectModel

        catalog, schema = schema_name.split(".", 1)
        return (self.db.query(MetadataObjectModel)
                .filter(MetadataObjectModel.catalog == catalog, MetadataObjectModel.schema_name == schema,
                        MetadataObjectModel.status == "active").count())

    # --- Stage 3: write test

    def _write_test(self) -> None:
        run, db, opts = self.run, self.db, self.run.options
        stamp = utcnow().strftime("%Y%m%d_%H%M%S")
        self.table = f"mm_selftest_{stamp}_{secrets.token_hex(2)}"
        fqn = f"{self.catalog}.{self.schema}.{self.table}"
        rel = ObjectKey(catalog=self.catalog, schema_name=self.schema, object_name=self.table)
        col = ObjectKey(catalog=self.catalog, schema_name=self.schema, object_name=self.table, column_name=_COLUMN)
        self.rel_key, self.col_key = rel.fqn_key, col.fqn_key
        run.window_start = utcnow() - timedelta(minutes=1)
        created = False
        before: Dict = {}
        try:
            self._begin("w.before")
            before = uc.schema_state(self.user_sql, self.catalog, self.schema)
            self._done("w.before", "pass", f"Read {len(before)} object(s) in {opts.schema_name} as you.",
                       objects=len(before))

            self._begin("w.create")
            run.scratch_table = fqn
            try:
                statement = uc.create_scratch_table(self.user_sql, fqn)
            except Exception as e:  # noqa: BLE001
                self._done("w.create", "fail", f"Couldn't create {fqn} as you: {uc.short_error(e)}. You need "
                                               "USE SCHEMA and CREATE TABLE on the schema.")
                run.scratch_table = None
                raise _Abort() from e
            created = True
            state = self._wait_uc(self.rel_key, lambda s: s[self.rel_key].get("exists"))
            if not state[self.rel_key].get("exists"):
                self._done("w.create", "fail", f"Created {fqn}, but Unity Catalog doesn't list it yet.", sql=statement)
                raise _Abort()
            self._done("w.create", "pass", f"Created {fqn} as you.", sql=statement)
            created_at = utcnow()

            ops = [
                ChangeOp(op="set_tags", name=fqn, tags={opts.tag_key: run.id}, securable_type="table"),
                ChangeOp(op="set_tags", name=fqn, column=_COLUMN, tags={opts.tag_key: "column"}),
                ChangeOp(op="set_comment", name=fqn, comment=f"Metadata Manager self-test {run.id}. Dropped when "
                                                             "the test ends."),
            ]
            request = ChangeRequest(ops=ops, reason=f"Metadata Manager self-test {run.id}",
                                    on_approval_needed="reject")
            self._begin("w.preview")
            pv = expand.preview(db, request, self.actor)
            db.rollback()
            denies = [f.message for f in pv.findings if f.severity == "deny"] + [
                f.message for d in pv.items for f in d.findings if f.severity == "deny"]
            elsewhere = sorted({d.item.fqn_key for d in pv.items} - {self.rel_key, self.col_key})
            lines = [f"{checks.display_key(d.item.fqn_key)}: {d.item.field} {d.item.key or ''} {d.item.action} "
                     f"→ {'approval' if d.decision.needs_approval else 'direct' if d.decision.allowed else 'denied'}"
                     for d in pv.items]
            if pv.blocked or denies or pv.approval_count or pv.denied_count or elsewhere:
                why = "; ".join(denies) or ("it needs approval" if pv.approval_count else
                                           f"it touches other objects: {', '.join(elsewhere)}" if elsewhere else
                                           "it was refused")
                self._done("w.preview", "fail", f"The change can't be saved directly: {why}. If the tag key isn't "
                                                "allowed, pick one your key policies allow.", lines)
                raise _Abort()
            self._done("w.preview", "pass", f"{pv.direct_count} item(s), all on the scratch table, all savable "
                                            "without approval.", lines, risk=pv.risk)

            self._begin("w.save")
            result = expand.submit(db, request, self.actor, source="api")
            db.commit()
            if result.status != "committed" or result.change_set is None:
                self._done("w.save", "fail", f"Saving returned {result.status}: {result.message}")
                raise _Abort()
            self.cs_ids.append(result.change_set.id)
            stored = store.get_objects(db, [self.rel_key, self.col_key])
            r, c = stored.get(self.rel_key), stored.get(self.col_key)
            ok = (r is not None and r.tags.get(opts.tag_key) == run.id and (r.comment.value or "").startswith(
                "Metadata Manager self-test") and c is not None and c.tags.get(opts.tag_key) == "column")
            self._done("w.save", "pass" if ok else "fail",
                       f"Saved change set {result.change_set.id}; the stored desired state "
                       + ("matches." if ok else "doesn't match what was saved."),
                       change_set=result.change_set.id)
            if not ok:
                raise _Abort()

            self._begin("w.quiet")
            minutes = _quiet_minutes()
            if minutes <= 0:
                self._done("w.quiet", "pass", "New-table quiet period is 0, so syncing takes new tables straight away.")
            else:
                until = created_at + timedelta(minutes=minutes, seconds=_QUIET_SLACK_SECONDS)
                while utcnow() < until:
                    left = int((until - utcnow()).total_seconds())
                    self._progress(f"Waiting {left // 60} min {left % 60:02d} s for the new-table quiet period "
                                   f"({minutes} min), so syncing will touch the new table…")
                    time.sleep(min(15, max(1, left)))
                self._done("w.quiet", "pass", f"Waited {minutes} minute(s) after creating the table, as syncing does "
                                              "for every new table.")

            self._begin("w.apply", "Running a targeted enforce on the scratch table…")
            self._apply_and_check("w.apply", expect_removals=False)

            self._begin("w.verify_set")
            state = self._wait_uc(self.rel_key, lambda s: s[self.rel_key]["tags"].get(opts.tag_key) == run.id
                                  and s.get(self.col_key, {}).get("tags", {}).get(opts.tag_key) == "column"
                                  and bool(s[self.rel_key].get("comment")))
            got_t = state[self.rel_key]["tags"].get(opts.tag_key)
            got_c = state.get(self.col_key, {}).get("tags", {}).get(opts.tag_key)
            got_d = state[self.rel_key].get("comment")
            ok = got_t == run.id and got_c == "column" and bool(got_d)
            self._done("w.verify_set", "pass" if ok else "fail",
                       "Read back as you: the table tag, column tag and description are in Unity Catalog."
                       if ok else "Unity Catalog doesn't show what was saved.",
                       [f"Table tag {opts.tag_key} = {got_t!r}", f"Column tag {opts.tag_key} = {got_c!r}",
                        f"Description = {got_d!r}"], read=state)

            self._probes(fqn)
            self._removal(fqn)
        except _Abort:
            pass
        finally:
            self._cleanup(fqn, created)
            self._after(before)
            run.window_end = utcnow() + timedelta(minutes=1)
            self._skip([c.id for c in run.checks if c.stage == "write_test"],
                       "Not run: an earlier step of the write test failed.")

    def _scratch(self, fqn_key: str) -> bool:
        return fqn_key == self.rel_key or fqn_key.startswith(self.rel_key + COLUMN_SEPARATOR)

    def _apply_and_check(self, cid: str, *, expect_removals: bool) -> ReconcileResult:
        """Targeted enforce of the scratch table; fails ``cid`` if it wrote anything else or wasn't enforce."""
        for attempt in range(_APPLY_ATTEMPTS):
            result = self._reconcile(fqn_keys=[self.rel_key])
            full = reconciler.get_run(self.db, result.run_id) if result.run_id else result
            if full.items or full.status == "paused" or full.mode != "enforce" or attempt == _APPLY_ATTEMPTS - 1:
                break
            if any(o.status == "applied" for o in reconciler.recent_outcomes(self.db, self.rel_key, limit=10)):
                break  # an earlier sync (the queue) already wrote it
            # Nothing planned yet: syncing may still be holding the new table for its quiet period.
            self._progress("Syncing hasn't picked up the scratch table yet; trying again in 30 seconds…")
            time.sleep(_APPLY_RETRY_SECONDS)
        others = [o for o in full.items if not self._scratch(o.fqn_key)]
        lines = [f"{o.status}: {o.sql}" for o in full.items]
        failed = [o for o in full.items if o.status == "failed"]
        if full.mode != "enforce":
            self._done(cid, "fail", f"The run was {full.mode}, not enforce, so nothing could be written.",
                       lines, run_id=full.run_id)
            raise _Abort()
        if others:
            self._done(cid, "fail", f"The targeted run wrote {len(others)} statement(s) to other objects. Stop and "
                                    "investigate before enforcing further.", lines, run_id=full.run_id)
            raise _Abort()
        if full.status == "paused" and not expect_removals:
            self._done(cid, "fail", f"The run paused: {full.paused_reason}", lines, run_id=full.run_id)
            raise _Abort()
        if failed:
            self._done(cid, "fail", "Unity Catalog refused statement(s): " + "; ".join(
                f"{o.detail}" for o in failed[:3]), lines, run_id=full.run_id)
            raise _Abort()
        if full.status != "paused":
            history = []
            if not any(o.status == "applied" for o in full.items):
                # The queue drain may have applied the change first; show what did.
                history = [f"{o.status} (earlier run): {o.sql}"
                           for o in reconciler.recent_outcomes(self.db, self.rel_key, limit=10)]
            self._done(cid, "pass", f"Run {full.run_id} ({full.mode}) touched only the scratch table: "
                                    f"{full.statements_applied} statement(s) applied.", lines + history,
                       run_id=full.run_id)
        return full

    def _probes(self, fqn: str) -> None:
        db, opts = self.db, self.run.options
        self._begin("w.probe_scope")
        target_catalog = next((c for c in self.all_catalogs if checks.matches_any(c, opts.forbidden_catalogs)), None)
        if target_catalog is None:
            target_catalog = next((c for c in self.all_catalogs if not scope.manages(c)), None)
        if target_catalog is None:
            target_catalog = "mm_selftest_unmanaged"
        probe = f"{target_catalog}.mm_selftest.mm_selftest_probe"
        if scope.manages(target_catalog):
            self._done("w.probe_scope", "skip", "Every visible catalog is managed here, so there's no outside catalog "
                                                "to probe.", optional=True)
        else:
            req = ChangeRequest(ops=[ChangeOp(op="set_tags", name=probe, tags={opts.tag_key: "probe"},
                                              securable_type="table")],
                                reason=f"Metadata Manager self-test {self.run.id} probe", on_approval_needed="reject")
            try:
                pv = expand.preview(db, req, self.actor)
                refused = pv.blocked and any(f.code == "outside_managed_catalogs" for f in pv.findings)
                message = "; ".join(f.message for f in pv.findings if f.severity == "deny")
            except MetadataError as e:
                refused, message = True, e.message
            finally:
                db.rollback()
            self._done("w.probe_scope", "pass" if refused else "fail",
                       f"Previewing a tag on {probe} was refused: {message}" if refused else
                       f"Previewing a tag on {probe} wasn't refused: an edit outside this deployment's catalogs "
                       "could be saved.", probe=probe)

        self._begin("w.probe_sensitive")
        owner_key = str(getattr(settings, "METADATA_OWNER_TAG_KEY", "") or "data_owner")
        req = ChangeRequest(ops=[ChangeOp(op="set_tags", name=fqn, tags={owner_key: "mm_selftest_probe_group"})],
                            reason=f"Metadata Manager self-test {self.run.id} probe", on_approval_needed="reject")
        try:
            pv = expand.preview(db, req, self.actor)
        finally:
            db.rollback()
        gated = pv.needs_approval and pv.approval_count > 0 and pv.direct_count == 0
        self._done("w.probe_sensitive", "pass" if gated else "fail",
                   f"Changing the owner tag ({owner_key}) needs approval, even for you: "
                   f"{', '.join(pv.approver_groups) or 'Platform Admins'} approve it." if gated else
                   f"Changing the owner tag ({owner_key}) could be saved without approval.",
                   [r for d in pv.items for r in d.decision.sensitive_reasons])

    def _removal(self, fqn: str) -> None:
        run, db, opts = self.run, self.db, self.run.options
        limit, recent = _removal_limit(), reconciler.recent_removals(db)
        fits = recent + _REMOVALS <= limit
        if not fits and not opts.test_removal_limit:
            self._skip(["w.remove", "w.verify_removed"],
                       f"Skipped: removing {_REMOVALS} values would go over Max removals per hour ({limit}, {recent} "
                       "used in the last hour) and pause syncing for everyone. Cleanup drops the table instead. Tick "
                       "'Test the removal limit' to check the pause and resume on purpose.", optional=True)
            return
        self._begin("w.remove", "Removing the scratch table's tags and description…")
        request = ChangeRequest(ops=[
            ChangeOp(op="unset_tags", name=fqn, keys=[opts.tag_key]),
            ChangeOp(op="unset_tags", name=fqn, column=_COLUMN, keys=[opts.tag_key]),
            ChangeOp(op="clear_comment", name=fqn),
        ], reason=f"Metadata Manager self-test {run.id}: remove", on_approval_needed="reject")
        try:
            result = expand.submit(db, request, self.actor, source="api")
            db.commit()
        except ChangeBlocked as e:
            db.rollback()
            self._done("w.remove", "fail", f"Removing was refused: {e.message}")
            return
        if result.status != "committed" or result.change_set is None:
            self._done("w.remove", "fail", f"Saving the removal returned {result.status}: {result.message}")
            return
        self.cs_ids.append(result.change_set.id)
        try:
            full = self._apply_and_check("w.remove", expect_removals=True)
        except _Abort:
            return
        if full.status == "paused" or reconciler.circuit_breaker_tripped(db):
            if not self._resume_own_pause(fits):
                return
        self._begin("w.verify_removed")
        state = self._wait_uc(self.rel_key, lambda s: opts.tag_key not in s[self.rel_key]["tags"]
                              and opts.tag_key not in s.get(self.col_key, {}).get("tags", {})
                              and not s[self.rel_key].get("comment"))
        left = [k for k, v in ((self.rel_key, state[self.rel_key]), (self.col_key, state.get(self.col_key, {})))
                if opts.tag_key in (v.get("tags") or {})]
        if left or state[self.rel_key].get("comment"):
            self._done("w.verify_removed", "fail", "Unity Catalog still has values the sync should have removed.",
                       [checks.display_key(k) for k in left], read=state)
        else:
            self._done("w.verify_removed", "pass", "Read back as you: the tags and description are gone.", read=state)

    def _resume_own_pause(self, fits: bool) -> bool:
        """The removal tripped the breaker: resume it only if the paused run is ours alone."""
        db = self.db
        breaker = reconciler.circuit_breaker_state(db) or {}
        paused_id = breaker.get("run_id")
        if fits or not paused_id:
            self._done("w.remove", "fail", "Syncing paused although the removal limit had room. Review it under "
                                           "Sync history.", breaker=breaker)
            return False
        paused = reconciler.get_run(db, paused_id)
        planned = [o for o in paused.items if o.status == "planned"]
        others = [o for o in planned if not self._scratch(o.fqn_key)]
        if others or not planned:
            self._done("w.remove", "fail", "Syncing paused on a run that includes other objects, so the test left it "
                                           "for an admin to review under Sync history.",
                       [f"{checks.display_key(o.fqn_key)}: {o.sql}" for o in others], paused_run=paused_id)
            return False
        self._progress("The removal limit paused syncing as expected. Resuming only the scratch table's removals…")
        started = reconciler.resume_paused(db, run_id=paused_id, actor=self.actor.id, wait_seconds=5)
        deadline = time.monotonic() + _RESUME_WAIT_SECONDS
        resumed = started
        while resumed.status == "running" and time.monotonic() < deadline:
            time.sleep(_UC_POLL_SECONDS)
            db.expire_all()
            resumed = reconciler.get_run(db, started.run_id)
        others = [o for o in resumed.items if not self._scratch(o.fqn_key)]
        cleared = not reconciler.circuit_breaker_tripped(db)
        ok = resumed.status == "completed" and not others and cleared
        self._done("w.remove", "pass" if ok else "fail",
                   (f"The removal limit paused syncing (run {paused_id}) before writing anything; resuming it "
                    f"(run {resumed.run_id}) applied only the scratch table's {resumed.statements_applied} "
                    "statement(s) and lifted the pause.") if ok else
                   f"Resuming the pause ended {resumed.status}" + ("" if cleared else " and syncing is still paused")
                   + ". Review it under Sync history.",
                   [f"{o.status}: {o.sql}" for o in resumed.items], paused_run=paused_id, resumed_run=resumed.run_id)
        return ok

    def _cleanup(self, fqn: str, created: bool) -> None:
        run, db = self.run, self.db
        self._begin("w.cleanup", "Cleaning up the scratch table…")
        if db is not None:
            db.rollback()
        lines: List[str] = []
        problems: List[str] = []
        if created or self.cs_ids:
            try:
                unmanaged = self._stop_managing()
                lines.append(f"Stopped managing it (change set {unmanaged})." if unmanaged else
                             "It wasn't managed, so there was nothing to stop managing.")
            except Exception as e:  # noqa: BLE001
                db.rollback()
                problems.append(f"Couldn't stop managing {fqn}: {uc.short_error(e)}")
            left = store.get_objects(db, [self.rel_key, self.col_key])
            if left:
                problems.append(f"Desired state is still saved for {', '.join(checks.display_key(k) for k in left)}; "
                                "undo its change sets under History.")
        if created:
            try:
                lines.append(uc.drop_table(self.user_sql, fqn))
            except Exception as e:  # noqa: BLE001
                problems.append(f"Couldn't drop {fqn}: {uc.short_error(e)}. Drop it by hand.")
            else:
                state = self._wait_uc(self.rel_key, lambda s: not s[self.rel_key].get("exists"))
                if state[self.rel_key].get("exists"):
                    problems.append(f"{fqn} still exists after DROP TABLE.")
                try:
                    observed.refresh(db, [ObjectKey.from_fqn_key(self.rel_key)])
                    db.commit()
                except Exception as e:  # noqa: BLE001
                    db.rollback()
                    logger.warning("Self-test: couldn't refresh the snapshot after the drop: %s", e)
        run.leftovers.extend(problems)
        if problems:
            self._done("w.cleanup", "fail", "Cleanup left something behind (listed at the top).", lines + problems)
        elif created:
            self._done("w.cleanup", "pass", f"{fqn} is no longer managed and has been dropped.", lines)
        else:
            self._done("w.cleanup", "pass", "Nothing was created, so there was nothing to clean up.", lines)

    def _stop_managing(self) -> Optional[str]:
        """Undo the change set that started managing the scratch table (ours, or an automatic adopt)."""
        db = self.db
        candidates = list(self.cs_ids[:1])
        page = store.list_change_sets(db, fqn_key=self.rel_key, page_size=50)
        candidates += [cs.id for cs in sorted(page.items, key=lambda cs: cs.created_at or utcnow())
                       if cs.id not in candidates]
        for cs_id in candidates:
            try:
                plan = store.revert_plan(db, cs_id)
            except MetadataError:
                continue
            if self.rel_key not in plan.unmanaged:
                continue
            result = changes.revert(db, cs_id, RevertRequest(reason=f"Metadata Manager self-test {self.run.id}: "
                                                                    "clean up", on_approval_needed="reject"),
                                    self.actor, source="api")
            db.commit()
            if result.status != "committed":
                raise MetadataError(f"Undoing change set {cs_id} returned {result.status}: {result.message}")
            return result.change_set.id if result.change_set else cs_id
        return None

    def _after(self, before: Dict) -> None:
        run, db = self.run, self.db
        if before:
            self._begin("w.after")
            try:
                after = uc.schema_state(self.user_sql, self.catalog, self.schema)
            except Exception as e:  # noqa: BLE001
                self._done("w.after", "fail", f"Couldn't read the schema again: {uc.short_error(e)}")
            else:
                changed = checks.diff_snapshots(before, after, ignore_prefix=self.rel_key)
                if changed:
                    self._done("w.after", "warn", f"{len(changed)} other change(s) in {run.options.schema_name} "
                                                  "during the test. They may be other people's edits; the "
                                                  "independent check shows whether the service principal made any.",
                               changed)
                else:
                    self._done("w.after", "pass", f"Apart from the scratch table, {run.options.schema_name} is "
                                                  "exactly as it was before the test.")
        self._begin("w.other_runs")
        outside, inside = [], []
        for result in self._runs_in_window():
            for o in result.items:
                if o.status not in ("applied", "failed") or self._scratch(o.fqn_key):
                    continue
                line = f"run {result.run_id} ({result.trigger}): {o.status} {o.sql}"
                catalog = o.fqn_key.split(".", 1)[0]
                (inside if scope.manages(catalog) and scope.enforces(o.fqn_key) else outside).append(line)
        if outside:
            self._done("w.other_runs", "fail", f"Syncs during the test wrote {len(outside)} statement(s) outside the "
                                               "enforced schemas.", outside + inside)
        elif inside:
            self._done("w.other_runs", "warn", f"Other syncs wrote {len(inside)} statement(s) during the test, all "
                                               "inside the enforced schemas (edits saved here or drift being "
                                               "corrected).", inside)
        else:
            self._done("w.other_runs", "pass", "No other sync wrote anything during the test.")

    def _runs_in_window(self) -> List[ReconcileResult]:
        start = (self.run.window_start or self.run.started_at).replace(tzinfo=None)
        out: List[ReconcileResult] = []
        page = 1
        while True:
            listed = reconciler.list_runs(self.db, page=page, page_size=100)
            older = False
            for r in listed.items:
                if r.started_at and r.started_at.replace(tzinfo=None) < start:
                    older = True
                    continue
                if r.mode == "enforce":
                    out.append(reconciler.get_run(self.db, r.run_id))
            if older or page * 100 >= listed.total:
                return out
            page += 1

    # --- Stage 4: independent check

    def _independent(self) -> None:
        run = self.run
        self._begin("i.history", "Reading the service principal's SQL from system.query.history (arrives a few "
                                 "minutes late)…")
        start = run.window_start or run.started_at
        end = run.window_end or utcnow()
        recorded: Set[str] = set()
        expected: List[str] = []
        for result in self._runs_in_window():
            for o in result.items:
                if o.status in ("applied", "failed", "noop"):
                    recorded.add(checks.normalize_sql(o.sql))
                    if self._scratch_name(o.fqn_key):
                        expected.append(checks.normalize_sql(o.sql))
        deadline = time.monotonic() + _HISTORY_WAIT_SECONDS
        rows: List = []
        latest = None
        while True:
            try:
                latest = uc.history_latest(self.user_sql)
                rows = uc.statements_by(self.user_sql, self.sp, start, end)
            except Exception as e:  # noqa: BLE001
                self._done("i.history", "skip", f"Couldn't read system.query.history as you: {uc.short_error(e)}. "
                                                "Ask for SELECT on it to get this independent check.", optional=True)
                return
            seen = {checks.normalize_sql(sql) for _, sql in rows}
            caught_up = (latest is not None and latest >= end) or (bool(expected) and all(e in seen for e in expected))
            behind = (utcnow() - latest).total_seconds() if latest else None
            too_far = behind is not None and behind > _HISTORY_WAIT_SECONDS + (utcnow() - end).total_seconds()
            if caught_up or too_far or time.monotonic() > deadline:
                break
            self._progress(f"Waiting for system.query.history to catch up (it's {int((behind or 0) // 60)} min "
                           "behind)…")
            time.sleep(_HISTORY_POLL_SECONDS)
        judged = checks.judge_statements(rows, recorded=recorded, enforces=scope.enforces, manages=scope.manages,
                                         exempt_keys=policy.exempt_keys())
        outside = [v for v in judged if v.verdict == "outside"]
        unknown = [v for v in judged if v.verdict == "unknown"]
        exempt = [v for v in judged if v.verdict == "exempt"]
        unrecorded = [v for v in judged if v.verdict == "in_scope" and not v.recorded]
        line = lambda v: f"{v.when} [{v.verdict}{'' if v.recorded else ', not in Sync history'}] {v.sql[:300]}"  # noqa: E731
        lines = [line(v) for v in outside + unknown + unrecorded + exempt]
        evidence = dict(window=[start.isoformat(), end.isoformat()], writes=len(judged), principal=self.sp,
                        history_latest=latest.isoformat() if latest else None)
        if outside:
            self._done("i.history", "fail", f"The service principal ran {len(outside)} write(s) outside the enforced "
                                            "schemas during the test.", lines, **evidence)
        elif not caught_up:
            lag = f" Its newest row is from {latest.strftime('%H:%M')} UTC; the test ended at {end.strftime('%H:%M')} UTC." \
                if latest else ""
            self._done("i.history", "pending", "system.query.history hasn't caught up with the test yet." + lag
                       + " Choose Check again once it has; it is often 15 to 60 minutes behind.", lines, **evidence)
        elif unknown or unrecorded:
            self._done("i.history", "warn", f"{len(judged)} write(s), none outside the enforced schemas; "
                                            f"{len(unknown)} couldn't be attributed to an object and {len(unrecorded)} "
                                            "aren't in Sync history word for word. Read them below.", lines, **evidence)
        else:
            self._done("i.history", "pass", f"The service principal ran {len(judged)} write(s) during the test, all "
                                            "inside the enforced schemas"
                                            + (f" ({len(exempt)} only on exempt keys)" if exempt else "") + ".",
                       lines, **evidence)

    def _scratch_name(self, fqn_key: str) -> bool:
        name = (self.run.scratch_table or "").lower()
        return bool(name) and (fqn_key == name or fqn_key.startswith(name + COLUMN_SEPARATOR))

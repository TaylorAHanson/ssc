"""The self-test report: its DTOs, where it's kept, and its Markdown download.

Runs are kept in ``metadata_sync_state`` under ``selftest:run:<id>`` (no new table),
newest ``KEEP_RUNS`` only. Every check is saved as it changes, so the page can poll a
running test and a test cut off by a restart still shows how far it got.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.metadata import MetadataSyncStateModel

logger = logging.getLogger(__name__)

KEY_PREFIX = "selftest:run:"
KEEP_RUNS = 25
# A running test whose report hasn't been saved for this long was cut off (restart, redeploy).
STALE_AFTER = timedelta(minutes=20)

CheckStatus = Literal["pending", "running", "pass", "warn", "fail", "skip"]
Stage = Literal["gates", "blast_radius", "write_test", "independent"]
RunState = Literal["running", "finished", "failed"]
Verdict = Literal["pass", "pass_with_warnings", "fail", "incomplete"]

STAGE_TITLES: Dict[str, str] = {
    "gates": "1. Gates: settings, scope and grants",
    "blast_radius": "2. Blast radius: what enforcement would change now",
    "write_test": "3. Write test on a scratch table",
    "independent": "4. Independent check: SQL the service principal ran",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Check(BaseModel):
    id: str
    stage: Stage
    title: str
    status: CheckStatus = "pending"
    # One or two sentences: what was found.
    summary: str = ""
    # Bullet lines shown under the summary (objects, tags, statements).
    details: List[str] = Field(default_factory=list)
    # Raw evidence for the download: SQL run, values read, run ids.
    evidence: Dict[str, Any] = Field(default_factory=dict)
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


class SelfTestOptions(BaseModel):
    # catalog.schema the write test runs in; must be one of the enforced schemas.
    schema_name: str = Field(min_length=3, max_length=400)
    # Catalogs (names or patterns) this deployment must never be able to write, e.g. *_prd.
    forbidden_catalogs: List[str] = Field(default_factory=list, max_length=50)
    # Tag key the scratch table gets; must be allowed by the key policies.
    tag_key: str = Field(default="mm_selftest", min_length=1, max_length=255)
    # When the removal limit can't absorb the test's removals: trip the breaker on purpose and
    # resume it (alerts the governance group). Off = the removal step is skipped instead.
    test_removal_limit: bool = False


class SelfTestRun(BaseModel):
    id: str
    actor: str
    actor_display: Optional[str] = None
    state: RunState = "running"
    verdict: Optional[Verdict] = None
    verdict_reason: str = ""
    options: SelfTestOptions
    started_at: datetime
    finished_at: Optional[datetime] = None
    # What's happening now, shown under the button while running ("Waiting 6 min for ...").
    progress: str = ""
    scratch_table: Optional[str] = None
    # Anything cleanup couldn't remove, so nobody has to guess.
    leftovers: List[str] = Field(default_factory=list)
    # The window the independent check searches (test start to cleanup end).
    window_start: Optional[datetime] = None
    window_end: Optional[datetime] = None
    deployment: Dict[str, Any] = Field(default_factory=dict)
    checks: List[Check] = Field(default_factory=list)

    def check(self, check_id: str) -> Optional[Check]:
        return next((c for c in self.checks if c.id == check_id), None)


class SelfTestSummary(BaseModel):
    id: str
    actor: str
    state: RunState
    verdict: Optional[Verdict] = None
    schema_name: str
    started_at: datetime
    finished_at: Optional[datetime] = None


class SelfTestDefaults(BaseModel):
    """What the start form offers: the enforced schemas and suggested forbidden catalogs."""

    enabled: bool = True
    reconcile_mode: str
    managed_catalogs: List[str] = Field(default_factory=list)
    enforce_schemas: List[str] = Field(default_factory=list)
    # Schemas the write test may use: enforce entries that name one schema exactly.
    schema_choices: List[str] = Field(default_factory=list)
    suggested_forbidden: List[str] = Field(default_factory=list)
    removal_limit: int = 0
    quiet_minutes: int = 0
    running_id: Optional[str] = None


# --- Persistence ----------------------------------------------------------------------


def save(db: Session, run: SelfTestRun) -> None:
    key = KEY_PREFIX + run.id
    value = run.model_dump(mode="json")
    row = db.get(MetadataSyncStateModel, key)
    if row is None:
        db.add(MetadataSyncStateModel(key=key, value=value, updated_at=utcnow()))
    else:
        row.value = value
        row.updated_at = utcnow()
    db.commit()


def load(db: Session, run_id: str) -> Optional[SelfTestRun]:
    row = db.get(MetadataSyncStateModel, KEY_PREFIX + (run_id or ""), populate_existing=True)
    if row is None or not row.value:
        return None
    run = SelfTestRun.model_validate(row.value)
    return _close_if_stale(db, run, row.updated_at)


def _close_if_stale(db: Session, run: SelfTestRun, updated_at: Optional[datetime]) -> SelfTestRun:
    if run.state != "running" or updated_at is None or utcnow() - updated_at < STALE_AFTER:
        return run
    from app.services.metadata.selftest import runner

    if runner.is_running_here(run.id):
        return run
    run.state = "failed"
    run.verdict = "incomplete"
    run.verdict_reason = (
        "The test stopped part-way (the app restarted or was redeployed). Check the scratch table below and "
        "Sync history, then run it again."
    )
    for check in run.checks:
        if check.status in ("pending", "running"):
            check.status = "skip"
            check.summary = check.summary or "Not run: the test stopped before this step."
    if run.scratch_table and run.scratch_table not in run.leftovers:
        run.leftovers.append(f"Scratch table {run.scratch_table} may still exist; drop it by hand if it does.")
    run.finished_at = run.finished_at or utcnow()
    save(db, run)
    return run


def list_runs(db: Session, limit: int = KEEP_RUNS) -> List[SelfTestSummary]:
    rows = (
        db.query(MetadataSyncStateModel)
        .filter(MetadataSyncStateModel.key.like(KEY_PREFIX + "%"))
        .order_by(MetadataSyncStateModel.updated_at.desc())
        .limit(limit)
        .all()
    )
    out: List[SelfTestSummary] = []
    for row in rows:
        try:
            run = _close_if_stale(db, SelfTestRun.model_validate(row.value or {}), row.updated_at)
        except Exception:  # noqa: BLE001 - one unreadable row mustn't hide the rest
            logger.warning("Self-test: couldn't read stored run %s", row.key, exc_info=True)
            continue
        out.append(SelfTestSummary(
            id=run.id, actor=run.actor, state=run.state, verdict=run.verdict,
            schema_name=run.options.schema_name, started_at=run.started_at, finished_at=run.finished_at,
        ))
    return sorted(out, key=lambda s: s.started_at, reverse=True)


def prune(db: Session, keep: int = KEEP_RUNS) -> int:
    rows = (
        db.query(MetadataSyncStateModel.key)
        .filter(MetadataSyncStateModel.key.like(KEY_PREFIX + "%"))
        .order_by(MetadataSyncStateModel.updated_at.desc())
        .offset(keep)
        .all()
    )
    for (key,) in rows:
        db.query(MetadataSyncStateModel).filter(MetadataSyncStateModel.key == key).delete()
    if rows:
        db.commit()
    return len(rows)


# --- Verdict --------------------------------------------------------------------------


def verdict(run: SelfTestRun) -> tuple:
    """(verdict, reason) from the checks: any fail fails; a skipped write test is incomplete."""
    failed = [c for c in run.checks if c.status == "fail"]
    if failed:
        names = "; ".join(c.title for c in failed[:4]) + (f" and {len(failed) - 4} more" if len(failed) > 4 else "")
        return "fail", f"{len(failed)} check(s) failed: {names}."
    unfinished = [c for c in run.checks if c.status in ("pending", "running")]
    core_skipped = [c for c in run.checks if c.stage in ("gates", "write_test") and c.status == "skip"
                    and not c.evidence.get("optional")]
    if not core_skipped and unfinished and all(c.stage == "independent" for c in unfinished):
        return "incomplete", ("Everything else passed; the independent check is waiting for system.query.history to "
                              "catch up. Choose Check again later to finish it.")
    if unfinished or core_skipped:
        return "incomplete", "Some checks didn't run, so this result doesn't prove the deployment is safe."
    warned = [c for c in run.checks if c.status == "warn"]
    if warned:
        return "pass_with_warnings", f"No check failed; read the {len(warned)} warning(s) before widening enforcement."
    return "pass", "Every check passed."


# --- Markdown -------------------------------------------------------------------------

_STATUS_LABEL = {
    "pass": "PASS", "warn": "WARN", "fail": "FAIL", "skip": "SKIPPED", "pending": "NOT RUN", "running": "RUNNING",
}
_VERDICT_LABEL = {
    "pass": "PASS", "pass_with_warnings": "PASS WITH WARNINGS", "fail": "FAIL", "incomplete": "INCOMPLETE",
}


def _cell(value: Any) -> str:
    """Report text quotes object names, tags and UC errors: keep it inert in Markdown."""
    from app.services.app_code_review.report import safe_text

    return safe_text(str(value if value is not None else ""), limit=4000)


def _code(value: Any) -> str:
    from app.services.app_code_review.report import safe_code

    return safe_code(str(value if value is not None else ""), limit=400)


def _fence(text: str) -> str:
    """A fenced block longer than any backtick run inside, so the content can't close it."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}json\n{text}\n{fence}"


def to_markdown(run: SelfTestRun, brand: str = "") -> str:
    lines: List[str] = []
    title = f"{brand} Metadata Manager self-test".strip()
    lines.append(f"# {_cell(title)}")
    lines.append("")
    lines.append(f"**Verdict: {_VERDICT_LABEL.get(run.verdict or '', 'RUNNING')}**. {_cell(run.verdict_reason)}")
    lines.append("")
    lines.append(f"- Test id: {_code(run.id)}")
    lines.append(f"- Started by: {_cell(run.actor_display or run.actor)}")
    lines.append(f"- Started: {run.started_at.isoformat()}Z")
    if run.finished_at:
        lines.append(f"- Finished: {run.finished_at.isoformat()}Z")
    lines.append(f"- Test schema: {_code(run.options.schema_name)}")
    if run.options.forbidden_catalogs:
        lines.append(f"- Catalogs that must never be writable: {_cell(', '.join(run.options.forbidden_catalogs))}")
    if run.scratch_table:
        lines.append(f"- Scratch table: {_code(run.scratch_table)}")
    for key, value in sorted(run.deployment.items()):
        lines.append(f"- {_cell(key)}: {_cell(value)}")
    if run.leftovers:
        lines.append("")
        lines.append("## Left behind")
        lines.extend(f"- {_cell(item)}" for item in run.leftovers)
    for stage, stage_title in STAGE_TITLES.items():
        checks = [c for c in run.checks if c.stage == stage]
        if not checks:
            continue
        lines.append("")
        lines.append(f"## {stage_title}")
        for check in checks:
            lines.append("")
            lines.append(f"### [{_STATUS_LABEL[check.status]}] {_cell(check.title)}")
            if check.summary:
                lines.append("")
                lines.append(_cell(check.summary))
            if check.details:
                lines.append("")
                lines.extend(f"- {_cell(d)}" for d in check.details)
            if check.evidence:
                lines.append("")
                lines.append("<details><summary>Evidence</summary>")
                lines.append("")
                lines.append(_fence(_evidence_text(check.evidence)))
                lines.append("")
                lines.append("</details>")
    lines.append("")
    return "\n".join(lines)


def _evidence_text(evidence: Dict[str, Any]) -> str:
    import json

    return json.dumps(evidence, indent=2, sort_keys=True, default=str)

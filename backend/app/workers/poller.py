"""
Polling worker for processing request state machine transitions.

This worker polls the database for pending requests and processes them
in parallel with proper locking, error handling, and retry logic.

Also polls the GitOps volume for status updates on Terraform requests.
"""
import asyncio
import logging
import os
import socket
import time
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from typing import Any, Optional
from sqlalchemy import or_, and_
from sqlalchemy.orm import Session
from app.db.session import get_lakebase_session, get_engine, reset_database_connection
from app.db.base import Base
from app.db import RequestModel, FailureModel
from app.state_machines.lock import acquire_lock, release_lock, heartbeat_lock
from app.models.request import RequestStatus, RequestType
from app.db.report_subscription import ReportSubscription
from croniter import croniter, CroniterBadCronError
import uuid
from app.core.config import settings, _yaml_config
from app.core.exceptions import RetryableError, PermanentError
from app.workers.tasks.sync_calendar import sync_calendar_task
from app.workers.tasks.sync_data_assets import sync_data_assets_task
from app.workers.tasks.sync_contracts import sync_contracts_task
from app.workers.tasks.user_context_maintenance import user_context_maintenance_task
from app.workers.tasks.sentinel_retention import sentinel_retention_task
import traceback

logger = logging.getLogger(__name__)

# States that require GitOps volume polling
TERRAFORM_POLLING_STATES = {"terraform_planning", "awaiting_approval", "terraform_applying"}

# Generate unique worker ID
_worker_id = f"poll-worker-{socket.gethostname()}-{os.getpid()}"

_next_sentinel_time = None

# Strong references to detached upkeep tasks. asyncio holds only a weak
# reference, so a fire-and-forget task can be garbage-collected mid-run and
# silently cancelled (see the note on _detached_tasks below).
_background_tasks: set = set()


async def _in_job_context(name: str, coro) -> Any:
    from app.core.logging_formatter import job_log_context

    with job_log_context(name):
        return await coro


# The server's event loop, recorded at startup so a sync endpoint (which FastAPI
# runs in a worker thread, with no loop of its own) can still start a job on it.
_main_loop: Optional[asyncio.AbstractEventLoop] = None


def set_main_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _main_loop
    _main_loop = loop


def _start_task(coro, name: str) -> asyncio.Task:
    task = asyncio.create_task(_in_job_context(name, coro), name=f"job-{name}")
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


def _spawn_background(coro, name: str = "background") -> Optional[asyncio.Task]:
    """Start a detached upkeep task, holding a strong reference until it ends.

    ``name`` tags every line the task logs (``path: job:<name>`` plus a run id), so
    one run's lines can be picked out of the rest.

    Safe to call from any thread. Off the event loop the task is handed to the
    server's loop and ``None`` is returned; with no server loop (a script or a
    test) it runs on its own loop in a daemon thread.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        return _start_task(coro, name)

    loop = _main_loop
    if loop is not None and loop.is_running() and not loop.is_closed():
        loop.call_soon_threadsafe(_start_task, coro, name)
        return None

    import threading

    logger.info("No server event loop; running background job %s on its own thread", name)
    threading.Thread(
        target=asyncio.run, args=(_in_job_context(name, coro),), name=f"job-{name}", daemon=True,
    ).start()
    return None


# The last metadata reconciler problem logged, so a repeating one is reported once.
_metadata_reconcile_last_issue: Optional[str] = None


def _note_metadata_reconcile_issue(issue: str, *, exc_info: bool = False) -> None:
    global _metadata_reconcile_last_issue
    if issue != _metadata_reconcile_last_issue:
        logger.error(issue, exc_info=exc_info)
        _metadata_reconcile_last_issue = issue


def _metadata_reconcile_enabled() -> bool:
    """features.metadata_v2 is on and METADATA_RECONCILE_MODE isn't ``off``."""
    if not (_yaml_config.get("features", {}) or {}).get("metadata_v2", False):
        return False
    try:
        from app.services.metadata.reconciler import current_mode

        return current_mode() != "off"
    except Exception as e:  # noqa: BLE001 - never let the reconciler break the poll cycle
        _note_metadata_reconcile_issue(f"Couldn't read the metadata reconcile mode: {e}", exc_info=True)
        return False


async def _safe_metadata_reconcile(semaphore: asyncio.Semaphore) -> None:
    """One reconciler pass (leader only); a slow pass isn't overlapped and nothing it raises escapes."""
    global _metadata_reconcile_last_issue
    if semaphore.locked():
        return  # The previous pass is still running
    async with semaphore:
        try:
            from app.services.metadata import reconciler

            await reconciler.reconcile_task()
            _metadata_reconcile_last_issue = None
        except NotImplementedError:
            if _metadata_reconcile_last_issue != "not_implemented":
                logger.info("The metadata reconciler isn't available in this build yet; skipping it.")
                _metadata_reconcile_last_issue = "not_implemented"
        except Exception as e:  # noqa: BLE001
            _note_metadata_reconcile_issue(f"Error in background metadata reconcile: {e}", exc_info=True)

async def _safe_metadata_auto_describe(semaphore: asyncio.Semaphore) -> None:
    """One pass of automatic descriptions for adopted tables (leader only); never overlapped, never raises."""
    if semaphore.locked():
        return
    async with semaphore:
        try:
            from app.services.metadata import auto_describe

            await auto_describe.drain_task()
        except Exception as e:  # noqa: BLE001
            logger.error(f"Error in background metadata auto-describe: {e}", exc_info=True)


async def process_enforcement_sentinel_cron():
    """Check if it's time to run the enforcement sentinel and spawn it."""
    global _next_sentinel_time
    now = datetime.now(timezone.utc)
    
    cron_expr = getattr(settings, 'ENFORCEMENT_SENTINEL_CRON', '*/30 * * * *')
    if not cron_expr:
        return
        
    if _next_sentinel_time is None:
        try:
            iter = croniter(cron_expr, now)
            _next_sentinel_time = iter.get_next(datetime)
        except CroniterBadCronError:
            logger.error(f"Invalid ENFORCEMENT_SENTINEL_CRON expression: {cron_expr}")
            return
            
    if now >= _next_sentinel_time:
        # Time to run
        db = get_lakebase_session()
        try:
            # Check if there is an active (in-flight) sentinel run to avoid duplicates.
            # "In flight" = any non-terminal run (matches how process_open_requests
            # treats work). A run only *blocks* a new scheduled run if it's genuinely
            # still being worked: either it was updated recently OR it holds a live
            # lock. A run that's been orphaned (worker died -> lock expired AND no
            # update for a while) is considered stale and must NOT stall scheduling
            # forever. (RequestModel/RequestType/RequestStatus are module-scope imports.)
            now_naive = datetime.utcnow()  # locked_until / updated_at are naive UTC
            stale_minutes = getattr(settings, 'ENFORCEMENT_SENTINEL_STALE_MINUTES', 45)
            stale_cutoff = now_naive - timedelta(minutes=stale_minutes)
            terminal_statuses = [
                RequestStatus.COMPLETED.value,
                RequestStatus.REJECTED.value,
                RequestStatus.FAILED.value,
            ]
            active_run = db.query(RequestModel).filter(
                RequestModel.type == RequestType.ENFORCEMENT_SENTINEL.value,
                RequestModel.status.notin_(terminal_statuses),
                or_(
                    RequestModel.updated_at >= stale_cutoff,
                    and_(
                        RequestModel.locked_until.isnot(None),
                        RequestModel.locked_until > now_naive,
                    ),
                ),
            ).first()

            # No live run? Then any non-terminal Sentinel rows are orphaned/stale
            # (dead worker, killed process, an old GC'd task). FAIL them before
            # spawning, so they can't be re-picked and run concurrently with the
            # fresh one — the "why do I see 2?" duplicate (docs/SENTINEL_TROUBLESHOOTING.md,
            # Finding 3). A genuinely healthy long run renews its lock via the
            # heartbeat, so it registers as active_run above and is never touched here.
            if not active_run:
                stale_runs = db.query(RequestModel).filter(
                    RequestModel.type == RequestType.ENFORCEMENT_SENTINEL.value,
                    RequestModel.status.notin_(terminal_statuses),
                ).all()
                for sr in stale_runs:
                    logger.warning(
                        "Enforcement Sentinel run %s appears stale (status=%s, updated_at=%s, "
                        "locked_until=%s); marking FAILED before spawning a fresh scheduled run.",
                        sr.id, sr.status, sr.updated_at, sr.locked_until,
                    )
                    sr.status = RequestStatus.FAILED.value
                    sr.current_state = "failed"
                    sr.locked_by = None
                    sr.locked_until = None
                    sr.last_failure = now_naive
                    sr.last_error = {
                        "error": "Superseded by a fresh scheduled run (orphaned/stale)."
                    }
                    sr.updated_at = now

            if not active_run:
                req_id = f"req-{uuid.uuid4()}"
                new_request = RequestModel(
                    id=req_id,
                    type=RequestType.ENFORCEMENT_SENTINEL.value,
                    title="Scheduled OmniGuard Run",
                    status=RequestStatus.PENDING.value,
                    current_state="pending",
                    state_context={},
                    created_at=now,
                    updated_at=now
                )
                db.add(new_request)
                db.commit()
                logger.info(f"Spawned scheduled Enforcement Sentinel request {req_id}")
            else:
                logger.info("Skipping scheduled Enforcement Sentinel run as one is already active.")
                
        except Exception as e:
            logger.error(f"Failed to spawn scheduled Sentinel run: {e}", exc_info=True)
            db.rollback()
        finally:
            db.close()
            
        # Calculate next time
        try:
            iter = croniter(cron_expr, now)
            _next_sentinel_time = iter.get_next(datetime)
        except CroniterBadCronError:
            pass



async def start_poller():
    """Start the background poller."""
    logger.info(f"Starting background poller (worker_id: {_worker_id})...")
    
    # Ensure tables exist (for SQLite dev)
    try:
        import app.db  # Ensure all models are registered
        engine = get_engine()
        Base.metadata.create_all(bind=engine)
        logger.info("Database tables verified.")
    except Exception as e:
        logger.error(f"Failed to verify database tables: {e}")
    
    # Get polling interval from config (default 5 seconds)
    poll_interval = getattr(settings, 'POLLER_INTERVAL_SECONDS', 5)
    logger.info(f"Poller configured with interval: {poll_interval} seconds")

    # Log which scheduled sync features are ON at startup. A common "why is my
    # data stale?" cause is the data_discovery feature being off — in which case
    # the poller never triggers the data-asset sync at all. Surfacing this once
    # here (rather than silently skipping every cycle) makes it obvious.
    _feat = _yaml_config.get("features", {}) or {}
    _contract_cron = (getattr(settings, "CONTRACT_SYNC_CRON", "") or "").strip()
    logger.info(
        "Poller sync features: calendar=%s, data_discovery=%s (asset_cron=%s, contract_cron=%s, "
        "workspace_cache=%s), sentinel=%s. Contract sync is %s — %s.",
        _feat.get("calendar", False),
        _feat.get("data_discovery", False),
        getattr(settings, "DATA_ASSET_SYNC_CRON", ""),
        _contract_cron or "(disabled)",
        "on" if getattr(settings, "WORKSPACE_CACHE_ENABLED", True) else "off",
        _feat.get("sentinel", False),
        "SCHEDULED" if _contract_cron else "MANUAL-only",
        "runs on contract_cron above" if _contract_cron
        else "ODCS contracts refresh only when 'Sync Data Contracts' is clicked (set CONTRACT_SYNC_CRON to automate)",
    )
    logger.info(
        "Poller metadata reconciler: %s.",
        "on" if _metadata_reconcile_enabled() else "off (features.metadata_v2 is off or METADATA_RECONCILE_MODE=off)",
    )
    
    poll_count = 0
    consecutive_db_errors = 0
    
    # Use a semaphore to limit concurrent asset sync tasks if they run long
    sync_semaphore = asyncio.Semaphore(1)
    # Contract sync is heavier (LLM per dataset) and can run for minutes; its own
    # semaphore keeps a slow run from overlapping itself without blocking the
    # lightweight data-asset sync.
    contract_sync_semaphore = asyncio.Semaphore(1)
    # Preview-feature sync reads every target workspace (~10s each); keep one at a time.
    preview_sync_semaphore = asyncio.Semaphore(1)
    # Access-rules CSV export writes every managed sheet; keep one at a time.
    rbac_export_semaphore = asyncio.Semaphore(1)
    # A metadata reconcile pass can read and write many UC objects; keep one at a time.
    metadata_reconcile_semaphore = asyncio.Semaphore(1)
    # Model calls for automatic descriptions; one pass at a time, apart from the reconciler's.
    metadata_describe_semaphore = asyncio.Semaphore(1)

    # Elect a single active poller cluster-wide (no-op on SQLite). Replicas that
    # aren't the leader idle here so we don't run N copies of the poll cycle.
    elector = None
    if getattr(settings, "POLLER_LEADER_ELECTION", True):
        from app.workers.leader import PollerLeaderElector
        elector = PollerLeaderElector()
    _was_leader = True

    while True:
        poll_count += 1
        try:
            if elector is not None and not elector.is_leader():
                if _was_leader:
                    logger.info("Poller is a follower (another replica holds leadership); idling.")
                    _was_leader = False
                await asyncio.sleep(poll_interval)
                continue
            if elector is not None and not _was_leader:
                logger.info("Poller became the leader; processing requests.")
                _was_leader = True

            logger.debug(f"Poller cycle #{poll_count} - checking for requests...")
            
            # Start sync tasks in background so they don't block request processing
            if _yaml_config.get("features", {}).get("calendar", False):
                _spawn_background(sync_calendar_task(), "calendar_sync")
                
            if _yaml_config.get("features", {}).get("data_discovery", False):
                async def safe_sync_data_assets():
                    if sync_semaphore.locked():
                        return # Already syncing
                    async with sync_semaphore:
                        try:
                            await sync_data_assets_task()
                        except Exception as e:
                            logger.error(f"Error in background data asset sync: {e}", exc_info=True)
                
                _spawn_background(safe_sync_data_assets(), "data_asset_sync")

                # Scheduled ODCS contract sync (cron-gated inside the task;
                # no-op unless CONTRACT_SYNC_CRON is set). Shares the
                # data_discovery feature gate since it operates on the same
                # governed data assets.
                async def safe_sync_contracts():
                    if contract_sync_semaphore.locked():
                        return  # Already syncing contracts
                    async with contract_sync_semaphore:
                        try:
                            await sync_contracts_task()
                        except Exception as e:
                            logger.error(f"Error in background contract sync: {e}", exc_info=True)

                _spawn_background(safe_sync_contracts(), "contract_sync")

            if _yaml_config.get("features", {}).get("sentinel", False):
                await process_enforcement_sentinel_cron()

            if _yaml_config.get("features", {}).get("preview_features", False):
                async def safe_sync_preview_features():
                    if preview_sync_semaphore.locked():
                        return  # Already syncing
                    async with preview_sync_semaphore:
                        try:
                            from app.services.preview_features.sync import preview_feature_sync_task

                            await preview_feature_sync_task()
                        except Exception as e:
                            logger.error(f"Error in background preview-feature sync: {e}", exc_info=True)

                _spawn_background(safe_sync_preview_features(), "preview_feature_sync")

            if _yaml_config.get("features", {}).get("training_admin", False):
                async def safe_sync_academy_catalog():
                    try:
                        from app.services.training_catalog import academy_sync_task

                        await academy_sync_task()
                    except Exception as e:
                        logger.error(f"Error in background Academy catalog sync: {e}", exc_info=True)

                _spawn_background(safe_sync_academy_catalog(), "academy_sync")

            if _yaml_config.get("features", {}).get("rbac", False):
                async def safe_rbac_export():
                    if rbac_export_semaphore.locked():
                        return  # Already exporting
                    async with rbac_export_semaphore:
                        try:
                            from app.services.rbac.csv_export import rbac_export_task

                            await rbac_export_task()
                        except Exception as e:
                            logger.error(f"Error in background access-rules export: {e}", exc_info=True)

                _spawn_background(safe_rbac_export(), "access_rules_export")

            if _yaml_config.get("features", {}).get("context_catalog", False):
                # Cron- and toggle-gated inside the task; overlapping runs are skipped there.
                from app.workers.tasks.context_catalog_reminders import context_catalog_reminders_task

                _spawn_background(context_catalog_reminders_task(), "context_catalog_reminders")

                # Embeds new/changed passages for semantic search; self-throttled, a no-op where the
                # database has no pgvector (it then checks again in 30 s).
                from app.workers.tasks.context_search_index import context_search_index_task

                _spawn_background(context_search_index_task(), "context_search_index")

                async def safe_context_catalog_git_sync():
                    # Toggle- and cron-gated inside; a running sync makes it a no-op.
                    try:
                        from app.services.context_catalog_git import git_sync_task

                        await git_sync_task()
                    except Exception as e:
                        logger.error(f"Error in background Context Catalog Git sync: {e}", exc_info=True)

                _spawn_background(safe_context_catalog_git_sync(), "context_catalog_git_sync")

            # Mode isn't checked here: the pass re-reads it from the database, so a change saved on another
            # replica (turning syncing on or off) takes effect on the leader.
            if (_yaml_config.get("features", {}) or {}).get("metadata_v2", False):
                _spawn_background(_safe_metadata_reconcile(metadata_reconcile_semaphore), "metadata_reconcile")
                _spawn_background(_safe_metadata_auto_describe(metadata_describe_semaphore),
                                  "metadata_auto_describe")

            # Pre-warm user profiles + prune retained user data. Self-throttled
            # (well below the poll interval) and detached, so a slow identity
            # provider can't hold up request processing. Strong reference held
            # for the same reason as _detached_tasks below: asyncio keeps only a
            # weak one, and a GC'd task dies silently mid-run.
            _spawn_background(user_context_maintenance_task(), "user_context_maintenance")
            # OmniGuard scan retention: hourly, bounded, off unless a retention period is set.
            _spawn_background(sentinel_retention_task(), "sentinel_retention")

            await process_open_requests()
            await process_scheduled_reports()

            consecutive_db_errors = 0  # Reset on success
        except Exception as e:
            error_msg = str(e).lower()
            is_auth_error = (
                "failed to decode token" in error_msg or
                "authentication failed" in error_msg or
                "password authentication failed" in error_msg or
                "operationalerror" in error_msg
            )
            
            if is_auth_error:
                consecutive_db_errors += 1
                logger.error(
                    f"Database auth error in poller (cycle #{poll_count}, consecutive: {consecutive_db_errors}): {e}"
                )
                
                # After 3 consecutive auth errors, reset the connection pool
                if consecutive_db_errors >= 3:
                    logger.warning("🔄 Too many consecutive DB auth errors - resetting connection pool...")
                    reset_database_connection()
                    consecutive_db_errors = 0
            else:
                logger.error(f"Error in poller loop (cycle #{poll_count}): {e}", exc_info=True)
        
        await asyncio.sleep(poll_interval)


# Request types whose single processing step can run for a long time (a Sentinel
# run scans every target workspace inside one step). These are processed detached
# from the awaited batch so a slow/hung one can't freeze the whole poll loop.
_DETACHED_REQUEST_TYPES = {RequestType.ENFORCEMENT_SENTINEL.value}

# Ids currently being processed by a detached task — guards the brief window
# between launching the task and its DB lock being set, so a fast next cycle
# doesn't launch a duplicate.
_inflight_detached: set = set()

# Strong references to the in-flight detached Task objects. asyncio keeps only a
# WEAK reference to a task, so a fire-and-forget task tracked solely by its
# request-id string (in _inflight_detached) can be garbage-collected mid-run and
# silently cancelled — the run then freezes in its last-written status (e.g.
# 'discovering') with no exception and no logs. Holding the Task here until it
# finishes prevents that. See docs/SENTINEL_TROUBLESHOOTING.md (Finding 1).
_detached_tasks: set = set()


def _launch_detached(request_id: str) -> None:
    """Process a long-running request off the awaited batch (fire-and-forget).

    Concurrency is bounded per-run; the DB lock inside ``process_single_request``
    is the real duplicate-pickup guard, with ``_inflight_detached`` covering the
    pre-lock window. Exceptions are logged by the wrapper so a detached failure is
    never swallowed silently.
    """
    if request_id in _inflight_detached:
        return
    _inflight_detached.add(request_id)

    async def _run() -> None:
        try:
            await process_single_request(
                asyncio.Semaphore(settings.POLLER_MAX_CONCURRENT), request_id
            )
        except Exception as e:  # noqa: BLE001
            logger.error(
                "Detached processing of request %s failed: %s", request_id, e,
                exc_info=True,
            )
        finally:
            _inflight_detached.discard(request_id)

    # Keep a STRONG reference to the task until it completes; asyncio only holds a
    # weak one, so without this the task can be GC'd mid-flight and silently die.
    task = asyncio.create_task(_run(), name=f"sentinel-detached-{request_id}")
    _detached_tasks.add(task)
    task.add_done_callback(_detached_tasks.discard)


async def process_open_requests():
    """Find and process all open requests in parallel."""
    db = get_lakebase_session()
    try:
        # Find requests that need processing (not completed/rejected/failed)
        # and are not locked (or lock has expired)
        now = datetime.now(timezone.utc)
        # Process pending requests AND failed requests that might be recoverable
        # Failed requests in non-terminal states (like terraform_applying) may have
        # success facts that can transition them to completed
        terminal_states = {"completed", "rejected", "failed"}
        
        requests = db.query(RequestModel).filter(
            or_(
                # Normal pending requests
                RequestModel.status.notin_([
                    RequestStatus.COMPLETED.value, 
                    RequestStatus.REJECTED.value,
                    "failed"
                ]),
                # Failed requests NOT in terminal states (may be recoverable)
                (RequestModel.status == "failed") & (RequestModel.current_state.notin_(terminal_states))
            ),
            # Only process requests that are not locked or have expired locks.
            # locked_until is a timezone-naive UTC column, so compare against
            # naive UTC to avoid offset-naive vs offset-aware comparison errors.
            or_(
                RequestModel.locked_by.is_(None),
                RequestModel.locked_until < datetime.utcnow()
            ),
            # Only if we haven't exhausted retry attempts
            RequestModel.retry_count < RequestModel.max_retries
        ).order_by(RequestModel.created_at.asc()).limit(settings.POLLER_BATCH_SIZE).all()
        
        if not requests:
            logger.debug("No requests found to process")
            return  # No work to do
        
        logger.debug(f"Found {len(requests)} request(s) to process: {[f'{r.id} ({r.current_state})' for r in requests]}")

        # Long-running request types (a Sentinel scan processes its whole
        # multi-workspace discovery inside ONE step) are launched DETACHED so they
        # never hold up the awaited batch below. Awaiting them here means a single
        # slow/hung scan blocks ``asyncio.gather``, which stops the poll loop from
        # cycling, which freezes EVERY other request — the "nothing moves" failure.
        # The per-request DB lock still prevents duplicate pickup across cycles;
        # ``_inflight_detached`` guards the brief window before that lock is set.
        semaphore = asyncio.Semaphore(settings.POLLER_MAX_CONCURRENT)

        batch = []
        # Strict single-active guard for detached Sentinel scans: at most ONE runs
        # cluster-wide at a time. ``_inflight_detached`` only ever holds Sentinel
        # ids (the sole detached type), so a non-empty set means one is already
        # running from a prior cycle. Together with leader election (one leader)
        # and the per-request DB lock, this prevents the duplicate concurrent scans
        # in docs/SENTINEL_TROUBLESHOOTING.md (Finding 3). Extra non-terminal rows
        # are deferred, not run in parallel; the cron fails genuinely stale ones.
        sentinel_inflight = bool(_inflight_detached)
        for request in requests:
            if request.type in _DETACHED_REQUEST_TYPES:
                if sentinel_inflight:
                    logger.info(
                        "Deferring Sentinel run %s: another Sentinel scan is already in "
                        "flight (strict one-at-a-time).", request.id,
                    )
                    continue
                _launch_detached(request.id)
                sentinel_inflight = True
            else:
                batch.append(request)

        if batch:
            tasks = [process_single_request(semaphore, request.id) for request in batch]
            # Wait for all tasks to complete, allowing exceptions
            results = await asyncio.gather(*tasks, return_exceptions=True)
            # Log any exceptions that occurred
            for i, result in enumerate(results):
                if isinstance(result, Exception):
                    logger.error(
                        f"Error processing request {batch[i].id}: {result}",
                        exc_info=result
                    )

    finally:
        db.close()



async def process_scheduled_reports():
    """Check for and spawn scheduled reports."""
    db = get_lakebase_session()
    try:
        now = datetime.now(timezone.utc)
        due_subs = db.query(ReportSubscription).filter(
            ReportSubscription.is_active == True,
            ReportSubscription.next_run_at <= now
        ).all()
        
        if due_subs:
            logger.info(f"Found {len(due_subs)} due report subscription(s). Spawning requests...")
            
        for sub in due_subs:
            try:
                # 1. Spawn Request
                req_id = f"req-{uuid.uuid4()}"
                
                # Context with all needed info
                context = {
                    "subscription_id": sub.id,
                    "name": sub.name,
                    "subscribers": sub.subscribers,
                    "prompts": sub.prompts,
                    "schedule_cron": sub.schedule_cron
                }
                
                new_request = RequestModel(
                    id=req_id,
                    type=RequestType.REPORT_EXECUTION.value,
                    title=f"Report: {sub.name}",
                    status=RequestStatus.PENDING.value,
                    current_state="pending",
                    state_context=context,
                    created_at=now,
                    updated_at=now
                )
                db.add(new_request)
                
                # 2. Update Subscription
                sub.last_run_at = now
                
                # Calculate the next run in the subscription's own timezone so a
                # cron like '0 7 * * 1' fires at 7am local. Fall back to the
                # historical default if the column is unset or invalid.
                tz_name = getattr(sub, "timezone", None) or "America/Los_Angeles"
                try:
                    sched_tz = ZoneInfo(tz_name)
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "Subscription %s has invalid timezone %r; falling back to UTC",
                        sub.id, tz_name,
                    )
                    sched_tz = ZoneInfo("UTC")

                # Convert current UTC time to the subscription's timezone.
                now_local = now.replace(tzinfo=ZoneInfo("UTC")).astimezone(sched_tz)

                # Get next scheduled time in local tz, then store as naive UTC.
                iter = croniter(sub.schedule_cron, now_local)
                next_local = iter.get_next(datetime)
                sub.next_run_at = next_local.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
                
                db.commit()
                logger.info(f"Spawned report request {req_id} for subscription {sub.id}. Next run: {sub.next_run_at}")
                
            except Exception as e:
                logger.error(f"Failed to process subscription {sub.id}: {e}", exc_info=True)
                db.rollback() # Rollback validation of this single sub if failed
                
    except Exception as e:
        logger.error(f"Error in process_scheduled_reports: {e}", exc_info=True)
    finally:
        db.close()


async def _send_failure_notification(request: RequestModel, error_message: str):
    """Send an email notification if an enforcement sentinel request fails."""
    # Read the instance's columns behind the guard and cache them. This runs on
    # the failure path, where the session's connection is often the very thing
    # that died — an unguarded attribute read on an expired instance would then
    # lazy-reload against the dead connection and raise, losing the notification
    # about the failure (and previously throwing from inside the except clause,
    # which reached for request.id a second time).
    try:
        req_type = request.type
        req_id = request.id
        req_title = request.title
    except Exception as e:  # noqa: BLE001
        logger.error(f"Could not read request details to notify about failure: {e}")
        return

    if req_type != RequestType.ENFORCEMENT_SENTINEL.value:
        return

    try:
        from app.providers.notifications.client import NotificationProvider
        notifier = NotificationProvider()
        to_email = settings.GOVERNANCE_EMAIL_GROUP
        
        subject = f"[Action Required] OmniGuard Run Failed: {req_title}"
        body = (
            f"An OmniGuard run failed and requires your attention.<br><br>"
            f"<b>Request ID:</b> {req_id}<br>"
            f"<b>Title:</b> {req_title}<br>"
            f"<b>Error:</b> {error_message}<br><br>"
            f"Please check the self-service center UI for more details."
        )
        
        # Don't fail the poller if notification fails
        await notifier.send_email(to=to_email, subject=subject, body=body, is_html=True)
        logger.info(f"Sent failure notification for sentinel run {req_id} to {to_email}")
    except Exception as e:
        logger.error(f"Failed to send failure notification for {req_id}: {e}", exc_info=True)

async def process_single_request(semaphore: asyncio.Semaphore, request_id: str):
    """Process a single request with locking and error handling."""
    from app.core.logging_formatter import current_request_id, current_endpoint
    
    # Set request_id context variable for logging all state machine execution steps
    req_id_token = current_request_id.set(request_id)
    endpoint_token = current_endpoint.set("PollerWorker")
    
    async with semaphore:  # Limit concurrent processing
        db = get_lakebase_session()
        heartbeat_task = None
        try:
            # Load request from database
            request = db.query(RequestModel).filter(RequestModel.id == request_id).first()
            if not request:
                logger.warning(f"Request {request_id} not found")
                return
            
            # Check if max retries exceeded
            if request.retry_count >= request.max_retries:
                logger.warning(
                    f"Request {request_id} exceeded max retries ({request.max_retries}), "
                    "marking as failed"
                )
                request.status = RequestStatus.FAILED.value
                # Don't change current_state - keep the last valid state so state machine can still be loaded
                # The status="failed" indicates failure, not the state
                db.commit()
                await _send_failure_notification(request, f"Exceeded max retries ({request.max_retries})")
                return
            
            # Determine if this is a long-running operation that needs heartbeat
            is_long_running = request.status == RequestStatus.PROVISIONING.value
            lock_timeout = (
                settings.POLLER_LOCK_TIMEOUT_LONG_RUNNING_MINUTES
                if is_long_running
                else settings.POLLER_LOCK_TIMEOUT_MINUTES
            )
            
            if not acquire_lock(db, request_id, worker_id=_worker_id, timeout_minutes=lock_timeout):
                # Another worker is processing this request, skip it
                logger.debug(f"Request {request_id} is locked by another worker, skipping")
                return
            
            # Heartbeat every run, not just ones already in PROVISIONING: a
            # request resuming off a gate carries the gate's status, yet the
            # step it resumes into can run past the short lock (e.g. an LLM code
            # review). Without this a second worker takes the expired lock and
            # runs the step again. A dead worker stops heartbeating, so its lock
            # still expires after ``lock_timeout``.
            heartbeat_task = asyncio.create_task(
                _heartbeat_lock_loop(request_id, lock_timeout)
            )
            
            try:
                # Process the request
                await _process_request_state_machine(db, request)

                # Post-success bookkeeping: clear the retry counters. This must
                # NEVER turn a run the graph just COMPLETED into a FAILED one.
                # The terminal status was already persisted by the state-machine
                # step (on a fresh session if the held connection died), so this
                # block only clears retry bookkeeping. Crucially we do NOT read
                # request.status/current_state here: if the held connection died
                # and the state-machine step rolled it back, the instance is
                # expired and a plain attribute *read* would trigger a lazy reload
                # on the dead connection — throwing OUTSIDE the commit guard and
                # dropping a completed run into the retry/force-fail path (a run
                # that succeeded reported as failed). Setting columns doesn't
                # reload; on any failure we recover on a fresh session and
                # deliberately swallow it rather than re-raising.
                try:
                    request.retry_count = 0
                    request.last_error = None
                    db.commit()
                except Exception as commit_err:  # noqa: BLE001
                    logger.warning(
                        f"Post-success bookkeeping failed for {request_id} ({commit_err}); "
                        "clearing retry state on a fresh session"
                    )
                    try:
                        db.rollback()
                    except Exception:
                        pass
                    _clear_retry_state_on_fresh_session(request_id)
                
            except RetryableError as e:
                # Retryable error - increment retry count
                await _handle_retryable_error(db, request, e, _worker_id)
                # Don't raise - let it be retried on next poll cycle
                
            except PermanentError as e:
                # Permanent error - mark as failed
                await _handle_permanent_error(db, request, e, _worker_id)
                
            except Exception as e:
                # Unexpected error - treat as retryable
                logger.error(
                    f"Unexpected error processing request {request_id}: {e}",
                    exc_info=True
                )
                await _handle_retryable_error(
                    db, request, RetryableError(str(e)), _worker_id
                )
                
            finally:
                # Stop heartbeat if running
                if heartbeat_task:
                    heartbeat_task.cancel()
                    try:
                        await heartbeat_task
                    except asyncio.CancelledError:
                        pass
                    logger.debug(f"Stopped heartbeat for request {request_id}")
                
                # Always release lock. Guard against a dead connection here (a
                # long scan can outlive its Lakebase connection) so a failed
                # release doesn't mask the real error or raise inside finally.
                try:
                    release_lock(db, request_id, worker_id=_worker_id)
                except Exception as rel_err:  # noqa: BLE001
                    logger.warning(
                        f"Could not release lock for {request_id}: {rel_err}"
                    )
                
        except Exception as e:
            logger.error(
                f"Critical error processing request {request_id}: {e}",
                exc_info=True
            )
            # Last-resort guard: if even the error handlers blew up, don't let a
            # poisoned request loop forever. Force it to FAILED on a clean
            # session so the poller stops re-selecting it.
            try:
                db.rollback()
                req = (
                    db.query(RequestModel)
                    .filter(RequestModel.id == request_id)
                    .first()
                )
                if req is not None and req.status not in (
                    RequestStatus.COMPLETED.value,
                    RequestStatus.REJECTED.value,
                    RequestStatus.FAILED.value,
                ):
                    req.status = RequestStatus.FAILED.value
                    req.retry_count = max(req.retry_count or 0, req.max_retries or 0)
                    req.last_failure = datetime.now(timezone.utc)
                    req.last_error = {
                        "error": str(e),
                        "traceback": traceback.format_exc(),
                        "permanent": True,
                        "worker_id": _worker_id,
                        "note": "force-failed by poller critical-error guard",
                    }
                    db.commit()
                    logger.error(
                        f"Force-failed request {request_id} after critical error "
                        "to prevent a retry loop"
                    )
            except Exception as guard_err:
                logger.error(
                    f"Critical-error guard could not fail request {request_id}: {guard_err}",
                    exc_info=True,
                )
                try:
                    db.rollback()
                except Exception:
                    pass
                # The guard's own write failed too — almost always because the
                # in-flight connection is dead (e.g. Lakebase dropped an idle SSL
                # connection during a long scan). rollback()+recommit on the same
                # session can't recover that, so persist the failure on a brand
                # new connection instead of letting the request loop / surface a
                # raw DB error to the UI.
                _force_fail_on_fresh_session(request_id, e, _worker_id)
        finally:
            db.close()
            current_request_id.reset(req_id_token)
            current_endpoint.reset(endpoint_token)


async def _heartbeat_lock_loop(request_id: str, timeout_minutes: int):
    """
    Background task to periodically extend lock expiration (heartbeat).
    Runs until cancelled.
    
    Args:
        request_id: Request ID to heartbeat
        timeout_minutes: Lock timeout to extend to
    """
    # Beat well inside the lock window: the configured interval (5 min) equals
    # the short lock timeout, which would let the lock lapse between beats.
    heartbeat_interval = min(
        getattr(settings, 'POLLER_HEARTBEAT_INTERVAL_SECONDS', 300),
        max(10, timeout_minutes * 60 // 3),
    )
    
    try:
        while True:
            await asyncio.sleep(heartbeat_interval)
            
            # Extend the lock
            db = get_lakebase_session()
            try:
                success = heartbeat_lock(
                    db, request_id, _worker_id, timeout_minutes
                )
                if success:
                    logger.debug(f"Heartbeat successful for request {request_id}")
                else:
                    logger.warning(
                        f"Heartbeat failed for request {request_id} - lock may have been released"
                    )
                    # If heartbeat fails, we've lost the lock - stop heartbeating
                    break
            except Exception as e:
                logger.error(
                    f"Error during heartbeat for request {request_id}: {e}",
                    exc_info=True
                )
            finally:
                db.close()
                
    except asyncio.CancelledError:
        logger.debug(f"Heartbeat cancelled for request {request_id}")
        raise


async def _check_gitops_volume_status(db: Session, request: RequestModel):
    """
    Check the GitOps volume for status updates and add facts if needed.
    
    This bridges the volume-based GitOps flow with the app's fact-based state machine.
    When GitHub Actions updates the volume status, this function detects the changes
    and adds the appropriate facts to trigger state transitions.
    
    Only processes requests that came from this app (have status files in the volume).
    Manual PRs in the Terraform repo won't have status files, so they're ignored.
    """
    from app.state_machines.facts import has_fact, add_fact
    
    # Only poll for requests in terraform states
    if request.current_state not in TERRAFORM_POLLING_STATES:
        return
    
    # Only poll if GitOps mode is "volume"
    gitops_mode = getattr(settings, 'GITOPS_MODE', 'volume')
    if gitops_mode != "volume":
        return
    
    try:
        from app.providers.terraform.volume_provider import VolumeGitOpsProvider
        
        # Initialize the volume provider
        provider = VolumeGitOpsProvider(
            volume_path=getattr(settings, 'GITOPS_VOLUME_PATH', '/Volumes/main/default/gitops_requests'),
            config={"environment": getattr(settings, 'DEFAULT_ENVIRONMENT', 'dev')}
        )
        
        # Get status from volume
        status = await provider.get_status(request.id)
        
        if not status:
            logger.debug(f"[{request.id}] No volume status found yet")
            return
        
        logger.debug(f"[{request.id}] Volume status: {status}")
        
        # Check for plan completion (PR created)
        if request.current_state == "terraform_planning":
            pr_state = status.get("pr_state")
            pr_url = status.get("pr_url")
            
            # If PR is created (open or merged), plan is complete
            if pr_state in ("open", "merged") and not has_fact(db, request.id, "terraform_plan_received"):
                logger.info(f"[{request.id}] Volume shows PR created (state={pr_state}), adding terraform_plan_received fact")
                add_fact(db, request.id, "terraform_plan_received", {
                    "status": "success",
                    "pr_url": pr_url,
                    "pr_state": pr_state,
                    "plan_output": status.get("plan_output", ""),
                    "source": "volume_poll"
                })
                
                # If PR is already merged, that's the platform admin approval
                # The merge action IS the approval - no separate approval step needed
                if pr_state == "merged" and not has_fact(db, request.id, "approval_received", approval_type="platform_admin"):
                    logger.info(f"[{request.id}] PR already merged - adding platform admin approval")
                    add_fact(db, request.id, "approval_received", {
                        "approval_type": "platform_admin",
                        "approved": True,
                        "pr_url": pr_url,
                        "source": "volume_poll"
                    })
                
                db.commit()
            
            # Edge case: apply already failed but we missed the plan_received transition
            # This can happen if the app wasn't polling when the PR was created/merged
            elif pr_state == "apply_failed" or status.get("apply_success") is False:
                logger.warning(f"[{request.id}] Volume shows apply_failed but request still in planning - fast-forwarding to failed")
                error_msg = status.get("error", "Terraform apply failed before app could track it")
                
                # Add both facts to transition: planning -> awaiting_approval -> applying -> failed
                if not has_fact(db, request.id, "terraform_plan_received"):
                    add_fact(db, request.id, "terraform_plan_received", {
                        "status": "success",
                        "pr_url": pr_url,
                        "pr_state": "merged",  # It was merged since apply ran
                        "source": "volume_poll_recovery"
                    })
                if not has_fact(db, request.id, "approval_received", approval_type="platform_admin"):
                    add_fact(db, request.id, "approval_received", {
                        "approval_type": "platform_admin",
                        "approved": True,
                        "source": "volume_poll_recovery"
                    })
                if not has_fact(db, request.id, "terraform_apply_received"):
                    add_fact(db, request.id, "terraform_apply_received", {
                        "status": "failure",
                        "error": error_msg,
                        "source": "volume_poll_recovery"
                    })
                db.commit()
        
        # Check for PR merge while awaiting approval
        elif request.current_state == "awaiting_approval":
            pr_state = status.get("pr_state")
            pr_url = status.get("pr_url")
            
            # If PR was merged, that's the platform admin approval
            if pr_state == "merged" and not has_fact(db, request.id, "approval_received", approval_type="platform_admin"):
                logger.info(f"[{request.id}] PR merged while awaiting approval - adding platform admin approval")
                add_fact(db, request.id, "approval_received", {
                    "approval_type": "platform_admin",
                    "approved": True,
                    "pr_url": pr_url,
                    "source": "volume_poll"
                })
                db.commit()
            
            # Edge case: apply already completed or failed while waiting for approval
            elif pr_state in ("applied", "apply_failed") or status.get("apply_success") is not None:
                logger.warning(f"[{request.id}] Apply already ran while awaiting approval - fast-forwarding")
                
                # Add approval fact if missing
                if not has_fact(db, request.id, "approval_received", approval_type="platform_admin"):
                    add_fact(db, request.id, "approval_received", {
                        "approval_type": "platform_admin",
                        "approved": True,
                        "source": "volume_poll_recovery"
                    })
                
                # Add apply result fact
                if not has_fact(db, request.id, "terraform_apply_received"):
                    if status.get("apply_success") is True or pr_state == "applied":
                        add_fact(db, request.id, "terraform_apply_received", {
                            "status": "success",
                            "source": "volume_poll_recovery"
                        })
                    else:
                        add_fact(db, request.id, "terraform_apply_received", {
                            "status": "failure",
                            "error": status.get("error", "Apply failed"),
                            "source": "volume_poll_recovery"
                        })
                db.commit()
        
        # Check for apply completion
        elif request.current_state == "terraform_applying":
            apply_success = status.get("apply_success")
            pr_state = status.get("pr_state")
            
            # If apply succeeded (marked as applied)
            if (apply_success is True or pr_state == "applied") and not has_fact(db, request.id, "terraform_apply_received"):
                logger.info(f"[{request.id}] Volume shows apply complete, adding terraform_apply_received fact")
                add_fact(db, request.id, "terraform_apply_received", {
                    "status": "success",
                    "apply_output": status.get("apply_output", ""),
                    "source": "volume_poll"
                })
                db.commit()
            
            # Check for apply failure (apply_success: false OR pr_state: apply_failed OR error present)
            elif (apply_success is False or pr_state == "apply_failed" or status.get("error")) and not has_fact(db, request.id, "terraform_apply_received"):
                error_msg = status.get("error", "Terraform apply failed. Check the GitHub Actions logs for details.")
                logger.warning(f"[{request.id}] Volume shows apply failed: {error_msg}")
                add_fact(db, request.id, "terraform_apply_received", {
                    "status": "failure",
                    "error": error_msg,
                    "source": "volume_poll"
                })
                db.commit()
                
    except Exception as e:
        # Don't fail the whole processing if volume polling fails
        logger.warning(f"[{request.id}] Failed to check volume status: {e}")


def _training_course_completed(db, request: RequestModel, course_code: str) -> bool:
    """True if the requester has an LMS completion for ``course_code``.

    Looks the requester's completions up via the training provider (the same
    data the Training page + admin CSV upload populate). An Academy code also
    matches other versions and deliveries of the same course, so a gate written
    against ``-v2`` still passes for someone who took ``-v3``. Best-effort: any
    lookup failure returns False so the gate simply stays parked (manual
    completion remains a fallback) rather than erroring the poll tick.
    """
    try:
        from app.providers.training.academy import codes_match
        from app.providers.training.client import TrainingProvider

        email = getattr(request, "requester_email", None)
        if not email:
            return False
        completed = TrainingProvider(db).get_user_training_status(email)
        return codes_match(course_code, completed or [])
    except Exception as e:  # noqa: BLE001 - never fail a poll tick on LMS lookup
        logger.warning("[%s] training course lookup failed: %s", request.id, e)
        return False


async def _pr_gate_from_github(db, request):
    """Resolve a ``pr_merge`` gate by asking GitHub what happened to the PR.

    Merging *is* the approval — it's what makes the governance repo apply the
    change — so this gate can only advance by observing GitHub. Closing the PR
    without merging is the reviewer declining, and rejects the request; anything
    else (still open, or a lookup we couldn't complete) leaves it waiting.
    """
    from app.state_machines.facts import add_fact, get_latest_fact
    from app.workflows.tools import _get_github_provider

    fact = get_latest_fact(db, request.id, "pr_created")
    data = (fact.event_data or {}) if fact else {}
    repo, number = data.get("repo"), data.get("pr_number")
    if not (repo and number):
        logger.warning(
            "[%s] pr_merge gate is waiting but no pr_created fact names a PR to poll; "
            "the request will not advance until one exists", request.id,
        )
        return None

    try:
        pr = await _get_github_provider().get_pull_request(repo=repo, number=number)
    except Exception as e:  # noqa: BLE001 - never fail a poll tick on GitHub being down
        logger.warning("[%s] PR %s#%s state lookup failed: %s", request.id, repo, number, e)
        return None

    if pr.get("merged") or pr.get("merged_at"):
        add_fact(db, request.id, "pr_merged", {
            "repo": repo,
            "pr_number": number,
            "merged_at": pr.get("merged_at"),
            "merged_by": ((pr.get("merged_by") or {}).get("login")),
        }, actor="system")
        db.commit()
        return {"approved": True}

    if pr.get("state") == "closed":
        add_fact(db, request.id, "pr_closed_unmerged", {
            "repo": repo,
            "pr_number": number,
            "closed_at": pr.get("closed_at"),
        }, actor="system")
        db.commit()
        logger.info("[%s] PR %s#%s closed without merging; rejecting", request.id, repo, number)
        return {"approved": False, "reason": "pull request closed without merging"}

    return None


async def _terramate_gate_from_api(db, request, result=None):
    """Resolve a ``terramate`` gate by polling the Terramate API for request status.

    Under ADR-0004, the Terramate API is a request intake and status oracle.
    The self-service app polls GET /v1/requests/{id} until the request status is
    terminal:
      - 'succeeded': all steps applied successfully -> approve gate.
      - 'failed' / 'cancelled': step failed or PR rejected -> reject gate.
      - 'pending' / 'in_progress': still waiting on PR merges and CI apply -> return None (stay waiting).
    """
    from app.state_machines.facts import add_fact, get_latest_fact
    from app.workflows.tools.infra import terramate_check_status

    payload = (result.interrupt_payload or {}) if (result and hasattr(result, "interrupt_payload")) else {}
    terramate_request_id = payload.get("terramate_request_id")

    if not terramate_request_id:
        fact = get_latest_fact(db, request.id, "terramate_request_created")
        if fact and fact.event_data:
            terramate_request_id = fact.event_data.get("terramate_request_id")

    if not terramate_request_id:
        params = getattr(request, "parameters", {}) or {}
        if isinstance(params, dict):
            terramate_request_id = params.get("terramate_request_id")

    if not terramate_request_id:
        ctx = getattr(request, "state_context", {}) or {}
        if isinstance(ctx, dict):
            terramate_request_id = ctx.get("terramate_request_id")

    if not terramate_request_id:
        logger.warning(
            "[%s] terramate gate is waiting but no terramate_request_id found; "
            "the request will not advance until one is recorded",
            request.id,
        )
        return None

    try:
        status_res = await terramate_check_status.execute(terramate_request_id=terramate_request_id)
    except Exception as e:  # noqa: BLE001 - never fail a poll tick on API connectivity issues
        logger.warning(
            "[%s] Terramate request %s status lookup failed: %s",
            request.id,
            terramate_request_id,
            e,
        )
        return None

    if not status_res or not status_res.get("exists", True) or status_res.get("status") == "not_found":
        logger.warning(
            "[%s] Terramate request %s not found yet, will retry next poll tick",
            request.id,
            terramate_request_id,
        )
        return None

    is_terminal = status_res.get("is_terminal", False)
    is_succeeded = status_res.get("is_succeeded", False)
    status = status_res.get("status", "pending")
    active_pr_url = status_res.get("active_pr_url")
    steps = status_res.get("steps") or []

    # If still in flight, record any new active PR URL for visibility
    if not is_terminal:
        if active_pr_url:
            latest_pr_fact = get_latest_fact(db, request.id, "terramate_pr_active")
            if not latest_pr_fact or (latest_pr_fact.event_data or {}).get("pr_url") != active_pr_url:
                add_fact(
                    db,
                    request.id,
                    "terramate_pr_active",
                    {
                        "terramate_request_id": terramate_request_id,
                        "pr_url": active_pr_url,
                        "status": status,
                    },
                    actor="system",
                )
                db.commit()
        return None

    # Terminal: succeeded
    if is_succeeded:
        add_fact(
            db,
            request.id,
            "terramate_provision_succeeded",
            {
                "terramate_request_id": terramate_request_id,
                "status": status,
                "steps": steps,
            },
            actor="system",
        )
        db.commit()
        logger.info(
            "[%s] Terramate request %s succeeded; advancing gate",
            request.id,
            terramate_request_id,
        )
        return {"approved": True}

    # Terminal: failed or cancelled
    failed_step = next(
        (s for s in steps if s.get("status") in ("failed", "rejected")),
        None,
    )
    if failed_step:
        reason = f"Terramate step '{failed_step.get('key', '?')}' {failed_step.get('status')}"
    elif status == "cancelled":
        reason = "Terramate provisioning request was cancelled"
    else:
        reason = f"Terramate provisioning request {status}"

    add_fact(
        db,
        request.id,
        "terramate_provision_failed",
        {
            "terramate_request_id": terramate_request_id,
            "status": status,
            "reason": reason,
            "steps": steps,
        },
        actor="system",
    )
    db.commit()
    logger.info(
        "[%s] Terramate request %s terminal %s (%s); rejecting",
        request.id,
        terramate_request_id,
        status,
        reason,
    )
    return {"approved": False, "reason": reason}


async def _v2_resume_value(db, request, result):
    """Map approval/event facts to a gate resume value, or None if still waiting.

    Bridges the existing fact/approval API (``approval_received``,
    ``training_completed``, ``pr_merged``, ``request_rejected``) to the V2
    graph's uniform gate-resume contract ``{"approved": bool}``.
    """
    from app.state_machines.facts import get_facts, has_fact

    if not result.interrupted:
        return None

    # Rejection short-circuits any gate. Carry the approver's actual note through:
    # this reason reaches the graph state, the rejection fact, and the notice the
    # requester gets, and a hardcoded marker made all three say "rejected".
    if has_fact(db, request.id, "request_rejected"):
        from app.services.rejection_notice import resolve_rejection_details

        note, _reviewer = resolve_rejection_details(db, request.id)
        return {"approved": False, "reason": note or "rejected"}

    gtype = (result.interrupt_payload or {}).get("type")
    # A manual task resumes off the same ``approval_received`` fact the human
    # gates use — the inbox's "Mark done" writes it with approval_type
    # "manual_task" — so it needs no new endpoint or fact type.
    if gtype in ("manager", "platform_admin", "data_owner", "manual_task"):
        approved = any(
            f.event_type == "approval_received"
            and (f.event_data or {}).get("approval_type") == gtype
            for f in get_facts(db, request.id)
        )
        return {"approved": True} if approved else None
    if gtype == "training":
        # Manual "mark complete" (a written fact) always satisfies the gate.
        if has_fact(db, request.id, "training_completed"):
            return {"approved": True}
        # When the gate pins a specific course, auto-satisfy it from the
        # requester's LMS completions — connecting real training data to the
        # gate instead of requiring a manual override.
        course_code = (result.interrupt_payload or {}).get("course_code")
        if course_code and _training_course_completed(db, request, course_code):
            from app.state_machines.facts import add_fact
            add_fact(db, request.id, "training_completed", {
                "course_code": course_code,
                "source": "lms_verification",
            })
            db.commit()
            return {"approved": True}
        return None
    if gtype == "pr_merge":
        # A manually written fact still wins (admin override); otherwise ask
        # GitHub, mirroring how the training gate self-satisfies from the LMS.
        if has_fact(db, request.id, "pr_merged"):
            return {"approved": True}
        return await _pr_gate_from_github(db, request)
    if gtype == "children":
        return {"approved": True} if has_fact(db, request.id, "all_children_completed") else None
    if gtype in ("terramate", "terramate_status"):
        if has_fact(db, request.id, "terramate_provision_succeeded"):
            return {"approved": True}
        return await _terramate_gate_from_api(db, request, result)
    return None


def _release_pooled_connection(db: Session, request_id: str) -> None:
    """End the open transaction so the pooled connection goes back to the pool.

    Call this immediately before a call that runs for a long time without using
    ``db``. SQLAlchemy checks a connection out when a transaction begins (any
    read will do — even one behind a log line) and holds it until that
    transaction ends. A graph advance can take many minutes and does all its own
    database work on separate short-lived sessions, so without this the poller's
    connection sits idle-in-transaction for the entire run. Lakebase closes it,
    and every write afterwards fails with "SSL connection has been closed
    unexpectedly" — the failure the fresh-session fallbacks in this module exist
    to survive. Better not to lose the connection in the first place.

    ``commit`` (rather than ``close``) keeps the session usable: it checks out a
    fresh, pre-pinged connection on next use, and the ORM instances stay
    attached. Callers must disable ``expire_on_commit`` first, or this commit
    expires those instances and the long call's own attribute reads immediately
    re-open the transaction we just closed.
    """
    try:
        db.commit()
    except Exception as e:  # noqa: BLE001 - releasing is best-effort
        logger.warning(
            f"[{request_id}] could not release DB connection before a "
            f"long-running step: {e}"
        )
        try:
            db.rollback()
        except Exception:
            pass


def _resync(db: Session, request: RequestModel, request_id: str) -> None:
    """Re-read the request row after a long call ran on a released connection.

    ``expire_on_commit`` is off for this session, so the instance still holds
    the values it had before the call. The graph writes to the same row through
    its own sessions (status, state_context), so those values are stale and the
    status comparison below would be made against the wrong baseline.
    """
    try:
        db.refresh(request)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[{request_id}] could not refresh request after step: {e}")


async def _process_request_state_machine(db, request: RequestModel):
    """Advance a request through its V2 durable LangGraph workflow.

    The poller stays ignorant of business logic: it advances the graph, and when
    the graph is paused on a HITL gate, resumes it iff the corresponding
    approval/event fact is present. State is owned by the durable checkpointer;
    we only sync ``request.status`` for the UI.
    """
    from app.workflows.executor import executor as v2_executor, to_request_status

    request_id = request.id
    logger.debug(f"[{request_id}] V2 advance - status: {request.status}")

    # The graph does its own DB work on its own sessions, so hold no connection
    # while it runs (see _release_pooled_connection).
    db.expire_on_commit = False
    _release_pooled_connection(db, request_id)

    # Run from the last checkpoint (first pass runs from START to the first gate).
    result = await v2_executor.advance(request)
    _resync(db, request, request_id)

    # Resume as many satisfied gates as we can this tick (a gate may unblock the
    # next one, e.g. manager -> platform_admin in the same poll cycle).
    for _ in range(12):
        resume_value = await _v2_resume_value(db, request, result)
        if resume_value is None:
            break
        # A resumed gate can kick off work just as long as the initial advance.
        _release_pooled_connection(db, request_id)
        result = await v2_executor.resume(request, resume_value)
        _resync(db, request, request_id)

    # When parked on a human approval gate, materialize the approval task so it
    # surfaces on the Approvals page and the /approve endpoint can act on it.
    if result.interrupted:
        _ensure_approval_task(db, request, result.interrupt_payload)

    # Sync request.status for the UI/poller selection.
    new_status = to_request_status(result.status)
    if new_status is not None and request.status != new_status.value:
        logger.info(f"[{request_id}] V2 status: {request.status} -> {new_status.value}")
        request.status = new_status.value
        request.current_state = result.current_node or result.status
        # Capture the intended values into locals BEFORE committing so a dead
        # connection can be recovered without a lazy attribute reload (which
        # would itself hit the dead connection).
        _final_status = new_status.value
        _final_state = request.current_state
        try:
            db.commit()
        except Exception as commit_err:  # noqa: BLE001
            # A long scan can outlive its Lakebase connection; the terminal
            # status write then fails on a dead session. Persist the real
            # (often COMPLETED) status on a fresh session so a finished run is
            # not misreported as failed. Only re-raise if that also fails.
            logger.error(
                f"[{request_id}] status commit failed ({commit_err}); "
                "retrying on a fresh session",
                exc_info=True,
            )
            try:
                db.rollback()
            except Exception:
                pass
            if not _persist_status_on_fresh_session(request_id, _final_status, _final_state):
                raise


# Gate types that route to a human (and therefore need an approval task row).
# Automated gates (training, pr_merge, children) resolve via facts.
# ``manual_task`` is here because it also needs an inbox item — but it is a
# *completion* gate, not an authorization one: the human is doing work, not
# approving. It is deliberately NOT in the evaluator's APPROVAL_GATE_TYPES, so
# dropping a manual task in front of a risky step doesn't silence the "no
# approval gate" finding.
_HUMAN_GATE_TYPES = {"manager", "platform_admin", "data_owner", "manual_task"}


def _split_assignee(approver: Optional[str]):
    """Map a resolved approver identifier to (assigned_to_email, assigned_to_role).

    An ``@``-bearing value is treated as a specific person; anything else is a
    group/role name. Returns (None, None) when no approver was resolved: then
    Application Admins act on a platform_admin gate or manual task, and any other
    gate waits for a Super Admin's break-glass override (off by default).
    """
    if not approver or not isinstance(approver, str):
        return None, None
    if "@" in approver:
        return approver, None
    return None, approver


def _ensure_approval_task(db: Session, request: RequestModel, payload) -> None:
    """Idempotently create the pending ApprovalModel for a human gate.

    The V2 graph parks on a gate and the poller waits for an ``approval_received``
    fact. That fact is produced by the /approve endpoint, which requires a
    pending approval row to act on — so without this nobody could ever approve.
    We create exactly one pending row per (request, approval_type), assigned to
    the gate's resolved approver (a hardcoded group, a UC ``approver_group`` tag
    value, or an owner email — all surfaced in the interrupt payload).
    """
    if not payload or not isinstance(payload, dict):
        return
    gtype = payload.get("type")
    if gtype not in _HUMAN_GATE_TYPES:
        return

    from app.db.approval import ApprovalModel

    existing = (
        db.query(ApprovalModel)
        .filter(
            ApprovalModel.request_id == request.id,
            ApprovalModel.approval_type == gtype,
            ApprovalModel.status == "pending",
        )
        .first()
    )
    if existing:
        return

    approvers = payload.get("approvers") or payload.get("data_owners") or []
    first = approvers[0] if isinstance(approvers, (list, tuple)) and approvers else None
    assigned_email, assigned_role = _split_assignee(first)

    # Manual tasks carry their work instructions (and optional SLA) onto the row so
    # the inbox can show what to do instead of a bare "pending" item.
    instructions = payload.get("instructions") if gtype == "manual_task" else None
    due_at = None
    if gtype == "manual_task" and payload.get("due_in_days"):
        try:
            due_at = datetime.utcnow() + timedelta(days=int(payload["due_in_days"]))
        except (TypeError, ValueError):
            due_at = None

    try:
        db.add(
            ApprovalModel(
                id=f"appr-{uuid.uuid4()}",
                request_id=request.id,
                approval_type=gtype,
                instructions=instructions,
                due_at=due_at,
                # Record both the display name and email. We only have the
                # requester's email here, so use it for both — the Approval API
                # requires a non-null ``requested_by`` and 500s otherwise.
                requested_by=request.requester_email,
                requested_by_email=request.requester_email,
                assigned_to_email=assigned_email,
                assigned_to_role=assigned_role,
                status="pending",
            )
        )
        db.commit()
        logger.info(
            f"[{request.id}] created pending {gtype} approval "
            f"(assignee={assigned_email or assigned_role or 'admin-override-only'})"
        )
    except Exception as e:  # noqa: BLE001 - non-fatal; next tick retries
        logger.warning(f"[{request.id}] could not create approval task: {e}")
        db.rollback()


def _force_fail_on_fresh_session(
    request_id: str, error: Exception, worker_id: str
) -> None:
    """Persist a permanent FAILED status on a brand-new DB session.

    Last-resort recovery for when the in-flight session's connection has died
    (e.g. Lakebase dropped an idle SSL connection during a long scan), which
    makes every write on the original session — including the critical-error
    guard's own — fail. A fresh session (pool_pre_ping re-validates / replaces the
    dead connection on checkout) lets the request be durably failed rather than
    looping forever or surfacing a raw DB error.
    """
    # Do NOT dispose the global engine pool here (reset_database_connection): that
    # yanks connections out from under every OTHER in-flight request. The
    # Enforcement Sentinel now runs DETACHED (concurrently with the poll loop), so
    # a global dispose during its recovery cascades "transaction has been rolled
    # back" failures across unrelated requests. pool_pre_ping already self-heals
    # just the one dead connection on a fresh checkout.
    db2 = get_lakebase_session()
    try:
        req = (
            db2.query(RequestModel)
            .filter(RequestModel.id == request_id)
            .first()
        )
        if req is not None and req.status not in (
            RequestStatus.COMPLETED.value,
            RequestStatus.REJECTED.value,
            RequestStatus.FAILED.value,
        ):
            req.status = RequestStatus.FAILED.value
            req.retry_count = max(req.retry_count or 0, req.max_retries or 0)
            req.last_failure = datetime.now(timezone.utc)
            req.last_error = {
                "error": str(error),
                "traceback": traceback.format_exc(),
                "permanent": True,
                "worker_id": worker_id,
                "note": "force-failed on a fresh session after connection loss",
            }
            db2.commit()
            logger.error(
                f"Force-failed request {request_id} on a fresh session after "
                "the original connection was lost"
            )
    except Exception as fresh_err:  # noqa: BLE001
        logger.error(
            f"Fresh-session force-fail also failed for {request_id}: {fresh_err}",
            exc_info=True,
        )
        try:
            db2.rollback()
        except Exception:
            pass
    finally:
        db2.close()


def _clear_retry_state_on_fresh_session(request_id: str) -> bool:
    """Clear retry_count/last_error on a fresh session WITHOUT touching status.

    Used by the post-success path when the held connection died: the terminal
    status is already persisted, so we only need to clear the retry bookkeeping.
    Re-fetches the row (never reads the possibly-expired original instance) so a
    dead connection can't cause a lazy-reload failure. Returns True iff committed.
    """
    # No global pool dispose (see _force_fail_on_fresh_session): pool_pre_ping
    # re-validates the connection on this fresh checkout without disrupting other
    # concurrent (detached) requests.
    db2 = get_lakebase_session()
    try:
        req = db2.query(RequestModel).filter(RequestModel.id == request_id).first()
        if req is None:
            return False
        req.retry_count = 0
        req.last_error = None
        db2.commit()
        return True
    except Exception as e:  # noqa: BLE001
        logger.error(
            f"Fresh-session retry-state clear failed for {request_id}: {e}"
        )
        try:
            db2.rollback()
        except Exception:
            pass
        return False
    finally:
        db2.close()


def _record_retry_attempt_on_fresh_session(
    request_id: str, error: Exception, worker_id: str, retry_count: int
) -> bool:
    """Persist one retryable attempt's bookkeeping on a brand-new DB session.

    The retry sibling of ``_force_fail_on_fresh_session``. If the incremented
    ``retry_count`` never lands, the poller re-selects this request at the same
    count on the very next tick and retries it forever — which is how a single
    dropped Lakebase connection turns into a flood of identical failures.

    Re-fetches the row instead of reusing the caller's (possibly expired)
    instance, and stores the ORIGINAL error so the UI reports the real cause
    rather than the DB plumbing failure that hid it. Returns True iff committed.
    """
    # No global pool dispose (see _force_fail_on_fresh_session): pool_pre_ping
    # re-validates just this checkout without disturbing concurrent requests.
    db2 = get_lakebase_session()
    try:
        req = db2.query(RequestModel).filter(RequestModel.id == request_id).first()
        if req is None:
            return False
        req.retry_count = retry_count
        req.last_failure = datetime.now(timezone.utc)
        req.last_error = {
            "error": str(error),
            "retry_count": retry_count,
            "worker_id": worker_id,
            "note": "recorded on a fresh session after connection loss",
        }
        db2.commit()
        return True
    except Exception as e:  # noqa: BLE001
        logger.error(
            f"Fresh-session retry record failed for {request_id}: {e}", exc_info=True
        )
        try:
            db2.rollback()
        except Exception:
            pass
        return False
    finally:
        db2.close()


def _persist_status_on_fresh_session(
    request_id: str,
    status: str,
    current_state: Optional[str] = None,
    clear_error: bool = False,
) -> bool:
    """Persist a (usually terminal) status on a brand-new DB session.

    Success-path analog of ``_force_fail_on_fresh_session``. A long
    multi-workspace Enforcement Sentinel scan can outlive its Lakebase
    connection; when the connection is dropped mid-run the *terminal* write
    (e.g. status -> 'completed') fails on the dead session, and a run that
    actually FINISHED would otherwise be reported as failed. We dispose the dead
    re-persist the real status on a fresh connection so the outcome is recorded
    truthfully. Returns True iff the fresh-session write committed.

    This is the load-bearing guard against a COMPLETED run being force-failed: if
    the terminal-status write here fails, the caller re-raises and the run drops
    into the force-fail path (a run that actually finished reported as FAILED). So
    we do NOT dispose the global pool (which, with the sentinel now DETACHED, only
    invites more cross-request connection churn) and we retry a few times — each
    attempt takes a brand-new pre-pinged connection, so a single dead/expired
    connection self-heals rather than losing the result.
    """
    attempts = 3
    for attempt in range(1, attempts + 1):
        db2 = get_lakebase_session()
        try:
            req = (
                db2.query(RequestModel)
                .filter(RequestModel.id == request_id)
                .first()
            )
            if req is None:
                return False
            req.status = status
            if current_state is not None:
                req.current_state = current_state
            if clear_error:
                req.retry_count = 0
                req.last_error = None
            db2.commit()
            logger.warning(
                f"Persisted status={status} for {request_id} on a fresh session after "
                f"a mid-run connection loss (attempt {attempt})"
            )
            return True
        except Exception as fresh_err:  # noqa: BLE001
            logger.error(
                f"Fresh-session status persist failed for {request_id} "
                f"(attempt {attempt}/{attempts}): {fresh_err}",
                exc_info=(attempt == attempts),
            )
            try:
                db2.rollback()
            except Exception:
                pass
            if attempt < attempts:
                time.sleep(0.5)
        finally:
            db2.close()
    return False


def _mark_request_failed(
    db: Session,
    request: RequestModel,
    error: Exception,
    worker_id: str,
    failure_type: str,
    permanent: bool,
) -> None:
    """Durably mark a request FAILED and record a best-effort audit row.

    This is the terminal failure path for both permanent errors and retryable
    errors that have exhausted their budget. It is deliberately robust against
    partial DB failures: the FAILED status (and an exhausted retry budget) is
    persisted even if writing the ``FailureModel`` audit row fails, so a dead
    request can never be re-selected and looped by the poller.
    """
    # Exhaust the retry budget so both the poller's selection query and the
    # up-front max-retries guard skip this request from now on. Capture the
    # target into a local so the recovery path below only ever *writes*
    # attributes (no lazy reload, which can fail after a rollback).
    request_id = request.id
    target_retry = max(request.retry_count or 0, request.max_retries or 0)
    last_error = {
        "error": str(error),
        "traceback": traceback.format_exc(),
        "permanent": permanent,
        "retry_count": target_retry,
        "worker_id": worker_id,
    }
    request.status = RequestStatus.FAILED.value
    request.retry_count = target_retry
    request.last_failure = datetime.now(timezone.utc)
    request.last_error = last_error
    # Leave current_state untouched so the request stays loadable for the UI.

    try:
        db.add(
            FailureModel(
                id=f"fail-{uuid.uuid4()}",
                request_id=request.id,
                task_id=worker_id,
                failure_type=failure_type,
                error_message=str(error),
                error_details=last_error,
                retry_count=target_retry,
                occurred_at=datetime.now(timezone.utc),
                resolved=False,
            )
        )
        db.commit()
    except Exception as audit_err:
        # The audit row is best-effort; the FAILED status is not. Roll back the
        # poisoned transaction and re-commit only the status so we never loop.
        logger.error(
            f"Failed to write failure audit row for {request_id}: {audit_err}",
            exc_info=True,
        )
        try:
            db.rollback()
        except Exception:
            pass
        try:
            request.status = RequestStatus.FAILED.value
            request.retry_count = target_retry
            request.last_failure = datetime.now(timezone.utc)
            request.last_error = last_error
            db.commit()
        except Exception as commit_err:
            # Same-session recovery can't outlive a dead connection, and an
            # unpersisted FAILED status means the poller keeps re-selecting a
            # request that is already dead. Fall back to a fresh connection with
            # the ORIGINAL error rather than leaving it to loop.
            logger.error(
                f"Could not persist FAILED status for {request_id} ({commit_err}); "
                "force-failing on a fresh session",
                exc_info=True,
            )
            try:
                db.rollback()
            except Exception:
                pass
            _force_fail_on_fresh_session(request_id, error, worker_id)


async def _handle_retryable_error(
    db: Session, 
    request: RequestModel, 
    error: RetryableError, 
    worker_id: str
):
    """Increment the retry count; permanently fail once the budget is exhausted.

    A retryable error that keeps failing must not retry forever: once
    ``retry_count`` reaches ``max_retries`` we escalate it to a permanent
    failure via :func:`_mark_request_failed`.
    """
    # Capture everything up front. Once a connection has died the instance may
    # be expired, and then a plain attribute *read* triggers a lazy reload on the
    # dead connection — throwing from inside the very recovery path that exists
    # to handle that failure.
    request_id = request.id
    max_retries = request.max_retries or 0
    next_retry = (request.retry_count or 0) + 1

    last_error = {
        "error": str(error),
        "traceback": traceback.format_exc(),
        "retry_count": next_retry,
        "worker_id": worker_id
    }
    request.retry_count = next_retry
    request.last_failure = datetime.now(timezone.utc)
    request.last_error = last_error

    # Budget exhausted -> escalate to a robust permanent failure.
    if next_retry >= max_retries:
        logger.warning(
            f"Request {request_id} exceeded max retries ({max_retries}) "
            f"after repeated retryable errors; failing permanently: {error}"
        )
        _mark_request_failed(
            db, request, error, worker_id,
            failure_type="retryable_error_exhausted",
            permanent=False,
        )
        await _send_failure_notification(
            request,
            f"Exceeded max retries ({max_retries}) after error: {error}",
        )
        return

    # Still within budget: record the attempt and let the next poll retry.
    try:
        db.add(
            FailureModel(
                id=f"fail-{uuid.uuid4()}",
                request_id=request_id,
                task_id=worker_id,
                failure_type="retryable_error",
                error_message=str(error),
                error_details=last_error,
                retry_count=next_retry,
                occurred_at=datetime.now(timezone.utc),
            )
        )
        db.commit()
    except Exception as audit_err:
        # The audit row is best-effort; the incremented retry_count is not. A
        # rollback()+recommit on the SAME session cannot recover a dead
        # connection (Lakebase drops idle SSL connections during long scans), so
        # this used to leave the increment unpersisted — and the poller would
        # re-select the request at the same count on every tick, forever. Move
        # to a fresh connection, carrying the ORIGINAL error so the run reports
        # its real cause instead of this DB failure.
        logger.error(
            f"Failed to record retryable failure for {request_id} ({audit_err}); "
            "recording the attempt on a fresh session",
            exc_info=True,
        )
        try:
            db.rollback()
        except Exception:
            pass
        _record_retry_attempt_on_fresh_session(request_id, error, worker_id, next_retry)

    logger.warning(
        f"Retryable error for request {request_id} "
        f"(attempt {next_retry}/{max_retries}): {error}"
    )


async def _handle_permanent_error(
    db: Session, 
    request: RequestModel, 
    error: PermanentError, 
    worker_id: str
):
    """Mark a request FAILED immediately - permanent errors are never retried."""
    _mark_request_failed(
        db, request, error, worker_id,
        failure_type="permanent_error",
        permanent=True,
    )
    logger.error(
        f"Permanent error for request {request.id}, marked as failed: {error}"
    )
    await _send_failure_notification(request, str(error))

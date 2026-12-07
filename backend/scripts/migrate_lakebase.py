#!/usr/bin/env python
"""Copy the app's data from one Lakebase project to another.

Why: a Lakebase project created before customer-managed keys (CMK) were
available can't be switched to CMK in place. The fix is a new project (created
after a Managed Services CMK is attached to the workspace) with the data moved
into it. The full runbook is in docs/LAKEBASE_MIGRATION.md. In short:

  1. Stop the app.
  2. Add the new project to databricks.yml, point the app at it, deploy.
  3. Start the app once so it creates its tables in the new database, then stop it.
  4. Run this script (dry run first, then --execute).
  5. Start the app.

Rows only, never schema: the app's own Postgres role must own its tables, and
in Lakebase no other role can hand ownership to it. This script runs as YOU
(your Databricks CLI login), which as the project owner can read and write the
app's tables but not own them.

Usage (from backend/, with the venv active):

  python scripts/migrate_lakebase.py --profile <cli-profile> \\
      --source-project edh-ssc-dev-v5 --target-project edh-ssc-dev-v6 \\
      --app-name edh-ssc-dev                       # dry run: plan + row counts only

  python scripts/migrate_lakebase.py ... --execute --confirm-target edh-ssc-dev-v6

Exit codes: 0 success, 1 the plan has problems or verification failed, 2 bad usage.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg  # noqa: E402
from databricks.sdk import WorkspaceClient  # noqa: E402
from databricks.sdk.service.apps import ComputeState  # noqa: E402
from databricks.sdk.service.postgres import EndpointType  # noqa: E402

from app.db.copy_database import build_plan, execute_plan, verify  # noqa: E402

logger = logging.getLogger("migrate_lakebase")


class UsageError(Exception):
    pass


def _endpoint(w: WorkspaceClient, project: str, branch: str):
    parent = f"projects/{project}/branches/{branch}"
    try:
        endpoints = list(w.postgres.list_endpoints(parent=parent))
    except Exception as e:  # noqa: BLE001
        raise UsageError(f"Can't list endpoints for {parent}: {e}") from e
    rw = [e for e in endpoints if e.status and e.status.endpoint_type == EndpointType.ENDPOINT_TYPE_READ_WRITE]
    if not rw:
        raise UsageError(f"{parent} has no read-write endpoint.")
    ep = rw[0]
    if not (ep.status.hosts and ep.status.hosts.host):
        raise UsageError(f"Endpoint {ep.name} has no host yet.")
    return ep.name, ep.status.hosts.host


def _database(w: WorkspaceClient, project: str, branch: str, override: Optional[str]) -> str:
    if override:
        return override
    parent = f"projects/{project}/branches/{branch}"
    dbs = [d.status.postgres_database for d in w.postgres.list_databases(parent=parent)
           if d.status and d.status.postgres_database]
    if len(dbs) == 1:
        return dbs[0]
    raise UsageError(
        f"{parent} has {len(dbs)} databases ({', '.join(dbs) or 'none'}); name the one to use "
        "with --source-database / --target-database."
    )


def _connect(w: WorkspaceClient, user: str, project: str, branch: str, database: Optional[str], label: str):
    endpoint, host = _endpoint(w, project, branch)
    dbname = _database(w, project, branch, database)
    cred = w.postgres.generate_database_credential(endpoint=endpoint)
    logger.info("%s: %s / database %s (host %s, as %s)", label, project, dbname, host, user)
    conn = psycopg.connect(
        host=host, port=5432, dbname=dbname, user=user, password=cred.token,
        sslmode="require", application_name="migrate_lakebase", connect_timeout=60,
    )
    return conn


def _check_app(w: WorkspaceClient, app_name: str, target_project: str) -> None:
    """The app must be stopped (nothing writing either side) and already attached to the target."""
    try:
        app = w.apps.get(name=app_name)
    except Exception as e:  # noqa: BLE001
        raise UsageError(f"Can't read app '{app_name}': {e}") from e
    state = app.compute_status.state if app.compute_status else None
    if state != ComputeState.STOPPED:
        raise UsageError(
            f"App '{app_name}' compute is {getattr(state, 'value', state)}, not STOPPED. Stop it first "
            f"(databricks apps stop {app_name}) so nothing writes during the copy."
        )
    branches = [r.postgres.branch for r in (app.resources or []) if r.postgres and r.postgres.branch]
    if not any(b.startswith(f"projects/{target_project}/") for b in branches):
        raise UsageError(
            f"App '{app_name}' isn't attached to project '{target_project}' (its postgres resources: "
            f"{', '.join(branches) or 'none'}). Deploy the bundle that points it at the new project first."
        )
    logger.info("App '%s' is stopped and attached to %s", app_name, target_project)


def _report(plan) -> None:
    width = max([len(t.name) for t in plan.tables] + [5])
    logger.info("%-*s %12s %12s", width, "table", "source rows", "target rows")
    for t in plan.tables:
        extra = f"  (target-only columns: {', '.join(t.target_only_columns)})" if t.target_only_columns else ""
        logger.info("%-*s %12d %12d%s", width, t.name, t.source_rows, t.target_rows, extra)
    total = sum(t.source_rows for t in plan.tables)
    logger.info("%d table(s), %d row(s) to copy", len(plan.tables), total)
    for s in plan.skipped_tables:
        logger.info("skipped: %s", s)
    for wmsg in plan.warnings:
        logger.warning("warning: %s", wmsg)
    for p in plan.problems:
        logger.error("PROBLEM: %s", p)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", help="Databricks CLI profile (default: DEFAULT / env auth)")
    ap.add_argument("--source-project", required=True, help="Old Lakebase project id, e.g. edh-ssc-prod-v5")
    ap.add_argument("--target-project", required=True, help="New Lakebase project id, e.g. edh-ssc-prod-v6")
    ap.add_argument("--branch", default="production")
    ap.add_argument("--source-database", help="Postgres database name in the source (default: its only one)")
    ap.add_argument("--target-database", help="Postgres database name in the target (default: its only one)")
    ap.add_argument("--schema", default=os.environ.get("DB_SCHEMA", "selfservice"),
                    help="App schema (the app's DB_SCHEMA setting; default selfservice)")
    ap.add_argument("--app-name", help="Databricks App using the target; checked to be STOPPED and attached")
    ap.add_argument("--no-app-check", action="store_true", help="Skip the app check (not recommended)")
    ap.add_argument("--skip-table", action="append", default=[], help="Table to leave out (repeatable)")
    ap.add_argument("--allow-dropped-columns", action="store_true",
                    help="Proceed when some source columns don't exist in the target (their values are lost)")
    ap.add_argument("--execute", action="store_true", help="Actually copy. Without it: dry run, no writes.")
    ap.add_argument("--confirm-target", help="Required with --execute: the target project id again")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)

    try:
        if args.source_project == args.target_project:
            raise UsageError("Source and target are the same project.")
        if args.execute and args.confirm_target != args.target_project:
            raise UsageError(
                f"--execute empties the target's tables first; confirm with --confirm-target {args.target_project}"
            )
        if not args.app_name and not args.no_app_check:
            raise UsageError("Pass --app-name (to check the app is stopped), or --no-app-check.")

        w = WorkspaceClient(profile=args.profile) if args.profile else WorkspaceClient()
        user = w.current_user.me().user_name
        if args.app_name and not args.no_app_check:
            _check_app(w, args.app_name, args.target_project)

        with _connect(w, user, args.source_project, args.branch, args.source_database, "source") as src, \
             _connect(w, user, args.target_project, args.branch, args.target_database, "target") as dst:
            plan = build_plan(
                src, dst, args.schema,
                skip_tables=args.skip_table, allow_dropped_columns=args.allow_dropped_columns,
            )
            _report(plan)
            if not plan.ok:
                logger.error("Not copying: fix the problems above first.")
                return 1
            if not args.execute:
                logger.info("Dry run only. Re-run with --execute --confirm-target %s to copy.", args.target_project)
                return 0

            execute_plan(src, dst, plan)
            mismatches = verify(src, dst, plan)
            if mismatches:
                for name, s, d in mismatches:
                    logger.error("MISMATCH %s: source %d, target %d", name, s, d)
                return 1
            logger.info("Done: %d table(s) copied and row counts match. Start the app.", len(plan.tables))
            return 0
    except UsageError as e:
        logger.error("%s", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())

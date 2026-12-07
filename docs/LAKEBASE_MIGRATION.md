# Moving an environment to a new Lakebase project (for example, to get CMK)

Lakebase encrypts a project with a customer-managed key (CMK) only if the project
was created after Lakebase CMK support reached the region **and** a key is
configured on the workspace. An older project can't be converted in place. The
Lakebase docs say to create a new project and migrate the data into it
([Customer-managed keys for Lakebase](https://docs.databricks.com/aws/en/oltp/projects/customer-managed-keys)).

This runbook does that for one bundle target (dev, stage or prod). The app is down
from step 2 to step 6. That takes as long as the copy, usually a few minutes.

The copy is done by `backend/scripts/migrate_lakebase.py`. It copies **rows only**.
The app must create the tables in the new database itself (step 4), because:

- The app has to own its tables to run its startup migrations (`ALTER TABLE`,
  `CREATE INDEX`) on later deploys.
- In Lakebase, nobody can transfer ownership to the app's role. Doing so needs a
  login as that role
  ([Transfer Postgres object ownership](https://docs.databricks.com/aws/en/oltp/projects/transfer-object-ownership)).
  So a `pg_dump`/`pg_restore` run as you would leave you owning every table.

## 0. Before you start

- **Check the old project.** Open the Lakebase App, select the project, then
  **Settings → Customer-managed keys**:
  - **Not supported**: the project predates CMK. Follow this runbook.
  - **Not configured**: no key is on the workspace yet. A workspace or account
    admin must attach one first: Account Console → encryption key configuration
    with the **Managed services** use case, then attach it to the workspace.
    Once the key is on, check the old project again. If it shows **Active**, you
    don't need to migrate.
  - **Active**: already CMK-encrypted. Nothing to do.
- **The key must be on the workspace before step 3.** The new project only uses
  the CMK if the key is configured when the project is created.
- **Your access.** Whoever runs the script needs a Postgres role in **both**
  projects that is a member of `databricks_superuser`. The project owner (whoever
  deployed it) has one. For a CI-deployed target, add your role in the Lakebase App
  (**Roles & Databases → Add role**, a Databricks identity with
  `databricks_superuser`), or run the script with the CI principal's CLI profile.
- **Same code version.** Deploy the code that is running now. A schema difference
  between the old database and the new code shows up as a problem in the dry run.

## 1. Stop the app

```bash
databricks apps stop <app-name> -p <profile>        # e.g. edh-ssc-dev
```

Nothing is written to the old database from here on.

## 2. Point the bundle at a new project

**Don't just change `name:` on the existing `edh_ssc_db` resource.** That replaces
the resource. Because of `prevent_destroy: true` the deploy then fails, and
without it the deploy would **delete the old database** before you've copied it.
Add a second resource instead, and move the app onto it:

```yaml
resources:
  database_instances:
    edh_ssc_db:                      # old: unchanged, kept until you've verified
      name: "edh-ssc-${var.environment}-v5"
      ...
    edh_ssc_db_cmk:                  # new
      name: "edh-ssc-${var.environment}-v6"
      enable_pg_native_login: true
      capacity: "CU_1"
      lifecycle:
        prevent_destroy: true
      permissions:                   # same three entries as edh_ssc_db
        - level: CAN_MANAGE
          user_name: "${workspace.current_user.userName}"
        - level: CAN_USE
          service_principal_name: ${resources.apps.edh-ssc.service_principal_client_id}
        - level: CAN_USE
          group_name: "users"

  apps:
    edh-ssc:
      resources:
        - name: postgres
          postgres:
            branch: projects/${resources.database_instances.edh_ssc_db_cmk.name}/branches/production
            database: projects/${resources.database_instances.edh_ssc_db_cmk.name}/branches/production/databases/${var.lakebase_database_id}
            permission: CAN_CONNECT_AND_CREATE
```

**`lakebase_database_id`**: a new project's default database is
`databricks-postgres`, which is the variable's default. Remove a target's override
(stage has `db-zm1o-5e047bf1j3`, which belongs to the old project).

## 3. Deploy

```bash
databricks bundle deploy -t <target> -p <profile>
```

This creates the new project and attaches the app's service principal to it.
Then check the new project in the Lakebase App under **Settings →
Customer-managed keys**. It must show **Active**. If it doesn't, stop here: the
key wasn't on the workspace when the project was created.

## 4. Boot the app once on the new database, then stop it

```bash
databricks bundle run edh-ssc -t <target> -p <profile>
```

Wait for `Application startup complete` in the app logs. The app has now created
every table in the new database, owned by its own role, and seeded its defaults.
The migration replaces those defaults.

```bash
databricks apps stop <app-name> -p <profile>
```

Keep this boot short. The new database has no admin settings yet, so the app runs
on built-in defaults until step 6.

## 5. Copy the data

From `backend/` with the venv active. Do a dry run first: it writes nothing.

```bash
python scripts/migrate_lakebase.py -h          # all options
python scripts/migrate_lakebase.py --profile <profile> \
    --source-project edh-ssc-<env>-v5 --target-project edh-ssc-<env>-v6 \
    --app-name <app-name>
```

Before it touches either database, the script checks two things. The app must be
**stopped**, and it must already be **attached to the target project**. It then
lists every table with its source and target row counts, and any **PROBLEM** that
blocks the copy:

- **A table only in the source**: its rows would be lost. Usually the new
  database was booted on newer code than the old one. If you really mean to drop
  it, pass `--skip-table <name>`.
- **A column only in the source**: same cause. Pass `--allow-dropped-columns` only
  if you mean to lose those values.
- **A required target column with no source value**: newer code again. Deploy the
  matching version and repeat step 4.

When the dry run is clean, copy:

```bash
python scripts/migrate_lakebase.py ... --execute --confirm-target edh-ssc-<env>-v6
```

The copy:

- Empties the target's tables and streams every table across in **one
  transaction**. If anything fails, the new database is left as it was.
- Reads the old database in one consistent read-only snapshot. Nothing in the old
  database is changed.
- Moves each id sequence past the highest copied id.
- Compares row counts table by table. It exits non-zero if any differ.

Tables that exist only in the target (newer than the source) are left as they are.

## 6. Start the app

```bash
databricks bundle run edh-ssc -t <target> -p <profile>
```

Check that your data is there: admin settings, requests, approvals waiting on
someone, and workflow history. Workflows that were paused for an approval resume,
because their checkpoints were copied too.

## 7. Follow-ups

- **Change Data Feed** (if `lakebase_cdf_tables` is on): the feed belongs to a
  project, so the new project needs its own. `scripts/ensure_cdf.sh <target>`
  follows the project the app's `postgres` resource points at, so it now targets
  the new project. Delete the old project's feed first
  (`databricks postgres list-cdf-configs` / `delete-cdf-config`). It's not yet
  confirmed whether two feeds can write to the same destination, and the new feed
  starts with a full snapshot of every row.
- **Rollback**: point the app's `postgres` resource back at `edh_ssc_db` and
  redeploy. The old database was only read, so it's exactly as it was at step 1.
  Anything written to the new database since then isn't carried back.
- **Retire the old project** once you're satisfied. Run
  `databricks bundle deployment unbind edh_ssc_db -t <target>` first, then delete
  the `edh_ssc_db` block. Unbinding keeps the bundle from deleting the project.
  Delete the project itself when you no longer need it as a fallback.

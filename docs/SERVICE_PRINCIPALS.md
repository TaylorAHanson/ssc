# Service Principals & Grants

**Who this is for:** Platform Admins and Databricks account admins who provision the identities this app runs as and grant them access. It lists, explicitly, every privilege each service principal (SP) needs and why.

**The short version:** there are two kinds of SP.

1. **The App SP** — the single identity the application itself runs as (its home workspace). It powers everything the app does day to day.
2. **The Sentinel / Workspace SPs** — the identity the app signs in as in each workspace it works in: the ones the Enforcement Sentinel scans and enforces against, the Preview Features tracker reads, and the one data certification runs as.

All of them are managed in one place, **Admin → Settings → Service Principals**: the secret scope, the list of named SPs (key *names* only), and the **Workspaces** list, which assigns one named SP to each workspace. That list is picked from the account's workspace list the data catalog sync caches (`system.access.workspaces_latest`), plus any workspace added by address (for example one in another account). **Admin → Settings → OmniGuard → Monitored workspaces** then only chooses which of those workspaces the Sentinel scans; it never holds credentials.

A workspace with no SP assigned (**The app's own**) uses the **App SP** — which only works if the App SP is actually valid in that workspace's account, so cross-account workspaces always need their own SP.

---

## 1. The App SP

**Identity:** `DATABRICKS_CLIENT_ID` / `DATABRICKS_CLIENT_SECRET`, against `DATABRICKS_HOST` (the app's home workspace). Configured in `databricks.yml` (secrets) and Admin → Settings.

**What it does:**

- **Runs the backend** in its home workspace (the Databricks App identity).
- **Reads secrets** from Databricks secret scopes — most importantly the service principal scope (`TARGET_WORKSPACE_SP_SECRET_SCOPE`, the **Secret scope** on Admin → Settings → Service Principals), plus any email (SES) / GitHub scopes. This is how it hands the right credentials to each workspace.
- **Hosts the warehouse and metastore access** used by governance discovery — but note that the discovery *identity* is the governance SP (§2), not the App SP. The data-asset cache sync, data-contract discovery, ODCS metadata drafting, and tag-manager discovery all authenticate as the certification workspace's SP against the **home** host and warehouse. The App SP only performs them when `SENTINEL_DATA_CERT_WORKSPACE` is blank and the governance provider falls back to it.
- **Calls the AI Gateway model** (`AI_GATEWAY_ENDPOINT`) for the assistant and ODCS contract drafting.
- **Calls the embedding model** (`CONTEXT_CATALOG_EMBEDDING_MODEL`, set per environment with the `embedding_endpoint` bundle variable) through the AI Gateway to index Context Catalog passages and embed questions for semantic search. If it is refused, search quietly uses words only and the Context Catalog says why.
- **Reads/writes app state** in its Lakebase (Postgres) database.
- **Writes the Access Rules CSV export** to each configured export path (`RBAC_ENVIRONMENTS[].export_path` and `RBAC_METASTORE_EXPORT_PATH`), and lists workspace groups to check that the three access rule approver groups exist. It never runs a `GRANT` for access rules: the external Terraform pipeline applies the exported files.
- **Is the Sentinel's fallback identity** for the home workspace and for any workspace with no SP assigned. Certification (tag writes, DQ-history reads, RBAC grants reads) actually runs as the **data-certification workspace SP** (§2); the App SP only performs it when `SENTINEL_DATA_CERT_WORKSPACE` is blank and it falls back to itself.

### Grants for the App SP

Secret + compute:

```sql
-- Read the scope that stores the target-workspace SP credentials
GRANT READ ON SECRET SCOPE <TARGET_WORKSPACE_SP_SECRET_SCOPE> TO `<app-sp>`;
-- (plus READ on any SES / GitHub secret scopes you use)

-- Run all of the app's SQL
GRANT CAN USE ON WAREHOUSE <DATABRICKS_WAREHOUSE_ID> TO `<app-sp>`;

-- Serve the assistant / draft ODCS with the AI Gateway model in AI_GATEWAY_ENDPOINT (a `system.ai.*`
-- reference). As with the embedding model below, there is no grant line to copy: access to `system.ai`
-- models is governed by your workspace's Unity Catalog model services. If the assistant reports it can't
-- reach its model after deploy, check that the app SP may use that model.

-- Embed Context Catalog passages and questions (semantic search) with a `system.ai.*` model through
-- the AI Gateway. There is no grant line to copy here: access to `system.ai` models is governed by your
-- workspace's Unity Catalog model services, and the app SP could call them in the build workspace without
-- a grant we could identify. Check the Context Catalog status line after deploy; a refusal is shown there.
-- (A bare serving-endpoint name, for a custom endpoint, needs: GRANT CAN QUERY ON SERVING ENDPOINT <name>.)
```

Unity Catalog (per governed catalog in the home metastore) — the App SP needs **no** UC grants in the recommended setup, because governance discovery runs as the certification SP (§2). Grant `BROWSE` only if you have **no** dedicated certification SP (`SENTINEL_DATA_CERT_WORKSPACE` blank), so discovery falls back to the App SP:

```sql
-- ONLY when the App SP is also the governance identity:
-- Surfaces dataset-tagged tables + their tags in information_schema
-- GRANT BROWSE ON CATALOG <catalog> TO `<app-sp>`;
```

The certification-write grants (`USE CATALOG`, `USE SCHEMA`, `APPLY TAG`, `SELECT` on the DQ schema, and `MANAGE` for the RBAC check) belong to the **data-certification SP** (§2). Grant them to the App SP **only** if you have no dedicated certification-workspace SP (`SENTINEL_DATA_CERT_WORKSPACE` blank), so certification falls back to the App SP:

```sql
-- ONLY if the App SP is also the certification identity (no dedicated cert SP):
-- GRANT USE CATALOG, USE SCHEMA, APPLY TAG ON CATALOG <catalog> TO `<app-sp>`;
-- GRANT USE CATALOG, USE SCHEMA, SELECT ON SCHEMA <DATA_QUALITY_ADOC_SCHEMA> TO `<app-sp>`;
-- GRANT MANAGE ON CATALOG <catalog> TO `<app-sp>`;   -- only if the RBAC check is enabled
```

Access Rules export (only when `features.rbac` is on and an export path is set). Each environment's path, and the metastore sheet's, needs write access. **Test** on the Access Rules page's Exports tab writes and deletes a probe file to prove it. The writer is the App SP unless **Admin → Settings → Access Rules → Export service principal** (`RBAC_EXPORT_SERVICE_PRINCIPAL`) names an entry in **Admin → Settings → Service Principals** (`SERVICE_PRINCIPALS`); then grant these to that SP instead (`<export-sp>`), and the App SP needs only `READ` on the secret scope holding its keys. A named export SP never falls back to the App SP:

```sql
-- Export path on a UC volume, e.g. /Volumes/<catalog>/<schema>/<volume>/rbac/dev
GRANT USE CATALOG ON CATALOG <catalog> TO `<app-sp>`;
GRANT USE SCHEMA ON SCHEMA <catalog>.<schema> TO `<app-sp>`;
GRANT READ VOLUME, WRITE VOLUME ON VOLUME <catalog>.<schema>.<volume> TO `<app-sp>`;
-- Export path in the workspace, e.g. /Workspace/Shared/rbac/dev:
--   give the App SP CAN MANAGE on that folder (workspace UI → folder → Share).
```

App telemetry export (only for a target whose `telemetry_export_destinations` block is enabled in `databricks.yml`; runbook in [PLATFORM_SETUP.md §7](./PLATFORM_SETUP.md#7-optional-export-app-logs-and-lakebase-history-to-unity-catalog)). The app writes its OpenTelemetry logs to `otel_logs`, `otel_metrics` and `otel_spans` in this schema:

```sql
GRANT USE CATALOG ON CATALOG <telemetry_catalog> TO `<app-sp>`;
GRANT USE SCHEMA, CREATE TABLE, SELECT, MODIFY ON SCHEMA <telemetry_catalog>.<telemetry_schema> TO `<app-sp>`;
```

Workspace + database:

- **Workspace admin** on the home workspace (it is the app host and may enforce there).
- Ownership / connect on its **Lakebase** Postgres database (created with the app). Ownership of its tables is also what lets the app set `REPLICA IDENTITY FULL` for a Lakebase Change Data Feed (`lakebase_cdf_tables`). The feed needs no Unity Catalog grant on the App SP; the person who starts it needs the destination grants.

> **Not required:** `SELECT` on the governed tables/views themselves. `BROWSE` covers discovery; `APPLY TAG` (on the certification identity) covers certification.

---

## 2. The Sentinel / Workspace SPs

**Identity:** one named SP per workspace (several workspaces may share one). Their credentials all live in the **single** install-wide secret scope (`TARGET_WORKSPACE_SP_SECRET_SCOPE`). Each named SP (`SERVICE_PRINCIPALS`) names its client-ID and client-secret *keys* in that scope, and each workspace on **Admin → Settings → Service Principals → Workspaces** (`WORKSPACE_SERVICE_PRINCIPALS`) picks one by name, with the workspace's environment and type. Neither the API nor the page ever returns a secret value. Which of those workspaces the Sentinel scans is `SENTINEL_MONITORED_WORKSPACES` (**Admin → Settings → OmniGuard → Monitored workspaces**; none ticked = all of them).

> **Upgrading from Target Workspaces.** Before this page, each row under **Admin → Settings → Target Workspaces** (`collection:target_workspaces`) carried its own `client_id_key` / `client_secret_key`. On the first start of the new version, `settings_store.migrate_target_workspaces` turns every distinct key pair into a named SP (reusing a listed one with the same keys; named after the client-ID key, e.g. `sp_dbxgrc_prod`), assigns it to each workspace that used it, and ticks every workspace as monitored, so the Sentinel, the Preview Features tracker and data certification sign in exactly as before. A row with no keys keeps using the App SP. It runs once (it skips as soon as the Workspaces list has been saved), and the old row stays in the settings table, ignored, so rolling back to an earlier release still finds it. No secret, scope or grant changes.

**What they do:** used by the Enforcement Sentinel and the Preview Features tracker. The Sentinel builds a client per monitored workspace and:

- **Scans workspace-scoped resources** in that workspace and remediates them per policy (warn / kill / disable): jobs, clusters/compute, apps, SQL warehouses, notebooks, dashboards, volumes, Genie spaces, service principals, Lakebase.
- **For the designated data-certification workspace only** (`SENTINEL_DATA_CERT_WORKSPACE` — data certification is metastore/Unity-Catalog scoped, so it runs once, not per workspace): discovers each data product's tables, reads their tags + DQ history, and applies/removes `system.certification_status`.

The **Preview Features** tracker also uses each workspace's SP in that workspace, for every workspace on the Workspaces list (monitored or not). The daily sync reads that workspace's preview list and values (`GET /api/2.1/settings-metadata` and `/api/2.1/settings/{name}`), which any workspace user can do. After a request is approved, it turns workspace previews on or off (`PATCH /api/2.1/settings/{name}`), which needs **workspace admin**. A workspace whose SP isn't admin falls back to a manual Implement task. Account-level previews are never changed by the app, because it has no account-admin credential.

This SP is also the app's **governance identity**: every metastore-global governance read runs as it, pinned to the home host + `DATABRICKS_WAREHOUSE_ID` (see `get_governance_uc_provider`). That covers the data-asset cache sync behind Discover, data-contract (`dataset` tag) discovery, ODCS metadata drafting, and the Metadata Manager's reconciler (ADR-0006). The reconciler's sweep reads tags and descriptions from `information_schema` into the app's snapshot table, which is what the Metadata Manager page, API and MCP tools search; none of them query Unity Catalog live. Under `METADATA_RECONCILE_MODE=enforce` it also *writes*, as this SP, every catalog, schema, table, view and column tag (`ALTER … SET TAGS` / `UNSET TAGS`, which need `APPLY TAG`) and description (`COMMENT ON`: for a table, view or column the principal doesn't own, `SELECT` and `MODIFY`, which grant on the schema since `MODIFY` can't be granted on a view directly, and `MODIFY` also allows writing data; for a schema or catalog's own description, `MANAGE` or ownership. Verified against Unity Catalog on 2026-12-08: `MODIFY` alone is refused for lack of `SELECT`). Setting a governed tag also needs `ASSIGN` on that tag. When the SP lacks a grant, the run records the object as failed with the Unity Catalog error, retries it with backoff and alerts governance after repeated failures. Grant it `BROWSE` on every governed catalog or those features quietly return nothing — Unity Catalog metadata is permission-filtered, so a missing grant looks like "no tagged tables" rather than an error.

Pipelines and other systems that change tags through the Metadata API or MCP authenticate as **their own** service principals and need no Unity Catalog grants for it: the app checks their scope (Metadata Manager → System principals) and the reconciler applies the change as the governance SP above. They need only `CAN USE` on the app.

### Grants for each Sentinel SP (in ITS workspace)

Every workspace SP:

```sql
-- List and act on workspace-scoped resources (jobs, clusters, apps, warehouses, …)
--   Grant workspace admin on the workspace (Account console → workspace
--   → Permissions, or SCIM), and ensure the SP is assigned to that workspace.

-- Run any SQL the scan needs
GRANT CAN USE ON WAREHOUSE <warehouse-in-that-workspace> TO `<target-sp>`;
```

Additionally, the SP for the **data-certification workspace** (`SENTINEL_DATA_CERT_WORKSPACE`) needs the Unity Catalog grants, since it does the tag + DQ work:

```sql
GRANT BROWSE, USE CATALOG, APPLY TAG ON CATALOG <catalog> TO `<cert-sp>`;
GRANT USE SCHEMA ON CATALOG <catalog> TO `<cert-sp>`;       -- or per-schema
GRANT USE CATALOG, USE SCHEMA, SELECT ON SCHEMA <DATA_QUALITY_ADOC_SCHEMA> TO `<cert-sp>`;
-- Metadata Manager enforcement (METADATA_RECONCILE_MODE=enforce) only:
-- table, view and column descriptions need SELECT and MODIFY (refused without
-- either; MODIFY also allows writing data, so grant on the enforced schemas only,
-- and on the schema since MODIFY can't be granted on a view). A schema's or catalog's
-- own description also needs MANAGE (or ownership). Each governed tag it sets
-- needs ASSIGN (granted on the tag under Catalog Explorer → Governed tags → Permissions).
-- GRANT SELECT, MODIFY ON SCHEMA <catalog>.<enforced_schema> TO `<cert-sp>`;
-- GRANT MANAGE ON SCHEMA <catalog>.<enforced_schema> TO `<cert-sp>`;  -- only for schema descriptions;
--   not needed with METADATA_CONTAINER_DESCRIPTIONS off (Manage catalog and schema descriptions)
-- Only if the RBAC / access-controls check is enabled. Reading a table/view's
-- grants (SHOW GRANTS) requires MANAGE on the securable, ownership, or metastore
-- admin — workspace admin is NOT sufficient for arbitrary UC objects. Grant MANAGE
-- at catalog (or schema) level so it inherits down:
-- GRANT MANAGE ON CATALOG <catalog> TO `<cert-sp>`;
-- Optional: downstream dashboards for metric views in Discover, read from
-- system.access.table_lineage by the data-asset sync. Without these the sync
-- continues and metric views show no dashboards. A metastore admin grants them.
GRANT USE CATALOG ON CATALOG system TO `<cert-sp>`;
GRANT USE SCHEMA ON SCHEMA system.access TO `<cert-sp>`;
GRANT SELECT ON TABLE system.access.table_lineage TO `<cert-sp>`;
-- Names and links for those dashboards also need the SP to list them in the
-- home workspace: CAN VIEW on the dashboards (or their folder). Without it
-- they're listed by id, with no link.
```

> The App SP must have **READ** on `TARGET_WORKSPACE_SP_SECRET_SCOPE` or it can never load these SPs (it then silently falls back to itself and fails auth against the workspace — see the warnings in the run logs). **Check** next to each SP on Admin → Settings → Service Principals proves the app can read its keys and sign in as it.

---

## 3. Quick-reference grant matrix

| Privilege | Granted on | App SP | Sentinel SP | Why |
|---|---|:--:|:--:|---|
| `BROWSE` | catalog | ‡ | ✓† | Surfaces tables + tags in `information_schema` for discovery |
| `USE CATALOG` | catalog | ‡ | ✓† | Required for tag writes (certification) |
| `USE SCHEMA` | schema/catalog | ‡ | ✓† | Required for tag writes (certification) |
| `APPLY TAG` | catalog/schema/table | ‡ | ✓† | Authorizes `ALTER … SET TAGS` / `UNSET TAGS` (certification, and Metadata Manager enforcement) |
| `SELECT` + `MODIFY` (Metadata Manager) | enforced schema (inherits) | ‡ | ✓†‖ | `COMMENT ON TABLE` / `COLUMN` for table, view and column descriptions the reconciler enforces |
| `MANAGE` or ownership (Metadata Manager) | catalog / schema | ‡ | ✓†‖ | Only for the description of a schema or catalog itself; not needed with `METADATA_CONTAINER_DESCRIPTIONS` off |
| `ASSIGN` | each governed tag | ‡ | ✓†‖ | Set a governed tag (one with a Unity Catalog tag policy) |
| `SELECT` | `DATA_QUALITY_ADOC_SCHEMA` | ‡ | ✓† | Read ADOC data-quality history |
| `MANAGE` (RBAC check only) | catalog / schema (inherits) | ‡* | ✓*† | Read grants (`SHOW GRANTS`) for the access-controls check. Requires `MANAGE`, object ownership, or metastore admin — **workspace admin is not sufficient** for UC objects |
| `USE CATALOG` | `system` catalog | ‡° | ✓†° | Metric-view dashboard lineage (Discover's downstream dashboards), read from `system.access.table_lineage` by the data-asset sync |
| `USE SCHEMA` | `system.access` schema | ‡° | ✓†° | Same |
| `SELECT` | `system.access.table_lineage` | ‡° | ✓†° | Same: which dashboards read each metric view over the last `DATA_ASSET_LINEAGE_LOOKBACK_DAYS` |
| `CAN VIEW` (or workspace admin) | Lakeview dashboards in the home workspace | ‡° | ✓†° | Resolve those dashboard ids to names and links. A dashboard the SP can't list is shown by id, with no link |
| `CAN USE` | SQL warehouse | ✓ | ✓ | Runs each SP's SQL. The cert SP needs `CAN USE` on the **home** warehouse too, since governance discovery runs there |
| Use of a `system.ai.*` model | the assistant's model (`AI_GATEWAY_ENDPOINT`), via the AI Gateway | ✓ | — | Assistant + ODCS drafting (app only) |
| Use of a `system.ai.*` model | embedding model (`CONTEXT_CATALOG_EMBEDDING_MODEL`), via the AI Gateway | ✓ | — | Context Catalog semantic search (app only); without it search uses words only. `CAN QUERY` instead, if the setting names a custom serving endpoint |
| `READ` | target-SP secret scope | ✓ | — | App loads each target SP's credentials |
| Workspace admin | each workspace it signs in to | ✓ (home) | ✓ | Scan/remediate jobs, clusters, apps, warehouses, …; turn approved previews on/off |
| `READ VOLUME`, `WRITE VOLUME` (+ `USE CATALOG`, `USE SCHEMA`) | each Access Rules export volume | ✓§ | — | Write the Access Rules CSVs the Terraform pipeline reads (the export SP instead, when one is set) |
| `CAN MANAGE` | each Access Rules export workspace folder | ✓§ | — | Same, when the export path is a workspace folder |
| `USE SCHEMA`, `CREATE TABLE`, `SELECT`, `MODIFY` (+ `USE CATALOG`) | app telemetry schema | ✓¶ | — | Write the app's OpenTelemetry logs, metrics and spans to Unity Catalog |

`✓*` = conditional (only when the RBAC / access-controls certification check is enabled).
`✓†` = only the Sentinel SP for the data-certification workspace (`SENTINEL_DATA_CERT_WORKSPACE`) needs the Unity Catalog grants; SPs that only scan workspace resources don't.
`✓§` = only for the export paths you configure, only when Access Rules (`features.rbac`) is on, and only when no **Export service principal** is set (otherwise that SP needs them).
`✓¶` = only for targets with app telemetry export enabled (`telemetry_export_destinations` in `databricks.yml`).
`°` = optional. Without the three system-table grants the data-asset sync logs a warning and carries on, and metric views show no downstream dashboards.
`‖` = only on the deployment that enforces metadata (`METADATA_RECONCILE_MODE=enforce`), on the catalogs it reconciles. Deployments in `plan` mode only read.
`‡` = the App SP needs these **only** when it is also the governance/certification identity — i.e. no dedicated certification-workspace SP is configured (`SENTINEL_DATA_CERT_WORKSPACE` blank), so discovery and certification fall back to the App SP. In the recommended setup they live on the cert SP instead.

**Never needed:** `SELECT` (or ownership) on the governed data tables/views. Discovery is covered by `BROWSE`; certification is covered by `APPLY TAG`.

What the metadata these grants let the SPs read means for users who have no grants of their own is covered field by field in [Data Visibility for Users](./DATA_VISIBILITY_FOR_USERS.md).

---

## 4. Notes & gotchas

- **`APPLY TAG`, not "ALTER TABLE".** `ALTER TABLE/VIEW … SET TAGS` is a SQL statement; the *privilege* that authorizes it is `APPLY TAG` (plus `USE CATALOG` + `USE SCHEMA`). You do **not** need `MODIFY` or ownership just to set the certification tag.
- **Views need the tag too.** The certifier issues `ALTER VIEW … SET TAGS` for views (falling back from `ALTER TABLE`), so `APPLY TAG` must cover views as well as tables — a catalog- or schema-level grant covers both.
- **`system.certification_status` is a Databricks-managed tag.** It's a built-in system tag, not a customer-defined governed tag, so `APPLY TAG` (+ `USE CATALOG`/`USE SCHEMA`) is all that's needed to set it — no `ASSIGN` grant required.
- **`information_schema` is metadata-filtered.** A table appears there only if the SP can see it — and `BROWSE` on the catalog is sufficient for that (no `SELECT`/`USE`/ownership on the table required). Row-/column-level security filters *rows*, not table visibility.
- **RBAC / access-controls check is NOT an account-API call.** It reads a table's grants via the Unity Catalog **Grants API** (`SHOW GRANTS`), which is metastore-scoped. Reading all grants on an existing UC object requires one of: `MANAGE` on the securable, the object's owner (or the owner of its parent catalog/schema), or a metastore admin. **Workspace admin is NOT sufficient** for arbitrary UC objects — that provision applies to legacy Hive metastore objects, not Unity Catalog tables/views. `BROWSE`/`APPLY TAG` are not enough either. The practical recommendation is to grant `MANAGE` at the catalog (or schema) level so it inherits down. The `information_schema.table_privileges` view is **not** a reliable substitute: without ownership/metastore-admin it only returns the SP's *own* grants. When the SP can't read grants the check is **skipped** (logged), never failed, so a permission gap can't false-flag every table.
- **ABAC policies are a separate, tighter check (not currently evaluated).** This check only inspects classic RBAC grants. If you later validate ABAC policies, note that `SHOW EFFECTIVE POLICIES` (which surfaces inherited catalog/schema policies too) is also a *managed* operation requiring `MANAGE`/ownership, and ABAC cannot be attached directly to a view — it's enforced on the view's underlying base tables, so a validator must inspect those, not the view.
- **Fallback = failure across accounts.** If a workspace has no SP assigned (**The app's own**), its SP isn't on the list, or the App SP can't read the scope, the app uses the App SP against that host (and logs why). That only works inside the App SP's own account; cross-account workspaces will fail with `invalid_client`. Always assign a dedicated SP to each workspace outside the app's account.
- **`SCAN_CATALOGS` is the environment boundary, not the workspace.** Unity Catalog is metastore-global, so a stage deployment sharing a metastore with prod can *reach* prod catalogs; only the cert SP's grants and this allowlist stop it. Set `SCAN_CATALOGS` per target — it scopes discovery, the Discover asset cache, and is re-checked at the certification write, so an out-of-scope catalog can never be tagged. Leaving it blank means "every catalog this SP can see" and is logged as a warning on every certification run.
- **`DATA_QUALITY_ADOC_SCHEMA` must match the environment you certify.** It has no default on purpose: pointing prod at another environment's ADOC history would certify prod tables on the wrong data. While blank, the DQ fetch is skipped, assets stay `failed_rule_count = -1`, and the `dq_history_fetched` policy rule keeps them uncertified.
- **Where these settings live:** `TARGET_WORKSPACE_SP_SECRET_SCOPE`, the named SPs and the workspace list (with each workspace's SP) are on Admin → Settings → Service Principals; which workspaces the Sentinel scans is Admin → Settings → OmniGuard → Monitored workspaces; `SENTINEL_DATA_CERT_WORKSPACE` (picked from the same workspace list), `DATA_QUALITY_ADOC_SCHEMA` and `DATABRICKS_WAREHOUSE_ID` are in Admin → Settings (or `databricks.yml`).

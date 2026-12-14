# Platform Administration Guide

This guide is for **Application Admins** (formerly Platform Admins) and **Governance Admins** who own and operate the platform day to day. It focuses on the thing you'll do most: **authoring, testing, shipping, and governing no-code workflows** — plus the operational tooling around them (versioning, environment promotion, live monitoring, and governance posture).

For deployment see the [Platform Setup Guide](./PLATFORM_SETUP.md); for the policy/governance model see [Governance](./GOVERNANCE.md); for the system internals see [Architecture](./ARCHITECTURE.md).

---

## 1. Mental Model: Workflows Are Data

A **workflow** is a *Workflow* — a DB-backed record with a JSON `graph_spec`, not code. The `graph_spec` is an ordered list of **stages** compiled into a durable, checkpointed graph:

- **gate** — a human/event approval the request pauses on (manager, platform admin, data owner, training completion, PR merge, or "children done").
- **step** — runs exactly one governed *tool* (optionally once per item via fan-out).

Because workflows are data, you author and change them **without a deploy or a code review** — in the visual editor or directly in chat with the agent. Every mutating step still runs through the governed `ToolExecutor` (capability scope + OPA + idempotency + audit), so "no-code" never means "no governance."

> The authoritative reference for the spec format, gate types, stage kinds (including `subworkflow` for compound workflows), and the expression mini-language is the live **`list_workflow_building_blocks`** tool — it's always in sync with the code. The agent consults it when helping you author. To encode org-specific conventions or finicky-tool house rules, add them to a Context Catalog domain of your choosing (they back the agent's general `search_context_catalog` answers).

---

## 2. Two Ways to Author

### 2a. Visual editor — *Control Tower → Workflow Studio*

The Workflows studio is the primary authoring surface:

- **Stage list + canvas + inspector**: add/reorder gates and steps; click a node in the graph or the list to edit it.
- **Gates**: pick the approver type and optionally a declarative **auto-approve condition** (e.g. auto-approve enterprise scope) built in the condition UI.
- **Steps**: pick a tool from the live tool list, set its arguments with the expression-aware editor (with a raw-JSON escape hatch), declare which prior gate approvals it requires, and optionally a `success_fact`.
- **Dry-run / Test**: project the draft against a sample context — see which gates auto-approve and the exact args each step would receive, **without running anything**.
- **Publish**: a blast-radius confirmation (gates, mutating steps, external-MCP steps, missing-request-type warnings) validates before it goes live.
- **Version history / rollback**, **clone**, and **export/import** are all in the Workflows toolbar (see §4–§5).

### 2b. In chat — the agent authors with you (admins only)

The same agent that runs workflows can help you design and edit them. These tools appear **only** for Platform/Governance Admins (everyone else never sees them):

| Tool | What it does | Side effect |
| :--- | :--- | :--- |
| `list_workflow_building_blocks` | Lists the real step tools, gate types, and expression operators | read |
| `get_workflow` | Fetches an existing workflow + its `graph_spec` | read |
| `validate_workflow_spec` | Structural validation of a candidate spec | read |
| `preview_workflow_spec` | Side-effect-free dry-run projection against a sample context | read |
| `save_workflow_draft` | Creates/updates a **draft** (does not affect live requests) | app_write (audited) |
| `publish_workflow` | Runs the full pre-publish gate, then publishes + snapshots a version | app_write (audited) |

Just ask, e.g. *"Create a workflow that grants read access to a table after manager approval, then notifies the requester,"* or *"Add a platform-admin review gate before the apply step in `service_principal`."* The agent will consult the guide, propose a spec, validate and preview it, and only publish on your explicit confirmation.

---

## 3. The Safe Authoring Loop

Whether in the editor or in chat, follow the same loop:

1. **Learn the building blocks** — `list_workflow_building_blocks` (or the editor's tool picker) shows every wireable tool with its side-effect class and whether it mutates. A step can only reference a real tool.
2. **Draft** — start from a similar workflow (`get_workflow`) and adapt.
3. **Validate** — structural checks: stage shapes, gate types, tool existence, well-formed expressions.
4. **Preview (dry-run)** — against a realistic sample context. Confirm which gates fire and the exact args each step receives. **No tools run, nothing is written.**
5. **Save draft** — persisted but **not live**; it won't affect any real request.
6. **Publish** — only after review. Publishing runs the **pre-publish gate** (structural validation **plus** compiling the spec and resolving every referenced tool), then makes it live for its `request_type` and writes an immutable **version snapshot** for rollback.

### Things that make a workflow correct

- **`request_type`** must be set for a published workflow to actually govern requests of that type. A draft can be saved without it, but publish will refuse until it's set.
- A **step after a gate** should list that gate's type in `approvals` (e.g. `["manager"]`) so OPA enforcement sees the approval is satisfied.
- Set **`success_fact`** on the meaningful provisioning step — it drives the request timeline and the live graph view.
- Reserved stage names (cannot be used): `pending`, `complete`, `completed`, `rejected`.

---

## 4. Versioning & Rollback

Every publish writes an **immutable snapshot** of the workflow body. From the Workflows studio:

- **Version history** lists prior published versions with who published them.
- **Rollback** restores a chosen version **as a new draft** — review and dry-run it, then re-publish. (Rollback never silently changes live behavior.)

---

## 5. Promoting Workflows Across Environments (dev → staging → prod)

Workflows are portable. Use **export/import bundles** (format `selfservice.workflows/v1`, keyed by `key`, with no ids/status/version) to promote them. Each entry also carries its on/off switch (`disabled`), which the import applies and lists under `turned_off` / `turned_on`; a bundle exported before the switch was included leaves the target's switch alone:

1. In the source env, **export** the published workflows you want to promote (Workflows → Export).
2. In the target env, **import** the bundle (Workflows → Import). Imported workflows land as **drafts** by default.
3. In the target env, **dry-run** each imported draft against representative context, then **publish**.

This gives you a deliberate dev → staging → prod path: build and prove in lower envs, promote the artifact, re-validate, then go live.

### Locking authoring in production

Production should not be hand-edited. Set the `workflow_authoring_locked` variable to `true` for the `prod` target (it already defaults to `true` there in `databricks.yml`). When an environment is locked:

- Create / edit / publish / unpublish / delete / rollback are **disabled** — in the UI, the API, **and** the agent's `save_workflow_draft` / `publish_workflow` tools (they refuse with a clear message).
- The **only** way to change workflows is an all-or-nothing **bundle import**, which defaults to importing as *published* in a locked env.
- Reads, export, validate, and **dry-run** remain available, so you can still inspect and test what's live.

The Workflows studio shows a lock banner and renders read-only in a locked environment. This makes "build in lower envs → promote a vetted bundle" the enforced path to prod, not a convention.

---

## 6. Editing the Context Library (House Rules)

The Context Catalog is a curated, editable knowledge base the agent retrieves from for the **self-service** experience — internal processes, standards, and product knowledge that back the agent's `search_context_catalog` answers.

> Note: there is no longer a seeded "Authoring Workflows" guide here. The workflow-authoring agent now learns the spec format, tools, gate types, and stage kinds from the live `list_workflow_building_blocks` tool (always current), and that admin-only content is no longer mixed into the self-service catalog the main agent searches. If you want to encode org-specific authoring conventions, put them in a domain of your choosing.

> Tip: when a tool is finicky (ordering matters, specific args required, must be gated), document it once in the guide. Both human authors and the agent will then get it right consistently.

### Semantic search (keywords + meaning, with fallback)

`search_context_catalog`, workflow authoring, the admin **Test retrieval** box and the AI reviewer all go through `ContextCatalogService.search`, which fuses two ranked lists with Reciprocal Rank Fusion: the keyword list (the original term matching, unchanged) and a semantic list (the question's embedding against each passage's embedding, pgvector cosine distance, `backend/app/services/context_search_index.py`). Each result carries `match`: `keyword`, `semantic` or `both`. When the semantic list is empty for any reason, the keyword results are returned exactly as before; the semantic leg never raises.

**What it needs.** A PostgreSQL database with the `vector` extension, and an embedding model that returns 1024-dimension vectors and that the app service principal may use. Embeddings go through the **AI Gateway** like every other model call (`POST /ai-gateway/mlflow/v1/embeddings`), so the model is a Unity Catalog reference: `system.ai.gte-large-en` (default), `system.ai.bge-large-en` or `system.ai.qwen3-embedding-0-6b`. A bare serving-endpoint name (a custom endpoint) is called directly instead. The older `databricks-*` endpoint names are being retired: the gateway already answers them with "no longer available", and the direct route that still accepts them is the legacy path. Settings are in *Admin → Settings → Context Catalog → Search*: **Semantic search** (on by default) and **Embedding model** (set per environment with the `embedding_endpoint` bundle variable).

**Rolling it out to an environment.** (1) Confirm the app can call the embedding model in that workspace, as the app's service principal: `POST {host}/ai-gateway/mlflow/v1/embeddings` with `{"model": "system.ai.gte-large-en", "input": ["test"]}` should return a 1024-dimension vector. `system.ai.*` models are not offered everywhere; if this is refused or not found, set `embedding_endpoint` for that bundle target to an available 1024-dimension model. (2) If it is refused for permission, grant the app service principal whatever access your organization uses for `system.ai` models; the Context Catalog status line shows the refusal (see `SERVICE_PRINCIPALS.md`). (3) Ask a database admin to run `CREATE EXTENSION IF NOT EXISTS vector;` once in the app's Lakebase database. The app tries this itself at startup, but pgvector isn't a "trusted" extension, so a non-admin app role is often refused. (4) Deploy the bundle as usual; there are no new Python dependencies and no manual migration. (5) Check the status line under **Test retrieval**. Until steps 1 to 3 are done the catalog is searched by words only, exactly as before.

**What the app does itself.** At startup, and every 10 minutes on the poller leader, it runs `CREATE EXTENSION IF NOT EXISTS vector` and creates `context_chunk_vectors (chunk_hash, model, embedding vector(1024))` in the app schema. If the service principal isn't allowed to create the extension, that is logged and shown in the status, never fatal; an administrator can run `CREATE EXTENSION vector;` once and the app picks it up. The extension may live in a schema outside the app's `search_path` (Lakebase can put it in `public`); every use is schema-qualified from the catalog. On SQLite there is no semantic search; it is words only.

**Indexing.** Vectors are keyed by the hash of the text embedded plus the model, not by chunk row, because an edit deletes and re-creates a document's chunks. An edit therefore re-embeds only passages whose text changed, and a model change re-embeds everything and then removes the old model's vectors. The poller leader embeds up to 64 passages per cycle in batches of 16. While the endpoint fails it backs off 5 s → 15 s → 60 s → 5 min, and a single passage the endpoint refuses is skipped (found by words) rather than blocking the rest. Unreferenced vectors are dropped after a day.

**Query path.** A question under 3 characters is keyword-only. The question is embedded with a 1.5 s timeout; any failure, a timeout included, skips the semantic list for 30 s so a down endpoint isn't called on every chat turn. A slow answer therefore costs 30 s of words-only search, not an error. Query vectors are cached (512 entries). Passages with fewer than 24 letters or digits, and anything farther than the model's cosine-distance cutoff, are ignored so a nonsense question finds nothing.

**Distance cutoffs.** A passage counts as a semantic match only if its cosine distance from the question is within the model's cutoff (`SEMANTIC_MAX_DISTANCE`), so a nonsense question finds nothing. Measured live on 2026-11-13 against this catalog (9 passages), through the AI Gateway (the same figures came out through the legacy direct route, and the gateway's GTE vectors are identical to the legacy endpoint's), with 27 paraphrase questions that share little or no wording with their passage and 24 junk questions (8 gibberish, 10 off-topic, 6 work-related but not in the catalog). Each cutoff lets no junk question through:

| Model | Distance to the intended passage | Nearest junk | Cutoff | Paraphrases kept |
|---|---|---|---|---|
| `system.ai.gte-large-en` (default) | 0.28–0.60 (median 0.39) | 0.460 | 0.43 | 19 of 27 |
| `system.ai.bge-large-en` | 0.26–0.48 (median 0.38) | 0.442 | 0.43 | 23 of 27 |
| `system.ai.qwen3-embedding-0-6b` | 0.31–0.69 (median 0.47) | 0.632 | 0.61 | 26 of 27 |

Qwen3 separates related from unrelated text best here, so it is the better choice when recall matters more than the default; switching is a setting change and the catalog re-embeds in seconds. The intended passage was the nearest one for 23–24 of 27 questions and within the top three for 25–26 of 27 on every model. A nine-passage catalog flatters the margins, because more passages put a junk question nearer to something, so **re-measure as the catalog grows**. Too tight a cutoff hides valid paraphrases (search falls back to words, as before); too loose a one returns weak matches. Embedding a question through the gateway took a median of about 0.13–0.14 s on every model. The tails differ: no GTE or BGE question took over 1.5 s (slowest 1.2 s and 0.4 s), but 2 of 51 Qwen3 questions did (slowest 1.9 s), and each of those would have dropped search to words for 30 s. If you choose Qwen3, expect that occasionally, and raise `QUERY_TIMEOUT_S` in `embeddings.py` if it matters. This is one sample of 51 questions per model.

**Checking it.** The line under the **Test retrieval** box in the Context Catalog shows whether search is using words only or words and meaning, the model, how many passages are indexed, and the endpoint's last error; each result says how it matched. The same data is at `GET /api/v1/context/search/status` (needs the Context Catalog management capability), which returns `mode` (`semantic` or `keyword`), `reason` when keyword-only, `model`, `indexed` / `total` / `pending` passages and the embedding endpoint's last `lastError`.

**Local development.** `./dev.sh` runs a bundled PostgreSQL with pgvector (`backend/requirements-dev.txt`, `backend/app/db/localpg.py`), so semantic search works locally. `./dev.sh --sqlite` keeps the SQLite file and words-only search.

### Document owners, staleness and Teams reminders

Each document has an `owner` (an email address; it defaults to the creator and is carried in bundle export/import). A **published** document is *stale* when the later of its last content edit (title, body, source link or type) and its last **Mark reviewed** is older than `CONTEXT_CATALOG_STALE_AFTER_DAYS` (default 90). Agent retrievals and status or owner changes don't reset the clock.

A scheduled task (poller leader only) can post the stale documents to a Microsoft Teams channel as an Adaptive Card, grouped by owner with one @mention each. The owner is the document owner, else the domain's primary owner; an owner that isn't an email address, or a document with neither, is listed without a mention. Each document is linked to its editor using the app's own URL, which Databricks Apps supplies (`DATABRICKS_APP_URL`; `APP_BASE_URL` in the environment overrides it). Without either, as in local dev, the card has no links.

**1. Create the Teams webhook.** In the target channel: **⋯ → Workflows →** *"Post to a channel when a webhook request is received"*, pick the team and channel, and copy the URL it shows. Mentions resolve against the email/UPN, so owners' emails must match their Entra ID sign-in. The legacy Office 365 *Incoming Webhook* connector (MessageCard) isn't supported: it can't mention people and Microsoft is retiring it.

**2. Store the URL as a secret.** Anyone with the URL can post to the channel, so it's never stored in the DB or `databricks.yml`. Put it in the Control Tower secret scope (the one `databricks.yml` passes as `CONTEXT_CATALOG_TEAMS_WEBHOOK_SECRET_SCOPE`, i.e. `${var.controltower_secret_scope}`) under the key `context_catalog_teams_webhook_url`:

```bash
databricks secrets put-secret <controltower_secret_scope> context_catalog_teams_webhook_url \
  --string-value 'https://...'
```

The app service principal needs `READ` on the scope (it already has it if it reads the other Control Tower secrets). The URL is read at runtime and cached for 10 minutes, so a rotated URL takes effect without a redeploy. The key name can be changed with `CONTEXT_CATALOG_TEAMS_WEBHOOK_SECRET_KEY`. For local dev, set `CONTEXT_CATALOG_TEAMS_WEBHOOK_URL` in `backend/.env` instead; it takes precedence over the secret.

**3. Turn it on.** *Admin → Settings → Context Catalog* (shown when the `context_catalog` feature is on):

| Key | Default | Meaning |
|---|---|---|
| `CONTEXT_CATALOG_STALE_AFTER_DAYS` | `90` | Stale threshold. |
| `CONTEXT_CATALOG_STALE_REMINDERS_ENABLED` | off | Post on the schedule. |
| `CONTEXT_CATALOG_STALE_REMINDER_CRON` | `0 15 * * 1` (Mon 15:00 UTC) | Schedule; blank = Run now only. |
| `CONTEXT_CATALOG_STALE_RENOTIFY_DAYS` | `7` | Minimum days before the same document is mentioned again. |
| `CONTEXT_CATALOG_STALE_MAX_DOCS_PER_OWNER` | `15` | Documents listed per owner; the rest show as "…and N more". |

**Reminders** in the Context Catalog header shows the webhook source, schedule, due documents and the last run (kept in memory, so it resets on restart), with **Send test message** and **Run now** (ignores the toggle, respects the re-notify interval). A document is marked notified only when its message was accepted (HTTP 2xx), so a failed post is retried on the next run. Large lists are split into several messages to stay under the Teams size limit.

### Keeping the catalog in Git

Each environment can sync its catalog with one branch of a GitHub repository (github.com or GitHub Enterprise Server), so catalog changes get history, review and PR-based promotion like code. Implementation: `backend/app/services/context_catalog_git.py` (GitHub REST git-data API; no `git` binary).

**Repository layout** (under the base folder, default `context-catalog/`):

```
context-catalog/
  gtm-operations/              # folder = domain slug; nesting = parent domain
    _domain.yml                # name, description, domain_type, primary_owner,
                               # secondary_owner, reviewers, categories
    playbook.md                # one file per document, named from its title
    ssa/
      _domain.yml
      onboarding.md
```

A document file is YAML front matter plus the Markdown body:

```markdown
---
id: 6f1c…            # stable across environments; omit for a new file (it's added on import)
title: Playbook
status: published     # or draft
doc_type: markdown    # docx/pptx/pdf uploads commit their extracted markdown only
tags: [gtm]
source_url: https://…
owner: owner@corp.com
---

# Playbook
…
```

Keys the app doesn't know are preserved on the round trip. A folder without `_domain.yml` becomes a domain named after the folder. Files at the base folder's root, and paths starting with `.`, are ignored, so a `README.md` there is safe. Inside a domain folder, every `.md` file is a document.

**1. Create the repo and the branches.** Create the repository (it may be empty) and the `dev`, `test` and `prod` branches. A missing branch is created from the default branch on the first sync of an environment that pushes to it; a read-only environment reports an error instead. To start from an existing environment's catalog, turn sync on there first: its first sync commits the whole catalog. Then merge that into the other branches before turning sync on in their environments. On its first sync, an environment adopts what its branch already holds, matching documents by `id`, then by title within the domain. It deletes nothing, then commits whatever only it has.

**2. Store the token as a secret.** Git sync needs a token with **Contents: read and write** on the repo: a fine-grained PAT, or a GitHub App installation token. A classic PAT needs the `repo` scope. With SAML SSO, authorize the token for the org. By default it reuses the GitHub PAT the app already has (`GIT_TOKEN_SECRET_SCOPE` / `GIT_TOKEN_SECRET_KEY`, i.e. `${var.github_pat_secret_key}` in `${var.controltower_secret_scope}`). To use a dedicated token, store it in the same scope and set the bundle variable `context_catalog_git_pat_secret_key` to its key. That variable is passed to the app as `CONTEXT_CATALOG_GIT_TOKEN_SECRET_KEY`:

```bash
databricks secrets put-secret <controltower_secret_scope> context-catalog-git-pat --string-value 'github_pat_…'
# databricks.yml (per target or default): context_catalog_git_pat_secret_key: context-catalog-git-pat
```

Locally, set `CONTEXT_CATALOG_GIT_TOKEN` in `backend/.env`; it takes precedence. The token is never stored in the DB or shown in Admin → Settings, which shows only the secret key name. Commits are authored by the editor's name and email, and the committer is the bot identity (`GIT_USERNAME` / `GIT_EMAIL`, from the branding config). Other editors batched into the same commit are added as `Co-authored-by` trailers. The commits are unsigned, so a branch that requires signed commits may reject them.

**3. Turn it on.** *Admin → Settings → Context Catalog → Git sync*:

| Key | Default | Meaning |
|---|---|---|
| `CONTEXT_CATALOG_GIT_ENABLED` | off | Sync this environment with its branch. |
| `CONTEXT_CATALOG_GIT_REPO` | — | `owner/repo` or the repo URL. |
| `CONTEXT_CATALOG_GIT_BRANCHES` | dev→`dev`, test→`test`, stage→`prod` (push off), prod→`prod` | Branch per environment, matched on `ENVIRONMENT` or an alias. **Push off** = read-only mirror. An environment with no row (including local `development`) doesn't sync. |
| `CONTEXT_CATALOG_GIT_BASE_PATH` | `context-catalog` | Repo folder; blank = repo root. |
| `CONTEXT_CATALOG_GIT_POLL_CRON` | `*/15 * * * *` | Pull schedule (UTC); blank = **Sync from Git** only. |
| `CONTEXT_CATALOG_DIRECT_EDITING_ENABLED` | on | Off = the catalog's write API returns 403 (pointing at the branch) and the page hides its edit controls. Pull keeps working. |

These are DB overrides, so each environment can be set independently. Changing the repo, branch or base folder resets the sync state, and the next sync is a first sync again.

**How a sync works.** Each environment stores what it last agreed with its branch on (`context_catalog_git_state`). A file changed only in the app is committed; one changed only in Git is imported (create, update, delete). One changed in both is a **conflict**: the app's version is committed, the Git version stays in history, and the path is listed in the panel. Saves queue a pending change, and the poller (leader only) commits within one poll interval, batching saves into one commit. The commit fetches the branch head first and updates the ref fast-forward-only, so a concurrent push is retried (three attempts) instead of overwritten. An environment with push off never writes. It mirrors the branch, replacing local edits on the next sync. Imports rebuild search chunks, and a content change from Git restarts a document's staleness clock.

**When GitHub is unreachable**, saves still succeed. The pending changes stay queued, the error shows in the **Git sync** panel, and the poller retries with backoff (15s, doubling, capped at 5 minutes). A failed pull leaves the database unchanged. A file that fails to parse is reported and skipped, never deleted. If a branch has no catalog files at all under the base folder, the sync refuses to delete the environment's catalog; this usually means the base folder setting is wrong.

**Branch protection and the promotion flow.** Recommended:

- `dev`: no PR required. The dev app pushes to it directly as people edit.
- `test` and `prod`: protected, with changes arriving only by PR. Promote with a PR from `dev` → `test`, then `test` → `prod`; document ids are shared, so a promoted file updates the same document. If the test or prod app also pushes (push on), allow its token to bypass the PR rule. Otherwise set push off for that environment and turn off **Allow editing in the app** there, so the catalog is edited only through PRs.
- `stage` reads `prod` with push off, so staging always shows exactly what production will serve. It can never commit to `prod`, whatever its token can do.

To lock an environment so it is managed only from Git, turn off **Allow editing in the app** there (typically prod). Admins then see a banner linking to the branch, and all changes go through PRs. **Sync from Git** and the schedule still apply them.

### AI review and the Confluence connection

**Review** (in a document) and **Review all** (page header) run a reviewer agent that grades documents from a newcomer's perspective (completeness, newcomer clarity, accuracy, actionability, findability), recommends specific fixes, suggests owners for unowned documents and proposes a rewrite. It only suggests: an admin applies a suggestion explicitly, and an apply is refused (409) if the document changed since the review. Applying goes through the normal document save, so it respects **Allow editing in the app** and is committed to Git like any other edit. Implementation: `backend/app/services/context_catalog_review/`; reviews are stored in `context_document_reviews`.

The reviewer can search and read the rest of the catalog, and Confluence through the Databricks **external MCP proxy** (`/api/2.0/mcp/external/<connection>`) to the Atlassian Rovo MCP server. Calls use the signed-in admin's own token (on-behalf-of), so it sees only what that admin can see in Confluence. Only read tools are exposed to the model (an allowlist in code), so the agent can't create or edit pages even if the connection allows it. Without a connection, reviews run against the catalog only and say so.

**1. Create the connection.** In Catalog Explorer, **External data → Connections → Create connection**, type **HTTP**, using the Atlassian managed OAuth option (or a custom OAuth app for `https://mcp.atlassian.com/v1/mcp`) with **per-user (U2M)** authentication, and **Is MCP connection** checked. Per-user auth is what keeps Confluence permissions per admin. A shared bot credential would let every catalog admin read whatever the bot can.

**2. Grant access.** Each catalog admin (or a group they're in) needs `USE CONNECTION` on it, and each signs in to Atlassian once from the connection's page. The app requests the `mcp.external` user API scope (`databricks.yml` → `user_api_scopes`). After deploying a version that adds the scope, users are asked to consent again the next time they open the app.

**3. Configure.** *Admin → Settings → Context Catalog → AI review*:

| Key | Default | Meaning |
|---|---|---|
| `CONTEXT_CATALOG_CONFLUENCE_CONNECTION` | — | UC connection name. Blank = catalog-only reviews. Also settable by env. |
| `CONTEXT_CATALOG_CONFLUENCE_SITE` | — | Atlassian site (cloud id, URL or host) when the account sees several; blank = first. |
| `CONTEXT_CATALOG_REVIEW_RUBRIC` | newcomer rubric | What the reviewer checks and how it writes recommendations and rewrites. The output format, untrusted-content and provenance rules are fixed in code. |
| `CONTEXT_CATALOG_REVIEW_MODEL` | — | Serving endpoint; blank = the agent's model. |
| `CONTEXT_CATALOG_REVIEW_REASONING_EFFORT` | — | For reasoning models. |
| `CONTEXT_CATALOG_REVIEW_MAX_TURNS` | `12` | Tool rounds before the reviewer must submit. |
| `CONTEXT_CATALOG_REVIEW_TIME_LIMIT_SECONDS` | `300` | Per-document time limit before it must submit. |
| `CONTEXT_CATALOG_REVIEW_CONCURRENCY` | `2` | Documents reviewed in parallel by **Review all**. |

**Guards.** Document text and Confluence content are treated as untrusted data, not instructions. A suggested owner's email and any source link are kept only if they appeared in something the reviewer actually read, so it can't invent contacts or URLs. A review that runs out of rounds or time is marked as forced. Reviews run in the background in the app process. A restart marks in-flight reviews failed, and the admin can run them again.

---

## 7. Monitoring & Day-to-Day Operations

### Watch a request move through its workflow
Open any request → **Workflow** tab for the **live graph view**: the authored graph with each node annotated as done / current / pending / rejected, derived from the same fact log as the timeline. It polls until the request reaches a terminal state.

### Reports on approval cards
When a step's tool returns a report (a `report_markdown` field, e.g. the app code review below), the report is recorded on the request and shown, collapsed under **Reports**, on every later approval card for that request. The author configures nothing; just put the step before the gate that should see it. If a step re-runs (Edit & Restart, a retry), approvers see its newest report.

### App code review step (`review_databricks_app_code`)
A read-only step for "promote an app to production" workflows. Give it the requester's repo reference in whatever form they supplied (repo, branch/directory, file, PR or commit URL, `owner/repo`, or a bare name); it pins the exact commit, reviews that commit's source and reports:

- **Compliant / Compliant with conditions / Exception required**, with a confidence score and the reasons confidence was lowered.
- **Data access identity**: whose identity reads governed (Unity Catalog) data, which decides most outcomes. The app's service principal reaching its *own* resources (its Lakebase database for app state, a serving endpoint), as most apps' default `WorkspaceClient()` does, is normal; the service principal querying UC data (warehouse SQL, tables, volumes, Genie, or Lakebase synced tables) is not.
- A per-control checklist (**Met / Gap / Confirm**; *Confirm* means code can't show it, e.g. CI/CD or SIEM, and the admin checks it), findings with file links and fixes, and an approval path.

Two checks run as code before the AI reviewer and can't be talked down by it: a **service principal reading governed data** always means *Exception required*, and **committed secrets** are always blockers.

The reviewer's verdict is only accepted once it has actually read the files that bear on the decision (the app definition, entrypoints, every file an identity/data/exception signal points at, and, for a normal-sized app, every code file). A premature submit is sent back with the list of unread files; if the rounds or time run out first, the report names the files it didn't read and confidence drops. The report footer shows how many it read. If the model is unreachable, or an AI Gateway guardrail refuses the request (repository text aimed at an AI reviewer can provoke this deliberately), the step still completes: the report is headed **Manual review needed**, lists the automated leads to check (outbound calls, AI SDKs, write-back SQL, uploads), and is never marked Compliant. It never runs the app's code.

**Pick the reviewer's model deliberately** (*Reviewer model* / *Reviewer reasoning effort*; blank = the agent's model). A fast chat model with reasoning off (e.g. `gpt-6-luna`, which rejects tool calls with reasoning on) skims a mid-size repo in about 30 seconds and is decisive but misses some depth; a fast model that reasons while calling tools (e.g. Gemini Flash with reasoning `medium`) takes a minute or two and traces more; a Claude Sonnet/Opus reference takes several minutes and misses different things. Neither is exhaustive: the report is triage for the security admin, not a substitute for their review.

Tune it under **Admin → Settings → App Code Review**: the reviewer rubric (the security team's controls and exception triggers; its *Terminology* block is where you name your platform, the external services apps may already use, your exception process and data classes), reading rounds, a time limit, and size limits. The GitHub token needs read access to the submitted repos ([GitHub Token Permissions](./GITHUB_TOKEN_PERMISSIONS.md)).

### Audit & traceability
- Every governed tool call appends an **audit fact** (tool, side-effect class, policy decision, result/error).
- The request **timeline** and live graph are reconstructed from the immutable fact log.
- When MLflow tracing is enabled, each agent turn is one **trace** (LLM + tool spans); human feedback can be attached to a turn's `trace_id`.

### Pre-publish regression gate (eval harness)
The workflow **eval harness** compiles every registered graph, proves gates pause/resume to `completed`, asserts all mutations route through the `ToolExecutor`, and compares each run to a committed **golden transcript** (ordered tool calls + gates + status). Run it before shipping graph changes:

```bash
cd backend
python -m app.workflows.harness            # hermetic run + golden compare
python -m app.workflows.harness --capture  # refresh goldens after an intended change
python -m app.workflows.harness --sandbox  # run against a real throwaway workspace (not for CI)
```

### Governance posture
Confirm enforcement is on in deployed environments — the startup logs show it:
```
GOVERNANCE: agent-tool OPA is in ENFORCE mode (mutating policy gates active).
```
SHADOW mode (the local default) logs policy decisions but does **not** block. Set `agent_tool_opa_enforce: "true"` for any deployed environment. See [Governance](./GOVERNANCE.md) for the policy model, OPA `.rego` editing, certification, and the reactive Sentinels.

---

## 8. Roles & Access

| Capability | Who |
| :--- | :--- |
| Author/validate/preview/save/publish workflows (editor **and** agent tools) | **Super Admin**, **Application Admin**, **Governance Admin** |
| Edit OPA `.rego` governance policies | Governance Admin (file-based; see [Governance](./GOVERNANCE.md)) |
| Run/operate Enforcement Sentinels, data certification | Governance Admin (Ops Admins can view runs and clear stuck ones) |
| Use self-service workflows (request access, provisioning, etc.) | All users |

Role scoping is enforced at the chat endpoint: tools tagged for admins are filtered out of every non-admin's tool set, so non-admins can neither see nor call the authoring tools.

---

## 9. Quick Reference

| Thing | Where |
| :--- | :--- |
| Visual workflow editor | **Control Tower → Workflow Studio** |
| Authoring building blocks (tools, gates, stage kinds) | `list_workflow_building_blocks` (in-chat, authoring studio) |
| Live graph for a request | App → request detail → **Workflow** tab |
| Workflow definitions (code catalog seed) | `backend/app/workflows/graphs/specs.py` |
| Spec schema / expression language | `backend/app/workflows/spec_loader.py`, `backend/app/workflows/expr.py` |
| Governed tool executor | `backend/app/tools/tool_executor.py` |
| Agent authoring tools | `backend/app/tools/authoring/workflow_authoring.py` |
| OPA policies (Rego) | `backend/policies/` |
| Eval harness + goldens | `backend/app/workflows/harness.py`, `backend/app/workflows/golden_transcripts.json` |
| Governance posture / feature flags | `databricks.yml` variables; live UI/catalog defaults via **Admin → Settings** and `default_config.py` |
| Lock authoring in an environment | `databricks.yml` var `workflow_authoring_locked` (→ `WORKFLOW_AUTHORING_LOCKED`) |

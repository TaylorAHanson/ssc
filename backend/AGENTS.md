# backend/AGENTS.md

FastAPI + LangGraph backend: the unified agent, its tools/providers, the durable
executor + poller, and the governance/settings APIs. **Read `docs/ARCHITECTURE.md`
first** — it is the source of truth for how the pieces fit together.

## Setup, run, test

- **Venv:** `backend/venv`. Activate it before running anything Python —
  dependencies are **not** globally installed. `./dev.sh` creates the venv and
  `pip install -r backend/requirements.txt` for you.
- **Run:** `./dev.sh` from repo root (serves on `:8000`, or the next free port). `./dev.sh --debug` runs
  under `debugpy` (attach via the "Attach to Backend" VS Code config).
- **Tests:** `cd backend && source venv/bin/activate && pytest`. Run a subset with
  `pytest tests/test_sentinel_multiworkspace.py -q`. Config is `backend/pytest.ini`;
  shared fixtures in `tests/conftest.py`.
- **Workflow eval harness:** `app/workflows/harness.py` — use it to exercise agent
  workflows end-to-end rather than hand-driving the graph.
- **Assistant chat test library:** `app/agents/eval/` replays a library of
  questions (`eval/cases/*.yaml`) through the real chat agent with mutating tools
  simulated, then grades each with deterministic checks (tools called, tool limits,
  answer patterns) plus an LLM judge, as workflow tests do. Use it before and after
  any prompt, tool-description or tool-set change: `python -m app.agents.eval list`,
  `python -m app.agents.eval run --repeat 3 --label before`, make the change, run again
  with `--label after`, then `python -m app.agents.eval compare before after` (the model
  is non-deterministic, so repeat and compare per-case pass fractions). Cases marked
  `needs_identity` act as a real user and need `--obo-profile <databricks-cli-profile>`
  (the run mints a fresh token with `--force-refresh` and renews it as it goes; a case
  whose tools show the token was rejected is retried, then reported as `error`, never
  graded, so an expired login can't masquerade as a regression);
  cases with `requires_workflows` or `requires_tools` are skipped where that workflow
  isn't published or an admin has switched that tool off for the role (turn "Ask your
  data" on locally with `update tool_registry set enabled=1 where tool_name='ask_your_data'`).
  `expect_tool_args` asserts what a call passed (e.g. a Genie follow-up's
  `conversation_id`), not just that it was made. The `genie` suite covers Ask your data
  end to end: the runner finishes a Genie pending-poll the way the chat UI does (polls
  `agent_polls.poll_genie`, shows Genie's `final_answer` as-is, replays the
  conversation id into history), so keep `genie_tool_message` in step with
  `buildHistory` in `ChatView.tsx` (a unit test checks the wording).
  A case can name `fixtures` (`app/agents/eval/fixtures.py`) to have rows seeded in the
  app's database while it runs, for records a fresh copy won't hold (the
  `policy-violations` suite seeds OmniGuard notices). `--model` and `--reasoning-effort`
  override the saved model settings for one run, e.g. to compare models. Run the CLI with
  `LOCAL_POSTGRES=1` (as `./dev.sh` does) so it uses the bundled local Postgres rather than
  falling back to `backend/app_hub.db`.
  Reports land in `backend/eval_reports/` (gitignored). The judge is the same model as
  the agent, so treat a single run's verdicts as evidence, not proof.
- Scratch/debug scripts must run inside the venv too. Prefer attaching the
  debugger over sprinkling debug output; use the logging library, never `print`.

## Directory map (`backend/app/`)

| Dir | Responsibility |
|---|---|
| `api/` | FastAPI routers (`api/v1/*`): settings, governance, requests, data_contracts, system. |
| `agents/` | Unified agent: `runner.py`, `prompts.py`. |
| `workflows/` | Workflows-as-data, LangGraph graph, `tools.py`, eval `harness.py`. |
| `tools/` | Tool implementations (`self_service/`, `governance/`, `authoring/`, `external/`); `tools/mcp.py` defines the `@tool` decorator. |
| `providers/` | External integrations (Databricks handlers, notifications, LMWS, MCP). |
| `core/` | `config.py`, `default_config.py`, `settings_store.py`, `workspaces.py`. |
| `db/` | SQLAlchemy models, `session.py`, startup `migrate.py`. |
| `workers/` | `poller.py` — durable execution / scheduled tasks. |
| `model_serving/` | LLM clients (agent LLM, classifier, AI Gateway routing). |
| `state_machines/`, `middleware/`, `services/`, `jobs/`, `content/` | Supporting logic. |

## Conventions that matter

- **Workflow step tools live in `app/workflows/tools/`** (the Workflow Studio
  picker's registry, exported from its `__init__`); `app/tools/` is auto-loaded
  as chat-agent tools. Put heavy step logic in `app/services/` and keep the tool
  a thin wrapper (e.g. `code_review.py` → `services/app_code_review/`).
- **`AgentLLMClient.generate_response` never raises.** On failure it returns a
  fallback message flagged `is_error: True`; check the flag before treating the
  content as the model's words. AI Gateway input guardrails refuse some
  security-review prompts this way.
- **Tools are defined with `@tool`** (`app.tools.mcp`) and must declare a
  `side_effect_class` — one of `read` (default), `app_write`, `data_grant`,
  `infra`, `membership`, `notify`, `destructive`. This drives the ToolExecutor's
  approval gates, idempotency, and audit via the `data.agent.tools` OPA package.
  Classify honestly; `read` is the only non-mutating class. Everything routes
  through the ToolExecutor chokepoint — don't call side-effecting SDKs around it.
  Chat shows each tool's raw output (and the transcript download includes it);
  set `hide_result=True` when the output is guidance for the agent, not the
  user (e.g. `get_workflow_instructions`). The model still gets the full result.
- **Unity Catalog reads run On-Behalf-Of the user** via `uc_client_for(_obo_token)`
  in `core/workspaces.py`, always pinned to the **home** workspace (UC is
  metastore-global). Never target a remote `target_host` for UC listings, and
  don't silently fall back to the app SP on deployed targets — a permission error
  should reflect the *user's* grants. Declare `_obo_token` on such tools.
- **Config** lives in `core/config.py` (with in-code defaults in
  `default_config.py`). Runtime-editable settings go in `core/settings_store.py`
  under the correct group (`EDITABLE_FIELDS`); deploy-time/secret values stay in
  `READONLY_FIELDS` / `databricks.yml`. Follow the no-code principle: make new
  knobs configurable, don't hardcode. Some field types: `cron`, `catalog`,
  `string_list`, `collection`, `select`, `color`. Groups are placed in the
  sidebar-shaped `SECTIONS`; give a field `section` for a sub-heading and
  `requires` (feature/tab keys, or `GROUP_REQUIRES` for a whole page) so it
  collapses under "Inactive settings" while that feature is off. A new feature
  flag or `ui.tabs` entry belongs in a `CAPABILITIES` row (else it shows under
  "Other" on Features & Navigation). Removed settings go in `RETIRED_KEYS` so
  their leftover DB overrides are ignored.
- **Sidebar layout** (sections, page order, names) is admin-editable data in
  `core/navigation.py` (`PAGES`, `SECTIONS`; setting `yaml:ui.navigation`, served
  as `/branding` `ui.navigation`). A new sidebar page needs a `PAGES` row and a
  `navItems` entry in `Sidebar.tsx` with the same id (its `ui.tabs` key). Settings
  names follow it: a `SECTIONS` entry with `nav_section` takes that sidebar
  section's name and order, and a group in `GROUP_NAV_PAGES` (or a `CAPABILITIES`
  row with `nav_page`) follows its page's section and, once renamed, its name.
  Group names stay the ids used in `?group=` links.
- **DB migrations:** there is **no Alembic**. Schema evolution uses the
  lightweight, idempotent helpers in `db/migrate.py` (`run_startup_migrations`),
  which add columns / rename tables *before* `create_all` at startup.
- **DB sessions:** use `get_lakebase_session()` for workers/background tasks and
  tools — not `next(get_db())` (that leaks). `session.py` sets TCP keepalives to
  survive idle-connection drops.
- **Blocking I/O** inside FastAPI `BackgroundTasks` / the event loop must be
  offloaded with `asyncio.to_thread` (see the contract-sync path).
- **Always check `backend.log`** after a change that reloads FastAPI to confirm it
  started cleanly.
- **Logging:** lines are JSON (`core/logging_formatter.py`). Inside a request each
  line already carries the user, request id and app roles, and the auth
  middleware writes one `HTTP …` line per call, so don't log those yourself. Put
  filterable values in `extra={"data": {...}}` rather than the message. Start a
  background job with `_spawn_background(coro, "<job_name>")` (or wrap it in
  `job_log_context`) so its lines are tagged. Per-item detail inside a loop is
  DEBUG; log a summary at INFO.

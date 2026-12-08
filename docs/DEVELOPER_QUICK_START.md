# Developer Quick Start Guide

This guide covers the essential steps to get your local development environment set up.

## 1. Environment Configuration

### Setup `.env`
Copy the example file to create your local configuration:
```bash
cd backend
cp .env.example .env
```
Edit `.env` and configure the following key sections:
- **Database**: `./dev.sh` runs a bundled local PostgreSQL (with pgvector) kept in `backend/.pgdata`, installed from `backend/requirements-dev.txt` on first run, so local uses the same engine as production and Context Catalog semantic search works. Run `./dev.sh --sqlite` to use the SQLite file `backend/app_hub.db` instead; catalog search is then words-only. A real database (`DATABASE_URL`, or Lakebase settings) always wins. Switching databases starts with an empty one: data assets re-sync, and Context Catalog documents can move with **Export** / **Import** in the Context Catalog.
- **Databricks**: Required for real infrastructure operations.
- **Mock User**: Set `MOCK_USER_EMAIL` in `backend/.env` to simulate a logged-in user locally. To exercise admin-only features (e.g. workflow authoring), use the **dev role switcher** in the sidebar (non-production only) — it sends `X-Dev-Role-Override` (e.g. `Super Admin`; the old name `Platform Admin` is read as Application Admin).
- **Governance & Observability (optional)**: all default to a safe local posture, so you don't need to set them to run locally.
  - `AGENT_TOOL_OPA_ENFORCE` (default `false`) — when `false`, the agent-tool OPA policy runs in **shadow** mode (decisions logged, never block). Deployed environments set this `true`. An embedded OPA server starts automatically unless `OPA_URL` is set.
  - `AI_GATEWAY_ENDPOINT` (`.env.example`: `system.ai.gpt-5-6-luna`) — the AI Gateway model every agent LLM call uses; there is no direct Model Serving route. The old `MODEL_SERVING_AGENT_LLM_ENDPOINT` is retired: an older `.env` that still sets only it has its value used as the gateway model, with a startup warning asking you to rename it.
  - `APP_BASE_URL` (default empty) — the app's own address for links in emails and Teams cards. Deployed apps get it from Databricks Apps (`DATABRICKS_APP_URL`); set it locally (e.g. `http://localhost:5173`) only if you want those links while testing.
  - `MLFLOW_TRACING_ENABLED` (default `false`) — enables one MLflow trace per agent turn.

On startup the backend logs the active governance posture, the AI Gateway model (or a warning that none is set), and tracing state, so a quick look at `backend.log` confirms how it's running.

### Run the app
- `./dev.sh` will start both the backend and frontend servers.
- You do not need to publish the app to Databricks to run it locally, with full functionality.
- You can access the app at `http://localhost:5173` or the API at `http://localhost:8000`. If either port is taken (by an earlier `./dev.sh` or another app), `./dev.sh` uses the next free one and prints the addresses it chose; it never stops what is already running. To start the search elsewhere, set `BACKEND_PORT`, `FRONTEND_PORT` or `DEBUG_PORT`, e.g. `BACKEND_PORT=9000 ./dev.sh`.
- Two copies share `backend.log` and `frontend.log`: the newer one starts them afresh, so the older copy's output no longer lands in the files you see.
- All logs are written to `backend.log` and `frontend.log` in the root directory.

### Use tools

#### API Documentation
- **Swagger UI**: `http://localhost:8000/docs`
- **ReDoc**: `http://localhost:8000/redoc`

#### Profiling with pyinstrument
http://localhost:5173/api/v1/any-endpoint-here?profile=true


### (Optional) Setup Mailpit (Email Testing)
We use **Mailpit** to capture emails sent by the application during development.

1.  **Install Mailpit**:
    -   Mac: `brew install mailpit`
    -   Linux/Windows: See [official docs](https://github.com/axllent/mailpit)
2.  **Start Mailpit**:
    ```bash
    mailpit
    ```
    This starts an SMTP server at `localhost:1025` and a UI at `http://localhost:8025`.
3.  **Configure `.env`**:
    ```env
    NOTIFICATION_EMAIL_PROVIDER=smtp
    NOTIFICATION_EMAIL_SMTP_HOST=localhost
    NOTIFICATION_EMAIL_SMTP_PORT=1025
    NOTIFICATION_EMAIL_SMTP_USER=
    NOTIFICATION_EMAIL_SMTP_PASSWORD=
    ```
    *(Leave user/pass empty for Mailpit)*

## 2. Profiling & Performance

The backend includes `pyinstrument` for profiling API requests.

### Profiling a Request
Add `?profile=true` to any API URL to get an interactive HTML performance report.
- **Example**: `http://localhost:8000/api/v1/<endpoint>?profile=true`
- **Output**: Returns a full stack trace profiling report instead of the JSON response.

## 3. Testing

### Unit Tests (Pytest)
Run the backend test suite using `pytest`.
```bash
cd backend
source venv/bin/activate
# Run all tests
pytest
# Run a specific area
pytest tests/unit/workflows/            # V2 engine: graphs, renderer, spec loader, harness
pytest tests/unit/tools/         # governed ToolExecutor + workflow-authoring tools
```

### Workflow Eval Harness (V2 graphs)
The harness compiles **every** registered workflow graph, proves each gate pauses for
human-in-the-loop and resumes to `completed`, asserts all mutations route through the
governed `ToolExecutor`, and compares each run against a committed **golden transcript**
(ordered tool calls + gates + status). It runs hermetically (fake providers, no live
Databricks) and is part of the pytest suite, but you can run it directly:

```bash
cd backend
python -m app.workflows.harness            # hermetic run + golden compare (the CI gate)
python -m app.workflows.harness --capture  # refresh golden_transcripts.json after an intended change
python -m app.workflows.harness --sandbox  # run against REAL providers in a throwaway workspace (not for CI)
```

### Authoring & testing workflows (no-code)
Workflows are **data** (DB-backed Workflows with a JSON `graph_spec`), not code. Two ways to author/test:
- **Visual editor**: **Control Tower → Workflow Studio** — drag/drop gates and steps, **dry-run** against a sample context, version history/rollback, and export/import bundles for env promotion.
- **In chat (admins)**: the agent itself can author workflows (`list_workflow_building_blocks`, `validate_workflow_spec`, `preview_workflow_spec`, `save_workflow_draft`, `publish_workflow`). See the **Platform Administration Guide**.

## 4. Debugging

### Running with Debugger (Attach)

To debug the running application:

1. Start the application with the debug flag:
   ```bash
   ./dev.sh --debug
   ```
   This starts the backend with `debugpy` listening on port `5678` (or the next free port, which `./dev.sh` prints; point the attach configuration at it).

2. In VS Code, run the **"Attach to Backend"** launch configuration. This can be done by:
   - Opening the Run and Debug view (Cmd+Shift+D or click the bug icon in the sidebar)
   - Selecting "Attach to Backend" from the dropdown
   - Clicking the green play button

### Pre-requisite: VS Code Configuration
Use the following launch configuration in `.vscode/launch.json` to debug the backend. Create the file if it doesn't exist.

```json
{
    "version": "0.2.0",
    "configurations": [
        {
            "name": "Attach to Backend",
            "type": "debugpy",
            "request": "attach",
            "connect": {
                "host": "localhost",
                "port": 5678
            },
            "pathMappings": [
                {
                    "localRoot": "${workspaceFolder}/backend",
                    "remoteRoot": "."
                }
            ],
            "justMyCode": true
        }
    ]
}
```

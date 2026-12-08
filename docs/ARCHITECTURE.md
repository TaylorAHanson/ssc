# Backend Architecture

This is a **no-code, governed agentic platform**: administrators author workflows as data
(prompt + allowed tools + policy + approval rules), and a single unified agent orchestrates
provider-backed tools to fulfill requests under a guardrail stack, with long-running work
executed durably on a LangGraph + Lakebase (Postgres) runtime.

## 1. Core Model: End State is a Solution, Not a Framework

Adding a capability does **not** require a developer to write Python and redeploy. Three
concepts make the platform configurable rather than coded:

| Concept | How it works |
|---|---|
| **Workflows** | admin-authored, DB-backed records (prompt + allowed tools + policy + approval rules), authored in a visual editor or by the agent itself |
| **Tools** | the agent orchestrates provider-backed tools directly, under a guardrail stack |
| **Execution** | durable agentic execution: a LangGraph graph per workflow type + a Lakebase (Postgres) checkpointer |

The one deliberate trade-off: we give up **deterministic execution *path*** (a hand-coded,
fixed step sequence) in exchange for no-code authoring and agentic flexibility. **Every other
property the platform needs is preserved** — not by a deterministic state machine, but by a
**guardrail stack** plus a **durable runtime**.

### Invariants

- The **governance chokepoint** principle: all requests pass through the agent.
- **Async processing**: long-running ops (5–20 min) run outside HTTP requests, driven by the poller.
- **Immutable facts** in the `events` table are the audit trail and idempotency ledger.
- **Lakebase (Postgres)** is the system of record; `requests` / `events` / `approvals` tables persist.
- The **approval API and UI** (`POST /requests/{id}/approve`) drive human-in-the-loop.

## 2. Core Requirements and Their Mechanisms

| Requirement | Mechanism |
|---|---|
| Determinism of **outcome** | OPA policy pre-flight + typed tool schemas + plan→confirm→apply |
| **Idempotency** | Idempotency keys in the `ToolExecutor`, keyed on `(scope_id, tool_call_id)` |
| **Durability / crash-resume** | LangGraph checkpointer (Lakebase) keyed on `request.id` |
| **Long-running tolerance** | Async tool handles (pending-poll pattern) inside graph nodes + poller |
| **Human-in-the-loop** | LangGraph `interrupt()`; approval fact resumes the graph |
| **Governance / audit** | One `ToolExecutor` chokepoint → one audit fact per mutating call |
| **Bounded blast radius** | Capability scoping per workflow + OPA approval gates (see below) |
| Determinism of **path** | **Intentionally traded away** for no-code authoring + agentic flexibility |

## 3. Physical Architecture (Deployed Components)

The diagram below shows **what actually runs in a Databricks workspace** — the real
services, endpoints, and external integrations. For the logical layers inside the app,
see [§6 Architecture Layers](#6-architecture-layers).

```mermaid
flowchart TB
    User(["User browser<br/>Databricks SSO"])

    subgraph Workspace["Databricks workspace"]
        subgraph App["Databricks App (serverless)"]
            direction TB
            UI["React SPA"]
            API["FastAPI<br/>REST + SSE"]
            Agent["Agent runner<br/>LangGraph executor"]
            Poller["Background poller"]
            Exec["ToolExecutor + embedded OPA"]
            MCP["In-app MCP server /mcp"]
            UI --> API
            API --> Agent
            Poller --> Agent
            Agent --> Exec
            API --> MCP
            MCP --> Exec
        end

        Lakebase[("Lakebase (Postgres)<br/>requests · events · approvals<br/>workflows · tool registry")]
        Gateway["AI Gateway<br/>routing · rate/cost limits · input guardrails"]
        LLM["Model Serving endpoint<br/>(foundation model)"]
        UC["Unity Catalog<br/>tables · grants · tags · volumes"]
        WH["Serverless SQL warehouse"]
        Secrets[("Secret scopes<br/>GitHub · SES · SP creds")]
        MLflow["MLflow<br/>tracing · inference tables · experiments"]
        Jobs["Scheduled jobs<br/>LLM judge · Sentinel · sync crons"]
        MCPApp["Optional MCP App<br/>(separate Databricks App)"]
    end

    subgraph External["External systems"]
        GitHub["GitHub (GitOps)"]
        TF["Terraform"]
        IdP["LMWS / identity provider"]
        SES["AWS SES (email)"]
        CC["Command Center<br/>(Agent Studio — skills)"]
    end

    User -->|"SSO + OBO token"| UI
    API <-->|"app state"| Lakebase
    Poller <-->|"find work · lock · resume"| Lakebase
    Exec <-->|"audit facts · idempotency"| Lakebase
    Agent -->|"LLM calls"| Gateway
    Gateway --> LLM
    Agent -->|"trace per turn"| MLflow
    Jobs --> MLflow
    Exec -->|"reads · grants · files"| UC
    Exec -->|"SQL (OBO or SP)"| WH
    Exec --> Secrets
    Exec --> GitHub
    Exec --> TF
    Exec --> IdP
    Exec --> SES
    Agent -.->|"load SKILL.md (OBO)"| CC
    MCPApp -.->|"registrable in AI Gateway → MCPs"| Gateway
```

**How to read it**

| Component | Role |
|---|---|
| **Databricks App** | Single serverless host for the React UI, FastAPI API, agent loop, LangGraph executor, poller, `ToolExecutor`, embedded OPA, and the in-app `/mcp` server. User identity arrives as a forwarded OBO token (`X-Forwarded-Access-Token`). |
| **Lakebase** | Postgres attached to the app bundle. System of record for requests, immutable events, approvals, workflows, and the tool registry. LangGraph checkpoints live here in deployed envs. |
| **AI Gateway → Model Serving** | Every agent LLM call goes through the AI Gateway model (`AI_GATEWAY_ENDPOINT`); the gateway routes to one or more served models (A/B traffic, guardrails, rate limits). There is no direct Model Serving route. |
| **Unity Catalog + SQL warehouse** | Data plane: UC enforces grants on reads (OBO); the warehouse executes SQL. UC Volumes hold GitOps config, training media, and shared skills. |
| **Secret scopes** | GitHub PAT, SES keys, per-target-workspace SP credentials, LMWS secrets — read at runtime by the App SP. |
| **MLflow + scheduled jobs** | Tracing per agent turn; inference-table capture from the gateway; a scheduled **LLM-as-a-judge** job scores production quality. Other crons drive Sentinel scans and catalog syncs. |
| **MCP endpoint** | The main app exposes the tools an admin publishes in the Tool Registry as governed MCP tools at `/mcp`, which can be registered under **AI Gateway → MCPs** for external agents. |
| **Command Center** | External authoring surface for `SKILL.md` folders on UC Volumes; this app loads them OBO at runtime. |

## 4. The Guardrail Stack

Governance is defense-in-depth around the agent, building on the three governance layers in
[GOVERNANCE.md](./GOVERNANCE.md). Capability scoping + OPA gates inside the `ToolExecutor`
provide deterministic *enforcement* without a deterministic *path*.

Every tool call — from chat, a workflow graph node, or an external MCP client — passes
through the same four stages:

```mermaid
flowchart LR
    subgraph S1["① Invoke"]
        U[User] --> A[Agent]
        A --> T[Tool call]
    end

    T --> X[ToolExecutor]

    subgraph S2["② Validate"]
        X --> V[Pydantic args]
        V --> M{Mutating?}
    end

    M -->|no| R[Run as OBO]
    R --> OUT[Provider]

    M -->|yes| G

    subgraph G["③ Govern"]
        direction TB
        SC{In allowed_tools?}
        OP[OPA decision]
        AP{Approval?}
        SC -->|no| DENY[Refuse]
        SC -->|yes| OP
        OP -->|deny| DENY
        OP --> AP
        AP -->|yes| HITL[HITL interrupt]
        AP -->|allow| E
        HITL --> E
    end

    subgraph S4["④ Execute"]
        E{Idempotent<br/>replay?}
        E -->|yes| CACHED[Cached result]
        E -->|no| RUN[Run OBO or SP]
        RUN --> OUT
        RUN --> FACT[Audit fact]
    end
```

**Mutating-tool detail** (stage ③ only applies when `is_mutating=true`):

| Step | Check | On failure |
|---|---|---|
| Capability scope | Tool name ∈ active workflow's `allowed_tools` | Refuse — agent cannot call it |
| OPA pre-flight | `data.agent.tools` Rego package | Refuse with reason, or route to HITL |
| Human approval | LangGraph `interrupt()` → approval row in Lakebase | Graph pauses until `POST /approve` |
| Idempotency | Key `(scope_id, tool_call_id)` already in events | Return prior result — no double-act |

Guardrail layers, ranked by **worst-case** bounding power (not average-case):

1. **Capability scoping per workflow** — a workflow declares its `allowed_tools`; the agent in that workflow's context structurally cannot call anything else. Bounds blast radius before policy runs.
2. **OPA approval gate** on `infra` / `membership` / `destructive` classes — irreversible/high-impact actions require human sign-off, decided in version-controlled Rego.
3. **Plan → confirm → apply** — mutating tools return a diff; the user confirms before apply (generalizes Terraform's plan/apply).
4. **OBO + Unity Catalog floor** — read tools and (where applicable) data grants run as the caller, who can never exceed their own UC permissions.
5. **Idempotency + durable checkpointing** — re-entry after a crash returns the prior result instead of re-acting.
6. **Least-privilege scoped credentials** — SP-privileged tools use narrowly scoped creds.
7. **Eval / sandbox before publish** — a workflow is tested against a sandbox workspace before it can go live.

## 5. Blast-Radius Model (Identity & Bounds)

A key finding from the provider audit: **OBO + Unity Catalog cannot be the primary safety
bound**, because nearly every real mutation runs as a **service principal**, and
Terraform/GitHub/LMWS are not UC-governed at all. Only `DatabricksProvider.execute_sql` even
accepts an OBO token, and today it is used only for reads.

Therefore every tool is tagged with a **`side_effect_class`** that determines its bound:

| `side_effect_class` | Examples | Identity today | Primary bound |
|---|---|---|---|
| `read` | catalog/table/list, search, audit reads | OBO user | **OBO + UC** |
| `data_grant` | Access-rule ledger write (`record_access_change`) | app (Lakebase) | **OPA approval gate + capability scope** (see decision below) |
| `infra` | Terraform apply, workspace/volume/SP/repo create | Git bot / app SP | **OPA approval gate + scoped creds** (no UC bound) |
| `membership` | LMWS group changes | app SP → job → LMWS service account | **OPA approval gate** (no UC bound) |
| `destructive` | enforcement `kill`, deletes | app SP | **Hard approval gate + reversibility/compensation** |
| `notify` | email / slack / teams | app identity | **Rate limit + audit** (low blast radius) |

### Decision: securable access is desired state that Terraform applies

The app never runs a `GRANT` on a securable. Access to UC securables, metastore objects and
workspace items is recorded as **access rules** (the `rbac_rules` ledger), which an external
Terraform pipeline applies from CSV files the app exports on a schedule. A live grant would be
drift that the next Terraform run removes. `data_grant` therefore covers `record_access_change`,
which writes the approved change to the ledger, and stays bounded by a **mandatory OPA approval
gate plus capability scoping**. OBO+UC remains the bound for `read` tools. See
[ADR-0005](adr/0005-rbac-access-rules.md).

### Decision: tags and descriptions are desired state that the reconciler applies

Tags and descriptions on catalogs, schemas, tables, views and columns are recorded as desired
state in Lakebase (`metadata_objects` and `metadata_tags`, one row per tag with its author and
version), and the **metadata reconciler** (`app/services/metadata/reconciler.py`) is the only
writer to Unity Catalog. It diffs the desired state against a snapshot read from
`information_schema` (`metadata_observed`) and, under `METADATA_RECONCILE_MODE=enforce`, applies
the `ALTER … SET/UNSET TAGS` and `COMMENT ON` statements as the governance service principal.
Saved changes are applied within a poll cycle, new tables are picked up by the new-object poll
(so tags can be declared before a table exists), and the cron sweep re-reads everything and
corrects drift. The Metadata Manager page, `/api/v1/metadata` and the MCP tools never query
Unity Catalog live.

A metadata change is an `app_write`: the desired-state write is bounded by **owner-tag
authorization, key policies and a sensitivity gate** (`app/services/metadata/authz.py`,
`policy.py`), not by UC grants. A sensitive change, or one on an object the caller doesn't own,
files a `metadata_change` request whose approve path records the change; nothing is written
before approval. Pipelines call the same API or MCP tools as registered system principals
(`metadata_principals`) with an explicit name and key scope. A log (`metadata_change_sets` /
`metadata_events`) is written in the same transaction as the state and backs history and
revert; it is never replayed to compute state. See
[ADR-0006](adr/0006-metadata-desired-state.md).

## 6. Architecture Layers

Logical view of the same system (complements the physical diagram in [§3](#3-physical-architecture-deployed-components)):

```mermaid
flowchart TB
    subgraph Presentation["Presentation"]
        UI["React UI + Workflow Studio"]
    end

    subgraph API["API & transport"]
        REST["FastAPI REST + SSE"]
    end

    subgraph Intelligence["Agent & orchestration"]
        Agent["ReAct agent + LLM (via AI Gateway)"]
        Engine["LangGraph durable executor"]
        Poller["Background poller"]
    end

    subgraph Governance["Governance chokepoint"]
        Exec["ToolExecutor"]
        OPA["OPA policy"]
    end

    subgraph Capabilities["Tools & providers"]
        Tools["Tool catalog<br/>local · workflow · remote MCP"]
        Prov["Providers<br/>Databricks · GitHub · Terraform · LMWS · …"]
    end

    subgraph Persistence["Persistence (Lakebase)"]
        WF[("Workflows")]
        DB[("Requests · events · approvals")]
        CP[("LangGraph checkpoints")]
    end

    UI --> REST --> Agent
    Agent -->|tool calls| Exec
    Exec --> OPA
    Exec --> Tools --> Prov
    Exec -->|audit · idempotency| DB
    Agent -->|load published workflows| WF
    Agent -->|start workflow| DB
    Poller -->|lock · resume| DB
    Poller --> Engine
    Engine -->|HITL interrupt| DB
    Engine --> Exec
    Engine --> CP
```

- **Agent Layer** — single unified ReAct agent. Its tool set per conversation is the active
  workflow's `allowed_tools`. It both *gathers/validates* and, within rails, *orchestrates execution*.
- **ToolExecutor** — the chokepoint every tool call flows through (agent path and `/mcp` path).
- **Durable Executor** — the only execution engine. A LangGraph graph per workflow type,
  checkpointed to Lakebase, resumed by the poller.

## 7. Component: The ToolExecutor (Interceptor)

A single shared executor that both the agent runner and the embedded MCP server delegate to, so
every tool call carries identity (OBO) and governance regardless of the entry path.

```python
@dataclass
class ToolContext:
    scope_id: str            # request.id for workflow tools; agent_session_id otherwise
    tool_call_id: str        # idempotency correlation (from the runner)
    obo_token: str | None    # caller's On-Behalf-Of token
    user_identity: dict      # email, roles, entitlements
    db: Session
    workflow: Workflow | None      # active workflow -> capability scope

class ToolExecutor:
    async def run(self, tool: McpTool, ctx: ToolContext, **args) -> dict:
        args = tool.validate(args)                       # Pydantic (free win)
        if not tool.is_mutating:
            return await tool.execute(_obo_token=ctx.obo_token, **args)

        if ctx.workflow and tool.name not in ctx.workflow.allowed_tools:
            return refuse("tool not in workflow capability scope")

        decision = await opa.evaluate(
            tool.policy_ref, "data.agent.tools.decision",
            {"tool": tool.name, "side_effect_class": tool.side_effect_class,
             "args": args, "user": ctx.user_identity, "target": _target(args)},
        )
        if not decision["allow"]:
            return refuse(decision["reason"])
        if decision["requires_approval"]:
            interrupt(approval_type=decision["approval_type"])   # LangGraph HITL

        key = idempotency_key(ctx.scope_id, ctx.tool_call_id, tool.name, args)
        if has_fact(ctx.db, ctx.scope_id, "tool_call_executed", idempotency_key=key):
            return get_cached_result(ctx.db, key)

        result = await tool.execute(_obo_token=ctx.obo_token, **args)
        add_fact(ctx.db, ctx.scope_id, "tool_call_executed",
                 {"tool": tool.name, "idempotency_key": key, "result_summary": summarize(result)},
                 actor=ctx.user_identity["email"])
        return result
```

Wiring:
- The agent runner calls `await tool_executor.run(tool, ctx, **args)` rather than the tool directly.
- The MCP server registers a shim that also routes through `ToolExecutor`, so external MCP clients keep per-user permissions and the same guardrails.
- An `agent_session_id` on the conversation request provides a `scope_id` for non-workflow tool calls; workflow tools reuse the `request.id` they create.

## 8. Component: Tool Metadata + OPA Policy

### `@tool` metadata

```python
@tool(
    name="record_access_change",
    description="Record an approved access-rule change in the ledger.",
    args_schema=RecordAccessChangeInput,
    is_mutating=True,
    side_effect_class="data_grant",     # drives the guardrail bound
    policy_ref="agent/tools/data_grant", # Rego package
    required_role=None,
)
async def record_access_change(...): ...
```

Every tool is classified; `is_mutating` (not a heuristic exclusion list) drives whether the
governance pipeline runs.

### Unified Tool Catalog (one registry, three usage contexts)

Tool *availability* is data-driven, not hardcoded. A single DB-backed catalog
(`tool_registry` + `mcp_sources`, owned by `ToolRegistryService`) is the source of truth for
*every* tool origin, governing where each tool may be used for a given user:

- **One catalog, three origins.** `app/tools/catalog.py` unifies the two code definition sites
  into one name -> `McpTool` resolver: `origin="local"` (chat tools auto-discovered by
  `load_tools()`) and `origin="workflow"` (provider-backed workflow building blocks defined in
  `app/workflows/tools/`, e.g. `record_access_change`, `terraform_apply`). `origin="mcp"` rows are
  tools discovered from a registered Databricks MCP server, wrapped by a `RemoteMcpTool` adapter
  (`app/tools/external/`). All three expose the same `McpTool` surface and flow through the same
  `ToolExecutor` (OPA pre-flight, audit, idempotency).
- **Three usage contexts (the columns).** Each row toggles independently:
  `enabled_for_main_agent` (unified self-service chat), `enabled_for_workflow_agent`
  (workflow-authoring chat), and `enabled_for_workflow_execution` (usable as a workflow graph
  step / building block). So e.g. a chat-only lookup tool can stay out of authoring,
  `preview_workflow_spec` never appears in the main chat, and provider tools like
  `terraform_apply` are workflow-execution-only and never chat-callable. This replaced the old
  static `required_role` filter + `_AUTHORING_TOOL_NAMES` whitelist in `api/v1/agent.py`.
- **Seed defaults preserve the safety invariant.** `local` chat tools seed onto the chat
  contexts (authoring set -> workflow agent; everything-but-build-tools -> main agent);
  `workflow` provider tools seed `workflow_execution`-only and OFF for both chat surfaces. The
  per-workflow `allowed_tools` capability scope (enforced in `ToolExecutor`) still narrows which
  execution tools a given workflow may call; the column is the global "may be used in workflows
  at all" gate. The authoring tool picker (`available_tools(db)`) reflects this column, while
  `get_tool`/`has_tool` resolve from the code catalog so already-published specs never break.
- **Per-tool gating.** Each row also carries `allowed_roles` (empty = all roles; Super Admin
  always passes), `identity_mode` (`sp` | `obo`), `exposed_via_mcp` (publish over the in-app
  `/mcp` MCP server for external agents/apps; `get_external_tools()` reads this, seeded from the
  code-declared `external=True` attribute), and `enabled` (master switch).
- **MCP discovery.** Admins register MCP server endpoints (`McpSourceModel`): managed servers
  (`/api/2.0/mcp/functions/{catalog}/{schema}`, `/api/2.0/mcp/sql`, `/api/2.0/mcp/genie/{space_id}`,
  `/api/2.0/mcp/ai-search/...`), external connections (`/api/2.0/mcp/external/{connection}`), or
  custom app servers. On sync, the **Service Principal** `WorkspaceClient` +
  `DatabricksMCPClient(server_url).list_tools()` enumerates what the SP can see. Newly
  discovered tools default disabled and unassigned (opt-in only).
- **Identity at call time.** `identity_mode="obo"` runs the tool with the forwarded user token
  (UC enforces the user's grants); `"sp"` runs as the app Service Principal. The
  `RemoteMcpTool` adapter honors this per tool.
- **Surfaces:** admin UI at `/governance/tool-registry` (under the Admin nav group), API at
  `/api/v1/tool-registry` (reads need `tools.registry.view`; every write, sync and MCP source
  change needs `tools.registry.manage`, see `app/core/capabilities.py`), gated by the `tool_registry` feature flag.

> Note: the MLflow `SelfServiceResponsesAgent` (Model Serving) path is not yet registry-aware — it
> still uses the full `AGENT_TOOLS` set. Wiring serving-time scoping through the registry is a
> follow-up.

### OPA package `data.agent.tools`

The executor consumes a decision returned by this package:

```rego
package agent.tools

# input: {tool, side_effect_class, args, user, roles, entitlements, target}
default decision := {"allow": false, "requires_approval": false, "reason": "no matching rule"}

decision := d {
    input.side_effect_class == "read"
    d := {"allow": true, "requires_approval": false}
}

decision := d {
    input.side_effect_class == "data_grant"
    d := {"allow": true, "requires_approval": true, "approval_type": "data_owner"}
}

decision := d {
    input.side_effect_class in {"infra", "membership"}
    d := {"allow": true, "requires_approval": true, "approval_type": "platform_admin"}
}

decision := d {
    input.side_effect_class == "destructive"
    d := {"allow": true, "requires_approval": true, "approval_type": "platform_admin",
          "reason": "destructive action requires explicit sign-off"}
}
```

## 9. Component: The Workflow Object (No-Code Authoring)

Workflows are DB-backed and admin-authored, modeled on the Context Catalog
(domains/documents with draft→publish) — the proven precedent for admin-authored content the
agent consumes at runtime.

```python
class WorkflowModel(Base):
    id: str
    name: str
    trigger_phrases: list[str]        # feeds the capabilities index
    instructions_markdown: str        # the "script" the agent follows
    allowed_tools: list[str]          # CAPABILITY SCOPE — the primary structural bound
    parameter_schema: dict            # JSON Schema for execute_workflow params
    approval_rules: dict              # or a policy_ref into data.agent.tools
    required_role: str | None
    graph_spec: dict | None           # declarative graph (workflows-as-data)
    status: str                       # draft | published
    created_by / updated_at / version
```

- **Authoring UI**: a tree/list + markdown editor + a tool picker (from the live tool registry,
  so renames don't silently break a workflow) + a parameter-schema builder + an approval-rules
  form, plus a visual graph studio (see §14).
- **Publication**: published workflows feed the capabilities index **live** (no redeploy); the
  agent loads a workflow's full instructions on demand and is bounded to its `allowed_tools` for
  that conversation.
- **AI-assisted authoring**: the agent helps draft a workflow (instructions, suggested tools,
  parameter schema) from a natural-language description.

## 10. Component: Durable Execution (LangGraph)

Every workflow type runs as a LangGraph graph with an `AsyncPostgresSaver` checkpointer on
Lakebase, keyed on `request.id` as the thread id. There is no other engine.

- **Nodes** call tools through the `ToolExecutor` (so the same guardrails apply inside the graph).
- **HITL** uses `interrupt()`; `POST /requests/{id}/approve` writes the `approval_received` fact
  and the graph resumes (directly, or on the next poll cycle). Only the approval's **designated
  approvers** may act on it (`services/approval_scope.approval_authority`): the person or group
  the gate resolved (`assigned_to_email` / `assigned_to_role`), or, when it resolved nobody, the
  role that owns the gate type (Application Admins for `platform_admin` and `manual_task`). Admin
  roles see approvals of their types read-only (`canAct: false` on `GET /approvals`); Super Admin
  doesn't stand in for any role here. The one override is break-glass: with
  `APPROVALS_SUPER_ADMIN_BREAK_GLASS` on (off by default) a Super Admin may act on any approval,
  and the decision is flagged on the approval row (`break_glass`), on its fact, and in a separate
  `break_glass_override` fact. `APPROVALS_DENY_SELF_APPROVAL` applies to both paths.
- **Idempotency** is enforced by the executor's keys, so a node re-entered after a crash does not re-act.
- **Locking**: the poller holds a per-request lock while it advances a graph and heartbeats it for
  every run (at a third of the lock timeout), so a long step (an LLM code review, a slow provider
  call) is never picked up by a second worker; a crashed worker stops heartbeating and its lock
  expires on schedule.
- **Status mapping**: `RequestStatus` is a fixed enum the UI timeline depends on. Each graph
  declares a `node → RequestStatus` mapping so the timeline keeps rendering.

### End-to-end: an access-rule change

Two phases — **chat submission** (synchronous) and **durable execution** (async, poller-driven).
After the request completes, the scheduled export carries the change to the Terraform pipeline:

```mermaid
sequenceDiagram
    autonumber
    box rgba(200,220,255,0.3) Chat (synchronous)
        participant U as User
        participant A as Agent
        participant X as ToolExecutor
        participant DB as Lakebase
    end

    U->>A: Give grp_sales_analysts SELECT on the sales schema in prd
    A->>X: find_access, preview_access_change (read)
    A-->>U: Proposed change (prerequisites, no-ops) — confirm?
    U->>A: Confirm + justification
    A->>X: execute_workflow(rbac_access_change)
    X->>DB: Create request + request_submitted fact
    A-->>U: Request submitted (request id)

    box rgba(200,255,220,0.3) Durable execution (async)
        participant P as Poller
        participant G as LangGraph
    end

    loop Every poll cycle
        P->>DB: Find pending work, lock request
        P->>G: Load checkpoint, step graph
    end

    G->>X: prepare step → row changes + the type of rule (plane) + report_markdown
    G->>DB: gate (approver source access_rule_type) → interrupt() → approval row (assigned_to_role = the type's approver group)

    Note over U,DB: A member of that group approves via POST /approve

    DB->>DB: approval_received fact
    P->>G: Resume from checkpoint
    G->>X: record_access_change (re-check, ledger write, idempotent)
    X->>DB: tool_call_executed + status completed
    P->>DB: Scheduled export → one CSV per sheet + rbac_exported fact
```

What stays stable so the UI, approvals, and ops are uniform: the `requests` / `events` /
`approvals` tables, `state_context` as graph input, the approval API
(`POST /requests/{id}/approve` → `approval_received` fact), poller locking/retry/heartbeat, and
compound `parent_id` / `root_id` linkage.

## 11. Eval & Sandbox Harness

Before a workflow can be published it must pass an automated **pre-publish** harness that:
- runs the workflow against a **sandbox workspace**;
- asserts the agent **cannot call tools outside the workflow's `allowed_tools`**;
- asserts OPA **approval gates fire** for the declared `side_effect_class`;
- runs **regression checks** on agent behavior (golden transcripts) to catch prompt drift.

This pre-publish harness is the *gate*; §12 Pillar 4 adds the **production** half of the loop
(MLflow tracing, inference tables, and a scheduled LLM-as-a-judge job) so quality is measured
continuously after publish, not just once before it.

## 12. Databricks Platform Best Practices (North Star)

The platform adopts the full **"North Star"** best-practice set proven out in the reference
template (`supply-chain-agent`), organized as four pillars. The goal is a copy-pasteable,
governed, observable agent where security, observability, and governance are built in from day
one — and where reusing the pattern requires changing little more than the prompt and the
tools/workflows granted in Unity Catalog.

### Pillar 1 — App & Orchestration (Databricks Apps)

- Serverless Databricks Apps hosting; **native SSO + identity propagation**
  (`X-Forwarded-Access-Token`); LangGraph engine in-process behind FastAPI; SSE to the UI.
- **Governance default — OBO, no silent SP fallback.** In any *deployed* app the agent runs
  strictly On-Behalf-Of the signed-in user; if no OBO token is present it **refuses** to run as
  the service principal (escape hatch: `ALLOW_SP_FALLBACK=true`). See `model.py:load_context`.

### Pillar 2 — Model Control & Guardrails (AI Gateway)

- Route every LLM call through an **AI Gateway endpoint** (OpenAI-compatible path
  `{host}/ai-gateway/mlflow/v1`) instead of calling Model Serving directly. This buys:
  - **Decoupled model routing** — no hardcoded model/version in app code; swap models without a
    redeploy.
  - **Zero-downtime A/B testing** — `traffic_config` traffic split across `served_entities`
    (e.g. 80/20 Claude/Llama), tuned live (`scripts/create_ab_test_route.py`).
  - **Input guardrails** (PII, safety, invalid keywords, valid topics) + **centralized
    rate/cost limits** per user/service.
- **No output guardrails; keep token streaming.** AI Gateway *output* guardrails buffer the
  **full** response to inspect it, so the endpoint cannot stream token-by-token. Output
  guardrails are **not** enabled — always-on SSE token streaming is preserved (the UX leans
  heavily on it). Model-side safety is enforced via **input guardrails** + rate/cost limits
  (stream-safe); action-side safety is enforced by the `ToolExecutor` + OPA.
- AI Gateway guards **LLM I/O** (content safety, PII, cost); the `ToolExecutor` + OPA guard
  **actions/side effects**. These are **complementary layers**.

### Pillar 3 — Governance & Security (Unity Catalog)

- OBO execution end-to-end; fine-grained SQL `GRANT`; HITL write approvals on mutating actions.
- **Tool home — tools are local + self-hosted, exposed via a custom MCP provider.** Tools stay
  as local Python `McpTool`s, executed and hosted **in-app** behind the `ToolExecutor` + OPA
  (they are *not* moved to UC functions). They are authored so the in-app MCP server
  (`mcp_server.py`, mounted at `/mcp`) can be **registered as a custom MCP provider in AI
  Gateway**, making selected tools reusable by other agents/apps. A **per-tool `external`
  switch** (default `False`) controls exposure: only `external=True` tools are published over
  the MCP server; everything else stays app-internal. This keeps one execution + governance
  path (`ToolExecutor`/OPA) while still letting the platform reuse tools.
- **Capability scoping:** with tools local, the per-workflow `allowed_tools` set + OPA are the
  capability scope (not UC `GRANT EXECUTE`). OBO + UC still bound the *data* a tool can read.

### Pillar 4 — Observability & Evaluation (MLflow & Delta)

- **MLflow `ResponsesAgent` contract.** The agent is structured as a native
  `mlflow.pyfunc.ResponsesAgent` (`predict` / `predict_stream` yielding
  `ResponsesAgentStreamEvent`), which standardizes the agent I/O contract, makes it
  loggable/servable as an MLflow model, and turns on **automatic multi-step tracing**
  (`mlflow.langchain.autolog()`); every response carries a `trace_id`. The SSE layer is a thin
  adapter that maps `ResponsesAgentStreamEvent`s to the wire.
- **Inference Tables.** AI Gateway payload logging captures all prompts/responses to a Delta
  table (`AutoCaptureConfigInput`, `scripts/enable_inference_tables.py`).
- **Active feedback loop.** Thumbs up/down in the UI, keyed by `trace_id`, written to Delta.
- **LLM-as-a-judge.** A scheduled Databricks **job** reads recent traces/inference tables, runs
  `mlflow.evaluate` with a judge model (relevance, professionalism, tool accuracy), and writes
  scores to a Delta table for a dashboard (`evals/run_llm_judge.py`).
- This **extends** §11 — the pre-publish harness is the gate; MLflow tracing + inference tables +
  the judge job are the **continuous, in-production** measurement.

## 13. Open Decisions

- **Self-healing reconcile**: add a node-level pre-check on resume (re-derive state from external
  truth, e.g. "Terraform actually succeeded → advance") rather than relying on checkpoint state
  alone — decide how far to carry this.
- **Off-the-shelf MCP servers** for standard Databricks/UC ops vs. thin in-house tools over
  existing providers — where is the cut line? Org-specific systems (LMWS, Terraform
  conventions) will not have off-the-shelf equivalents.
- **Token-level streaming** and richer progress UI for long-running graph nodes.
- **Workflow storage**: UC-Volume markdown (platform-governed, OBO-discovered, zero infra) vs.
  the Lakebase-backed Workflow object (structured action metadata: `allowed_tools`,
  `parameter_schema`, approval policy) vs. a hybrid that keeps structured metadata in Lakebase
  while instruction content is UC-Volume-governed.

## 14. Implementation Status (living)

- **Foundations.**
  - Tool governance metadata on `McpTool` + `@tool`: `side_effect_class`
    (`read|app_write|data_grant|infra|membership|notify|destructive`), `is_mutating`,
    `policy_ref` (`backend/app/tools/mcp.py`). All tools classified.
  - Shared `ToolExecutor` (`backend/app/tools/tool_executor.py`): inject identity →
    Pydantic-validate → OPA pre-flight (mutating) → idempotency replay → execute → audit fact.
  - `runner.py` and `mcp_server.py` both route through it (identity injection centralized; the
    `/mcp` path does not bypass governance).
  - OPA package `data.agent.tools` (`backend/policies/agent_tools.rego`) →
    `{allow, requires_approval, approval_type, reason}`. The agent-tool OPA policy is **enforced
    in deployed envs** (`databricks.yml` var `agent_tool_opa_enforce` defaults true; code default
    stays shadow so local/CI runs without a policy server don't fail closed), with a loud startup
    warning whenever mutating-tool OPA is in shadow. `agent_tools.rego` carves out
    `execute_workflow` (the entry tool) from approval-gating so enforce mode can't deadlock
    initiation — real infra/data approvals fire in-graph.
- **Durable engine.**
  - LangGraph + checkpointer (`langgraph`, `langgraph-checkpoint-sqlite/postgres`).
  - Checkpointer factory (`backend/app/workflows/checkpointer.py`): AsyncSqliteSaver (SQLite) /
    AsyncPostgresSaver (Lakebase, or the bundled local Postgres `./dev.sh` runs), thread = `request.id`.
  - `DurableWorkflowExecutor` (`backend/app/workflows/executor.py`) + graph registry
    (`backend/app/workflows/graphs/`). Every graph is generated from the declarative spec catalog
    with native `interrupt()` HITL; provisioning runs through the `ToolExecutor`. The poller
    (`_process_request_state_machine`) advances these graphs and resumes gates from
    approval/event facts (`approval_received`/`training_completed`/`pr_merged`/`request_rejected`);
    only `request.status` is synced for the UI.
  - Verified end-to-end: fresh run pauses at approval interrupt; idle tick makes no progress;
    **crash-resume** (new executor instance) resumes from the checkpoint and grants exactly once;
    rejection path terminates.
- **Workflows as data.**
  - Declarative `WorkflowSpec` (gates + steps) → generic `build_spec_graph`
    (`app/workflows/spec.py`). All registered request types are data-defined `graph_spec`s,
    bundled as one JSON file per workflow under `app/workflows/graphs/catalog/*.json` and loaded
    by `specs.py::_load_catalog()`. A request's `type` is a free string validated at creation and
    at agent submission against `WorkflowService.known_request_types()` — a new workflow requires
    **no enum entry, no `specs.py` edit, and no redeploy**. `requires_training` is derived from
    whether the effective spec has a `training` gate.
  - A safe JSON **expression mini-language** (`app/workflows/expr.py`, no `eval`/`exec`) powers
    `args`/`auto_approve`/`for_each`/`item_args`; a **tool registry**
    (`app/workflows/tool_registry.py`) resolves a step's tool by name; `spec_from_dict` +
    `validate_spec_dict` (`app/workflows/spec_loader.py`) compile a serializable spec into the
    runtime `WorkflowSpec`. A step can lift resolved approvers into context (`writes_context`)
    for a gate's `approvers_from` expression; `preview_feature_request` does this to route to the
    workspace or account preview approvers. A gate can instead declare an `approver` source: a
    fixed `group`, the data's `approver_group_tag`, or `access_rule_type`, the approver group set
    per type of access rule, which `rbac_access_change` uses. A stage's `renamed_from` lists its
    former names, so a request checkpointed under one still resumes. `for_each` fans a step out
    over a list.
  - **The rejection path.** Every gate's refusal edge (and a nested workflow's rejection) routes to
    one terminal node that records `request_rejected` and ends the graph — a denial can never rejoin
    `stages`. Two things hang off it: the platform **always tells the requester**, with the
    approver's note, from `app/services/rejection_notice.py` (copy + on/off under Admin → Settings →
    Notifications, "Rejection emails"; sent outside the `ToolExecutor` on purpose, since a notice OPA could
    deny would mean the platform can't say it said no); and a spec may declare **`on_reject`**, an
    ordered list of steps that run before that node for workflow-specific handling (a tailored
    message, closing a ticket, releasing a reservation). `on_reject` steps differ from `stages` steps
    in two deliberate ways: they attest **no approvals** (a gate just refused, so inheriting the
    preceding gates would tell the policy layer something untrue — declaring `approvals` there is a
    validation error), and a failure among them is logged and skipped rather than raised, so a broken
    cleanup step can't re-file a DENIED request as FAILED. The gate mirrors `rejection_reason` and
    `rejected_gate` into `context` so those steps can quote or branch on the decision.
  - Provider operations are wrapped as mutating tools (`app/workflows/tools/`): `record_access_change`,
    `terraform_plan/apply`, `create_uc_object`, `create_service_principal`, `github_*`,
    `add_group_membership`, `send_notification`, `sentinel_*`, `run_notebook_job`,
    `update_allowlist`, `execute_report` — each tagged with a
    `side_effect_class`, all executed through the `ToolExecutor` (kept out of `app/tools/` so they
    aren't chat-exposed pre-capability-scoping).
  - **Step reports.** A step whose tool result carries `report_markdown` (+ optional
    `report_title`) gets a `step_report` fact written by the generic step node, independent of
    `success_fact`; `GET /approvals` returns the newest report per step as `reports`, and the
    approval card renders them through the sanitizing markdown renderer. Tools that quote
    untrusted content must neutralize it themselves (see `safe_text` in
    `app/services/app_code_review/report.py`): the renderer blocks script, not persuasive links.
  - **App code review** (`review_databricks_app_code`, read-only; logic in
    `app/services/app_code_review/`). Pins a commit, reads its tarball in memory (never executed,
    never on disk), runs a deterministic pre-scan (data-access identity: OBO vs. service
    principal; committed secrets; exception leads), then an LLM reviewer with read-only
    list/read/grep tools over the snapshot submits a structured verdict. A **coverage gate** holds
    the submit back until the model has seen every file that bears on the decision (a submit batched
    with reads, whose results it hasn't seen, is refused too); unread files at the budget's end lower
    confidence and are listed in the report. The pre-scan is a
    **floor**: the verdict and identity are the more severe of the two, so repository text can
    push the model toward escalation but never below the code's findings. A model failure
    (including an AI Gateway guardrail refusal, which a hostile repo can provoke) degrades to a
    pre-scan-only report marked *Manual review needed* and never Compliant, instead of failing
    the step. The instructions travel in the user turn: gateway guardrails refused them as a
    system message. The rubric is
    admin-editable; the output contract and untrusted-content rules are fixed in code.
- **Workflow authoring.** `WorkflowModel` (`app/db/workflow.py`) holds key/name/goal/instructions
  + guardrail metadata (allowed_tools, policy_ref, params_schema, request_type) + draft/publish +
  version. `WorkflowService` does CRUD + publish + idempotent seed. `/api/v1/workflows`
  (admin-gated) + the React **Workflows** authoring page (`src/pages/admin/Workflows.tsx`). The
  agent reads **published workflows from the DB** live:
  `prompts._get_cached_capabilities_section()` and `get_workflow_instructions` query the DB
  (filesystem fallback).
- **Visual workflow editor.** A reactflow **studio** in the Workflows admin
  (`src/components/admin/Workflow*.tsx`) authors `graph_spec` with no code: a 3-pane layout
  (drag-to-reorder stage list │ live canvas │ stage inspector), friendly forms for gates (approver
  + auto-approve condition builder) and steps (tool picker from `meta/tools`, approvals,
  expression-aware args editor with a raw-JSON escape hatch), and an unsaved-changes guard.
  `src/lib/workflowSpec.ts` translates the `$`-expression language to/from the friendly models.
- **Author lifecycle: test → ship safely.** A **dry-run** (`POST /workflows/test-spec` →
  `app/workflows/dry_run.py`) compiles a *draft* spec and walks it against a sample request —
  evaluating the same expressions the executor would, **running no tools and writing nothing** —
  to project which gates auto-approve and the exact args each step receives. Publishing goes
  through a **blast-radius confirmation** (gates/steps/mutating-actions, external-MCP steps,
  missing-request-type warning) that validates before the workflow goes live.
- **Evaluator (advisory safety + completeness scoring).** `POST /workflows/evaluate-spec` →
  `app/workflows/evaluator.py::evaluate_spec` returns a deterministic, side-effect-free report:
  a **risk score** 0–100 (higher = riskier; tiers low/medium/high/critical) driven by each
  mutating step's `side_effect_class` blast radius, whether risky mutations sit behind a human
  approval gate, fan-out, and gates that auto-approve unconditionally; a **quality score** 0–100
  (higher = better; poor/fair/good/excellent) driven by structural validity, the same
  `lint_step_tool_args`/`lint_subworkflow_refs` lints, and reliability gaps (missing `success_fact`,
  a `data_owner` gate with no approver source, no actionable stage); and **findings**
  (`severity`, `category`, `message`, `stage`, `fix`). It reuses `validate_spec_dict` + the tool
  registry — it runs no tool, calls no LLM, and is **advisory only (never blocks publish)**. Surfaced
  in the editor via an **Evaluate** button (`WorkflowEvaluationModal`) and to the authoring assistant
  via the read-only `evaluate_workflow_spec` tool; the LLM "is this safe/complete?" reasoning lives
  in the assistant, which calls the evaluator for the hard numbers and explains/proposes fixes.
- **Versioning + env promotion.** Each publish writes an immutable snapshot to `workflow_versions`
  (`WorkflowVersionModel`); `GET /workflows/{id}/versions` + `POST /workflows/{id}/rollback` give
  history and one-click restore (as a *draft* for review). Portable **export/import**
  (`GET /workflows/export/bundle`, `POST /workflows/import/bundle`, format `selfservice.workflows/v1`,
  keyed by `key`) supports the **dev → staging → prod** flow: export from one env, import into the
  next as **drafts**, dry-run, then publish.
- **Live graph run visualization.** `GET /api/v1/requests/{id}/graph`
  (`app/workflows/render.py::live_graph`) returns the request's authored `graph_spec` plus
  per-node live status (`done`/`current`/`pending`/`rejected`), derived from the same fact log +
  status the timeline uses (published DB spec preferred, then code catalog, then a synthesized
  shape). The request-detail modal has a **Workflow** tab (`src/components/RequestGraphView.tsx`)
  that renders the graph with run-state rings/badges and polls until terminal.
- **Eval harness.** The harness captures a **golden transcript** per graph (ordered tool calls +
  mutating count + gates + final status) to `app/workflows/golden_transcripts.json`; the default
  run compares against it and fails on drift (`--capture` to refresh after intended changes). A
  `--sandbox` mode runs against real providers in a throwaway workspace (not for CI). Publish has a
  **side-effect-free behavioral gate** (`_behavioral_publish_gate` → dry-run projection) that
  compiles the spec and resolves every tool by name before a workflow goes live.
- **Databricks best practices.**
  - **AI Gateway routing**: `AgentLLMClient` calls only `settings.AI_GATEWAY_ENDPOINT` (the
    retired direct serving endpoint is gone), so model routing / A-B split, rate + cost limits, and INPUT
    guardrails live in the gateway (config, not code). Output guardrails intentionally omitted to
    keep SSE token streaming always-on (`databricks.yml` var `ai_gateway_endpoint`).
  - **Native MLflow `ResponsesAgent`** (`app/agents/responses_agent.py`): `SelfServiceResponsesAgent`
    wraps the governed `AgentRunner` and implements `predict` / `predict_stream` over the OpenAI
    Responses contract (text deltas + `function_call`/`function_call_output`/reasoning items,
    `trace_id` in `custom_outputs`). The in-app SSE protocol is retained as the richer transport;
    the ResponsesAgent is the deployable/Playground surface over the *same* loop.
  - **MLflow tracing** (`app/agents/tracing.py`): one trace per turn (root `agent_turn` AGENT
    span) with child `llm_call_*` and `tool:*` spans; `trace_id` surfaced on the terminal SSE
    `done` event. Dependency-tolerant no-op when disabled.
  - **Observability**: `POST /api/v1/agent/feedback` attaches human feedback to a turn's
    `trace_id` (`mlflow.log_feedback`); scheduled `agent_quality_judge` job
    (`app/jobs/llm_judge.py` + `databricks.yml`) scores recent traces with an LLM judge. Inference
    tables configured on the gateway/serving endpoint.
  - **ResponsesAgent deployment**: `app/agents/agent_entry.py` is the MLflow models-from-code
    entry; `scripts/register_responses_agent.py` logs + registers it to Unity Catalog and (with
    `--deploy`) provisions a Model Serving endpoint via `databricks-agents`. Startup logs the
    active governance posture, the AI Gateway model (or a warning that none is set), and tracing state.
- **Vendor-neutral identity.** A pluggable `IdentityGroupProvider` (`app/providers/identity/`)
  with `noop` (default), `rest` (SCIM/Entra/Okta/custom), and `lmws` backends chosen by
  `settings.IDENTITY_PROVIDER`. `add_group_membership` + the generic `group_lookup`/`member_lookup`
  tools route through it. Access/approver group names come from configurable UC tag keys
  (`ACCESS_GROUP_TAG_KEY`/`APPROVER_GROUP_TAG_KEY`).
- **Agent-driven workflow authoring.** The same unified agent can co-author no-code workflows for
  admins. The tools (`app/tools/authoring/workflow_authoring.py`), gated with
  `required_role="Governance Admin"`, wrap the same `WorkflowService` / `spec_loader` / `dry_run` /
  `evaluator` / publish gate the visual editor uses: `list_workflow_building_blocks`, `get_workflow`,
  `search_similar_workflows`, `validate_workflow_spec`, `preview_workflow_spec` (dry-run),
  `evaluate_workflow_spec` (advisory risk/quality), `save_workflow_draft` (`app_write`),
  and `publish_workflow` (`app_write`, runs the full pre-publish gate + version snapshot). A
  conditional **prompt section** (`_get_authoring_section`) appears only when the user holds the
  authoring tools, instructing the agent to start from `list_workflow_building_blocks`, then
  validate → preview → evaluate → save draft → publish only on explicit confirmation. The mutating
  tools route through the governed `ToolExecutor` (audited).
- **Authoring source of truth is `list_workflow_building_blocks`.** The agent learns the real step
  tools (with exact arg names), gate types, stage kinds (including `subworkflow` for compound
  workflows), spec shape, and expression operators from that live tool — always in sync with the
  code. The legacy seeded "Authoring Workflows — Guide" Context Catalog document was removed (it
  drifted from the spec model and the shared `search_context_catalog` tool could surface this
  admin-only doc to the main self-service agent); `app/services/authoring_guide.py` now only
  cleans up that doc on startup (idempotent).
- **Training LMS (admin-authored tracks + UC-Volume media + consumption).** The Training page is
  no longer driven by a static `training.json`; tracks/courses live in the DB and media bytes live
  on a Unity Catalog Volume (never in the DB), modeled on the Context Catalog precedent.
  - **Schema** (`app/db/training.py`): `TrainingTrackModel` → `TrainingCourseModel` →
    `TrainingMediaModel` (metadata + UC Volume `storage_path`) and `TrainingConsumptionModel`
    (per-learner, per-media progress). `TrainingCompletionModel` is retained as the Academy-CSV
    authority for course-code-pinned `training` gates, now tagged with `source` (`academy` |
    `in_app`).
  - **Storage** (`app/providers/training/storage.py`): `TrainingMediaStorage` writes/reads media
    via the Databricks Files API when `TRAINING_VOLUME_PATH` is set, with a local-dir fallback for
    dev. Reads are **Range-aware** so the learner UI can seek within a video; the API streams via
    `GET /training/media/{id}/stream` (206 Partial Content).
  - **Service** (`app/services/training_service.py`): CRUD for tracks/courses/media, playback
    heartbeat recording, and the consumption→completion rule — watching every video in a course
    past `TRAINING_COMPLETION_THRESHOLD` writes a `TrainingCompletionModel` (`source="in_app"`) so
    **in-app consumption satisfies the same workflow training gates** as an Academy completion.
    Also per-course consumption analytics.
  - **Academy catalog** (`app/providers/training/academy.py`, `app/services/training_catalog.py`):
    Databricks Academy runs on Docebo, whose public `GET <academy>/learn/v1/courses` returns the
    whole catalog as JSON with no login. A sync (poller, `TRAINING_ACADEMY_SYNC_CRON`, plus once at
    boot while the table is empty; or "Sync Academy catalog") pages through it via `safe_fetch`
    (databricks.com only) into `training_catalog_courses`, retiring rows a successful sync no
    longer lists. A course with `academy_course_id` follows its catalog row: each sync refreshes
    its code, link, type and duration (and title, unless an admin edited it), and moves it to the
    newest active version of the same course when Academy retires the old one. Course codes are
    compared by **stem** (the acronym left after dropping audience, delivery, language and
    version tokens: `ACAD-CUST-SLP-DINLC-EN-v3` → `DINLC`), so training gates and the Training
    page accept a completion of any version or delivery of the required course. Unlinked courses
    get link suggestions (same code, same stem, or a close title) that an admin accepts.
  - **API/UI**: `/api/v1/training` gains admin CRUD + media upload + Range stream + `/consumption`
    + `/catalog/{sync,status,academy,suggestions}` + `/courses/{id}/academy-link` +
    `/analytics/consumption` (writes gated to Platform/Governance Admin). The
    learner `Training.tsx` plays videos with a native HTML5 player that posts progress heartbeats;
    the admin **Training Studio** (`src/pages/admin/TrainingAdmin.tsx`, `/build/training`, gated by
    the `training_admin` feature flag/ui tab) manages tracks/courses/media, Academy linking and sync, the
    consumption dashboard, and the legacy Academy CSV upload. A one-time idempotent seeder
    (`app/services/training_seed.py`) migrates the legacy `training.json` into DB rows on first
    boot.
- **Agent Skills (OBO `SKILL.md` folders — load-only here; authored in the Command Center).** A
  *skill* is a folder with a `SKILL.md` (YAML frontmatter `name` + `description`, then markdown
  instructions) the agent can load on demand. **Authoring has moved out of this app** into the
  Command Center's *Agent Studio* (single-file markdown skills written to UC Volumes); this app now
  only **loads** skills at run time. The `/skills` page, the writable API, and the `save_skill`/
  `delete_skill` tools were removed.
  - **Storage is fully OBO** (`app/providers/skills/client.py` → `SkillsProvider`): every call
    builds a user-scoped `WorkspaceClient(token=<forwarded OBO token>)`, so Unity Catalog / the
    Workspace ACLs decide what each user can see — we never re-implement permission checks.
    Two scopes: **personal** skills live in the user's Workspace folder
    (`/Workspace/Users/<email>/.skills/<slug>/SKILL.md`, read via the Workspace API with `RAW`
    format), and **shared** skills live in any `.skills` directory on a UC Volume the user can read
    (read via the Files API). Shared skills are discovered by a **bounded** OBO walk of catalogs →
    schemas → volumes (caps + optional allowlist via `SKILLS_SCAN_*` settings); the walk is
    best-effort and degrades silently on permission errors. (The `SkillsProvider` retains write
    methods, but no API/tool calls them in this app.)
  - **API** (`/api/v1/skills`, gated by the `skills` feature flag): read-only — `GET /` (list) and
    `GET /{id}` (read). `{id}` is an opaque URL-safe encoding of `store|dir_path`. The OBO token is
    read from `request.state.token`.
  - **Agent tools** (`app/tools/skills/skill_authoring.py`, `skills` feature flag, OBO via injected
    `_obo_token`/`_user_email`): `list_skills` and `get_skill` (read-only). They need **no special
    role** — they only ever surface the caller's own scope. A conditional prompt block
    (`_get_skills_section` in `app/agents/prompts.py`) appears whenever the load tools are present
    and guides the agent to discover (`list_skills`) and load (`get_skill`) a matching skill, then
    follow its instructions.
- **Remaining:** pooled Postgres checkpointer; wire the SSE `trace_id` into the chat-UI feedback
  control; end-to-end validation of the ResponsesAgent registration + `--sandbox` harness against
  a live workspace (both require workspace credentials).

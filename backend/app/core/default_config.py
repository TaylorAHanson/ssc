"""In-code application configuration defaults.

This module is the single source of truth for the app's structured, non-secret
configuration that used to live in ``configuration.yaml``. Scalar defaults
(brand name/colors, governance recipients, web-search limits) are surfaced as
``Settings`` attributes in ``config.py``; this dict backs the richer, tree-shaped
config that consumers read as live dicts: feature flags, navigation tabs, the
agent tool registry, the Community Links catalog, the site banner, embedded
apps, and per-environment service-principal coordinates.

Layering (lowest precedence first):
  1. These defaults.
  2. Environment variables / databricks.yml (for the scalar ``Settings`` fields).
  3. Database overrides applied at startup by ``settings_store.load_overrides``
     (what an Application Admin edits live under Admin -> Settings).

``config.py`` deep-copies this dict into the process-wide ``_yaml_config`` so the
settings store can mutate the live copy in place without touching these
pristine defaults. Infrastructure/secret wiring (secret scopes, hosts, warehouse
ids, crons) is intentionally NOT here — that stays in databricks.yml.
"""
from __future__ import annotations

from typing import Any, Dict


DEFAULT_CONFIG: Dict[str, Any] = {
    # -------------------------------------------------------------------
    # The workspaces the app works in (OmniGuard, preview features, workspace
    # checks) and the named service principal each one signs in as. Edited live
    # under Admin -> Settings -> Service Principals -> Workspaces, picked from the
    # cached account workspace list. Each entry:
    #   {name, host, environment, type, service_principal, workspace_id}
    # A blank service_principal uses the app's own SP (settings.DATABRICKS_*).
    # Which of them OmniGuard scans is settings.SENTINEL_MONITORED_WORKSPACES.
    # Replaces the retired "target_workspaces" list, whose rows carried their SP
    # key names inline; settings_store migrates a saved one at startup.
    # -------------------------------------------------------------------
    "workspace_service_principals": [],

    # -------------------------------------------------------------------
    # Named service principals (Admin -> Settings -> Service Principals).
    # One list of the SPs this installation uses, so a feature can pick an SP
    # by name instead of holding its own key names. Credentials live in the
    # install-wide secret scope (TARGET_WORKSPACE_SP_SECRET_SCOPE).
    # Each entry: {name, client_id_key, client_secret_key, purpose}.
    # Used by Access Rules exports (rbac.export_service_principal) and by each
    # workspace in workspace_service_principals.
    # -------------------------------------------------------------------
    "service_principals": [],

    # -------------------------------------------------------------------
    # Branding. Scalar mirror lives in Settings.BRAND_*; these are the
    # defaults an unbranded deploy renders (env vars / DB overrides win).
    # -------------------------------------------------------------------
    "branding": {
        "name": "Self-Service Hub",
        "logo_url": "",
        # Where the sidebar puts the logo relative to the brand name:
        # "above" (stacked, suits wide wordmarks) or "left" (inline, suits
        # square icons).
        "logo_position": "above",
        # Accent blue aligned with the companion Command Center app's tokens.
        "primary_color": "#007BFF",
        "secondary_color": "#001E3C",
        "nav_color": "#001E3C",
        "info_color": "#007BFF",
        "alert_color": "#D32F2F",
    },

    # -------------------------------------------------------------------
    # Community Links page. Each link is a compact one-line string:
    # "Title | URL | icon | description" (Title + URL required).
    # -------------------------------------------------------------------
    "community_links": {
        "enabled": True,
        "categories": [
            {
                "name": "Documentation & Knowledge",
                "icon": "BookOpen",
                "links": [
                    "Confluence | https://databricks.atlassian.net | FileText | Internal docs, wikis, and knowledge base",
                    "Databricks Documentation | https://docs.databricks.com | BookOpen | Official Databricks docs and guides",
                ],
            },
            {
                "name": "Training & Learning",
                "icon": "GraduationCap",
                "links": [
                    "Databricks Academy | https://www.databricks.com/learn/training/home | GraduationCap | Courses, certifications, and learning",
                ],
            },
            {
                "name": "Development & Code",
                "icon": "Code",
                "links": [
                    "GitHub | https://github.com/example | Code | Source code repositories and version control",
                    "Jenkins | https://jenkins.example.com | Settings | CI/CD pipeline management and automation",
                ],
            },
            {
                "name": "Monitoring & Observability",
                "icon": "Eye",
                "links": [
                    "Datadog UI | https://datadog.example.com | Activity | App performance monitoring and observability",
                    "Acceldata UI | https://acceldata.example.com | BarChart | Data observability and quality monitoring",
                    "Finout UI | https://finout.example.com | DollarSign | Cloud cost management and optimization",
                ],
            },
        ],
    },

    # Other web apps in the sidebar. Each entry opens embedded in an iframe at
    # /embedded/<id>, or with open_as: link in a new tab. Empty = none.
    "embedded_apps": [],

    # External deep links surfaced in-app.
    "links": {
        # Account-level Genie One, shown as "Talk to Your Data" in the sidebar and where the
        # agent sends data-analysis questions. Blank hides the link.
        "genie_one_url": "",
        # Whether the chat's "Ask in Genie One" link pre-fills the agent's suggested
        # question (Genie One's undocumented `q` parameter). Off shows Copy only.
        "genie_one_prefill": True,
        # Which workspace's own Genie One that link opens (account-level Genie One has no
        # pre-fill address). The first of these the user can use, by name; else any
        # production workspace they can use; else no link, only Copy.
        "genie_one_ask_workspaces": ["enterprise-ws-prd"],
        # Command Center app address for the Discover "Create widget in Command
        # Center" button (features.command_center_widgets). Blank falls back to
        # the embedded app with id "command_center"; no address hides the button.
        "command_center_url": "",
    },

    "logging": {
        # The browser reports page views and its own errors to the server log, tagged
        # with the user and their app roles. Nothing goes to an outside service.
        "client_events": True,
    },

    # Who to contact for day-to-day help. Blank by default; an Application Admin sets it
    # under Admin -> Settings -> Links & Embedded Apps. Shown in Discover (Team &
    # Support) and given to the assistant so it can answer "who do I contact?".
    "support": {
        "name": "",
        "email": "",
        # Hours, channel or anything else worth knowing (e.g. "Weekdays 8-5 MT; or #data-help").
        "notes": "",
    },

    # Site-wide banner. Deploy-time defaults; an Application Admin edits these live
    # under Admin -> Settings -> Appearance (persisted as DB overrides).
    "banner": {
        "active": False,
        # info (blue), warning (yellow), alert (red), success (green).
        "type": "info",
        "message": "",
    },

    # -------------------------------------------------------------------
    # Feature flags. Each turns an entire capability (its UI, API, and tools)
    # on or off. Editable live under Admin -> Settings -> Features & Navigation,
    # where settings_store.CAPABILITIES pairs each flag with the sidebar tabs it
    # owns (a tab is hidden while its capability's flag is off).
    # -------------------------------------------------------------------
    "features": {
        "core": True,
        "governance": True,
        "data_discovery": True,
        "calendar": True,
        # OmniGuard: gates the SCHEDULED scan in the background poller
        # (ENFORCEMENT_SENTINEL_CRON) and the OmniGuard page. For manual runs
        # only, leave this on and blank the cron.
        "sentinel": True,
        "run_sql": True,
        "context_catalog": True,
        "workflow_authoring": True,
        "onboarding_suggestions": True,
        # Clickable next-step replies under the agent's latest message. Off
        # also drops the instruction from the agent prompt.
        "next_step_suggestions": True,
        # Pinned Items / Data Products / Datasets rails under the chat on the
        # home (new chat) page. Discover is unaffected.
        "home_data_catalog": True,
        # Eagerly tells the agent who the caller is (roles, open requests,
        # pending approvals, group memberships) so it stops asking.
        "user_context": True,
        "web_search": True,
        "feedback": True,
        "tool_registry": True,
        "training_admin": True,
        "skills": True,
        # Preview Features tracker: the daily preview sync and its page.
        "preview_features": True,
        # Access Rules: the group-to-securable ledger, its scheduled CSV export,
        # the rbac_access_change workflow and the Access Rules page.
        "rbac": True,
        # Metadata Manager (ADR-0006): desired tags and descriptions in Lakebase,
        # the reconciler, the /metadata API and its agent and MCP tools.
        "metadata_v2": True,
        # Metadata Manager self-test (Sync & admin): a Super Admin-only button that checks
        # this deployment's scope, grants and blast radius, then writes, verifies and drops
        # a scratch table. Off by default; turn it on in the deployment you're validating.
        "metadata_self_test": False,
        # Verbose landing header (brand title and greeting). False = clean,
        # minimal landing page.
        "enhanced_landing_page": False,
        # Discover's "Create widget in Command Center" handoff. Off by default;
        # also needs a Command Center address (links.command_center_url).
        "command_center_widgets": False,
    },

    # Navigation tab visibility. Hiding a tab only removes it from the menu; it
    # does not disable the underlying capability (use features for that). A tab
    # owned by a capability whose feature flag is off is also hidden.
    "ui": {
        "tabs": {
            "home": True,
            "data_discovery": True,
            "workspaces": True,
            "my_requests": True,
            "pending_approvals": True,
            "training": True,
            "event_calendar": True,
            "templates_assets": False,
            "community_links": True,
            "guide": True,
            "admin": True,
            "analytics": True,
            "reports": False,
            "certification": True,
            "odps": True,
            "allowlist": True,
            "sentinel": True,
            "tag_management": True,
            "context_catalog": True,
            "workflows": True,
            "tool_registry": True,
            "feedback": True,
            "training_admin": True,
            "preview_features": True,
            "access_rules": True,
        },
    },

    # -------------------------------------------------------------------
    # Agent tool registry. A tool entry is a bare bool or a nested dict with an
    # explicit ``enabled`` key. Gated further by their owning feature flag.
    # -------------------------------------------------------------------
    "tools": {
        "check_allowlist_status": True,
        "check_github_repo": True,
        "check_github_user": True,
        "request_github_access": True,
        "does_service_principal_exist": True,
        "get_workflow_instructions": True,
        "evaluate_policy": True,
        # OmniGuard: explain a violation notice to its owner, and look up what a
        # governance policy requires (read-only; the policy text comes from the
        # shipped .rego files).
        "explain_policy_violation": True,
        "get_governance_policy": True,
        "execute_workflow": True,
        "browse_unity_catalog": True,
        "search_data_assets": True,
        "get_credential_list": True,
        "check_workspace_path": True,
        "get_target_workspaces": True,
        # Preview Features: explain a preview and its per-workspace status before a request.
        "find_preview_features": True,
        # Access Rules: who holds what in the ledger, and a dry run of a change
        # before an rbac_access_change request.
        "find_access": True,
        "preview_access_change": True,
        # Metadata Manager: search and read desired tags and descriptions, then
        # preview and submit a change (also published over MCP).
        "search_metadata": True,
        "get_metadata": True,
        "preview_metadata_change": True,
        "submit_metadata_change": True,
        # SDK "ping" of target workspaces to prove cross-VPC reachability.
        "ping_workspaces": False,
        "ping_url": True,
        "list_github_templates": True,
        "list_github_teams": True,
        "list_workspaces": True,
        "search_events": True,
        "search_requests": True,
        # Run before every workflow submission; execute_workflow repeats it as a gate.
        "check_duplicate_requests": True,
        "group_lookup": True,
        "member_lookup": True,
        # Application/Ops Admin diagnostics for the N2K-aware LMWS membership endpoints.
        # The LMWS secret scope and the gateway network path only exist in the
        # app runtime, so these tools are the only way to exercise the endpoints
        # — hence enabled. The add probe is admin-only and defaults to dry_run.
        "check_resource_access": True,
        "search_user_entitlements": True,
        # Reads the caller's own cached profile. A summary is already injected
        # into the prompt; this is the agent's escape hatch for a truncated list
        # or a forced refresh.
        "get_user_context": True,
        "check_provisioning_status": True,
        "find_owner": True,
        "check_training_status": True,
        # Training and community links; offered only while those pages are on.
        "get_learning_resources": True,
        "list_skills": True,
        "get_skill": True,
        "search_context_catalog": True,
        "get_context_document": True,
        "search_databricks_docs": True,
        "submit_feedback": True,
        "render_chart": True,
        "run_sql": True,
        # "Can I read it?" as the user, answered as granted / denied / not found.
        "check_my_access": True,
        "draft_odcs_contract": True,
        "draft_odps_document": True,
        "list_workflow_building_blocks": True,
        "search_similar_workflows": True,
        "research_workflow_context": True,
        "get_workflow": True,
        "validate_workflow_spec": True,
        "preview_workflow_spec": True,
        "evaluate_workflow_spec": True,
        "save_workflow_draft": True,
        "save_workflow_tests": True,
        "list_workflow_tests": True,
        "run_workflow_tests": True,
        "publish_workflow": True,
    },

    # Governance notification recipients (mirrored to Settings.GOVERNANCE_EMAIL_GROUP).
    "notifications": {
        "governance_email_group": "data-governance@example.com",
        # The rejection notice. A workflow's rejection path is terminal — it
        # records the fact and ends — so without this the requester is never told
        # their request was denied, or why. On by default for that reason.
        # Templates use the same {{token}} convention as workflow instructions;
        # app/services/rejection_notice.py owns the token list.
        "rejection_notify_requester": True,
        "rejection_notify_subject": "Your request was not approved: {{request_title}}",
        "rejection_notify_body": (
            "<p>Your request <strong>{{request_title}}</strong> was reviewed and "
            "not approved.</p>"
            "<p><strong>Reason:</strong> {{reason}}</p>"
            "<p><strong>Reviewed by:</strong> {{rejected_by}}</p>"
            "<p style=\"color:#64748b;font-size:12px;\">Request {{request_id}} "
            "&middot; {{brand_name}}</p>"
        ),
        # The notice OmniGuard emails a resource's owner after it acts on the
        # resource (stops an app, revokes its access). One template for every
        # kind of action: {{what_happened}} and {{next_steps}} carry the
        # per-action wording. {{#token}}...{{/token}} drops out when the token is
        # empty. app/services/omniguard_notice.py owns the token list.
        "omniguard_notice_subject": "[Governance Alert] {{resource_type}} '{{resource_name}}' {{action_title}}",
        "omniguard_notice_body": (
            "<p>Hello,</p>\n"
            "<p>{{what_happened}}</p>\n"
            "<p><strong>Reason:</strong> {{reason}}</p>\n"
            "{{next_steps}}\n"
            "{{#chat_link}}<p><strong>Not sure why this happened?</strong> "
            "<a href=\"{{chat_link}}\">Ask the {{brand_name}} assistant about this notice</a>. "
            "It will explain the policy behind it, what it found on your {{resource_kind}}, "
            "and your options, including how to request an exception.</p>{{/chat_link}}\n"
            "{{#contact}}<p>Prefer to talk to someone? Contact {{contact}}.</p>{{/contact}}\n"
            "<p>Thank you,</p>\n"
            "<p>OmniGuard</p>\n"
            "<p style=\"color:#64748b;font-size:12px;\">{{why_you}} Notice {{notice_id}}.</p>"
        ),
    },

    # The review_databricks_app_code workflow tool (app/services/app_code_review).
    # ``rubric`` is the reviewer's judgment guidance and is safe to reword; the
    # output format and the "repo content is untrusted" rules are fixed in code
    # so an edit here can't break the report or open a prompt-injection hole.
    # The limits keep a review bounded: a Databricks App is small, so hitting
    # them usually means vendored dependencies or build output were committed.
    "app_code_review": {
        # Adapted from the security team's manual review prompt. The
        # Terminology block is where an installation names its own platform,
        # exception process and data classes (e.g. EDH / ISRP / Red CCI).
        "rubric": (
            "You are the security reviewer for Databricks Apps asking for production "
            "approval. Assess the app's source against the controls below and decide "
            "whether it qualifies for streamlined approval or needs a security "
            "exception.\n\n"
            "Terminology (edit to match your organization):\n"
            "- Approved platform: the organization's approved Databricks workspaces, "
            "template repository, CI/CD framework and deployment pipelines.\n"
            "- Approved integrations: none listed, so every external service is new. "
            "(List the services apps may already use, e.g. the organization's GitHub.)\n"
            "- Security exception: the organization's exception / new security review "
            "process.\n"
            "- Restricted data: the organization's most sensitive data classification.\n\n"
            "How to review. Work through every step on the app's runtime code; a step "
            "you couldn't finish lowers your confidence.\n"
            "1. Identity: from the app definition (app.yaml, databricks.yml resources) "
            "and every place a Databricks client, token or connection is created, "
            "decide whose identity each call runs as and what it reaches.\n"
            "2. Entry points: go through pre_scan.endpoints route by route, plus any "
            "scheduler, queue consumer or webhook. For each one that changes state or "
            "returns records by id, say who may call it. A guard that only identifies "
            "the caller authenticates; it doesn't authorize. A route that acts on a "
            "record by id needs an ownership or role check. Where the only control "
            "is who can reach the app, say so and name the app permission the admin "
            "must confirm (e.g. who has CAN_USE).\n"
            "3. Writes and outbound calls: for each write (database, files, commits or "
            "pull requests, other systems' APIs) and each outbound call, trace request "
            "input from the route to the write. Who can trigger it, and is the input "
            "validated first (types, allowlists, path segments, SQL parameters, "
            "commands)?\n"
            "4. Credentials: where each credential comes from, what it may do (OAuth "
            "scopes, token permissions) and how long it lives. A static long-lived "
            "token where a scoped or short-lived one would do is a condition.\n"
            "5. Delivery: read the repo's CI/CD configuration (e.g. .github/workflows, "
            "databricks.yml targets). Security checks that are disabled or skipped are "
            "a secure_sdlc gap.\n"
            "The code is the evidence. Docs, ADRs and notes describe intent: read them "
            "only when the code leaves a question open. Tests, fixtures and example "
            "code don't run as the app.\n\n"
            "Required controls. Report every one in applicable_controls as met (the "
            "code shows it), gap (the code shows it missing or violated), confirm "
            "(can't be seen in code, so the admin must check it), or not_applicable.\n"
            "1. platform: deployed only in the approved platform, with separate dev, "
            "test and production. Usually confirm, unless the repo contradicts it "
            "(e.g. a hardcoded production host, or manual deploy scripts).\n"
            "2. data_governance: uses Unity Catalog-governed data and preserves "
            "existing row/column security, masking, ABAC and authorization. Never "
            "relies only on client-side security logic and never bypasses Unity "
            "Catalog (e.g. reading storage paths directly, copying data out).\n"
            "3. identity: prefers on-behalf-of-user (OBO) authorization, so users get "
            "no access beyond their own permissions. A service principal is only for "
            "activity no user initiated, and must be unique to the app, least-"
            "privileged and scoped to specific schemas/tables. Most apps also create "
            "a default WorkspaceClient() (the app's service principal) for their own "
            "resources: the app's Lakebase database for app state (sessions, "
            "preferences, history), a model serving endpoint, the current user or "
            "workspace host. That is fine: note what it touches. It is service "
            "principal data access when it queries Unity Catalog data (warehouse "
            "SQL, tables, volumes, Genie), including Lakebase synced tables, which "
            "are copies of Unity Catalog data.\n"
            "4. network: outbound connections only to necessary destinations; no "
            "internet access unless justified.\n"
            "5. secrets: secrets come from a secret manager or Databricks secret "
            "scopes, never from source, notebooks, widgets or config files.\n"
            "6. secure_sdlc: input validation, parameterized SQL, safe error handling "
            "(no internals shown to users), minimal OAuth scopes. Peer review, SAST, "
            "secret/dependency scanning and controlled CI/CD are process controls: "
            "confirm, unless the repo's CI/CD configuration shows them disabled.\n"
            "7. logging: logs authentication, authorization failures, admin actions, "
            "data exports, service principal activity and application errors, in a "
            "form SIEM monitoring can use.\n"
            "8. file_uploads: only if the app accepts uploads: restricted file types, "
            "malware scanning, governed storage, activity logging, defined retention.\n\n"
            "Exception triggers (each is a blocker finding) when the code shows any of:\n"
            "- Public or internet-facing access, or broad outbound connectivity.\n"
            "- External SaaS integrations not in Approved integrations, external AI "
            "services, or customer-managed LLMs. Databricks-hosted model serving "
            "endpoints are not external.\n"
            "- Agentic write actions: an LLM that can change data or systems.\n"
            "- AI processing of restricted data, or exporting restricted data outside "
            "approved controls.\n"
            "- Service principal data access that bypasses OBO.\n"
            "- Write-back beyond the app's own state: e.g. commits or pull requests "
            "that change infrastructure, writes to Unity Catalog tables, other "
            "systems' write APIs. Also new file-handling patterns.\n"
            "- Hardcoded secrets (they must be removed and rotated before approval).\n"
            "- Any other material deviation from the controls above.\n\n"
            "Severity and recommendation:\n"
            "- blocker: an exception trigger. Any blocker means needs_discussion "
            "(Exception required).\n"
            "- concern: a code-visible gap fixable without an exception, e.g. a "
            "missing authorization check, SQL built by string concatenation, request "
            "input reaching a write unvalidated, logging gaps, broader than needed "
            "scopes or permissions. With no blocker, any concern means "
            "approve_with_notes (Compliant with conditions). Give each a concrete "
            "remediation.\n"
            "- minor: worth noting, doesn't change the outcome. Only minor findings "
            "means approve (Compliant).\n\n"
            "Weighting:\n"
            "- Identity and data governance decide most outcomes. An OBO-only app on "
            "governed data with minor issues is Compliant.\n"
            "- In an app that writes, who can trigger each write and whether its "
            "input is validated are the findings that matter most.\n"
            "- Missing app-level audit logging in a read-only OBO app is minor (the "
            "platform's audit logs record who accessed what). It is a concern when "
            "the app writes data, exports data, or performs admin actions.\n"
            "- confirm controls never lower the recommendation on their own; list "
            "them so the admin can check them.\n"
            "- Be pragmatic: these are small internal apps. Style, structure and "
            "minor robustness issues are minor findings, never escalations.\n"
            "- Data classification, and whether code was AI-generated or reviewed, "
            "can't be seen in code. If it matters to the outcome, name it as "
            "something to confirm instead of guessing.\n\n"
            "confidence: how likely your recommendation is right. Above 0.9 only when "
            "you finished every review step; lower it for each step you couldn't "
            "finish and for anything you took from docs rather than code.\n\n"
            "approval_path: one or two sentences for the admin: streamlined approval, "
            "approval once the listed conditions are fixed, or which exception is "
            "needed and why."
        ),
        # Cap on the gzipped archive download, the extracted text kept for the
        # reviewer, and any single file (larger files are skipped, not truncated).
        "max_archive_mb": 25,
        "max_total_kb": 3000,
        "max_file_kb": 200,
        # Reviewer tool-call rounds, and a wall-clock safety net, after which it
        # must submit with what it has read (unread files lower confidence).
        # Neither is a target: the verdict is held back until the files that
        # bear on the decision have been read. The poller heartbeats the
        # request's lock for as long as the step runs.
        "max_turns": 20,
        "time_limit_seconds": 900,
        # The reviewer's model. Blank = the agent's model and reasoning effort.
        # Worth setting separately: a chat model tuned for fast tool use (e.g.
        # gpt-5-6-luna, which needs reasoning off for tools) reviews shallowly.
        "model": "",
        "reasoning_effort": "",
    },

    # Duplicate-request check: the check_duplicate_requests tool and the gate in
    # execute_workflow. Open statuses count at any age; finished ones (completed,
    # rejected, failed) only within lookback_days of their last update. Rejected
    # and failed are left out by default, since resubmitting after either is the
    # normal next step.
    "duplicate_check": {
        "enabled": True,
        "lookback_days": 14,
        "statuses": [
            "pending",
            "manager_approval",
            "data_owner_approval",
            "training_pending",
            "manual_task_pending",
            "provisioning",
            "completed",
        ],
    },

    # Context Catalog Git sync (Admin -> Settings -> Context Catalog). Each
    # environment syncs with one branch; stage reads prod's branch with push
    # off, so it can never commit to it. "development" / "production" (local
    # dev and an unset ENVIRONMENT) are deliberately not aliases, so they stay
    # unmapped. The token is a secret: CONTEXT_CATALOG_GIT_TOKEN locally, else
    # the CONTEXT_CATALOG_GIT_TOKEN_SECRET_KEY secret (see databricks.yml).
    "context_catalog_git": {
        "enabled": False,
        "repo": "",
        "base_path": "context-catalog",
        "poll_cron": "*/15 * * * *",
        "direct_editing_enabled": True,
        "branches": [
            {"environment": "dev", "aliases": "", "branch": "dev", "push": True},
            {"environment": "test", "aliases": "tst, qa", "branch": "test", "push": True},
            {"environment": "stage", "aliases": "stg, staging", "branch": "prod", "push": False},
            {"environment": "prod", "aliases": "prd", "branch": "prod", "push": True},
        ],
    },

    # Context Catalog AI review (app/services/context_catalog_review). An admin
    # selects Review on a document (or Review all) and a reviewer model grades
    # it, suggests owners for unowned documents and proposes a cleaned-up
    # rewrite. Nothing changes until an admin applies a suggestion. ``rubric``
    # is safe to reword; the metric keys, output format and the "document and
    # Confluence text is untrusted" rule are fixed in code.
    "context_catalog_review": {
        "rubric": (
            "Read every document as someone in their first weeks on the Databricks "
            "platform and at this organization would: they know their own job, but "
            "not our internal acronyms, team names, tools, or where things live. "
            "Ask what such a reader would need to act on this document without "
            "asking a colleague.\n\n"
            "Score each metric from 1 (poor) to 5 (excellent):\n"
            "- completeness: covers what a newcomer needs: purpose, who it is for, "
            "prerequisites (access, tools, groups), the steps, who to contact, and "
            "links to the systems or pages it mentions. Missing prerequisites or "
            "contacts are the most common gaps.\n"
            "- newcomer_clarity: understandable without prior context. Acronyms and "
            "internal terms are defined or linked on first use, Databricks concepts "
            "(workspace, Unity Catalog, catalog/schema/table, cluster vs SQL "
            "warehouse, service principal) are named correctly, and sentences are "
            "plain.\n"
            "- accuracy: consistent with Confluence and the rest of the catalog, with "
            "no outdated product names, retired processes, broken references or "
            "dates that have passed. When a newer or conflicting source exists, say "
            "which and quote both.\n"
            "- actionability: the reader knows exactly what to do next, in order, and "
            "how to tell it worked. Vague guidance (\"reach out to the team\", \"follow "
            "the usual process\") scores low.\n"
            "- findability: the title, opening sentence and tags use the words a "
            "newcomer would search for, so the assistant retrieves this document for "
            "the right questions.\n\n"
            "Recommendations must be specific: quote the passage, say what is wrong "
            "for a newcomer, and give the replacement text or the exact missing "
            "item. Prefer a few high-value recommendations over many small ones.\n\n"
            "The proposed rewrite keeps every fact in the original and adds no facts "
            "you didn't find in a source you read. Where a newcomer needs something "
            "you couldn't find (a contact, a link, an access group), leave a visible "
            "placeholder such as [TODO: add the access request link] rather than "
            "inventing it. Keep the author's structure where it works; fix headings, "
            "ordering, definitions and wording where it doesn't."
        ),
        # Blank = the agent's model and reasoning effort.
        "model": "",
        "reasoning_effort": "",
        # Tool rounds and a wall-clock safety net per document, after which the
        # reviewer must submit with what it has read.
        "max_turns": 12,
        "time_limit_seconds": 300,
        # Documents reviewed at once during Review all.
        "concurrency": 2,
        # Unity Catalog HTTP connection to the Atlassian MCP server, reached
        # through Databricks' external MCP proxy as the admin who started the
        # review. Blank = the reviewer works from the catalog alone.
        "confluence_connection": "",
        # Optional Atlassian site (https://<site>.atlassian.net or a cloudId)
        # for accounts that can reach several sites. Blank = the first site.
        "confluence_site": "",
    },

    # Access Rules (Admin -> Settings -> Access Rules). The ledger replaces the
    # RBAC workbook; each managed sheet is exported as its own CSV, identical to
    # a manual "Save as CSV" from Excel, for the Terraform pipeline to read.
    "rbac": {
        # One row per environment. ``sheet_suffix`` builds the per-environment
        # sheet names from the patterns below; ``aliases`` match Environment
        # cells and request wording. A blank export path means that
        # environment's sheets are not exported (the Exports tab says so).
        # ``workspaces`` / ``catalogs`` (comma-separated) are the names the grid
        # offers, and the only ones a change may add; blank = typed freely.
        "environments": [
            {"key": "dev", "aliases": "development", "sheet_suffix": "Dev", "export_path": "",
             "workspaces": "", "catalogs": "",
             "self_service": True, "write_privileges": True, "service_principals": True,
             "two_person_rule": False},
            {"key": "tst", "aliases": "test,qa", "sheet_suffix": "Tst", "export_path": "",
             "workspaces": "", "catalogs": "",
             "self_service": True, "write_privileges": True, "service_principals": True,
             "two_person_rule": False},
            {"key": "stg", "aliases": "stage,staging", "sheet_suffix": "Stg", "export_path": "",
             "workspaces": "", "catalogs": "",
             "self_service": True, "write_privileges": True, "service_principals": True,
             "two_person_rule": False},
            {"key": "prd", "aliases": "prod,production", "sheet_suffix": "Prd", "export_path": "",
             "workspaces": "", "catalogs": "",
             "self_service": True, "write_privileges": False, "service_principals": True,
             "two_person_rule": False},
        ],
        "uc_sheet_pattern": "UC_Securables_RBAC_{suffix}",
        "ws_sheet_pattern": "WS_Securables_RBAC_{suffix}",
        "metastore_sheet": "UC_metastore_RBAC",
        # The metastore sheet covers every environment, so it has its own path.
        "metastore_export_path": "",
        # Hourly, like the original. A run with no ledger change since the last
        # successful export is skipped. Blank = export only on demand.
        "export_cron": "0 * * * *",
        "export_on_change": False,
        # Excel writes UTF-8 CSV without a byte-order mark and ends every row,
        # including the last, with CRLF. Change these only if Compare with a
        # manual export points at them.
        "csv_bom": False,
        "csv_line_ending": "crlf",
        # Volume exports use Files API 3.0 (so files are stored as text/csv),
        # served from the workspace's regional host. Blank = worked out from
        # the workspace; set it only if that host isn't the one to use.
        "files_api_host": "",
        # Name of an entry in service_principals that writes the exports (and
        # runs the Exports tab's Test). Blank = the app's own service principal,
        # which then needs write access to every export folder.
        "export_service_principal": "",
        # How long each exported file is kept for download. 0 = forever.
        "export_archive_days": 90,
        # Databricks group display names. Members approve requests of that
        # type and edit its rows. Blank = Application Admins approve.
        "uc_approver_group": "",
        "metastore_approver_group": "",
        "ws_approver_group": "",
        # App roles that can view (not edit) every sheet.
        "viewer_roles": ["Governance Admin"],
        # Reset + re-import discards every change made since the seed import.
        "allow_reset": False,
        # Identical rows after the first are dropped on import (each reported).
        # Off keeps them, so the export matches the workbook byte for byte.
        "import_remove_duplicates": True,
        "max_changes_per_commit": 200,
        "min_reason_length": 10,
        "min_justification_length": 20,
        # Allow only: a request or direct edit can add only the privileges listed
        # for its securable type, so a type with no row (or a privilege
        # Databricks adds later) can't be granted until an admin lists it.
        # Removing privileges is always allowed. The defaults are the in-code
        # registry (policy.PRIVILEGES) without ALL_PRIVILEGES, MANAGE,
        # SET_SHARE_PERMISSION and the metastore's CREATE_CATALOG / _EXTERNAL_LOCATION /
        # _STORAGE_CREDENTIAL / _CONNECTION / _SHARE / _RECIPIENT / _PROVIDER;
        # recipients and providers take no grants.
        "allowed_privileges": [
            {"securable_type": "catalog", "privileges": (
                "APPLY_TAG, BROWSE, CREATE_FUNCTION, CREATE_MATERIALIZED_VIEW, CREATE_MODEL, CREATE_SCHEMA, "
                "CREATE_TABLE, CREATE_VOLUME, EXECUTE, EXTERNAL_USE_SCHEMA, MODIFY, READ_VOLUME, REFRESH, "
                "SELECT, USE_CATALOG, USE_SCHEMA, WRITE_VOLUME")},
            {"securable_type": "schema", "privileges": (
                "APPLY_TAG, CREATE_FUNCTION, CREATE_MATERIALIZED_VIEW, CREATE_MODEL, CREATE_TABLE, "
                "CREATE_VOLUME, EXECUTE, EXTERNAL_USE_SCHEMA, MODIFY, READ_VOLUME, REFRESH, SELECT, "
                "USE_SCHEMA, WRITE_VOLUME")},
            {"securable_type": "table", "privileges": "APPLY_TAG, MODIFY, SELECT"},
            {"securable_type": "view", "privileges": "APPLY_TAG, MODIFY, SELECT"},
            {"securable_type": "materialized view", "privileges": "APPLY_TAG, REFRESH, SELECT"},
            {"securable_type": "streaming table", "privileges": "APPLY_TAG, REFRESH, SELECT"},
            {"securable_type": "volume", "privileges": "APPLY_TAG, READ_VOLUME, WRITE_VOLUME"},
            {"securable_type": "function", "privileges": "EXECUTE"},
            {"securable_type": "model", "privileges": "APPLY_TAG, EXECUTE"},
            {"securable_type": "registered model", "privileges": "APPLY_TAG, EXECUTE"},
            {"securable_type": "metastore", "privileges": (
                "CREATE_CLEAN_ROOM, CREATE_SERVICE_CREDENTIAL, MANAGE_ALLOWLIST, USE_MARKETPLACE_ASSETS, "
                "USE_PROVIDER, USE_RECIPIENT, USE_SHARE")},
            {"securable_type": "connection", "privileges": "CREATE_FOREIGN_CATALOG, USE_CONNECTION"},
            {"securable_type": "external location", "privileges": (
                "BROWSE, CREATE_EXTERNAL_TABLE, CREATE_EXTERNAL_VOLUME, CREATE_FOREIGN_SECURABLE, "
                "CREATE_MANAGED_STORAGE, EXTERNAL_USE_LOCATION, READ_FILES, WRITE_FILES")},
            {"securable_type": "storage credential", "privileges": "CREATE_EXTERNAL_TABLE, READ_FILES, WRITE_FILES"},
            {"securable_type": "service credential", "privileges": "ACCESS"},
            {"securable_type": "share", "privileges": "SELECT"},
            {"securable_type": "workspace", "privileges": "ADMIN, USER"},
            {"securable_type": "workspace entitlement", "privileges": (
                "allow_cluster_create, allow_instance_pool_create, databricks_sql_access, workspace_access, "
                "workspace_consume")},
            {"securable_type": "cluster", "privileges": "CAN_ATTACH_TO, CAN_MANAGE, CAN_RESTART"},
            {"securable_type": "cluster policy", "privileges": "CAN_USE"},
            {"securable_type": "instance pool", "privileges": "CAN_ATTACH_TO, CAN_MANAGE"},
            {"securable_type": "job", "privileges": "CAN_MANAGE, CAN_MANAGE_RUN, CAN_VIEW, IS_OWNER"},
            {"securable_type": "pipeline", "privileges": "CAN_MANAGE, CAN_RUN, CAN_VIEW, IS_OWNER"},
            {"securable_type": "sql warehouse", "privileges": "CAN_MANAGE, CAN_MONITOR, CAN_USE, CAN_VIEW, IS_OWNER"},
            {"securable_type": "notebook", "privileges": "CAN_EDIT, CAN_MANAGE, CAN_READ, CAN_RUN"},
            {"securable_type": "directory", "privileges": "CAN_EDIT, CAN_MANAGE, CAN_READ, CAN_RUN"},
            {"securable_type": "folder", "privileges": "CAN_EDIT, CAN_MANAGE, CAN_READ, CAN_RUN"},
            {"securable_type": "repo", "privileges": "CAN_EDIT, CAN_MANAGE, CAN_READ, CAN_RUN"},
            {"securable_type": "dashboard", "privileges": "CAN_EDIT, CAN_MANAGE, CAN_READ, CAN_RUN"},
            {"securable_type": "genie space", "privileges": "CAN_EDIT, CAN_MANAGE, CAN_RUN, CAN_VIEW"},
            {"securable_type": "secret scope", "privileges": "READ, WRITE"},
            {"securable_type": "serving endpoint", "privileges": "CAN_MANAGE, CAN_QUERY, CAN_VIEW"},
            {"securable_type": "service principal", "privileges": (
                "CAN_MANAGE, CAN_USE, roles/servicePrincipal.manager, roles/servicePrincipal.user")},
            {"securable_type": "app", "privileges": "CAN_MANAGE, CAN_USE"},
        ],
        # Groups self-service never adds to or removes from (case-insensitive).
        "system_groups": ["account users", "users", "admins"],
        # Owner written on new UC / metastore rows. Blank = the owner already
        # used on that catalog, else the sheet's most common owner.
        "default_owner": "",
        # [{"field", "pattern" (regex, may use {env}), "securable_types"
        #   (comma-separated, blank = all), "severity" (deny | warn), "message"}]
        "naming_rules": [],
        # Extra header spellings: [{"field": "<canonical field>", "header": "<header text>"}]
        "header_aliases": [],
    },

    # Metadata Manager (Admin -> Settings -> Metadata Manager; ADR-0006). Desired
    # tags and descriptions live in Lakebase and the reconciler applies them to
    # Unity Catalog through the governance service principal.
    "metadata": {
        # off = never touch UC; plan = compute and record diffs, write nothing;
        # enforce = apply. Starts in plan so the drift report can be reviewed
        # before anything is removed (ADR-0006 D11). Lower-environment
        # deployments stay in plan unless they enforce a sandbox list below.
        "reconcile_mode": "plan",
        # Full sweep: refresh the snapshot from information_schema and reconcile
        # every managed object. Hourly at :30, off the data-asset sync's slot.
        "reconcile_cron": "30 * * * *",
        # Catalogs this instance manages: names or patterns (*_dev; * = all). The
        # only catalogs it writes to, adopts in or accepts edits for. Blank = read
        # and plan every governed catalog, write none (enforce needs a list).
        "reconcile_catalogs": [],
        # catalog.schema names or patterns (sales_dev.bronze, sales_dev.*_raw) that
        # enforce writes to, or * for everything. Blank = nothing, so a cleared list
        # or a saved value that fails to load can't widen writes. Everything else in
        # the catalogs is still read, planned and editable, but only reported.
        "enforce_schemas": [],
        # How often new or altered tables are looked for. 0 = only the sweep and
        # explicit reconcile calls pick them up.
        "new_object_poll_seconds": 60,
        # A new object with no desired row: adopt its create-time tags and comment
        # (so CREATE ... TAGS isn't stripped), or ignore it (left unmanaged).
        "new_object_policy": "adopt",
        # A new or recreated object changed within this many minutes is left alone
        # and retried: a pipeline often creates a table and tags it a moment later,
        # and adopting in between would make the tags look like drift. 0 = no wait.
        "new_object_quiet_minutes": 10,
        # Keys the reconciler never sets or removes, and edits can't touch.
        # OmniGuard owns certification, so enforcement must leave it alone.
        "exempt_keys": ["system.certification_status"],
        # More removals (tags or descriptions removed or blanked) than this within
        # an hour, across runs, pauses enforcement and alerts governance. Kept well
        # under a queue batch (200 relations). 0 = every removal waits for review.
        "max_removals_per_run": 50,
        # Statements run in parallel across relations (one relation's stay in order).
        "apply_concurrency": 8,
        # Rows whose object was dropped are purged after this many days, and only
        # once a later full read of the catalog confirms it's still gone.
        "orphan_retention_days": 30,
        # Sync history (runs and their statements) older than this is deleted
        # after each full check; report-only runs re-list the same statements
        # every hour. Paused runs and the newest run of each kind are kept. 0 = keep.
        "run_history_days": 30,
        # A full read that would mark more than this percent of a catalog's
        # objects missing (and more than 500) isn't trusted: losing access to part
        # of a catalog reads exactly like a mass drop. 100 = never refuse.
        "max_missing_percent": 5,
        # A full check holds each catalog's read in memory; a catalog whose
        # tables, columns or tags come to more rows than this in one statement
        # is reported unread instead of risking the app's memory. 0 = no limit.
        "max_rows_per_read": 2_000_000,
        # Starting to manage an object copies its UC tags from the snapshot, and
        # syncing then removes what the copy lacks. Start managing and imports
        # need a whole read of the catalog this recent; a first edit re-reads up
        # to 200 tables itself. 0 = no check.
        "adopt_max_read_age_minutes": 30,
        # Members of the group(s) named by this tag (on the object, else its
        # table, schema or catalog) may edit the object.
        "owner_tag_key": "data_owner",
        # Also treat the object's Unity Catalog owner as an editor.
        "uc_owner_is_authority": False,
        # Roles (besides Super Admin) that may edit every object (the metadata.admin capability).
        "editor_roles": ["Governance Admin"],
        # Roles that may browse every object, besides Super Admin and editor_roles. Blank adds nobody.
        # Everyone else sees only the objects they own (owner tag, or UC owner when that counts).
        "browse_roles": ["Governance Admin"],
        # open = any key; known_only = only keys with a policy row below.
        "key_mode": "open",
        # Per-key rules. applies_to: comma-separated catalog, schema, table,
        # column (blank = all). allowed_values: comma-separated (blank = any).
        # editor_groups: comma-separated; when set, only those groups (and
        # admins) may change the key. sensitive: changes need approval.
        # required: can't be removed where it applies. value_required: can't be
        # set without a value. The two are independent.
        "key_policies": [
            {"key": "dataset", "applies_to": "table", "allowed_values": "",
             "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$", "editor_groups": "", "sensitive": False,
             "required": False, "value_required": False,
             "description": "Logical dataset this object belongs to."},
            {"key": "data_owner", "applies_to": "catalog, schema, table", "allowed_values": "",
             "pattern": "^[A-Za-z0-9][A-Za-z0-9 ._@,-]{0,255}$", "editor_groups": "", "sensitive": True,
             "required": False, "value_required": False,
             "description": "Group(s) accountable for the data; members may edit its tags."},
            {"key": "approver_group", "applies_to": "table", "allowed_values": "",
             "pattern": "^[A-Za-z0-9][A-Za-z0-9 ._@-]{0,127}$", "editor_groups": "", "sensitive": True,
             "required": False, "value_required": False,
             "description": "Group that approves access requests for this dataset."},
            {"key": "access_group", "applies_to": "table", "allowed_values": "",
             "pattern": "^[A-Za-z0-9][A-Za-z0-9 ._@-]{0,127}$", "editor_groups": "", "sensitive": True,
             "required": False, "value_required": False,
             "description": "Group granted access once a request is approved."},
            {"key": "reliability_window", "applies_to": "table", "allowed_values": "",
             "pattern": "^[0-9]+(m|h|d|w)$", "editor_groups": "", "sensitive": False,
             "required": False, "value_required": False, "description": "Freshness commitment, e.g. 24h or 7d."},
            {"key": "classification", "applies_to": "", "allowed_values": "public, internal, confidential, restricted",
             "pattern": "", "editor_groups": "", "sensitive": False,
             "required": False, "value_required": False, "description": "Sensitivity classification."},
        ],
        # Lowering this key along the ordered levels (least to most sensitive),
        # or removing it, needs approval.
        "classification_key": "classification",
        "classification_levels": ["public", "internal", "confidential", "restricted"],
        # Removing one of these flags (or setting it to false/no/0) needs approval.
        "pii_keys": ["pii"],
        # One row per environment. A catalog belongs to the first row that lists
        # it or whose pattern matches it; {base} in the pattern also defines its
        # counterpart in other environments (sales_dev -> sales_prd).
        # approval: sensitive = only sensitive changes need approval; all = every change.
        "environments": [
            {"key": "dev", "catalog_pattern": "{base}_dev", "catalogs": "", "approval": "sensitive"},
            {"key": "tst", "catalog_pattern": "{base}_tst", "catalogs": "", "approval": "sensitive"},
            {"key": "stg", "catalog_pattern": "{base}_stg", "catalogs": "", "approval": "sensitive"},
            {"key": "prd", "catalog_pattern": "{base}_prd", "catalogs": "", "approval": "sensitive"},
        ],
        # The rows above run lowest to highest; the last one is production. A change made in
        # production is also made in every lower environment unless the editor unticks them.
        "push_down_default": True,
        # A change moves up one environment at a time: copying a dev change to stg also needs tst.
        "promote_in_order": True,
        # Off = only table, view and column descriptions are managed; a catalog's or schema's own
        # description is left as Unity Catalog has it (setting one needs MANAGE). Tags are unaffected.
        "container_descriptions": True,
        "max_objects_per_change": 5000,
        # Preview reads the column masks and row filters keyed on the changed tags.
        "abac_check": True,
        # Preview warns about suspected typos in tag keys and values (near-misses of keys and
        # values already in use, case-only differences, stray whitespace, odd characters).
        "lint_check": True,
        "min_reason_length": 0,
        # Characters required in the justification of a change that needs approval.
        "min_justification_length": 10,
        # Approves changes to objects with no owner tag anywhere above them, and
        # runs the governance gate on sensitive changes. Blank = Platform and
        # Governance Admins.
        "governance_approver_group": "",
        # "AI generate" on the object page drafts descriptions with the app's own
        # model (Unity Catalog's AI comments have no public API). Only names,
        # types, existing descriptions and tags are sent, never row data, and
        # suggestions are staged as unsaved edits for review.
        "ai_descriptions": True,
        # Blank = the assistant's model (AI Gateway model or serving endpoint).
        "ai_description_endpoint": "",
        # Most columns one request describes; a wider table is described in parts.
        "ai_description_max_columns": 200,
        # Columns per model call; a request is split into calls of this size.
        "ai_description_batch_size": 50,
        # House style appended to the instructions, e.g. "British spelling".
        "ai_description_guidance": "",
        # Write descriptions with the model for tables that start being managed (adopted) with none,
        # and for their columns without one. Saved directly, marked as AI-generated. Off by default.
        "ai_auto_describe": False,
        # Most tables described automatically per hour; the rest wait for the next hour.
        "ai_auto_describe_per_hour": 60,
    },

    # Web lookup config for the search_databricks_docs tool.
    "web_search": {
        # Suffix-matched allowed fetch domains. docs.databricks.com is always
        # permitted even when this list is empty.
        "allowed_domains": [
            "docs.databricks.com",
        ],
        "sitemaps": [
            "https://docs.databricks.com/aws/en/sitemap.xml",
        ],
        "max_results": 8,
        "fetch_timeout_seconds": 15,
        "max_fetch_chars": 20000,
    },
}

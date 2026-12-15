/**
 * API service for communicating with the backend.
 */

import type {
  Request, RequestType, Environment, Approval, Delegation, DelegationCreate,
  ReportSubscription, ReportSubscriptionCreate, ReportSubscriptionUpdate, ExecutionSummary
} from '../types';
import type {
  RbacChangeSetDetail, RbacChangeSetIn, RbacChangeSetPreview, RbacChangeSetResult, RbacCompareResult,
  RbacExportRun, RbacExportStatus, RbacGrantImportPreview, RbacHistoryPage, RbacImportPreview, RbacImportResult,
  RbacImportSummary,
  RbacPathCheckResult, RbacPermissions, RbacRulesPage, RbacSheetInfo,
} from '../types/rbac';

import { useUserStore } from '../stores/userStore';

// API Base URL - set via VITE_API_BASE_URL environment variable at build time
// For production: /api/v1 (relative)
// For local dev: http://localhost:8000/api/v1
const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1';

/**
 * Gets consistent headers including dev role override if active
 */
export function getHeaders(contentType: string = 'application/json'): Record<string, string> {
  const headers: Record<string, string> = {};
  if (contentType) {
    headers['Content-Type'] = contentType;
  }

  // Get current dev mode state from store
  const { isDevMode, activeRoleOverride } = useUserStore.getState();
  if (isDevMode && activeRoleOverride) {
    headers['X-Dev-Role-Override'] = activeRoleOverride;
  }

  return headers;
}

/** A page view or browser error for the server log (see `lib/clientEvents.ts`). */
export interface ClientEventPayload {
  type: 'page_view' | 'error';
  path: string;
  message?: string;
  source?: string;
  stack?: string;
  request_id?: string;
  app_version?: string;
}

/** Sends a batch to the server log. Never throws: logging must not become an app error. */
export async function postClientEvents(events: ClientEventPayload[]): Promise<void> {
  try {
    await fetch(`${API_BASE_URL}/client-events`, {
      method: 'POST',
      headers: getHeaders(),
      body: JSON.stringify({ events }),
      // Lets the last batch go out while the tab is closing.
      keepalive: true,
    });
  } catch {
    // Dropped: nothing useful to do when the log itself can't be reached.
  }
}

export interface ChatMessage {
  id: string;
  type: 'user' | 'agent';
  content: string;
  timestamp: string;
}

export interface FollowUpQuestion {
  id: string;
  question: string;
  type: 'text' | 'radio' | 'multi-select';
  options?: string[];
  required: boolean;
}

/**
 * Content API (read-only). Content files (events, community links, training)
 * are edited in-repo / synced; the app only reads them here. `getContent` backs
 * the Events page and any other consumers.
 */
export async function getContent(filename: string, version?: string, params?: Record<string, string>): Promise<Record<string, unknown> | unknown[]> {
  const url = new URL(`${API_BASE_URL}/content/content/${filename}`, window.location.origin);
  if (version) {
    url.searchParams.set('version', version);
  }
  if (params) {
    Object.entries(params).forEach(([k, v]) => url.searchParams.set(k, v));
  }
  const response = await fetch(url.toString(), {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get content: ${response.statusText}`);
  }
  return response.json();
}

/**
 * GitHub API
 */
export interface GitHubTemplate {
  id: number;
  name: string;
  full_name: string;
  description: string;
  url: string;
  is_template: boolean;
  tags: string[];
  created_at: string;
  updated_at: string;
  owner: string;
}

export async function listGitHubTemplates(): Promise<GitHubTemplate[]> {
  const response = await fetch(`${API_BASE_URL}/github/templates`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to list GitHub templates: ${response.statusText}`);
  }
  return response.json();
}

/**
 * Trigger a manual calendar sync.
 */
export async function triggerCalendarSync(): Promise<{ status: string; message: string }> {
  const response = await fetch(`${API_BASE_URL}/content/calendar/sync`, {
    method: 'POST',
    headers: getHeaders()
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to sync calendar: ${response.statusText}`);
  }
  return response.json();
}

/**
 * Request Management API
 */
export async function createRequest(
  type: RequestType,
  title: string,
  environment?: Environment,
  metadata?: Record<string, unknown>
): Promise<Request> {
  const response = await fetch(`${API_BASE_URL}/requests`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({
      type,
      title,
      environment,
      metadata
    }),
  });

  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to create request: ${response.statusText}`);
  }

  // The backend returns { request_id, status, message } for create
  // We might want to fetch the full request details or just construct a basic object
  const result = await response.json();

  // Fetch the full request to return consistent object
  return getRequest(result.request_id);
}

/** `mine` limits someone who sees every request to their own (everyone else only ever gets theirs). */
export async function getRequests(options: { mine?: boolean } = {}): Promise<Request[]> {
  const response = await fetch(`${API_BASE_URL}/requests${options.mine ? '?mine=true' : ''}`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get requests: ${response.statusText}`);
  }
  return response.json();
}

export async function getPaginatedRequests(params: { skip: number, limit: number, type?: string, search?: string, summary?: boolean }): Promise<{ items: Request[], total: number }> {
  const url = new URL(`${API_BASE_URL}/requests/paginated`, window.location.origin);
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined) {
      url.searchParams.append(k, v.toString());
    }
  });
  const response = await fetch(url.toString(), {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get paginated requests: ${response.statusText}`);
  }
  return response.json();
}

/** List-view (summary) rows for the admin dashboard. */
export async function getRequestSummaries(params: {
  limit: number;
  excludeTypes?: string[];
  createdAfter?: Date;
}): Promise<{ items: Request[], total: number }> {
  const url = new URL(`${API_BASE_URL}/requests/paginated`, window.location.origin);
  url.searchParams.set('skip', '0');
  url.searchParams.set('limit', String(params.limit));
  url.searchParams.set('summary', 'true');
  params.excludeTypes?.forEach((t) => url.searchParams.append('exclude_type', t));
  if (params.createdAfter) url.searchParams.set('created_after', params.createdAfter.toISOString());
  const response = await fetch(url.toString(), { headers: getHeaders() });
  if (!response.ok) {
    throw new Error(`Failed to get requests: ${response.statusText}`);
  }
  return response.json();
}

export async function getRequest(requestId: string): Promise<Request> {
  const response = await fetch(`${API_BASE_URL}/requests/${requestId}`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get request: ${response.statusText}`);
  }
  return response.json();
}

export interface EnforcementActionRecord {
  resource_id: string;
  resource_type: string;
  workspace?: string | null;
  policy_name: string;
  action: string;
  executed_action: string;
  reason?: string | null;
  at: string | null;
}

// Manual enforcement actions recorded for a Sentinel run, used to durably
// rehydrate the "Executed" state after a page refresh.
export async function getEnforcementActions(requestId: string): Promise<EnforcementActionRecord[]> {
  const response = await fetch(`${API_BASE_URL}/requests/${requestId}/enforcement-actions`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get enforcement actions: ${response.statusText}`);
  }
  return response.json();
}

export type GraphRunState = 'done' | 'current' | 'pending' | 'rejected';

export interface RequestGraph {
  request_id: string;
  request_type: string;
  status: string;
  current: string;
  graph_spec: WorkflowGraphSpec;
  node_states: Record<string, GraphRunState>;
}

export async function getRequestGraph(requestId: string): Promise<RequestGraph> {
  const response = await fetch(`${API_BASE_URL}/requests/${requestId}/graph`, {
    headers: getHeaders(),
  });
  if (!response.ok) {
    throw new Error(`Failed to get request graph: ${response.statusText}`);
  }
  return response.json();
}

export async function approveRequest(requestId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/requests/${requestId}/approve`, {
    method: 'POST',
    headers: getHeaders(),
  });
  if (!response.ok) throw await legacyError(response, 'approve request');
}

export interface BulkApproveResult {
  request_id: string;
  ok: boolean;
  status_code: number;
  detail: string;
}

/** Approve up to 100 requests; each succeeds or fails on its own. */
export async function bulkApproveRequests(
  requestIds: string[],
  comment?: string,
): Promise<{ results: BulkApproveResult[] }> {
  const response = await fetch(`${API_BASE_URL}/requests/approve-bulk`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ request_ids: requestIds, comment: comment || undefined }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(
      typeof error.detail === 'string' ? error.detail : `Failed to approve requests: ${response.statusText}`,
    );
  }
  return response.json();
}

export async function rejectRequest(requestId: string, reason?: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/requests/${requestId}/reject`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ rejection_note: reason }),
  });
  if (!response.ok) throw await legacyError(response, 'reject request');
}

export async function getApprovals(status?: string): Promise<Approval[]> {
  const url = new URL(`${API_BASE_URL}/approvals`, window.location.origin);
  if (status) {
    url.searchParams.set('status', status);
  }
  const response = await fetch(url.toString(), {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get approvals: ${response.statusText}`);
  }
  return response.json();
}

export async function deleteRequest(requestId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/requests/${requestId}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) throw await legacyError(response, 'delete request');
}

export async function completeTraining(requestId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/requests/${requestId}/complete-training`, {
    method: 'POST',
  });
  if (!response.ok) {
    throw new Error(`Failed to complete training: ${response.statusText}`);
  }
}

/**
 * Delegation Management API
 */
export async function getDelegations(delegatorEmail?: string, delegateeEmail?: string): Promise<Delegation[]> {
  const url = new URL(`${API_BASE_URL}/delegations`, window.location.origin);
  if (delegatorEmail) {
    url.searchParams.set('delegator_email', delegatorEmail);
  }
  if (delegateeEmail) {
    url.searchParams.set('delegatee_email', delegateeEmail);
  }
  const response = await fetch(url.toString(), {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get delegations: ${response.statusText}`);
  }
  return response.json();
}

export async function createDelegation(delegation: DelegationCreate): Promise<Delegation> {
  const response = await fetch(`${API_BASE_URL}/delegations`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(delegation),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to create delegation: ${response.statusText}`);
  }
  return response.json();
}

export async function deleteDelegation(delegationId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/delegations/${delegationId}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) {
    throw new Error(`Failed to delete delegation: ${response.statusText}`);
  }
}

/** How an app in the sidebar opens: framed at /embedded/<id>, or as a link in a new tab. */
export type EmbeddedAppOpenAs = 'embed' | 'link';

/**
 * One app in the sidebar, as served by GET /branding. Driven from the
 * `embedded_apps:` list in configuration.yaml, in list order.
 */
export interface EmbeddedAppConfig {
  id: string;
  title: string;
  url: string;
  icon?: string;
  group?: string;
  /** Id of the sidebar section `group` names, when it names one. */
  section?: string;
  description?: string;
  open_as?: EmbeddedAppOpenAs;
  allowed_personas?: string[];
}

/** One page or link in a sidebar section. `id` is its ui.tabs key. */
export interface NavLayoutItem {
  id: string;
  label: string;
}

/** One sidebar section, with its pages in order. */
export interface NavLayoutSection {
  id: string;
  title: string;
  items: NavLayoutItem[];
}

/** The sidebar layout (Admin → Settings → Sidebar), every name filled in. */
export interface NavLayout {
  sections: NavLayoutSection[];
}

/**
 * Community Links page config (GET /branding › community_links). Categories of
 * external resource cards, fully curated per customer in configuration.yaml.
 */
export interface CommunityLinkItem {
  title: string;
  url: string;
  description?: string;
  icon?: string;
}
export interface CommunityLinkCategory {
  id?: string;
  name: string;
  icon?: string;
  description?: string;
  // Each link is either the full object form or a compact shorthand string
  // "Title | URL | icon | description" (icon/description optional).
  links?: (CommunityLinkItem | string)[];
}
export interface CommunityLinksConfig {
  enabled?: boolean;
  categories?: CommunityLinkCategory[];
}

/**
 * Get branding settings.
 */
export async function getBranding(): Promise<{
  brand_name: string;
  brand_short_name?: string;
  brand_logo_url: string;
  /** Sidebar logo placement relative to the brand name. */
  brand_logo_position?: 'above' | 'left';
  brand_color_primary: string;
  brand_color_secondary: string;
  brand_color_nav?: string;
  brand_color_info: string;
  brand_color_alert: string;
  brand_color_warning: string;
  brand_color_success: string;
  databricks_workspace_url?: string;
  support_contact?: { name?: string; email?: string; notes?: string };
  embedded_apps?: EmbeddedAppConfig[];
  genie_one_url?: string;
  /** False when an admin turned off pre-filling the question in Genie One links. */
  genie_one_prefill?: boolean;
  /** Command Center base address for Discover's Create widget button; '' hides it. */
  command_center_url?: string;
  features?: Record<string, boolean>;
  tools?: Record<string, boolean>;
  ui?: {
    tabs?: Record<string, boolean>;
    navigation?: NavLayout;
  };
  community_links?: CommunityLinksConfig;
  workflow_authoring_locked?: boolean;
  system_banner?: { active?: boolean; type?: 'info' | 'alert' | 'warning' | 'success'; message?: string };
  dev_features_enabled?: boolean;
  client_events_enabled?: boolean;
}> {
  const response = await fetch(`${API_BASE_URL}/branding`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get branding: ${response.statusText}`);
  }
  return response.json();
}

// ---------------------------------------------------------------------------
// Admin runtime settings (change-on-the-fly configuration overrides)
// ---------------------------------------------------------------------------

/** A single row in a collection setting (e.g. one target workspace). */
export type CollectionRow = Record<string, string | number | boolean | null>;

/** Column spec for a collection (list-of-rows) setting. */
export interface SettingColumn {
  key: string;
  label: string;
  type: 'string' | 'int' | 'bool' | 'select';
  options?: string[];
  /** A select whose choices are the names in another (collection) setting; `options` is filled in. */
  options_from?: string;
  required?: boolean;
  placeholder?: string;
  help?: string;
}

// --- Catalog value shapes (type === 'catalog') -----------------------------
export interface CommunityLink {
  title: string;
  url: string;
  icon?: string;
  description?: string;
}
export interface CommunityCategory {
  name: string;
  icon?: string;
  links: CommunityLink[];
}
export interface CommunityLinksCatalog {
  enabled: boolean;
  categories: CommunityCategory[];
}

export interface EmbeddedApp {
  id: string;
  title: string;
  url: string;
  icon?: string;
  group?: string;
  description?: string;
  /** Left out (or 'embed') frames the app; 'link' opens it in a new tab. */
  open_as?: EmbeddedAppOpenAs;
  allowed_personas?: string[];
}

export type CatalogValue = CommunityLinksCatalog | EmbeddedApp[] | NavLayout;

/** Any value a setting can hold when read or written. */
export type SettingWriteValue =
  | boolean
  | number
  | string
  | CollectionRow[]
  | string[]
  | CatalogValue;

export interface SettingField {
  group: string;
  key: string;
  label: string;
  type: 'bool' | 'int' | 'string' | 'password' | 'color' | 'select' | 'textarea' | 'html' | 'collection' | 'string_list' | 'catalog' | 'cron' | 'image' | 'date';
  help?: string;
  min?: number;
  max?: number;
  options?: string[];
  /**
   * A select (or string_list, shown as checkboxes) whose choices are the names in another (collection)
   * setting, e.g. SERVICE_PRINCIPALS.
   */
  options_from?: string;
  /** Label for a select's blank choice. */
  placeholder?: string;
  // Present when type === 'collection'.
  columns?: SettingColumn[];
  add_label?: string;
  /** A collection with its own editor instead of the generic table: 'workspaces' = the workspace list. */
  editor?: 'workspaces';
  // Present when type === 'catalog': which visual editor to render.
  kind?: 'community_links' | 'embedded_apps' | 'navigation';
  /** The built-in value, for "Reset to default" (sent for kind === 'navigation' and type === 'html'). */
  default?: SettingWriteValue;
  /** type === 'html': each {{token}} the template may use, with an example value for the preview. */
  preview_values?: Record<string, string>;
  /** Optional sub-heading within the group's page. */
  section?: string;
  /** Feature/tab keys (e.g. "features.sentinel") that must be on for this field to matter. */
  requires?: string[];
  value: SettingWriteValue | null;
}

export interface ReadonlySettingField {
  group: string;
  key: string;
  label: string;
  value: boolean | number | string | null;
}

/** One sidebar-mirroring section of the Settings sub-nav. */
export interface SettingsSection {
  /** Stable id (`nav:<sidebar section>` or `static:<n>`); titles can repeat. */
  key?: string;
  title: string;
  groups: string[];
}

/** A nested sidebar-visibility switch under a capability. */
export interface CapabilityTab {
  key: string;
  label: string;
  help?: string;
}

/** One row on the Features & Navigation page. */
export interface Capability {
  id: string;
  section: string;
  group: string;
  label: string;
  description: string;
  warning: string;
  /** Storage key of the row's main switch (a feature flag, or its only tab). */
  primary: string;
  /** Storage key of the feature flag, when the capability has one. */
  feature: string | null;
  tabs: CapabilityTab[];
  /** Every storage key this capability controls. */
  keys: string[];
}

export interface SettingsState {
  fields: SettingField[];
  readonly: ReadonlySettingField[];
  sections: SettingsSection[];
  /** Display names for pages whose sidebar page was renamed (group id -> name). */
  group_labels?: Record<string, string>;
  group_descriptions?: Record<string, string>;
  /** Feature/tab keys a whole page needs; how client-rendered pages learn they're off. */
  group_requires?: Record<string, string[]>;
  capabilities: Capability[];
  capability_sections: string[];
}

/** Get the editable settings spec + current values (Super and Application Admins). */
export async function getSettings(): Promise<SettingsState> {
  const response = await fetch(`${API_BASE_URL}/settings`, { headers: getHeaders() });
  if (!response.ok) {
    throw new Error(`Failed to get settings: ${response.statusText}`);
  }
  return response.json();
}

/** Apply + persist a batch of setting overrides. Takes effect immediately. */
export async function updateSettings(
  changes: Record<string, SettingWriteValue>
): Promise<SettingsState> {
  const response = await fetch(`${API_BASE_URL}/settings`, {
    method: 'PUT',
    headers: getHeaders(),
    body: JSON.stringify({ changes }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to update settings: ${response.statusText}`);
  }
  return response.json();
}

// --- Service principals (Admin → Settings → Service Principals) ---------------

/** Which identity one part of the app runs as. */
export interface ServicePrincipalUsageRow {
  feature: string;
  detail: string;
  identity: string;
  /** named = from the Service principals list; app = the app's SP; user = the signed-in person. */
  kind: 'named' | 'app' | 'user';
  ok: boolean;
  problem: string;
  configured_in: string;
}

export interface ServicePrincipalUsage {
  rows: ServicePrincipalUsageRow[];
  names: string[];
}

export interface ServicePrincipalCheck {
  name: string;
  ok: boolean;
  message: string;
  application_id: string;
  display_name: string;
}

async function settingsJson<T>(response: Response, what: string): Promise<T> {
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to ${what}: ${response.statusText}`);
  }
  return response.json();
}

export async function getServicePrincipalUsage(): Promise<ServicePrincipalUsage> {
  const response = await fetch(`${API_BASE_URL}/settings/service-principals/usage`, { headers: getHeaders() });
  return settingsJson(response, 'load service principal usage');
}

/** One workspace from the account's cached workspace list. */
export interface AccountWorkspace {
  workspace_id: string | null;
  workspace_name: string | null;
  workspace_url: string;
  status: string | null;
}

export interface AssignableWorkspaces {
  /** Off when Data Catalog → Cache the account's workspace list is off. */
  cache_enabled: boolean;
  synced_at: string | null;
  error: string;
  workspaces: AccountWorkspace[];
}

/** The account's workspaces to assign service principals to (the cached list; never a live query). */
export async function getAssignableWorkspaces(): Promise<AssignableWorkspaces> {
  const response = await fetch(`${API_BASE_URL}/settings/service-principals/workspaces`, { headers: getHeaders() });
  return settingsJson(response, 'load the workspace list');
}

/** Read a saved service principal's secrets and sign in as it. */
export async function checkServicePrincipal(name: string): Promise<ServicePrincipalCheck> {
  const response = await fetch(`${API_BASE_URL}/settings/service-principals/check`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ name }),
  });
  return settingsJson(response, 'check the service principal');
}

// ---------------------------------------------------------------------------
// Governance — on-demand Enforcement Sentinel digest
// ---------------------------------------------------------------------------

export interface DigestInfo {
  hour: number;
  timezone: string;
  label: string;
  next_run: string;
  default_recipient: string;
  latest_run_id: string | null;
  latest_run_at: string | null;
  active_violations: number;
}

/** Schedule + default recipient + latest-run summary for the digest modal. */
export async function getDigestInfo(): Promise<DigestInfo> {
  const response = await fetch(`${API_BASE_URL}/governance/digest-info`, { headers: getHeaders() });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to load digest info: ${response.statusText}`);
  }
  return response.json();
}

/** Send the current digest now to one or more (comma-separated) addresses. */
export async function sendDigestNow(
  email: string
): Promise<{ sent: boolean; recipient: string; violation_count: number; source_run_id: string }> {
  const response = await fetch(`${API_BASE_URL}/governance/digest/send`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ email }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to send digest: ${response.statusText}`);
  }
  return response.json();
}

/** Delete old Sentinel runs, keeping the most recent `keepLast` terminal runs. */
export async function purgeSentinelRuns(
  keepLast: number,
  force: boolean = false
): Promise<{
  deleted: number;
  stuck_cleared: number;
  kept: number;
  skipped_active: number;
  failed?: number;
  requested_keep_last: number;
}> {
  const response = await fetch(`${API_BASE_URL}/governance/sentinel/runs/purge`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ keep_last: keepLast, force }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to purge Sentinel runs: ${response.statusText}`);
  }
  return response.json();
}

/** Delete one Sentinel run and its findings, whatever its state (unsticks a hung run). */
export async function deleteSentinelRun(
  runId: string
): Promise<{ deleted: boolean; id: string; status: string }> {
  const response = await fetch(`${API_BASE_URL}/governance/sentinel/runs/${encodeURIComponent(runId)}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to delete Sentinel run: ${response.statusText}`);
  }
  return response.json();
}

export interface TargetWorkspace {
  name: string;
  environment: string;
  host: string;
}

export async function getTargetWorkspaces(): Promise<{
  workspaces: TargetWorkspace[];
  data_certification_workspace: string;
}> {
  const response = await fetch(`${API_BASE_URL}/governance/target-workspaces`, {
    headers: getHeaders(),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to load target workspaces: ${response.statusText}`);
  }
  return response.json();
}

/**
 * Reports API
 */
export async function listSubscriptions(): Promise<ReportSubscription[]> {
  const response = await fetch(`${API_BASE_URL}/reports/subscriptions`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to list subscriptions: ${response.statusText}`);
  }
  return response.json();
}

export async function createSubscription(data: ReportSubscriptionCreate): Promise<ReportSubscription> {
  const response = await fetch(`${API_BASE_URL}/reports/subscriptions`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to create subscription: ${response.statusText}`);
  }
  return response.json();
}

export async function updateSubscription(id: string, data: ReportSubscriptionUpdate): Promise<ReportSubscription> {
  const response = await fetch(`${API_BASE_URL}/reports/subscriptions/${id}`, {
    method: 'PUT',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to update subscription: ${response.statusText}`);
  }
  return response.json();
}

export async function deleteSubscription(id: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/reports/subscriptions/${id}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) {
    throw new Error(`Failed to delete subscription: ${response.statusText}`);
  }
}

export async function listExecutions(subscriptionId?: string): Promise<ExecutionSummary[]> {
  const url = new URL(`${API_BASE_URL}/reports/executions`, window.location.origin);
  if (subscriptionId) {
    url.searchParams.set('subscription_id', subscriptionId);
  }
  const response = await fetch(url.toString(), {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to list executions: ${response.statusText}`);
  }
  return response.json();
}

// Training API
export async function getTrainingStatus(): Promise<{ tracks: TrainingTrackFull[]; completed_codes: string[] }> {
  const response = await fetch(`${API_BASE_URL}/training/me`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get training status: ${response.statusText}`);
  }
  return response.json();
}

export interface TrainingCourse {
  code: string;
  name: string;
}

export async function listTrainingCourses(): Promise<TrainingCourse[]> {
  const response = await fetch(`${API_BASE_URL}/training/courses`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to list training courses: ${response.statusText}`);
  }
  return response.json();
}

/** `POST /training/upload`: counts from ingesting the completion CSV. */
export interface TrainingUploadStats {
  processed: number;
  added: number;
  updated: number;
  skipped: number;
  errors: number;
}

export async function uploadTrainingData(file: File): Promise<{ message: string; stats: TrainingUploadStats }> {
  const formData = new FormData();
  formData.append('file', file);

  const response = await fetch(`${API_BASE_URL}/training/upload`, {
    method: 'POST',
    headers: {
      'Authorization': getHeaders()['Authorization'] || '',
      'X-Dev-Role-Override': getHeaders()['X-Dev-Role-Override'] || '',
    },
    body: formData,
  });

  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to upload training data: ${response.statusText}`);
  }
  return response.json();
}

// --- Training LMS (tracks, courses, media, consumption) ---

export interface TrainingConsumption {
  media_id: string;
  course_id: string;
  position_seconds: number;
  percent_complete: number;
  completed: boolean;
  view_count: number;
  last_viewed_at?: string | null;
}

export interface TrainingMedia {
  id: string;
  course_id: string;
  title: string;
  kind: 'video' | 'pdf' | 'slides' | 'doc' | string;
  source_filename?: string | null;
  mime_type?: string | null;
  size_bytes?: number | null;
  duration_seconds?: number | null;
  sort_order: number;
  has_file: boolean;
  created_at?: string | null;
  consumption?: TrainingConsumption | null;
}

export interface TrainingCourseFull {
  id: string;
  track_id: string;
  title: string;
  description?: string | null;
  course_code?: string | null;
  external_url?: string | null;
  section?: string | null;
  course_type?: string | null;
  duration?: string | null;
  unlocks?: string | null;
  source: string;
  sort_order: number;
  status: string;
  // The Academy catalog course this follows; null to unlink.
  academy_course_id?: number | null;
  academy?: AcademyCourse | null;
  media?: TrainingMedia[];
  // Present on the learner /me payload:
  progress?: number;
  status_label?: string;
}

export interface TrainingTrackFull {
  id: string;
  slug: string;
  name: string;
  description?: string | null;
  persona?: string | null;
  icon?: string | null;
  source: string;
  sort_order: number;
  status: string;
  course_count: number;
  courses?: TrainingCourseFull[];
  completed_count?: number;
  total_count?: number;
}

export interface AcademyCourse {
  id: number;
  code: string | null;
  name: string;
  description?: string | null;
  course_type: string | null;
  type_label: string | null;
  duration_seconds: number | null;
  duration: string | null;
  language: string | null;
  is_free: boolean;
  url: string | null;
  active: boolean;
  last_seen_at: string | null;
}

export interface AcademySync {
  id: number;
  started_at: string | null;
  finished_at: string | null;
  ok: boolean;
  trigger: string;
  error: string | null;
  courses: number;
  added: number;
  retired: number;
  linked_updated: number;
  relinked: number;
}

export interface AcademyCatalogStatus {
  academy_url: string;
  sync_cron: string;
  catalog_courses: number;
  last_sync: AcademySync | null;
  last_successful_sync: AcademySync | null;
  syncing: boolean;
  courses_total: number;
  courses_linked: number;
  courses_retired: number;
  courses_unlinked: number;
}

export interface AcademyLinkCandidate {
  course_id: string;
  course_title: string;
  course_code: string | null;
  track_id: string;
  track_name: string | null;
  retired: boolean;
}

export interface AcademySuggestion extends AcademyLinkCandidate {
  reason: 'same_code' | 'newer_version' | 'similar_title';
  score?: number | null;
  match: AcademyCourse;
}

export interface AcademySuggestions {
  suggestions: AcademySuggestion[];
  unmatched: AcademyLinkCandidate[];
}

export interface CourseConsumptionRow {
  course_id: string;
  course_title: string;
  learners: number;
  avg_percent: number;
  media_completions: number;
}

export function trainingMediaStreamUrl(mediaId: string): string {
  return `${API_BASE_URL}/training/media/${mediaId}/stream`;
}

export async function recordTrainingConsumption(
  mediaId: string,
  positionSeconds: number,
  totalSeconds?: number,
): Promise<TrainingConsumption> {
  const response = await fetch(`${API_BASE_URL}/training/consumption`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ media_id: mediaId, position_seconds: positionSeconds, total_seconds: totalSeconds }),
  });
  if (!response.ok) {
    throw new Error(`Failed to record consumption: ${response.statusText}`);
  }
  return response.json();
}

// Admin: tracks
export async function adminListTrainingTracks(): Promise<TrainingTrackFull[]> {
  const response = await fetch(`${API_BASE_URL}/training/tracks`, { headers: getHeaders() });
  if (!response.ok) throw new Error(`Failed to list tracks: ${response.statusText}`);
  return response.json();
}

export async function adminCreateTrainingTrack(data: Partial<TrainingTrackFull>): Promise<TrainingTrackFull> {
  const response = await fetch(`${API_BASE_URL}/training/tracks`, {
    method: 'POST', headers: getHeaders(), body: JSON.stringify(data),
  });
  if (!response.ok) {
    const e = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(e.detail || `Failed to create track: ${response.statusText}`);
  }
  return response.json();
}

export async function adminUpdateTrainingTrack(trackId: string, data: Partial<TrainingTrackFull>): Promise<TrainingTrackFull> {
  const response = await fetch(`${API_BASE_URL}/training/tracks/${trackId}`, {
    method: 'PATCH', headers: getHeaders(), body: JSON.stringify(data),
  });
  if (!response.ok) throw new Error(`Failed to update track: ${response.statusText}`);
  return response.json();
}

export async function adminDeleteTrainingTrack(trackId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/training/tracks/${trackId}`, {
    method: 'DELETE', headers: getHeaders(),
  });
  if (!response.ok) throw new Error(`Failed to delete track: ${response.statusText}`);
}

// Admin: courses
export async function adminCreateTrainingCourse(trackId: string, data: Partial<TrainingCourseFull>): Promise<TrainingCourseFull> {
  const response = await fetch(`${API_BASE_URL}/training/tracks/${trackId}/courses`, {
    method: 'POST', headers: getHeaders(), body: JSON.stringify(data),
  });
  if (!response.ok) {
    const e = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(e.detail || `Failed to create course: ${response.statusText}`);
  }
  return response.json();
}

export async function adminUpdateTrainingCourse(courseId: string, data: Partial<TrainingCourseFull>): Promise<TrainingCourseFull> {
  const response = await fetch(`${API_BASE_URL}/training/courses/${courseId}`, {
    method: 'PATCH', headers: getHeaders(), body: JSON.stringify(data),
  });
  if (!response.ok) throw new Error(`Failed to update course: ${response.statusText}`);
  return response.json();
}

export async function adminDeleteTrainingCourse(courseId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/training/courses/${courseId}`, {
    method: 'DELETE', headers: getHeaders(),
  });
  if (!response.ok) throw new Error(`Failed to delete course: ${response.statusText}`);
}

// Admin: media
export async function adminUploadTrainingMedia(
  courseId: string, file: File, title: string, kind: string,
): Promise<TrainingMedia> {
  const formData = new FormData();
  formData.append('file', file);
  formData.append('title', title);
  formData.append('kind', kind);
  const response = await fetch(`${API_BASE_URL}/training/courses/${courseId}/media`, {
    method: 'POST',
    headers: {
      'Authorization': getHeaders()['Authorization'] || '',
      'X-Dev-Role-Override': getHeaders()['X-Dev-Role-Override'] || '',
    },
    body: formData,
  });
  if (!response.ok) {
    const e = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(e.detail || `Failed to upload media: ${response.statusText}`);
  }
  return response.json();
}

export async function adminDeleteTrainingMedia(mediaId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/training/media/${mediaId}`, {
    method: 'DELETE', headers: getHeaders(),
  });
  if (!response.ok) throw new Error(`Failed to delete media: ${response.statusText}`);
}

// Admin: Academy catalog + analytics
export async function adminSyncTrainingCatalog(): Promise<AcademySync> {
  const response = await fetch(`${API_BASE_URL}/training/catalog/sync`, {
    method: 'POST', headers: getHeaders(),
  });
  if (!response.ok) throw new Error(`Failed to sync catalog: ${response.statusText}`);
  return response.json();
}

export async function adminAcademyCatalogStatus(): Promise<AcademyCatalogStatus> {
  const response = await fetch(`${API_BASE_URL}/training/catalog/status`, { headers: getHeaders() });
  if (!response.ok) throw new Error(`Failed to load catalog status: ${response.statusText}`);
  return response.json();
}

export async function adminSearchAcademyCatalog(q: string, limit = 25): Promise<AcademyCourse[]> {
  const params = new URLSearchParams({ q, limit: String(limit) });
  const response = await fetch(`${API_BASE_URL}/training/catalog/academy?${params}`, { headers: getHeaders() });
  if (!response.ok) throw new Error(`Failed to search the catalog: ${response.statusText}`);
  return response.json();
}

export async function adminAcademySuggestions(): Promise<AcademySuggestions> {
  const response = await fetch(`${API_BASE_URL}/training/catalog/suggestions`, { headers: getHeaders() });
  if (!response.ok) throw new Error(`Failed to load link suggestions: ${response.statusText}`);
  return response.json();
}

export async function adminLinkAcademyCourse(
  courseId: string, academyCourseId: number | null, adoptTitle = true,
): Promise<TrainingCourseFull> {
  const response = await fetch(`${API_BASE_URL}/training/courses/${courseId}/academy-link`, {
    method: 'POST', headers: getHeaders(),
    body: JSON.stringify({ academy_course_id: academyCourseId, adopt_title: adoptTitle }),
  });
  if (!response.ok) {
    const e = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(e.detail || `Failed to link course: ${response.statusText}`);
  }
  return response.json();
}

export async function adminTrainingConsumptionAnalytics(): Promise<CourseConsumptionRow[]> {
  const response = await fetch(`${API_BASE_URL}/training/analytics/consumption`, { headers: getHeaders() });
  if (!response.ok) throw new Error(`Failed to load analytics: ${response.statusText}`);
  return response.json();
}

export async function editRequestParameters(
  requestId: string,
  parameters: Record<string, unknown>,
  note?: string
): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/requests/${requestId}/edit-parameters`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ parameters, note }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to edit parameters: ${response.statusText}`);
  }
}

/**
 * Allowlist API
 */
export interface AllowlistEntry {
  id: string;
  resource_id: string;
  resource_type: string;
  workspace: string;
  justification: string;
  status: 'pending' | 'approved' | 'rejected';
  request_id?: string;
  approved_by?: string;
  expires_at?: string;
  created_at: string;
  updated_at: string;
}

export interface AllowlistCreate {
  resource_id: string;
  resource_type: string;
  workspace: string;
  justification: string;
  status?: 'pending' | 'approved' | 'rejected';
  request_id?: string;
  expires_at?: string;
}

export interface AllowlistUpdate {
  justification?: string;
  status?: 'pending' | 'approved' | 'rejected';
  expires_at?: string;
}

export async function getAllowlist(params?: { workspace?: string; resource_type?: string; status?: string }): Promise<AllowlistEntry[]> {
  const url = new URL(`${API_BASE_URL}/allowlist`, window.location.origin);
  if (params) {
    Object.entries(params).forEach(([key, value]) => {
      if (value) url.searchParams.append(key, value);
    });
  }
  
  const response = await fetch(url.toString(), {
    headers: getHeaders()
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to get allowlist: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function createAllowlistEntry(data: AllowlistCreate): Promise<AllowlistEntry> {
  const response = await fetch(`${API_BASE_URL}/allowlist`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to create allowlist entry: ${response.statusText}`);
  }
  return response.json();
}

export async function updateAllowlistEntry(id: string, data: AllowlistUpdate): Promise<AllowlistEntry> {
  const response = await fetch(`${API_BASE_URL}/allowlist/${id}`, {
    method: 'PUT',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to update allowlist entry: ${response.statusText}`);
  }
  return response.json();
}

export async function deleteAllowlistEntry(id: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/allowlist/${id}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) {
    throw new Error(`Failed to delete allowlist entry: ${response.statusText}`);
  }
}

// ---------------------------------------------------------------------------
// Tool Registry (dynamic agent tool governance)
// ---------------------------------------------------------------------------

export interface RegistryTool {
  id: string;
  tool_name: string;
  origin: 'local' | 'workflow' | 'mcp';
  /** Tool Registry section, e.g. "Data & catalog"; "MCP" for a discovered tool. */
  category: string;
  source_id: string | null;
  description: string | null;
  is_mutating: boolean;
  side_effect_class: string;
  enabled: boolean;
  enabled_for_main_agent: boolean;
  enabled_for_workflow_agent: boolean;
  enabled_for_workflow_execution: boolean;
  exposed_via_mcp: boolean;
  allowed_roles: string[];
  identity_mode: 'sp' | 'obo';
  /** Optional $-expression (see backend app/workflows/expr.py) evaluated against
   *  {result} to decide tool success. null = use the default envelope heuristics. */
  success_predicate: unknown | null;
  discovered_at: string | null;
  updated_at: string | null;
}

export interface McpSource {
  id: string;
  name: string;
  server_url: string;
  kind: string;
  enabled: boolean;
  default_identity_mode: 'sp' | 'obo';
  created_by: string | null;
  last_synced_at: string | null;
  last_sync_status: string | null;
  last_sync_error: string | null;
  last_tool_count: number | null;
}

export interface ToolRegistryData {
  tools: RegistryTool[];
  sources: McpSource[];
  source_kinds: string[];
  /** Section order for the Tool Registry page. */
  categories?: string[];
}

export interface RegistryToolUpdate {
  enabled?: boolean;
  enabled_for_main_agent?: boolean;
  enabled_for_workflow_agent?: boolean;
  enabled_for_workflow_execution?: boolean;
  exposed_via_mcp?: boolean;
  allowed_roles?: string[];
  identity_mode?: 'sp' | 'obo';
  is_mutating?: boolean;
  side_effect_class?: string;
  /** Send a $-expression object to set, or null to clear, the success check. */
  success_predicate?: unknown | null;
}

export interface McpSourceCreate {
  name: string;
  server_url: string;
  kind?: string;
  default_identity_mode?: 'sp' | 'obo';
}

export interface McpSourceQuickAdd extends McpSourceCreate {
  /** Enable newly-discovered read-only tools for the main agent immediately. */
  auto_enable_read_only?: boolean;
}

export interface McpQuickAddResult {
  source: McpSource;
  discovery: { ok: boolean; count: number; error: string | null };
  auto_enabled: number;
}

export interface AvailableMcpSource {
  name: string;
  server_url: string;
  kind: string;
  detail?: string;
  already_registered?: boolean;
}

export async function getToolRegistry(): Promise<ToolRegistryData> {
  const response = await fetch(`${API_BASE_URL}/tool-registry`, { headers: getHeaders() });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to load tool registry: ${response.status} ${errorText}`);
  }
  return response.json();
}

/** A portable copy of the Tool Registry's configuration, matched by tool and source name. */
export interface ToolRegistryBundle {
  format: string;
  exported_at?: string;
  sources: Record<string, unknown>[];
  tools: Record<string, unknown>[];
}

export interface ToolRegistryImportReport {
  dry_run: boolean;
  updated: { tool: string; changes: { field: string; from: unknown; to: unknown }[] }[];
  unchanged: number;
  skipped: { tool: string; reason: string }[];
  sources_created: string[];
  sources_updated: { name: string; fields: string[] }[];
  errors: { key: string | null; error: string }[];
}

export async function exportToolRegistryBundle(): Promise<ToolRegistryBundle> {
  const response = await fetch(`${API_BASE_URL}/tool-registry/export/bundle`, { headers: getHeaders() });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to export: ${response.status} ${errorText}`);
  }
  return response.json();
}

/** Apply a bundle's tool configuration here, all or nothing. `dryRun` only reports the changes. */
export async function importToolRegistryBundle(
  bundle: ToolRegistryBundle,
  opts: { dryRun?: boolean } = {},
): Promise<ToolRegistryImportReport> {
  const response = await fetch(`${API_BASE_URL}/tool-registry/import/bundle`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ bundle, dry_run: opts.dryRun ?? false }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to import: ${response.statusText}`);
  }
  return response.json();
}

export async function updateRegistryTool(id: string, data: RegistryToolUpdate): Promise<RegistryTool> {
  const response = await fetch(`${API_BASE_URL}/tool-registry/${id}`, {
    method: 'PUT',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to update tool: ${response.statusText}`);
  }
  return response.json();
}

export async function syncLocalTools(): Promise<{ ok: boolean; inserted: number }> {
  const response = await fetch(`${API_BASE_URL}/tool-registry/sync-local`, {
    method: 'POST',
    headers: getHeaders(),
  });
  if (!response.ok) {
    throw new Error(`Failed to sync local tools: ${response.statusText}`);
  }
  return response.json();
}

export async function createMcpSource(data: McpSourceCreate): Promise<McpSource> {
  const response = await fetch(`${API_BASE_URL}/tool-registry/sources`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to create source: ${response.statusText}`);
  }
  return response.json();
}

export interface AvailableMcpSources {
  sources: AvailableMcpSource[];
  /** Per-kind discovery failures (connections / genie / apps), verbatim from the SDK. */
  errors?: string[];
  /** Identity the workspace was listed as: 'obo' (the caller) or 'sp'. */
  identity?: 'obo' | 'sp';
}

export async function getAvailableMcpSources(): Promise<AvailableMcpSources> {
  const response = await fetch(`${API_BASE_URL}/tool-registry/sources/available`, { headers: getHeaders() });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to list available sources: ${response.statusText}`);
  }
  return response.json();
}

export async function quickAddMcpSource(data: McpSourceQuickAdd): Promise<McpQuickAddResult> {
  const response = await fetch(`${API_BASE_URL}/tool-registry/sources/quick-add`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to add source: ${response.statusText}`);
  }
  return response.json();
}

export async function updateMcpSource(id: string, data: Partial<McpSourceCreate> & { enabled?: boolean }): Promise<McpSource> {
  const response = await fetch(`${API_BASE_URL}/tool-registry/sources/${id}`, {
    method: 'PUT',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to update source: ${response.statusText}`);
  }
  return response.json();
}

export async function deleteMcpSource(id: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/tool-registry/sources/${id}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) {
    throw new Error(`Failed to delete source: ${response.statusText}`);
  }
}

export async function syncMcpSource(id: string): Promise<{ ok: boolean; count: number; error: string | null }> {
  const response = await fetch(`${API_BASE_URL}/tool-registry/sources/${id}/sync`, {
    method: 'POST',
    headers: getHeaders(),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to sync source: ${response.statusText}`);
  }
  return response.json();
}

export interface MetricKpi {
  name: string;
  /** Measure identifier to pass to MEASURE() for live values. */
  measure?: string;
  /** The measure's `format` block from the metric view YAML, if any. */
  format?: { type?: string; currency_code?: string } | null;
  value?: string | null;
  trend?: string | null;
  formula?: string;
  aggregation?: string;
  unit?: string;
  dimensions?: string[];
  description?: string;
}

/**
 * An asset's `data_quality` JSON: free-form metrics from the catalog sync, plus
 * the Sentinel certification pass's failed-rule summary. `reliability` is the
 * legacy signal from before `failed_rule_count` (a number or a stringified one).
 */
export interface DataQuality {
  failed_rule_count?: number;
  failed_rules?: unknown[];
  reliability?: number | string;
  [metric: string]: unknown;
}

/** One weighted signal behind an asset's star rating; `score` is 0..1, or null when unknown. */
export interface AssetRatingSignal {
  key: 'certified' | 'quality' | 'popularity' | 'freshness' | 'documented' | 'owner';
  label: string;
  weight: number;
  score: number | null;
}

/** ADOC data-quality roll-up from the catalog sync: latest result per rule in the rating window. */
export interface AssetQualitySummary {
  pass_rate: number | null;
  rules: number;
  failed: number;
  last_checked: string | null;
  failing: DqFailedRule[];
}

/**
 * Discover star rating, computed from admin-set weights when the list is served.
 * `stars` (0–5, half steps) is null when the known signals carry too little of
 * the weight (`enough_data` false) or every weight is zero.
 */
export interface AssetRating {
  stars: number | null;
  score: number | null;
  enough_data: boolean;
  known_weight_share: number;
  signals: AssetRatingSignal[];
  facts: {
    certified: boolean;
    quality: AssetQualitySummary | null;
    /** Distinct people who read it in the window; null when lineage couldn't be read. */
    readers: number | null;
    dashboards: number | null;
    lookback_days: number | null;
    /** When the table's data last changed. */
    last_altered: string | null;
    computed_at: string | null;
  };
}

/**
 * `GET /data-assets` row. The contract/quality/SLA/sync fields are always sent
 * for cached assets but optional here, because Discover maps workspace objects
 * (dashboards, jobs, apps, Genie spaces) onto this shape without them.
 */
export interface DataAsset {
  id: string;
  catalog: string;
  schema_name: string;
  table_name: string;
  type: string;
  description: string | null;
  owner: string | null;
  /** Databricks Discover domain tag keys, direct or inherited (a subdomain's parent included). */
  domains: string[];
  /** Discover subdomain tag keys, e.g. `supplychain/procurement`. */
  subdomains: string[];
  tags: string[];
  certified: boolean;
  contract_url?: string | null;
  data_quality?: DataQuality | null;
  certification_violations?: string[] | null;
  sla?: string | null;
  kpis?: MetricKpi[] | null;
  upstream_tables?: Array<{ name: string; fqn: string; schema: string; type: string; description?: string }> | null;
  downstream_dashboards?: Array<{ id: string; name: string; type: string; description?: string; owner?: string; views?: number; updated_at?: string; url?: string | null; workspace_id?: string | null; workspace_name?: string | null }> | null;
  created_at?: string | null;
  last_synced_at?: string;
  /** Star rating; absent on workspace objects (dashboards, apps) mapped onto this shape. */
  rating?: AssetRating | null;
}

/** A Discover domain icon, as set in Databricks (Discover → Domains). */
export interface DomainIcon {
  name?: string;
  color?: string;
}

/** Shared by domains and subdomains: what Databricks Discover says about them. */
interface DomainSummary {
  /** Display name: the tag key for a domain, the part after `parent/` for a subdomain. */
  label: string;
  domain_id: string | null;
  tag_key: string | null;
  subtitle: string | null;
  description: string | null;
  icon: DomainIcon | null;
  technical_owners: string[];
  business_owners: string[];
}

export interface SubdomainMeta extends DomainSummary {
  name: string;
  metric_views_count: number;
  tables_count: number;
  metric_views: string[];
  schemas: string[];
  kpis?: MetricKpi[];
}

/** `domain` key of the catch-all card for assets in no Discover domain. */
export const OTHER_DOMAIN = '__other__';

export interface DomainHierarchy extends DomainSummary {
  /** Filter key: the domain's tag key, or `OTHER_DOMAIN`. */
  domain: string;
  subdomain_count: number;
  // False when no subdomain holds assets.
  has_subdomains?: boolean;
  metric_view_count: number;
  table_count: number;
  dashboard_count: number;
  subdomains: SubdomainMeta[];
}

export type LegacyStatus = 'Active' | 'Migrating' | 'Deprecated';

/** A legacy (e.g. Tableau) dashboard and the metric view that replaces it. Domain/subdomain come from the view. */
export interface LegacyMapping {
  id: string;
  dashboard: string;
  description: string | null;
  status: LegacyStatus;
  owner: string | null;
  url: string | null;
  metric_view_id: string;
  metric_view: string;
  metric_view_description: string | null;
  domains: string[];
  subdomains: string[];
  /** False when the mapped view is no longer in the catalog. */
  in_catalog: boolean;
  /** Set when a hide-from-Discover tag key is configured; true = its metric view is hidden. */
  hidden_from_discover?: boolean;
  updated_by: string | null;
  updated_at: string;
}

export interface LegacyMappingInput {
  dashboard: string;
  /** Metric view full name, or its table name if unique. */
  metric_view: string;
  status: LegacyStatus;
  owner?: string | null;
  description?: string | null;
  url?: string | null;
}

export interface LegacyMappingImportResult {
  created: number;
  skipped: number;
  errors: Array<{ row: number; error: string }>;
}

export async function getDomainHierarchy(): Promise<DomainHierarchy[]> {
  const response = await fetch(`${API_BASE_URL}/data-assets/domains`, {
    headers: getHeaders(),
  });
  if (!response.ok) {
    throw new Error(`Failed to fetch domain hierarchy: ${response.status}`);
  }
  return response.json();
}

export async function getLegacyMappings(params?: {
  domain?: string;
  subdomain?: string;
  status?: string;
  /** Legacy dashboard admins only: also return mappings whose metric view is hidden from Discover. */
  include_hidden?: boolean;
}): Promise<LegacyMapping[]> {
  const url = new URL(`${API_BASE_URL}/legacy-dashboards`, window.location.origin);
  if (params?.domain) url.searchParams.append('domain', params.domain);
  if (params?.subdomain) url.searchParams.append('subdomain', params.subdomain);
  if (params?.status) url.searchParams.append('status', params.status);
  if (params?.include_hidden) url.searchParams.append('include_hidden', 'true');
  const response = await fetch(url.toString(), {
    headers: getHeaders(),
  });
  if (!response.ok) {
    throw new Error(`Failed to fetch legacy mappings: ${response.status}`);
  }
  return response.json();
}

/** FastAPI error detail as one readable line (validation errors arrive as a list). */
async function legacyError(response: Response, action: string): Promise<Error> {
  const body = await response.json().catch(() => null);
  const detail = body?.detail;
  if (Array.isArray(detail)) {
    return new Error(detail.map((d: { loc?: unknown[]; msg?: string }) => `${d.loc?.slice(-1)[0] ?? 'field'}: ${d.msg}`).join('; '));
  }
  // statusText is empty over HTTP/2, so fall back to the status code.
  return new Error(detail || `Failed to ${action}: ${response.statusText || `HTTP ${response.status}`}`);
}

export async function createLegacyMapping(data: LegacyMappingInput): Promise<LegacyMapping> {
  const response = await fetch(`${API_BASE_URL}/legacy-dashboards`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) throw await legacyError(response, 'add mapping');
  return response.json();
}

export async function updateLegacyMapping(id: string, data: LegacyMappingInput): Promise<LegacyMapping> {
  const response = await fetch(`${API_BASE_URL}/legacy-dashboards/${encodeURIComponent(id)}`, {
    method: 'PUT',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) throw await legacyError(response, 'save mapping');
  return response.json();
}

export async function deleteLegacyMapping(id: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/legacy-dashboards/${encodeURIComponent(id)}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) throw await legacyError(response, 'delete mapping');
}

export async function importLegacyMappings(rows: Array<Record<string, string>>): Promise<LegacyMappingImportResult> {
  const response = await fetch(`${API_BASE_URL}/legacy-dashboards/import`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ rows }),
  });
  if (!response.ok) throw await legacyError(response, 'import mappings');
  return response.json();
}

export type MetricUpstreamTable = NonNullable<DataAsset['upstream_tables']>[number];

/** Why a metric view's detail couldn't be read for the current user. */
export type MetricViewUnavailableReason = 'not_found' | 'no_warehouse' | 'no_obo' | 'permission_denied' | 'error';

export interface MetricViewDetail {
  available: boolean;
  reason: MetricViewUnavailableReason | null;
  kpis: MetricKpi[];
  upstream_tables: MetricUpstreamTable[];
  values: Record<string, string | number | null>;
  error: string | null;
  error_kind?: string | null;
}

export type MetricViewDefinition = Omit<MetricViewDetail, 'values' | 'error_kind'>;

/** KPIs and source tables for a batch of metric views (no values), read as the current user. */
export async function getMetricViewDefinitions(assetIds: string[]): Promise<Record<string, MetricViewDefinition>> {
  const response = await fetch(`${API_BASE_URL}/data-assets/metric_views/definitions`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ asset_ids: assetIds }),
  });
  if (!response.ok) {
    throw new Error(`Failed to fetch metric view definitions: ${response.status}`);
  }
  return (await response.json()).definitions;
}

/** A metric view's KPIs, source tables and current values, read as the current user. */
export async function getMetricViewDetail(assetId: string): Promise<MetricViewDetail> {
  const url = new URL(`${API_BASE_URL}/data-assets/metric_views/detail`, window.location.origin);
  url.searchParams.append('asset_id', assetId);
  const response = await fetch(url.toString(), { headers: getHeaders() });
  if (!response.ok) {
    throw new Error(`Failed to fetch metric view detail: ${response.status}`);
  }
  return response.json();
}

export async function getMetricViews(params?: { domain?: string; subdomain?: string; query?: string; certified?: boolean }): Promise<DataAsset[]> {
  const url = new URL(`${API_BASE_URL}/data-assets/metric_views`, window.location.origin);
  if (params?.domain) url.searchParams.append('domain', params.domain);
  if (params?.subdomain) url.searchParams.append('subdomain', params.subdomain);
  if (params?.query) url.searchParams.append('query', params.query);
  if (params?.certified !== undefined) url.searchParams.append('certified', String(params.certified));
  const response = await fetch(url.toString(), {
    headers: getHeaders(),
  });
  if (!response.ok) {
    throw new Error(`Failed to fetch metric views: ${response.status}`);
  }
  return response.json();
}

export async function getDataAssets(params?: { domain?: string; certified?: boolean; certification_only?: boolean; limit?: number; offset?: number }): Promise<DataAsset[]> {
  const url = new URL(`${API_BASE_URL}/data-assets`, window.location.origin);
  if (params?.domain) {
    url.searchParams.append('domain', params.domain);
  }
  if (params?.certified !== undefined) {
    url.searchParams.append('certified', String(params.certified));
  }
  if (params?.certification_only !== undefined) {
    url.searchParams.append('certification_only', String(params.certification_only));
  }
  if (params?.limit !== undefined) {
    url.searchParams.append('limit', String(params.limit));
  }
  if (params?.offset !== undefined) {
    url.searchParams.append('offset', String(params.offset));
  }
  
  const response = await fetch(url.toString(), {
    headers: getHeaders()
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to get data assets: ${response.status} ${errorText}`);
  }
  return response.json();
}

export interface AccessibleAssetsResponse {
  /** Whether real entitlement data could be computed (needs OBO + warehouse). */
  available: boolean;
  mode: string;
  accessible_ids: string[];
}

/**
 * Returns the IDs of catalog assets the current user can actually access,
 * computed server-side from Unity Catalog as the user (OBO). When `available`
 * is false the caller should hide the "Accessible to me" filter rather than
 * present a fabricated result.
 */
export async function getAccessibleAssetIds(): Promise<AccessibleAssetsResponse> {
  const response = await fetch(`${API_BASE_URL}/data-assets/accessible`, {
    headers: getHeaders(),
  });
  if (!response.ok) {
    return { available: false, mode: 'unavailable', accessible_ids: [] };
  }
  return response.json();
}

// A single per-rule evaluation from the OPA data_certification policy. Shared by
// the Sentinel run report and the ODCS certification checklist so both render an
// identical view (DRY).
export interface CertificationRuleResult {
  id: string;
  description?: string;
  category?: string;
  passed: boolean;
  messages?: string[];
}

export interface DataContract {
  id: string;
  dataset_id: string;
  yaml_content: string;
  version: number;
  is_active: boolean;
  created_at: string;
  created_by: string | null;
  // Asset fields
  catalog?: string | null;
  schema_name?: string | null;
  table_name?: string | null;
  data_quality?: DataQuality | null;
  certification_violations?: string[] | null;
  certification_rule_results?: CertificationRuleResult[] | null;
  certified?: boolean;
  last_synced_at?: string | null;
}

export async function getDataContracts(): Promise<DataContract[]> {
  const url = new URL(`${API_BASE_URL}/data-contracts`, window.location.origin);
  const response = await fetch(url.toString(), {
    headers: getHeaders()
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to get data contracts: ${response.status} ${errorText}`);
  }
  return response.json();
}

export interface ReportDataIssueResult {
  request_id: string;
  status: string;
  /** What the report was filed against, e.g. `catalog.schema.table`. */
  asset: string;
  /** Who the report names as the data's owner. */
  owner: string;
}

/** Report a problem with a data asset: starts the data issue workflow (an email, then a task for the team). */
export async function reportDataIssue(assetId: string, summary: string, details?: string): Promise<ReportDataIssueResult> {
  const response = await fetch(`${API_BASE_URL}/data-assets/report-issue`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ asset_id: assetId, summary, details: details || null }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    // FastAPI validation errors come back as a list; show a plain sentence instead.
    const detail = typeof error.detail === 'string' ? error.detail : 'Please describe the problem in a few words.';
    throw new Error(detail || `Failed to report the issue: ${response.statusText}`);
  }
  return response.json();
}

/** A subdomain a data asset can be claimed into (Discover "Claim this data"). */
export interface ClaimTarget {
  /** The subdomain's tag key, e.g. `Supply Chain/Procurement`. */
  tag_key: string;
  name: string;
  /** The parent domain's tag key and name. */
  domain: string;
  domain_label: string;
  /** Business owners' names. */
  owners: string[];
  /** The signed-in user owns it (directly or through a group). */
  yours: boolean;
  /** It has no business owner; claiming into it makes the claimer one. */
  unowned: boolean;
  claimable: boolean;
  why_not: string | null;
}

/** A subdomain the asset is in, and whether the signed-in user can release it from there. */
export interface ClaimedSubdomain {
  tag_key: string;
  name: string;
  domain: string | null;
  owners: string[];
  yours: boolean;
  /** The asset carries the subdomain tag itself (not inherited from its schema or catalog). */
  direct: boolean;
  releasable: boolean;
  why_not: string | null;
}

export interface ClaimRequestSummary {
  request_id: string;
  action: 'claim' | 'release' | null;
  subdomain: string | null;
  status: string;
  requested_by: string | null;
  /** For an approved claim not yet visible: the metadata sync's state for the asset. */
  apply_status?: string | null;
  apply_error?: string | null;
}

export interface ClaimOptions {
  asset_id: string;
  /** `claim` (no subdomain yet), `release` (in one), or null when neither applies. */
  action: 'claim' | 'release' | null;
  /** Why nothing can be done, when that's the case. */
  reason: string | null;
  domains: { tag_key: string; label: string }[];
  subdomains: ClaimedSubdomain[];
  targets: ClaimTarget[];
  /** An open claim or release request for this asset. */
  pending: ClaimRequestSummary | null;
  /** The last approved request, when the catalog doesn't show its result yet. */
  awaiting_sync: ClaimRequestSummary | null;
}

export interface ClaimDataResult {
  request_id: string;
  status: string;
  action: 'claim' | 'release';
  subdomain: string;
}

async function claimError(response: Response, fallback: string): Promise<Error> {
  const error = await response.json().catch(() => ({ detail: response.statusText }));
  return new Error(typeof error.detail === 'string' && error.detail ? error.detail : fallback);
}

/** What the signed-in user can do about a data asset's claim: claim it into a subdomain, or release it. */
export async function getClaimOptions(assetId: string): Promise<ClaimOptions> {
  const response = await fetch(`${API_BASE_URL}/data-assets/claim?asset_id=${encodeURIComponent(assetId)}`, {
    headers: getHeaders(),
  });
  if (!response.ok) throw await claimError(response, 'Could not check who owns this data.');
  return response.json();
}

/** File a "Claim this data" or "Release claim" request (the data claim workflow). */
export async function claimData(
  assetId: string, action: 'claim' | 'release', subdomain: string, reason?: string,
): Promise<ClaimDataResult> {
  const response = await fetch(`${API_BASE_URL}/data-assets/claim`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ asset_id: assetId, action, subdomain, reason: reason || null }),
  });
  if (!response.ok) throw await claimError(response, 'Could not send the request. Please try again.');
  return response.json();
}

export async function getContractHistory(datasetId: string): Promise<DataContract[]> {
  const url = new URL(`${API_BASE_URL}/data-contracts/${datasetId}`, window.location.origin);
  const response = await fetch(url.toString(), {
    headers: getHeaders()
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to get contract history: ${response.status} ${errorText}`);
  }
  return response.json();
}

// --- Certification detail (the per-data-set drawer) ---
// Mirrors CertificationDetailResponse in backend/app/api/v1/data_contracts.py.

export interface CertificationCheckRef {
  id: string | null;
  description: string | null;
  category: string;
  messages: string[];
}

export interface DqFailedRule {
  rule?: string;
  rule_type?: string | null;
  table?: string | null;
  asset?: string | null;
  column?: string | null;
  dimension?: string | null;
  score?: number | null;
  threshold?: number | null;
  rows_failed?: number | null;
}

export type CertificationTableStatus = 'pass' | 'fail' | 'not_scanned';

export interface CertificationTableOutcome {
  name: string;
  catalog: string | null;
  schema_name: string | null;
  table: string;
  type: string | null;
  exists: boolean | null;
  certified: boolean | null;
  tags: Record<string, string>;
  status: CertificationTableStatus;
  failed_checks: CertificationCheckRef[];
  dq_failed_rules: DqFailedRule[];
}

export interface CertificationRun {
  request_id: string;
  run_at: string | null;
  passed: boolean;
  failed_count: number;
  total_count: number;
  failed_checks: CertificationCheckRef[];
}

export interface CertificationChange {
  kind: 'first' | 'change';
  request_id: string;
  run_at: string | null;
  failed_count: number;
  newly_failing: CertificationCheckRef[];
  resolved: CertificationCheckRef[];
}

export interface CertificationDetail {
  dataset_id: string;
  name: string;
  certified: boolean;
  last_policy_run: string | null;
  overview: {
    data_product: string | null;
    domain: string | null;
    status: string | null;
    odcs_version: string | null;
    purpose: string | null;
    usage: string | null;
    limitations: string | null;
    tables: string[];
    parse_error: string | null;
  };
  categories: { category: string; status: 'pass' | 'fail'; passed: number; failed: number }[];
  tables: CertificationTableOutcome[];
  dataset_checks: CertificationCheckRef[];
  rule_results: CertificationRuleResult[];
  certification_violations: string[] | null;
  data_quality: { failed_rule_count?: number | null; failed_rules?: DqFailedRule[] };
  contract: { version: number | null; created_at: string | null; created_by: string | null };
  history: {
    runs: CertificationRun[];
    changes: CertificationChange[];
    contract_versions: { version: number; created_at: string | null; created_by: string | null; is_active: boolean }[];
  };
}

export async function getCertificationDetail(datasetId: string): Promise<CertificationDetail> {
  const url = new URL(`${API_BASE_URL}/data-contracts/${encodeURIComponent(datasetId)}/detail`, window.location.origin);
  const response = await fetch(url.toString(), {
    headers: getHeaders()
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to get certification detail: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function createDataContract(datasetId: string, yamlContent: string): Promise<DataContract> {
  const response = await fetch(`${API_BASE_URL}/data-contracts`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ dataset_id: datasetId, yaml_content: yamlContent })
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to create data contract: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function syncDataContracts(datasetId?: string): Promise<{ status: string, message: string }> {
  const url = datasetId ? `${API_BASE_URL}/data-contracts/sync?dataset_id=${encodeURIComponent(datasetId)}` : `${API_BASE_URL}/data-contracts/sync`;
  const response = await fetch(url, {
    method: 'POST',
    headers: getHeaders()
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(errorText || `Failed to sync data contracts: ${response.statusText}`);
  }
  return response.json();
}

export async function deleteDataContract(datasetId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/data-contracts/${datasetId}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to delete data contract: ${response.status} ${errorText}`);
  }
}

// Streams the XLSX certification report and triggers a browser download.
export async function downloadCertificationReport(): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/data-contracts/certification-report`, {
    headers: getHeaders(),
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(errorText || `Failed to generate report: ${response.statusText}`);
  }
  const blob = await response.blob();
  const disposition = response.headers.get('Content-Disposition') || '';
  const match = disposition.match(/filename="?([^"]+)"?/);
  const filename = match ? match[1] : 'data-certification-report.xlsx';
  const objectUrl = window.URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = objectUrl;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.URL.revokeObjectURL(objectUrl);
}

export interface OdpsDocument {
  id: string;
  name: string;
  yaml_content: string;
  version: number;
  is_active: boolean;
  created_at: string;
  created_by: string | null;
}

export async function getOdpsList(): Promise<OdpsDocument[]> {
  const url = new URL(`${API_BASE_URL}/odps`, window.location.origin);
  const response = await fetch(url.toString(), {
    headers: getHeaders()
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to get ODPS list: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function draftOdps(datasetIds: string[], openapiUrls: string[], name: string): Promise<{ status: string, yaml_content: string }> {
  const response = await fetch(`${API_BASE_URL}/odps/draft`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ dataset_ids: datasetIds, openapi_urls: openapiUrls, name })
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to draft ODPS: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function saveOdps(name: string, yamlContent: string): Promise<OdpsDocument> {
  const response = await fetch(`${API_BASE_URL}/odps`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ name, yaml_content: yamlContent })
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to save ODPS: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function getOdpsHistory(odpsId: string): Promise<OdpsDocument[]> {
  const url = new URL(`${API_BASE_URL}/odps/${odpsId}`, window.location.origin);
  const response = await fetch(url.toString(), {
    headers: getHeaders()
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to get ODPS history: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function deleteOdps(odpsId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/odps/${odpsId}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to delete ODPS: ${response.status} ${errorText}`);
  }
}

export async function checkPolicy(datasetId: string): Promise<{ status: string, message: string }> {
  const response = await fetch(`${API_BASE_URL}/data-contracts/${datasetId}/check-policy`, {
    method: 'POST',
    headers: getHeaders()
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(errorText || `Failed to check policy: ${response.statusText}`);
  }
  return response.json();
}

export interface ScheduleInfo {
  cron: string;
  next_run: string | null;
}

export interface SystemSchedules {
  enforcement_sentinel: ScheduleInfo;
  data_asset_sync: ScheduleInfo;
  contract_sync: ScheduleInfo;
  event_sync: ScheduleInfo;
}

export async function getSystemSchedules(): Promise<SystemSchedules> {
  const response = await fetch(`${API_BASE_URL}/system/schedules`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to get schedules: ${response.status} ${errorText}`);
  }
  return response.json();
}

// `/data-assets/databricks/*` rows: plain dicts built in
// backend/app/api/v1/data_assets.py (no Pydantic model). Names come straight
// from the workspace and can be null.

/** Discover domains a dashboard, app or Genie space is tagged with in its workspace. */
interface WorkspaceDomains {
  domains?: string[];
  subdomains?: string[];
}

/** A catalog asset a dashboard reads, from the catalog sync's lineage. */
export interface DashboardSourceRef {
  id: string;
  name: string;
  type: 'metric_view' | 'table';
}

export interface WorkspaceDashboard extends WorkspaceDomains {
  id: string;
  name: string | null;
  type: 'dashboard';
  path?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  /** The metric views (first) and tables this dashboard reads. */
  built_on?: DashboardSourceRef[];
}

export interface WorkspaceJob {
  id: string;
  name: string | null;
  type: 'job';
  creator?: string | null;
}

export interface WorkspaceApp extends WorkspaceDomains {
  id: string;
  name: string;
  type: 'app';
  creator?: string | null;
  description?: string | null;
  url?: string | null;
  thumbnail_url?: string | null;
  updated_at?: string | null;
}

export interface WorkspaceGenieSpace extends WorkspaceDomains {
  id: string;
  name: string | null;
  type: 'genie_space';
  description?: string | null;
}

export async function getDatabricksDashboards(): Promise<WorkspaceDashboard[]> {
  const response = await fetch(`${API_BASE_URL}/data-assets/databricks/dashboards`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get dashboards: ${response.statusText}`);
  }
  return response.json();
}

export async function getDatabricksJobs(): Promise<WorkspaceJob[]> {
  const response = await fetch(`${API_BASE_URL}/data-assets/databricks/jobs`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get jobs: ${response.statusText}`);
  }
  return response.json();
}

export async function getDatabricksApps(): Promise<WorkspaceApp[]> {
  const response = await fetch(`${API_BASE_URL}/data-assets/databricks/apps`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get apps: ${response.statusText}`);
  }
  return response.json();
}

export async function getDatabricksGenieSpaces(): Promise<WorkspaceGenieSpace[]> {
  const response = await fetch(`${API_BASE_URL}/data-assets/databricks/genie_spaces`, {
    headers: getHeaders()
  });
  if (!response.ok) {
    throw new Error(`Failed to get genie spaces: ${response.statusText}`);
  }
  return response.json();
}

export interface LineageNeighbor {
  name: string;
  catalog_name?: string | null;
  schema_name?: string | null;
  table_name?: string | null;
  table_type?: string | null;
}

export type DatabricksMetadataErrorKind =
  | 'not_found'
  | 'permission_denied'
  /** The app's sign-in token isn't allowed to call this Databricks API at all. */
  | 'scope_missing'
  | 'error'
  | null;

export interface TableLineageResponse {
  table_name: string;
  upstreams: LineageNeighbor[];
  downstreams: LineageNeighbor[];
  error?: string | null;
  error_kind?: DatabricksMetadataErrorKind;
  /**
   * Where the neighbours came from when the live lineage API couldn't be used:
   * the lineage system table (queried as the user) or the catalog sync's record.
   */
  source?: 'system_table' | 'catalog_cache' | null;
  /** When the catalog sync recorded `catalog_cache` lineage (ISO time). */
  as_of?: string | null;
  /** Notebooks, jobs, dashboards, queries and pipelines that read the table. */
  consumers?: LineageConsumer[];
}

export type LineageConsumerType =
  | 'dashboard' | 'legacy_dashboard' | 'notebook' | 'job' | 'pipeline' | 'query' | string;

export interface LineageConsumer {
  type: LineageConsumerType;
  id: string;
  name: string;
  workspace_id: string | null;
  workspace_name?: string | null;
  /** Link into the workspace it lives in; null when that isn't known. */
  url: string | null;
  last_seen?: string | null;
}

/** One privilege a principal holds on an asset; `inherited_from` names the catalog or schema it comes from. */
export interface AssetPrivilege {
  privilege: string;
  inherited_from: string | null;
}

/** A group, user or service principal holding grants on an asset. */
export interface AssetGrant {
  principal: string;
  principal_type: 'group' | 'user' | 'service_principal';
  display_name: string;
  privileges: AssetPrivilege[];
  /** The principal is the viewer or one of their groups. */
  yours: boolean;
  /** Holds SELECT or ALL PRIVILEGES. */
  can_read: boolean;
}

/**
 * Who can access an asset. `unity_catalog` is complete (the viewer may list
 * grants); `access_rules` lists only grants made through the access rules and
 * `note` says why.
 */
export interface AssetAccessResponse {
  table_name: string;
  source: 'unity_catalog' | 'access_rules' | null;
  complete: boolean;
  note: string | null;
  owner: string | null;
  you_own_it: boolean;
  grants: AssetGrant[];
  error?: string | null;
  error_kind?: string | null;
}

/** The grants on a table, view or metric view, and which of them are the viewer's. */
export async function getAssetAccess(tableName: string): Promise<AssetAccessResponse> {
  const response = await fetch(
    `${API_BASE_URL}/data-assets/databricks/access?table_name=${encodeURIComponent(tableName)}`,
    { headers: getHeaders() }
  );
  if (!response.ok) {
    throw new Error(`Failed to fetch access for ${tableName}: ${response.status}`);
  }
  return response.json();
}

/**
 * Fetch immediate (1-hop) upstream/downstream tables for a UC table FQN.
 * Backed by Databricks' lineage-tracking API; returns empty arrays when the
 * table has no recorded lineage or when the call fails.
 */
export async function getTableLineage(tableName: string): Promise<TableLineageResponse> {
  const response = await fetch(
    `${API_BASE_URL}/data-assets/databricks/lineage?table_name=${encodeURIComponent(tableName)}`,
    { headers: getHeaders() }
  );
  if (!response.ok) {
    throw new Error(`Failed to get table lineage: ${response.statusText}`);
  }
  return response.json();
}

export interface TableColumn {
  name: string;
  type?: string | null;
  comment?: string | null;
  nullable?: boolean | null;
  position?: number | null;
}

export interface TableDetailsResponse {
  table_name: string;
  comment?: string | null;
  table_type?: string | null;
  data_source_format?: string | null;
  owner?: string | null;
  created_at?: number | string | null;
  updated_at?: number | string | null;
  columns: TableColumn[];
  tags: Record<string, string | null>;
  error?: string | null;
  error_kind?: DatabricksMetadataErrorKind;
}

/**
 * Fetch full Unity Catalog metadata (columns, comment, owner, tags) for a
 * UC table. Used by the Discover page Schema tab for tables without a
 * data contract.
 */
export async function getTableDetails(tableName: string): Promise<TableDetailsResponse> {
  const response = await fetch(
    `${API_BASE_URL}/data-assets/databricks/table?table_name=${encodeURIComponent(tableName)}`,
    { headers: getHeaders() }
  );
  if (!response.ok) {
    throw new Error(`Failed to get table details: ${response.statusText}`);
  }
  return response.json();
}

export type TablePreviewErrorKind =
  | 'not_found'
  | 'permission_denied'
  | 'broken_dependency'
  | 'schema_changed'
  | 'no_warehouse'
  | 'no_obo'
  | 'error'
  | null;

export interface TablePreviewColumn {
  name: string;
  /** SQL type from the result set, e.g. `BIGINT`, `DECIMAL(10,2)`; null if unknown. */
  type: string | null;
}

/** A cell as the SQL warehouse returns it: values arrive as strings (or null). */
export type TablePreviewCell = string | number | boolean | null | Record<string, unknown> | unknown[];

export interface TablePreviewResponse {
  table_name: string;
  columns: TablePreviewColumn[];
  /** One array per row, aligned with `columns`. */
  rows: TablePreviewCell[][];
  row_count: number;
  /** Rows requested; `truncated` is true when the table may have more. */
  limit: number;
  truncated: boolean;
  error: string | null;
  error_kind: TablePreviewErrorKind;
}

/**
 * Sample rows of a UC table or view, read as the signed-in user on the SQL
 * warehouse (capped by the admin's preview row limit). Failures come back as
 * HTTP 200 with `error` / `error_kind`.
 */
export async function getTablePreview(tableName: string, limit?: number): Promise<TablePreviewResponse> {
  const params = new URLSearchParams({ table_name: tableName });
  if (limit !== undefined) params.set('limit', String(limit));
  const response = await fetch(`${API_BASE_URL}/data-assets/databricks/table/preview?${params}`, {
    headers: getHeaders(),
  });
  if (!response.ok) {
    throw new Error(`Failed to load data preview: ${response.statusText}`);
  }
  return response.json();
}

/** Why a section of the table summary couldn't be read. `not_supported`: views have no storage detail. */
export type TableSummaryErrorKind = TablePreviewErrorKind | 'not_supported' | 'scope_missing';

export interface TableForeignKey {
  name: string;
  columns: string[];
  /** The referenced table's full name, when the user can see it. */
  references: string | null;
  referenced_columns: string[];
}

export interface TableSummaryResponse {
  table_name: string;
  available: boolean;
  reason: 'no_warehouse' | 'no_obo' | 'not_found' | null;
  format: string | null;
  size_bytes: number | null;
  num_files: number | null;
  /** When the table's data last changed (not its metadata, not the catalog sync). */
  last_modified: string | null;
  created_at: string | null;
  partition_columns: string[];
  clustering_columns: string[];
  column_count: number | null;
  /** Column name → tag key → value; key-only tags have a null value. */
  column_tags: Record<string, Record<string, string | null>>;
  primary_key: { name: string; columns: string[] } | null;
  foreign_keys: TableForeignKey[];
  errors: Partial<Record<'detail' | 'columns' | 'column_tags' | 'constraints',
    { error: string; error_kind: TableSummaryErrorKind }>>;
}

/**
 * Storage detail, column count, column tags and keys of a table, read as the
 * signed-in user. Each section fails on its own into `errors`.
 */
export async function getTableSummary(tableName: string): Promise<TableSummaryResponse> {
  const params = new URLSearchParams({ table_name: tableName });
  const response = await fetch(`${API_BASE_URL}/data-assets/databricks/table/summary?${params}`, {
    headers: getHeaders(),
  });
  if (!response.ok) {
    throw new Error(`Failed to load table summary: ${response.statusText}`);
  }
  return response.json();
}

export interface ModeledInMetricView {
  id: string;
  name: string;
  catalog: string;
  schema: string;
  description: string | null;
  certified: boolean;
}

export interface TableModeledInResponse {
  table_name: string;
  metric_views: ModeledInMetricView[];
  /** Definitions read; `unreadable` ones the user can't see aren't listed. */
  checked: number;
  candidates: number;
  unreadable: number;
  /** False when the admin's scan limit stopped short: say "at least". */
  complete: boolean;
  available: boolean;
  reason: 'no_warehouse' | 'no_obo' | 'not_found' | 'disabled' | null;
}

/** Metric views built on a table, from their definitions read as the signed-in user. */
export async function getTableModeledIn(tableName: string): Promise<TableModeledInResponse> {
  const params = new URLSearchParams({ table_name: tableName });
  const response = await fetch(`${API_BASE_URL}/data-assets/tables/modeled_in?${params}`, {
    headers: getHeaders(),
  });
  if (!response.ok) {
    throw new Error(`Failed to load metric views for table: ${response.statusText}`);
  }
  return response.json();
}

// ---------------------------------------------------------------------------
// Context Catalog
// ---------------------------------------------------------------------------

export interface ContextDomain {
  id: string;
  slug: string;
  name: string;
  description: string | null;
  parent_id: string | null;
  domain_type: string;
  primary_owner: string | null;
  secondary_owner: string | null;
  reviewers: string[];
  categories: string[];
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  document_count?: number;
  // Aggregate agent-retrieval count across this domain's documents.
  retrieval_count?: number;
}

export interface ContextDocumentSummary {
  id: string;
  domain_id: string;
  title: string;
  doc_type: string;
  source_filename: string | null;
  source_url: string | null;
  storage_path: string | null;
  status: string;
  tags: string[];
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  preview?: string;
  // Retrieval-usage signal: how many times the agent has retrieved this
  // document, and when it last did. Surfaced as a "Usage" indicator.
  retrieval_count?: number;
  last_retrieved_at?: string | null;
  // Ownership + freshness. Staleness runs from last_activity_at, the later of
  // content_updated_at (title/body/link edits only) and last_reviewed_at.
  owner?: string | null;
  content_updated_at?: string | null;
  last_reviewed_at?: string | null;
  last_reviewed_by?: string | null;
  last_activity_at?: string | null;
  stale_notified_at?: string | null;
  is_stale?: boolean;
  /** Why it needs its owner's attention (published documents only); null when it doesn't. */
  review_reason?: ContextReviewReason | null;
  stale_after_days?: number;
}

/** 'stale' wins when a document is both stale and never marked reviewed. */
export type ContextReviewReason = 'stale' | 'never_reviewed';

/** Catalog-wide "Needs review" list: just enough to filter the domain tree. */
export interface ContextReviewQueue {
  stale_after_days: number;
  documents: { id: string; domain_id: string; reason: ContextReviewReason }[];
}

/** Documents whose effective owner (document owner, else domain primary owner) is the caller. */
export interface ContextAssignedDocuments {
  email: string | null;
  documents: { id: string; domain_id: string; owner_source: 'document' | 'domain' }[];
}

export interface ContextStaleDocument {
  id: string;
  title: string;
  domain_id: string;
  domain_name: string;
  owner: string | null;
  owner_source: 'document' | 'domain' | null;
  last_activity_at: string | null;
  age_days: number;
  url: string;
  stale_notified_at: string | null;
  recently_notified: boolean;
  reason?: 'stale' | 'never_reviewed' | 'requested';
}

export interface ContextReminderRun {
  trigger: 'schedule' | 'manual' | 'request' | 'request_all' | string;
  status: 'sent' | 'partial' | 'failed' | 'nothing_due' | 'not_configured' | 'busy';
  stale_total: number;
  due: number;
  skipped_recently_notified: number;
  notified_documents: number;
  owners: number;
  messages_sent: number;
  messages_failed: number;
  errors: string[];
  ran_at: string;
}

export interface ContextStalenessStatus {
  enabled: boolean;
  cron: string;
  stale_after_days: number;
  renotify_days: number;
  max_docs_per_owner: number;
  webhook_configured: boolean;
  webhook_source: string;
  app_base_url_set: boolean;
  next_run_at: string | null;
  last_run: ContextReminderRun | null;
  stale_documents: ContextStaleDocument[];
  /** Published documents that are stale or never reviewed: what "Request review from owners" covers. */
  needs_review_count: number;
  /** ...of which not reminded within the re-notify interval. */
  needs_review_due: number;
}

export interface ContextDocument extends ContextDocumentSummary {
  body_markdown: string | null;
}

export interface ContextDomainDetail extends ContextDomain {
  documents: ContextDocumentSummary[];
}

export interface ContextDomainInput {
  name: string;
  description?: string;
  parent_id?: string | null;
  domain_type?: string;
  primary_owner?: string;
  secondary_owner?: string;
  reviewers?: string[];
  categories?: string[];
}

export interface ContextDocumentInput {
  title: string;
  body_markdown?: string;
  doc_type?: string;
  source_url?: string;
  status?: string;
  tags?: string[];
  owner?: string;
}

export interface ContextCatalogBundle {
  format: string;
  exported_at?: string;
  domains: Record<string, unknown>[];
}

export interface ContextImportReport {
  domains: { created: string[]; updated: string[]; skipped: string[] };
  documents: { created: string[]; updated: string[]; skipped: string[] };
  errors: { domain: string | null; error: string }[];
}

export interface ContextSearchResult {
  document_id: string;
  document_title: string;
  doc_type: string;
  source_filename: string | null;
  source_url: string | null;
  domain_id: string;
  domain_name: string;
  domain_slug: string;
  chunk_index: number;
  content: string;
  score: number;
  /** How the passage was found: by its words, by its meaning, or both. */
  match?: 'keyword' | 'semantic' | 'both';
}

/** Whether catalog search is using meaning as well as words, and how far indexing has got. */
export interface ContextSearchStatus {
  mode: 'semantic' | 'keyword';
  semantic: boolean;
  model: string | null;
  indexed: number;
  total: number;
  pending: number;
  /** Why search is words-only, when it is. */
  reason: string | null;
  /** The embedding endpoint's last failure, in words safe to show. */
  lastError: string | null;
}

export async function getContextSearchStatus(): Promise<ContextSearchStatus> {
  const response = await fetch(`${API_BASE_URL}/context/search/status`, { headers: getHeaders() });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to load search status: ${response.statusText}`);
  }
  return response.json();
}

export async function listContextDomains(): Promise<ContextDomain[]> {
  const response = await fetch(`${API_BASE_URL}/context/domains`, { headers: getHeaders() });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to list context domains: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function getContextDomain(domainId: string): Promise<ContextDomainDetail> {
  const response = await fetch(`${API_BASE_URL}/context/domains/${domainId}`, { headers: getHeaders() });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to get context domain: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function createContextDomain(data: ContextDomainInput): Promise<ContextDomain> {
  const response = await fetch(`${API_BASE_URL}/context/domains`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to create context domain: ${response.statusText}`);
  }
  return response.json();
}

export async function updateContextDomain(domainId: string, data: Partial<ContextDomainInput>): Promise<ContextDomain> {
  const response = await fetch(`${API_BASE_URL}/context/domains/${domainId}`, {
    method: 'PUT',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to update context domain: ${response.statusText}`);
  }
  return response.json();
}

export async function deleteContextDomain(domainId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/context/domains/${domainId}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to delete context domain: ${response.status} ${errorText}`);
  }
}

export async function getContextDocument(documentId: string): Promise<ContextDocument> {
  const response = await fetch(`${API_BASE_URL}/context/documents/${documentId}`, { headers: getHeaders() });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to get context document: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function createContextDocument(domainId: string, data: ContextDocumentInput): Promise<ContextDocument> {
  const response = await fetch(`${API_BASE_URL}/context/domains/${domainId}/documents`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to create context document: ${response.statusText}`);
  }
  return response.json();
}

export async function uploadContextDocument(
  domainId: string,
  file: File,
  title?: string,
  status: string = 'published'
): Promise<ContextDocument> {
  const formData = new FormData();
  formData.append('file', file);
  if (title) formData.append('title', title);
  formData.append('status', status);

  const response = await fetch(`${API_BASE_URL}/context/domains/${domainId}/documents/upload`, {
    method: 'POST',
    headers: {
      'X-Dev-Role-Override': getHeaders()['X-Dev-Role-Override'] || '',
    },
    body: formData,
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to upload context document: ${response.statusText}`);
  }
  return response.json();
}

export async function updateContextDocument(
  documentId: string,
  data: Partial<ContextDocumentInput> & { domain_id?: string }
): Promise<ContextDocument> {
  const response = await fetch(`${API_BASE_URL}/context/documents/${documentId}`, {
    method: 'PUT',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to update context document: ${response.statusText}`);
  }
  return response.json();
}

export async function deleteContextDocument(documentId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/context/documents/${documentId}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to delete context document: ${response.status} ${errorText}`);
  }
}

export async function searchContextCatalog(
  query: string,
  domainSlug?: string,
  limit?: number
): Promise<{ query: string; results: ContextSearchResult[] }> {
  const response = await fetch(`${API_BASE_URL}/context/search`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ query, domain_slug: domainSlug, limit }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to search context catalog: ${response.statusText}`);
  }
  return response.json();
}

/** Export context domains + documents as a portable bundle for promotion to
 *  another environment. Pass `domainIds` to export a subtree; omit for all. */
export async function exportContextCatalogBundle(
  opts: { domainIds?: string[]; publishedOnly?: boolean } = {},
): Promise<ContextCatalogBundle> {
  const params = new URLSearchParams();
  if (opts.domainIds?.length) params.set('domain_ids', opts.domainIds.join(','));
  if (opts.publishedOnly) params.set('published_only', 'true');
  const qs = params.toString();
  const response = await fetch(`${API_BASE_URL}/context/export/bundle${qs ? `?${qs}` : ''}`, {
    headers: getHeaders(),
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to export catalog: ${response.status} ${errorText}`);
  }
  return response.json();
}

/** Import a bundle into this environment: upsert domains by slug and documents
 *  by title within a domain. `docStatus` 'keep' preserves each doc's exported
 *  status; 'draft'/'published' forces it. */
export async function importContextCatalogBundle(
  bundle: ContextCatalogBundle,
  opts: { docStatus?: 'keep' | 'draft' | 'published'; overwrite?: boolean } = {},
): Promise<ContextImportReport> {
  const response = await fetch(`${API_BASE_URL}/context/import/bundle`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({
      bundle,
      doc_status: opts.docStatus ?? 'keep',
      overwrite: opts.overwrite ?? true,
    }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to import catalog: ${response.statusText}`);
  }
  return response.json();
}

async function contextStalenessRequest<T>(
  path: string,
  method: 'GET' | 'POST',
  what: string,
  body?: unknown,
): Promise<T> {
  const response = await fetch(`${API_BASE_URL}/context${path}`, {
    method,
    headers: getHeaders(),
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(typeof error.detail === 'string' ? error.detail : `Failed to ${what}: ${response.status}`);
  }
  return response.json();
}

/** Confirm a document is still accurate without editing it (restarts its staleness clock). */
export function markContextDocumentReviewed(documentId: string): Promise<ContextDocument> {
  return contextStalenessRequest(`/documents/${documentId}/review`, 'POST', 'mark document reviewed');
}

/** Every published document that is stale or has never been marked reviewed, with its domain. */
export function getContextReviewQueue(): Promise<ContextReviewQueue> {
  return contextStalenessRequest('/review-queue', 'GET', 'load documents needing review');
}

/** Every document assigned to the signed-in user, catalog-wide. */
export function getContextAssignedToMe(): Promise<ContextAssignedDocuments> {
  return contextStalenessRequest('/assigned-to-me', 'GET', 'load documents assigned to you');
}

/** Teams reminder configuration plus every stale published document. */
export function getContextStaleness(): Promise<ContextStalenessStatus> {
  return contextStalenessRequest('/staleness', 'GET', 'load stale documents');
}

/** Post stale-document reminders to Teams now (respects the re-notify interval). */
export function runContextStaleReminders(): Promise<ContextReminderRun> {
  return contextStalenessRequest('/staleness/run', 'POST', 'send reminders');
}

/**
 * Ask owners in Teams to review documents now. Without ids: every published document that is
 * stale or never reviewed (skipping ones reminded recently). With ids: exactly those documents.
 */
export function requestContextDocumentReviews(documentIds?: string[]): Promise<ContextReminderRun> {
  return contextStalenessRequest(
    '/staleness/request-review',
    'POST',
    'request reviews',
    documentIds ? { document_ids: documentIds } : undefined,
  );
}

/** Post a test card to the configured Teams channel. */
export function sendContextStaleTestMessage(): Promise<{ ok: boolean; status_code: number | null; error: string | null }> {
  return contextStalenessRequest('/staleness/test', 'POST', 'send test message');
}

// --- Context Catalog AI review ---

export type ContextReviewMetric =
  | 'completeness'
  | 'newcomer_clarity'
  | 'accuracy'
  | 'actionability'
  | 'findability';

export interface ContextReviewScore {
  metric: ContextReviewMetric;
  score: number;
  rationale: string;
}

export interface ContextReviewRecommendation {
  metric: ContextReviewMetric;
  priority: 'high' | 'medium' | 'low';
  issue: string;
  suggestion: string;
  excerpt: string;
  excerpt_found: boolean;
}

export interface ContextReviewOwnerSuggestion {
  name: string;
  email: string | null;
  reason: string;
  source: 'confluence' | 'catalog' | 'domain' | 'document_history' | 'other';
  confidence: number;
}

export interface ContextReviewSource {
  title: string;
  url: string | null;
  kind: 'confluence' | 'catalog' | 'other';
  document_id: string | null;
  domain_id: string | null;
  relation: 'source' | 'overlaps' | 'conflicts' | 'newer' | 'related';
  note: string;
}

export interface ContextReviewSummary {
  id: string;
  document_id: string;
  batch_id: string | null;
  status: 'queued' | 'running' | 'completed' | 'failed';
  requested_by: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  grade: string | null;
  overall_score: number | null;
  scores: ContextReviewScore[];
  summary: string | null;
  error: string | null;
  forced: boolean;
  has_rewrite: boolean;
  recommendation_count: number;
  owner_suggestion_count: number;
  applied_at: string | null;
  applied_by: string | null;
  /** The document's title or body changed after this review. */
  is_outdated: boolean;
}

export interface ContextReview extends ContextReviewSummary {
  model: string | null;
  recommendations: ContextReviewRecommendation[];
  suggested_owners: ContextReviewOwnerSuggestion[];
  related_sources: ContextReviewSource[];
  proposed_title: string | null;
  proposed_tags: string[] | null;
  proposed_body_markdown: string | null;
  rewrite_summary: string | null;
  confluence_status: 'available' | 'not_configured' | 'unavailable' | null;
  confluence_note: string | null;
  tool_calls: number;
  original_title: string | null;
  original_body_markdown: string | null;
  original_tags: string[] | null;
}

export interface ContextReviewProgress {
  batch_id: string;
  total: number;
  queued: number;
  running: number;
  completed: number;
  failed: number;
  done: number;
  requested_by: string | null;
  started_at: string | null;
}

export interface ContextReviewOverview {
  reviews: ContextReviewSummary[];
  progress: ContextReviewProgress | null;
  confluence: { configured: boolean; connection: string | null };
}

export interface ContextReviewRunResult {
  batch_id: string;
  queued: number;
  skipped_unchanged: number;
  already_running: number;
}

async function contextReviewRequest<T>(path: string, init: RequestInit, what: string): Promise<T> {
  const response = await fetch(`${API_BASE_URL}/context${path}`, { ...init, headers: getHeaders() });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(typeof error.detail === 'string' ? error.detail : `Failed to ${what}: ${response.status}`);
  }
  return response.json();
}

/** The newest AI review of every document, and the progress of the newest Review all. */
export function getContextReviews(): Promise<ContextReviewOverview> {
  return contextReviewRequest('/reviews', { method: 'GET' }, 'load reviews');
}

/** Review every document (or one domain's), skipping ones unchanged since their last review. */
export function runContextReviews(
  opts: { domainId?: string; documentIds?: string[]; skipUnchanged?: boolean } = {},
): Promise<ContextReviewRunResult> {
  return contextReviewRequest(
    '/reviews/run',
    {
      method: 'POST',
      body: JSON.stringify({
        domain_id: opts.domainId ?? null,
        document_ids: opts.documentIds ?? null,
        skip_unchanged: opts.skipUnchanged ?? true,
      }),
    },
    'start reviews',
  );
}

/** Start an AI review of one document (runs in the background). */
export function reviewContextDocument(documentId: string): Promise<{ review: ContextReview }> {
  return contextReviewRequest(`/documents/${documentId}/ai-review`, { method: 'POST' }, 'start the review');
}

/** The newest AI review of one document, if any. */
export function getContextDocumentReview(documentId: string): Promise<{ review: ContextReview | null }> {
  return contextReviewRequest(`/documents/${documentId}/ai-review`, { method: 'GET' }, 'load the review');
}

/** Apply the chosen parts of a review's proposal to its document. */
export function applyContextReview(
  reviewId: string,
  parts: { title?: boolean; body?: boolean; tags?: boolean },
): Promise<{ document: ContextDocument; review: ContextReview | null }> {
  return contextReviewRequest(
    `/reviews/${reviewId}/apply`,
    {
      method: 'POST',
      body: JSON.stringify({ title: !!parts.title, body: !!parts.body, tags: !!parts.tags }),
    },
    'apply the suggestion',
  );
}

// --- Context Catalog Git sync ---

export interface ContextGitPendingChange {
  id: string;
  action: string;
  subject: string;
  email: string | null;
  name: string | null;
  at: string;
}

export interface ContextGitSyncReport {
  commit: string | null;
  head: string;
  pushed: string[];
  pulled: {
    domains: { created: string[]; updated: string[]; deleted: string[] };
    documents: { created: string[]; updated: string[]; deleted: string[] };
    errors: { path: string; error: string }[];
  };
  conflicts: string[];
  trigger?: string;
  actor?: string | null;
}

export interface ContextGitStatus {
  /** False = create/edit/upload/import/delete are refused; changes come from Git. */
  direct_editing_enabled: boolean;
  direct_editing_message: string | null;
  git: {
    enabled: boolean;
    /** Enabled, with a repo and a branch mapped to this environment. */
    active: boolean;
    problem: string | null;
    environment: string;
    repo: string | null;
    repo_url: string | null;
    branch: string | null;
    branch_url: string | null;
    /** False = read-only mirror of the branch (e.g. stage reading prod). */
    push_enabled: boolean;
    base_path: string;
    poll_cron: string;
    syncing: boolean;
    last_synced_sha: string | null;
    last_commit_sha: string | null;
    last_commit_url: string | null;
    last_commit_at: string | null;
    last_pull_at: string | null;
    last_sync_at: string | null;
    last_sync_trigger: string | null;
    last_error: string | null;
    last_error_at: string | null;
    last_report: ContextGitSyncReport | null;
    conflicts: { path: string; at: string; resolution: string }[];
    pending_count: number;
    pending_since: string | null;
    pending: ContextGitPendingChange[];
  };
}

/** Git sync status for this environment, plus whether direct editing is allowed. */
export function getContextCatalogGitStatus(): Promise<ContextGitStatus> {
  return contextStalenessRequest('/git/status', 'GET', 'load Git sync status');
}

/** Pull the environment's branch into the catalog now (and push any queued saves). */
export function syncContextCatalogFromGit(): Promise<ContextGitSyncReport & { ok: boolean }> {
  return contextStalenessRequest('/git/sync', 'POST', 'sync from Git');
}

// --- Onboarding suggestions (pre-prompting) ---

export interface AgentSuggestion {
  label: string;
  prompt: string;
}

export interface AgentSuggestionsResponse {
  suggestions: AgentSuggestion[];
  generated: boolean;
}

/**
 * Fetch a short set of personalized starting prompts for the home page.
 * `recentTopics` are lightweight personalization hints (e.g. the user's most
 * recent chat topics). The backend caps the count and falls back to
 * deterministic role-based prompts if the LLM is unavailable.
 */
export async function getAgentSuggestions(
  recentTopics?: string[]
): Promise<AgentSuggestionsResponse> {
  const response = await fetch(`${API_BASE_URL}/agent/suggestions`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ recent_topics: recentTopics ?? null }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to fetch suggestions: ${response.statusText}`);
  }
  return response.json();
}

// --- User context (the cached user model) ---

export interface UserContextWarmResponse {
  enabled: boolean;
  state?: string | null;
  stale?: boolean;
  refreshed_at?: string | null;
}

/**
 * Ask the backend to pre-build this user's agent context.
 *
 * Assembling it involves a slow identity-provider lookup, so the work happens in
 * the background and this returns immediately — the point is the refresh it
 * schedules, not the response. Call it as early as possible (app boot, chat
 * mount) so the context is warm before the user's first message.
 *
 * Never throws: warming is an optimization, and a failure just means the agent
 * asks more questions.
 */
export async function warmUserContext(): Promise<UserContextWarmResponse | null> {
  try {
    const response = await fetch(`${API_BASE_URL}/agent/user-context/warm`, {
      method: 'POST',
      headers: getHeaders(),
    });
    if (!response.ok) return null;
    return await response.json();
  } catch {
    return null;
  }
}

// --- Server-side chat transcripts ---

export interface ChatSessionSummary {
  id: string;
  surface: string;
  title: string | null;
  message_count: number;
  created_at: string | null;
  updated_at: string | null;
}

export interface ChatSessionDetail extends ChatSessionSummary {
  /** The DisplayMessage[] array as it was stored; typed loosely on purpose. */
  messages: unknown[];
}

export async function listChatSessions(
  surface?: string,
  limit = 20
): Promise<{ sessions: ChatSessionSummary[]; count: number }> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (surface) params.set('surface', surface);
  const response = await fetch(`${API_BASE_URL}/agent/sessions?${params}`, {
    headers: getHeaders(),
  });
  if (!response.ok) throw new Error(`Failed to list chat sessions: ${response.statusText}`);
  return response.json();
}

/** Load one transcript. Returns null when it doesn't exist (a fresh session). */
export async function getChatSession(sessionId: string): Promise<ChatSessionDetail | null> {
  const response = await fetch(`${API_BASE_URL}/agent/sessions/${encodeURIComponent(sessionId)}`, {
    headers: getHeaders(),
  });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`Failed to load chat session: ${response.statusText}`);
  return response.json();
}

/** Replace a transcript. Transcripts are written whole, never appended to. */
export async function putChatSession(
  sessionId: string,
  messages: unknown[],
  surface?: string,
  /**
   * Explicit title. Without one the server keeps the session's current title,
   * or derives one from the first message for a new session.
   */
  title?: string | null
): Promise<ChatSessionSummary> {
  const response = await fetch(`${API_BASE_URL}/agent/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'PUT',
    headers: getHeaders(),
    body: JSON.stringify({ messages, surface: surface ?? null, title: title || null }),
  });
  if (!response.ok) throw new Error(`Failed to save chat session: ${response.statusText}`);
  return response.json();
}

/** Rename a transcript without re-sending it or moving it up the history list. */
export async function renameChatSession(sessionId: string, title: string): Promise<ChatSessionSummary> {
  const response = await fetch(`${API_BASE_URL}/agent/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'PATCH',
    headers: getHeaders(),
    body: JSON.stringify({ title }),
  });
  if (!response.ok) throw new Error(`Failed to rename chat session: ${response.statusText}`);
  return response.json();
}

export async function deleteChatSession(sessionId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/agent/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok && response.status !== 404) {
    throw new Error(`Failed to delete chat session: ${response.statusText}`);
  }
}

/** Clear this user's transcripts, optionally just one surface's. */
export async function deleteChatSessions(surface?: string): Promise<number> {
  const params = surface ? `?surface=${encodeURIComponent(surface)}` : '';
  const response = await fetch(`${API_BASE_URL}/agent/sessions${params}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) throw new Error(`Failed to clear chat sessions: ${response.statusText}`);
  const body = await response.json().catch(() => ({ deleted: 0 }));
  return body.deleted ?? 0;
}

// --- Pinned Discover assets (per user, server-side) ---

export interface PinnedAssetInput {
  /** Discover asset id: data_assets.id, a legacy mapping id, or a dashboard/app id. */
  asset_id: string;
  /** Lowercased asset type, e.g. `metric_view`, `view`, `managed`, `dashboard`, `app`, `legacy_dashboard`. */
  asset_type: string;
  title: string;
  /** e.g. `catalog.schema` or `Domain › Subdomain`. */
  subtitle?: string | null;
  /** External http(s) link for assets that open outside Discover (dashboards, apps). */
  url?: string | null;
}

export interface PinnedAsset extends PinnedAssetInput {
  subtitle: string | null;
  url: string | null;
  created_at: string | null;
  /** False when the asset has left the catalog; null when unknown (dashboards, apps). */
  available: boolean | null;
}

export interface PinnedAssetList {
  pins: PinnedAsset[];
  count: number;
  max: number;
}

/** FastAPI error detail as one readable line. */
async function pinError(response: Response, action: string): Promise<Error> {
  const body = await response.json().catch(() => null);
  const detail = body?.detail;
  if (typeof detail === 'string') return new Error(detail);
  if (Array.isArray(detail)) return new Error(detail.map((d: { msg?: string }) => d.msg).join('; '));
  return new Error(`Failed to ${action}: ${response.statusText}`);
}

export interface MyWorkspace {
  name: string;
  environments: string[];
  /** The caller's groups that hold a rule on this workspace. */
  groups: string[];
  privileges: string[];
  is_admin: boolean;
  /** Empty when the workspace's address isn't known. */
  host: string;
  lakehouse_url: string;
  genie_one_url: string;
}

export interface MyWorkspaceList {
  workspaces: MyWorkspace[];
  /** The Access Rules environments, for the page's filter. */
  environments: { key: string; label: string }[];
  /** The production environment's key, or empty when none is configured. */
  default_environment: string;
  genie_one_url: string;
  access_rules_enabled: boolean;
  groups_known: boolean;
}

/** The workspaces the current user's groups hold in the Access Rules. */
export async function listMyWorkspaces(): Promise<MyWorkspaceList> {
  const response = await fetch(`${API_BASE_URL}/workspaces/mine`, { headers: getHeaders() });
  if (!response.ok) throw await pinError(response, 'load your workspaces');
  return response.json();
}

/** Where "Ask in Genie One" sends the current user: one workspace's Genie One, or blank for Copy only. */
export interface GenieOneAskTarget {
  workspace: string;
  url: string;
}

export async function getGenieOneAskTarget(): Promise<GenieOneAskTarget> {
  const response = await fetch(`${API_BASE_URL}/workspaces/genie-one-ask`, { headers: getHeaders() });
  if (!response.ok) throw await pinError(response, 'find your Genie One workspace');
  return response.json();
}

/** The current user's pins, newest first. */
export async function listPins(): Promise<PinnedAssetList> {
  const response = await fetch(`${API_BASE_URL}/pins`, { headers: getHeaders() });
  if (!response.ok) throw await pinError(response, 'load pins');
  return response.json();
}

/** Pin an asset. Idempotent: re-pinning refreshes its title/subtitle. */
export async function pinAsset(input: PinnedAssetInput): Promise<PinnedAsset> {
  const response = await fetch(`${API_BASE_URL}/pins`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(input),
  });
  if (!response.ok) throw await pinError(response, 'pin asset');
  return response.json();
}

/** Unpin an asset. Idempotent: unpinning something not pinned succeeds. */
export async function unpinAsset(assetId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/pins/${encodeURIComponent(assetId)}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) throw await pinError(response, 'unpin asset');
}

// ---------------------------------------------------------------------------
// Feedback / feature requests / bug reports
// ---------------------------------------------------------------------------

export type FeedbackType = 'bug' | 'feature' | 'feedback';
export type FeedbackStatus = 'open' | 'in_progress' | 'resolved' | 'closed' | 'wont_fix';

export interface FeedbackConsoleEntry {
  level?: string;
  message?: string;
  ts?: string;
}

export interface FeedbackNetworkEntry {
  method?: string;
  url?: string;
  status?: number;
  status_text?: string;
  request_id?: string;
  ts?: string;
}

export interface FeedbackSubmitInput {
  type: FeedbackType;
  title: string;
  description?: string;
  severity?: string;
  source?: 'web' | 'chat';
  page_url?: string;
  user_agent?: string;
  app_version?: string;
  console_logs?: FeedbackConsoleEntry[];
  network_errors?: FeedbackNetworkEntry[];
}

export interface FeedbackItem {
  id: string;
  type: FeedbackType;
  title: string;
  description: string | null;
  severity: string | null;
  status: FeedbackStatus;
  source: string;
  submitted_by: string | null;
  submitted_by_name: string | null;
  page_url: string | null;
  app_version: string | null;
  admin_notes: string | null;
  created_at: string | null;
  updated_at: string | null;
  // Present on list responses (lightweight); detail includes the arrays instead.
  has_diagnostics?: boolean;
  // Present on detail responses.
  user_agent?: string | null;
  console_logs?: FeedbackConsoleEntry[];
  network_errors?: FeedbackNetworkEntry[];
}

export async function submitFeedback(data: FeedbackSubmitInput): Promise<FeedbackItem> {
  const response = await fetch(`${API_BASE_URL}/feedback`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to submit feedback: ${response.statusText}`);
  }
  return response.json();
}

export async function listFeedback(params?: { type?: string; status?: string }): Promise<FeedbackItem[]> {
  const qs = new URLSearchParams();
  if (params?.type) qs.set('type', params.type);
  if (params?.status) qs.set('status', params.status);
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const response = await fetch(`${API_BASE_URL}/feedback${suffix}`, { headers: getHeaders() });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to list feedback: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function getFeedback(feedbackId: string): Promise<FeedbackItem> {
  const response = await fetch(`${API_BASE_URL}/feedback/${feedbackId}`, { headers: getHeaders() });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to get feedback: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function updateFeedback(
  feedbackId: string,
  data: { status?: FeedbackStatus; admin_notes?: string; severity?: string },
): Promise<FeedbackItem> {
  const response = await fetch(`${API_BASE_URL}/feedback/${feedbackId}`, {
    method: 'PATCH',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to update feedback: ${response.statusText}`);
  }
  return response.json();
}

export async function deleteFeedback(feedbackId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/feedback/${feedbackId}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to delete feedback: ${response.statusText}`);
  }
}

// --- Workflows (no-code authoring) ---

/** A JSON expression in the safe spec mini-language (see backend app/workflows/expr.py). */
export type SpecExpr = unknown;

export type GateType =
  | 'manager'
  | 'platform_admin'
  | 'data_owner'
  | 'training'
  | 'pr_merge'
  | 'terramate'
  | 'terramate_status'
  /** Holds the request while a person does work the platform has no tool for,
   *  then they mark it done. A *completion* gate, not an authorization one — it
   *  does not count as an approval. */
  | 'manual_task'
  /** @deprecated The sibling-spawn ("children") model is superseded by compound
   *  workflows (a `subworkflow` stage). Retained only so older specs validate;
   *  not offered when authoring new workflows. */
  | 'children';

/** Declarative approver routing for a human gate. When omitted, the gate uses
 *  its type's built-in routing (e.g. `manager` → the requester's manager). */
export type GateApprover =
  | { source: 'group'; group: string }
  | {
      source: 'approver_group_tag';
      assets_from?: SpecExpr | null;
      fallback_to_owner?: boolean;
    }
  /** The approver group set per type of access rule (Admin → Settings → Access
   *  Rules), picked by the request's type (`rule_type_from`, default `plane`).
   *  Application Admins approve when that type's group is blank. */
  | { source: 'access_rule_type'; rule_type_from?: SpecExpr | null };

export interface WorkflowGateStage {
  kind: 'gate';
  name: string;
  type: GateType;
  waiting_status?: string;
  auto_approve?: SpecExpr | null;
  /** Optional: route this gate's approval to a specific group, or resolve the
   *  group from the data's `approver_group` tag. Only meaningful for human
   *  gate types (manager / platform_admin / data_owner). */
  approver?: GateApprover | null;
  /** For `training` gates: the specific LMS course code this gate requires. When
   *  set, the gate auto-satisfies once the requester completes that course.
   *  `course_name` is optional display copy. */
  course_code?: string | null;
  course_name?: string | null;
  /** Required on `manual_task` gates (and invalid on any other type): what the
   *  assignee must do off-platform before marking the task done. Shown verbatim
   *  in their approvals inbox. */
  instructions?: string | null;
  /** Optional on `manual_task`: SLA in days, so an ignored task shows as overdue
   *  instead of parking the request indefinitely. */
  due_in_days?: number | null;
}

export interface WorkflowStepStage {
  kind: 'step';
  name: string;
  tool: string;
  approvals?: string[];
  running_status?: string;
  success_fact?: string | null;
  args?: Record<string, SpecExpr>;
  for_each?: SpecExpr | null;
  item_args?: Record<string, SpecExpr>;
  /** Conditional branching: when set, the step runs only if this predicate is
   *  truthy for the request; otherwise it's skipped. Null/absent = always runs. */
  run_if?: SpecExpr | null;
}

/** A nested-workflow ("Call workflow") stage — the building block of a compound
 *  workflow. The referenced workflow runs inline as a subgraph: its gates pause
 *  and resume like native ones, and a rejection inside it rejects the parent. */
export interface WorkflowSubWorkflowStage {
  kind: 'subworkflow';
  name: string;
  /** The key of a published workflow to compose. */
  ref: string;
  /** Optional parent-context -> child-context mapping merged before the child runs. */
  input?: Record<string, SpecExpr>;
  /** Optional context keys this stage declares it contributes. */
  writes_context?: string[];
  running_status?: string;
  /** Conditional composition: when set, the nested workflow runs only if this
   *  predicate is truthy for the request; otherwise the whole subworkflow is
   *  skipped. Null/absent = always runs. The field is `run_if` (not `when`). */
  run_if?: SpecExpr | null;
}

export type WorkflowStage =
  | WorkflowGateStage
  | WorkflowStepStage
  | WorkflowSubWorkflowStage;

export interface WorkflowGraphSpec {
  name: string;
  complete_fact?: string | null;
  completed_status?: string;
  stages: WorkflowStage[];
  /**
   * Steps that run when a gate denies the request, before it ends. `stages` only
   * covers the path where the request is still alive. Steps only — the decision is
   * final — and never with `approvals`, since a gate just refused.
   */
  on_reject?: WorkflowStepStage[];
}

export interface WorkflowTool {
  name: string;
  description: string;
  side_effect_class: string;
  is_mutating: boolean;
  external: boolean;
  args?: string[];
  required_args?: string[];
}

export interface DryRunStage {
  kind: 'gate' | 'step' | 'subworkflow';
  name: string;
  // gate
  type?: string;
  waiting_status?: string;
  can_auto_approve?: boolean;
  decision?: 'auto_approve' | 'requires_approval' | 'run' | 'skip';
  // subworkflow (compound)
  ref?: string;
  running_status?: string;
  input?: Record<string, unknown>;
  // step
  tool?: string;
  is_mutating?: boolean;
  side_effect_class?: string;
  approvals?: string[];
  success_fact?: string | null;
  fan_out?: number;
  calls?: Record<string, unknown>[];
  truncated?: boolean;
  /** Step has a run_if predicate (conditional branching). */
  conditional?: boolean;
  /** Whether the conditional step will run for the previewed sample input. */
  will_run?: boolean;
  // shared
  error?: string;
}

export interface DryRunResult {
  name: string;
  completed_status: string;
  complete_fact: string | null;
  stages: DryRunStage[];
  requires_approval: boolean;
  mutating_steps: number;
  warnings?: string[];
}

export type EvaluationSeverity = 'critical' | 'high' | 'medium' | 'low' | 'info';

export interface EvaluationFinding {
  severity: EvaluationSeverity;
  category: string;
  message: string;
  stage: string | null;
  fix: string;
}

/** Quality of the runtime playbook (`instructions_markdown`) — a separate
 *  dimension from the graph, because that text is what the agent actually
 *  follows at runtime. */
export interface InstructionsQuality {
  score: number;
  tier: string;
  findings: { severity: EvaluationSeverity; message: string; fix: string }[];
  summary: {
    chars: number;
    sections: string[];
    documented_inputs: number;
    total_inputs: number;
    is_auto_baseline?: boolean;
  };
}

/** Quality of the `goal` — the workflow's entire line in the runtime agent's
 *  capabilities menu, and all it has to route a user's request from. Scored for
 *  DISCRIMINATION: `collisions` are published workflows whose goals read the
 *  same, which is what makes the agent pick the wrong workflow. */
export interface GoalQuality {
  score: number;
  tier: string;
  findings: { severity: EvaluationSeverity; message: string; fix: string }[];
  summary: {
    chars: number;
    sentences: number;
    is_stub: boolean;
    collisions: { key: string; overlap: number; identical?: boolean }[];
    similar_to: { key: string; overlap: number }[];
  };
}

export interface WorkflowEvaluation {
  valid: boolean;
  error?: string;
  risk: { score: number; tier: string };
  quality: { score: number; tier: string };
  /** Present when instructions were sent along with the spec. */
  instructions?: InstructionsQuality;
  /** Present when a goal was sent along with the spec. */
  goal?: GoalQuality;
  findings: EvaluationFinding[];
  summary: {
    stage_count?: number;
    gate_count?: number;
    step_count?: number;
    mutating_steps?: number;
    approval_gates?: string[];
    composes?: string[];
  };
}

export interface GeneratedInstructions {
  instructions_markdown: string;
  /** 'llm' = authored by the model; 'auto_baseline' = the graph-derived stub. */
  source: 'llm' | 'auto_baseline';
  warning: string | null;
  quality?: InstructionsQuality;
}

export interface WorkflowVersion {
  id: string;
  workflow_id: string;
  workflow_key: string;
  version: number;
  /**
   * 'publish' = a released version. 'autosave' = a backup taken just before
   * something overwrote the draft (e.g. an authoring-assistant save), so lost
   * draft edits are recoverable. Autosaves share the version they were based on
   * and must be restored by id.
   */
  kind?: 'publish' | 'autosave';
  /** Why an autosave was taken. */
  note?: string | null;
  name: string | null;
  goal: string | null;
  request_type: string | null;
  published_by: string | null;
  published_at: string | null;
  has_graph: boolean;
  stage_count: number;
}

export interface WorkflowBundle {
  format: string;
  exported_at?: string;
  workflows: Record<string, unknown>[];
}

export interface ImportReport {
  created: string[];
  updated: string[];
  skipped: string[];
  pruned?: string[];
  /** Workflows whose on/off switch the import changed to match the bundle. */
  turned_off?: string[];
  turned_on?: string[];
  errors: { key: string | null; error: string }[];
}

export interface Workflow {
  id: string;
  key: string;
  name: string;
  goal: string | null;
  instructions_markdown?: string | null;
  allowed_tools: string[] | null;
  policy_ref: string | null;
  params_schema: Record<string, unknown> | null;
  graph_spec?: WorkflowGraphSpec | null;
  request_type: string | null;
  status: string;
  /** Operational kill switch: when true the workflow is turned OFF (hidden from
   *  the agent) even if `status === 'published'`. Toggling this stays available
   *  when authoring is locked (prod) and never changes the definition/version. */
  disabled?: boolean;
  version: number;
  source: string;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  /** Derived: 'compound' if the spec composes another workflow (a subworkflow
   *  stage), else 'atomic'. */
  composition?: 'atomic' | 'compound';
  /** Derived: the workflow keys this one composes, in order. */
  subworkflow_refs?: string[];
  /** Advisory at-a-glance evaluation (risk + quality) attached by the list API.
   *  Null when the workflow has no graph_spec to score. */
  evaluation?: WorkflowListEvaluation | null;
  /** Whether `instructions_markdown` — the prompt the runtime agent actually
   *  follows — was authored, is still the generated baseline, or is missing. */
  instructions_source?: 'authored' | 'auto_baseline' | 'empty';
  /** Behavioral test posture, attached by the list API. Null when tests are off. */
  tests_health?: WorkflowTestHealth | null;
  /** When this workflow was last published (from its publish snapshots). */
  last_published_at?: string | null;
}

export interface WorkflowListEvaluation {
  valid: boolean;
  risk: { score: number; tier: string };
  quality: { score: number; tier: string };
  findings: number;
  top_severity: EvaluationSeverity | null;
}

export interface WorkflowInput {
  key?: string;
  name?: string;
  goal?: string | null;
  instructions_markdown?: string | null;
  allowed_tools?: string[] | null;
  policy_ref?: string | null;
  params_schema?: Record<string, unknown> | null;
  graph_spec?: WorkflowGraphSpec | null;
  request_type?: string | null;
  status?: string;
  /**
   * Optimistic concurrency on update: the `updated_at` the client last read.
   * The backend returns 409 if the workflow changed since, instead of silently
   * overwriting whatever the authoring assistant (or another admin) saved.
   */
  if_unmodified_since?: string | null;
}

export async function listWorkflows(includeDrafts = true): Promise<Workflow[]> {
  const response = await fetch(`${API_BASE_URL}/workflows?include_drafts=${includeDrafts}`, { headers: getHeaders() });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to list workflows: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function getWorkflow(workflowId: string): Promise<Workflow> {
  const response = await fetch(`${API_BASE_URL}/workflows/${workflowId}`, { headers: getHeaders() });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to get workflow: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function createWorkflow(data: WorkflowInput): Promise<Workflow> {
  const response = await fetch(`${API_BASE_URL}/workflows`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to create workflow: ${response.statusText}`);
  }
  return response.json();
}

export async function updateWorkflow(workflowId: string, data: WorkflowInput): Promise<Workflow> {
  const response = await fetch(`${API_BASE_URL}/workflows/${workflowId}`, {
    method: 'PUT',
    headers: getHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to update workflow: ${response.statusText}`);
  }
  return response.json();
}

export async function publishWorkflow(workflowId: string): Promise<Workflow> {
  const response = await fetch(`${API_BASE_URL}/workflows/${workflowId}/publish`, {
    method: 'POST',
    headers: getHeaders(),
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to publish workflow: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function unpublishWorkflow(workflowId: string): Promise<Workflow> {
  const response = await fetch(`${API_BASE_URL}/workflows/${workflowId}/unpublish`, {
    method: 'POST',
    headers: getHeaders(),
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to unpublish workflow: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function setWorkflowDisabled(workflowId: string, disabled: boolean): Promise<Workflow> {
  const action = disabled ? 'disable' : 'enable';
  const response = await fetch(`${API_BASE_URL}/workflows/${workflowId}/${action}`, {
    method: 'POST',
    headers: getHeaders(),
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to ${action} workflow: ${response.status} ${errorText}`);
  }
  return response.json();
}

export async function deleteWorkflow(workflowId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/workflows/${workflowId}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to delete workflow: ${response.status} ${errorText}`);
  }
}

/** Author-time validation of a workflow graph_spec. Resolves on valid, throws the
 *  backend's detail message (e.g. "stages[1].tool '...' is not a known V2 tool") otherwise. */
export async function validateSpec(graphSpec: WorkflowGraphSpec): Promise<{ valid: boolean; warnings?: string[] }> {
  const response = await fetch(`${API_BASE_URL}/workflows/validate-spec`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ graph_spec: graphSpec }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Invalid spec: ${response.statusText}`);
  }
  return response.json();
}

/** The wireable V2 tools (name + side-effect class) for the workflow editor's tool picker. */
export async function listWorkflowTools(): Promise<WorkflowTool[]> {
  const response = await fetch(`${API_BASE_URL}/workflows/meta/tools`, { headers: getHeaders() });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to list workflow tools: ${response.status} ${errorText}`);
  }
  return response.json();
}

/** Dry-run a draft workflow against a sample request: projects which gates auto-approve
 *  and what arguments each step's tool would receive. No tools run, no DB writes. */
export async function testSpec(
  graphSpec: WorkflowGraphSpec,
  sampleContext: Record<string, unknown>,
): Promise<DryRunResult> {
  const response = await fetch(`${API_BASE_URL}/workflows/test-spec`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({ graph_spec: graphSpec, sample_context: sampleContext }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Dry-run failed: ${response.statusText}`);
  }
  return response.json();
}

/** Advisory evaluation of a workflow graph_spec: risk + quality scores and findings.
 *  Deterministic, side-effect free, and never blocks — purely an authoring signal. */
export async function evaluateSpec(
  graphSpec: WorkflowGraphSpec,
  instructionsMarkdown?: string | null,
  /** Scored against the published catalog: the goal is the workflow's whole line
   *  in the runtime agent's capabilities menu, so a line that reads like another
   *  workflow's is a routing problem. `key` stops a published workflow from
   *  colliding with its own row. */
  goal?: { goal: string | null; key?: string },
): Promise<WorkflowEvaluation> {
  const response = await fetch(`${API_BASE_URL}/workflows/evaluate-spec`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({
      graph_spec: graphSpec,
      ...(instructionsMarkdown === undefined
        ? {}
        : { instructions_markdown: instructionsMarkdown }),
      ...(goal === undefined ? {} : { goal: goal.goal ?? '', key: goal.key }),
    }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Evaluation failed: ${response.statusText}`);
  }
  return response.json();
}

/** Author (or improve) the runtime playbook for a draft workflow. Falls back to
 *  the deterministic graph-derived baseline if the LLM is unavailable, so this
 *  never leaves instructions blank. */
export async function generateWorkflowInstructions(input: {
  graph_spec?: WorkflowGraphSpec | null;
  request_type?: string | null;
  goal?: string | null;
  name?: string | null;
  existing_instructions?: string | null;
}): Promise<GeneratedInstructions> {
  const response = await fetch(`${API_BASE_URL}/workflows/generate-instructions`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(input),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to generate instructions: ${response.statusText}`);
  }
  return response.json();
}

// --- Workflow tests (behavioral: real agent, sandboxed, LLM-judged) ---

/** One test case: a question plus, in plain English, what should happen. */
export interface WorkflowTest {
  id: string;
  workflow_id: string;
  name: string;
  question: string;
  expected_outcome: string;
  enabled: boolean;
  /** `agent` = proposed by the authoring assistant, `user` = written by an admin. */
  source: 'agent' | 'user';
  created_by?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  latest_run?: WorkflowTestRun | null;
}

export interface WorkflowTestRun {
  id: string;
  run_group_id: string;
  workflow_id: string;
  test_id: string;
  test_name?: string | null;
  question?: string | null;
  expected_outcome?: string | null;
  status: 'queued' | 'running' | 'complete' | 'error';
  verdict?: 'pass' | 'partial' | 'fail' | null;
  score?: number | null;
  rationale?: string | null;
  missing?: string[];
  error?: string | null;
  duration_ms?: number | null;
  triggered_by?: string | null;
  created_at?: string | null;
  completed_at?: string | null;
  /** Server-computed: verdict + score against the configured pass threshold. */
  passed?: boolean;
  transcript?: WorkflowTestTranscriptEntry[];
  tool_calls?: { id?: string; name?: string; arguments?: Record<string, unknown> }[];
}

export interface WorkflowTestTranscriptEntry {
  role: string;
  content?: string;
  name?: string;
  tool_calls?: { name?: string; arguments?: unknown }[];
}

/** Test posture for a workflow. `never_run` is deliberately separate from
 *  `failing`: "we don't know" and "we know it's broken" aren't the same problem. */
export interface WorkflowTestHealth {
  total: number;
  passing: number;
  failing: number;
  errored: number;
  never_run: number;
  stale: number;
  pass_threshold: number;
  ready: boolean;
}

export interface WorkflowTestsResponse {
  tests: WorkflowTest[];
  health: WorkflowTestHealth;
  enabled: boolean;
  blocks_publish: boolean;
}

export interface WorkflowTestRunGroup {
  run_group_id: string;
  done: boolean;
  runs: WorkflowTestRun[];
  health?: WorkflowTestHealth;
}

export interface GeneratedWorkflowTests {
  cases: { name: string; question: string; expected_outcome: string }[];
  source: 'llm' | 'fallback';
  warning?: string | null;
  tests?: WorkflowTest[];
}

async function workflowTestsFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, { headers: getHeaders(), ...init });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || response.statusText);
  }
  return response.json();
}

export function listWorkflowTests(workflowId: string): Promise<WorkflowTestsResponse> {
  return workflowTestsFetch(`${API_BASE_URL}/workflows/${workflowId}/tests`);
}

export function createWorkflowTest(
  workflowId: string,
  input: { name?: string; question: string; expected_outcome: string; enabled?: boolean },
): Promise<WorkflowTest> {
  return workflowTestsFetch(`${API_BASE_URL}/workflows/${workflowId}/tests`, {
    method: 'POST',
    body: JSON.stringify(input),
  });
}

export function updateWorkflowTest(
  workflowId: string,
  testId: string,
  input: { name?: string; question?: string; expected_outcome?: string; enabled?: boolean },
): Promise<WorkflowTest> {
  return workflowTestsFetch(`${API_BASE_URL}/workflows/${workflowId}/tests/${testId}`, {
    method: 'PUT',
    body: JSON.stringify(input),
  });
}

export function deleteWorkflowTest(workflowId: string, testId: string): Promise<{ status: string }> {
  return workflowTestsFetch(`${API_BASE_URL}/workflows/${workflowId}/tests/${testId}`, {
    method: 'DELETE',
  });
}

/** Propose cases. Nothing is persisted unless `save` is true. */
export function generateWorkflowTests(
  workflowId: string,
  input?: { count?: number; save?: boolean },
): Promise<GeneratedWorkflowTests> {
  return workflowTestsFetch(`${API_BASE_URL}/workflows/${workflowId}/tests/generate`, {
    method: 'POST',
    body: JSON.stringify({ count: input?.count ?? 5, save: input?.save ?? false }),
  });
}

/** Start a sandboxed run. Returns a group id to poll — each case is a full agent turn. */
export function runWorkflowTests(
  workflowId: string,
  testIds?: string[],
): Promise<{ run_group_id: string; runs: WorkflowTestRun[] }> {
  return workflowTestsFetch(`${API_BASE_URL}/workflows/${workflowId}/tests/run`, {
    method: 'POST',
    body: JSON.stringify({ test_ids: testIds ?? null }),
  });
}

export function getWorkflowTestRunGroup(
  workflowId: string,
  groupId: string,
): Promise<WorkflowTestRunGroup> {
  return workflowTestsFetch(
    `${API_BASE_URL}/workflows/${workflowId}/tests/runs/${groupId}`,
  );
}

/** Published-version history for a workflow (newest first). */
export async function listWorkflowVersions(workflowId: string): Promise<WorkflowVersion[]> {
  const response = await fetch(`${API_BASE_URL}/workflows/${workflowId}/versions`, { headers: getHeaders() });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to load history: ${response.status} ${errorText}`);
  }
  return response.json();
}

/** Restore a snapshot's body into the workflow as a fresh draft.
 *  Pass `{ version }` for a published version or `{ snapshot_id }` for a specific
 *  snapshot (the only way to restore an autosave backup). */
export async function rollbackWorkflow(
  workflowId: string,
  target: number | { version?: number; snapshotId?: string },
): Promise<Workflow> {
  const body =
    typeof target === 'number'
      ? { version: target }
      : { version: target.version, snapshot_id: target.snapshotId };
  const response = await fetch(`${API_BASE_URL}/workflows/${workflowId}/rollback`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to roll back: ${response.statusText}`);
  }
  return response.json();
}

/** Export workflows as a portable bundle for promotion to another environment. */
export async function exportWorkflowsBundle(
  opts: { ids?: string[]; publishedOnly?: boolean } = {},
): Promise<WorkflowBundle> {
  const params = new URLSearchParams();
  if (opts.ids?.length) params.set('ids', opts.ids.join(','));
  if (opts.publishedOnly) params.set('published_only', 'true');
  const qs = params.toString();
  const response = await fetch(`${API_BASE_URL}/workflows/export/bundle${qs ? `?${qs}` : ''}`, {
    headers: getHeaders(),
  });
  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Failed to export: ${response.status} ${errorText}`);
  }
  return response.json();
}

/** Import a bundle into this environment (upsert by key). Defaults to drafts. */
export async function importWorkflowsBundle(
  bundle: WorkflowBundle,
  opts: { asStatus?: 'draft' | 'published'; overwrite?: boolean; prune?: boolean } = {},
): Promise<ImportReport> {
  const response = await fetch(`${API_BASE_URL}/workflows/import/bundle`, {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify({
      bundle,
      as_status: opts.asStatus ?? 'draft',
      overwrite: opts.overwrite ?? true,
      prune: opts.prune ?? false,
    }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Failed to import: ${response.statusText}`);
  }
  return response.json();
}

/** Duplicate a workflow into a fresh draft. Implemented client-side via create so it works
 *  without a dedicated endpoint; request_type is cleared so the copy is a safe template. */
export async function cloneWorkflow(workflowId: string): Promise<Workflow> {
  const full = await getWorkflow(workflowId);
  return createWorkflow({
    key: `${full.key}_copy`,
    name: full.name ? `${full.name} (copy)` : `${full.key}_copy`,
    goal: full.goal,
    instructions_markdown: full.instructions_markdown,
    allowed_tools: full.allowed_tools,
    policy_ref: full.policy_ref,
    params_schema: full.params_schema,
    graph_spec: full.graph_spec ?? null,
    request_type: null,
    status: 'draft',
  });
}

// ---------------------------------------------------------------------------
// Preview Features (Databricks Beta / Public Preview tracker)
// ---------------------------------------------------------------------------

export type PreviewTargetStatus = 'not_requested' | 'requested' | 'approved' | 'implemented' | 'rejected';

export interface PreviewObservedValue {
  effective?: boolean | null;
  set_here?: boolean;
  // Account targets aggregate the workspaces that list the setting.
  workspaces_on?: number;
  workspaces_listed?: number;
}

export interface PreviewTarget {
  target: string;
  available: boolean;
  status: PreviewTargetStatus;
  action?: 'enable' | 'disable' | null;
  request_id?: string | null;
  request_status?: string | null;
  // The open request's pending inbox item ("platform_admin", "manual_task", ...).
  pending_approval?: string | null;
  // The current user may approve that item.
  can_approve?: boolean;
  requested_by?: string | null;
  approved_by?: string | null;
  implemented_by?: string | null;
  observed_value?: PreviewObservedValue | null;
  observed_at?: string | null;
  observe_error?: string | null;
  verification?: 'api' | 'probe' | 'attested' | 'none' | null;
  last_verified_at?: string | null;
  drift: boolean;
  note?: string | null;
}

export interface PreviewFeature {
  id: string;
  setting_name?: string | null;
  display_name: string;
  description?: string | null;
  phase?: 'BETA' | 'PUBLIC_PREVIEW' | 'PRIVATE_PREVIEW' | 'GA' | null;
  phase_changed_at?: string | null;
  scope: 'workspace' | 'account' | 'unknown';
  scope_source: 'api' | 'inferred' | 'admin';
  value_type?: string | null;
  announcement_text?: string | null;
  announcement_url?: string | null;
  announced_at?: string | null;
  docs_link?: string | null;
  docs_link_source?: 'api' | 'docs' | 'feed' | 'sitemap' | 'admin' | null;
  probe?: { type: string; path: string } | null;
  first_seen_at: string;
  last_seen_at?: string | null;
  archived_at?: string | null;
  archived_reason?: string | null;
  // 'manual' when an admin added it by hand.
  origin?: 'manual' | null;
  created_by?: string | null;
  replaced_by?: string | null;
  match_suggestions?: PreviewMatchSuggestion[];
  matched_from?: string[];
  targets: PreviewTarget[];
}

export interface PreviewMatchSuggestion {
  id: string;
  display_name: string;
  setting_name?: string | null;
  scope: string;
  new_since_added: boolean;
}

export interface ManualPreviewFeatureCreate {
  display_name: string;
  description?: string;
  scope: 'workspace' | 'account';
  phase: 'BETA' | 'PUBLIC_PREVIEW' | 'PRIVATE_PREVIEW';
  docs_link?: string;
}

export interface PreviewSyncWorkspace {
  name: string;
  ok: boolean;
  message?: string | null;
  previews: number;
  unreadable: number;
  seconds: number;
}

export interface PreviewSyncStatus {
  cron: string;
  next_run?: string | null;
  last_seen_at?: string | null;
  last_run: {
    running?: boolean;
    started_at?: string;
    finished_at?: string;
    message?: string;
    workspaces?: PreviewSyncWorkspace[];
    new?: number;
    archived_ga?: number;
    archived_retired?: number;
    verified?: number;
  };
}

export interface PreviewFeaturesResponse {
  features: PreviewFeature[];
  workspaces: TargetWorkspace[];
  sync: PreviewSyncStatus;
}

async function previewFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}/preview-features${path}`, {
    ...init,
    headers: getHeaders(),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Request failed: ${response.statusText}`);
  }
  return response.json();
}

export async function getPreviewFeatures(includeArchived = false): Promise<PreviewFeaturesResponse> {
  return previewFetch(includeArchived ? '?include_archived=true' : '');
}

export async function getPreviewSyncStatus(): Promise<PreviewSyncStatus> {
  return previewFetch('/sync');
}

export async function startPreviewSync(): Promise<PreviewSyncStatus> {
  return previewFetch('/sync', { method: 'POST' });
}

export async function requestPreviewFeature(
  featureId: string,
  body: { action: 'enable' | 'disable'; targets: string[]; justification?: string },
): Promise<{ request_id: string; targets: string[] }> {
  return previewFetch(`/${encodeURIComponent(featureId)}/requests`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export async function updatePreviewFeature(
  featureId: string,
  body: {
    scope?: 'workspace' | 'account';
    docs_link?: string;
    probe_path?: string;
    // Hand-added features only.
    display_name?: string;
    description?: string;
    phase?: string;
  },
): Promise<PreviewFeature> {
  return previewFetch(`/${encodeURIComponent(featureId)}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  });
}

export async function createManualPreviewFeature(body: ManualPreviewFeatureCreate): Promise<PreviewFeature> {
  return previewFetch('', { method: 'POST', body: JSON.stringify(body) });
}

export async function matchPreviewFeature(
  manualId: string,
  featureId: string,
): Promise<{ feature: PreviewFeature; moved_targets: string[]; request_ids: string[] }> {
  return previewFetch(`/${encodeURIComponent(manualId)}/match`, {
    method: 'POST',
    body: JSON.stringify({ feature_id: featureId }),
  });
}

export async function removePreviewFeature(featureId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/preview-features/${encodeURIComponent(featureId)}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || `Request failed: ${response.statusText}`);
  }
}

// --- Access Rules -----------------------------------------------------------

// Carries the HTTP status and structured detail (409: { message, rule_id, current };
// 422: { message, preview }) so callers can show conflicts and findings.
export class RbacApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, message: string, detail: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

async function rbacFetch<T>(path: string, init?: RequestInit, contentType: string = 'application/json'): Promise<T> {
  const response = await fetch(`${API_BASE_URL}/rbac${path}`, {
    ...init,
    headers: getHeaders(contentType),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    const detail = body?.detail;
    const message =
      typeof detail === 'string'
        ? detail
        : (detail && typeof detail === 'object' && 'message' in detail && String(detail.message)) ||
          `Request failed: ${response.statusText}`;
    throw new RbacApiError(response.status, message, detail);
  }
  return response.json();
}

function rbacForm(fields: Record<string, string | Blob>): FormData {
  const form = new FormData();
  Object.entries(fields).forEach(([key, value]) => form.append(key, value));
  return form;
}

export async function getRbacPermissions(): Promise<RbacPermissions> {
  return rbacFetch('/permissions');
}

export async function getRbacSheets(): Promise<RbacSheetInfo[]> {
  return rbacFetch('/sheets');
}

export async function getRbacRules(params: {
  sheet?: string;
  q?: string;
  includeDeleted?: boolean;
  offset?: number;
  limit?: number;
} = {}): Promise<RbacRulesPage> {
  const search = new URLSearchParams();
  if (params.sheet) search.set('sheet', params.sheet);
  if (params.q) search.set('q', params.q);
  if (params.includeDeleted) search.set('include_deleted', 'true');
  if (params.offset !== undefined) search.set('offset', String(params.offset));
  if (params.limit !== undefined) search.set('limit', String(params.limit));
  const qs = search.toString();
  return rbacFetch(`/rules${qs ? `?${qs}` : ''}`);
}

export async function validateRbacChanges(body: RbacChangeSetIn): Promise<RbacChangeSetPreview> {
  return rbacFetch('/changes/validate', { method: 'POST', body: JSON.stringify(body) });
}

export async function commitRbacChanges(body: RbacChangeSetIn): Promise<RbacChangeSetResult> {
  return rbacFetch('/changes', { method: 'POST', body: JSON.stringify(body) });
}

export async function getRbacHistory(offset = 0, limit = 50): Promise<RbacHistoryPage> {
  return rbacFetch(`/history?offset=${offset}&limit=${limit}`);
}

export async function getRbacChangeSet(changeSetId: string): Promise<RbacChangeSetDetail> {
  return rbacFetch(`/history/${encodeURIComponent(changeSetId)}`);
}

export async function validateRbacRevert(changeSetId: string, reason: string): Promise<RbacChangeSetPreview> {
  return rbacFetch(`/history/${encodeURIComponent(changeSetId)}/revert/validate`, {
    method: 'POST',
    body: JSON.stringify({ reason }),
  });
}

export async function revertRbacChangeSet(changeSetId: string, reason: string): Promise<RbacChangeSetResult> {
  return rbacFetch(`/history/${encodeURIComponent(changeSetId)}/revert`, {
    method: 'POST',
    body: JSON.stringify({ reason }),
  });
}

export async function previewRbacGrantImport(file: File): Promise<RbacGrantImportPreview> {
  return rbacFetch('/grant-imports/preview', { method: 'POST', body: rbacForm({ file }) }, '');
}

export async function runRbacGrantImport(file: File, fingerprint: string, reason: string): Promise<RbacChangeSetResult> {
  return rbacFetch('/grant-imports', { method: 'POST', body: rbacForm({ file, fingerprint, reason }) }, '');
}

export async function getRbacImports(): Promise<RbacImportSummary[]> {
  return rbacFetch('/imports');
}

export async function previewRbacImport(file: File): Promise<RbacImportPreview> {
  return rbacFetch('/imports/preview', { method: 'POST', body: rbacForm({ file }) }, '');
}

export async function runRbacImport(
  file: File,
  previewId: string,
  mode: 'initial' | 'reset',
  confirmation = '',
): Promise<RbacImportResult> {
  return rbacFetch(
    '/imports',
    { method: 'POST', body: rbacForm({ file, preview_id: previewId, mode, confirmation }) },
    '',
  );
}

export async function getRbacExports(): Promise<RbacExportStatus> {
  return rbacFetch('/exports');
}

export async function runRbacExport(force = false): Promise<RbacExportRun> {
  return rbacFetch('/exports', { method: 'POST', body: JSON.stringify({ force }) });
}

export async function testRbacExportPath(target: string): Promise<RbacPathCheckResult> {
  return rbacFetch('/exports/test-path', { method: 'POST', body: JSON.stringify({ target }) });
}

export async function compareRbacExport(sheet: string, file: File): Promise<RbacCompareResult> {
  return rbacFetch('/exports/compare', { method: 'POST', body: rbacForm({ sheet, file }) }, '');
}

// Downloads an archived export file through the authenticated API (never by path).
export async function downloadRbacExportFile(exportId: string, fileId: string): Promise<void> {
  const response = await fetch(
    `${API_BASE_URL}/rbac/exports/${encodeURIComponent(exportId)}/files/${encodeURIComponent(fileId)}`,
    { headers: getHeaders('') },
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(typeof body?.detail === 'string' ? body.detail : `Download failed: ${response.statusText}`);
  }
  const blob = await response.blob();
  const disposition = response.headers.get('Content-Disposition') || '';
  const match = disposition.match(/filename="?([^"]+)"?/);
  const objectUrl = window.URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = objectUrl;
  a.download = match ? match[1] : 'export.csv';
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.URL.revokeObjectURL(objectUrl);
}

export const api = {
  createRequest,
  getRequests,
  getPaginatedRequests,
  getEnforcementActions,
  getRequest,
  getRequestGraph,
  approveRequest,
  bulkApproveRequests,
  rejectRequest,
  deleteRequest,
  getApprovals,
  completeTraining,
  getDelegations,
  createDelegation,
  deleteDelegation,
  editRequestParameters,
  getTrainingStatus,
  uploadTrainingData,
  getAllowlist,
  createAllowlistEntry,
  updateAllowlistEntry,
  deleteAllowlistEntry,
  getDataAssets,
  getAccessibleAssetIds,
  getDomainHierarchy,
  getLegacyMappings,
  createLegacyMapping,
  updateLegacyMapping,
  deleteLegacyMapping,
  importLegacyMappings,
  getMetricViews,
  getMetricViewDetail,
  getMetricViewDefinitions,
  getDataContracts,
  getContractHistory,
  reportDataIssue,
  getCertificationDetail,
  createDataContract,
  syncDataContracts,
  deleteDataContract,
  downloadCertificationReport,
  checkPolicy,
  getOdpsList,
  draftOdps,
  saveOdps,
  getOdpsHistory,
  deleteOdps,
  getSystemSchedules,
  getDigestInfo,
  sendDigestNow,
  purgeSentinelRuns,
  deleteSentinelRun,
  getTargetWorkspaces,
  getDatabricksDashboards,
  getDatabricksJobs,
  getDatabricksApps,
  getDatabricksGenieSpaces,
  getTableLineage,
  getAssetAccess,
  getTableDetails,
  getTablePreview,
  getTableSummary,
  getTableModeledIn,
  listContextDomains,
  getContextDomain,
  createContextDomain,
  updateContextDomain,
  deleteContextDomain,
  getContextDocument,
  createContextDocument,
  uploadContextDocument,
  updateContextDocument,
  deleteContextDocument,
  searchContextCatalog,
  getContextSearchStatus,
  exportContextCatalogBundle,
  importContextCatalogBundle,
  markContextDocumentReviewed,
  getContextReviewQueue,
  getContextAssignedToMe,
  getContextStaleness,
  runContextStaleReminders,
  requestContextDocumentReviews,
  sendContextStaleTestMessage,
  getContextReviews,
  runContextReviews,
  reviewContextDocument,
  getContextDocumentReview,
  applyContextReview,
  getContextCatalogGitStatus,
  syncContextCatalogFromGit,
  getAgentSuggestions,
  warmUserContext,
  listChatSessions,
  getChatSession,
  putChatSession,
  renameChatSession,
  deleteChatSession,
  deleteChatSessions,
  listMyWorkspaces,
  listPins,
  pinAsset,
  unpinAsset,
  submitFeedback,
  listFeedback,
  getFeedback,
  updateFeedback,
  deleteFeedback,
  listWorkflows,
  getWorkflow,
  createWorkflow,
  updateWorkflow,
  publishWorkflow,
  unpublishWorkflow,
  setWorkflowDisabled,
  deleteWorkflow,
  validateSpec,
  evaluateSpec,
  generateWorkflowInstructions,
  listWorkflowTests,
  createWorkflowTest,
  updateWorkflowTest,
  deleteWorkflowTest,
  generateWorkflowTests,
  runWorkflowTests,
  getWorkflowTestRunGroup,
  listWorkflowTools,
  testSpec,
  cloneWorkflow,
  listWorkflowVersions,
  rollbackWorkflow,
  exportWorkflowsBundle,
  importWorkflowsBundle,
  listTrainingCourses,
  trainingMediaStreamUrl,
  recordTrainingConsumption,
  adminListTrainingTracks,
  adminCreateTrainingTrack,
  adminUpdateTrainingTrack,
  adminDeleteTrainingTrack,
  adminCreateTrainingCourse,
  adminUpdateTrainingCourse,
  adminDeleteTrainingCourse,
  adminUploadTrainingMedia,
  adminDeleteTrainingMedia,
  adminSyncTrainingCatalog,
  adminAcademyCatalogStatus,
  adminSearchAcademyCatalog,
  adminAcademySuggestions,
  adminLinkAcademyCourse,
  adminTrainingConsumptionAnalytics,
  getPreviewFeatures,
  getPreviewSyncStatus,
  startPreviewSync,
  requestPreviewFeature,
  updatePreviewFeature,
  createManualPreviewFeature,
  matchPreviewFeature,
  removePreviewFeature,
  getRbacPermissions,
  getRbacSheets,
  getRbacRules,
  validateRbacChanges,
  commitRbacChanges,
  getRbacHistory,
  getRbacChangeSet,
  validateRbacRevert,
  revertRbacChangeSet,
  getRbacImports,
  previewRbacImport,
  runRbacImport,
  previewRbacGrantImport,
  runRbacGrantImport,
  getRbacExports,
  runRbacExport,
  testRbacExportPath,
  compareRbacExport,
  downloadRbacExportFile,
};

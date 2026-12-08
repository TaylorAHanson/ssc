export type RequestStatus =
  | 'pending'
  | 'manager_approval'
  | 'data_owner_approval'
  | 'training_pending'
  /** Parked on a `manual_task` gate: waiting on a person to do off-platform work. */
  | 'manual_task_pending'
  | 'provisioning'
  | 'completed'
  | 'rejected'
  | 'failed';

// Request types are data-driven: a workflow's type is whatever string key an
// admin authors + publishes (UI/agent), so this is an open string alias rather
// than a fixed union. Effort estimates and labels fall back to a default for
// types the frontend hasn't seen before.
export type RequestType = string;

export interface RoleMapping {
  id: number;
  external_role: string;
  internal_role: string;
}

export interface User {
  id: string;
  email: string;
  full_name?: string;
  is_active: boolean;
  roles: string[];
  created_at?: string;
  updated_at?: string;
  entitlements?: string[];
  /** Capability ids the user holds (see GET /roles/capabilities). Only on /roles/me. */
  capabilities?: string[];
}

/** Display persona: the user's highest role. Access checks use capabilities. */
export type UserPersona =
  | 'Super Admin'
  | 'Application Admin'
  | 'Governance Admin'
  | 'Security Admin'
  | 'Ops Admin'
  | 'User';

/** Roles in priority order, mirrored from the backend capability registry. */
export const ROLE_PRIORITY: UserPersona[] = [
  'Super Admin',
  'Application Admin',
  'Governance Admin',
  'Security Admin',
  'Ops Admin',
  'User',
];

/** One row of the "What each role can do" grid. */
export interface CapabilityInfo {
  id: string;
  label: string;
  description: string;
  group: string;
  /** Roles holding it now, Super Admin first (not counting roles a setting adds). */
  roles: string[];
  /** The built-in default, in the same form. */
  default_roles: string[];
  /** Whether a Super Admin has changed it from the default. */
  customized: boolean;
  /** Why the row can't be edited on this page, or null when it can. */
  locked_reason?: string | null;
  also_from_setting?: { key: string; label: string; current_roles: string[] } | null;
  note?: string | null;
}

/** One saved change to the grid (newest first in `recent_changes`). */
export interface CapabilityChange {
  id: number;
  capability_id: string;
  capability_label: string;
  action: string;
  roles_before: string[];
  roles_after: string[];
  changed_by?: string | null;
  changed_at?: string | null;
}

export interface RoleInfo {
  key: string;
  label: string;
  description: string;
  mapped_identities: string[];
}

export interface CapabilityGrid {
  roles: RoleInfo[];
  groups: string[];
  capabilities: CapabilityInfo[];
  can_manage_roles: boolean;
  /** Role columns that may be ticked (every role but Super Admin). */
  editable_roles: string[];
  recent_changes: CapabilityChange[];
}

export type Environment = 'dev' | 'test' | 'stage' | 'prod';

export interface Request {
  id: string;
  type: RequestType;
  title: string;
  status: RequestStatus;
  createdAt: string;
  updatedAt: string;
  stateMachine: StateMachineState;
  requiresTraining?: boolean;
  trainingCompleted?: boolean;
  environment?: Environment;
  requester_email?: string;
  lastError?: RequestError | null;
  metadata?: Record<string, unknown>;
  /** The requester's chat: only when they chose to share it, or on requests from before that choice. */
  conversation?: ChatMessage[];
  /** What the requester confirmed before submitting. Absent on older requests. */
  requestSummary?: RequestSummary | null;
  approvals?: Approval[];
}

/** The confirmation a requester agreed to, stored with the request for approvers. */
export interface RequestSummary {
  /** The assistant's summary the requester was asked to confirm (markdown). */
  summary?: string;
  /** The requester's reply, e.g. "Submit request". */
  confirmation?: string;
  /** The requester clicked "Submit and share this chat". */
  conversation_shared?: boolean;
  captured_at?: string;
}

/** What the poller recorded when the request's last step failed (`last_error`). */
export interface RequestError {
  error?: string;
  traceback?: string;
  permanent?: boolean;
  retry_count?: number;
  worker_id?: string;
  note?: string;
}

export interface ProgressInfo {
  message: string;
  percent: number;
  timestamp: string;
}

export interface StateMachineState {
  currentState: string;
  states: State[];
  currentProgress?: ProgressInfo;
  parallelPaths?: ParallelPath[];
  completedStates?: string[];
  activeStates?: string[];
}

export interface State {
  id: string;
  name: string;
  isActive: boolean;
  isCompleted: boolean;
  isInitial: boolean;
  isFinal: boolean;
  completedAt?: string;
  startedAt?: string;
  // Gate type for approval steps ("data_owner", "manager", ...); undefined for
  // non-gate steps. Used to render the approval step's assigned approver(s).
  gateType?: string;
  /** What to call the gate when its type alone would mislead, e.g. "Access rule approvers". */
  gateLabel?: string | null;
  facts?: {
    type: string;
    data: Record<string, unknown>;
    timestamp: string;
  }[];
}

// Legacy types kept for backwards compatibility (not used in new structure)
export interface ParallelPath {
  id: string;
  name: string;
  states: PathState[];
  required: boolean;
}

export interface PathState {
  id: string;
  name: string;
  status: 'pending' | 'active' | 'completed';
  order: number;
}

export interface BannerMessage {
  id: string;
  message: string;
  active: boolean;
  createdAt: string;
}

export type ApprovalType =
  | 'platform_admin'
  | 'data_owner'
  | 'manager'
  | 'security'
  /** Not an authorization: a person completes off-platform work and marks it
   *  done. Shares the inbox and endpoints with approvals. */
  | 'manual_task';

/** A markdown report an earlier workflow step produced for approvers to read. */
export interface StepReport {
  step: string;
  tool: string;
  title: string;
  markdown: string;
  createdAt?: string;
}

export interface Approval {
  id: string;
  requestId: string;
  requestTitle: string;
  requestType: RequestType;
  approvalType: ApprovalType;
  requestedBy: string;
  requestedByEmail: string;
  assignedToEmail?: string;
  assignedToRole?: string;
  approvedBy?: string;
  approvedAt?: string;
  rejectedBy?: string;
  rejectedAt?: string;
  status: 'pending' | 'approved' | 'rejected' | 'delegated' | 'superseded';
  createdAt: string;
  updatedAt: string;
  rejectionNote?: string;
  delegatedTo?: string;
  delegatedToEmail?: string;
  requestConversation?: ChatMessage[];
  requestSummary?: RequestSummary | null;
  /** Filtered workflow input parameters shown to the approver for context. */
  workflowParameters?: Record<string, unknown>;
  /** Explanation of why this approval was superseded by a parameter edit. */
  supersededNote?: string;
  /** The current user submitted this request. */
  isOwnRequest?: boolean;
  /** The current user can't approve it (their own request, with self-approval blocked). */
  selfApprovalBlocked?: boolean;
  /**
   * The current user may approve or reject it: a designated approver, or a Super Admin
   * while break-glass approvals are on. False = they only see it (read-only).
   */
  canAct?: boolean;
  /** ...and only through the Super Admin break-glass override, which is recorded. */
  actsByBreakGlass?: boolean;
  /** This decision was a Super Admin's break-glass override, not a designated approver's. */
  breakGlass?: boolean;
  /** The caller (an Application Admin) may Edit & Restart the request from this approval. */
  canEditParameters?: boolean;
  /** Who approves, when the gate's group comes from a setting, e.g. "UC securables approvers: grp_x". */
  approverLabel?: string | null;
  /** `manual_task` only: the work the assignee must complete, shown verbatim. */
  instructions?: string;
  /** `manual_task` only: SLA deadline, so an ignored task can show as overdue. */
  dueAt?: string;
  /** Reports from earlier steps (e.g. an automated code review), latest per step. */
  reports?: StepReport[];
}

export interface ApprovalAction {
  approvalId: string;
  action: 'approve' | 'reject' | 'delegate' | 'edit';
  note?: string;
  delegatedToEmail?: string;
  /** New parameters to apply when action is 'edit'. */
  newParameters?: Record<string, unknown>;
}

export interface ChatMessage {
  id: string;
  type: 'user' | 'agent';
  content: string;
  timestamp: Date;
}

export interface FollowUpQuestion {
  id: string;
  question: string;
  type: 'text' | 'select' | 'multi-select' | 'radio';
  options?: string[];
  required: boolean;
  answer?: string | string[];
}

export interface AgentAction {
  id: string;
  description: string;
  type: RequestType;
  approved: boolean;
}

export interface ConversationState {
  initialQuery: string;
  messages: ChatMessage[];
  currentQuestionIndex: number;
  followUpQuestions: FollowUpQuestion[];
  answers: Record<string, string | string[]>;
  agentActions: AgentAction[];
  showConfirmation: boolean;
  formRoute?: {
    path: string;
    title: string;
  };
  context?: {
    type: 'paas' | 'daas';
    title: string;
    initialPrompt?: string;
  };
}

export interface AssetLink {
  id: string;
  type: 'github' | 'confluence' | 'video' | 'documentation' | 'other';
  label: string;
  url: string;
}

export interface DesignPatternComment {
  id: string;
  designPatternId: string;
  author: string;
  authorEmail: string;
  content: string;
  createdAt: string;
  updatedAt: string;
}

export interface DesignPattern {
  id: string;
  title: string;
  description: string;
  author: string;
  authorEmail: string;
  team: string;
  tags: string[];
  githubUrl: string;
  assetLinks: AssetLink[];
  comments: DesignPatternComment[];
  createdAt: string;
  updatedAt: string;
  viewCount: number;
}

export interface Delegation {
  id: string;
  delegator_email: string;
  delegatee_email: string;
  start_date: string;
  end_date: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface DelegationCreate {
  delegatee_email: string;
  start_date: string;
  end_date: string;
}

export interface Branding {
  brand_name: string;
  brand_logo_url: string;
  brand_color_primary: string;
  brand_color_secondary: string;
}

export interface PromptDef {
  label: string;
  prompt: string;
}

export interface ReportSubscription {
  id: string;
  name: string;
  subscribers: string;
  schedule_cron: string;
  prompts: PromptDef[];
  is_active: boolean;
  last_run_at: string | null;
  next_run_at: string;
  created_at: string;
  updated_at: string | null;
}

export interface ReportSubscriptionCreate {
  name: string;
  subscribers: string;
  schedule_cron: string;
  prompts: PromptDef[];
  is_active: boolean;
}

export interface ReportSubscriptionUpdate {
  name?: string;
  subscribers?: string;
  schedule_cron?: string;
  prompts?: PromptDef[];
  is_active?: boolean;
}

export interface ExecutionSummary {
  id: string;
  title: string;
  status: string;
  created_at: string;
  completed_at: string | null;
}

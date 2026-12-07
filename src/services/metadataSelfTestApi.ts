/** Typed client for the Metadata Manager self-test API, `/api/v1/metadata/selftest` (Super Admins only). */

import { METADATA_BASE, call, headers, post, toError } from './metadataApi';

export type SelfTestCheckStatus = 'pending' | 'running' | 'pass' | 'warn' | 'fail' | 'skip';
export type SelfTestStage = 'gates' | 'blast_radius' | 'write_test' | 'independent';
export type SelfTestVerdict = 'pass' | 'pass_with_warnings' | 'fail' | 'incomplete';

export interface SelfTestCheck {
  id: string;
  stage: SelfTestStage;
  title: string;
  status: SelfTestCheckStatus;
  summary: string;
  details: string[];
  evidence: Record<string, unknown>;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface SelfTestOptions {
  schema_name: string;
  forbidden_catalogs: string[];
  tag_key: string;
  test_removal_limit: boolean;
}

export interface SelfTestRun {
  id: string;
  actor: string;
  actor_display?: string | null;
  state: 'running' | 'finished' | 'failed';
  verdict?: SelfTestVerdict | null;
  verdict_reason: string;
  options: SelfTestOptions;
  started_at: string;
  finished_at?: string | null;
  progress: string;
  scratch_table?: string | null;
  leftovers: string[];
  window_start?: string | null;
  window_end?: string | null;
  deployment: Record<string, unknown>;
  checks: SelfTestCheck[];
}

export interface SelfTestSummary {
  id: string;
  actor: string;
  state: SelfTestRun['state'];
  verdict?: SelfTestVerdict | null;
  schema_name: string;
  started_at: string;
  finished_at?: string | null;
}

export interface SelfTestDefaults {
  enabled: boolean;
  reconcile_mode: string;
  managed_catalogs: string[];
  enforce_schemas: string[];
  schema_choices: string[];
  suggested_forbidden: string[];
  removal_limit: number;
  quiet_minutes: number;
  running_id?: string | null;
}

export const getSelfTestDefaults = () => call<SelfTestDefaults>('/selftest/defaults');
export const listSelfTests = () => call<SelfTestSummary[]>('/selftest/runs');
export const getSelfTest = (id: string) => call<SelfTestRun>(`/selftest/runs/${encodeURIComponent(id)}`);
export const startSelfTest = (options: SelfTestOptions) => post<SelfTestRun>('/selftest/runs', options);
export const recheckSelfTest = (id: string) => post<SelfTestRun>(`/selftest/runs/${encodeURIComponent(id)}/recheck`, {});

/** Saves the Markdown report through the browser. */
export async function downloadSelfTestReport(id: string): Promise<void> {
  const response = await fetch(`${METADATA_BASE}/selftest/runs/${encodeURIComponent(id)}/report.md`, { headers: headers() });
  if (!response.ok) throw await toError(response);
  const blob = new Blob([await response.text()], { type: 'text/markdown' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `metadata-self-test-${id}.md`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

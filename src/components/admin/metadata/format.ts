import { format, formatDistanceToNow, parseISO } from 'date-fns';
import type {
  ActorType,
  ApprovalRouting,
  ChangeEvent,
  ChangeItem,
  ChangeOpType,
  ChangeSet,
  ChangeSource,
  DomainTag,
  DriftEntry,
  ItemDecision,
  KeyPolicy,
  MetadataConfig,
  ObjectSummary,
  SecurableType,
  Tags,
} from '../../../types/metadata';
import { RELATION_TYPES } from '../../../types/metadata';

// Naive UTC datetimes (no zone suffix) are read as UTC.
export const parseUtc = (value: string): Date => parseISO(/Z|[+-]\d{2}:?\d{2}$/.test(value) ? value : `${value}Z`);

export function formatTime(value: string | null | undefined): string {
  if (!value) return '—';
  const d = parseUtc(value);
  return Number.isNaN(d.getTime()) ? value : format(d, 'MMM d, yyyy HH:mm');
}

export function relativeTime(value: string | null | undefined): string {
  if (!value) return '';
  const d = parseUtc(value);
  return Number.isNaN(d.getTime()) ? '' : formatDistanceToNow(d, { addSuffix: true });
}

export const plural = (n: number, one: string, many = `${one}s`): string => `${n.toLocaleString()} ${n === 1 ? one : many}`;

export const TYPE_LABELS: Record<SecurableType, string> = {
  catalog: 'Catalog',
  schema: 'Schema',
  table: 'Table',
  view: 'View',
  materialized_view: 'Materialized view',
  streaming_table: 'Streaming table',
  metric_view: 'Metric view',
  column: 'Column',
};

export const SOURCE_LABELS: Record<ChangeSource, string> = {
  ui: 'Metadata Manager',
  api: 'API',
  mcp: 'MCP',
  agent: 'Assistant',
  adopt: 'Adopted',
  import: 'Import',
  system: 'System',
  revert: 'Revert',
  ai: 'AI-generated',
};

export const sourceLabel = (source: string | null | undefined): string =>
  source ? SOURCE_LABELS[source as ChangeSource] ?? source.replace(/_/g, ' ') : '—';

export const ACTOR_TYPE_LABELS: Record<ActorType, string> = {
  user: 'Person',
  service_principal: 'Service principal',
  system: 'System',
};

export const OPERATION_LABELS: Record<ChangeOpType, string> = {
  set_tags: 'Add or change tags',
  unset_tags: 'Remove tags',
  replace_tags: 'Replace all tags',
  set_comment: 'Set descriptions',
  clear_comment: 'Clear descriptions',
};

export const ROUTING_OPTIONS: { value: ApprovalRouting; label: string; hint: string }[] = [
  {
    value: 'request',
    label: 'Send the whole change for approval',
    hint: 'If any edit needs approval, nothing is saved until the approvers agree; then everything is saved together.',
  },
  {
    value: 'split',
    label: 'Save what I can now, send the rest for approval',
    hint: 'Edits you may make yourself are saved straight away; the others go to their approvers.',
  },
  {
    value: 'reject',
    label: 'Don’t save anything if approval is needed',
    hint: 'Useful for checking: if any edit needs approval, nothing is saved or sent.',
  },
];

/** `pii` for a key-only tag, `classification=restricted` otherwise. */
export const tagText = (key: string, value: string | null | undefined): string =>
  value === null || value === undefined || value === '' ? key : `${key}=${value}`;

export const objectLabel = (name: string, column?: string | null): string => (column ? `${name}.${column}` : name);

export function fqnKey(name: string, column?: string | null): string {
  const base = name.trim().toLowerCase();
  return column ? `${base}::${column.trim().toLowerCase()}` : base;
}

/** Tags as shown for a row: desired tags when managed, else what Unity Catalog reports. */
export const displayTags = (s: ObjectSummary): Tags => (s.managed ? s.tags : s.observed_tags ?? s.tags ?? {});

// --- Tag filters ---------------------------------------------------------------------

/** `key=value`, `key` (has it) or `!key` (lacks it). */
export interface TagFilterChip {
  raw: string;
  op: 'eq' | 'exists' | 'missing';
  key: string;
  value: string | null;
}

export function parseTagFilter(text: string): TagFilterChip | null {
  const raw = text.trim();
  if (!raw) return null;
  if (raw.startsWith('!')) {
    const key = raw.slice(1).trim();
    return key ? { raw: `!${key}`, op: 'missing', key, value: null } : null;
  }
  const eq = raw.indexOf('=');
  if (eq < 0) return { raw, op: 'exists', key: raw, value: null };
  const key = raw.slice(0, eq).trim();
  const value = raw.slice(eq + 1).trim();
  return key ? { raw: `${key}=${value}`, op: 'eq', key, value: value || null } : null;
}

export function describeTagFilter(chip: TagFilterChip): string {
  if (chip.op === 'missing') return `without ${chip.key}`;
  if (chip.op === 'exists') return `has ${chip.key}`;
  return chip.value === null ? `${chip.key} (key only)` : `${chip.key} = ${chip.value}`;
}

const isTagToken = (w: string) => w.includes('=') || (w.startsWith('!') && w.length > 1);

/** Splits a search string into free text and tag filter tokens (`a=b`, `!a`; `a=*` means "has a"). */
export function splitSearch(text: string): { q: string; tags: string[] } {
  const words = text.trim().split(/\s+/).filter(Boolean);
  const tags = words
    .filter(isTagToken)
    .map((w) => parseTagFilter(w.endsWith('=*') ? w.slice(0, -2) : w)?.raw)
    .filter((t): t is string => !!t);
  const q = words.filter((w) => !isTagToken(w)).join(' ');
  return { q, tags };
}

// --- Drift ---------------------------------------------------------------------------

/** Desired vs observed for a search result, for lists where only the summary is loaded. */
export function summaryDrift(s: ObjectSummary, exemptKeys: string[]): DriftEntry[] {
  if (!s.managed || !s.observed_tags) return [];
  const out: DriftEntry[] = [];
  const desired = s.tags ?? {};
  const observed = s.observed_tags ?? {};
  const norm = (v: string | null | undefined) => (v === '' || v === undefined ? null : v);
  for (const [k, v] of Object.entries(desired)) {
    if (!(k in observed)) out.push({ field: 'tag', key: k, desired: v, observed: null, kind: 'missing', exempt: exemptKeys.includes(k) });
    else if (norm(observed[k]) !== norm(v)) out.push({ field: 'tag', key: k, desired: v, observed: observed[k], kind: 'changed', exempt: exemptKeys.includes(k) });
  }
  for (const [k, v] of Object.entries(observed)) {
    if (!(k in desired)) out.push({ field: 'tag', key: k, desired: null, observed: v, kind: 'extra', exempt: exemptKeys.includes(k) });
  }
  const dc = s.comment ?? null;
  const oc = s.observed_comment ?? null;
  if (dc !== oc) out.push({ field: 'comment', key: null, desired: dc, observed: oc, kind: dc === null ? 'extra' : oc === null ? 'missing' : 'changed', exempt: false });
  return out;
}

export const DRIFT_KIND_LABELS: Record<DriftEntry['kind'], string> = {
  missing: 'Missing in Unity Catalog',
  extra: 'Only in Unity Catalog',
  changed: 'Different value',
};

// --- Change events and sets ----------------------------------------------------------

const ACTION_LABELS: Record<string, string> = {
  tag_set: 'Set tag',
  tag_unset: 'Removed tag',
  comment_set: 'Set description',
  comment_clear: 'Cleared description',
  object_create: 'Started being managed',
  object_delete: 'Stopped being managed',
  object_restore: 'Restored object',
  object_state: 'Object state changed',
};

export const actionLabel = (action: string): string => ACTION_LABELS[action] ?? action.replace(/_/g, ' ');

/** A before/after snapshot as text: `{value, version}` for tags and descriptions. */
export function eventValue(snapshot: Record<string, unknown> | null | undefined): { text: string; kind: 'none' | 'keyonly' | 'value' } {
  if (!snapshot) return { text: 'none', kind: 'none' };
  if ('value' in snapshot) {
    const v = snapshot.value;
    return v === null || v === undefined || v === '' ? { text: 'key only', kind: 'keyonly' } : { text: String(v), kind: 'value' };
  }
  const entries = Object.entries(snapshot);
  if (!entries.length) return { text: 'none', kind: 'none' };
  return { text: entries.map(([k, v]) => `${k}: ${typeof v === 'string' ? v : JSON.stringify(v)}`).join(', '), kind: 'value' };
}

/** Each count's wording as [one, many], so "1 tag set" and "2 tags set" both read right. */
const SUMMARY_LABELS: Record<string, [string, string]> = {
  objects: ['object', 'objects'],
  tags_set: ['tag set', 'tags set'],
  tags_unset: ['tag removed', 'tags removed'],
  comments: ['description changed', 'descriptions changed'],
  created: ['object started being managed', 'objects started being managed'],
  restored: ['object restored', 'objects restored'],
  unmanaged: ['object no longer managed', 'objects no longer managed'],
};

/** Readable counts from a change set's summary (falls back to its events). */
export function changeSetCounts(cs: ChangeSet): string[] {
  const parts = Object.entries(cs.summary ?? {})
    .filter(([, v]) => typeof v === 'number' && v > 0)
    .map(([k, v]) => {
      const n = v as number;
      const [one, many] = SUMMARY_LABELS[k] ?? [k.replace(/_/g, ' '), k.replace(/_/g, ' ')];
      return `${n.toLocaleString()} ${n === 1 ? one : many}`;
    });
  if (parts.length) return parts;
  return cs.events.length ? [plural(cs.events.length, 'change')] : [];
}

export const eventsByObject = (events: ChangeEvent[]): [string, ChangeEvent[]][] => {
  const map = new Map<string, ChangeEvent[]>();
  events.forEach((e) => map.set(e.fqn_key, [...(map.get(e.fqn_key) ?? []), e]));
  return [...map.entries()];
};

// --- Preview decisions ---------------------------------------------------------------

/** Part of an undo that stops managing the object; Unity Catalog keeps the value. */
export const stopsManaging = (item: ChangeItem): boolean => !!item.unchanged_in_uc && item.object_exists;

export function describeItem(item: ChangeItem): string {
  const v = (s: string | null | undefined) => (s === null || s === undefined || s === '' ? '(key only)' : s);
  if (stopsManaging(item)) {
    if (item.field === 'tag') return `Stop managing ${item.key} (Unity Catalog keeps ${v(item.before)})`;
    return item.before_exists ? `Stop managing the description (Unity Catalog keeps “${item.before ?? ''}”)` : 'Stop managing this object';
  }
  if (item.unchanged_in_uc) {
    return item.field === 'comment' ? `Keep the description “${item.after ?? ''}”` : `Keep ${item.key}${item.after ? `=${item.after}` : ' (key only)'}`;
  }
  if (item.field === 'comment') {
    if (item.action === 'comment_clear') return 'Clear the description';
    return item.before_exists && item.before ? `Change the description to “${item.after ?? ''}”` : `Set the description to “${item.after ?? ''}”`;
  }
  if (item.action === 'unset') return `Remove ${item.key}${item.before_exists ? ` (was ${v(item.before)})` : ''}`;
  if (item.before_exists) return `${item.key}: ${v(item.before)} → ${v(item.after)}`;
  return `${item.before_hidden ? 'Set' : 'Add'} ${item.key}${item.after ? `=${item.after}` : ' (key only)'}`;
}

/** Directly saved edits, leaving out values Unity Catalog already has. */
export const realEditCount = (p: { direct_count: number; kept_count?: number }): number => p.direct_count - (p.kept_count ?? 0);

export const reasonHint = (min: number): string => (min > 0 ? `at least ${min} characters` : 'optional');

export type Outcome = 'direct' | 'approval' | 'denied';

export function outcomeOf(d: ItemDecision): Outcome {
  if (d.findings.some((f) => f.severity === 'deny')) return 'denied';
  if (d.decision.allowed && !d.decision.needs_approval) return 'direct';
  if (d.decision.needs_approval || d.decision.can_request) return 'approval';
  return 'denied';
}

export const VIA_LABELS: Record<string, string> = {
  admin: 'as an admin',
  owner: 'as an owner',
  uc_owner: 'as the Unity Catalog owner',
  principal: 'within the principal’s scope',
  none: '',
};

export function newIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID();
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

/** The key's policy, matched case-insensitively as the server does. */
export function policyFor(config: MetadataConfig, key: string): KeyPolicy | undefined {
  const wanted = key.trim().toLowerCase();
  return wanted ? config.key_policies.find((p) => p.key.toLowerCase() === wanted) : undefined;
}

/** Mirrors the server's applies_to: blank = everything; `table` or `relation` = any table-like type. */
export function policyApplies(policy: KeyPolicy, type: SecurableType): boolean {
  if (!policy.applies_to.length) return true;
  return policy.applies_to.includes(type) || (RELATION_TYPES.includes(type) && policy.applies_to.some((k) => k === 'table' || k === 'relation'));
}

const KIND_NAMES: Record<string, string> = {
  catalog: 'catalogs',
  schema: 'schemas',
  table: 'tables and views',
  relation: 'tables and views',
  view: 'views',
  materialized_view: 'materialized views',
  streaming_table: 'streaming tables',
  metric_view: 'metric views',
  column: 'columns',
};

/** Where a key may be set, in words ("catalogs and schemas"), as the server words it. */
export function policyWhere(policy: KeyPolicy): string {
  const names = [...new Set(policy.applies_to.map((k) => KIND_NAMES[k] ?? k))];
  return names.length <= 1 ? names[0] ?? 'any object' : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

/**
 * Why this key can't go on every object of these types (its policy's applies_to reserves it for, say,
 * catalogs), or null. No types = no check.
 */
export function placementProblem(config: MetadataConfig, key: string, types: SecurableType[]): string | null {
  const policy = policyFor(config, key);
  if (!policy || types.every((t) => policyApplies(policy, t))) return null;
  return `${policy.key} is reserved for ${policyWhere(policy)}, so it can’t be set here.`;
}

/** A required tag can't be removed from an object of this type (the server refuses it); its value can change. */
export function isRequiredTag(config: MetadataConfig, key: string, type: SecurableType): boolean {
  const policy = policyFor(config, key);
  return !!policy?.required && policyApplies(policy, type);
}

/** How a Discover domain or subdomain tag is described in a tooltip. */
export function domainTagTitle(domain: DomainTag): string {
  return domain.kind === 'subdomain'
    ? `Discover subdomain “${domain.name}” of ${domain.parent_key ?? 'its domain'}. Objects with this tag also appear in the parent domain.`
    : `Discover domain “${domain.name}”. Objects with this tag, or in a catalog or schema with it, appear in this domain.`;
}

export const REQUIRED_TAG_TITLE = 'Required tag: it can’t be removed. To change its value, use Add tag with the same key.';

const isExemptKey = (config: MetadataConfig, key: string): boolean => config.exempt_keys.includes(key.trim().toLowerCase());

/**
 * The keys that may be set on every object of these types when only known keys are allowed: exactly
 * what the server accepts (policy keys that apply, minus exempt keys). No types = every policy key.
 */
export function settableKeys(config: MetadataConfig, types: SecurableType[] = []): KeyPolicy[] {
  return config.key_policies
    .filter((p) => !isExemptKey(config, p.key) && types.every((t) => policyApplies(p, t)))
    .sort((a, b) => a.key.localeCompare(b.key));
}

/** Client-side checks that mirror the key policies; the server re-checks on preview. */
export function tagProblem(key: string, value: string | null, config: MetadataConfig): string | null {
  if (!key) return 'Enter a tag key.';
  // Unity Catalog allows spaces inside a key (Discover domain keys often have them), not tabs or line breaks.
  if (hasControlChars(key)) return 'Tag keys can’t contain tabs, line breaks or other control characters.';
  if (isExemptKey(config, key)) return `${key} is managed outside this tool and can’t be edited here.`;
  const policy = policyFor(config, key);
  if (config.key_mode === 'known_only' && !policy) {
    return `${key} isn’t one of the allowed tag keys. Ask an admin to add a key policy for it first.`;
  }
  if (policy?.value_required && !value?.trim()) return `A value is required for ${key}.`;
  if (policy?.allowed_values.length && (value === null || !policy.allowed_values.includes(value))) {
    return `${key} must be one of: ${policy.allowed_values.join(', ')}.`;
  }
  if (policy?.pattern && value !== null && !new RegExp(policy.pattern).test(value)) return `${key} must match ${policy.pattern}.`;
  return null;
}

const hasControlChars = (s: string): boolean => [...s].some((ch) => ch.charCodeAt(0) < 32 || ch.charCodeAt(0) === 127);

/** Mirrors the backend's ObjectKey.parse checks; returns a message or null. */
export function nameProblem(name: string, column?: string | null): string | null {
  const parts = name.trim().split('.');
  if (!name.trim() || parts.length > 3 || parts.some((p) => !p.trim())) return 'Use catalog, catalog.schema or catalog.schema.table.';
  if (parts.some((p) => /[`'";\s]/.test(p.trim()) || hasControlChars(p))) return 'Names can’t contain quotes, semicolons or spaces.';
  if (column?.trim() && parts.length !== 3) return 'A column needs a catalog.schema.table name.';
  if (column && (column.includes('`') || hasControlChars(column))) return 'Column names can’t contain backticks.';
  return null;
}

/** The schemas syncing is limited to, or [] when it writes everywhere (`*`). */
export function limitedSchemas(config: MetadataConfig): string[] {
  const schemas = config.enforce_schemas ?? [];
  return schemas.includes('*') ? [] : schemas;
}

/** Whether syncing writes this object to Unity Catalog: enforce, and inside Enforce only in these schemas. */
export function syncsObject(config: MetadataConfig, key: string): boolean {
  if (config.reconcile_mode !== 'enforce') return false;
  const schemas = config.enforce_schemas ?? [];
  if (schemas.includes('*')) return true;
  const [catalog, schema] = key.split('::')[0].toLowerCase().split('.');
  if (!schema) return false;
  const glob = (p: string) => new RegExp(`^${p.split(/([*?])/).map((s) => (s === '*' ? '.*' : s === '?' ? '.' : s.replace(/[.+^${}()|[\]\\]/g, '\\$&'))).join('')}$`);
  return schemas.some((p) => glob(p).test(`${catalog}.${schema}`));
}

/** Why a saved change to an object syncing doesn't write is only recorded here. */
export function reportOnlyNote(config: MetadataConfig): string {
  if (config.reconcile_mode === 'off') return 'Syncing is off until an admin turns it on.';
  if (config.reconcile_mode === 'enforce') return `Syncing writes only to ${limitedSchemas(config).join(', ')}; everything else is only reported.`;
  return 'Syncing is set to report only until an admin turns it on.';
}

/** The environment a catalog belongs to, from the configured `{base}_dev`-style patterns. */
export function envForCatalog(config: MetadataConfig, catalog: string): string | null {
  const c = catalog.toLowerCase();
  for (const env of config.environments) {
    if (env.catalogs.map((x) => x.toLowerCase()).includes(c)) return env.key;
    if (!env.catalog_pattern) continue;
    const parts = env.catalog_pattern.toLowerCase().split('{base}').map((p) => p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    if (new RegExp(`^${parts.join('.+')}$`).test(c)) return env.key;
  }
  return null;
}

export function inferType(name: string, column?: string | null): SecurableType {
  if (column?.trim()) return 'column';
  const parts = name.trim().split('.').filter(Boolean).length;
  return parts === 1 ? 'catalog' : parts === 2 ? 'schema' : 'table';
}

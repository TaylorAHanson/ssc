import type { MetadataConfig } from '../../../types/metadata';

// Environments run lowest to highest in the order an admin lists them; the last one is production.
// Mirrors backend/app/services/metadata/environments.py (skipped_on_the_way_up, lower_than).

const keysOf = (config: MetadataConfig) => config.environments.map((e) => e.key);

/** The production environment, or null with fewer than two environments. */
export function topEnvironment(config: MetadataConfig): string | null {
  const keys = keysOf(config);
  return keys.length > 1 ? keys[keys.length - 1] : null;
}

/**
 * Why `target` can't be ticked yet, or null when it can: copying up from any source needs every
 * environment in between ticked too (dev to stg needs tst). Copying down is never limited.
 */
export function blockedReason(config: MetadataConfig, sources: string[], ticked: string[], target: string): string | null {
  if (config.promote_in_order === false) return null;
  const keys = keysOf(config);
  const end = keys.indexOf(target);
  if (end < 0) return null;
  for (const source of sources) {
    const start = keys.indexOf(source);
    if (start < 0 || end <= start + 1) continue;
    const missing = keys.slice(start + 1, end).filter((k) => !ticked.includes(k));
    if (missing.length) return `Tick ${missing.join(' and ')} first: changes move up one environment at a time.`;
  }
  return null;
}

/** `ticked` without the environments it no longer reaches in order (after unticking a lower one). */
export function settleTicks(config: MetadataConfig, sources: string[], ticked: string[]): string[] {
  const kept: string[] = [];
  for (const key of keysOf(config)) {
    if (ticked.includes(key) && !blockedReason(config, sources, kept, key)) kept.push(key);
  }
  return kept;
}

/** What starts ticked: every lower environment when every change is in production, else nothing. */
export function defaultTicks(config: MetadataConfig, sources: string[]): string[] {
  const top = topEnvironment(config);
  if (config.push_down_default === false || !top || !sources.length || sources.some((s) => s !== top)) return [];
  return keysOf(config).filter((k) => k !== top);
}

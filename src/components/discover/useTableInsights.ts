import { useEffect, useState } from 'react';
import { api } from '../../services/api';
import type { LineageConsumer, TableLineageResponse, TableModeledInResponse, TableSummaryResponse } from '../../services/api';
import { errorMessage } from '../../lib/errors';

// Table insights are read as the user on the SQL warehouse. Each table's result is
// kept for the page session (the backend caches it for 10 minutes too), so
// reopening a table or switching tabs doesn't run the statements again. A failure
// isn't kept: the next open retries.

type Result<T> = { data: T; error: null } | { data: null; error: string };

function keyedLoader<T>(load: (fqn: string) => Promise<T>) {
  const cache = new Map<string, Promise<Result<T>>>();
  return (fqn: string): Promise<Result<T>> => {
    const key = fqn.toLowerCase();
    let hit = cache.get(key);
    if (!hit) {
      hit = load(fqn).then(
        (data): Result<T> => ({ data, error: null }),
        (e: unknown): Result<T> => {
          cache.delete(key);
          return { data: null, error: errorMessage(e) };
        },
      );
      cache.set(key, hit);
    }
    return hit;
  };
}

const loadSummary = keyedLoader(api.getTableSummary);
const loadModeledIn = keyedLoader(api.getTableModeledIn);
const loadLineage = keyedLoader(api.getTableLineage);

export interface Loaded<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
}

function useKeyed<T>(fqn: string | null | undefined, loader: (fqn: string) => Promise<Result<T>>): Loaded<T> {
  const [state, setState] = useState<{ fqn: string; result: Result<T> } | null>(null);

  useEffect(() => {
    if (!fqn) return;
    let cancelled = false;
    void loader(fqn).then((result) => {
      if (!cancelled) setState({ fqn, result });
    });
    return () => {
      cancelled = true;
    };
  }, [fqn, loader]);

  if (!fqn) return { data: null, loading: false, error: null };
  if (!state || state.fqn !== fqn) return { data: null, loading: true, error: null };
  return { data: state.result.data, loading: false, error: state.result.error };
}

/** Size, files, when the data last changed, column count, column tags and keys of a table. */
export function useTableSummary(fqn: string | null | undefined): Loaded<TableSummaryResponse> {
  return useKeyed(fqn, loadSummary);
}

/** Metric views built on a table, as far as the current user can read their definitions. */
export function useTableModeledIn(fqn: string | null | undefined): Loaded<TableModeledInResponse> {
  return useKeyed(fqn, loadModeledIn);
}

/** One hop of a table's lineage, including the notebooks, jobs and dashboards that read it. */
export function useTableLineage(fqn: string | null | undefined): Loaded<TableLineageResponse> {
  return useKeyed(fqn, loadLineage);
}

/** `2048` → `2 KB`; null when unknown. */
export function formatBytes(bytes: number | null | undefined): string | null {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return null;
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let n = bytes;
  let i = 0;
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024;
    i += 1;
  }
  return `${new Intl.NumberFormat(undefined, { maximumFractionDigits: n < 10 && i > 0 ? 1 : 0 }).format(n)} ${units[i]}`;
}

/** The labels a table's Columns tab can show next to one column: PK / FK and its tags. */
export function columnBadges(summary: TableSummaryResponse | null, column: string): {
  primaryKey: boolean;
  foreignKey: { references: string | null } | null;
  tags: Array<{ key: string; value: string | null }>;
} {
  const pk = !!summary?.primary_key?.columns.includes(column);
  const fk = summary?.foreign_keys.find((f) => f.columns.includes(column)) ?? null;
  const tags = Object.entries(summary?.column_tags?.[column] ?? {}).map(([key, value]) => ({ key, value }));
  return { primaryKey: pk, foreignKey: fk ? { references: fk.references } : null, tags };
}

/** One entry in a "Used by" list: a dashboard, app, notebook, job, query or pipeline. */
export interface UsedByItem {
  id: string;
  name: string;
  /** `dashboard`, `app`, `notebook`, `job`, `query`, `pipeline`, `legacy_dashboard`... */
  type: string;
  description?: string | null;
  owner?: string | null;
  views?: number | null;
  updated_at?: string | null;
  url?: string | null;
  workspace_name?: string | null;
}

/** A table's lineage consumers as "Used by" entries, dashboards first. */
export function usedByFromConsumers(consumers: LineageConsumer[] | null | undefined): UsedByItem[] {
  const order = ['dashboard', 'legacy_dashboard', 'query', 'notebook', 'job', 'pipeline'];
  const rank = (t: string) => {
    const i = order.indexOf(t);
    return i === -1 ? order.length : i;
  };
  return [...(consumers ?? [])]
    .sort((a, b) => rank(a.type) - rank(b.type))
    .map((c) => ({
      id: `${c.type}:${c.id}`,
      name: c.name,
      type: c.type,
      updated_at: c.last_seen ?? null,
      url: c.url,
      workspace_name: c.workspace_name ?? null,
    }));
}

import { useEffect, useMemo, useState } from 'react';
import { formatDistanceToNow } from 'date-fns';
import { Info, Loader2, Plus, Search } from 'lucide-react';
import { Button } from '../ui/button';
import { getAssignableWorkspaces } from '../../services/api';
import type { AccountWorkspace, AssignableWorkspaces, CollectionRow, SettingField } from '../../services/api';
import { errorMessage } from '../../lib/errors';

// Select values that aren't a service principal's name.
const NOT_USED = '__not_used__';
const APP_SP = '';
// Rendering every workspace of a large account would make the page unusable; search narrows it.
const MAX_SHOWN = 200;

const inputCls =
  'w-full px-2 py-1.5 border rounded-md text-sm bg-white focus:outline-none focus:ring-2 focus:ring-primary/20 border-gray-200';

/** Comparable form of a workspace address, as the backend's workspace_cache.normalize_host. */
const normalizeHost = (url: unknown) =>
  String(url ?? '')
    .trim()
    .toLowerCase()
    .replace(/^https?:\/\//, '')
    .replace(/\/+$/, '');

const text = (v: unknown) => (v === null || v === undefined ? '' : String(v));

/** Running, or of unknown status (the list didn't say), so it's worth offering. */
const isRunning = (w?: AccountWorkspace) => !w?.status || w.status.toUpperCase() === 'RUNNING';

interface Entry {
  key: string;
  cached?: AccountWorkspace;
  /** Index into the saved rows, or null when the workspace isn't used yet. */
  rowIndex: number | null;
}

/**
 * Admin → Settings → Service Principals → Workspaces: the account's workspaces (from the cached workspace
 * list, the same one the data catalog sync keeps) with the service principal the app uses in each. Choosing
 * a service principal adds the workspace; "Not used" removes it. Workspaces outside the list (another
 * account, or before the list is synced) are added by address. Only names are stored; no secret is shown.
 */
export function WorkspaceAssignments({
  field,
  value,
  onChange,
  servicePrincipals,
}: {
  field: SettingField;
  value: CollectionRow[];
  onChange: (rows: CollectionRow[]) => void;
  /** Names on the service principal list, including unsaved edits on this page. */
  servicePrincipals: string[];
}) {
  const rows = useMemo(() => value || [], [value]);
  const [list, setList] = useState<AssignableWorkspaces | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [usedOnly, setUsedOnly] = useState(false);
  const [adding, setAdding] = useState(false);
  const [newName, setNewName] = useState('');
  const [newHost, setNewHost] = useState('');
  const [addError, setAddError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getAssignableWorkspaces()
      .then((l) => !cancelled && setList(l))
      .catch((e) => !cancelled && setLoadError(errorMessage(e, 'Failed to load the workspace list')));
    return () => {
      cancelled = true;
    };
  }, []);

  const typeOptions = field.columns?.find((c) => c.key === 'type')?.options || ['', 'enterprise', 'domain'];

  // Every workspace to show: the cached ones (matched to a saved row by address or ID), then saved rows
  // that aren't in the cached list. Used ones first.
  const entries = useMemo<Entry[]>(() => {
    const byHost = new Map<string, number>();
    const byId = new Map<string, number>();
    rows.forEach((r, i) => {
      byHost.set(normalizeHost(r.host), i);
      if (r.workspace_id) byId.set(text(r.workspace_id), i);
    });
    const matched = new Set<number>();
    const seenHosts = new Set<string>();
    const fromCache: Entry[] = [];
    // The backend sends one workspace per address; skipping repeats here too means a saved
    // row can't fill several lines.
    for (const w of list?.workspaces || []) {
      const host = normalizeHost(w.workspace_url);
      if (seenHosts.has(host)) continue;
      seenHosts.add(host);
      const idx = byHost.get(host) ?? (w.workspace_id ? byId.get(w.workspace_id) : undefined);
      if (idx !== undefined && matched.has(idx)) continue;
      if (idx !== undefined) matched.add(idx);
      fromCache.push({ key: `c-${w.workspace_id || w.workspace_url}`, cached: w, rowIndex: idx ?? null });
    }
    const extra: Entry[] = rows
      .map((_, i) => i)
      .filter((i) => !matched.has(i))
      .map((i) => ({ key: `r-${i}`, rowIndex: i }));
    const used = [...fromCache.filter((e) => e.rowIndex !== null), ...extra].sort(
      (a, b) => (a.rowIndex ?? 0) - (b.rowIndex ?? 0),
    );
    // Workspaces that aren't running (cancelled, failed, still being set up) can't be signed in to,
    // so they're only listed while a saved row still points at one.
    return [...used, ...fromCache.filter((e) => e.rowIndex === null && isRunning(e.cached))];
  }, [rows, list]);
  const runningCount = (list?.workspaces || []).filter(isRunning).length;

  const q = query.trim().toLowerCase();
  const visible = entries.filter((e) => {
    if (usedOnly && e.rowIndex === null) return false;
    if (!q) return true;
    const row = e.rowIndex !== null ? rows[e.rowIndex] : undefined;
    return [e.cached?.workspace_name, e.cached?.workspace_url, row?.name, row?.host, row?.environment]
      .some((s) => text(s).toLowerCase().includes(q));
  });
  const shown = visible.slice(0, MAX_SHOWN);
  const usedCount = rows.length;

  const updateRow = (idx: number, patch: CollectionRow) =>
    onChange(rows.map((r, i) => (i === idx ? { ...r, ...patch } : r)));

  const pickServicePrincipal = (entry: Entry, sp: string) => {
    if (sp === NOT_USED) {
      if (entry.rowIndex !== null) onChange(rows.filter((_, i) => i !== entry.rowIndex));
      return;
    }
    if (entry.rowIndex !== null) {
      updateRow(entry.rowIndex, { service_principal: sp });
      return;
    }
    const w = entry.cached;
    if (!w) return;
    onChange([
      ...rows,
      {
        name: w.workspace_name || normalizeHost(w.workspace_url),
        host: w.workspace_url,
        environment: '',
        type: '',
        service_principal: sp,
        workspace_id: w.workspace_id || '',
      },
    ]);
  };

  const addManual = () => {
    const name = newName.trim();
    const host = newHost.trim();
    if (!name || !host) {
      setAddError('Give the workspace a name and its address.');
      return;
    }
    if (rows.some((r) => text(r.name) === name)) {
      setAddError(`A workspace named ${name} is already listed.`);
      return;
    }
    if (entries.some((e) => normalizeHost(e.cached?.workspace_url) === normalizeHost(host))) {
      setAddError('That workspace is already in the list above; pick its service principal there.');
      return;
    }
    if (rows.some((r) => normalizeHost(r.host) === normalizeHost(host))) {
      setAddError('A workspace with that address is already listed.');
      return;
    }
    onChange([...rows, { name, host, environment: '', type: '', service_principal: APP_SP }]);
    setNewName('');
    setNewHost('');
    setAddError(null);
    setAdding(false);
  };

  return (
    <div className="space-y-3 pb-4 border-b border-gray-100 last:border-0">
      <div className="space-y-1">
        <label className="text-sm font-medium text-gray-800">{field.label}</label>
        {field.help && <p className="text-xs text-gray-500 max-w-3xl leading-relaxed">{field.help}</p>}
      </div>

      <CacheNote list={list} error={loadError} runningCount={runningCount} />

      <div className="flex flex-wrap items-center gap-3">
        <div className="relative w-72">
          <Search className="w-4 h-4 text-gray-400 absolute left-2 top-2" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search workspaces"
            className={`${inputCls} pl-8`}
          />
        </div>
        <label className="flex items-center gap-2 text-sm text-gray-700">
          <input type="checkbox" className="h-4 w-4" checked={usedOnly} onChange={(e) => setUsedOnly(e.target.checked)} />
          Only workspaces in use ({usedCount})
        </label>
      </div>

      {shown.length === 0 ? (
        <p className="text-sm text-gray-400 italic">
          {entries.length === 0 ? 'No workspaces yet.' : 'No workspace matches.'}
        </p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-gray-200">
          <table className="min-w-full text-sm">
            <thead className="bg-gray-50 text-left text-xs font-semibold uppercase tracking-wide text-gray-500">
              <tr>
                <th className="px-3 py-2">Workspace</th>
                <th className="px-3 py-2">Service principal</th>
                <th className="px-3 py-2">
                  Environment<span className="text-red-500 ml-0.5">*</span>
                </th>
                <th className="px-3 py-2">Workspace type</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {shown.map((entry) => {
                const row = entry.rowIndex !== null ? rows[entry.rowIndex] : undefined;
                const sp = row ? text(row.service_principal) : NOT_USED;
                const staleSp = row && sp && !servicePrincipals.includes(sp);
                const name = row ? text(row.name) : text(entry.cached?.workspace_name);
                const host = row ? text(row.host) : text(entry.cached?.workspace_url);
                return (
                  <tr key={entry.key} className={row ? 'align-top' : 'align-top text-gray-500'}>
                    <td className="px-3 py-2">
                      <p className={row ? 'font-medium text-gray-900' : 'text-gray-700'}>{name || host}</p>
                      <p className="text-xs text-gray-500 break-all">{host}</p>
                      {row && entry.cached?.workspace_name && entry.cached.workspace_name !== name && (
                        <p className="text-xs text-gray-500">Named {entry.cached.workspace_name} in the account</p>
                      )}
                      {row && !entry.cached && list && (
                        <p className="text-xs text-amber-700">Not in the account's workspace list</p>
                      )}
                      {entry.cached?.status && entry.cached.status !== 'RUNNING' && (
                        <p className="text-xs text-amber-700">Status: {entry.cached.status}</p>
                      )}
                    </td>
                    <td className="px-3 py-2 min-w-[13rem]">
                      <select
                        value={sp}
                        onChange={(e) => pickServicePrincipal(entry, e.target.value)}
                        className={inputCls}
                        aria-label={`Service principal for ${name || host}`}
                      >
                        <option value={NOT_USED}>Not used</option>
                        <option value={APP_SP}>The app's own</option>
                        {servicePrincipals.map((n) => (
                          <option key={n} value={n}>{n}</option>
                        ))}
                        {staleSp && <option value={sp}>{sp} (not in the list)</option>}
                      </select>
                      {staleSp && (
                        <p className="mt-1 text-xs text-red-700">Not on the service principal list; pick another.</p>
                      )}
                    </td>
                    <td className="px-3 py-2 min-w-[8rem]">
                      {row && (
                        <input
                          value={text(row.environment)}
                          placeholder="prod"
                          onChange={(e) => updateRow(entry.rowIndex as number, { environment: e.target.value })}
                          className={inputCls}
                          aria-label={`Environment for ${name || host}`}
                        />
                      )}
                    </td>
                    <td className="px-3 py-2 min-w-[9rem]">
                      {row && (
                        <select
                          value={text(row.type)}
                          onChange={(e) => updateRow(entry.rowIndex as number, { type: e.target.value })}
                          className={inputCls}
                          aria-label={`Workspace type for ${name || host}`}
                        >
                          {typeOptions.map((opt) => (
                            <option key={opt} value={opt} className="capitalize">
                              {opt === '' ? 'Auto (from name)' : opt}
                            </option>
                          ))}
                        </select>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {visible.length > shown.length && (
        <p className="text-xs text-gray-500">
          Showing {shown.length} of {visible.length}. Search to find the others.
        </p>
      )}

      {adding ? (
        <div className="flex flex-wrap items-end gap-2 rounded-lg border border-gray-200 p-3 max-w-3xl">
          <label className="flex flex-col gap-1 w-48">
            <span className="text-xs font-medium text-gray-500">Name</span>
            <input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="prod-domain-a" className={inputCls} />
          </label>
          <label className="flex flex-col gap-1 flex-1 min-w-[16rem]">
            <span className="text-xs font-medium text-gray-500">Host URL</span>
            <input
              value={newHost}
              onChange={(e) => setNewHost(e.target.value)}
              placeholder="https://adb-123....azuredatabricks.net"
              className={inputCls}
            />
          </label>
          <Button size="sm" onClick={addManual}>Add</Button>
          <Button size="sm" variant="outline" onClick={() => { setAdding(false); setAddError(null); }}>Cancel</Button>
          {addError && <p className="w-full text-xs text-red-600">{addError}</p>}
        </div>
      ) : (
        <Button variant="outline" size="sm" onClick={() => setAdding(true)}>
          <Plus className="w-4 h-4 mr-1" /> {field.add_label || 'Add a workspace'}
        </Button>
      )}
    </div>
  );
}

function CacheNote({
  list,
  error,
  runningCount,
}: {
  list: AssignableWorkspaces | null;
  error: string | null;
  runningCount: number;
}) {
  let message: string;
  if (error) {
    message = `${error} Workspaces already in use are still listed, and others can be added by address.`;
  } else if (!list) {
    return (
      <p className="flex items-center gap-2 text-sm text-gray-500">
        <Loader2 className="w-4 h-4 animate-spin" /> Loading the account's workspaces…
      </p>
    );
  } else if (!list.cache_enabled) {
    message =
      "The account's workspace list isn't cached (Cache the account's workspace list is off in the data catalog " +
      'settings), so only workspaces already in use are listed. Add others by address.';
  } else if (list.error) {
    message = `${list.error} Workspaces already in use are still listed, and others can be added by address.`;
  } else if (!list.synced_at) {
    message =
      "The account's workspace list hasn't been saved yet. The data catalog sync saves it; until then, add " +
      'workspaces by address.';
  } else {
    const hidden = list.workspaces.length - runningCount;
    message =
      `${runningCount} running workspaces from the account's workspace list, saved ${formatDistanceToNow(
        new Date(list.synced_at),
        { addSuffix: true },
      )} by the data catalog sync.` +
      (hidden > 0 ? ` ${hidden} that aren't running are hidden unless one is already in use.` : '');
  }
  return (
    <p className="flex items-start gap-1.5 text-xs text-gray-500 max-w-3xl">
      <Info className="w-3.5 h-3.5 mt-px shrink-0" />
      {message}
    </p>
  );
}

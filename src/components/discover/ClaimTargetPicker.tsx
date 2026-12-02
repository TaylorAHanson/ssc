import { useMemo, useState } from 'react';
import { ChevronLeft, ChevronRight, Search, Star, UserPlus } from 'lucide-react';
import type { ClaimTarget } from '../../services/api';

/** How many rows a list shows before asking the user to search instead. */
const MAX_ROWS = 50;

interface DomainGroup {
  domain: string;
  label: string;
  targets: ClaimTarget[];
  yours: number;
  claimable: number;
}

/** Yours first, then unowned, then other claimable ones, then those that can't be chosen. */
function rank(t: ClaimTarget): number {
  if (!t.claimable) return 3;
  if (t.yours) return 0;
  if (t.unowned) return 1;
  return 2;
}

function byRankThenName(a: ClaimTarget, b: ClaimTarget): number {
  return rank(a) - rank(b) || a.name.localeCompare(b.name);
}

function groupByDomain(targets: ClaimTarget[]): DomainGroup[] {
  const groups = new Map<string, DomainGroup>();
  for (const t of targets) {
    const g = groups.get(t.domain) ?? { domain: t.domain, label: t.domain_label || t.domain, targets: [], yours: 0, claimable: 0 };
    g.targets.push(t);
    if (t.claimable) g.claimable += 1;
    if (t.claimable && t.yours) g.yours += 1;
    groups.set(t.domain, g);
  }
  return [...groups.values()]
    .map((g) => ({ ...g, targets: [...g.targets].sort(byRankThenName) }))
    .sort((a, b) => b.yours - a.yours || Number(b.claimable > 0) - Number(a.claimable > 0) || a.label.localeCompare(b.label));
}

/** The full explanation, shown once under the selected subdomain. */
function note(t: ClaimTarget): string | null {
  if (t.yours) return 'You own this subdomain.';
  if (t.unowned) return 'Nobody owns this subdomain yet. If approved, you become its business owner.';
  return t.why_not;
}

/** A short line per row; the long explanations would repeat on every row. */
function rowHint(t: ClaimTarget): string | null {
  if (!t.claimable) return t.why_not;
  if (t.yours || t.unowned) return null;
  return t.owners.length ? `Owned by ${t.owners.join(', ')}` : null;
}

interface ClaimTargetPickerProps {
  targets: ClaimTarget[];
  value: string;
  onChange: (tagKey: string) => void;
}

/**
 * Pick the subdomain to claim data into. A flat list of every subdomain doesn't
 * scale: data in Other can go into any subdomain of any domain. So the user
 * either searches "Domain / Subdomain" across everything, or picks a domain and
 * then one of its subdomains. Subdomains they own are offered up front. When
 * every choice is in one domain (the data is already in it), the domain step is
 * skipped.
 */
export function ClaimTargetPicker({ targets, value, onChange }: ClaimTargetPickerProps) {
  const groups = useMemo(() => groupByDomain(targets), [targets]);
  const single = groups.length === 1 ? groups[0].domain : null;
  const [domain, setDomain] = useState<string | null>(single);
  const [query, setQuery] = useState('');

  const mine = useMemo(() => targets.filter((t) => t.yours && t.claimable).sort(byRankThenName), [targets]);
  const selected = targets.find((t) => t.tag_key === value) ?? null;
  const q = query.trim().toLowerCase();
  const group = groups.find((g) => g.domain === domain) ?? null;

  // What the list shows: search hits (within the open domain, or everywhere),
  // a domain's subdomains, or the domains themselves.
  const hits = useMemo(() => {
    if (!q) return null;
    const pool = group ? group.targets : targets;
    return pool
      .filter((t) => `${t.domain_label} / ${t.name} ${t.tag_key}`.toLowerCase().includes(q))
      .sort(byRankThenName);
  }, [q, group, targets]);

  const row = (t: ClaimTarget, showDomain: boolean) => {
    const isSelected = t.tag_key === value;
    const hint = rowHint(t);
    return (
      <li key={t.tag_key}>
        <button
          type="button"
          role="option"
          aria-selected={isSelected}
          disabled={!t.claimable}
          onClick={() => onChange(t.tag_key)}
          className={`w-full text-left flex items-start gap-2 rounded-md border px-3 py-1.5 text-sm transition-colors ${
            !t.claimable ? 'opacity-60 cursor-not-allowed border-gray-200'
              : isSelected ? 'border-primary bg-primary/5 cursor-pointer'
              : 'border-gray-200 hover:bg-gray-50 cursor-pointer'
          }`}
        >
          {t.yours ? <Star className="w-3.5 h-3.5 mt-0.5 text-amber-500 shrink-0" />
            : t.unowned ? <UserPlus className="w-3.5 h-3.5 mt-0.5 text-slate-400 shrink-0" />
            : <span className="w-3.5 shrink-0" />}
          <span className="min-w-0">
            <span className="text-gray-900 break-words">
              {showDomain && <span className="text-gray-500">{t.domain_label} / </span>}
              <span className="font-medium">{t.name}</span>
              {t.claimable && t.yours && (
                <span className="ml-2 align-middle whitespace-nowrap text-[10px] font-semibold uppercase tracking-wide px-1.5 py-0.5 rounded bg-amber-50 text-amber-700">Yours</span>
              )}
              {t.claimable && !t.yours && t.unowned && (
                <span className="ml-2 align-middle whitespace-nowrap text-[10px] font-semibold uppercase tracking-wide px-1.5 py-0.5 rounded bg-slate-100 text-slate-600">No owner</span>
              )}
            </span>
            {hint && <span className="block text-xs text-gray-500">{hint}</span>}
          </span>
        </button>
      </li>
    );
  };

  const capped = <T,>(items: T[]) => items.slice(0, MAX_ROWS);
  const more = (n: number) =>
    n > MAX_ROWS ? (
      <p className="text-xs text-gray-500 px-1 pt-1">{n - MAX_ROWS} more. Type to narrow the list.</p>
    ) : null;

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2 text-sm">
        {group && !single ? (
          <button
            type="button"
            onClick={() => { setDomain(null); setQuery(''); }}
            className="inline-flex items-center gap-0.5 text-primary hover:underline cursor-pointer"
          >
            <ChevronLeft className="w-4 h-4" /> All domains
          </button>
        ) : null}
        <span className="font-medium text-gray-900">
          {group ? `Subdomains of ${group.label}` : 'Choose a domain, then a subdomain'}
        </span>
      </div>

      <label className="relative block">
        <span className="sr-only">Search subdomains</span>
        <Search className="w-4 h-4 text-gray-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={group ? `Search ${group.label}'s subdomains` : 'Search all subdomains, e.g. Supply Chain / Procurement'}
          className="w-full rounded-md border border-gray-200 pl-8 pr-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-primary/30"
        />
      </label>

      <div className="max-h-72 overflow-y-auto pr-1">
        {hits ? (
          hits.length ? (
            <ul role="listbox" aria-label="Matching subdomains" className="space-y-1.5">
              {capped(hits).map((t) => row(t, !group))}
              {more(hits.length)}
            </ul>
          ) : (
            <p className="text-sm text-gray-500 px-1 py-2">No subdomain matches “{query.trim()}”.</p>
          )
        ) : group ? (
          <ul role="listbox" aria-label={`Subdomains of ${group.label}`} className="space-y-1.5">
            {capped(group.targets).map((t) => row(t, false))}
            {more(group.targets.length)}
          </ul>
        ) : (
          <div className="space-y-3">
            {mine.length > 0 && (
              <div className="space-y-1.5">
                <p className="text-xs font-semibold uppercase tracking-wide text-gray-500 px-1">Your subdomains</p>
                <ul role="listbox" aria-label="Your subdomains" className="space-y-1.5">
                  {capped(mine).map((t) => row(t, true))}
                </ul>
              </div>
            )}
            <div className="space-y-1.5">
              <p className="text-xs font-semibold uppercase tracking-wide text-gray-500 px-1">Domains</p>
              <ul className="space-y-1">
                {capped(groups).map((g) => (
                  <li key={g.domain}>
                    <button
                      type="button"
                      onClick={() => { setDomain(g.domain); setQuery(''); }}
                      className="w-full flex items-center justify-between gap-2 rounded-md border border-gray-200 px-3 py-2 text-sm text-left hover:bg-gray-50 cursor-pointer"
                    >
                      <span className="min-w-0">
                        <span className="font-medium text-gray-900 break-words">{g.label}</span>
                        <span className="block text-xs text-gray-500">
                          {g.targets.length} subdomain{g.targets.length === 1 ? '' : 's'}
                          {g.yours ? ` · ${g.yours} yours` : g.claimable === 0 ? ' · none you can choose' : ''}
                        </span>
                      </span>
                      <ChevronRight className="w-4 h-4 text-gray-400 shrink-0" />
                    </button>
                  </li>
                ))}
                {more(groups.length)}
              </ul>
            </div>
          </div>
        )}
      </div>

      <p className="text-xs text-gray-600 px-1 min-h-4" aria-live="polite">
        {selected ? (
          <>
            Selected: <span className="font-medium text-gray-900">{selected.domain_label} / {selected.name}</span>
            {note(selected) && <span className="text-gray-500">. {note(selected)}</span>}
          </>
        ) : 'No subdomain selected yet.'}
      </p>
    </div>
  );
}

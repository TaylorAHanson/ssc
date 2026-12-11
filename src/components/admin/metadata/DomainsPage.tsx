import { Fragment, useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, ChevronRight, Network, Search, X } from 'lucide-react';
import { listDomainSummaries } from '../../../services/metadataApi';
import type { DomainSummary } from '../../../types/metadata';
import { Input } from '../../ui/input';
import { EmptyState, ErrorBanner, Skeleton } from '../../rbac/ui';
import { cn } from '../../../lib/utils';
import { errorMessage } from '../../../lib/errors';
import { DriftBadge } from './badges';
import { BrowseSwitch } from './BrowseSwitch';
import { useMetadata } from './context';
import { plural } from './format';
import { datasetPath, objectPath } from './paths';
import { useAsync } from './useAsync';

const SHOWN = 3;

/** Domains in key order, each followed by its subdomains. */
function ordered(items: DomainSummary[]): DomainSummary[] {
  const keys = new Set(items.map((d) => d.key));
  const top = items.filter((d) => d.kind === 'domain' || !d.parent_key || !keys.has(d.parent_key));
  return top.flatMap((d) => [d, ...items.filter((s) => s.kind === 'subdomain' && s.parent_key === d.key)]);
}

function Shortlist({ names, link }: { names: string[]; link?: (name: string) => string }) {
  if (!names.length) return <span className="text-gray-400">—</span>;
  return (
    <span title={names.join(', ')}>
      {names.slice(0, SHOWN).map((n, i) => (
        <Fragment key={n}>
          {i > 0 && ', '}
          {link ? (
            <Link to={link(n)} className="hover:text-primary hover:underline">
              {n}
            </Link>
          ) : (
            n
          )}
        </Fragment>
      ))}
      {names.length > SHOWN && <span className="font-sans text-gray-500"> +{names.length - SHOWN} more</span>}
    </span>
  );
}

/** Every Discover domain and subdomain, with the tables and views in it and the datasets they belong to. */
export function DomainsPage() {
  const { refreshToken } = useMetadata();
  const { data, error, loading, reload } = useAsync(listDomainSummaries, { keepPrevious: true, token: refreshToken });
  const [text, setText] = useState('');
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [showEmpty, setShowEmpty] = useState(false);
  const needle = text.trim().toLowerCase();
  // Discover often lists many domains nothing here is in yet; they're hidden unless asked for.
  const empty = (data ?? []).filter((d) => !d.table_count).length;
  const all = ordered((data ?? []).filter((d) => showEmpty || d.table_count > 0));
  // A match on a subdomain keeps its domain in view, and a match on a domain keeps its subdomains.
  const hit = (d: DomainSummary) => d.key.toLowerCase().includes(needle) || d.name.toLowerCase().includes(needle);
  const shown = needle
    ? all.filter((d) => hit(d) || all.some((o) => hit(o) && (o.parent_key === d.key || d.parent_key === o.key)))
    : all;
  const toggle = (key: string) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  return (
    <div className="space-y-4">
      <BrowseSwitch />
      <div className="relative">
        <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-gray-400" aria-hidden="true" />
        <Input value={text} onChange={(e) => setText(e.target.value)} placeholder="Find a domain" aria-label="Find a domain" className="pl-9 pr-8" />
        {text && (
          <button type="button" onClick={() => setText('')} className="absolute right-2 top-1/2 -translate-y-1/2 text-gray-400 hover:text-gray-700" aria-label="Clear the search">
            <X className="h-4 w-4" />
          </button>
        )}
      </div>

      {empty > 0 && (
        <label className="flex items-center gap-2 text-sm text-gray-600">
          <input type="checkbox" checked={showEmpty} onChange={(e) => setShowEmpty(e.target.checked)} className="h-4 w-4 rounded border-gray-300" />
          Also show {plural(empty, 'domain')} with no tables here
        </label>
      )}
      {error ? <ErrorBanner message={errorMessage(error, 'Couldn’t load the domains')} onRetry={reload} /> : null}
      {!data && loading ? (
        <Skeleton rows={6} />
      ) : data && shown.length === 0 ? (
        <EmptyState title={needle ? 'No domain matches' : 'No domains yet'}>
          {needle
            ? 'Try fewer letters.'
            : empty
              ? 'No table here is in a Discover domain yet. Tag a table, its schema or its catalog with a domain to see it here.'
              : 'Domains come from Databricks Discover. Once the data sync has read them, each domain and subdomain shows up here with the tables in it.'}
        </EmptyState>
      ) : data ? (
        <div className={cn('overflow-x-auto rounded-lg border border-gray-200 bg-white', loading && 'opacity-60')}>
          <table className="w-full text-left text-sm">
            <thead className="bg-gray-50 text-xs text-gray-600">
              <tr>
                <th scope="col" className="px-3 py-2 font-medium">Domain</th>
                <th scope="col" className="px-3 py-2 font-medium">Catalogs</th>
                <th scope="col" className="px-3 py-2 font-medium">Datasets</th>
                <th scope="col" className="px-3 py-2 text-right font-medium">Tables and views</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((d) => {
                const expanded = open.has(d.key);
                const sub = d.kind === 'subdomain';
                return (
                  <Fragment key={d.key}>
                    <tr className="border-t border-gray-100 align-top hover:bg-gray-50">
                      <td className={cn('px-3 py-2.5', sub && 'pl-9')}>
                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            onClick={() => toggle(d.key)}
                            disabled={!d.table_count}
                            aria-expanded={expanded}
                            aria-label={`${expanded ? 'Hide' : 'Show'} the tables in ${d.name}`}
                            className="inline-flex items-center gap-1 text-left font-medium text-gray-900 hover:text-primary disabled:cursor-default disabled:hover:text-gray-900"
                          >
                            {d.table_count ? (
                              expanded ? <ChevronDown className="h-4 w-4 shrink-0" aria-hidden="true" /> : <ChevronRight className="h-4 w-4 shrink-0" aria-hidden="true" />
                            ) : (
                              <span className="inline-block w-4" aria-hidden="true" />
                            )}
                            <Network className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
                            {d.name}
                          </button>
                          {sub && <span className="text-xs text-gray-500">Subdomain</span>}
                          {d.out_of_sync_count > 0 && <DriftBadge title={`${plural(d.out_of_sync_count, 'table')} in this domain differ from Unity Catalog.`} />}
                        </div>
                      </td>
                      <td className="px-3 py-2.5 font-mono text-xs text-gray-600">
                        <Shortlist names={d.catalogs} />
                      </td>
                      <td className="px-3 py-2.5 font-mono text-xs text-gray-600">
                        <Shortlist names={d.datasets} link={datasetPath} />
                      </td>
                      <td className="px-3 py-2.5 text-right text-xs tabular-nums text-gray-500">{d.table_count.toLocaleString()}</td>
                    </tr>
                    {expanded && (
                      <tr className="bg-gray-50/60">
                        <td colSpan={4} className={cn('px-3 pb-3 pt-1', sub ? 'pl-16' : 'pl-10')}>
                          <ul className="list-plain columns-1 gap-6 text-xs sm:columns-2 lg:columns-3">
                            {d.tables.map((t) => (
                              <li key={t} className="break-all py-0.5">
                                <Link to={objectPath(t)} className="font-mono text-gray-700 hover:text-primary hover:underline">
                                  {t}
                                </Link>
                              </li>
                            ))}
                          </ul>
                          {d.table_count > d.tables.length && (
                            <p className="mt-1 text-xs text-gray-500">
                              Showing the first {d.tables.length.toLocaleString()} of {d.table_count.toLocaleString()}. Search for the tag{' '}
                              <code>{d.key}</code> on the Catalogs tab to find tables tagged directly.
                            </p>
                          )}
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}

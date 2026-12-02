import { ExternalLink } from 'lucide-react';
import type { UsedByItem } from './useTableInsights';

const TYPE_LABELS: Record<string, string> = {
  dashboard: 'Dashboard',
  legacy_dashboard: 'Legacy dashboard',
  app: 'App',
  notebook: 'Notebook',
  job: 'Job',
  query: 'Query',
  pipeline: 'Pipeline',
};

const TYPE_STYLES: Record<string, string> = {
  dashboard: 'bg-amber-50 text-amber-800 border-amber-200',
  legacy_dashboard: 'bg-amber-50 text-amber-800 border-amber-200',
  app: 'bg-sky-50 text-sky-800 border-sky-200',
  notebook: 'bg-violet-50 text-violet-800 border-violet-200',
  job: 'bg-slate-100 text-slate-700 border-slate-200',
  query: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  pipeline: 'bg-indigo-50 text-indigo-800 border-indigo-200',
};

function lastSeen(value: string | null | undefined): string | null {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d.toLocaleDateString();
}

interface UsedByListProps {
  items: UsedByItem[];
  emptyText: string;
}

/**
 * Cards for what reads an asset: dashboards and apps for a metric view, and for a
 * table also the notebooks, jobs and queries its lineage records. Same card as the
 * metric view's Dashboards tab, so both panels read alike.
 */
export function UsedByList({ items, emptyText }: UsedByListProps) {
  if (items.length === 0) {
    return <p className="text-xs text-slate-400 italic">{emptyText}</p>;
  }
  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
      {items.map((item) => {
        const seen = lastSeen(item.updated_at);
        const footer = item.owner
          ? `Owner: ${item.owner}`
          : item.workspace_name
            ? `In ${item.workspace_name}`
            : seen
              ? `Last read ${seen}`
              : '';
        return (
          <div
            key={item.id}
            className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs hover:border-slate-300 transition-all flex flex-col justify-between"
          >
            <div>
              <div className="flex items-center justify-between mb-2">
                <span
                  className={`text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded border ${
                    TYPE_STYLES[item.type] ?? TYPE_STYLES.job
                  }`}
                >
                  {TYPE_LABELS[item.type] ?? item.type}
                </span>
                {item.views != null && <span className="text-[11px] text-slate-400">{item.views} views</span>}
              </div>
              <h4 className="text-sm font-bold text-slate-900 mb-1 break-words">{item.name}</h4>
              {item.description && (
                <p className="text-xs text-slate-500 leading-relaxed mb-3">{item.description}</p>
              )}
            </div>
            <div className="pt-2 border-t border-slate-100 flex items-center justify-between text-xs text-slate-500">
              <span className="truncate">{footer}</span>
              {item.url ? (
                <a
                  href={item.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-primary font-semibold inline-flex items-center gap-1 shrink-0"
                >
                  Open <ExternalLink className="w-3 h-3" />
                </a>
              ) : (
                <span className="text-[11px] text-slate-400 shrink-0">No link available</span>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

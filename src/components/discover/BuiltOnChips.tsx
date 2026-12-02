import { Database, TrendingUp } from 'lucide-react';
import type { DashboardSourceRef } from '../../services/api';

interface BuiltOnChipsProps {
  sources: DashboardSourceRef[] | null | undefined;
  /** Open the metric view or table in Discover; chips are plain text without it. */
  onSelect?: (source: DashboardSourceRef) => void;
  /** Most chips before "+N more". */
  max?: number;
}

/** What a dashboard reads, from the catalog's lineage: metric views first, then tables. */
export function BuiltOnChips({ sources, onSelect, max = 3 }: BuiltOnChipsProps) {
  const list = sources ?? [];
  if (list.length === 0) return null;
  const shown = list.slice(0, max);
  const more = list.length - shown.length;
  const chip = 'inline-flex items-center gap-1 px-2 py-0.5 rounded-md border border-slate-200 bg-slate-50 text-[11px] text-slate-700';

  return (
    <div className="flex flex-wrap items-center gap-1">
      <span className="text-[11px] text-slate-400 mr-0.5">Built on</span>
      {shown.map((s) => {
        const Icon = s.type === 'metric_view' ? TrendingUp : Database;
        const label = (
          <>
            <Icon className="w-3 h-3 text-slate-400" />
            <span className="font-medium">{s.name}</span>
          </>
        );
        return onSelect ? (
          <button
            key={s.id}
            type="button"
            onClick={(e) => {
              // Cards open the dashboard on click; a chip opens the source instead.
              e.stopPropagation();
              onSelect(s);
            }}
            title={s.id}
            className={`${chip} hover:border-slate-300 hover:bg-white cursor-pointer`}
          >
            {label}
          </button>
        ) : (
          <span key={s.id} className={chip} title={s.id}>
            {label}
          </span>
        );
      })}
      {more > 0 && <span className="text-[11px] text-slate-400">+{more} more</span>}
    </div>
  );
}

import { Loader2, ShieldCheck, TrendingUp } from 'lucide-react';
import { useTableModeledIn } from './useTableInsights';

const REASONS: Record<string, string> = {
  no_warehouse: 'No SQL warehouse is configured, so metric view definitions can’t be read.',
  no_obo: 'Your sign-in wasn’t forwarded, so metric view definitions can’t be read as you.',
  disabled: 'Looking up metric views for tables is turned off.',
  not_found: 'This table wasn’t found.',
};

interface ModeledInMetricViewsProps {
  /** The table's `catalog.schema.table`. */
  fqn: string;
  /** Open a metric view in Discover; chips are plain text without it. */
  onSelect?: (metricViewId: string) => void;
  /** `compact` is one line of chips for a header; `full` adds the explanation. */
  variant?: 'compact' | 'full';
}

/**
 * The metric views built on a table, read from their definitions as the user.
 * The table-side answer to a metric view's "Source tables" tab.
 */
export function ModeledInMetricViews({ fqn, onSelect, variant = 'full' }: ModeledInMetricViewsProps) {
  const { data, loading, error } = useTableModeledIn(fqn);

  if (loading) {
    return (
      <p className="flex items-center gap-1.5 text-xs text-slate-500">
        <Loader2 className="w-3.5 h-3.5 animate-spin text-primary" /> Looking for metric views built on this table…
      </p>
    );
  }
  if (error) {
    return variant === 'full' ? <p className="text-xs text-rose-600">Couldn’t look up metric views: {error}</p> : null;
  }
  if (!data) return null;
  if (!data.available) {
    return variant === 'full' ? (
      <p className="text-xs text-slate-400 italic">{REASONS[data.reason ?? ''] ?? 'Metric views can’t be looked up.'}</p>
    ) : null;
  }

  const views = data.metric_views;
  if (views.length === 0) {
    if (variant === 'compact') return null;
    return (
      <p className="text-xs text-slate-400 italic">
        {data.complete
          ? 'No metric view you can read is built on this table.'
          : `None of the ${data.checked} nearest metric views is built on this table.`}
      </p>
    );
  }

  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-1.5 text-[11px] font-semibold text-slate-500">
        <TrendingUp className="w-3.5 h-3.5 text-slate-400" />
        {data.complete ? '' : 'At least '}
        {views.length === 1 ? 'Modeled in 1 metric view' : `Modeled in ${views.length} metric views`}
      </div>
      <div className="flex flex-wrap gap-1.5">
        {views.map((mv) => {
          const label = (
            <>
              {mv.certified && <ShieldCheck className="w-3 h-3 text-emerald-600" />}
              <span className="font-semibold text-slate-800">{mv.name}</span>
              <span className="font-mono text-[10px] text-slate-400">{mv.catalog}.{mv.schema}</span>
            </>
          );
          const chip = 'inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-lg border border-slate-200 bg-slate-50 text-xs';
          return onSelect ? (
            <button
              key={mv.id}
              type="button"
              onClick={() => onSelect(mv.id)}
              title={mv.description || 'Open this metric view'}
              className={`${chip} hover:border-slate-300 hover:bg-white transition-colors cursor-pointer`}
            >
              {label}
            </button>
          ) : (
            <span key={mv.id} className={chip} title={mv.description || undefined}>
              {label}
            </span>
          );
        })}
      </div>
      {variant === 'full' && data.unreadable > 0 && (
        <p className="text-[11px] text-slate-400">
          {data.unreadable === 1
            ? '1 metric view couldn’t be checked because you can’t read its definition.'
            : `${data.unreadable} metric views couldn’t be checked because you can’t read their definitions.`}
        </p>
      )}
    </div>
  );
}

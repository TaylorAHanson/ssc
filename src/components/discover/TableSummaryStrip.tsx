import { Clock, Columns3, HardDrive, KeyRound, Loader2 } from 'lucide-react';
import { formatBytes, useTableSummary } from './useTableInsights';

function when(value: string | null | undefined): string | null {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

interface TableSummaryStripProps {
  fqn: string;
}

/**
 * One line of facts about a table, read as the user: when its data last changed
 * (not when the catalog last synced), size and files, column count and primary key.
 * A view has no storage detail, so it shows only what applies.
 */
export function TableSummaryStrip({ fqn }: TableSummaryStripProps) {
  const { data, loading } = useTableSummary(fqn);

  if (loading) {
    return (
      <span className="inline-flex items-center gap-1.5 text-xs text-slate-400">
        <Loader2 className="w-3.5 h-3.5 animate-spin" /> Reading table details…
      </span>
    );
  }
  if (!data || !data.available) return null;

  const changed = when(data.last_modified);
  const size = formatBytes(data.size_bytes);
  const items: Array<{ key: string; icon: typeof Clock; label: string; title?: string }> = [];
  if (changed) {
    items.push({ key: 'changed', icon: Clock, label: `Data last changed ${changed}`,
      title: 'When the table’s data last changed, from Delta. The catalog page’s “Last synced” is when its listing refreshed.' });
  }
  if (size || data.num_files != null) {
    const files = data.num_files != null ? `${data.num_files.toLocaleString()} ${data.num_files === 1 ? 'file' : 'files'}` : null;
    items.push({ key: 'size', icon: HardDrive, label: [size, files].filter(Boolean).join(' · ') });
  }
  if (data.column_count != null) {
    items.push({ key: 'cols', icon: Columns3, label: `${data.column_count} ${data.column_count === 1 ? 'column' : 'columns'}` });
  }
  if (data.primary_key) {
    items.push({ key: 'pk', icon: KeyRound, label: `Key: ${data.primary_key.columns.join(', ')}` });
  }
  if (items.length === 0) return null;

  return (
    <>
      {items.map(({ key, icon: Icon, label, title }) => (
        <div key={key} className="flex items-center gap-1.5" title={title}>
          <Icon className="w-3.5 h-3.5 text-slate-400" />
          <span>{label}</span>
        </div>
      ))}
    </>
  );
}

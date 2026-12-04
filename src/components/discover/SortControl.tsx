import { ArrowDownUp } from 'lucide-react';
import { SORT_LABELS, type DiscoverSort } from './useDiscoverSort';

/** The Discover "Sort" dropdown; state lives in the URL via useDiscoverSort. */
export function SortControl({ sort, options, onChange }: {
  sort: DiscoverSort;
  options: DiscoverSort[];
  onChange: (next: DiscoverSort) => void;
}) {
  return (
    <label className="inline-flex items-center gap-1.5 text-xs text-slate-600">
      <ArrowDownUp className="w-3.5 h-3.5 text-slate-400" />
      <span className="font-semibold">Sort</span>
      <select
        value={sort}
        onChange={(e) => onChange(e.target.value as DiscoverSort)}
        className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs font-medium text-slate-700 hover:border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-200 cursor-pointer"
      >
        {options.map((o) => (
          <option key={o} value={o}>
            {SORT_LABELS[o]}
          </option>
        ))}
      </select>
    </label>
  );
}

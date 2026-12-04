/**
 * Discover card ordering, kept in the URL (`?sort=`) like the rest of the view
 * so it survives leaving and coming back, and travels with shared links.
 *
 * Browsing defaults to the star rating; a search defaults to relevance (the
 * order the search returned), which is only offered while searching.
 */
import { useSearchParams } from 'react-router-dom';
import type { DataAsset } from '../../services/api';
import { parseWhen } from '../../lib/assetRating';

export type DiscoverSort = 'relevance' | 'rating' | 'name' | 'updated';

export const SORT_LABELS: Record<DiscoverSort, string> = {
  relevance: 'Relevance',
  rating: 'Rating',
  name: 'Name',
  updated: 'Recently updated',
};

export function useDiscoverSort(searching: boolean): [DiscoverSort, (next: DiscoverSort) => void, DiscoverSort[]] {
  const [params, setParams] = useSearchParams();
  const options: DiscoverSort[] = searching ? ['relevance', 'rating', 'name', 'updated'] : ['rating', 'name', 'updated'];
  const fallback: DiscoverSort = searching ? 'relevance' : 'rating';
  const raw = params.get('sort') as DiscoverSort | null;
  const sort = raw && options.includes(raw) ? raw : fallback;
  const setSort = (next: DiscoverSort) =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (next === fallback) p.delete('sort');
        else p.set('sort', next);
        return p;
      },
      { replace: true },
    );
  return [sort, setSort, options];
}

function updatedAt(a: DataAsset): number {
  return parseWhen(a.rating?.facts.last_altered)?.getTime() ?? 0;
}

/**
 * A sorted copy. Unrated assets sort after rated ones; ties fall back to the
 * name so the order is stable. `relevance` keeps the incoming order.
 */
export function sortAssets<T extends DataAsset>(items: T[], sort: DiscoverSort): T[] {
  if (sort === 'relevance') return items;
  const byName = (a: T, b: T) => a.table_name.localeCompare(b.table_name, undefined, { sensitivity: 'base' });
  const copy = [...items];
  if (sort === 'name') return copy.sort(byName);
  if (sort === 'updated') return copy.sort((a, b) => updatedAt(b) - updatedAt(a) || byName(a, b));
  return copy.sort((a, b) => {
    const sa = a.rating?.score ?? -1;
    const sb = b.rating?.score ?? -1;
    return sb - sa || byName(a, b);
  });
}

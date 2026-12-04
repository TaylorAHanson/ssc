import { CheckCircle2 } from 'lucide-react';

/**
 * Shown in a detail panel's action bar in place of "Request access" when the
 * viewer can already read the asset, so they aren't invited to ask for access
 * they have (grants inherited from a group, catalog or schema count).
 */
export function AccessGrantedBadge() {
  return (
    <span
      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-emerald-200 bg-emerald-50 text-xs font-semibold text-emerald-700"
      title="Unity Catalog shows you can already read this asset"
    >
      <CheckCircle2 className="w-3.5 h-3.5" /> <span>You have access</span>
    </span>
  );
}

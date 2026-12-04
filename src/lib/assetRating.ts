/** Formatting for the Discover star rating and data quality (components in components/discover/AssetRating). */
import { formatDistanceToNow } from 'date-fns';
import type { AssetRating, DataQuality } from '../services/api';

/** Lineage / ADOC / information-schema timestamps ("2026-11-30 10:00:00", ISO) as a Date. */
export function parseWhen(value?: string | null): Date | null {
  if (!value) return null;
  if (/^\d{4}-\d\d-\d\d$/.test(value)) return new Date(`${value}T00:00:00Z`);
  const s = value.includes('T') ? value : value.replace(' ', 'T');
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(s) ? s : `${s}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function ago(value?: string | null): string | null {
  const d = parseWhen(value);
  return d ? formatDistanceToNow(d, { addSuffix: true }) : null;
}

export function pct(rate: number | null | undefined): string | null {
  return rate == null ? null : `${Math.round(rate * 1000) / 10}%`;
}

/** One line per weighted signal, e.g. "Quality: 96% of 25 checks pass (checked 2 hours ago)". */
export function ratingBreakdown(rating: AssetRating): { key: string; text: string; known: boolean }[] {
  const f = rating.facts;
  return rating.signals.map((s) => {
    const known = s.score != null;
    let text: string;
    switch (s.key) {
      case 'certified':
        text = f.certified ? 'Certified ✓' : 'Not certified';
        break;
      case 'quality': {
        const q = f.quality;
        if (!q || !q.rules) text = 'Quality: no data-quality checks in the window';
        else {
          const when = ago(q.last_checked);
          text = `Quality: ${pct(q.pass_rate)} of ${q.rules} ${q.rules === 1 ? 'check' : 'checks'} pass${when ? ` (checked ${when})` : ''}`;
        }
        break;
      }
      case 'popularity':
        if (f.readers == null) text = 'Popularity: usage unknown';
        else {
          const days = f.lookback_days ? ` in ${f.lookback_days}d` : '';
          const dash = f.dashboards ? `, ${f.dashboards} ${f.dashboards === 1 ? 'dashboard' : 'dashboards'}` : '';
          text = `Popular: ${f.readers} ${f.readers === 1 ? 'reader' : 'readers'}${days}${dash}`;
        }
        break;
      case 'freshness': {
        const when = ago(f.last_altered);
        text = known && when ? `Updated ${when}` : 'Freshness: not tracked for this type';
        break;
      }
      case 'documented':
        text = known && (s.score ?? 0) >= 0.7 ? 'Documented' : 'Missing a description';
        break;
      case 'owner':
        text = (s.score ?? 0) >= 1 ? 'Has a named owner' : (s.score ?? 0) > 0 ? 'Owner: Unity Catalog owner only' : 'No owner';
        break;
      default:
        text = s.label;
    }
    return { key: s.key, text, known };
  });
}

/** Whether `QualitySummary` has anything to show for an asset. */
export function hasQualityInfo(rating?: AssetRating | null, dq?: DataQuality | null): boolean {
  const q = rating?.facts.quality;
  return !!(q && q.rules) || !!rating?.facts.last_altered || !!(dq && Object.keys(dq).length);
}


/**
 * Discover star rating and data-quality display.
 *
 * The backend computes the rating from admin-weighted signals (certified,
 * quality, popularity, freshness, ...) and sends the facts behind each one, so
 * the breakdown here only formats; it never re-scores.
 */
import { Activity, AlertTriangle, CheckCircle2, Clock, Star, StarHalf } from 'lucide-react';
import type { AssetQualitySummary, AssetRating, DataQuality, DqFailedRule } from '../../services/api';
import { ago, pct, ratingBreakdown } from '../../lib/assetRating';

function Stars({ stars, size }: { stars: number; size: string }) {
  return (
    <span className="inline-flex items-center" aria-hidden>
      {[0, 1, 2, 3, 4].map((i) => {
        const fill = stars - i;
        if (fill >= 1) return <Star key={i} className={`${size} fill-amber-400 text-amber-400`} />;
        if (fill >= 0.5)
          return (
            <span key={i} className="relative inline-flex">
              <Star className={`${size} text-slate-300`} />
              <StarHalf className={`${size} absolute inset-0 fill-amber-400 text-amber-400`} />
            </span>
          );
        return <Star key={i} className={`${size} text-slate-300`} />;
      })}
    </span>
  );
}

/**
 * Compact stars with a hover/focus breakdown. Renders nothing when the rating is
 * switched off (every weight zero) and a quiet "Not enough data to rate" when the
 * known signals don't carry enough of the weight.
 */
export function StarRating({ rating, size = 'w-3.5 h-3.5', align = 'left' }: {
  rating?: AssetRating | null;
  size?: string;
  align?: 'left' | 'right';
}) {
  if (!rating || rating.signals.length === 0) return null;
  const lines = ratingBreakdown(rating);
  const label = rating.stars != null ? `Rated ${rating.stars} out of 5` : 'Not enough data to rate';
  return (
    <span
      tabIndex={0}
      onClick={(e) => e.stopPropagation()}
      className="group/rating relative inline-flex items-center gap-1 outline-none cursor-help"
      aria-label={`${label}. ${lines.map((l) => l.text).join('. ')}`}
    >
      {rating.stars != null ? (
        <>
          <Stars stars={rating.stars} size={size} />
          <span className="text-[11px] font-semibold text-slate-600">{rating.stars.toFixed(1)}</span>
        </>
      ) : (
        <span className="text-[11px] text-slate-400 italic">Not enough data to rate</span>
      )}
      <span
        role="tooltip"
        className={`pointer-events-none absolute top-full z-50 mt-1.5 hidden w-64 rounded-md bg-gray-900 px-3 py-2 text-xs font-normal leading-snug text-white shadow-lg group-hover/rating:block group-focus/rating:block ${align === 'right' ? 'right-0' : 'left-0'}`}
      >
        <span className="block font-semibold mb-1">{label}</span>
        {lines.map((l) => (
          <span key={l.key} className={`block ${l.known ? '' : 'text-gray-400'}`}>
            {l.text}
            {!l.known && ' (not counted)'}
          </span>
        ))}
      </span>
    </span>
  );
}

function qualityTone(rate: number | null): string {
  if (rate == null) return 'bg-slate-50 text-slate-600 border-slate-200';
  if (rate >= 0.95) return 'bg-emerald-50 text-emerald-700 border-emerald-200';
  if (rate >= 0.8) return 'bg-amber-50 text-amber-700 border-amber-200';
  return 'bg-red-50 text-red-700 border-red-200';
}

/** Small card chip: the ADOC pass rate, only when the asset has checks. */
export function QualityChip({ quality }: { quality?: AssetQualitySummary | null }) {
  if (!quality || !quality.rules || quality.pass_rate == null) return null;
  return (
    <span
      className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md border text-[11px] font-medium ${qualityTone(quality.pass_rate)}`}
      title={`${quality.rules - quality.failed} of ${quality.rules} data-quality checks pass`}
    >
      <Activity className="w-3 h-3" />
      {pct(quality.pass_rate)} DQ
    </span>
  );
}

function num(v: unknown): number | null {
  const n = typeof v === 'number' ? v : typeof v === 'string' && v.trim() !== '' ? Number(v) : NaN;
  return Number.isFinite(n) ? n : null;
}

function asRule(v: unknown): DqFailedRule | null {
  if (!v || typeof v !== 'object') return null;
  const r = v as Record<string, unknown>;
  return {
    rule: typeof r.rule === 'string' ? r.rule : 'Unnamed rule',
    rule_type: typeof r.rule_type === 'string' ? r.rule_type : null,
    column: typeof r.column === 'string' ? r.column : null,
    dimension: typeof r.dimension === 'string' ? r.dimension : null,
    score: num(r.score),
    threshold: num(r.threshold),
    rows_failed: num(r.rows_failed),
  };
}

function FailingRules({ rules }: { rules: DqFailedRule[] }) {
  if (!rules.length) return null;
  return (
    <div className="border border-gray-200 rounded-lg overflow-hidden">
      <div className="grid grid-cols-[1fr_auto_auto] gap-x-4 px-3 py-2 bg-gray-50 text-[11px] font-semibold uppercase tracking-wide text-gray-500">
        <span>Failing rule</span>
        <span className="text-right">Score</span>
        <span className="text-right">Threshold</span>
      </div>
      {rules.map((r, i) => (
        <div key={i} className="grid grid-cols-[1fr_auto_auto] gap-x-4 px-3 py-2 border-t border-gray-100 text-sm">
          <div className="min-w-0">
            <div className="font-medium text-gray-900 truncate" title={r.rule ?? undefined}>{r.rule}</div>
            <div className="text-[11px] text-gray-500 truncate">
              {[r.dimension, r.column && `column ${r.column}`, r.rows_failed != null && `${r.rows_failed.toLocaleString()} rows failed`]
                .filter(Boolean)
                .join(' · ') || r.rule_type || ''}
            </div>
          </div>
          <span className="text-right font-mono text-red-700">{r.score != null ? `${r.score}%` : '—'}</span>
          <span className="text-right font-mono text-gray-600">{r.threshold != null ? `${r.threshold}%` : '—'}</span>
        </div>
      ))}
    </div>
  );
}

/** "Name: value" rows for the free-form metrics a contract's quality JSON may carry. */
function scalarMetrics(dq: DataQuality | null | undefined): [string, string][] {
  if (!dq) return [];
  const skip = new Set(['failed_rules', 'failed_rule_count']);
  return Object.entries(dq)
    .filter(([k, v]) => !skip.has(k) && v != null && typeof v !== 'object')
    .map(([k, v]) => [k.replace(/_/g, ' '), String(v)]);
}

/**
 * Readable data quality: the ADOC pass rate and its failing rules, when it was
 * last checked, how fresh the data is, then any contract quality results
 * (certification's failed rules and free-form metrics).
 */
export function QualitySummary({ rating, dataQuality, compact = false }: {
  rating?: AssetRating | null;
  dataQuality?: DataQuality | null;
  compact?: boolean;
}) {
  const q = rating?.facts.quality;
  const lastChecked = ago(q?.last_checked);
  const updated = ago(rating?.facts.last_altered);
  const contractRules = (Array.isArray(dataQuality?.failed_rules) ? dataQuality!.failed_rules : [])
    .map(asRule)
    .filter((r): r is DqFailedRule => !!r);
  const contractCount = num(dataQuality?.failed_rule_count);
  const metrics = scalarMetrics(dataQuality);
  const text = compact ? 'text-xs' : 'text-sm';

  return (
    <div className="space-y-3">
      {q && q.rules ? (
        <div className={`flex flex-wrap items-center gap-x-4 gap-y-1 ${text}`}>
          <span className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-lg border font-semibold ${qualityTone(q.pass_rate)}`}>
            {q.failed ? <AlertTriangle className="w-3.5 h-3.5" /> : <CheckCircle2 className="w-3.5 h-3.5" />}
            {pct(q.pass_rate)} pass
          </span>
          <span className="text-gray-600">
            {q.rules - q.failed} of {q.rules} {q.rules === 1 ? 'check' : 'checks'} passing
            {rating?.facts.lookback_days ? ` over the last ${rating.facts.lookback_days} days` : ''}
          </span>
          {lastChecked && <span className="text-gray-500">Last checked {lastChecked}</span>}
        </div>
      ) : (
        <p className={`${text} text-gray-500`}>
          No data-quality checks ran on this asset{rating?.facts.lookback_days ? ` in the last ${rating.facts.lookback_days} days` : ''}.
        </p>
      )}
      {q && q.failing.length > 0 && <FailingRules rules={q.failing} />}

      {updated && (
        <div className={`flex items-center gap-1.5 ${text} text-gray-600`}>
          <Clock className="w-3.5 h-3.5 text-gray-400" /> Data last changed {updated}
        </div>
      )}

      {(contractRules.length > 0 || contractCount != null || metrics.length > 0) && (
        <div className="space-y-2">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-gray-500">Data contract checks</div>
          {contractCount != null && contractCount >= 0 && (
            <p className={`${text} text-gray-700`}>
              {contractCount === 0 ? 'All contract quality rules passed at the last certification scan.' : `${contractCount} contract quality ${contractCount === 1 ? 'rule' : 'rules'} failing at the last certification scan.`}
            </p>
          )}
          {contractCount != null && contractCount < 0 && (
            <p className={`${text} text-gray-500`}>Quality results weren't available at the last certification scan.</p>
          )}
          <FailingRules rules={contractRules} />
          {metrics.length > 0 && (
            <div className="bg-white border border-gray-200 rounded-lg overflow-hidden">
              {metrics.map(([k, v]) => (
                <div key={k} className={`flex justify-between ${text} p-2.5 border-b border-gray-100 last:border-b-0`}>
                  <span className="text-gray-500 capitalize">{k}</span>
                  <span className="font-medium text-gray-900">{v}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

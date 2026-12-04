import { useState, useRef, useEffect } from 'react';
import { Link } from 'react-router-dom';
import {
  TrendingUp,
  ExternalLink,
  Users,
  Database,
  Lock,
  GitBranch,
  Clock,
  User,
  Loader2,
  ArrowLeftRight,
  Tag,
  Pencil,
  Flag,
  Activity,
} from 'lucide-react';
import { api } from '../../services/api';
import { primeMetricViewDefinition, useMetricViewDefinition } from './useMetricViewDefinition';
import type { DataAsset, MetricKpi, MetricViewDetail } from '../../services/api';
import { catalogExplorerUrl } from '../../lib/databricksLinks';
import { LineageGraph, type LineageSeedTable } from './LineageGraph';
import { useLegacyMappings } from '../../lib/catalogCache';
import { LegacyStatusBadge } from './LegacyMappingTable';
import { CopyLinkButton } from './CopyLinkButton';
import { PinButton } from './PinButton';
import { CommandCenterWidgetButton } from './CommandCenterWidgetButton';
import { AssetDetailShell, type AssetDetailTab } from './AssetDetailShell';
import { ACTION_BUTTON_CLASS, ACTION_ICON_CLASS, PRIMARY_ACTION_CLASS } from './assetDetailStyles';
import { WhoCanAccess } from './WhoCanAccess';
import { useAssetAccess } from './useTableInsights';
import { ClaimAction, ClaimStatus } from './ClaimData';
import { QualitySummary, StarRating } from './AssetRating';
import { hasQualityInfo } from '../../lib/assetRating';
import { useClaimOptions } from './useClaimOptions';
import { ReportIssueModal } from './ReportIssueModal';
import { useCanEditMetadata } from '../../lib/useCanEditMetadata';
import { objectPath } from '../admin/metadata/paths';
import { pinInputFromAsset } from '../../lib/usePinnedAssets';
import { scrollContainerOf } from '../../hooks/useViewScroll';
import { errorMessage } from '../../lib/errors';
import { AccessGrantedBadge } from './AccessGrantedBadge';

interface DashboardOrApp {
  id: string;
  name: string;
  type?: string;
  description?: string;
  owner?: string;
  views?: number;
  updated_at?: string;
  url?: string | null;
  workspace_id?: string | null;
  workspace_name?: string | null;
}

/** Render a raw measure value using the measure's YAML `format`, if any. */
function formatMeasureValue(raw: string | number | null | undefined, format?: MetricKpi['format']): string {
  if (raw === null || raw === undefined || raw === '') return '—';
  const n = typeof raw === 'number' ? raw : Number(raw);
  if (!Number.isFinite(n)) return String(raw);
  const type = format?.type?.toLowerCase();
  if (type === 'percentage') {
    return new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 }).format(n);
  }
  const compact = Math.abs(n) >= 10_000;
  const opts: Intl.NumberFormatOptions = compact
    ? { notation: 'compact', maximumSignificantDigits: 3 }
    : { maximumFractionDigits: Math.abs(n) < 1 ? 4 : 2 };
  if (type === 'currency' && format?.currency_code) {
    try {
      return new Intl.NumberFormat(undefined, { ...opts, style: 'currency', currency: format.currency_code }).format(n);
    } catch {
      // Unknown currency code: fall through to a plain number.
    }
  }
  return new Intl.NumberFormat(undefined, opts).format(n);
}

/** Why the KPI table is empty, in terms the viewer can act on. */
function emptyKpisMessage(detail: Pick<MetricViewDetail, 'reason'> | null): string {
  if (!detail) return 'Loading measures…';
  switch (detail.reason) {
    case 'permission_denied':
      return "You don't have access to this metric view — request access to see its measures.";
    case 'no_obo':
      return 'Measures are read with your own permissions, which requires signing in through the deployed app.';
    case 'no_warehouse':
      return 'Measures are unavailable: no SQL warehouse is configured.';
    case 'not_found':
      return 'This metric view is no longer in the catalog.';
    case 'error':
      return "Couldn't read this metric view's definition.";
    default:
      return 'This metric view defines no measures.';
  }
}

// Dimension chips shown before "+N more"; large metric views define 100+.
const DIMENSION_PREVIEW_COUNT = 12;
// After this long, the warehouse is probably cold-starting; say so.
const SLOW_LOAD_SECONDS = 20;

interface UpstreamTableInfo {
  name: string;
  fqn?: string;
  schema?: string;
  type?: string;
  description?: string;
}

interface InlineMetricViewDetailProps {
  asset: DataAsset;
  onClose: () => void;
  onRequestAccess?: (asset: DataAsset) => void;
  /** The "accessible to me" scan lists this metric view for the viewer (see useAssetAccess). */
  listedForYou?: boolean;
  onSelectTable?: (tableName: string) => void;
  workspaceUrl: string;
  /** Shareable URL of this metric view. */
  shareLink?: string;
}

export function InlineMetricViewDetail({
  asset,
  onClose,
  onRequestAccess,
  listedForYou = false,
  onSelectTable,
  workspaceUrl,
  shareLink,
}: InlineMetricViewDetailProps) {
  const [detailTab, setDetailTab] = useState<'kpis' | 'lineage' | 'access' | 'tables' | 'governance'>('kpis');
  const [reportOpen, setReportOpen] = useState(false);
  const claim = useClaimOptions(asset.id);
  // "Edit" opens this metric view in the Metadata Manager, where its description and tags change.
  const canEditMetadata = useCanEditMetadata();
  const metadataEditPath = canEditMetadata ? objectPath(`${asset.catalog}.${asset.schema_name}.${asset.table_name}`) : null;
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [loaded, setLoaded] = useState<{ assetId: string; result: MetricViewDetail } | null>(null);

  // Read the definition and current values as the user whenever a view is opened,
  // so what's shown reflects their own grants rather than the sync identity's.
  useEffect(() => {
    let cancelled = false;
    api
      .getMetricViewDetail(asset.id)
      .catch(
        (e: unknown): MetricViewDetail => ({
          available: false,
          reason: 'error',
          kpis: [],
          upstream_tables: [],
          values: {},
          error: errorMessage(e),
        }),
      )
      .then((result) => {
        if (result.available || result.reason !== 'error') {
          primeMetricViewDefinition(asset.id, result);
        }
        if (!cancelled) setLoaded({ assetId: asset.id, result });
      });
    return () => {
      cancelled = true;
    };
  }, [asset.id]);
  const detail = loaded?.assetId === asset.id ? loaded.result : null;
  // Current values are queried as the viewer, so reading them cleanly proves access
  // too. One verdict drives both "Request access" and the "Who can access" tab.
  const readValues = Boolean(detail?.available && detail.kpis.length > 0 && !detail.error);
  const access = useAssetAccess(`${asset.catalog}.${asset.schema_name}.${asset.table_name}`, listedForYou || readValues);
  const userCanRead = access.hasAccess;

  // Seconds spent waiting on the warehouse, shown while the detail loads.
  const [elapsed, setElapsed] = useState<{ assetId: string; seconds: number } | null>(null);
  const isLoading = detail === null;
  // Usually already read (as the user) for the view's card, so the measures show
  // straight away and only the live values are still being queried.
  const definition = useMetricViewDefinition(asset.id);
  const known = detail ?? (definition?.available ? definition : null);
  useEffect(() => {
    if (!isLoading) return;
    const start = Date.now();
    const timer = setInterval(
      () => setElapsed({ assetId: asset.id, seconds: Math.floor((Date.now() - start) / 1000) }),
      1000,
    );
    return () => clearInterval(timer);
  }, [asset.id, isLoading]);
  const elapsedSeconds = elapsed?.assetId === asset.id ? elapsed.seconds : 0;

  const [dimensionsExpandedFor, setDimensionsExpandedFor] = useState<string | null>(null);
  const dimensionsExpanded = dimensionsExpandedFor === asset.id;

  // Start at the top of the panel whenever a different metric view opens. Only
  // the panel's own scroller: scrollIntoView may also move the list behind it.
  useEffect(() => {
    if (containerRef.current) scrollContainerOf(containerRef.current).scrollTop = 0;
  }, [asset.id]);

  const catalogUrl = catalogExplorerUrl(
    workspaceUrl,
    asset.catalog,
    asset.schema_name,
    asset.table_name,
  );

  const cleanName = asset.table_name
    .replace(/^(metric_|sem_)/i, '')
    .replace(/_metric_view$/i, '')
    .replace(/_/g, ' ');

  const kpis: MetricKpi[] = known?.kpis ?? [];
  // All measures in a metric view share its dimensions; show them once.
  const dimensions = Array.from(new Set(kpis.flatMap((k) => k.dimensions ?? [])));

  const downstreamDashboards: DashboardOrApp[] = asset.downstream_dashboards ?? [];
  const { data: legacyMappings } = useLegacyMappings();
  const replaces = legacyMappings.filter((m) => m.metric_view_id === asset.id);

  const upstreamTables: UpstreamTableInfo[] = known?.upstream_tables ?? [];

  const seedTables: LineageSeedTable[] = [
    {
      fqn: `${asset.catalog}.${asset.schema_name}.${asset.table_name}`,
      displayName: cleanName,
      upstreams: upstreamTables.map((t) => t.fqn || t.name),
      // Dashboards and apps end the graph; they aren't tables to expand.
      downstreams: [],
      consumers: downstreamDashboards.map((d) => ({
        type: d.type === 'app' ? 'app' : 'dashboard',
        id: d.id,
        name: d.name,
        url: d.url ?? null,
        workspace_id: d.workspace_id ?? null,
        workspace_name: d.workspace_name ?? null,
      })),
    },
  ];

  const tabs: AssetDetailTab[] = [
    {
      id: 'kpis',
      label: 'KPIs',
      icon: TrendingUp,
      ...(known ? { count: kpis.length } : {}),
      render: () => (
        <div className="space-y-3">
          {isLoading && (
            <div className="flex items-start gap-2 rounded-xl border border-primary/20 bg-primary/5 px-3 py-2.5 text-xs text-slate-600">
              <Loader2 className="w-4 h-4 mt-px shrink-0 animate-spin text-primary" />
              <div>
                <p className="font-semibold text-slate-800">
                  {known
                    ? 'Querying current values with your permissions…'
                    : 'Reading measures and current values with your permissions…'}
                  <span className="ml-1.5 font-normal tabular-nums text-slate-500">{elapsedSeconds}s</span>
                </p>
                <p className="text-[11px] text-slate-500">
                  {elapsedSeconds < SLOW_LOAD_SECONDS
                    ? known
                      ? 'This usually takes a few seconds.'
                      : 'This usually takes 5–15 seconds.'
                    : 'Taking longer than usual — the SQL warehouse may be starting up, which can take up to a minute.'}
                </p>
              </div>
            </div>
          )}
          {dimensions.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              <span className="font-semibold text-slate-500 mr-1">
                Slice by <span className="font-normal text-slate-400">({dimensions.length})</span>
              </span>
              {(dimensionsExpanded ? dimensions : dimensions.slice(0, DIMENSION_PREVIEW_COUNT)).map((dim) => (
                <span key={dim} className="px-2 py-0.5 bg-slate-100 text-slate-700 rounded-md text-[11px] font-medium">
                  {dim}
                </span>
              ))}
              {dimensions.length > DIMENSION_PREVIEW_COUNT && (
                <button
                  type="button"
                  onClick={() => setDimensionsExpandedFor(dimensionsExpanded ? null : asset.id)}
                  className="px-2 py-0.5 rounded-md text-[11px] font-semibold text-primary hover:bg-primary/10 transition-colors cursor-pointer"
                >
                  {dimensionsExpanded ? 'Show fewer' : `+${dimensions.length - DIMENSION_PREVIEW_COUNT} more`}
                </button>
              )}
            </div>
          )}
          <div className="bg-slate-50/50 rounded-xl border border-slate-200 overflow-x-auto shadow-2xs">
            <table className="w-full text-left text-xs border-collapse">
              <thead>
                <tr className="bg-slate-100/70 border-b border-slate-200 text-slate-700 font-semibold">
                  <th className="py-2.5 px-4">KPI</th>
                  <th className="py-2.5 px-4 whitespace-nowrap">Current Value</th>
                  <th className="py-2.5 px-4">Formula</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 bg-white">
                {!known &&
                  [0, 1, 2].map((i) => (
                    <tr key={i} className="animate-pulse">
                      <td className="py-3.5 px-4">
                        <div className="h-3 w-40 rounded bg-slate-200" />
                        <div className="mt-2 h-2.5 w-56 rounded bg-slate-100" />
                      </td>
                      <td className="py-3.5 px-4">
                        <div className="h-3.5 w-14 rounded bg-slate-200" />
                      </td>
                      <td className="py-3.5 px-4">
                        <div className="h-5 w-64 rounded bg-slate-100" />
                      </td>
                    </tr>
                  ))}
                {known && kpis.length === 0 && (
                  <tr>
                    <td colSpan={3} className="py-6 px-4 text-center text-slate-400 italic">
                      {emptyKpisMessage(known)}
                    </td>
                  </tr>
                )}
                {kpis.map((kpi, idx) => (
                  <tr key={idx} className="hover:bg-slate-50/70 transition-colors">
                    <td className="py-3 px-4 font-semibold text-slate-900">
                      <div className="flex items-center gap-1.5">
                        <span className="w-2 h-2 rounded-full bg-primary shrink-0" />
                        <span>{kpi.name}</span>
                      </div>
                      {kpi.description && (
                        <div className="text-[11px] text-slate-500 font-normal mt-0.5 max-w-xs leading-relaxed">
                          {kpi.description}
                        </div>
                      )}
                    </td>
                    <td className="py-3 px-4 whitespace-nowrap">
                      <span className="font-extrabold text-slate-900 text-sm">
                        {detail ? (
                          formatMeasureValue(kpi.measure ? detail.values[kpi.measure] : kpi.value, kpi.format)
                        ) : (
                          <span className="inline-block h-3.5 w-14 rounded bg-slate-200 animate-pulse align-middle" />
                        )}
                      </span>
                    </td>
                    <td className="py-3 px-4 font-mono text-[11px] text-primary">
                      <span className="bg-primary/5 border border-primary/20 px-2 py-1 rounded inline-block max-w-sm truncate" title={kpi.formula}>
                        {kpi.formula || '—'}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {detail?.error && (detail.reason === 'error' || kpis.length > 0) && (
            <div className="text-[11px] text-amber-700">
              <p>
                {detail.available ? "Couldn't load current values" : "Couldn't read this metric view"}
                {detail.error_kind === 'permission_denied'
                  ? ' — you may not have access to this metric view.'
                  : detail.error_kind === 'broken_dependency'
                    ? ' — one of its source tables no longer exists. Ask the owner to fix the definition.'
                    : detail.error_kind === 'schema_changed'
                      ? ' — a column in one of its source tables changed type since the view was created. Ask the owner to recreate the metric view.'
                      : '.'}
              </p>
              <details className="mt-1 text-slate-500">
                <summary className="cursor-pointer select-none">Show error details</summary>
                <pre className="mt-1 whitespace-pre-wrap break-all font-mono text-[10px]">{detail.error}</pre>
              </details>
            </div>
          )}
        </div>
      ),
    },
    {
      id: 'lineage',
      label: 'Lineage',
      icon: GitBranch,
      render: () => (
        <div className="space-y-2">
          <div className="flex items-center justify-between text-xs text-slate-500 pb-1">
            <span>Upstream sources & downstream consumers traced in Unity Catalog</span>
          </div>
          <div className="h-[380px] rounded-xl overflow-hidden border border-slate-200 bg-slate-50 shadow-2xs">
            <LineageGraph seedTables={seedTables} workspaceUrl={workspaceUrl} height="380px" />
          </div>
        </div>
      ),
    },
    {
      id: 'access',
      label: 'Who can access',
      icon: Users,
      render: () => (
        <WhoCanAccess
          access={access}
          onRequestAccess={onRequestAccess && !userCanRead ? () => onRequestAccess(asset) : undefined}
        />
      ),
    },
    {
      id: 'tables',
      label: 'Source Tables',
      icon: Database,
      ...(known ? { count: upstreamTables.length } : {}),
      render: () => (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {upstreamTables.length === 0 && (
            <p className="text-xs text-slate-400 italic">No source tables found in the metric view definition.</p>
          )}
          {upstreamTables.map((tbl, idx) => (
            <div
              key={idx}
              className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs hover:border-slate-300 transition-all flex flex-col justify-between"
            >
              <div>
                <div className="flex items-center justify-between mb-1.5">
                  <span className="text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded bg-indigo-50 text-indigo-800 border border-indigo-200">
                    {tbl.type || 'Table'}
                  </span>
                  <span className="text-[11px] font-mono text-slate-400">{tbl.schema}</span>
                </div>
                <h4 className="text-sm font-bold text-slate-900 mb-1 font-mono">
                  {tbl.name}
                </h4>
                <p className="text-xs text-slate-500 leading-relaxed mb-3">
                  {tbl.description}
                </p>
              </div>
              <div className="pt-2 border-t border-slate-100 flex items-center justify-between text-xs text-slate-500">
                <span className="font-mono text-[10px] text-slate-400 truncate max-w-[200px]">
                  {tbl.fqn}
                </span>
                {onSelectTable && (
                  <button
                    type="button"
                    onClick={() => onSelectTable(tbl.name)}
                    className="text-primary font-semibold inline-flex items-center gap-1 hover:text-primary/80 cursor-pointer text-xs"
                  >
                    View Schema &rarr;
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      ),
    },
    {
      id: 'governance',
      label: 'Tags & governance',
      icon: Tag,
      render: () => <MetricViewGovernance asset={asset} editPath={metadataEditPath} />,
    },
  ];

  return (
    <>
      <AssetDetailShell
        panelRef={containerRef}
        kindLabel="Metric view"
        title={<span className="capitalize">{cleanName}</span>}
        subtitle={`${asset.catalog}.${asset.schema_name}.${asset.table_name}`}
        description={asset.description}
        certified={asset.certified}
        badges={<><ClaimStatus claim={claim} /><StarRating rating={asset.rating} /></>}
        domains={asset.domains}
        subdomains={asset.subdomains}
        info={[
          { key: 'owner', icon: User, label: <>Owner: <strong className="text-slate-700">{asset.owner || 'Unknown'}</strong></> },
          ...(asset.sla
            ? [{ key: 'sla', icon: Clock, label: <>SLA: <strong className="text-slate-700">{asset.sla}</strong></> }]
            : []),
        ]}
        headerExtra={replaces.length > 0 ? (
            <div className="pt-2">
              <div className="flex items-center gap-1.5 text-[11px] font-semibold text-slate-500 mb-1.5">
                <ArrowLeftRight className="w-3.5 h-3.5 text-slate-400" />
                Replaces {replaces.length === 1 ? 'this legacy dashboard' : `${replaces.length} legacy dashboards`}
              </div>
              <div className="flex flex-wrap gap-1.5">
                {replaces.map((m) => {
                  const label = (
                    <>
                      <span className="font-semibold text-slate-800">{m.dashboard}</span>
                      <LegacyStatusBadge status={m.status} />
                      {m.url && <ExternalLink className="w-3 h-3 text-slate-400" />}
                    </>
                  );
                  const chip = 'inline-flex items-center gap-1.5 pl-2.5 pr-1 py-0.5 rounded-lg border border-slate-200 bg-slate-50 text-xs';
                  return m.url ? (
                    <a
                      key={m.id}
                      href={m.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={`${chip} hover:border-slate-300 hover:bg-white transition-colors`}
                      title={m.description || 'Open the legacy dashboard'}
                    >
                      {label}
                    </a>
                  ) : (
                    <span key={m.id} className={chip} title={m.description || undefined}>
                      {label}
                    </span>
                  );
                })}
              </div>
            </div>
        ) : null}
        actions={
          <>
            <PinButton asset={pinInputFromAsset(asset)} variant="labeled" className={`${ACTION_BUTTON_CLASS} gap-1.5`} />
            {catalogUrl && (
              <a href={catalogUrl} target="_blank" rel="noopener noreferrer" className={ACTION_BUTTON_CLASS} title="Open in Catalog Explorer">
                <ExternalLink className={ACTION_ICON_CLASS} />
                <span>Open in Databricks</span>
              </a>
            )}
            {shareLink && (
              <CopyLinkButton
                url={shareLink}
                title="Copy a link to this metric view"
                className={ACTION_BUTTON_CLASS}
                iconClassName={ACTION_ICON_CLASS}
              />
            )}
            {metadataEditPath && (
              <Link to={metadataEditPath} className={ACTION_BUTTON_CLASS} title="Edit the description and tags in the Metadata Manager">
                <Pencil className={ACTION_ICON_CLASS} /> <span>Edit</span>
              </Link>
            )}
            <button
              type="button"
              onClick={() => setReportOpen(true)}
              className={ACTION_BUTTON_CLASS}
              title="Tell the team something is wrong with this metric view"
            >
              <Flag className={ACTION_ICON_CLASS} /> <span>Report issue</span>
            </button>
            <ClaimAction claim={claim} className={ACTION_BUTTON_CLASS} iconClassName={ACTION_ICON_CLASS} />
            <CommandCenterWidgetButton asset={asset} className={ACTION_BUTTON_CLASS} iconClassName={ACTION_ICON_CLASS} />
            {userCanRead ? (
              <AccessGrantedBadge />
            ) : onRequestAccess && !access.loading && (
              <button type="button" onClick={() => onRequestAccess(asset)} className={PRIMARY_ACTION_CLASS}>
                <Lock className="w-3.5 h-3.5" />
                <span>Request Access</span>
              </button>
            )}
          </>
        }
        onClose={onClose}
        closeTitle="Close metric view details"
        tabs={tabs}
        activeTab={detailTab}
        onTabChange={(id) => setDetailTab(id as typeof detailTab)}
      />
      {reportOpen && (
        <ReportIssueModal
          asset={{ id: asset.id, name: `${asset.catalog}.${asset.schema_name}.${asset.table_name}` }}
          onClose={() => setReportOpen(false)}
        />
      )}
    </>
  );
}

/** A metric view's tags, quality and catalog facts, which its panel used to leave to the table view. */
function MetricViewGovernance({ asset, editPath }: { asset: DataAsset; editPath: string | null }) {
  const tags = asset.tags ?? [];
  const hasQuality = hasQualityInfo(asset.rating, asset.data_quality);
  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
      <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs space-y-2">
        <div className="flex items-center justify-between">
          <h4 className="text-xs font-bold text-slate-700 flex items-center gap-1.5">
            <Tag className="w-3.5 h-3.5 text-slate-400" /> Tags{tags.length ? ` (${tags.length})` : ''}
          </h4>
          {editPath && (
            <Link to={editPath} className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline">
              <Pencil className="w-3 h-3" /> Edit
            </Link>
          )}
        </div>
        {tags.length === 0 ? (
          <p className="text-xs text-slate-400 italic">No tags yet.</p>
        ) : (
          <div className="flex flex-wrap gap-1.5">
            {tags.map((t) => (
              <span key={t} className="px-2 py-0.5 rounded-md text-[11px] font-medium font-mono bg-blue-50 text-blue-700 border border-blue-100">
                {t}
              </span>
            ))}
          </div>
        )}
      </div>
      <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs space-y-2">
        <h4 className="text-xs font-bold text-slate-700 flex items-center gap-1.5">
          <Activity className="w-3.5 h-3.5 text-slate-400" /> Quality & service level
        </h4>
        {!hasQuality && !asset.sla && <p className="text-xs text-slate-400 italic">No service level or quality checks recorded.</p>}
        {asset.sla && (
          <div className="flex justify-between text-xs"><span className="text-slate-500">Service level</span><span className="font-medium text-slate-900">{asset.sla}</span></div>
        )}
        {hasQuality && <QualitySummary rating={asset.rating} dataQuality={asset.data_quality} compact />}
        {asset.last_synced_at && (
          <div className="flex justify-between text-xs pt-1 border-t border-slate-100">
            <span className="text-slate-500" title="When the catalog's listing of this metric view last refreshed">Last synced</span>
            <span className="text-slate-700">{new Date(asset.last_synced_at).toLocaleString()}</span>
          </div>
        )}
      </div>
    </div>
  );
}

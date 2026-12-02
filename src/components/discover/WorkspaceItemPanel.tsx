import { AppWindow, BookOpen, Clock, Database, ExternalLink, TrendingUp, User } from 'lucide-react';
import type { CatalogAsset } from '../../lib/catalogCache';
import { appUrl, dashboardUrl } from '../../lib/databricksLinks';
import { AssetDetailShell, type AssetDetailInfoItem } from './AssetDetailShell';
import { ACTION_BUTTON_CLASS, ACTION_ICON_CLASS, PRIMARY_ACTION_CLASS } from './assetDetailStyles';
import { CopyLinkButton } from './CopyLinkButton';
import { PinButton } from './PinButton';

function when(value: string | null | undefined): string | null {
  if (!value) return null;
  const d = new Date(value.replace(' ', 'T'));
  return Number.isNaN(d.getTime()) ? null : d.toLocaleDateString(undefined, { dateStyle: 'medium' });
}

interface WorkspaceItemPanelProps {
  /** A dashboard or app from the catalog. */
  asset: CatalogAsset;
  workspaceUrl: string;
  shareLink: string;
  onClose: () => void;
  /** Open a metric view or table it's built on. */
  onOpenAsset?: (id: string) => void;
}

/**
 * Detail panel for a dashboard or app, in the same layout as tables and metric
 * views, so it can be pinned, linked to and traced back to the data it reads.
 * Opening it in Databricks stays one click away.
 */
export function WorkspaceItemPanel({ asset, workspaceUrl, shareLink, onClose, onOpenAsset }: WorkspaceItemPanelProps) {
  const isApp = asset.type === 'app';
  const openUrl = isApp ? asset.url || appUrl(workspaceUrl, asset.id) : dashboardUrl(workspaceUrl, asset.id);
  const sources = asset.built_on ?? [];
  const updated = when(asset.updated_at);
  const info: AssetDetailInfoItem[] = [
    ...(asset.owner
      ? [{ key: 'owner', icon: User, label: <>{isApp ? 'Created by' : 'Owner'}: <strong className="text-slate-700">{asset.owner}</strong></> }]
      : []),
    ...(updated ? [{ key: 'updated', icon: Clock, label: <>Updated {updated}</> }] : []),
  ];

  return (
    <AssetDetailShell
      kindLabel={isApp ? 'App' : 'Dashboard'}
      title={asset.table_name}
      subtitle={isApp ? asset.id : null}
      description={asset.description}
      domains={asset.domains ?? []}
      subdomains={asset.subdomains ?? []}
      info={info}
      actions={
        <>
          <PinButton
            asset={{ asset_id: asset.id, asset_type: isApp ? 'app' : 'dashboard', title: asset.table_name, url: openUrl }}
            variant="labeled"
            className={`${ACTION_BUTTON_CLASS} gap-1.5`}
          />
          <CopyLinkButton
            url={shareLink}
            title={`Copy a link to this ${isApp ? 'app' : 'dashboard'}`}
            className={ACTION_BUTTON_CLASS}
            iconClassName={ACTION_ICON_CLASS}
          />
          {openUrl && (
            <a href={openUrl} target="_blank" rel="noopener noreferrer" className={PRIMARY_ACTION_CLASS}>
              <ExternalLink className="w-3.5 h-3.5" /> <span>{isApp ? 'Launch app' : 'Open dashboard'}</span>
            </a>
          )}
        </>
      }
      onClose={onClose}
      closeTitle={`Close ${isApp ? 'app' : 'dashboard'} details`}
      tabs={[
        {
          id: 'overview',
          label: isApp ? 'Overview' : 'Built on',
          icon: isApp ? BookOpen : TrendingUp,
          ...(isApp ? {} : { count: sources.length }),
          render: () => (isApp ? (
            <div className="flex items-start gap-3 text-xs text-slate-600">
              <AppWindow className="w-4 h-4 text-slate-400 shrink-0 mt-0.5" />
              <p>
                Apps don’t report which tables they read, so their data isn’t traced here. Launch the app to use it,
                or ask its creator what it’s built on.
              </p>
            </div>
          ) : sources.length === 0 ? (
            <p className="text-xs text-slate-400 italic">
              The catalog hasn’t recorded what this dashboard reads. Lineage only covers dashboards someone opened recently.
            </p>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {sources.map((src) => {
                const Icon = src.type === 'metric_view' ? TrendingUp : Database;
                return (
                  <div key={src.id} className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <span className="text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded bg-slate-100 text-slate-600 inline-flex items-center gap-1">
                        <Icon className="w-3 h-3" /> {src.type === 'metric_view' ? 'Metric view' : 'Table'}
                      </span>
                      <h4 className="mt-1.5 text-sm font-bold text-slate-900 break-words">{src.name}</h4>
                      <p className="font-mono text-[10px] text-slate-400 break-all">{src.id}</p>
                    </div>
                    {onOpenAsset && (
                      <button
                        type="button"
                        onClick={() => onOpenAsset(src.id)}
                        className="text-primary font-semibold text-xs shrink-0 hover:text-primary/80 cursor-pointer"
                      >
                        Open &rarr;
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          )),
        },
      ]}
    />
  );
}

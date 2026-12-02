import { useState, type ReactNode, type Ref } from 'react';
import { ShieldCheck, X, type LucideIcon } from 'lucide-react';
import { subdomainLabel } from '../../lib/discoverDomains';

export interface AssetDetailTab {
  id: string;
  label: string;
  icon: LucideIcon;
  /** Shown as "(n)" after the label; omit while unknown. */
  count?: number;
  render: () => ReactNode;
  /**
   * Keep the tab mounted (hidden) once it has been opened, so its state (e.g. a
   * data preview's search and sort) survives switching tabs.
   */
  keepMounted?: boolean;
}

export interface AssetDetailInfoItem {
  key: string;
  icon: LucideIcon;
  /** e.g. `<>Owner: <strong>…</strong></>`. */
  label: ReactNode;
  title?: string;
}

interface AssetDetailShellProps {
  /** e.g. "Metric view", "Table", "View", "Dashboard", "App". */
  kindLabel: string;
  title: ReactNode;
  /** `catalog.schema.table`, or another identifier for dashboards and apps. */
  subtitle?: string | null;
  description?: string | null;
  certified?: boolean;
  /** More badges after Certified (version, status...). */
  badges?: ReactNode;
  domains?: string[];
  subdomains?: string[];
  /** Owner, service level, when the data last changed... one line under the title. */
  info?: AssetDetailInfoItem[];
  /** Extra header content under the info line (e.g. "Replaces" or "Modeled in" chips). */
  headerExtra?: ReactNode;
  /**
   * Live facts that load on their own (e.g. a table's summary), placed on the
   * info line after `info`. Render fragments of `flex items-center gap-1.5` items.
   */
  infoExtra?: ReactNode;
  /** The action bar, under the title: Pin, Open, Copy link, Report issue, Edit, Request access... */
  actions?: ReactNode;
  onClose?: () => void;
  closeTitle?: string;
  tabs: AssetDetailTab[];
  /** Uncontrolled starting tab; ignored when `activeTab` is set. */
  defaultTab?: string;
  activeTab?: string;
  onTabChange?: (id: string) => void;
  /** Notices shown above the tab content whatever the tab (e.g. "Loading data contract…"). */
  banner?: ReactNode;
  /** A bottom bar, e.g. Close and View contract. */
  footer?: ReactNode;
  panelRef?: Ref<HTMLDivElement>;
}

/**
 * The one layout every Discover detail panel shares: badge row, title and full
 * name, an info line, one action bar, then tabs that vary by kind of asset.
 * Metric views, tables, dashboards and apps pass their own tabs, so a new action
 * or header fact is added in one place and every kind gets it.
 */
export function AssetDetailShell({
  kindLabel,
  title,
  subtitle,
  description,
  certified,
  badges,
  domains = [],
  subdomains = [],
  info = [],
  headerExtra,
  infoExtra,
  actions,
  onClose,
  closeTitle = 'Close details',
  tabs,
  defaultTab,
  activeTab,
  onTabChange,
  banner,
  footer,
  panelRef,
}: AssetDetailShellProps) {
  const [ownTab, setOwnTab] = useState(defaultTab ?? tabs[0]?.id);
  const current = activeTab ?? ownTab;
  const tab = tabs.find((t) => t.id === current) ?? tabs[0];
  // Keep-mounted tabs opened so far (the current one always counts).
  const [opened, setOpened] = useState<Set<string>>(() => new Set());
  const select = (id: string) => {
    if (activeTab === undefined) setOwnTab(id);
    // Remember the tab being left and the one opened, if they stay mounted.
    const keep = [tab, tabs.find((t) => t.id === id)].filter((t) => t?.keepMounted && !opened.has(t.id));
    if (keep.length) setOpened(new Set([...opened, ...keep.map((t) => t!.id)]));
    onTabChange?.(id);
  };

  return (
    <div ref={panelRef} className="bg-white rounded-2xl border border-slate-200 shadow-sm p-5 sm:p-6 space-y-6 relative">
      {/* The action bar sits on its own row under the title: with seven or more
          actions, putting it beside the title squeezed the title into a sliver
          in a narrow panel. Close stays in the top-right corner. */}
      {onClose && (
        <button
          type="button"
          onClick={onClose}
          className="absolute top-4 right-4 inline-flex items-center gap-1 p-1.5 rounded-xl text-slate-400 hover:text-slate-700 hover:bg-slate-100 transition-colors cursor-pointer"
          title={closeTitle}
        >
          <X className="w-4 h-4 stroke-[2.5]" />
        </button>
      )}
      <div className="flex flex-col gap-4 pb-4 border-b border-slate-100">
        <div className={`space-y-1.5 min-w-0 ${onClose ? 'pr-8' : ''}`}>
          <div className="flex flex-wrap items-center gap-2 mb-1">
            <span className="text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded bg-slate-100 text-slate-600">
              {kindLabel}
            </span>
            {certified && (
              <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">
                <ShieldCheck className="w-3.5 h-3.5 text-emerald-600" /> Certified
              </span>
            )}
            {badges}
            {domains.map((d) => (
              <span key={d} className="text-[11px] px-2 py-0.5 rounded-md bg-slate-100 text-slate-700 font-medium">
                {d}
              </span>
            ))}
            {subdomains.map((s) => (
              <span key={s} className="text-[11px] px-2 py-0.5 rounded-md bg-primary/10 text-primary font-medium">
                {subdomainLabel(s, domains)}
              </span>
            ))}
          </div>

          <h3 className="text-2xl font-black text-slate-900 tracking-tight break-words">{title}</h3>
          {subtitle && <p className="font-mono text-xs text-slate-400 break-all">{subtitle}</p>}
          {description && <p className="text-xs text-slate-600 max-w-3xl leading-relaxed pt-1">{description}</p>}

          {(info.length > 0 || infoExtra) && (
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-slate-500 pt-2">
              {info.map(({ key, icon: Icon, label, title: hint }) => (
                <div key={key} className="flex items-center gap-1.5" title={hint}>
                  <Icon className="w-3.5 h-3.5 text-slate-400" />
                  <span>{label}</span>
                </div>
              ))}
              {infoExtra}
            </div>
          )}

          {headerExtra && <div className="pt-2">{headerExtra}</div>}
        </div>

        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>

      {tabs.length > 0 && (
        <div className="space-y-4">
          {tabs.length > 1 && (
            <div role="tablist" className="flex flex-wrap items-center gap-2 border-b border-slate-100 pb-2">
              {tabs.map(({ id, label, icon: Icon, count }) => (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  aria-selected={tab?.id === id}
                  onClick={() => select(id)}
                  className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-bold transition-all cursor-pointer ${
                    tab?.id === id ? 'bg-primary text-white shadow-2xs' : 'text-slate-600 hover:text-slate-900 hover:bg-slate-50'
                  }`}
                >
                  <Icon className="w-3.5 h-3.5" />
                  <span>{count === undefined ? label : `${label} (${count})`}</span>
                </button>
              ))}
            </div>
          )}
          {banner}
          {tabs.map((t) => {
            const isCurrent = t.id === tab?.id;
            if (!isCurrent && !(t.keepMounted && opened.has(t.id))) return null;
            return (
              <div key={t.id} role="tabpanel" hidden={!isCurrent}>
                {t.render()}
              </div>
            );
          })}
        </div>
      )}

      {footer && <div className="pt-4 border-t border-slate-100 flex flex-wrap justify-end gap-3">{footer}</div>}
    </div>
  );
}

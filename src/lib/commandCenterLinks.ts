/**
 * Discover → Command Center "Create widget" handoff.
 *
 * Opens the Command Center's Widget Studio in a new tab with a starting request
 * about one asset. It is a plain browser link — no server-to-server call, no
 * token — and it carries names only, never data:
 *
 *   <cc>/?studio=new&src=<brand slug>&src_name=<brand name>&asset=<uc full name>
 *        &kind=<asset kind>&domain=<domain slug>&domain_name=<domain name>
 *        &back=<absolute Discover link>
 *
 * `src`/`src_name` come from the live branding, so the Command Center can say
 * "View in <brand>" without either app hardcoding this app's name. `domain_name`
 * lets its request say "Plant Reliability" rather than "plant-reliability"; the
 * Command Center takes up to 60 characters of plain text and otherwise falls
 * back to the slug.
 *
 * The Command Center checks every value again, fills in its first prompt and
 * waits for the person to send it; the studio then reads the asset as that
 * person, so Unity Catalog permissions decide what it can see.
 */
import { absoluteDiscoverLink, discoverSlug } from './discoverLinks';

/** Asset kinds the Command Center knows how to seed a widget from. */
export type CommandCenterAssetKind = 'metric_view' | 'table' | 'view';

// A dotted Unity Catalog name: 1–3 parts, each plain [A-Za-z0-9_-] or `backticked`
// with spaces allowed too. Command Center checks the same shape (src/studioLink.ts).
const UC_PART = '(?:[A-Za-z0-9_-]+|`[A-Za-z0-9_ -]+`)';
const UC_FULL_NAME = new RegExp(`^${UC_PART}(?:\\.${UC_PART}){0,2}$`);

export function isUcFullName(value: string): boolean {
  return UC_FULL_NAME.test(value);
}

/** The Discover asset kind → Command Center kind, or null when it isn't supported yet. */
export function commandCenterKind(assetType: string | null | undefined): CommandCenterAssetKind | null {
  const t = (assetType || '').toLowerCase().replace(/[\s-]+/g, '_');
  if (t === 'metric_view' || t === 'metric') return 'metric_view';
  if (t === 'view' || t === 'materialized_view') return 'view';
  if (t === 'table' || t === 'managed' || t === 'external' || t === 'streaming_table') return 'table';
  return null;
}

export interface CommandCenterSource {
  /** Brand short name (slugged here). */
  shortName: string;
  /** Brand display name, shown on the back link. */
  name: string;
}

export interface CommandCenterWidgetTarget {
  /** Unity Catalog full name of the asset. */
  asset: string;
  kind: CommandCenterAssetKind;
  /** Discover domain the person is browsing, if any. */
  domain?: string | null;
  /** That domain's display name, when known. */
  domainName?: string | null;
  subdomain?: string | null;
}

/**
 * The new-tab URL, or null when there's no Command Center address or the asset
 * name isn't a plain UC name (we'd rather hide the button than send junk).
 */
export function buildCommandCenterWidgetLink(
  baseUrl: string,
  source: CommandCenterSource,
  target: CommandCenterWidgetTarget,
): string | null {
  const base = (baseUrl || '').trim().replace(/\/+$/, '');
  if (!/^https?:\/\//i.test(base)) return null;
  const asset = target.asset.trim();
  if (!isUcFullName(asset)) return null;

  const params = new URLSearchParams();
  params.set('studio', 'new');
  params.set('src', discoverSlug(source.shortName || source.name));
  if (source.name) params.set('src_name', source.name.slice(0, 60));
  params.set('asset', asset);
  params.set('kind', target.kind);
  if (target.domain) params.set('domain', discoverSlug(target.domain));
  const domainName = (target.domainName || '').trim();
  if (target.domain && domainName) params.set('domain_name', domainName.slice(0, 60));
  params.set('back', absoluteDiscoverLink({ domain: target.domain, subdomain: target.subdomain, asset }));
  return `${base}/?${params.toString()}`;
}

import { LayoutGrid } from 'lucide-react';
import { useSearchParams } from 'react-router-dom';
import type { DataAsset } from '../../services/api';
import { useBrandingStore } from '../../stores/brandingStore';
import { discoverSlug, readDiscoverParams } from '../../lib/discoverLinks';
import { buildCommandCenterWidgetLink, commandCenterKind } from '../../lib/commandCenterLinks';

interface CommandCenterWidgetButtonProps {
  asset: DataAsset;
  className?: string;
  iconClassName?: string;
}

/**
 * "Create widget in Command Center": opens the Command Center's Widget Studio in
 * a new tab, seeded with this asset's name. Renders nothing unless
 * `features.command_center_widgets` is on, a Command Center address is set, and
 * the asset is a table, view or metric view with a plain UC name.
 */
export function CommandCenterWidgetButton({ asset, className = '', iconClassName = 'w-3.5 h-3.5' }: CommandCenterWidgetButtonProps) {
  const enabled = useBrandingStore((s) => !!s.features.command_center_widgets);
  const baseUrl = useBrandingStore((s) => s.commandCenterUrl);
  const brandName = useBrandingStore((s) => s.brandName);
  const brandShortName = useBrandingStore((s) => s.brandShortName);
  const [searchParams] = useSearchParams();

  if (!enabled || !baseUrl) return null;
  const kind = commandCenterKind(asset.type);
  if (!kind || !asset.catalog || !asset.schema_name || !asset.table_name) return null;

  const { domain, subdomain } = readDiscoverParams(searchParams);
  // The address holds the domain's slug; the asset knows its domains by name.
  const domainName = domain ? (asset.domains || []).find((d) => discoverSlug(d) === discoverSlug(domain)) ?? null : null;
  const href = buildCommandCenterWidgetLink(
    baseUrl,
    { shortName: brandShortName, name: brandName },
    { asset: `${asset.catalog}.${asset.schema_name}.${asset.table_name}`, kind, domain, domainName, subdomain },
  );
  if (!href) return null;

  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(e) => e.stopPropagation()}
      title="Start a Command Center widget over this data. Opens in a new tab; you review the request there before anything runs."
      className={className || 'inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline'}
    >
      <LayoutGrid className={iconClassName} />
      <span>Create widget in Command Center</span>
    </a>
  );
}

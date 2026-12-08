// Client-rendered Settings pages that other screens link to. Must match the
// group names in settings_store.py.
export const LEGACY_DASHBOARDS_GROUP = 'Legacy Dashboards';
export const TRAINING_GROUP = 'Training';
export const SERVICE_PRINCIPALS_GROUP = 'Service Principals';

/** A Settings page's name as it appears in the address: "Links & Embedded Apps" → "links-and-embedded-apps". */
export const settingsGroupSlug = (group: string) =>
  group
    .toLowerCase()
    .replace(/&/g, ' and ')
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');

// Pages that were renamed, by the old name's slug, so old links still open them.
const RENAMED_GROUPS: Record<string, string> = {
  'data-catalog': 'Discover',
};

/** Finds the page a `?group=` value names, by its slug or (as older links have it) its full name. */
export const resolveSettingsGroup = (groups: string[], param: string | null): string | undefined => {
  if (!param) return undefined;
  const want = param.trim();
  const renamed = RENAMED_GROUPS[settingsGroupSlug(want)];
  return (
    groups.find((g) => g === want)
    ?? groups.find((g) => settingsGroupSlug(g) === settingsGroupSlug(want))
    ?? (renamed ? groups.find((g) => g === renamed) : undefined)
  );
};

export const settingsGroupPath = (group: string) => `/admin/settings?group=${settingsGroupSlug(group)}`;

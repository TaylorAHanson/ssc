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

/** Finds the page a `?group=` value names, by its slug or (as older links have it) its full name. */
export const resolveSettingsGroup = (groups: string[], param: string | null): string | undefined => {
  if (!param) return undefined;
  const want = param.trim();
  return groups.find((g) => g === want) ?? groups.find((g) => settingsGroupSlug(g) === settingsGroupSlug(want));
};

export const settingsGroupPath = (group: string) => `/admin/settings?group=${settingsGroupSlug(group)}`;

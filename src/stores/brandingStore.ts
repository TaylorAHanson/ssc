import { create } from 'zustand';
import { getBranding } from '../services/api';
import type { CommunityLinksConfig, NavLayoutSection } from '../services/api';
import { errorMessage } from '../lib/errors';

/** A config-driven app in the sidebar: embedded in a frame, or opened as a link. */
export interface EmbeddedApp {
    id: string;
    title: string;
    url: string;
    icon: string;
    group: string;
    /** Id of the sidebar section `group` names; unset when it names none. */
    section?: string;
    description: string;
    /** 'link' opens `url` in a new tab instead of framing it at /embedded/<id>. */
    openAs: 'embed' | 'link';
    /** Role names allowed to see the app (the old name Platform Admin still matches). */
    allowedPersonas?: string[];
}

export interface SupportContact {
    name: string;
    email: string;
    notes: string;
}

interface BrandingState {
    brandName: string;
    brandShortName: string;
    brandLogoUrl: string;
    brandLogoPosition: 'above' | 'left';
    brandColorPrimary: string;
    brandColorSecondary: string;
    brandColorNav: string;
    brandColorInfo: string;
    brandColorAlert: string;
    brandColorWarning: string;
    brandColorSuccess: string;
    databricksWorkspaceUrl: string;
    /** Day-to-day support contact set by an admin; every field is blank until then. */
    supportContact: SupportContact;
    embeddedApps: EmbeddedApp[];
    /** Account-level Genie One, set in Admin → Settings; '' hides the sidebar link. */
    genieOneUrl: string;
    /** Whether Genie One links may pre-fill the agent's question (`links.genie_one_prefill`). */
    genieOnePrefill: boolean;
    /** Command Center base address (Admin → Settings); '' hides Create widget in Command Center. */
    commandCenterUrl: string;
    features: Record<string, boolean>;
    tools: Record<string, boolean>;
    uiTabs: Record<string, boolean>;
    /** Sidebar sections, their pages and names (Admin → Settings → Sidebar). Empty until loaded. */
    navigation: NavLayoutSection[];
    communityLinks: CommunityLinksConfig;
    workflowAuthoringLocked: boolean;
    /** True only in local/dev-flavored envs; gates the "Dev Persona Mode" toggle. */
    devFeaturesEnabled: boolean;
    /** Whether page views and browser errors are reported to the server log. */
    clientEventsEnabled: boolean;
    isLoading: boolean;
    hasLoaded: boolean;
    error: string | null;
    fetchBranding: () => Promise<void>;
}

export const useBrandingStore = create<BrandingState>((set) => ({
    brandName: 'Self Service Hub',
    brandShortName: 'Self Service Hub',
    brandLogoUrl: '',
    brandLogoPosition: 'above',
    brandColorPrimary: '#FF3621',
    brandColorSecondary: '#1B5162',
    brandColorNav: '#001E3C',
    brandColorInfo: '#1B5162',
    brandColorAlert: '#98102A',
    brandColorWarning: '#FFAB00',
    brandColorSuccess: '#00A972',
    databricksWorkspaceUrl: '',
    supportContact: { name: '', email: '', notes: '' },
    embeddedApps: [],
    genieOneUrl: '',
    genieOnePrefill: true,
    commandCenterUrl: '',
    features: {},
    tools: {},
    uiTabs: {},
    navigation: [],
    communityLinks: {},
    workflowAuthoringLocked: false,
    devFeaturesEnabled: false,
    clientEventsEnabled: false,
    isLoading: false,
    hasLoaded: false,
    error: null,
    fetchBranding: async () => {
        set({ isLoading: true, error: null });
        try {
            const branding = await getBranding();
            set({
                brandName: branding.brand_name,
                brandShortName: branding.brand_short_name || branding.brand_name,
                brandLogoUrl: branding.brand_logo_url || '',
                brandLogoPosition: branding.brand_logo_position === 'left' ? 'left' : 'above',
                brandColorPrimary: branding.brand_color_primary,
                brandColorSecondary: branding.brand_color_secondary,
                brandColorNav: branding.brand_color_nav || '#001E3C',
                brandColorInfo: branding.brand_color_info,
                brandColorAlert: branding.brand_color_alert,
                brandColorWarning: branding.brand_color_warning,
                brandColorSuccess: branding.brand_color_success,
                databricksWorkspaceUrl: branding.databricks_workspace_url || '',
                supportContact: {
                    name: branding.support_contact?.name || '',
                    email: branding.support_contact?.email || '',
                    notes: branding.support_contact?.notes || '',
                },
                embeddedApps: (branding.embedded_apps || [])
                    .filter((a) => a && a.id && a.url)
                    .map((a) => ({
                        id: a.id,
                        title: a.title || a.id,
                        url: a.url,
                        icon: a.icon || 'LayoutDashboard',
                        group: a.group || 'Data & AI',
                        ...(a.section ? { section: a.section } : {}),
                        description: a.description || '',
                        openAs: a.open_as === 'link' ? 'link' : 'embed',
                        allowedPersonas: Array.isArray(a.allowed_personas) && a.allowed_personas.length
                            ? (a.allowed_personas as string[])
                            : undefined,
                    })),
                genieOneUrl: branding.genie_one_url || '',
                genieOnePrefill: branding.genie_one_prefill !== false,
                commandCenterUrl: branding.command_center_url || '',
                features: branding.features || {},
                tools: branding.tools || {},
                uiTabs: branding.ui?.tabs || {},
                navigation: Array.isArray(branding.ui?.navigation?.sections) ? branding.ui.navigation.sections : [],
                communityLinks: branding.community_links || {},
                workflowAuthoringLocked: branding.workflow_authoring_locked ?? false,
                devFeaturesEnabled: branding.dev_features_enabled ?? false,
                clientEventsEnabled: branding.client_events_enabled ?? false,
                isLoading: false,
                hasLoaded: true,
            });

            // Apply colors to CSS variables for Tailwind and other usages
            document.documentElement.style.setProperty('--brand-primary', branding.brand_color_primary);
            document.documentElement.style.setProperty('--brand-secondary', branding.brand_color_secondary);
            if (branding.brand_color_nav) {
                document.documentElement.style.setProperty('--brand-nav', branding.brand_color_nav);
            }
            document.documentElement.style.setProperty('--brand-info', branding.brand_color_info);
            document.documentElement.style.setProperty('--brand-alert', branding.brand_color_alert);
            document.documentElement.style.setProperty('--brand-warning', branding.brand_color_warning);
            document.documentElement.style.setProperty('--brand-success', branding.brand_color_success);

            // Update title and favicon. Only set the favicon when a brand logo
            // is actually configured — with none provided we show nothing
            // rather than falling back to a bundled default logo.
            document.title = branding.brand_name;
            const favicon = document.querySelector('link[rel="icon"]');
            if (favicon && branding.brand_logo_url) {
                favicon.setAttribute('href', branding.brand_logo_url);
            }
        } catch (error) {
            set({
                error: errorMessage(error, 'Failed to fetch branding'),
                isLoading: false,
                hasLoaded: true,
            });
        }
    },
}));

/** A page's sidebar label (Admin → Settings → Sidebar), or `fallback` until branding loads. */
export function useNavLabel(pageId: string, fallback: string): string {
    return useBrandingStore((s) => {
        for (const section of s.navigation) {
            const item = section.items.find((i) => i.id === pageId);
            if (item) return item.label;
        }
        return fallback;
    });
}

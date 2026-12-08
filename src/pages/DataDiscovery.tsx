import { useState, useEffect, useMemo, useRef, useDeferredValue, useCallback, type ReactNode } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { 
  ShieldCheck, Table as TableIcon, Info, X,
  Tag, FileText, Loader2,
  BookOpen, Calendar, GitBranch, AlertCircle, ChevronDown, ChevronUp,
  Link as LinkIcon, ArrowDownToLine, ArrowUpFromLine, Lock, Columns3,
  Key, ExternalLink, Network, Activity, Sparkles,
  Users, Server, Eye, MessageSquare, Search, Flag, Pencil,
  User, Clock
} from 'lucide-react';
import { parseCatalogQuery, rankByQuery, scoreFields, type SearchFields } from '../lib/catalogSearch';
import { api, OTHER_DOMAIN } from '../services/api';
import type { DashboardSourceRef, DataAsset, DataContract, LegacyMapping, TableDetailsResponse, TableSummaryResponse } from '../services/api';
import {
  parseContractYaml,
  type OdcsAuthoritativeDefinition,
  type OdcsColumn,
  type OdcsContract,
  type OdcsCustomProperty,
  type OdcsServer,
  type OdcsSlaProperty,
  type OdcsSupportChannel,
  type OdcsTable,
  type OdcsTeamMember,
} from '../types/odcs';
import { useBrandingStore, useNavLabel } from '../stores/brandingStore';
import {
  appUrl,
  assetWorkspaceUrl,
  catalogExplorerUrl,
  dashboardUrl,
  workspaceLinkLabel,
} from '../lib/databricksLinks';
import { LineageGraph, type LineageSeedTable } from '../components/discover/LineageGraph';
import { ChatView, type ChatViewHandle } from '../components/chat/ChatView';
import { FULL_CHAT_STORAGE_KEY, moveChatMessages } from '../stores/chatSessionStore';
import {
  useDiscoveryCatalog,
  useAccessibleAssets,
  useDomainHierarchy,
  useMetricViews,
  useLegacyMappings,
  type CatalogAsset,
} from '../lib/catalogCache';
import { useViewScroll } from '../hooks/useViewScroll';
import {
  DISCOVER_PATH,
  absoluteDiscoverLink,
  buildDiscoverLink,
  matchesSlug,
  readDiscoverParams,
  withDiscoverParams,
  type DiscoverLinkTarget,
} from '../lib/discoverLinks';
import { CopyLinkButton } from '../components/discover/CopyLinkButton';
import { PinButton } from '../components/discover/PinButton';
import { CommandCenterWidgetButton } from '../components/discover/CommandCenterWidgetButton';
import { pinInputFromAsset } from '../lib/usePinnedAssets';
import { DomainStartView } from '../components/discover/DomainStartView';
import { DomainFullView } from '../components/discover/DomainFullView';
import { countDomainContent, isCatalogTable } from '../components/discover/contentKinds';
import { domainPaths, inDomain, inSubdomain } from '../lib/discoverDomains';
import { DiscoverSearchResults } from '../components/discover/DiscoverSearchResults';
import { SidePanel } from '../components/discover/SidePanel';
import { DataPreview } from '../components/discover/DataPreview';
import { DiscoverSearch } from '../components/discover/DiscoverSearch';
import { errorMessage } from '../lib/errors';
import { useCanEditMetadata } from '../lib/useCanEditMetadata';
import { objectPath } from '../components/admin/metadata/paths';
import { ReportIssueModal } from '../components/discover/ReportIssueModal';
import { ClaimAction, ClaimStatus } from '../components/discover/ClaimData';
import { useClaimOptions } from '../components/discover/useClaimOptions';
import { AssetDetailShell, type AssetDetailTab } from '../components/discover/AssetDetailShell';
import { ACTION_BUTTON_CLASS, ACTION_ICON_CLASS, PRIMARY_ACTION_CLASS } from '../components/discover/assetDetailStyles';
import { TableSummaryStrip } from '../components/discover/TableSummaryStrip';
import { ModeledInMetricViews } from '../components/discover/ModeledInMetricViews';
import { WhoCanAccess } from '../components/discover/WhoCanAccess';
import { WorkspaceItemPanel } from '../components/discover/WorkspaceItemPanel';
import { AccessGrantedBadge } from '../components/discover/AccessGrantedBadge';
import { QualitySummary, StarRating } from '../components/discover/AssetRating';
import { hasQualityInfo } from '../lib/assetRating';
import { columnBadges, useAssetAccess, useTableSummary } from '../components/discover/useTableInsights';

const INLINE_AGENT_STORAGE_KEY = 'discover_inline_agent';
// The query string of the last Discover view in this browser tab.
const LAST_VIEW_STORAGE_KEY = 'discover_last_view';

type LoadedContract = DataContract & { parsed: OdcsContract | null };

export function DataDiscovery() {
  const navigate = useNavigate();
  const location = useLocation();
  const databricksWorkspaceUrl = useBrandingStore((s) => s.databricksWorkspaceUrl);
  const pageTitle = useNavLabel('data_discovery', 'Discover');

  // Resources from cache
  const { data: domainsHierarchy, loading: hierarchyLoading } = useDomainHierarchy();
  const { data: metricViewsData, loading: metricViewsLoading } = useMetricViews();
  const { data: legacyMappings, loading: legacyLoading } = useLegacyMappings();
  // The catalog is served from a shared stale-while-revalidate cache so this
  // page renders instantly on revisit and after a prefetch from the landing.
  const { data: datasets, loading: catalogLoading } = useDiscoveryCatalog();

  // The URL is the source of truth for the selected domain / subdomain / asset
  // (see lib/discoverLinks.ts); names are resolved once the catalog has loaded.
  const [searchParams] = useSearchParams();
  const urlTarget = useMemo(() => readDiscoverParams(searchParams), [searchParams]);
  const domainData = useMemo(
    () => (urlTarget.domain ? domainsHierarchy.find((d) => matchesSlug(d.domain, urlTarget.domain!)) ?? null : null),
    [domainsHierarchy, urlTarget.domain],
  );
  const subdomainData = useMemo(
    () => (domainData && urlTarget.subdomain
      ? domainData.subdomains.find((sd) => matchesSlug(sd.name, urlTarget.subdomain!)) ?? null
      : null),
    [domainData, urlTarget.subdomain],
  );
  const selectedDomain = domainData?.domain ?? null;
  const selectedSubdomain = subdomainData?.name ?? null;
  const selectedSubdomainKey = subdomainData?.tag_key ?? null;
  // Where a metric view lives: its first domain (or the Other card) and, if it
  // has one there, its subdomain.
  const homeOf = (mv: DataAsset) => {
    const key = mv.domains[0] ?? OTHER_DOMAIN;
    const home = domainsHierarchy.find((d) => d.domain.toLowerCase() === key.toLowerCase());
    return {
      domain: home?.domain ?? null,
      subdomain: home?.subdomains.find((sd) => sd.tag_key && inSubdomain(mv, sd.tag_key))?.name ?? null,
    };
  };
  const discoveryStage: 'start' | 'full' = selectedDomain ? 'full' : 'start';
  const resolvingLink = hierarchyLoading && Boolean(urlTarget.domain);

  // Metric views open in the domain view's panel, so they need a domain to
  // land in; anything else opens in the details panel over whatever is shown.
  const selectedAsset = useMemo(() => {
    const id = urlTarget.asset;
    if (!id || metricViewsLoading || hierarchyLoading) return null;
    const mv = (metricViewsData as DataAsset[]).find((v) => v.id === id);
    if (mv && (domainData || domainsHierarchy.some((d) => inDomain(mv, d.domain)))) {
      return { kind: 'metric' as const, asset: mv };
    }
    const found = (datasets as DataAsset[]).find((d) => d.id === id) ?? mv;
    return found ? { kind: 'details' as const, asset: found } : null;
  }, [urlTarget.asset, metricViewsLoading, hierarchyLoading, metricViewsData, datasets, domainData, domainsHierarchy]);
  const selectedMetricView = selectedAsset?.kind === 'metric' ? selectedAsset.asset : null;
  // Dashboards and apps the catalog lists, so their cards can open a detail panel.
  const workspaceItemIds = useMemo(
    () => new Set((datasets as CatalogAsset[]).filter(isWorkspaceItem).map((d) => d.id)),
    [datasets],
  );
  const selectedDataset = selectedAsset?.kind === 'details' ? selectedAsset.asset : null;

  // Domain picked on the start screen before launching into it (not linkable).
  const [pickerDomain, setPickerDomain] = useState<string | null>(null);
  const [linkNotice, setLinkNotice] = useState<string | null>(null);

  // Child views often fire several selection callbacks for one click (domain,
  // then subdomain, then close panel); merge them into a single history entry.
  const pendingNav = useRef<{ target: DiscoverLinkTarget; replace: boolean; state?: unknown } | null>(null);
  const navigateTo = (patch: DiscoverLinkTarget, opts: { replace?: boolean; state?: unknown } = {}) => {
    setLinkNotice(null);
    const queued = pendingNav.current;
    if (queued) {
      Object.assign(queued.target, patch);
      queued.replace = queued.replace && Boolean(opts.replace);
      if (opts.state !== undefined) queued.state = opts.state;
      return;
    }
    pendingNav.current = { target: { ...patch }, replace: Boolean(opts.replace), state: opts.state };
    queueMicrotask(() => {
      const nav = pendingNav.current;
      pendingNav.current = null;
      if (!nav) return;
      const current = new URLSearchParams(window.location.search);
      const search = withDiscoverParams(current, { ...readDiscoverParams(current), ...nav.target }).toString();
      if (search === current.toString()) return;
      navigate({ pathname: DISCOVER_PATH, search }, { replace: nav.replace, state: nav.state });
    });
  };

  // Opening a panel pushes an entry flagged so that closing it steps back
  // instead of piling up history; a panel reached by a pasted link just clears.
  const openAsset = (id: string) => navigateTo({ asset: id }, { state: { discoverPanel: true } });
  const closeAsset = () => {
    if (!new URLSearchParams(window.location.search).get('asset')) return;
    const fromPanel = (location.state as { discoverPanel?: boolean } | null)?.discoverPanel;
    if (fromPanel && !pendingNav.current) {
      carriedQuery.current = searchTerm.trim();
      navigate(-1);
    } else navigateTo({ asset: null }, { replace: true });
  };

  // Likewise, a subdomain opened from its domain's overview is flagged so that
  // clearing it steps back, returning the overview to where it was left.
  const selectSubdomain = (subdomain: string | null) => {
    const fromOverview = (location.state as { discoverDrillIn?: boolean } | null)?.discoverDrillIn;
    if (!subdomain && fromOverview && !pendingNav.current) {
      carriedQuery.current = searchTerm.trim();
      navigate(-1);
      return;
    }
    const drillIn = Boolean(subdomain && !urlTarget.subdomain && !urlTarget.asset && !pendingNav.current);
    navigateTo({ subdomain, asset: null }, drillIn ? { state: { discoverDrillIn: true } } : {});
  };

  const handleBackToStart = () => {
    setPickerDomain(null);
    navigateTo({ domain: null, subdomain: null, asset: null });
  };

  // A bare /discovery (e.g. from the sidebar) resumes where this tab left
  // Discover: search, filters, domain and open panel. A new tab or session
  // falls back to the last domain view.
  const restoredRef = useRef(false);
  useEffect(() => {
    if (restoredRef.current) return;
    restoredRef.current = true;
    if (!window.location.search) {
      const last = sessionStorage.getItem(LAST_VIEW_STORAGE_KEY);
      if (last) {
        navigate({ pathname: DISCOVER_PATH, search: last }, { replace: true });
        return;
      }
    }
    if (urlTarget.domain || urlTarget.asset || localStorage.getItem('discover_stage') !== 'full') return;
    const domain = localStorage.getItem('discover_selected_domain');
    if (domain) {
      navigateTo({ domain, subdomain: localStorage.getItem('discover_selected_subdomain') }, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Remember the whole view (it's all in the URL) for the resume above.
  useEffect(() => {
    if (restoredRef.current) sessionStorage.setItem(LAST_VIEW_STORAGE_KEY, location.search.replace(/^\?/, ''));
  }, [location.search]);

  // Remember the current view for the resume above.
  useEffect(() => {
    if (hierarchyLoading) return;
    if (selectedDomain) {
      localStorage.setItem('discover_stage', 'full');
      localStorage.setItem('discover_selected_domain', selectedDomain);
      if (selectedSubdomain) localStorage.setItem('discover_selected_subdomain', selectedSubdomain);
      else localStorage.removeItem('discover_selected_subdomain');
    } else if (!urlTarget.domain) {
      localStorage.setItem('discover_stage', 'start');
      localStorage.removeItem('discover_selected_domain');
      localStorage.removeItem('discover_selected_subdomain');
    }
  }, [hierarchyLoading, selectedDomain, selectedSubdomain, urlTarget.domain]);

  // Once the catalog has loaded, rewrite the URL to its canonical form and fall
  // back to the nearest valid ancestor for anything the link names that we
  // can't find.
  useEffect(() => {
    if (hierarchyLoading) return;
    if (urlTarget.asset && (catalogLoading || metricViewsLoading)) return;
    const missing: string[] = [];
    if (urlTarget.domain && !domainData) missing.push(`domain “${urlTarget.domain}”`);
    else if (urlTarget.subdomain && domainData && !subdomainData) missing.push(`subdomain “${urlTarget.subdomain}”`);
    if (urlTarget.asset && !selectedAsset) missing.push(`asset “${urlTarget.asset}”`);

    const next: DiscoverLinkTarget = {
      domain: selectedDomain,
      subdomain: selectedSubdomain,
      show: urlTarget.show,
      asset: selectedAsset ? urlTarget.asset : null,
    };
    if (selectedMetricView && !domainData) {
      Object.assign(next, homeOf(selectedMetricView));
    }
    const search = withDiscoverParams(searchParams, next).toString();
    if (search !== searchParams.toString()) {
      navigate({ pathname: DISCOVER_PATH, search }, { replace: true, state: location.state });
    }
    if (missing.length) {
      setLinkNotice(`Couldn't find the ${missing.join(' or ')} from this link, so we're showing the closest match.`);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hierarchyLoading, catalogLoading, metricViewsLoading, searchParams, domainData, subdomainData, selectedAsset]);

  // The search box live-filters the catalog as the user types; its
  // "Ask the assistant" button hands the text to the inline agent instead.
  // useDeferredValue keeps typing instant while the ranking catches up.
  // The term lives in `?q=` so it survives reloads, shared links, and moving
  // between a domain and its subdomains.
  const urlQuery = searchParams.get('q') ?? '';
  const [searchTerm, setSearchTerm] = useState(urlQuery);
  const deferredSearchTerm = useDeferredValue(searchTerm);
  const effectiveSearchTerm = deferredSearchTerm;
  const lastWrittenQuery = useRef(urlQuery.trim());
  // Set before stepping back through history (closing a panel, leaving a
  // subdomain) so the older entry's `q` doesn't undo what was typed since.
  const carriedQuery = useRef<string | null>(null);
  useEffect(() => {
    const q = deferredSearchTerm.trim();
    if (q === lastWrittenQuery.current) return;
    lastWrittenQuery.current = q;
    const current = new URLSearchParams(window.location.search);
    if (q) current.set('q', q);
    else current.delete('q');
    navigate({ pathname: DISCOVER_PATH, search: current.toString() }, { replace: true, state: location.state });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [deferredSearchTerm]);
  useEffect(() => {
    const carried = carriedQuery.current;
    if (carried !== null) {
      carriedQuery.current = null;
      if (carried !== urlQuery.trim()) {
        lastWrittenQuery.current = carried;
        const current = new URLSearchParams(window.location.search);
        if (carried) current.set('q', carried);
        else current.delete('q');
        navigate({ pathname: DISCOVER_PATH, search: current.toString() }, { replace: true, state: location.state });
      }
      return;
    }
    if (urlQuery.trim() === lastWrittenQuery.current) return;
    lastWrittenQuery.current = urlQuery.trim();
    setSearchTerm(urlQuery);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.key]);
  const searchQuery = useMemo(() => parseCatalogQuery(effectiveSearchTerm), [effectiveSearchTerm]);
  const searching = Boolean(searchQuery.raw);

  // Inline agent panel. `agentQuery` holds the question that was sent; the
  // panel mounts a <ChatView> and we forward the query via its ref.
  const [agentQuery, setAgentQuery] = useState<string | null>(null);
  const chatRef = useRef<ChatViewHandle | null>(null);

  // Filters live in the URL (`?certified=1`, `?mine=1`) like the search, so
  // they survive leaving Discover, reloads and shared links.
  const showCertifiedOnly = searchParams.get('certified') === '1';
  const showAccessibleOnly = searchParams.get('mine') === '1';
  const setFilterParam = (key: 'certified' | 'mine', on: boolean) => {
    const current = new URLSearchParams(window.location.search);
    if (on) current.set(key, '1');
    else current.delete(key);
    navigate({ pathname: DISCOVER_PATH, search: current.toString() }, { replace: true, state: location.state });
  };
  const setShowCertifiedOnly = (on: boolean) => setFilterParam('certified', on);
  const setShowAccessibleOnly = (on: boolean) => setFilterParam('mine', on);

  // Real "accessible to me" data, computed server-side from Unity Catalog as
  // the user (OBO). When unavailable (e.g. local dev without a user token) we
  // hide the filter rather than guess.
  const { data: accessInfo } = useAccessibleAssets();
  const accessibleAvailable = accessInfo.available;
  const accessibleIds = useMemo(
    () => new Set(accessInfo.accessible_ids),
    [accessInfo],
  );
  // Whether the "accessible to me" scan lists this asset for the viewer. The
  // detail panels combine it with the asset's grants (useAssetAccess) to decide
  // whether to offer "Request access"; false also means "can't tell".
  const listedForYou = useCallback(
    (asset: DataAsset) => accessibleAvailable && accessibleIds.has(asset.id),
    [accessibleAvailable, accessibleIds],
  );

  // Contract details for the selected dataset (loaded lazily when modal opens for a dataset)
  const [selectedContract, setSelectedContract] = useState<LoadedContract | null>(null);
  const [contractError, setContractError] = useState<string | null>(null);
  const [isLoadingContract, setIsLoadingContract] = useState(false);

  // UC table metadata (columns/description) for non-contract tables — loaded
  // lazily when a managed/external/view asset is opened in the modal.
  const [selectedTableDetails, setSelectedTableDetails] = useState<TableDetailsResponse | null>(null);
  const [tableDetailsError, setTableDetailsError] = useState<string | null>(null);
  const [isLoadingTableDetails, setIsLoadingTableDetails] = useState(false);

  useEffect(() => {
    let mounted = true;
    async function loadContract() {
      if (!selectedDataset) {
        setSelectedContract(null);
        setContractError(null);
        return;
      }
      const isDatasetLike = selectedDataset.type === 'dataset' || selectedDataset.type === 'data_product';
      if (!isDatasetLike) {
        setSelectedContract(null);
        setContractError(null);
        return;
      }
      setIsLoadingContract(true);
      setContractError(null);
      try {
        const history = await api.getContractHistory(selectedDataset.id);
        if (!mounted) return;
        const active = history?.find(c => c.is_active) || history?.[0];
        if (!active?.yaml_content) {
          setSelectedContract(null);
          setContractError('No data contract found for this dataset.');
          return;
        }
        const parsed = parseContractYaml(active.yaml_content);
        setSelectedContract({ ...active, parsed });
      } catch (e: unknown) {
        if (mounted) setContractError(errorMessage(e, 'Failed to load data contract.'));
      } finally {
        if (mounted) setIsLoadingContract(false);
      }
    }
    loadContract();
    return () => { mounted = false; };
  }, [selectedDataset]);

  // Load Unity Catalog metadata when a plain UC table (managed/external/view)
  // is selected, so the Schema tab can show columns + descriptions.
  useEffect(() => {
    let mounted = true;
    async function loadTable() {
      if (!selectedDataset) {
        setSelectedTableDetails(null);
        setTableDetailsError(null);
        return;
      }
      const t = String(selectedDataset.type || '').toLowerCase();
      const isTable = t === 'managed' || t === 'external' || t === 'view';
      if (!isTable) {
        setSelectedTableDetails(null);
        setTableDetailsError(null);
        return;
      }
      const fqn = selectedDataset.id
        || `${selectedDataset.catalog}.${selectedDataset.schema_name}.${selectedDataset.table_name}`;
      if (!fqn || fqn.split('.').length !== 3) {
        setSelectedTableDetails(null);
        setTableDetailsError('Cannot resolve table name.');
        return;
      }
      setIsLoadingTableDetails(true);
      setTableDetailsError(null);
      try {
        const details = await api.getTableDetails(fqn);
        if (!mounted) return;
        setSelectedTableDetails(details);
        // Backend always returns 200; surface in-payload errors here.
        if (details.error_kind === 'not_found') {
          setTableDetailsError(`This table isn't visible in the connected workspace. The Discover catalog may be out of date or the table may have moved.`);
        } else if (details.error_kind === 'permission_denied') {
          setTableDetailsError(`You don't have access to ${fqn} yet, so its columns can't be shown. Request access, or ask the data owner for USE CATALOG / USE SCHEMA / SELECT.`);
        } else if (details.error_kind === 'scope_missing') {
          setTableDetailsError(`This app isn't allowed to read table details from Databricks on your behalf, so its columns can't be shown here. That says nothing about your access to the table; open it in Catalog Explorer, or ask an admin to check the app's sign-in permissions.`);
        } else if (details.error) {
          setTableDetailsError(details.error);
        }
      } catch (e) {
        if (mounted) {
          setSelectedTableDetails(null);
          setTableDetailsError(errorMessage(e, 'Failed to load table details.'));
        }
      } finally {
        if (mounted) setIsLoadingTableDetails(false);
      }
    }
    loadTable();
    return () => { mounted = false; };
  }, [selectedDataset]);

  // Forward a submitted question to the inline agent once the panel has
  // mounted and wired its imperative handle.
  useEffect(() => {
    if (!agentQuery) return;
    const id = window.setTimeout(() => chatRef.current?.submitQuery(agentQuery), 0);
    return () => window.clearTimeout(id);
  }, [agentQuery]);

  // Legacy (e.g. Tableau) dashboards per metric view: people search by the old
  // dashboard name and should land on the view that replaces it.
  const legacyByMv = useMemo(() => {
    const map = new Map<string, LegacyMapping[]>();
    for (const m of legacyMappings) map.set(m.metric_view_id, [...(map.get(m.metric_view_id) ?? []), m]);
    return map;
  }, [legacyMappings]);
  const legacyNamesMatching = useCallback(
    (mvId: string) => {
      if (!searching) return [];
      return (legacyByMv.get(mvId) ?? [])
        .filter((m) => scoreFields(searchQuery, { name: m.dashboard }) > 0)
        .map((m) => m.dashboard);
    },
    [legacyByMv, searching, searchQuery],
  );
  // Name first, then tags/domains/KPIs, description, owner, location (lib/catalogSearch.ts).
  const assetSearchFields = useCallback(
    (a: DataAsset): SearchFields => ({
      name: [a.table_name, ...(legacyByMv.get(a.id) ?? []).map((m) => m.dashboard)],
      tags: [...(a.tags ?? []), ...domainPaths(a), ...(a.subdomains ?? []), ...(a.kpis ?? []).map((k) => k.name)],
      description: a.description,
      owner: a.owner,
      location: [a.catalog, a.schema_name],
    }),
    [legacyByMv],
  );
  const rankAssets = useCallback(
    (items: DataAsset[]) => rankByQuery(items, searchQuery, assetSearchFields, (a) => a.certified),
    [searchQuery, assetSearchFields],
  );
  const pickerKindCounts = useMemo(
    () =>
      pickerDomain
        ? countDomainContent(pickerDomain, {
            metricViews: metricViewsLoading ? null : (metricViewsData as DataAsset[]),
            assets: catalogLoading ? null : datasets,
            legacyMappings: legacyLoading ? null : legacyMappings,
          })
        : undefined,
    [pickerDomain, metricViewsLoading, metricViewsData, catalogLoading, datasets, legacyLoading, legacyMappings],
  );
  const scopedLegacyMappings = useMemo(
    () =>
      legacyMappings.filter(
        (m) => selectedDomain !== null && inDomain(m, selectedDomain) && (!selectedSubdomainKey || inSubdomain(m, selectedSubdomainKey)),
      ),
    [legacyMappings, selectedDomain, selectedSubdomainKey],
  );

  const passesToggles = useCallback(
    (a: DataAsset) =>
      (!showCertifiedOnly || a.certified) &&
      (!(showAccessibleOnly && accessibleAvailable) || accessibleIds.has(a.id)),
    [showCertifiedOnly, showAccessibleOnly, accessibleAvailable, accessibleIds],
  );

  // Catalog-wide search: the landing page's results, and the "widen" hint in
  // a domain view. Any query word can match; best matches first.
  const catalogWideSearch = useMemo(() => {
    if (!searching) return null;
    return {
      metricViews: rankAssets((metricViewsData as DataAsset[]).filter(passesToggles)),
      assets: rankAssets(datasets.filter((ds) => ds.type !== 'METRIC_VIEW' && passesToggles(ds))),
    };
  }, [searching, rankAssets, metricViewsData, datasets, passesToggles]);
  // The landing page ignores any domain picked in step 1.
  const landingSearch = discoveryStage === 'start' ? catalogWideSearch : null;

  // Drill-ins only change query params, so the route never remounts and the
  // layout keeps its scroll offset: give each view its own position instead.
  const pageRef = useRef<HTMLDivElement | null>(null);
  const scrollView = urlTarget.domain
    ? buildDiscoverLink({ domain: urlTarget.domain, subdomain: urlTarget.subdomain })
    : landingSearch
      ? 'search'
      : `start:${pickerDomain ?? ''}`;
  useViewScroll(scrollView, pageRef);

  const inSelectedScope = useCallback(
    (a: { domains?: string[]; subdomains?: string[] }) =>
      (!selectedDomain || inDomain(a, selectedDomain)) && (!selectedSubdomainKey || inSubdomain(a, selectedSubdomainKey)),
    [selectedDomain, selectedSubdomainKey],
  );

  // Metric views in this domain/subdomain before the search; their lineage
  // feeds the dashboards and apps lists below.
  const scopedMetricViews = useMemo(
    () => (metricViewsData as DataAsset[]).filter((mv) => inSelectedScope(mv) && passesToggles(mv)),
    [metricViewsData, inSelectedScope, passesToggles],
  );
  const filteredMetricViews = useMemo(() => rankAssets(scopedMetricViews), [rankAssets, scopedMetricViews]);

  // Governed Lakehouse tables and views in this domain/subdomain (excluding metric views)
  const subdomainTables = useMemo(
    () => rankAssets(datasets.filter((ds) => isCatalogTable(ds) && inSelectedScope(ds) && passesToggles(ds))),
    [datasets, rankAssets, inSelectedScope, passesToggles],
  );

  const { dashboardsList, appsList, consumingSolutions } = useMemo(() => {
    const dList: Array<{
      id: string;
      name: string;
      type: string;
      description: string;
      views?: number;
      updated_at?: string;
      url?: string | null;
      workspace_name?: string | null;
      built_on?: DashboardSourceRef[];
    }> = [];
    const aList: Array<{
      id: string;
      name: string;
      type: string;
      description: string;
      views?: number;
      updated_at?: string;
      url?: string | null;
      thumbnail_url?: string | null;
      owner?: string | null;
    }> = [];

    // Harvest from datasets: workspace dashboards and apps in the selected
    // domain by their own tags; the lineage of its metric views adds more below.
    // `builtOn` records which metric views each one uses, so searching for a
    // metric view also finds what's built on it.
    const builtOn = new Map<string, string[]>();
    // The same, as chips for a dashboard's card: the sync's lineage plus the metric views seen here.
    const builtOnRefs = new Map<string, DashboardSourceRef[]>();
    const addRefs = (id: string, refs: DashboardSourceRef[]) => {
      const cur = builtOnRefs.get(id) ?? [];
      builtOnRefs.set(id, [...cur, ...refs.filter((r) => !cur.some((c) => c.id === r.id))]);
    };
    const noteBuiltOn = (id: string, mv: DataAsset) => {
      builtOn.set(id, [...(builtOn.get(id) ?? []), mv.table_name]);
      addRefs(id, [{ id: mv.id, name: mv.table_name, type: 'metric_view' }]);
    };
    for (const ds of datasets) {
      if (ds.type === 'dashboard') {
        if (inSelectedScope(ds)) {
          dList.push({
            id: ds.id,
            name: ds.table_name,
            type: 'dashboard',
            description: ds.description || 'Dashboard',
            updated_at: ds.updated_at ?? undefined,
            url: dashboardUrl(databricksWorkspaceUrl, ds.id),
          });
          addRefs(ds.id, ds.built_on ?? []);
        }
      } else if (ds.type === 'app') {
        if (inSelectedScope(ds)) {
          aList.push({
            id: ds.id,
            name: ds.table_name,
            type: 'app',
            description: ds.description || '',
            updated_at: ds.updated_at ?? undefined,
            // The running app, not its settings page; fall back to the workspace page.
            url: ds.url || appUrl(databricksWorkspaceUrl, ds.id),
            thumbnail_url: ds.thumbnail_url ?? null,
            owner: ds.owner,
          });
        }
      }
    }

    // Harvest from metric views downstream_dashboards. Dashboards dedupe by id:
    // ones whose name couldn't be read share a fallback title.
    const seenD = new Set(dList.map((d) => d.id));
    const seenA = new Set(aList.map((a) => a.name));

    for (const mv of scopedMetricViews) {
      if (Array.isArray(mv.downstream_dashboards)) {
        for (const d of mv.downstream_dashboards as Array<{
          id?: string;
          name?: string;
          type?: string;
          description?: string;
          views?: number;
          updated_at?: string;
          url?: string | null;
          workspace_name?: string | null;
        }>) {
          if (!d || !d.name) continue;
          const isApp = d.type === 'app';
          const dashKey = d.id || d.name;
          noteBuiltOn(isApp ? d.id || d.name : dashKey, mv);
          if (isApp && !seenA.has(d.name)) {
            seenA.add(d.name);
            aList.push({
              id: d.id || d.name,
              name: d.name,
              type: 'app',
              description: d.description || `App using ${mv.table_name}`,
              views: d.views,
              updated_at: d.updated_at,
              url: d.url,
            });
          } else if (!isApp && !seenD.has(dashKey)) {
            seenD.add(dashKey);
            dList.push({
              id: dashKey,
              name: d.name,
              type: 'dashboard',
              description: d.description || `Downstream analytical view built on ${mv.table_name}`,
              views: d.views,
              updated_at: d.updated_at,
              url: d.url,
              workspace_name: d.workspace_name,
            });
          }
        }
      }
    }

    for (const d of dList) {
      const refs = builtOnRefs.get(d.id);
      // Metric views first, then tables.
      if (refs?.length) d.built_on = [...refs].sort((a, b) => Number(a.type !== 'metric_view') - Number(b.type !== 'metric_view'));
    }

    const fieldsOf = (item: { id: string; name: string; description: string }): SearchFields => ({
      name: item.name,
      tags: builtOn.get(item.id),
      description: item.description,
    });
    const dashboards = rankByQuery(dList, searchQuery, fieldsOf);
    const apps = rankByQuery(aList, searchQuery, fieldsOf);
    return {
      dashboardsList: dashboards,
      appsList: apps,
      consumingSolutions: [...dashboards, ...apps],
    };
  }, [datasets, scopedMetricViews, inSelectedScope, searchQuery, databricksWorkspaceUrl]);

  // A domain or subdomain search that finds little here may find more across
  // the whole catalog; offer to widen rather than leave an empty page.
  const widenSearch = useMemo(() => {
    if (!searching || discoveryStage !== 'full' || !catalogWideSearch) return null;
    const here = filteredMetricViews.length + subdomainTables.length;
    const everywhere = catalogWideSearch.metricViews.length
      + catalogWideSearch.assets.filter((a) => isCatalogTable(a)).length;
    if (here >= 3 || everywhere <= here) return null;
    return { here, elsewhere: everywhere - here };
  }, [searching, discoveryStage, catalogWideSearch, filteredMetricViews, subdomainTables]);

  // What the in-page assistant is told the user has open, read at each send.
  const pageContext = () => {
    const open = selectedMetricView ?? selectedDataset;
    const openName = open
      ? [open.catalog, open.schema_name, open.table_name].filter(Boolean).join('.') || open.id
      : '';
    const ctx: Record<string, string> = { page: 'Discover' };
    if (selectedDomain) ctx.domain = selectedDomain;
    if (selectedSubdomain) ctx.subdomain = selectedSubdomain;
    if (searchTerm.trim()) ctx.search = searchTerm.trim();
    if (openName) ctx.asset = openName;
    if (open?.type) ctx.asset_type = String(open.type);
    return { page_context: ctx };
  };

  const openInFullChat = () => {
    setAgentQuery(null);
    moveChatMessages(INLINE_AGENT_STORAGE_KEY, FULL_CHAT_STORAGE_KEY);
    navigate('/');
  };

  const submitAgentQuery = (q: string) => {
    const trimmed = q.trim();
    if (!trimmed) return;
    // Re-submitting the same text won't retrigger the mount effect, so push
    // directly through the ref when the panel is already open.
    if (agentQuery === trimmed) {
      chatRef.current?.submitQuery(trimmed);
    } else {
      setAgentQuery(trimmed);
    }
  };

  const handleRequestAccess = async (dataset: DataAsset) => {
    if (dataset.type === 'dataset') {
      try {
        // Fetch the data contract to get the list of tables/views
        const contracts = await api.getContractHistory(dataset.id);
        if (contracts && contracts.length > 0) {
          const activeContract = contracts.find(c => c.is_active) || contracts[0];
          const parsed = parseContractYaml(activeContract.yaml_content);
          
          if (parsed && parsed.schema && parsed.servers && parsed.servers.length > 0) {
            const server = parsed.servers[0];
            const assetsList = parsed.schema.map((s) => `${server.catalog}.${server.schema}.${s.physicalName || s.name}`);
            
            navigate('/', { 
              state: { 
                autoQuery: `I need access to the following assets in the ${dataset.table_name} dataset:\n${assetsList.join('\n')}` 
              } 
            });
            return;
          }
        }
      } catch (error) {
        console.error("Failed to parse data contract for dataset:", error);
      }
      
      // Fallback if we couldn't parse the contract
      navigate('/', { 
        state: { 
          autoQuery: `I need access to all tables and views in the ${dataset.table_name} dataset.` 
        } 
      });
    } else {
      navigate('/', { 
        state: { 
          autoQuery: `I need access to the ${dataset.catalog}.${dataset.schema_name}.${dataset.table_name} ${dataset.type}.` 
        } 
      });
    }
  };

  const canRequestAccess = (type: string) => {
    if (!type) return false;
    const t = type.toLowerCase();
    return t === 'managed' || t === 'external' || t === 'view' || t === 'dataset';
  };

  return (
    <div ref={pageRef} className="space-y-6 pb-20">
      {/* Page header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 pb-1">
        <div>
          <h1 className="text-3xl font-bold text-gray-900 mb-1">{pageTitle}</h1>
          <p className="text-gray-600 text-sm">
            Browse business domains, discover metric views, and explore data lineage.
          </p>
        </div>
      </div>

      {linkNotice && (
        <div role="status" className="flex items-start gap-2 text-sm text-amber-800 bg-amber-50 border border-amber-100 rounded-lg p-3">
          <AlertCircle className="w-4 h-4 mt-0.5 shrink-0 text-amber-600" />
          <span className="flex-1">{linkNotice}</span>
          <button
            type="button"
            onClick={() => setLinkNotice(null)}
            className="p-0.5 rounded text-amber-600 hover:text-amber-800 transition-colors cursor-pointer"
            title="Dismiss"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {discoveryStage === 'start' && !resolvingLink && (
        <div className="max-w-3xl mx-auto w-full pt-2">
          <DiscoverSearch
            variant="hero"
            value={searchTerm}
            onChange={setSearchTerm}
            onSubmitAgentQuery={submitAgentQuery}
            placeholder="Search metric views, tables, dashboards…"
          />
        </div>
      )}

      {/* Inline agent panel — answers questions without leaving the page. */}
      {agentQuery && (
        <div className="bg-white rounded-2xl border border-primary/20 shadow-sm overflow-hidden animate-in fade-in slide-in-from-top-2 duration-300">
          <div className="flex items-center justify-between px-4 py-3 border-b border-gray-100 bg-primary/5">
            <div className="flex items-center gap-2 text-sm font-semibold text-gray-800">
              <Sparkles className="w-4 h-4 text-primary" /> Assistant
              <span className="font-normal text-gray-500">· knows what you have open on this page</span>
            </div>
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={openInFullChat}
                className="inline-flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-gray-600 hover:text-gray-900 hover:bg-gray-100 transition-colors cursor-pointer"
                title="Continue this conversation in the full chat"
              >
                <MessageSquare className="w-3.5 h-3.5" /> Open in full chat
              </button>
              <button
                type="button"
                onClick={() => setAgentQuery(null)}
                className="p-1.5 rounded-lg text-gray-400 hover:text-gray-600 hover:bg-gray-100 transition-colors cursor-pointer"
                title="Close the assistant"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          </div>
          <div className="h-[440px] p-4">
            <ChatView
              ref={chatRef}
              storageKey={INLINE_AGENT_STORAGE_KEY}
              placeholder="Ask about what's on this page..."
              onRoute={(route) => navigate(route.path)}
              extraContext={pageContext}
            />
          </div>
        </div>
      )}

      {/* Main Content Body */}
      <div className="space-y-8 animate-in fade-in duration-300">
        {resolvingLink ? (
          <div className="flex items-center justify-center gap-2 py-16 text-sm text-gray-500">
            <Loader2 className="w-4 h-4 animate-spin" /> Loading catalog…
          </div>
        ) : discoveryStage === 'start' && landingSearch ? (
          <DiscoverSearchResults
            term={effectiveSearchTerm.trim()}
            metricViews={landingSearch.metricViews}
            assets={landingSearch.assets}
            workspaceUrl={databricksWorkspaceUrl}
            selectedAssetId={selectedDataset?.id ?? null}
            onOpenMetricView={(mv) => {
              setSearchTerm('');
              navigateTo({ ...homeOf(mv), asset: mv.id });
            }}
            onOpenAsset={(asset) => openAsset(asset.id)}
            onClear={() => setSearchTerm('')}
            replacesFor={legacyNamesMatching}
            showCertifiedOnly={showCertifiedOnly}
            onToggleCertifiedOnly={() => setShowCertifiedOnly(!showCertifiedOnly)}
          />
        ) : discoveryStage === 'start' ? (
          <DomainStartView
            domains={domainsHierarchy}
            selectedDomain={pickerDomain}
            onSelectDomain={setPickerDomain}
            selectedSubdomain={null}
            onSelectSubdomain={() => {}}
            onLaunchFullMode={(dom, subdom, show) => navigateTo({ domain: dom, subdomain: subdom ?? null, show: show ?? null, asset: null })}
            kindCounts={pickerKindCounts}
            onOpenAsset={openAsset}
          />
        ) : (
          <>
          {widenSearch && (
            <div role="status" className="flex flex-wrap items-center gap-2 text-sm text-slate-700 bg-slate-50 border border-slate-200 rounded-xl px-4 py-2.5">
              <Search className="w-4 h-4 text-slate-500 shrink-0" />
              <span className="flex-1 min-w-[12rem]">
                {widenSearch.here === 0
                  ? `Nothing in ${selectedSubdomain || selectedDomain} matches “${effectiveSearchTerm.trim()}”`
                  : `Only ${widenSearch.here} in ${selectedSubdomain || selectedDomain} match “${effectiveSearchTerm.trim()}”`}
                {`, but ${widenSearch.elsewhere} more ${widenSearch.elsewhere === 1 ? 'does' : 'do'} elsewhere in the catalog.`}
              </span>
              <button
                type="button"
                onClick={handleBackToStart}
                className="px-3 py-1.5 rounded-lg text-xs font-semibold text-primary bg-white border border-primary/30 hover:bg-primary/5 transition-colors cursor-pointer"
              >
                Search the whole catalog
              </button>
            </div>
          )}
          <DomainFullView
            domain={selectedDomain ?? ''}
            domainsHierarchy={domainsHierarchy}
            onSelectDomain={(d) => navigateTo({ domain: d, subdomain: null, asset: null })}
            subdomain={selectedSubdomain}
            onSelectSubdomain={selectSubdomain}
            onBackToStart={handleBackToStart}
            viewLink={absoluteDiscoverLink({ domain: selectedDomain, subdomain: selectedSubdomain })}
            assetLink={(asset) => absoluteDiscoverLink({ domain: selectedDomain, subdomain: selectedSubdomain, asset: asset.id })}
            metricViews={filteredMetricViews}
            tables={subdomainTables}
            dashboards={dashboardsList}
            apps={appsList}
            consumingSolutions={consumingSolutions}
            showCertifiedOnly={showCertifiedOnly}
            onToggleCertifiedOnly={() => setShowCertifiedOnly(!showCertifiedOnly)}
            accessibleAvailable={accessibleAvailable}
            showAccessibleOnly={showAccessibleOnly}
            onToggleAccessibleOnly={() => setShowAccessibleOnly(!showAccessibleOnly)}
            selectedMetricView={selectedMetricView}
            onSelectMetricView={(mv) => (mv ? openAsset(mv.id) : closeAsset())}
            onSelectTable={(tbl) => openAsset(tbl.id)}
            onOpenAssetById={openAsset}
            hasDetails={(id) => workspaceItemIds.has(id)}
            selectedTableId={selectedDataset?.id ?? null}
            onRequestAccess={handleRequestAccess}
            listedForYou={listedForYou}
            workspaceUrl={databricksWorkspaceUrl}
            searchTerm={searchTerm}
            onSearchChange={setSearchTerm}
            onSubmitAgentQuery={submitAgentQuery}
            legacyMappings={scopedLegacyMappings}
            linkedKinds={urlTarget.show}
            onClearLinkedKinds={() => navigateTo({ show: null }, { replace: true })}
            replacesFor={legacyNamesMatching}
            onOpenMetricViewById={(id) => {
              if ((metricViewsData as DataAsset[]).some((v) => v.id === id)) openAsset(id);
            }}
          />
          </>
        )}

      </div>

      {/* Dashboards and apps: their own panel in the shared layout. */}
      {selectedDataset && isWorkspaceItem(selectedDataset) && (
        <SidePanel label={`${selectedDataset.table_name} details`} onClose={closeAsset}>
          <WorkspaceItemPanel
            asset={selectedDataset}
            workspaceUrl={databricksWorkspaceUrl}
            shareLink={absoluteDiscoverLink({ domain: selectedDomain, subdomain: selectedSubdomain, asset: selectedDataset.id })}
            onClose={closeAsset}
            onOpenAsset={openAsset}
          />
        </SidePanel>
      )}

      {/* Full Details Modal */}
      {selectedDataset && !isWorkspaceItem(selectedDataset) && (
        <DetailsModal
          asset={selectedDataset}
          contract={selectedContract}
          isLoadingContract={isLoadingContract}
          contractError={contractError}
          tableDetails={selectedTableDetails}
          isLoadingTableDetails={isLoadingTableDetails}
          tableDetailsError={tableDetailsError}
          workspaceUrl={databricksWorkspaceUrl}
          shareLink={absoluteDiscoverLink({ domain: selectedDomain, subdomain: selectedSubdomain, asset: selectedDataset.id })}
          onClose={closeAsset}
          canRequestAccess={canRequestAccess(selectedDataset.type)}
          listedForYou={listedForYou(selectedDataset)}
          onRequestAccess={() => handleRequestAccess(selectedDataset)}
          onOpenAsset={openAsset}
        />
      )}
    </div>
  );
}

interface DetailsModalProps {
  asset: CatalogAsset;
  contract: LoadedContract | null;
  isLoadingContract: boolean;
  contractError: string | null;
  tableDetails: TableDetailsResponse | null;
  isLoadingTableDetails: boolean;
  tableDetailsError: string | null;
  workspaceUrl: string;
  shareLink: string;
  onClose: () => void;
  canRequestAccess: boolean;
  /** The "accessible to me" scan lists this asset for the viewer (see useAssetAccess). */
  listedForYou: boolean;
  onRequestAccess: () => void;
  /** Open another catalog asset (e.g. a metric view built on this table) in Discover. */
  onOpenAsset?: (id: string) => void;
}

function DetailsModal({
  asset,
  contract,
  isLoadingContract,
  contractError,
  tableDetails,
  isLoadingTableDetails,
  tableDetailsError,
  workspaceUrl,
  shareLink,
  onClose,
  canRequestAccess: canRequestForType,
  listedForYou,
  onRequestAccess,
  onOpenAsset,
}: DetailsModalProps) {
  const isDataset = asset.type === 'dataset' || asset.type === 'data_product';
  const isTableLike = ['managed', 'external', 'view'].includes(String(asset.type).toLowerCase());
  const isMetricView = String(asset.type).toLowerCase() === 'metric_view';
  // "Edit" on the description and tags opens this object in the Metadata Manager, where they are changed.
  const canEditMetadata = useCanEditMetadata();
  const metadataEditPath = canEditMetadata && (isTableLike || isMetricView) && asset.catalog && asset.schema_name && asset.table_name
    ? objectPath(`${asset.catalog}.${asset.schema_name}.${asset.table_name}`)
    : null;
  const editLink = metadataEditPath ? (
    <Link
      to={metadataEditPath}
      className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline"
      title="Edit in the Metadata Manager"
    >
      <Pencil className="w-3 h-3" /> Edit
    </Link>
  ) : null;
  // Problems can be reported on anything the catalog stores (not on live-read dashboards or apps).
  const canReportIssue = isTableLike || isMetricView || isDataset;
  const [reportOpen, setReportOpen] = useState(false);
  // Day-to-day support contact an admin set under Settings; shown on every asset.
  const supportContact = useBrandingStore((s) => s.supportContact);
  const hasSupportContact = Boolean(supportContact.name || supportContact.email || supportContact.notes);

  // Helpers for derived contract info (safe when contract is null)
  const parsed = contract?.parsed || null;
  const purpose = parsed?.description?.purpose;
  const limitations = parsed?.description?.limitations;
  const usage = parsed?.description?.usage;
  const servers: OdcsServer[] = parsed && Array.isArray(parsed.servers) ? parsed.servers : [];
  const schema = useMemo<OdcsTable[]>(
    () => (parsed && Array.isArray(parsed.schema) ? parsed.schema : []),
    [parsed],
  );
  const team: OdcsTeamMember[] = parsed && Array.isArray(parsed.team) ? parsed.team : [];
  const slaProperties: OdcsSlaProperty[] = parsed && Array.isArray(parsed.slaProperties) ? parsed.slaProperties : [];
  const support: OdcsSupportChannel[] = parsed && Array.isArray(parsed.support) ? parsed.support : [];
  const authoritativeDefinitions: OdcsAuthoritativeDefinition[] = parsed && Array.isArray(parsed.authoritativeDefinitions)
    ? parsed.authoritativeDefinitions
    : [];

  // Type display string
  const displayType = isDataset
    ? (parsed?.kind === 'DataContract' ? 'Data Product' : 'Dataset')
    : asset.type;

  // Aggregate dataset-wide classification from any table customProperty (e.g., "u-nnpi", "PII")
  const datasetClassifications = Array.from(new Set(
    schema.flatMap((tbl) => {
      const cps = Array.isArray(tbl?.customProperties) ? tbl.customProperties : [];
      return cps
        .filter((cp) => /classification/i.test(String(cp?.property || '')))
        .map((cp) => String(cp?.value || '').trim())
        .filter(Boolean);
    })
  ));

  // Catalog Explorer / workspace deep links.
  // For datasets, prefer the schema declared by the contract's first server.
  const primaryServer = servers[0] || null;
  const datasetSchemaHref = primaryServer
    ? catalogExplorerUrl(workspaceUrl, primaryServer.catalog, primaryServer.schema)
    : null;
  const directAssetHref = assetWorkspaceUrl(workspaceUrl, asset);
  // What we link to from the header chip / footer button.
  const headerHref = isDataset ? datasetSchemaHref : directAssetHref;
  const headerLinkLabel = isDataset
    ? 'Open Schema in Catalog Explorer'
    : workspaceLinkLabel(asset.type);

  // Build seed tables for the Lineage tab.
  const lineageSeeds: LineageSeedTable[] = useMemo(() => {
    if (isDataset && primaryServer && schema.length > 0) {
      return schema.map((tbl) => {
        const physical = tbl.physicalName || tbl.name;
        const fqn = `${primaryServer.catalog}.${primaryServer.schema}.${physical}`;
        const cps = Array.isArray(tbl.customProperties) ? tbl.customProperties : [];
        const getCp = (key: string) => cps.find((p) => String(p?.property || '').toLowerCase() === key)?.value;
        const ups = getCp('upstream_tables');
        const downs = getCp('downstream_tables');
        const classification = getCp('classification');
        return {
          fqn,
          displayName: physical,
          classification: typeof classification === 'string' ? classification || null : null,
          upstreams: Array.isArray(ups) ? ups : undefined,
          downstreams: Array.isArray(downs) ? downs : undefined,
        } satisfies LineageSeedTable;
      });
    }
    if (isTableLike && asset.catalog && asset.schema_name && asset.table_name) {
      return [
        {
          fqn: `${asset.catalog}.${asset.schema_name}.${asset.table_name}`,
          displayName: asset.table_name,
        },
      ];
    }
    return [];
  }, [isDataset, isTableLike, primaryServer, schema, asset.catalog, asset.schema_name, asset.table_name]);
  const hasLineage = lineageSeeds.length > 0;
  // Schema tab: from contract YAML (datasets) OR live UC columns (plain tables).
  // For UC tables we render the tab as soon as we know the asset is a table —
  // the actual content shows a loader/error/empty state if needed.
  const tableColumns = tableDetails?.columns ?? [];
  const hasSchema = (isDataset && schema.length > 0)
    || (isTableLike && (tableColumns.length > 0 || isLoadingTableDetails || !!tableDetailsError));
  const schemaTabCount = isDataset ? schema.length : tableColumns.length;
  const hasQuality = (slaProperties.length > 0 || asset.sla) || hasQualityInfo(asset.rating, asset.data_quality);
  const hasTeam = (isDataset && (team.length > 0 || support.length > 0 || authoritativeDefinitions.length > 0))
    || hasSupportContact;
  // Data preview tab: sample rows of a UC table/view, queried as the user only once the tab is opened.
  const previewFqn = isTableLike && asset.catalog && asset.schema_name && asset.table_name
    ? `${asset.catalog}.${asset.schema_name}.${asset.table_name}`
    : null;
  const previewTypes = useMemo(
    () => Object.fromEntries((tableDetails?.columns ?? []).map((c) => [c.name, c.type])),
    [tableDetails],
  );

  const tableFqn = previewFqn;
  // Read as the user: size, when the data last changed, keys and column tags (cached per table).
  const { data: tableSummary } = useTableSummary(tableFqn);
  const claim = useClaimOptions(asset.id);
  const liveTags = tableDetails?.tags;
  const displayTags: string[] = liveTags && Object.keys(liveTags).length > 0
    ? Object.entries(liveTags).map(([k, v]) => (v ? `${k}=${v}` : k))
    : (asset.tags ?? []);
  // One verdict for both the "Request access" button and the "Who can access" tab.
  const access = useAssetAccess(tableFqn, listedForYou);
  const hasAccess = access.hasAccess;
  // Held back while the grants load, so someone who has access isn't offered it first.
  const canRequestAccess = canRequestForType && !hasAccess && !access.loading;

  type TabId = 'overview' | 'schema' | 'preview' | 'lineage' | 'access' | 'quality' | 'team';
  const [activeTab, setActiveTab] = useState<TabId>('overview');
  const tabs: AssetDetailTab[] = [
    {
      id: 'overview',
      label: 'Overview',
      icon: BookOpen,
      render: () => (
        <div className="space-y-6">
          {/* Description */}
          <section>
            <SectionHeading icon={<BookOpen className="w-4 h-4" />} title="Description" action={editLink} />
            {(purpose || limitations || usage) ? (
              <div className="space-y-3">
                {purpose && (
                  <div className="bg-gray-50 p-4 rounded-lg border border-gray-100">
                    <div className="text-[11px] font-semibold uppercase tracking-wider text-gray-500 mb-1">Purpose</div>
                    <p className="text-sm text-gray-700 leading-relaxed">{purpose}</p>
                  </div>
                )}
                {usage && (
                  <div className="bg-gray-50 p-4 rounded-lg border border-gray-100">
                    <div className="text-[11px] font-semibold uppercase tracking-wider text-gray-500 mb-1">Usage</div>
                    <p className="text-sm text-gray-700 leading-relaxed">{usage}</p>
                  </div>
                )}
                {limitations && (
                  <div className="bg-amber-50 p-4 rounded-lg border border-amber-100">
                    <div className="text-[11px] font-semibold uppercase tracking-wider text-amber-700 mb-1">Limitations</div>
                    <p className="text-sm text-amber-900 leading-relaxed">{limitations}</p>
                  </div>
                )}
              </div>
            ) : (
              <p className="text-sm text-gray-600 leading-relaxed bg-gray-50 p-4 rounded-lg border border-gray-100">
                {asset.description || 'No description provided.'}
              </p>
            )}
          </section>

          {/* Governance */}
          <section>
            <SectionHeading icon={<ShieldCheck className="w-4 h-4" />} title="Governance" />
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <MetaRow label="Domain" value={parsed?.domain || domainPaths(asset).join(', ') || null} />
              <MetaRow label="Owner" value={asset.owner} />
              <MetaRow label="Type">
                <span className="text-sm font-medium text-gray-900 bg-gray-100 px-2 py-0.5 rounded capitalize">{displayType}</span>
              </MetaRow>
              {datasetClassifications.length > 0 && (
                <MetaRow label="Classification">
                  <div className="flex flex-wrap gap-1 justify-end">
                    {datasetClassifications.map((c) => (
                      <span key={c} className="inline-flex items-center px-2 py-0.5 rounded text-[11px] font-semibold bg-rose-50 text-rose-700 border border-rose-100 uppercase">
                        <Lock className="w-3 h-3 mr-1" /> {c}
                      </span>
                    ))}
                  </div>
                </MetaRow>
              )}
              {parsed?.id && <MetaRow label="Contract ID" value={parsed.id} mono />}
              {asset.last_synced_at && <MetaRow label="Last Synced" value={formatDate(asset.last_synced_at)} />}
              {asset.created_at && <MetaRow label="Created" value={formatDate(asset.created_at)} />}
            </div>
          </section>

          {/* Servers (datasets only) */}
          {isDataset && servers.length > 0 && (
            <section>
              <SectionHeading icon={<Server className="w-4 h-4" />} title="Servers" count={servers.length} />
              <div className="space-y-2">
                {servers.map((s, i) => {
                  const serverHref = catalogExplorerUrl(workspaceUrl, s.catalog, s.schema);
                  return (
                    <div key={s.id || i} className="border border-gray-200 rounded-lg p-3 bg-white">
                      <div className="flex flex-wrap items-center justify-between gap-2 mb-1">
                        <div className="flex flex-wrap items-center gap-2 min-w-0">
                          <span className="text-sm font-semibold text-gray-900 capitalize truncate">{s.id || s.environment || `Server ${i + 1}`}</span>
                          {s.type && (
                            <span className="px-2 py-0.5 rounded text-[11px] font-medium bg-blue-50 text-blue-700 border border-blue-100">
                              {s.type}
                            </span>
                          )}
                        </div>
                        {serverHref && (
                          <a
                            href={serverHref}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 text-[11px] font-medium text-primary hover:underline shrink-0"
                            title="Open schema in Catalog Explorer"
                          >
                            <ExternalLink className="w-3 h-3" /> Open
                          </a>
                        )}
                      </div>
                      <div className="font-mono text-xs text-gray-600 truncate" title={`${s.catalog || ''}.${s.schema || ''}`}>
                        {[s.catalog, s.schema].filter(Boolean).join('.') || s.host || '—'}
                      </div>
                      {s.host && <div className="text-[11px] text-gray-400 mt-0.5">{s.host}</div>}
                    </div>
                  );
                })}
              </div>
            </section>
          )}

          {/* Tags: live from Unity Catalog once loaded, else what the catalog sync cached. */}
          {(displayTags.length > 0 || editLink) && (
            <section>
              <SectionHeading icon={<Tag className="w-4 h-4" />} title="Tags" count={displayTags.length || undefined} action={editLink} />
              <div className="flex flex-wrap gap-2">
                {displayTags.length === 0 && <p className="text-sm text-gray-500">No tags yet.</p>}
                {displayTags.map((tag) => (
                  <span key={tag} className="inline-flex items-center px-2.5 py-1 rounded-md text-xs font-medium bg-blue-50 text-blue-700 border border-blue-100 font-mono">
                    {tag}
                  </span>
                ))}
              </div>
            </section>
          )}

          {/* Empty-state hint for sparse table-likes */}
          {isTableLike && !asset.description && (!asset.tags || asset.tags.length === 0) && !asset.data_quality && (
            <div className="bg-gray-50 border border-gray-200 border-dashed rounded-lg p-4 text-center">
              <p className="text-sm text-gray-500">No additional metadata available for this {String(asset.type).toLowerCase()}.</p>
            </div>
          )}
        </div>
      ),
    },
    ...(hasSchema
      ? [{
          id: 'schema',
          label: isDataset ? 'Schema' : 'Columns',
          icon: TableIcon,
          ...(schemaTabCount > 0 ? { count: schemaTabCount } : {}),
          render: () => (
            <div className="space-y-6">
            {/* Dataset (contract YAML) view */}
            {isDataset && schema.length > 0 && (
              <section>
                <SectionHeading
                  icon={<TableIcon className="w-4 h-4" />}
                  title="Tables & Columns"
                  count={schema.length}
                />
                <p className="text-xs text-gray-500 mb-3">
                  Click a table to see its columns, access groups, and tags. View the data flow visually in the Lineage tab.
                </p>
                <div className="space-y-2">
                  {schema.map((tbl, i) => (
                    <SchemaTableEntry
                      key={tbl.id || i}
                      tbl={tbl}
                      expandedByDefault={schema.length === 1}
                      workspaceUrl={workspaceUrl}
                      catalog={primaryServer?.catalog}
                      schema={primaryServer?.schema}
                    />
                  ))}
                </div>
              </section>
            )}

            {/* UC table (live columns) view */}
            {!isDataset && isTableLike && (
              <section>
                <SectionHeading
                  icon={<Columns3 className="w-4 h-4" />}
                  title="Columns"
                  {...(tableColumns.length > 0 ? { count: tableColumns.length } : {})}
                />
                {isLoadingTableDetails && (
                  <div className="flex items-center gap-2 text-sm text-gray-500 bg-gray-50 border border-gray-100 rounded-lg p-4">
                    <Loader2 className="w-4 h-4 animate-spin" /> Loading table schema…
                  </div>
                )}
                {!isLoadingTableDetails && tableDetailsError && (
                  <div className="flex items-start gap-2 text-sm text-amber-800 bg-amber-50 border border-amber-100 rounded-lg p-3">
                    <AlertCircle className="w-4 h-4 mt-0.5 shrink-0 text-amber-600" />
                    <span>{tableDetailsError}</span>
                  </div>
                )}
                {!isLoadingTableDetails && !tableDetailsError && tableColumns.length === 0 && (
                  <div className="bg-gray-50 border border-gray-200 border-dashed rounded-lg p-4 text-center">
                    <p className="text-sm text-gray-500">No columns reported for this table.</p>
                  </div>
                )}
                {tableColumns.length > 0 && (
                  <div className="rounded-md border border-gray-200 overflow-hidden">
                    <div className="bg-gray-50 px-3 py-2 border-b border-gray-200 text-[11px] font-semibold uppercase tracking-wide text-gray-500 flex items-center justify-between">
                      <span className="flex items-center gap-1.5">
                        <Columns3 className="w-3 h-3" /> {tableColumns.length} column{tableColumns.length === 1 ? '' : 's'}
                      </span>
                      {tableDetails?.owner && (
                        <span className="normal-case font-normal text-gray-500">
                          Owner: <span className="font-medium text-gray-700">{tableDetails.owner}</span>
                        </span>
                      )}
                    </div>
                    <table className="w-full text-xs">
                      <thead className="bg-white text-gray-500 border-b border-gray-100">
                        <tr>
                          <th className="text-left font-medium px-3 py-1.5">Name</th>
                          <th className="text-left font-medium px-3 py-1.5">Type</th>
                          <th className="text-left font-medium px-3 py-1.5">Description</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-gray-100">
                        {[...tableColumns]
                          .sort((a, b) => (a.position ?? 0) - (b.position ?? 0))
                          .map((c, i) => (
                            <tr key={`${c.name}-${i}`} className="hover:bg-gray-50/60">
                              <td className="px-3 py-1.5 align-top font-mono text-gray-900 break-all">
                                {c.name}
                                <ColumnKeyTags summary={tableSummary} column={c.name} />
                              </td>
                              <td className="px-3 py-1.5 align-top text-gray-600 font-mono whitespace-nowrap">
                                {c.type || '—'}
                                {c.nullable === false && (
                                  <span className="ml-1 text-rose-500" title="Required (NOT NULL)">*</span>
                                )}
                              </td>
                              <td className="px-3 py-1.5 align-top text-gray-600 leading-snug">
                                {c.comment || <span className="text-gray-400 italic">—</span>}
                              </td>
                            </tr>
                          ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            )}
            </div>
          ),
        }]
      : []),
    ...(previewFqn
      ? [{
          id: 'preview',
          label: 'Data preview',
          icon: Eye,
          // Stays mounted once opened so search, sort and filters survive tab switches.
          keepMounted: true,
          render: () => (
            <section>
              <SectionHeading icon={<Eye className="w-4 h-4" />} title="Data preview" />
              <DataPreview
                key={previewFqn}
                fqn={previewFqn}
                active={activeTab === 'preview'}
                fallbackTypes={previewTypes}
                onRequestAccess={canRequestAccess ? onRequestAccess : undefined}
              />
            </section>
          ),
        }]
      : []),
    ...(hasLineage
      ? [{
          id: 'lineage',
          label: 'Lineage',
          icon: Network,
          render: () => (
            <section>
              <div className="mb-3">
                <SectionHeading icon={<Network className="w-4 h-4" />} title="Lineage" />
                <p className="text-xs text-gray-500 -mt-1">
                  Click <span className="font-medium">Sources</span> on any table to see what feeds it, or
                  {' '}<span className="font-medium">Consumers</span> to see what depends on it. The
                  {' '}<ExternalLink className="inline w-3 h-3 align-text-bottom" /> icon opens that table in Catalog Explorer.
                </p>
              </div>
              {/* Fixed height keeps React Flow's container dimensions definite,
                  which is required for it to render the canvas correctly. */}
              <div className="h-[520px]">
                <LineageGraph seedTables={lineageSeeds} workspaceUrl={workspaceUrl} height="100%" />
              </div>
            </section>
          ),
        }]
      : []),
    ...(tableFqn
      ? [{
          id: 'access',
          label: 'Who can access',
          icon: Users,
          render: () => (
            <section>
              <SectionHeading icon={<Users className="w-4 h-4" />} title="Who can access this" />
              <WhoCanAccess access={access} onRequestAccess={canRequestAccess ? onRequestAccess : undefined} />
            </section>
          ),
        }]
      : []),
    ...(hasQuality
      ? [{
          id: 'quality',
          label: 'Quality',
          icon: Activity,
          render: () => (
            <div className="space-y-6">
            {(slaProperties.length > 0 || asset.sla) && (
              <section>
                <SectionHeading icon={<Calendar className="w-4 h-4" />} title="Service Level" />
                {slaProperties.length > 0 ? (
                  <div className="bg-white border border-gray-200 rounded-lg overflow-hidden">
                    {slaProperties.map((sp, i) => (
                      <div key={i} className="flex justify-between text-sm p-3 border-b border-gray-100 last:border-b-0">
                        <span className="text-gray-500 capitalize">{String(sp.property || '').replace(/([A-Z])/g, ' $1').trim()}</span>
                        <span className="font-medium text-gray-900">
                          {sp.value} {sp.unit ? <span className="text-gray-500">{sp.unit}</span> : null}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="text-sm text-gray-700 bg-amber-50 text-amber-900 border border-amber-100 p-3 rounded-lg flex items-center">
                    <Info className="w-4 h-4 mr-2 shrink-0 text-amber-600" />
                    {asset.sla}
                  </p>
                )}
              </section>
            )}
            {hasQualityInfo(asset.rating, asset.data_quality) && (
              <section>
                <SectionHeading icon={<Activity className="w-4 h-4" />} title="Data Quality" />
                <QualitySummary rating={asset.rating} dataQuality={asset.data_quality} />
              </section>
            )}
            </div>
          ),
        }]
      : []),
    ...(hasTeam
      ? [{
          id: 'team',
          label: 'Team & Support',
          icon: Users,
          render: () => (
            <div className="space-y-6">
            {team.length > 0 && (
              <section>
                <SectionHeading icon={<Users className="w-4 h-4" />} title="Team" count={team.length} />
                <div className="border border-gray-200 rounded-lg overflow-hidden">
                  {team.map((t, i) => (
                    <div key={i} className="flex flex-wrap items-center justify-between gap-2 p-3 border-b border-gray-100 last:border-b-0 text-sm">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="font-medium text-gray-900 truncate">{t.username || t.name || '—'}</span>
                        {t.role && (
                          <span className="px-2 py-0.5 rounded text-[11px] font-medium bg-gray-100 text-gray-700 border border-gray-200 capitalize">{t.role}</span>
                        )}
                      </div>
                      {t.dateIn && <span className="text-xs text-gray-400">since {t.dateIn}</span>}
                    </div>
                  ))}
                </div>
              </section>
            )}
            {support.length > 0 && (
              <section>
                <SectionHeading title="Support" />
                <div className="space-y-1.5">
                  {support.map((s, i) => (
                    <div key={i} className="text-sm flex items-center gap-2">
                      {s.channel && <span className="font-medium text-gray-700 capitalize">{s.channel}:</span>}
                      {s.url ? (
                        <a href={s.url} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline truncate">{s.url}</a>
                      ) : (
                        <span className="text-gray-600">{s.tool || s.description || '—'}</span>
                      )}
                    </div>
                  ))}
                </div>
              </section>
            )}
            {hasSupportContact && (
              <section>
                <SectionHeading title="Day-to-day support" />
                <div className="text-sm space-y-1">
                  {supportContact.name && <div className="font-medium text-gray-900">{supportContact.name}</div>}
                  {supportContact.email && (
                    <a href={`mailto:${supportContact.email}`} className="text-primary hover:underline">{supportContact.email}</a>
                  )}
                  {supportContact.notes && <p className="text-gray-600 whitespace-pre-line">{supportContact.notes}</p>}
                </div>
              </section>
            )}
            {authoritativeDefinitions.length > 0 && (
              <section>
                <SectionHeading icon={<LinkIcon className="w-4 h-4" />} title="References" count={authoritativeDefinitions.length} />
                <div className="space-y-1.5 text-sm">
                  {authoritativeDefinitions.map((d, i) => (
                    <div key={i} className="flex flex-wrap items-center gap-2">
                      {d.type && (
                        <span className="px-2 py-0.5 rounded text-[11px] font-medium bg-gray-100 text-gray-700 border border-gray-200 capitalize">
                          {d.type}
                        </span>
                      )}
                      {d.url ? (
                        <a href={d.url} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline truncate">
                          {d.url}
                        </a>
                      ) : (
                        <span className="text-gray-700">{d.description || '—'}</span>
                      )}
                      {d.url && d.description && (
                        <span className="text-xs text-gray-500 truncate basis-full sm:basis-auto">{d.description}</span>
                      )}
                    </div>
                  ))}
                </div>
              </section>
            )}
            </div>
          ),
        }]
      : []),
  ];
  // If contract loads asynchronously and adds new tabs, current tab may have
  // become unavailable (e.g., user opened a non-contract asset, then tab list
  // changed). Reset to overview if that happens.
  useEffect(() => {
    if (!tabs.some((t) => t.id === activeTab)) setActiveTab('overview');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tabs.length]);

  const contractFooter = (
    <>
    {isDataset && contract?.yaml_content && (
      <button
        onClick={() => {
          const blob = new Blob([contract.yaml_content], { type: 'text/yaml' });
          const url = URL.createObjectURL(blob);
          window.open(url, '_blank');
          setTimeout(() => URL.revokeObjectURL(url), 30_000);
        }}
        className="px-4 py-2 border border-gray-300 bg-white rounded-lg text-sm font-medium text-gray-700 hover:bg-gray-50 transition-colors flex items-center gap-2"
      >
        <FileText className="w-4 h-4" /> View Contract YAML
      </button>
    )}
    {!isDataset && asset.certified && asset.contract_url && (
      <a
        href={asset.contract_url}
        target="_blank"
        rel="noopener noreferrer"
        className="px-4 py-2 border border-gray-300 bg-white rounded-lg text-sm font-medium text-gray-700 hover:bg-gray-50 transition-colors"
      >
        View Contract
      </a>
    )}
    </>
  );
  const hasContractFooter = (isDataset && !!contract?.yaml_content) || (!isDataset && asset.certified && !!asset.contract_url);

  return (
    <SidePanel label={`${asset.table_name} details`} onClose={onClose}>
      <AssetDetailShell
        kindLabel={kindLabel(asset.type, displayType, isDataset)}
        title={parsed?.dataProduct || asset.table_name}
        subtitle={`${asset.catalog}.${asset.schema_name}${asset.table_name && !isDataset ? `.${asset.table_name}` : ''}`}
        certified={asset.certified}
        badges={
          <>
            {parsed?.version && (
              <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-700 border border-gray-200">
                <GitBranch className="w-3 h-3 mr-1" /> v{parsed.version}
              </span>
            )}
            {parsed?.status && (
              <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-blue-50 text-blue-700 border border-blue-100 capitalize">
                {parsed.status}
              </span>
            )}
            <ClaimStatus claim={claim} />
            <StarRating rating={asset.rating} />
          </>
        }
        domains={asset.domains ?? []}
        subdomains={asset.subdomains ?? []}
        info={[
          { key: 'owner', icon: User, label: <>Owner: <strong className="text-slate-700">{asset.owner || 'Unknown'}</strong></> },
          ...(asset.sla
            ? [{ key: 'sla', icon: Clock, label: <>SLA: <strong className="text-slate-700">{asset.sla}</strong></> }]
            : []),
        ]}
        infoExtra={tableFqn ? <TableSummaryStrip fqn={tableFqn} /> : null}
        headerExtra={tableFqn ? <ModeledInMetricViews fqn={tableFqn} onSelect={onOpenAsset} variant="compact" /> : null}
        actions={
          <>
            <PinButton asset={pinInputFromAsset(asset)} variant="labeled" className={`${ACTION_BUTTON_CLASS} gap-1.5`} />
            {headerHref && (
              <a href={headerHref} target="_blank" rel="noopener noreferrer" className={ACTION_BUTTON_CLASS} title={headerLinkLabel}>
                <ExternalLink className={ACTION_ICON_CLASS} />
                <span>{isDataset ? 'Open schema' : 'Open in Databricks'}</span>
              </a>
            )}
            <CopyLinkButton
              url={shareLink}
              title="Copy a link to this asset"
              className={ACTION_BUTTON_CLASS}
              iconClassName={ACTION_ICON_CLASS}
            />
            {metadataEditPath && (
              <Link to={metadataEditPath} className={ACTION_BUTTON_CLASS} title="Edit the description and tags in the Metadata Manager">
                <Pencil className={ACTION_ICON_CLASS} /> <span>Edit</span>
              </Link>
            )}
            {canReportIssue && (
              <button
                type="button"
                onClick={() => setReportOpen(true)}
                className={ACTION_BUTTON_CLASS}
                title="Tell the team something is wrong with this data"
              >
                <Flag className={ACTION_ICON_CLASS} /> <span>Report issue</span>
              </button>
            )}
            {/* Claim / release needs a Unity Catalog object to tag; the backend says what applies. */}
            {(isTableLike || isMetricView) && (
              <ClaimAction claim={claim} className={ACTION_BUTTON_CLASS} iconClassName={ACTION_ICON_CLASS} />
            )}
            <CommandCenterWidgetButton asset={asset} className={ACTION_BUTTON_CLASS} iconClassName={ACTION_ICON_CLASS} />
            {hasAccess ? (
              <AccessGrantedBadge />
            ) : canRequestAccess && (
              <button type="button" onClick={onRequestAccess} className={PRIMARY_ACTION_CLASS}>
                <Lock className="w-3.5 h-3.5" /> <span>Request Access</span>
              </button>
            )}
          </>
        }
        onClose={onClose}
        closeTitle="Close details"
        tabs={tabs}
        activeTab={activeTab}
        onTabChange={(id) => setActiveTab(id as TabId)}
        banner={
          <>
          {isDataset && isLoadingContract && (
            <div className="flex items-center gap-2 text-sm text-gray-500 bg-gray-50 border border-gray-100 rounded-lg p-4">
              <Loader2 className="w-4 h-4 animate-spin" /> Loading data contract…
            </div>
          )}
          {isDataset && !isLoadingContract && contractError && (
            <div className="flex items-start gap-2 text-sm text-amber-800 bg-amber-50 border border-amber-100 rounded-lg p-3">
              <AlertCircle className="w-4 h-4 mt-0.5 shrink-0 text-amber-600" />
              <span>{contractError}</span>
            </div>
          )}
          </>
        }
        footer={hasContractFooter ? contractFooter : null}
      />
      {reportOpen && (
        <ReportIssueModal
          asset={{ id: asset.id, name: isDataset ? (parsed?.dataProduct || asset.table_name) : `${asset.catalog}.${asset.schema_name}.${asset.table_name}` }}
          onClose={() => setReportOpen(false)}
        />
      )}
    </SidePanel>
  );
}

/** A dashboard or app: opens in its own panel rather than the table one. */
function isWorkspaceItem(asset: Pick<DataAsset, 'type'>): boolean {
  return asset.type === 'dashboard' || asset.type === 'app';
}

/** "Table", "View", "Metric view"... for the badge row of a detail panel. */
function kindLabel(type: string, displayType: string, isDataset: boolean): string {
  if (isDataset) return displayType;
  const t = String(type || '').toLowerCase();
  if (t === 'metric_view') return 'Metric view';
  if (t === 'view') return 'View';
  if (t === 'materialized_view') return 'Materialized view';
  if (t === 'streaming_table') return 'Streaming table';
  return 'Table';
}

/** Primary / foreign key and column tags under a column's name, from the table summary. */
function ColumnKeyTags({ summary, column }: { summary: TableSummaryResponse | null; column: string }) {
  const { primaryKey, foreignKey, tags } = columnBadges(summary, column);
  if (!primaryKey && !foreignKey && tags.length === 0) return null;
  return (
    <div className="mt-1 flex flex-wrap gap-1 font-sans">
      {primaryKey && (
        <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-50 text-amber-800 border border-amber-200">
          <Key className="w-2.5 h-2.5" /> PK
        </span>
      )}
      {foreignKey && (
        <span
          className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] font-semibold bg-indigo-50 text-indigo-800 border border-indigo-200"
          title={foreignKey.references ? `References ${foreignKey.references}` : 'Foreign key'}
        >
          <LinkIcon className="w-2.5 h-2.5" /> FK{foreignKey.references ? ` → ${foreignKey.references.split('.').pop()}` : ''}
        </span>
      )}
      {tags.map(({ key, value }) => (
        <span key={key} className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-blue-50 text-blue-700 border border-blue-100 font-mono">
          {value ? `${key}=${value}` : key}
        </span>
      ))}
    </div>
  );
}

function SchemaTableEntry({
  tbl,
  expandedByDefault,
  workspaceUrl,
  catalog,
  schema,
}: {
  tbl: OdcsTable;
  expandedByDefault?: boolean;
  workspaceUrl?: string;
  catalog?: string | null;
  schema?: string | null;
}) {
  const [open, setOpen] = useState(!!expandedByDefault);
  const cols: OdcsColumn[] = Array.isArray(tbl.properties) ? tbl.properties : [];
  const tags: string[] = Array.isArray(tbl.tags) ? tbl.tags : [];
  const customProps: OdcsCustomProperty[] = Array.isArray(tbl.customProperties) ? tbl.customProperties : [];

  const getCustom = (name: string): OdcsCustomProperty['value'] => {
    const cp = customProps.find((p) => String(p?.property || '').toLowerCase() === name.toLowerCase());
    return cp?.value;
  };
  const classification = getCustom('classification');
  const tableType = getCustom('table_type');
  const upstreamValue = getCustom('upstream_tables');
  const downstreamValue = getCustom('downstream_tables');
  const upstream: string[] = Array.isArray(upstreamValue) ? upstreamValue : [];
  const downstream: string[] = Array.isArray(downstreamValue) ? downstreamValue : [];
  const approverGroup = getCustom('approver_group');
  const ownerGroup = getCustom('owner_group');

  const physicalName = tbl.physicalName || tbl.name;
  const tableHref = catalogExplorerUrl(
    workspaceUrl || '',
    catalog,
    schema,
    physicalName,
  );

  return (
    <div className="border border-gray-200 rounded-lg bg-white overflow-hidden">
      <div className="w-full flex items-start gap-2 hover:bg-gray-50 transition-colors">
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          className="flex-1 text-left px-3 py-2.5 min-w-0"
          aria-expanded={open}
        >
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                {open ? <ChevronUp className="w-4 h-4 text-gray-400 shrink-0" /> : <ChevronDown className="w-4 h-4 text-gray-400 shrink-0" />}
                <span className="text-sm font-semibold text-gray-900 truncate">
                  {tbl.businessName || tbl.name || tbl.physicalName}
                </span>
                {classification && (
                  <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-rose-50 text-rose-700 border border-rose-100 uppercase">
                    {classification}
                  </span>
                )}
              </div>
              <div className="font-mono text-xs text-gray-500 truncate ml-6">{physicalName}</div>
            </div>
            <div className="flex items-center gap-1.5 shrink-0">
              {(tableType || tbl.physicalType) && (
                <span className="px-2 py-0.5 rounded text-[11px] font-medium bg-gray-100 text-gray-700 border border-gray-200 capitalize">
                  {String(tableType || tbl.physicalType).toLowerCase()}
                </span>
              )}
              {cols.length > 0 && (
                <span className="px-2 py-0.5 rounded text-[11px] font-medium bg-blue-50 text-blue-700 border border-blue-100 inline-flex items-center gap-1">
                  <Columns3 className="w-3 h-3" /> {cols.length}
                </span>
              )}
            </div>
          </div>
        </button>
        {tableHref && (
          <a
            href={tableHref}
            target="_blank"
            rel="noopener noreferrer"
            onClick={(e) => e.stopPropagation()}
            className="self-center mr-2 p-1.5 rounded text-gray-400 hover:text-primary hover:bg-white border border-transparent hover:border-gray-200 transition-colors shrink-0"
            title="Open table in Catalog Explorer"
            aria-label="Open table in Catalog Explorer"
          >
            <ExternalLink className="w-3.5 h-3.5" />
          </a>
        )}
      </div>

      {open && (
        <div className="px-3 pb-3 pt-1 border-t border-gray-100 space-y-3 animate-in fade-in slide-in-from-top-1 duration-150">
          {tbl.description && (
            <p className="text-xs text-gray-600 leading-relaxed">{tbl.description}</p>
          )}

          {/* Access groups */}
          {(approverGroup || ownerGroup) && (
            <div className="flex flex-wrap gap-2 text-[11px]">
              {ownerGroup && (
                <span className="inline-flex items-center px-2 py-0.5 rounded font-medium bg-gray-50 text-gray-700 border border-gray-200">
                  <Users className="w-3 h-3 mr-1" /> Owner: <span className="ml-1 font-mono">{ownerGroup}</span>
                </span>
              )}
              {approverGroup && (
                <span className="inline-flex items-center px-2 py-0.5 rounded font-medium bg-gray-50 text-gray-700 border border-gray-200">
                  <Key className="w-3 h-3 mr-1" /> Approver: <span className="ml-1 font-mono">{approverGroup}</span>
                </span>
              )}
            </div>
          )}

          {/* Lineage */}
          {(upstream.length > 0 || downstream.length > 0) && (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs">
              {upstream.length > 0 && (
                <div className="rounded-md border border-gray-200 bg-gray-50 p-2.5">
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-gray-500 mb-1.5">
                    <ArrowUpFromLine className="w-3 h-3" /> Upstream ({upstream.length})
                  </div>
                  <ul className="space-y-0.5">
                    {upstream.map((t) => (
                      <li key={t} className="font-mono text-[11px] text-gray-700 truncate" title={t}>{t}</li>
                    ))}
                  </ul>
                </div>
              )}
              {downstream.length > 0 && (
                <div className="rounded-md border border-gray-200 bg-gray-50 p-2.5">
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-gray-500 mb-1.5">
                    <ArrowDownToLine className="w-3 h-3" /> Downstream ({downstream.length})
                  </div>
                  <ul className="space-y-0.5">
                    {downstream.map((t) => (
                      <li key={t} className="font-mono text-[11px] text-gray-700 truncate" title={t}>{t}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}

          {/* Columns */}
          {cols.length > 0 && (
            <div className="rounded-md border border-gray-200 overflow-hidden">
              <div className="bg-gray-50 px-3 py-2 border-b border-gray-200 text-[11px] font-semibold uppercase tracking-wide text-gray-500 flex items-center gap-1.5">
                <Columns3 className="w-3 h-3" /> Columns
              </div>
              <table className="w-full text-xs">
                <thead className="bg-white text-gray-500 border-b border-gray-100">
                  <tr>
                    <th className="text-left font-medium px-3 py-1.5">Name</th>
                    <th className="text-left font-medium px-3 py-1.5">Type</th>
                    <th className="text-left font-medium px-3 py-1.5">Description</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-100">
                  {cols.map((c) => {
                    const colTags: string[] = Array.isArray(c.tags) ? c.tags : [];
                    return (
                      <tr key={c.id || c.name} className="hover:bg-gray-50/60">
                        <td className="px-3 py-1.5 align-top">
                          <div className="flex items-center gap-1 font-mono text-gray-900 break-all">
                            {(c.primaryKey || /pk/i.test(String(c.role || ''))) && (
                              <Key className="w-3 h-3 text-amber-500 shrink-0" aria-label="Primary key" />
                            )}
                            {c.name}
                          </div>
                          {c.businessName && c.businessName !== c.name && (
                            <div className="text-[10px] text-gray-400">{c.businessName}</div>
                          )}
                        </td>
                        <td className="px-3 py-1.5 align-top text-gray-600 font-mono whitespace-nowrap">
                          {c.logicalType || c.physicalType || '—'}
                          {c.required === true && (
                            <span className="ml-1 text-rose-500" title="Required">*</span>
                          )}
                        </td>
                        <td className="px-3 py-1.5 align-top text-gray-600 leading-snug">
                          {c.description || <span className="text-gray-400 italic">—</span>}
                          {colTags.length > 0 && (
                            <div className="flex flex-wrap gap-1 mt-1">
                              {colTags.map((t: string) => (
                                <span key={t} className="inline-block px-1.5 py-0.5 rounded text-[10px] font-mono bg-gray-100 text-gray-600 border border-gray-200">{t}</span>
                              ))}
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {/* Tags */}
          {tags.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {tags.map((t: string) => (
                <span key={t} className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-medium bg-gray-50 text-gray-600 border border-gray-200 font-mono">
                  {t}
                </span>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function SectionHeading({
  icon,
  title,
  count,
  action,
}: {
  icon?: ReactNode;
  title: string;
  count?: number;
  /** Shown at the right end of the heading, e.g. an Edit link. */
  action?: ReactNode;
}) {
  return (
    <h3 className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wide text-gray-700 mb-3">
      {icon && <span className="text-gray-400">{icon}</span>}
      {title}
      {typeof count === 'number' && (
        <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-gray-100 text-gray-600 border border-gray-200">
          {count}
        </span>
      )}
      {action && <span className="ml-auto normal-case tracking-normal font-normal">{action}</span>}
    </h3>
  );
}

function MetaRow({ label, value, mono, children }: { label: string; value?: string | number | null; mono?: boolean; children?: ReactNode }) {
  return (
    <div className="flex justify-between items-center gap-3 py-2 px-3 bg-gray-50 rounded-lg border border-gray-100">
      <span className="text-xs font-medium text-gray-500 uppercase tracking-wide">{label}</span>
      {children ? children : (
        <span className={`text-sm font-medium text-gray-900 truncate ${mono ? 'font-mono text-xs' : ''}`} title={value ? String(value) : undefined}>
          {value || <span className="text-gray-400 italic">Not set</span>}
        </span>
      )}
    </div>
  );
}

function formatDate(value: string | Date | null | undefined): string {
  if (!value) return '—';
  try {
    const d = typeof value === 'string' ? new Date(value) : value;
    if (isNaN(d.getTime())) return String(value);
    return d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  } catch {
    return String(value);
  }
}

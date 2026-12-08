import { lazy, Suspense, useEffect } from 'react';
import { BrowserRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom';
import { recordPageView } from './lib/clientEvents';
import { Layout } from './components/layout/Layout';
import { Home } from './pages/Home';
import { DataDiscovery } from './pages/DataDiscovery';
import { Requests } from './pages/Requests';
import { Admin } from './pages/Admin';
import { Training } from './pages/Training';
import { Events } from './pages/Events';
import { ReusableAssets } from './pages/ReusableAssets';
import { CommunityLinks } from './pages/CommunityLinks';
import { Workspaces } from './pages/Workspaces';
import { ReleaseNotes } from './pages/ReleaseNotes';
import { AdminReports } from './pages/AdminReports';
import { Analytics } from './pages/Analytics';
import { EmbeddedApp } from './pages/EmbeddedApp';
import { Welcome } from './pages/Welcome';
import { useBrandingStore } from './stores/brandingStore';
import { useRequestStore } from './stores/requestStore';
import { useUserStore } from './stores/userStore';
import { api } from './services/api';
import { reconcileCacheOwner } from './lib/chatPersistence';

import { ProtectedRoute } from './components/auth/ProtectedRoute';

import { Allowlist } from './pages/admin/Allowlist';
import { EnforcementSentinel } from './pages/admin/EnforcementSentinel';
import { DataCertification } from './pages/admin/DataCertification';
import { ODPS } from './pages/admin/ODPS';
import { ContextCatalog } from './pages/admin/ContextCatalog';
import { Workflows } from './pages/admin/Workflows';
import { ToolRegistry } from './pages/admin/ToolRegistry';
import { TrainingAdmin } from './pages/admin/TrainingAdmin';
import { PreviewFeatures } from './pages/admin/PreviewFeatures';
import { AccessRules } from './pages/admin/AccessRules';
import { MetadataManager } from './pages/admin/metadata/MetadataManager';

const Guide = lazy(() => import('./pages/Guide').then((m) => ({ default: m.Guide })));

/** Reports each screen change; routing happens in the browser, so the server can't see it. */
function PageViewLogger() {
  const { pathname } = useLocation();
  useEffect(() => {
    recordPageView(pathname);
  }, [pathname]);
  return null;
}

function App() {
  const fetchBannerMessage = useRequestStore((state) => state.fetchBannerMessage);
  const { fetchBranding, hasLoaded, uiTabs } = useBrandingStore();
  const fetchCurrentUser = useUserStore((state) => state.fetchCurrentUser);
  const hydrated = useUserStore((state) => state.hydrated);
  const currentUserEmail = useUserStore((state) => state.currentUser?.email);

  useEffect(() => {
    fetchBannerMessage();
    fetchBranding();
  }, [fetchBannerMessage, fetchBranding]);

  useEffect(() => {
    if (hydrated) {
      fetchCurrentUser();
      // Start assembling this user's agent context now. It involves a slow
      // identity-provider lookup, so doing it at boot means it is ready by the
      // time they type their first message instead of that message waiting on
      // it. Fire-and-forget: `warmUserContext` never throws, and a failure just
      // means the agent asks more questions.
      void api.warmUserContext();
    }
  }, [fetchCurrentUser, hydrated]);

  // Cached transcripts live in `localStorage`, which belongs to the browser
  // rather than to a user. As soon as we know who is actually signed in, drop
  // anything cached for somebody else — otherwise the next person on a shared
  // machine inherits the previous one's conversation, and their first message
  // would save it to the server under their own account. Reloading is the
  // simplest way to be sure no component is still rendering what we just
  // deleted; it terminates because the stamp now matches.
  useEffect(() => {
    if (currentUserEmail && reconcileCacheOwner(currentUserEmail)) {
      window.location.reload();
    }
  }, [currentUserEmail]);

  if (!hasLoaded) {
    return null; // Don't render anything until branding is loaded to prevent flash
  }

  return (
    <BrowserRouter>
      <PageViewLogger />
      <Layout>
        <Routes>
          {/* Landing is always the unified chat. */}
          <Route path="/" element={<Home />} />
          <Route path="/welcome" element={<Welcome />} />
          <Route path="/request" element={<Home />} />
          {/* Legacy redirects: prior versions exposed these routes. */}
          <Route path="/home" element={<Navigate to="/request" replace />} />
          <Route path="/apps" element={<Navigate to="/request" replace />} />
          <Route path="/discovery" element={<DataDiscovery />} />
          <Route path="/requests" element={<Requests />} />
          <Route path="/requests/:requestId" element={<Requests />} />
          {/* Same page as /requests, opened on the approver's tab. */}
          <Route path="/approvals" element={<Requests />} />
          <Route path="/reports" element={<AdminReports />} />
          {uiTabs?.workspaces !== false && <Route path="/workspaces" element={<Workspaces />} />}
          <Route
            path="/admin"
            element={<Navigate to="/admin/settings" replace />}
          />
          {/* Request analytics; it used to be the Admin page's Dashboard tab
              (/admin/dashboard redirects here). */}
          {uiTabs?.analytics !== false && (
            <Route
              path="/analytics"
              element={
                <ProtectedRoute capability={'admin.hub'}>
                  <Analytics />
                </ProtectedRoute>
              }
            />
          )}
          <Route
            path="/admin/:tab"
            element={
              <ProtectedRoute capability={['admin.hub', 'feedback.manage']}>
                <Admin />
              </ProtectedRoute>
            }
          />
          {uiTabs?.allowlist !== false && (
            <Route
              path="/governance/allowlist"
              element={
                <ProtectedRoute capability={'allowlist.manage'}>
                  <Allowlist />
                </ProtectedRoute>
              }
            />
          )}
          {uiTabs?.sentinel !== false && (
            <Route
              path="/governance/sentinel"
              element={
                <ProtectedRoute capability={'sentinel.view'}>
                  <EnforcementSentinel />
                </ProtectedRoute>
              }
            />
          )}
          {/* Access is checked by the page against /rbac/permissions: approver-group
              members can open it without an admin role. */}
          {uiTabs?.access_rules !== false && (
            <Route path="/governance/access-rules" element={<AccessRules />} />
          )}
          {uiTabs?.certification !== false && (
            <Route
              path="/governance/certification"
              element={
                <ProtectedRoute capability={'governance.control_tower'}>
                  <DataCertification />
                </ProtectedRoute>
              }
            />
          )}
          {uiTabs?.odps !== false && (
            <Route
              path="/governance/odps"
              element={
                <ProtectedRoute capability={'governance.control_tower'}>
                  <ODPS />
                </ProtectedRoute>
              }
            />
          )}
          {/* Access is checked by the page against /metadata/whoami: data owners can browse and
              edit without an admin role, and the admin page follows the caller's role. */}
          {uiTabs?.tag_management !== false && (
            <Route path="/governance/metadata/*" element={<MetadataManager />} />
          )}
          {/* Legacy redirects: the Metadata Manager used to be Tag Management, then previewed at /next. */}
          <Route path="/governance/tags" element={<Navigate to="/governance/metadata" replace />} />
          <Route path="/governance/metadata/next" element={<Navigate to="/governance/metadata" replace />} />
          {uiTabs?.context_catalog !== false && (
            <Route
              path="/governance/context-catalog"
              element={
                <ProtectedRoute capability={'context_catalog.manage'}>
                  <ContextCatalog />
                </ProtectedRoute>
              }
            />
          )}
          {uiTabs?.workflows !== false && (
            <Route
              path="/build/workflows"
              element={
                <ProtectedRoute capability={'workflows.author'}>
                  <Workflows />
                </ProtectedRoute>
              }
            />
          )}
          {uiTabs?.tool_registry !== false && (
            <Route
              path="/build/tool-registry"
              element={
                <ProtectedRoute capability={'tools.registry.view'}>
                  <ToolRegistry />
                </ProtectedRoute>
              }
            />
          )}
          {/* Back-compat: Tool Registry moved out of /governance/. */}
          <Route
            path="/governance/tool-registry"
            element={<Navigate to="/build/tool-registry" replace />}
          />
          {uiTabs?.training_admin !== false && (
            <Route
              path="/build/training"
              element={
                <ProtectedRoute capability={'training.manage'}>
                  <TrainingAdmin />
                </ProtectedRoute>
              }
            />
          )}
          {uiTabs?.preview_features !== false && (
            <Route
              path="/build/preview-features"
              element={
                <ProtectedRoute capability={'preview_features.manage'}>
                  <PreviewFeatures />
                </ProtectedRoute>
              }
            />
          )}
          {/* Generic config-driven iframe apps (embedded_apps in
              configuration.yaml). */}
          <Route path="/embedded/:appId" element={<EmbeddedApp />} />
          {/* Back-compat: the Command Center used to live at its own route;
              it's now just an embedded app with id `command_center`. */}
          <Route
            path="/command-center"
            element={<Navigate to="/embedded/command_center" replace />}
          />
          {/* Ask Your Data folded into the unified chat. */}
          <Route path="/ask-your-data" element={<Navigate to="/" replace />} />
          <Route path="/community/training" element={<Training />} />
          <Route path="/community/events" element={<Events />} />
          <Route path="/community/assets" element={<ReusableAssets />} />
          <Route path="/community/links" element={<CommunityLinks />} />
          <Route path="/release-notes" element={<ReleaseNotes />} />
          <Route path="/guide/*" element={<Suspense fallback={null}><Guide /></Suspense>} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Layout>
    </BrowserRouter>
  );
}

export default App;

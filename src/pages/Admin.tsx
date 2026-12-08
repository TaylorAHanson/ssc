import { useEffect } from 'react';
import { Navigate, useLocation, useParams, useNavigate } from 'react-router-dom';
import { useRequestStore } from '../stores/requestStore';
import { MessageSquarePlus, SlidersHorizontal } from 'lucide-react';
import { FeedbackAdmin } from './admin/FeedbackAdmin';
import { Settings } from './admin/Settings';
import { LEGACY_DASHBOARDS_GROUP, TRAINING_GROUP, settingsGroupPath } from './admin/settingsGroups';
import { useBrandingStore, useNavLabel } from '../stores/brandingStore';
import { useCan } from '../stores/userStore';

// Tabs that moved, so old links and bookmarks still land somewhere useful.
const MOVED_TABS: Record<string, string> = {
  // The request dashboard is its own sidebar page now; its filters ride along.
  dashboard: '/analytics',
  'test-runner': '/analytics',
  'legacy-dashboards': settingsGroupPath(LEGACY_DASHBOARDS_GROUP),
  training: settingsGroupPath(TRAINING_GROUP),
};

export function Admin() {
  const fetchRequests = useRequestStore((state) => state.fetchRequests);
  const fetchApprovals = useRequestStore((state) => state.fetchApprovals);
  // Governance Admins reach this page only for Feedback (feedback.manage).
  const canUseHub = useCan('admin.hub');
  const canReviewFeedback = useCan('feedback.manage');

  useEffect(() => {
    if (!canUseHub) return;
    fetchRequests();
    fetchApprovals();
  }, [canUseHub, fetchRequests, fetchApprovals]);

  const { tab } = useParams<{ tab: string }>();
  const { search } = useLocation();
  const navigate = useNavigate();
  const uiTabs = useBrandingStore((s) => s.uiTabs);
  const title = useNavLabel('admin', 'Admin');
  const feedbackEnabled = uiTabs?.feedback !== false && canReviewFeedback;

  const validTabs = [...(canUseHub ? ['settings'] : []), ...(feedbackEnabled ? ['feedback'] : [])];
  const fallbackTab = canUseHub ? 'settings' : 'feedback';
  const activeTab = tab && validTabs.includes(tab) ? tab as 'settings' | 'feedback' : fallbackTab;

  const handleTabChange = (newTab: string) => {
    navigate(`/admin/${newTab}`);
  };

  if (tab && MOVED_TABS[tab]) {
    const target = MOVED_TABS[tab];
    return <Navigate to={tab === 'dashboard' && search ? `${target}${search}` : target} replace />;
  }
  if (!validTabs.length) return <Navigate to="/" replace />;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-3xl font-bold text-gray-900 mb-2">{title}</h1>
        <p className="text-gray-600">Configure the app and review the feedback people send</p>
      </div>

      {/* Tabs */}
      <div className="flex gap-2 border-b border-gray-200">
        {canUseHub && (
          <button
            onClick={() => handleTabChange('settings')}
            className={`px-4 py-2 font-medium text-sm transition-colors ${activeTab === 'settings'
              ? 'border-b-2 border-primary text-primary'
              : 'text-gray-600 hover:text-gray-900'
              }`}
          >
            <SlidersHorizontal className="w-4 h-4 inline mr-2" />
            Settings
          </button>
        )}
        {feedbackEnabled && (
          <button
            onClick={() => handleTabChange('feedback')}
            className={`px-4 py-2 font-medium text-sm transition-colors ${activeTab === 'feedback'
              ? 'border-b-2 border-primary text-primary'
              : 'text-gray-600 hover:text-gray-900'
              }`}
          >
            <MessageSquarePlus className="w-4 h-4 inline mr-2" />
            Feedback
          </button>
        )}
      </div>

      {activeTab === 'settings' && <Settings />}
      {activeTab === 'feedback' && <FeedbackAdmin />}
    </div>
  );
}

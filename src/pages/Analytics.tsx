import { AdminDashboard } from './admin/AdminDashboard';
import { useNavLabel } from '../stores/brandingStore';

/** Request analytics: its own sidebar page (it used to be the Admin page's Dashboard tab). */
export function Analytics() {
  const title = useNavLabel('analytics', 'Analytics');
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-3xl font-bold text-gray-900 mb-2">{title}</h1>
        <p className="text-gray-600">
          Requests over time, by status and by type, how long they take, and what needs attention.
        </p>
      </div>
      <AdminDashboard />
    </div>
  );
}

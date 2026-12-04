import { AlertCircle, CheckCircle2, Info, Loader2, Lock, User, Users, Bot } from 'lucide-react';
import type { AssetGrant } from '../../services/api';
import type { AssetAccess } from './useTableInsights';
import { PRIMARY_ACTION_CLASS } from './assetDetailStyles';

const TYPE_ICONS = { group: Users, user: User, service_principal: Bot } as const;
const TYPE_LABELS = { group: 'Group', user: 'User', service_principal: 'Service principal' } as const;

function privilegeText(p: { privilege: string; inherited_from: string | null }): string {
  return p.inherited_from ? `${p.privilege} (from ${p.inherited_from})` : p.privilege;
}

/** "analysts (SELECT, from schema main.sales)" for the verdict line. */
function viaText(grants: AssetGrant[]): string {
  return grants
    .map((g) => {
      const read = g.privileges.find((p) => p.privilege === 'SELECT' || p.privilege === 'ALL PRIVILEGES');
      return read?.inherited_from ? `${g.display_name} (from ${read.inherited_from})` : g.display_name;
    })
    .join(', ');
}

function Verdict({ access, onRequestAccess }: { access: AssetAccess; onRequestAccess?: () => void }) {
  const { data, via, hasAccess, listedForYou } = access;
  if (hasAccess) {
    const how = data?.you_own_it
      ? 'You own this asset.'
      : via.length
        ? `Your access comes through ${viaText(via)}.`
        : "Unity Catalog lets you read this asset, but not through a grant shown here. You may hold it through a nested group or a grant made outside the access rules.";
    return (
      <div className="flex items-start gap-2 text-sm text-emerald-800 bg-emerald-50 border border-emerald-100 rounded-lg p-3">
        <CheckCircle2 className="w-4 h-4 mt-0.5 shrink-0 text-emerald-600" />
        <span><strong>You have access.</strong> {how}</span>
      </div>
    );
  }
  const yourOthers = (data?.grants ?? []).filter((g) => g.yours);
  return (
    <div className="flex items-start gap-2 text-sm text-amber-800 bg-amber-50 border border-amber-100 rounded-lg p-3">
      <Lock className="w-4 h-4 mt-0.5 shrink-0 text-amber-600" />
      <div className="flex-1 space-y-2">
        <p>
          {yourOthers.length
            ? `None of your grants let you read this. ${viaText(yourOthers)} ${yourOthers.length === 1 ? 'holds' : 'hold'} other privileges here.`
            : data?.complete
              ? "None of these grants are yours or your groups', so you can't read this yet."
              : "We couldn't find a grant that lets you read this."}
          {!listedForYou && !data?.complete && ' Access can also come from places not listed here, so it may be worth trying the asset first.'}
        </p>
        {onRequestAccess && (
          <button type="button" onClick={onRequestAccess} className={PRIMARY_ACTION_CLASS}>
            <Lock className="w-3.5 h-3.5" /> <span>Request access</span>
          </button>
        )}
      </div>
    </div>
  );
}

interface WhoCanAccessProps {
  access: AssetAccess;
  onRequestAccess?: () => void;
}

/**
 * The "Who can access" tab: each group, user or service principal holding a grant
 * on the asset and its privileges (inherited ones say where from), the viewer's
 * own first, under a verdict on whether the viewer can read it.
 */
export function WhoCanAccess({ access, onRequestAccess }: WhoCanAccessProps) {
  const { data, loading, error } = access;
  if (loading) {
    return (
      <div className="flex items-center gap-2 text-sm text-gray-500 bg-gray-50 border border-gray-100 rounded-lg p-4">
        <Loader2 className="w-4 h-4 animate-spin" /> Reading the grants on this asset…
      </div>
    );
  }
  if (error) {
    return (
      <div className="flex items-start gap-2 text-sm text-amber-800 bg-amber-50 border border-amber-100 rounded-lg p-3">
        <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" /> Couldn’t read who can access this: {error}
      </div>
    );
  }
  const grants = data?.grants ?? [];
  return (
    <div className="space-y-4">
      <Verdict access={access} onRequestAccess={onRequestAccess} />
      {data?.note && (
        <p className="flex items-start gap-2 text-xs text-gray-500">
          <Info className="w-3.5 h-3.5 mt-0.5 shrink-0" /> {data.note}
        </p>
      )}
      {data?.owner && (
        <p className="text-xs text-gray-600">
          Owner: <span className="font-semibold text-gray-800">{data.owner}</span>
          {data.you_own_it && <span className="ml-1 text-emerald-700">(you)</span>}
        </p>
      )}
      {grants.length === 0 ? (
        <p className="text-xs text-slate-400 italic">
          {data?.complete ? 'No one holds a grant on this asset.' : 'The access rules make no grants on this asset, its schema or its catalog.'}
        </p>
      ) : (
        <ul className="divide-y divide-slate-100 border border-slate-200 rounded-xl bg-white">
          {grants.map((g) => {
            const Icon = TYPE_ICONS[g.principal_type] ?? Users;
            return (
              <li key={g.principal} className={`flex flex-col sm:flex-row sm:items-start gap-2 px-4 py-3 ${g.yours ? 'bg-emerald-50/40' : ''}`}>
                <div className="flex items-center gap-2 sm:w-64 shrink-0 min-w-0">
                  <Icon className="w-4 h-4 text-slate-400 shrink-0" aria-label={TYPE_LABELS[g.principal_type]} />
                  <span className="text-sm font-semibold text-slate-800 truncate" title={g.principal}>{g.display_name}</span>
                  {g.yours && (
                    <span className="text-[10px] font-bold uppercase tracking-wider px-1.5 py-0.5 rounded border bg-emerald-50 text-emerald-700 border-emerald-200 shrink-0">
                      {g.principal_type === 'user' ? 'You' : 'Your group'}
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {g.privileges.map((p) => (
                    <span
                      key={privilegeText(p)}
                      className={`text-[11px] px-2 py-0.5 rounded-md border font-medium ${
                        p.privilege === 'SELECT' || p.privilege === 'ALL PRIVILEGES'
                          ? 'bg-blue-50 text-blue-800 border-blue-100'
                          : 'bg-slate-50 text-slate-600 border-slate-200'
                      }`}
                    >
                      {p.privilege}
                      {p.inherited_from && <span className="font-normal text-slate-500"> · from {p.inherited_from}</span>}
                    </span>
                  ))}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

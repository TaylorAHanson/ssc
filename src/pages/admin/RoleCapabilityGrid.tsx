import { Fragment, useEffect, useState } from 'react';
import { ArrowRight, Check, Loader2, Lock, RotateCcw } from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '../../components/ui/card';
import { Button } from '../../components/ui/button';
import type { CapabilityGrid, CapabilityInfo } from '../../types';
import { userService } from '../../services/userService';
import { useUserStore } from '../../stores/userStore';
import { errorMessage } from '../../lib/errors';

const SUPER_ADMIN = 'Super Admin';

/** Roles besides Super Admin, in the grid's column order. */
const withoutSuper = (roles: string[], order: string[]) =>
    order.filter((r) => r !== SUPER_ADMIN && roles.includes(r));

const sameRoles = (a: string[], b: string[]) => a.length === b.length && a.every((r) => b.includes(r));

const formatWhen = (iso?: string | null) => {
    if (!iso) return '';
    const d = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : `${iso}Z`);
    return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
};

/** The Role Permissions settings page: loads the grid and links back to Role Mappings. */
export const RolePermissions = ({ onOpenMappings }: { onOpenMappings: () => void }) => {
    const [grid, setGrid] = useState<CapabilityGrid | null>(null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        userService
            .getCapabilityGrid()
            .then(setGrid)
            .catch((err) => setError(errorMessage(err, 'Failed to load role capabilities')));
    }, []);

    if (error) {
        return (
            <div className="bg-red-50 border border-red-200 text-red-700 p-4 rounded-lg">
                Couldn't load what each role can do: {error}
            </div>
        );
    }
    if (!grid) {
        return (
            <div className="flex justify-center items-center h-64">
                <Loader2 className="w-8 h-8 animate-spin text-primary" />
            </div>
        );
    }
    return <RoleCapabilityGrid grid={grid} onGridChange={setGrid} onOpenMappings={onOpenMappings} />;
};

/**
 * "What each role can do", built from GET /roles/capabilities. People who may manage roles
 * tick and untick roles here; changes are saved together and can be reset to the defaults.
 */
export const RoleCapabilityGrid = ({
    grid,
    onGridChange,
    onOpenMappings,
}: {
    grid: CapabilityGrid;
    onGridChange?: (grid: CapabilityGrid) => void;
    onOpenMappings?: () => void;
}) => {
    const canEdit = grid.can_manage_roles && !!onGridChange;
    const roleOrder = grid.roles.map((r) => r.label);
    const editable = new Set(grid.editable_roles ?? []);
    // Capability id -> the roles (besides Super Admin) it would hold once saved.
    const [draft, setDraft] = useState<Record<string, string[]>>({});
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const groups = grid.groups.filter((g) => grid.capabilities.some((c) => c.group === g));
    const pendingCount = Object.keys(draft).length;
    const customizedCount = grid.capabilities.filter((c) => c.customized).length;

    // One footnote per setting that adds roles to a capability, numbered in table order.
    const footnotes: { key: string; label: string; current: string[] }[] = [];
    for (const group of groups) {
        for (const cap of grid.capabilities) {
            const extra = cap.also_from_setting;
            if (cap.group === group && extra && !footnotes.some((f) => f.key === extra.key)) {
                footnotes.push({ key: extra.key, label: extra.label, current: extra.current_roles });
            }
        }
    }
    const footnoteFor = (key: string) => footnotes.findIndex((f) => f.key === key) + 1;

    const savedRoles = (cap: CapabilityInfo) => withoutSuper(cap.roles, roleOrder);
    const shownRoles = (cap: CapabilityInfo) => draft[cap.id] ?? savedRoles(cap);

    const toggle = (cap: CapabilityInfo, role: string) => {
        const current = shownRoles(cap);
        const next = current.includes(role)
            ? current.filter((r) => r !== role)
            : withoutSuper([...current, role], roleOrder);
        setDraft((d) => {
            const copy = { ...d };
            if (sameRoles(next, savedRoles(cap))) delete copy[cap.id];
            else copy[cap.id] = next;
            return copy;
        });
        setError(null);
    };

    const afterSave = (next: CapabilityGrid) => {
        onGridChange?.(next);
        // Your own permissions may have changed; refresh what the navigation shows.
        void useUserStore.getState().fetchCurrentUser();
    };

    const run = async (action: () => Promise<CapabilityGrid>, clear: (d: Record<string, string[]>) => Record<string, string[]>) => {
        setBusy(true);
        setError(null);
        try {
            afterSave(await action());
            setDraft(clear);
        } catch (err) {
            setError(errorMessage(err, 'The change could not be saved'));
        } finally {
            setBusy(false);
        }
    };

    const save = () => run(() => userService.updateCapabilityRoles(draft), () => ({}));

    const resetOne = (cap: CapabilityInfo) =>
        run(() => userService.resetCapabilityRoles([cap.id]), (d) => {
            const copy = { ...d };
            delete copy[cap.id];
            return copy;
        });

    const resetAll = () => {
        if (!confirm(`Put all ${customizedCount} changed permission(s) back to their defaults?`)) return;
        void run(() => userService.resetCapabilityRoles(), () => ({}));
    };

    return (
        <Card>
            <CardHeader>
                <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                        <CardTitle>What each role can do</CardTitle>
                        <p className="text-sm text-gray-500">
                            Super Admin holds every permission except acting on approval steps addressed to another
                            role, which it can only do through the break-glass override when that's turned on. A
                            person with several roles gets everything each of them allows.{' '}
                            {canEdit
                                ? 'Tick or untick a box, then save. Highlighted boxes differ from the default.'
                                : 'Only a Super Admin can change these.'}
                        </p>
                    </div>
                    {canEdit && (
                        <div className="flex flex-wrap items-center gap-2">
                            {customizedCount > 0 && pendingCount === 0 && (
                                <Button variant="outline" size="sm" onClick={resetAll} disabled={busy}>
                                    <RotateCcw className="w-4 h-4 mr-1" /> Reset all to defaults
                                </Button>
                            )}
                            {pendingCount > 0 && (
                                <>
                                    <Button variant="outline" size="sm" onClick={() => setDraft({})} disabled={busy}>
                                        Discard
                                    </Button>
                                    <Button size="sm" onClick={() => void save()} disabled={busy}>
                                        {busy && <Loader2 className="w-4 h-4 mr-1 animate-spin" />}
                                        Save {pendingCount} change{pendingCount === 1 ? '' : 's'}
                                    </Button>
                                </>
                            )}
                        </div>
                    )}
                </div>
                {onOpenMappings && (
                    <button
                        type="button"
                        onClick={onOpenMappings}
                        className="inline-flex items-center gap-1 text-sm font-medium text-primary hover:underline self-start"
                    >
                        Change who holds a role in Role Mappings <ArrowRight className="w-3.5 h-3.5" />
                    </button>
                )}
                {error && (
                    <div className="mt-2 rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-700">{error}</div>
                )}
            </CardHeader>
            <CardContent>
                <div className="overflow-x-auto">
                    <table className="w-full text-sm text-left">
                        <thead className="text-xs text-gray-700 bg-gray-50 border-b">
                            <tr>
                                <th className="px-4 py-3 font-medium min-w-[260px]">Permission</th>
                                {grid.roles.map((role) => (
                                    <th
                                        key={role.key}
                                        className="px-2 py-3 font-medium text-center whitespace-nowrap"
                                        title={role.description}
                                    >
                                        {role.label}
                                    </th>
                                ))}
                            </tr>
                        </thead>
                        <tbody>
                            {groups.map((group) => (
                                <Fragment key={group}>
                                    <tr className="bg-gray-50/60 border-b">
                                        <td
                                            colSpan={grid.roles.length + 1}
                                            className="px-4 py-2 text-xs font-bold uppercase tracking-wider text-gray-500"
                                        >
                                            {group}
                                        </td>
                                    </tr>
                                    {grid.capabilities.filter((c) => c.group === group).map((cap) => {
                                        const extra = cap.also_from_setting;
                                        const mark = extra ? footnoteFor(extra.key) : null;
                                        const rowEditable = canEdit && !cap.locked_reason;
                                        const shown = shownRoles(cap);
                                        const pending = cap.id in draft;
                                        return (
                                            <tr key={cap.id} className="bg-white border-b">
                                                <td className="px-4 py-3">
                                                    <div className="flex items-start justify-between gap-2">
                                                        <div>
                                                            <div className="font-medium text-gray-900">
                                                                {cap.label}
                                                                {mark !== null && <sup className="ml-0.5 text-primary">{mark}</sup>}
                                                                {cap.customized && (
                                                                    <span className="ml-2 rounded-full border border-amber-200 bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-amber-700">
                                                                        Changed
                                                                    </span>
                                                                )}
                                                                {pending && (
                                                                    <span className="ml-2 rounded-full border border-blue-200 bg-blue-50 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-blue-700">
                                                                        Unsaved
                                                                    </span>
                                                                )}
                                                            </div>
                                                            <div className="text-xs text-gray-500">{cap.description}</div>
                                                            {cap.note && <div className="text-xs text-gray-400 mt-0.5">{cap.note}</div>}
                                                            {canEdit && cap.locked_reason && (
                                                                <div className="text-xs text-gray-400 mt-0.5 flex items-center gap-1">
                                                                    <Lock className="w-3 h-3" /> {cap.locked_reason}
                                                                </div>
                                                            )}
                                                            {cap.customized && (
                                                                <div className="text-xs text-amber-700 mt-0.5">
                                                                    Default: {cap.default_roles.join(', ')}
                                                                </div>
                                                            )}
                                                        </div>
                                                        {rowEditable && cap.customized && (
                                                            <Button
                                                                variant="ghost"
                                                                size="sm"
                                                                onClick={() => void resetOne(cap)}
                                                                disabled={busy}
                                                                title="Put this permission back to its default"
                                                            >
                                                                <RotateCcw className="w-3.5 h-3.5 mr-1" /> Reset
                                                            </Button>
                                                        )}
                                                    </div>
                                                </td>
                                                {grid.roles.map((role) => {
                                                    const isSuper = role.label === SUPER_ADMIN;
                                                    // Super Admin holds everything except approval steps addressed to another role.
                                                    const superHolds = cap.roles.includes(SUPER_ADMIN);
                                                    const holds = isSuper ? superHolds : shown.includes(role.label);
                                                    const fromSetting =
                                                        !holds && !!extra && extra.current_roles.includes(role.label);
                                                    const isDefault = isSuper ? superHolds : cap.default_roles.includes(role.label);
                                                    const differs = !isSuper && holds !== isDefault;
                                                    const cellTitle = isSuper
                                                        ? superHolds
                                                            ? 'Super Admin always holds this permission'
                                                            : 'Super Admin acts on these only through break-glass, when that setting is on'
                                                        : fromSetting
                                                            ? `Granted by the setting “${extra?.label}” (Admin → Settings)`
                                                            : differs
                                                                ? `Changed from the default (default: ${isDefault ? 'on' : 'off'})`
                                                                : undefined;
                                                    const label = `${role.label} can ${cap.label.toLowerCase()}`;
                                                    if (rowEditable && (isSuper || editable.has(role.label))) {
                                                        return (
                                                            <td
                                                                key={role.key}
                                                                className={`px-2 py-3 text-center ${differs ? 'bg-amber-50' : ''}`}
                                                                title={cellTitle}
                                                            >
                                                                <input
                                                                    type="checkbox"
                                                                    className="h-4 w-4 accent-primary cursor-pointer disabled:cursor-not-allowed disabled:opacity-60"
                                                                    checked={holds || fromSetting}
                                                                    disabled={isSuper || fromSetting || busy}
                                                                    onChange={() => toggle(cap, role.label)}
                                                                    aria-label={label}
                                                                />
                                                            </td>
                                                        );
                                                    }
                                                    return (
                                                        <td
                                                            key={role.key}
                                                            className={`px-2 py-3 text-center ${differs ? 'bg-amber-50' : ''}`}
                                                            title={cellTitle}
                                                        >
                                                            {holds ? (
                                                                <Check className="w-4 h-4 text-success inline" aria-label={label} />
                                                            ) : (
                                                                <span className="text-gray-300" aria-hidden>·</span>
                                                            )}
                                                        </td>
                                                    );
                                                })}
                                            </tr>
                                        );
                                    })}
                                </Fragment>
                            ))}
                        </tbody>
                    </table>
                </div>
                {footnotes.length > 0 && (
                    <ol className="mt-4 space-y-1 text-xs text-gray-500">
                        {footnotes.map((f, i) => (
                            <li key={f.key}>
                                <sup className="text-primary mr-1">{i + 1}</sup>
                                Plus the roles in the setting “{f.label}” (Admin → Settings):{' '}
                                {f.current.length ? f.current.join(', ') : 'none right now'}.
                            </li>
                        ))}
                    </ol>
                )}
                {(grid.recent_changes ?? []).length > 0 && (
                    <details className="mt-4 text-sm">
                        <summary className="cursor-pointer font-medium text-gray-700">Recent permission changes</summary>
                        <ul className="mt-2 divide-y divide-gray-100">
                            {grid.recent_changes.map((c) => (
                                <li key={c.id} className="py-2 text-xs text-gray-600">
                                    <span className="font-medium text-gray-900">{c.capability_label}</span>{' '}
                                    {c.action === 'reset' ? 'reset to default' : 'changed'}:{' '}
                                    {c.roles_before.length ? c.roles_before.join(', ') : 'Super Admin only'} →{' '}
                                    {c.roles_after.length ? c.roles_after.join(', ') : 'Super Admin only'}
                                    <span className="text-gray-400">
                                        {' '}· {c.changed_by || 'unknown'} · {formatWhen(c.changed_at)}
                                    </span>
                                </li>
                            ))}
                        </ul>
                    </details>
                )}
            </CardContent>
        </Card>
    );
};

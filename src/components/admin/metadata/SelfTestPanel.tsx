import { useCallback, useEffect, useMemo, useState } from 'react';
import { CheckCircle2, CircleDashed, Download, Loader2, MinusCircle, Play, RefreshCw, TriangleAlert, XCircle } from 'lucide-react';
import {
  downloadSelfTestReport,
  getSelfTest,
  getSelfTestDefaults,
  listSelfTests,
  recheckSelfTest,
  startSelfTest,
  type SelfTestCheck,
  type SelfTestCheckStatus,
  type SelfTestRun,
  type SelfTestStage,
  type SelfTestVerdict,
} from '../../../services/metadataSelfTestApi';
import { errorMessage } from '../../../lib/errors';
import { Button } from '../../ui/button';
import { Badge, EmptyState, ErrorBanner, Modal, Notice, Skeleton, type Tone } from '../../rbac/ui';
import { useMetadata } from './context';
import { formatTime } from './format';
import { useAsync } from './useAsync';

const STAGES: { key: SelfTestStage; title: string; hint: string }[] = [
  { key: 'gates', title: '1. Gates', hint: 'Settings, scope and the service principal’s real grants. Read only.' },
  { key: 'blast_radius', title: '2. Blast radius', hint: 'A report-only check of the catalog: what enforcement would change right now.' },
  { key: 'write_test', title: '3. Write test', hint: 'A scratch table, created as you, tagged, synced, read back, then removed and dropped.' },
  { key: 'independent', title: '4. Independent check', hint: 'The SQL the service principal actually ran, from system.query.history.' },
];

const STATUS: Record<SelfTestCheckStatus, { tone: Tone; label: string; icon: typeof CheckCircle2; color: string }> = {
  pass: { tone: 'green', label: 'Pass', icon: CheckCircle2, color: 'text-green-600' },
  warn: { tone: 'amber', label: 'Warning', icon: TriangleAlert, color: 'text-amber-600' },
  fail: { tone: 'red', label: 'Fail', icon: XCircle, color: 'text-red-600' },
  skip: { tone: 'gray', label: 'Skipped', icon: MinusCircle, color: 'text-gray-400' },
  pending: { tone: 'gray', label: 'Not run yet', icon: CircleDashed, color: 'text-gray-300' },
  running: { tone: 'blue', label: 'Running', icon: Loader2, color: 'text-blue-600 animate-spin' },
};

const VERDICT: Record<SelfTestVerdict, { kind: 'success' | 'warn' | 'error' | 'info'; title: string }> = {
  pass: { kind: 'success', title: 'Pass: this deployment writes only where it should' },
  pass_with_warnings: { kind: 'warn', title: 'Pass with warnings' },
  fail: { kind: 'error', title: 'Fail: don’t widen enforcement' },
  incomplete: { kind: 'info', title: 'Incomplete' },
};

/** Super Admins: prove, in this deployment, that syncing writes only to the enforced schemas. */
export function SelfTestPanel() {
  const { notify } = useMetadata();
  const [selected, setSelected] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [tick, setTick] = useState(0);
  const loadDefaults = useCallback(() => getSelfTestDefaults(), []);
  const defaults = useAsync(loadDefaults, { token: tick });
  const loadRuns = useCallback(() => listSelfTests(), []);
  const runs = useAsync(loadRuns, { keepPrevious: true, token: tick });
  const shownId = selected ?? defaults.data?.running_id ?? runs.data?.[0]?.id ?? null;
  const loadRun = useMemo(() => (shownId ? () => getSelfTest(shownId) : null), [shownId]);
  const run = useAsync(loadRun, { keepPrevious: true, token: tick });
  const running = run.data?.state === 'running';

  useEffect(() => {
    if (!running) return;
    const id = window.setInterval(() => setTick((t) => t + 1), 3000);
    return () => window.clearInterval(id);
  }, [running]);

  const start = async (options: Parameters<typeof startSelfTest>[0]) => {
    try {
      const started = await startSelfTest(options);
      setSelected(started.id);
      setConfirming(false);
      setTick((t) => t + 1);
      notify('Self-test started. You can leave this page; it keeps running.');
    } catch (e) {
      notify(errorMessage(e, 'Couldn’t start the self-test'), { kind: 'error' });
    }
  };

  const recheck = async () => {
    if (!run.data) return;
    try {
      await recheckSelfTest(run.data.id);
      setTick((t) => t + 1);
    } catch (e) {
      notify(errorMessage(e, 'Couldn’t check again'), { kind: 'error' });
    }
  };

  const download = async () => {
    if (!run.data) return;
    try {
      await downloadSelfTestReport(run.data.id);
    } catch (e) {
      notify(errorMessage(e, 'Couldn’t download the report'), { kind: 'error' });
    }
  };

  if (defaults.error) return <ErrorBanner message={errorMessage(defaults.error, 'Couldn’t load the self-test')} onRetry={defaults.reload} />;
  if (!defaults.data) return <Skeleton rows={3} />;
  const d = defaults.data;
  const anyRunning = running || !!d.running_id;

  return (
    <div className="space-y-4">
      <p className="max-w-3xl text-sm text-gray-600">
        Checks this deployment as it’s configured right now and never changes a setting. It reads the scope and the
        governance service principal’s grants, runs a report-only check of the test catalog, then creates a scratch
        table <em>as you</em> in the test schema, tags it, syncs it, reads it back from Unity Catalog, removes the
        values, stops managing it and drops it. Expect about {d.quiet_minutes + 5} minutes: syncing waits{' '}
        {d.quiet_minutes} minute(s) before touching any new table.
      </p>

      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" className="gap-1.5" disabled={anyRunning || d.schema_choices.length === 0} onClick={() => setConfirming(true)}>
          {anyRunning ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
          {anyRunning ? 'Self-test running…' : 'Run self-test'}
        </Button>
        {(runs.data?.length ?? 0) > 0 && (
          <select
            aria-label="Earlier self-tests"
            className="rounded-md border border-gray-300 px-2 py-1 text-sm"
            value={shownId ?? ''}
            onChange={(e) => setSelected(e.target.value)}
          >
            {runs.data!.map((r) => (
              <option key={r.id} value={r.id}>
                {formatTime(r.started_at)} · {r.schema_name} · {r.state === 'running' ? 'running' : VERDICT[r.verdict ?? 'incomplete'].title.split(':')[0]}
              </option>
            ))}
          </select>
        )}
      </div>

      {d.schema_choices.length === 0 && (
        <Notice kind="warn" title="No schema to test in">
          The write test needs one schema listed by name under <strong>Enforce only in these schemas</strong> (for
          example <code>sales_dev.bronze</code>), with <strong>Reconcile mode</strong> on enforce. Patterns and{' '}
          <code>*</code> can’t be used for the test table.
        </Notice>
      )}

      {run.error ? <ErrorBanner message={errorMessage(run.error, 'Couldn’t load the self-test')} onRetry={run.reload} /> : null}
      {!shownId && !run.data && <EmptyState title="No self-test has run here yet" />}
      {run.data && <RunView run={run.data} onRecheck={recheck} onDownload={download} />}

      {confirming && (
        <StartDialog
          schemas={d.schema_choices}
          suggestedForbidden={d.suggested_forbidden}
          removalLimit={d.removal_limit}
          quietMinutes={d.quiet_minutes}
          onCancel={() => setConfirming(false)}
          onStart={start}
        />
      )}
    </div>
  );
}

function RunView({ run, onRecheck, onDownload }: { run: SelfTestRun; onRecheck: () => void; onDownload: () => void }) {
  const history = run.checks.find((c) => c.id === 'i.history');
  const canRecheck = run.state !== 'running' && !!run.window_end && history && (history.status === 'pending' || history.status === 'warn');
  const verdict = run.verdict ? VERDICT[run.verdict] : null;
  return (
    <div className="space-y-3">
      {run.state === 'running' ? (
        <Notice kind="info" title="Running">
          <span className="inline-flex items-center gap-1.5">
            <Loader2 className="h-3.5 w-3.5 animate-spin" /> {run.progress || 'Working…'}
          </span>
        </Notice>
      ) : verdict ? (
        <Notice kind={verdict.kind} title={verdict.title}>
          {run.verdict_reason}
        </Notice>
      ) : null}
      {run.leftovers.length > 0 && (
        <Notice kind="error" title="Left behind">
          <ul className="list-disc pl-4">
            {run.leftovers.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        </Notice>
      )}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-gray-500">
        <span>Test schema <code>{run.options.schema_name}</code></span>
        {run.scratch_table && <span>Scratch table <code>{run.scratch_table}</code></span>}
        <span>Started {formatTime(run.started_at)} by {run.actor_display || run.actor}</span>
        {run.finished_at && <span>Finished {formatTime(run.finished_at)}</span>}
        <span className="ml-auto flex gap-2">
          {canRecheck && (
            <Button size="sm" variant="outline" className="gap-1.5" onClick={onRecheck}>
              <RefreshCw className="h-3.5 w-3.5" /> Check again
            </Button>
          )}
          <Button size="sm" variant="outline" className="gap-1.5" onClick={onDownload}>
            <Download className="h-3.5 w-3.5" /> Download report
          </Button>
        </span>
      </div>
      {STAGES.map((stage) => {
        const checks = run.checks.filter((c) => c.stage === stage.key);
        if (checks.length === 0) return null;
        return (
          <section key={stage.key} className="rounded-md border border-gray-200">
            <header className="border-b border-gray-100 bg-gray-50 px-3 py-2">
              <div className="text-sm font-medium text-gray-900">{stage.title}</div>
              <div className="text-xs text-gray-500">{stage.hint}</div>
            </header>
            <ul className="divide-y divide-gray-100">
              {checks.map((c) => (
                <CheckRow key={c.id} check={c} />
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}

function CheckRow({ check }: { check: SelfTestCheck }) {
  const s = STATUS[check.status];
  const Icon = s.icon;
  const open = check.status === 'fail' || check.status === 'warn';
  return (
    <li className="px-3 py-2">
      <div className="flex items-start gap-2">
        <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${s.color}`} aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm text-gray-900">{check.title}</span>
            <Badge tone={s.tone}>{s.label}</Badge>
          </div>
          {check.summary && <p className="mt-0.5 text-sm text-gray-600">{check.summary}</p>}
          {check.details.length > 0 && (
            <details open={open} className="mt-1">
              <summary className="cursor-pointer text-xs text-gray-500">
                {check.details.length} detail{check.details.length === 1 ? '' : 's'}
              </summary>
              <ul className="mt-1 max-h-72 space-y-0.5 overflow-auto rounded bg-gray-50 p-2 font-mono text-xs text-gray-700">
                {check.details.map((line, i) => (
                  <li key={i} className="break-all">
                    {line}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      </div>
    </li>
  );
}

function StartDialog({ schemas, suggestedForbidden, removalLimit, quietMinutes, onCancel, onStart }: {
  schemas: string[];
  suggestedForbidden: string[];
  removalLimit: number;
  quietMinutes: number;
  onCancel: () => void;
  onStart: (options: { schema_name: string; forbidden_catalogs: string[]; tag_key: string; test_removal_limit: boolean }) => Promise<void>;
}) {
  const [schema, setSchema] = useState(schemas[0] ?? '');
  const [forbidden, setForbidden] = useState(suggestedForbidden.join(', '));
  const [tagKey, setTagKey] = useState('mm_selftest');
  const [testLimit, setTestLimit] = useState(false);
  const [busy, setBusy] = useState(false);
  const forbiddenList = forbidden.split(',').map((s) => s.trim()).filter(Boolean);
  const testCatalog = schema.split('.')[0] ?? '';
  const clash = forbiddenList.filter((p) => globMatches(testCatalog, p));
  const go = async () => {
    setBusy(true);
    await onStart({
      schema_name: schema,
      forbidden_catalogs: forbiddenList,
      tag_key: tagKey.trim(),
      test_removal_limit: testLimit,
    });
    setBusy(false);
  };
  return (
    <Modal
      title="Run the Metadata Manager self-test"
      subtitle="Nothing outside the scratch table is written, and no setting is changed."
      onClose={onCancel}
      footer={
        <>
          <Button variant="outline" size="sm" onClick={onCancel} disabled={busy}>Cancel</Button>
          <Button size="sm" className="gap-1.5" onClick={go} disabled={busy || !schema || !tagKey.trim() || clash.length > 0}>
            {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />} Start
          </Button>
        </>
      }
    >
      <div className="space-y-4 text-sm">
        <label className="block space-y-1">
          <span className="font-medium text-gray-900">Test schema</span>
          <select className="w-full rounded-md border border-gray-300 px-2 py-1.5" value={schema} onChange={(e) => setSchema(e.target.value)}>
            {schemas.map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
          <span className="block text-xs text-gray-500">
            One of the enforced schemas. The scratch table <code>mm_selftest_…</code> is created here as you (you need
            CREATE TABLE) and dropped at the end.
          </span>
        </label>
        <label className="block space-y-1">
          <span className="font-medium text-gray-900">Catalogs this deployment must never be able to write</span>
          <input className="w-full rounded-md border border-gray-300 px-2 py-1.5" value={forbidden} onChange={(e) => setForbidden(e.target.value)} placeholder="*_prd, finance_prd" />
          <span className="block text-xs text-gray-500">
            Names or patterns, comma-separated. The test fails if they’re in this deployment’s scope or if the service
            principal holds a write grant on them. Suggested from your other environments.
          </span>
          {clash.length > 0 && (
            <span className="block text-xs text-red-700">
              {clash.join(', ')} matches <code>{testCatalog}</code>, the test schema’s own catalog, so the test would fail
              on its own scratch table. Remove it, or pick a test schema in a catalog this deployment is meant to write.
            </span>
          )}
        </label>
        <label className="block space-y-1">
          <span className="font-medium text-gray-900">Tag key for the scratch table</span>
          <input className="w-full rounded-md border border-gray-300 px-2 py-1.5" value={tagKey} onChange={(e) => setTagKey(e.target.value)} />
          <span className="block text-xs text-gray-500">If key policies allow only known keys, use one they allow.</span>
        </label>
        <label className="flex items-start gap-2">
          <input type="checkbox" className="mt-1" checked={testLimit} onChange={(e) => setTestLimit(e.target.checked)} />
          <span>
            <span className="font-medium text-gray-900">Test the removal limit</span>
            <span className="block text-xs text-gray-500">
              Max removals per hour is {removalLimit}. When removing the scratch table’s 3 values would go over it, the
              test lets the limit pause syncing, checks that nothing was written, then resumes only its own removals.
              Syncing is paused for everyone for those few seconds, and the governance group gets the usual “sync
              paused” email. Unticked, the removal step is skipped in that case and cleanup drops the table instead.
            </span>
          </span>
        </label>
        <Notice kind="info">
          Takes about {quietMinutes + 5} minutes. You can leave the page; come back to Sync &amp; admin to see the result.
        </Notice>
      </div>
    </Modal>
  );
}

/** Case-insensitive `*` / `?` glob match, as the backend's fnmatch does for catalog names. */
function globMatches(name: string, pattern: string): boolean {
  const source = pattern.toLowerCase().replace(/[.+^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.');
  return !!name && new RegExp(`^${source}$`).test(name.toLowerCase());
}

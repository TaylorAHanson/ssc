import { useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, Eye, Loader2, Upload, X } from 'lucide-react';
import { Button } from '../ui/button';
import { importToolRegistryBundle } from '../../services/api';
import type { ToolRegistryBundle, ToolRegistryImportReport } from '../../services/api';
import { errorMessage } from '../../lib/errors';

interface Props {
  onImported: () => void;
  onClose: () => void;
}

const show = (value: unknown) => (value === null || value === undefined ? '—' : JSON.stringify(value));

/** Inbound half of moving the Tool Registry's configuration between environments: paste or
 *  load a bundle exported elsewhere, preview what it changes, then apply it. Like the
 *  Workflow Studio import, but it only updates tools this environment already has and
 *  never deletes anything, so there is no prune option. */
export function ImportToolRegistryModal({ onImported, onClose }: Props) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState<'preview' | 'import' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<ToolRegistryImportReport | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const onFile = async (file: File) => {
    setText(await file.text());
    setError(null);
    setReport(null);
  };

  const run = async (dryRun: boolean) => {
    let bundle: ToolRegistryBundle;
    try {
      bundle = JSON.parse(text);
    } catch {
      setError('Pasted content is not valid JSON.');
      return;
    }
    setBusy(dryRun ? 'preview' : 'import');
    setError(null);
    setReport(null);
    try {
      const r = await importToolRegistryBundle(bundle, { dryRun });
      setReport(r);
      if (!dryRun && r.errors.length === 0) onImported();
    } catch (e) {
      setError(errorMessage(e, 'Import failed'));
    } finally {
      setBusy(null);
    }
  };

  const applied = report && !report.dry_run && report.errors.length === 0;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="bg-white rounded-xl shadow-xl w-full max-w-2xl max-h-[88vh] flex flex-col">
        <div className="flex items-center justify-between px-5 py-3 border-b border-gray-200">
          <div className="flex items-center gap-2">
            <Upload className="w-4 h-4 text-accent" />
            <h2 className="text-sm font-semibold">Import tool configuration</h2>
          </div>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-600" aria-label="Close">
            <X className="w-5 h-5" />
          </button>
        </div>

        <div className="p-5 space-y-3 overflow-y-auto">
          <p className="text-xs text-gray-500">
            Paste a bundle exported from another environment, or load a <code>.json</code> file. Tools are
            matched by name (MCP tools by source and name) and get the bundle's settings: where they're
            available, roles, identity, mutating and success check. Tools this environment doesn't have are
            skipped, and nothing is deleted. A missing MCP source is created; an existing one keeps its own
            server URL. Select <strong>Preview</strong> to see the changes first. If any entry is invalid,
            nothing is changed.
          </p>

          <div className="flex items-center gap-2">
            <input
              ref={fileRef}
              type="file"
              accept="application/json,.json"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) onFile(f);
              }}
            />
            <Button variant="outline" size="sm" onClick={() => fileRef.current?.click()}>
              <Upload className="w-3.5 h-3.5 mr-1" /> Load file
            </Button>
          </div>

          <textarea
            className="w-full h-40 border border-gray-300 rounded-md p-2 text-xs font-mono focus:outline-none focus:ring-2 focus:ring-accent"
            placeholder='{ "format": "selfservice.tool_registry/v1", "sources": [ ... ], "tools": [ ... ] }'
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setReport(null);
            }}
          />

          {error && (
            <div className="text-xs text-red-600 bg-red-50 border border-red-200 rounded-md px-3 py-2 flex items-start gap-2">
              <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" /> {error}
            </div>
          )}

          {report && (
            <div className="text-xs border border-gray-200 rounded-md divide-y divide-gray-100">
              {report.errors.length > 0 ? (
                <div className="px-3 py-1.5 text-red-600">
                  <div className="font-medium mb-1">Nothing was changed. Fix these entries and try again:</div>
                  {report.errors.map((e, i) => (
                    <div key={i}>{e.key ?? '(no name)'}: {e.error}</div>
                  ))}
                </div>
              ) : (
                <div className={`px-3 py-1.5 flex items-center gap-2 ${report.dry_run ? 'text-gray-700' : 'text-green-700'}`}>
                  {report.dry_run ? <Eye className="w-3.5 h-3.5" /> : <CheckCircle2 className="w-3.5 h-3.5" />}
                  {report.dry_run ? 'Would change' : 'Changed'} {report.updated.length} tool
                  {report.updated.length === 1 ? '' : 's'} · {report.unchanged} already match · {report.skipped.length} skipped
                  {report.sources_created.length > 0 && ` · ${report.sources_created.length} source(s) created`}
                </div>
              )}
              {report.errors.length === 0 && report.updated.length > 0 && (
                <div className="px-3 py-1.5 text-gray-700 max-h-48 overflow-y-auto space-y-1">
                  {report.updated.map((u) => (
                    <div key={u.tool}>
                      <span className="font-medium">{u.tool}</span>:{' '}
                      {u.changes.map((c) => `${c.field} ${show(c.from)} → ${show(c.to)}`).join('; ')}
                    </div>
                  ))}
                </div>
              )}
              {report.errors.length === 0 && (report.sources_created.length > 0 || report.sources_updated.length > 0) && (
                <div className="px-3 py-1.5 text-gray-700">
                  {report.sources_created.length > 0 && <div>New sources: {report.sources_created.join(', ')}</div>}
                  {report.sources_updated.map((s) => (
                    <div key={s.name}>Source {s.name}: {s.fields.join(', ')}</div>
                  ))}
                </div>
              )}
              {report.errors.length === 0 && report.skipped.length > 0 && (
                <div className="px-3 py-1.5 text-amber-800 max-h-32 overflow-y-auto">
                  {report.skipped.map((s) => (
                    <div key={s.tool}>Skipped {s.tool}: {s.reason}</div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 px-5 py-3 border-t border-gray-200">
          <Button variant="outline" onClick={onClose} disabled={busy !== null}>
            {applied ? 'Done' : 'Cancel'}
          </Button>
          <Button variant="outline" onClick={() => void run(true)} disabled={busy !== null || !text.trim()}>
            {busy === 'preview' ? <Loader2 className="w-4 h-4 mr-1 animate-spin" /> : <Eye className="w-4 h-4 mr-1" />}
            Preview
          </Button>
          <Button onClick={() => void run(false)} disabled={busy !== null || !text.trim() || !!applied}>
            {busy === 'import' ? <Loader2 className="w-4 h-4 mr-1 animate-spin" /> : <Upload className="w-4 h-4 mr-1" />}
            Import
          </Button>
        </div>
      </div>
    </div>
  );
}

export default ImportToolRegistryModal;

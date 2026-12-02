import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, CheckCircle2, Clock, Hand, Loader2, Undo2, X } from 'lucide-react';
import { Card, CardContent } from '../ui/card';
import { Button } from '../ui/button';
import { Textarea } from '../ui/textarea';
import { Label } from '../ui/label';
import { claimData, type ClaimOptions } from '../../services/api';
import { useClaimOptions } from './useClaimOptions';
import { ClaimTargetPicker } from './ClaimTargetPicker';
import { errorMessage } from '../../lib/errors';

const linkClass = 'inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline cursor-pointer';

/** The claim options of one asset and a way to re-read them after a request is filed. */
export interface ClaimState {
  options: ClaimOptions | null;
  reload: () => void;
}

interface ClaimPartProps {
  claim: ClaimState;
  /** Style of the "Claim this data" / "Release claim" button. */
  className?: string;
  iconClassName?: string;
}

/**
 * A pending or just-approved claim on this asset, linking to its request; nothing
 * otherwise. Detail panels show it in the header, beside the domain chips.
 */
export function ClaimStatus({ claim }: Pick<ClaimPartProps, 'claim'>) {
  const { options } = claim;
  if (!options) return null;

  if (options.pending) {
    const verb = options.pending.action === 'release' ? 'Release' : 'Claim';
    return (
      <Link
        to={`/requests/${options.pending.request_id}`}
        className="inline-flex items-center gap-1 text-xs font-medium text-amber-700 hover:underline"
        title={`${verb} requested for ${options.pending.subdomain ?? 'a subdomain'}; waiting for approval`}
      >
        <Clock className="w-3.5 h-3.5" /> {verb} pending
      </Link>
    );
  }

  if (options.awaiting_sync) {
    const failed = options.awaiting_sync.apply_status === 'failed';
    return (
      <Link
        to={`/requests/${options.awaiting_sync.request_id}`}
        className={`inline-flex items-center gap-1 text-xs font-medium hover:underline ${failed ? 'text-red-700' : 'text-green-700'}`}
        title={failed
          ? `Approved, but Unity Catalog refused the tag: ${options.awaiting_sync.apply_error ?? 'see the Metadata Manager sync history'}`
          : 'Approved. The catalog shows the change after the next data asset sync.'}
      >
        {failed ? <AlertTriangle className="w-3.5 h-3.5" /> : <CheckCircle2 className="w-3.5 h-3.5" />}
        {failed ? 'Claim not applied' : options.awaiting_sync.action === 'release' ? 'Release approved' : 'Claim approved'}
      </Link>
    );
  }
  return null;
}

/**
 * The "Claim this data" / "Release claim" button and its dialog; nothing while a
 * claim is pending or when neither applies. Detail panels put it in the action bar.
 */
export function ClaimAction({ claim, className = linkClass, iconClassName = 'w-3.5 h-3.5' }: ClaimPartProps) {
  const { options, reload } = claim;
  const [open, setOpen] = useState(false);
  if (!options || options.pending || options.awaiting_sync) return null;

  const canRelease = options.action === 'release' && options.subdomains.some((s) => s.releasable);
  const canClaim = options.action === 'claim' && options.targets.length > 0;
  if (!canClaim && !canRelease) return null;

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className={className}
        title={canClaim
          ? 'This data is in no subdomain yet. Claim it for a subdomain you own.'
          : 'Take this data out of your subdomain, back to its domain.'}
      >
        {canClaim ? <Hand className={iconClassName} /> : <Undo2 className={iconClassName} />}
        {canClaim ? 'Claim this data' : 'Release claim'}
      </button>
      {open && (
        <ClaimDataModal
          options={options}
          onClose={() => setOpen(false)}
          onFiled={reload}
        />
      )}
    </>
  );
}

interface ClaimDataProps {
  /** The asset's id (its `catalog.schema.table` name). */
  assetId: string;
}

/**
 * "Claim this data" / "Release claim" for a table, view or metric view on the catalog page.
 *
 * Data directly in a domain (or in Other) has no subdomain, so nobody below the domain owner answers
 * for it. Claiming files a request to tag it into a subdomain the user owns (or one nobody owns, which
 * makes them its owner); releasing files one to take it out again. The domain's owners approve.
 * Detail panels use `useClaimOptions` with `ClaimStatus` and `ClaimAction` to place the two apart.
 */
export function ClaimData({ assetId }: ClaimDataProps) {
  const claim = useClaimOptions(assetId);
  return (
    <>
      <ClaimStatus claim={claim} />
      <ClaimAction claim={claim} />
    </>
  );
}

interface ClaimDataModalProps {
  options: ClaimOptions;
  onClose: () => void;
  /** Called after a request is filed, so the button can show it's pending. */
  onFiled: () => void;
}

function ClaimDataModal({ options, onClose, onFiled }: ClaimDataModalProps) {
  const releasing = options.action === 'release';
  const releaseChoices = options.subdomains.map((s) => ({ key: s.tag_key, label: s.tag_key, disabled: !s.releasable, note: s.why_not }));
  // Release preselects the first it can; a claim preselects only when exactly
  // one subdomain is yours (a guess among hundreds would be easy to miss).
  const mine = options.targets.filter((t) => t.claimable && t.yours);
  const first = releasing
    ? releaseChoices.find((c) => !c.disabled)?.key ?? ''
    : mine.length === 1 ? mine[0].tag_key : '';
  const [choice, setChoice] = useState(first);
  const [reason, setReason] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filed, setFiled] = useState<string | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  const submit = async () => {
    if (!choice) return;
    setSubmitting(true);
    setError(null);
    try {
      const result = await claimData(options.asset_id, releasing ? 'release' : 'claim', choice, reason.trim() || undefined);
      setFiled(result.request_id);
      onFiled();
    } catch (e) {
      setError(errorMessage(e, 'Could not send the request. Please try again.'));
    } finally {
      setSubmitting(false);
    }
  };

  const title = releasing ? 'Release claim' : 'Claim this data';
  const domainLabels = options.domains.map((d) => d.label).join(', ');

  return (
    <div
      className="fixed inset-0 bg-black/50 flex items-center justify-center z-[100] p-4 animate-in fade-in duration-200"
      role="dialog"
      aria-modal="true"
      aria-label={title}
    >
      <Card className="w-full max-w-lg shadow-xl animate-in zoom-in-95 duration-200 max-h-[90vh] flex flex-col">
        <div className="flex items-center justify-between px-6 py-4 border-b">
          <h2 className="text-lg font-semibold text-gray-900 flex items-center gap-2">
            {releasing ? <Undo2 className="w-4 h-4 text-primary" /> : <Hand className="w-4 h-4 text-primary" />} {title}
          </h2>
          <button type="button" onClick={onClose} className="text-gray-400 hover:text-gray-600 transition-colors" aria-label="Close">
            <X className="w-5 h-5" />
          </button>
        </div>

        <CardContent className="p-6 space-y-4 overflow-y-auto">
          {filed ? (
            <div className="py-6 text-center">
              <CheckCircle2 className="w-12 h-12 text-green-500 mx-auto mb-3" />
              <p className="text-base font-medium text-gray-900">Request sent</p>
              <p className="text-sm text-gray-500 mt-1">
                {releasing
                  ? 'Once it goes through, this data moves back to its domain.'
                  : 'The domain’s owners approve it, unless you are one. Once approved, this data moves into the subdomain.'}{' '}
                <Link to={`/requests/${filed}`} className="text-primary hover:underline">Follow the request</Link>.
              </p>
            </div>
          ) : (
            <>
              <p className="text-sm text-gray-600">
                {releasing ? (
                  <>Take <span className="font-mono text-gray-900 break-all">{options.asset_id}</span> out of its subdomain.
                    It stays in {domainLabels || 'its domain'}, with no subdomain. The subdomain’s owners don’t change.</>
                ) : (
                  <><span className="font-mono text-gray-900 break-all">{options.asset_id}</span> is
                    {domainLabels ? <> in {domainLabels} but</> : null} not in a subdomain yet, so nobody below the domain
                    owner answers for it. Choose the subdomain it belongs to. It gets that subdomain’s tag, and its owners
                    become the data’s owners.</>
                )}
              </p>
              {releasing ? (
                <fieldset className="space-y-2">
                  <legend className="text-sm font-medium text-gray-900 mb-1">Subdomain</legend>
                  {releaseChoices.map((c) => (
                    <label
                      key={c.key}
                      className={`flex items-start gap-2 rounded-md border px-3 py-2 text-sm ${
                        c.disabled ? 'opacity-60 cursor-not-allowed' : 'cursor-pointer hover:bg-gray-50'
                      } ${choice === c.key ? 'border-primary bg-primary/5' : 'border-gray-200'}`}
                    >
                      <input
                        type="radio"
                        name="claim-subdomain"
                        value={c.key}
                        checked={choice === c.key}
                        disabled={c.disabled}
                        onChange={() => setChoice(c.key)}
                        className="mt-0.5"
                      />
                      <span className="min-w-0">
                        <span className="font-mono text-gray-900 break-all">{c.label}</span>
                        {c.note && <span className="block text-xs text-gray-500">{c.note}</span>}
                      </span>
                    </label>
                  ))}
                </fieldset>
              ) : (
                <ClaimTargetPicker targets={options.targets} value={choice} onChange={setChoice} />
              )}
              <div className="space-y-1.5">
                <Label htmlFor="claim-reason">Why (optional)</Label>
                <Textarea
                  id="claim-reason"
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  rows={3}
                  maxLength={1000}
                  placeholder={releasing ? 'e.g. Another team owns this now' : 'e.g. Our team builds and maintains this table'}
                />
              </div>
              {error && (
                <div className="rounded-md bg-red-50 border border-red-200 px-3 py-2 text-sm text-red-700">{error}</div>
              )}
            </>
          )}
        </CardContent>

        <div className="flex justify-end gap-3 px-6 py-4 border-t">
          {filed ? (
            <Button onClick={onClose}>Done</Button>
          ) : (
            <>
              <Button variant="outline" onClick={onClose} disabled={submitting}>
                Cancel
              </Button>
              <Button onClick={submit} disabled={submitting || !choice}>
                {submitting ? (
                  <span className="flex items-center gap-2">
                    <Loader2 className="w-4 h-4 animate-spin" /> Sending...
                  </span>
                ) : releasing ? 'Request release' : 'Request claim'}
              </Button>
            </>
          )}
        </div>
      </Card>
    </div>
  );
}

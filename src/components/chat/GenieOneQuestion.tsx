/**
 * The agent's suggested Genie One question, as a card: the question, Copy, and
 * (when the person can use a suitable workspace and the admin hasn't turned it
 * off) an "Ask in Genie One" link that opens that workspace's Genie One with the
 * question filled in. The backend picks the workspace (`/workspaces/genie-one-ask`).
 * See `genieOne.ts` for the link format and why it fails open.
 */
import { useEffect, useState } from 'react';
import { Check, Copy, ExternalLink, Sparkles } from 'lucide-react';
import { useBrandingStore } from '../../stores/brandingStore';
import { getGenieOneAskTarget, type GenieOneAskTarget } from '../../services/api';
import { genieOneAskUrl } from './genieOne';

// One lookup per page load, shared by every card: the workspace depends only on who's signed in.
let targetPromise: Promise<GenieOneAskTarget> | null = null;
const NO_TARGET: GenieOneAskTarget = { workspace: '', url: '' };

function loadTarget(): Promise<GenieOneAskTarget> {
    targetPromise ??= getGenieOneAskTarget().catch(() => {
        targetPromise = null; // try again on the next card
        return NO_TARGET;
    });
    return targetPromise;
}

export function GenieOneQuestion({ question }: { question: string }) {
    const prefill = useBrandingStore((s) => s.genieOnePrefill);
    const [copied, setCopied] = useState(false);
    const [target, setTarget] = useState<GenieOneAskTarget>(NO_TARGET);
    useEffect(() => {
        if (!prefill) return;
        let live = true;
        void loadTarget().then((t) => live && setTarget(t));
        return () => {
            live = false;
        };
    }, [prefill]);
    // A workspace's own Genie One: account-level Genie One has no address that asks a question.
    const askUrl = prefill ? genieOneAskUrl(target.url, question) : null;

    const copy = async () => {
        try {
            await navigator.clipboard.writeText(question);
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1500);
        } catch {
            /* clipboard blocked: the text is still selectable */
        }
    };

    return (
        <div className="not-prose my-2 rounded-xl border border-gray-200 bg-white px-3 py-2.5 shadow-sm">
            <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-gray-500">
                <Sparkles className="h-3.5 w-3.5" aria-hidden />
                Question for Genie One
            </div>
            <p className="mt-1 whitespace-pre-wrap text-sm text-gray-900 select-text">{question}</p>
            <div className="mt-2 flex flex-wrap items-center gap-2">
                {askUrl && (
                    <a
                        href={askUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        title={`Opens Genie One in ${target.workspace} in a new tab and asks this question`}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-white no-underline hover:opacity-90"
                    >
                        Ask in Genie One
                        <ExternalLink className="h-3.5 w-3.5" aria-hidden />
                    </a>
                )}
                <button
                    type="button"
                    onClick={() => void copy()}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50"
                >
                    {copied ? <Check className="h-3.5 w-3.5" aria-hidden /> : <Copy className="h-3.5 w-3.5" aria-hidden />}
                    {copied ? 'Copied' : 'Copy'}
                </button>
            </div>
        </div>
    );
}

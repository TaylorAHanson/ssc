/**
 * The agent's suggested Genie One question, as a card: the question, Copy, and
 * (when a Genie One address is set and the admin hasn't turned it off) an
 * "Ask in Genie One" link that opens Genie One with the question filled in.
 * See `genieOne.ts` for the link format and why it fails open.
 */
import { useState } from 'react';
import { Check, Copy, ExternalLink, Sparkles } from 'lucide-react';
import { useBrandingStore } from '../../stores/brandingStore';
import { genieOneAskUrl } from './genieOne';

export function GenieOneQuestion({ question }: { question: string }) {
    const baseUrl = useBrandingStore((s) => s.genieOneUrl);
    const prefill = useBrandingStore((s) => s.genieOnePrefill);
    const [copied, setCopied] = useState(false);
    const askUrl = prefill ? genieOneAskUrl(baseUrl, question) : null;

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
                        title="Opens Genie One in a new tab and asks this question"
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

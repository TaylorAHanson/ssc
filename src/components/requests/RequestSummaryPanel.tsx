import { CheckCircle2, MessageSquare } from 'lucide-react';
import type { ChatMessage, RequestSummary } from '../../types';
import { renderMarkdownSafe } from '../../lib/markdown';
import { cn } from '../../lib/utils';

/**
 * What the requester confirmed before submitting: the assistant's summary they
 * were asked to agree to, and their reply. This is what approvers get by
 * default; the chat itself is only on the request when the requester shared it.
 */
export function RequestSummaryPanel({
    summary,
    conversation,
    className,
}: {
    summary: RequestSummary;
    /** The shared chat, for places that don't show it elsewhere (the approval row). */
    conversation?: ChatMessage[];
    className?: string;
}) {
    const shared = !!summary.conversation_shared;
    return (
        <div className={cn('p-3 bg-white border border-gray-200 rounded-lg space-y-2', className)}>
            <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs font-semibold text-gray-500 uppercase tracking-wide flex items-center gap-1">
                    <CheckCircle2 className="w-3.5 h-3.5" />
                    What the requester confirmed
                </p>
                <span
                    className={cn(
                        'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium',
                        shared ? 'bg-indigo-50 text-indigo-700' : 'bg-gray-100 text-gray-600',
                    )}
                    title={
                        shared
                            ? 'The requester chose to share their chat with approvers.'
                            : 'The requester did not share their chat. Only this confirmation is kept.'
                    }
                >
                    <MessageSquare className="w-3 h-3" />
                    {shared ? 'Chat shared' : 'Chat not shared'}
                </span>
            </div>
            {summary.summary ? (
                // Model-written text that can quote the requester: render only via the safe renderer.
                <div
                    className="text-sm leading-relaxed prose prose-sm agent-prose max-w-none text-gray-900"
                    dangerouslySetInnerHTML={{ __html: renderMarkdownSafe(summary.summary) }}
                />
            ) : (
                <p className="text-sm text-gray-500 italic">No summary was recorded.</p>
            )}
            {summary.confirmation && (
                <p className="text-xs text-gray-600">
                    <span className="font-medium text-gray-700">They replied:</span> {summary.confirmation}
                </p>
            )}
            {shared && conversation && conversation.length > 0 && (
                <details className="group border-t border-gray-100 pt-2">
                    <summary className="cursor-pointer text-xs font-medium text-indigo-700 hover:underline">
                        Read the chat shared by the requester ({conversation.length} messages)
                    </summary>
                    <div className="mt-2 space-y-2 max-h-96 overflow-y-auto pr-1">
                        {conversation.map((message, idx) => {
                            const role = (message as unknown as { role?: string }).role;
                            const isUser = message.type === 'user' || role === 'user';
                            return (
                                <div key={idx} className={cn('text-sm', isUser ? 'pl-6' : 'pr-6')}>
                                    <p className="text-[10px] font-semibold uppercase tracking-wide text-gray-400">
                                        {isUser ? 'Requester' : 'Assistant'}
                                    </p>
                                    {isUser ? (
                                        <p className="whitespace-pre-wrap text-gray-800">{message.content}</p>
                                    ) : (
                                        <div
                                            className="prose prose-sm agent-prose max-w-none text-gray-800"
                                            dangerouslySetInnerHTML={{ __html: renderMarkdownSafe(message.content) }}
                                        />
                                    )}
                                </div>
                            );
                        })}
                    </div>
                </details>
            )}
        </div>
    );
}

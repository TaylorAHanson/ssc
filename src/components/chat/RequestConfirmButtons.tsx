import { Send, Share2 } from 'lucide-react';
import type { RequestConfirmation } from '../../lib/agentStream';

interface RequestConfirmButtonsProps {
    confirmation: RequestConfirmation;
    onSelect: (text: string) => void;
}

/**
 * The submit buttons under a request's confirm step. A click sends the button's
 * label as the user's message, like a suggestion chip. The backend reads that
 * label to decide whether the chat goes to approvers, so typing "yes" submits
 * without sharing.
 */
export function RequestConfirmButtons({ confirmation, onSelect }: RequestConfirmButtonsProps) {
    return (
        <div
            role="group"
            aria-label="Confirm your request"
            className="flex flex-col gap-2 max-w-[80%] animate-in fade-in slide-in-from-bottom-1 duration-300"
        >
            <div className="flex flex-wrap gap-2">
                <button
                    type="button"
                    onClick={() => onSelect(confirmation.submit_label)}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-primary px-3.5 py-2 text-[13px] font-semibold text-white shadow-sm transition-colors hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
                >
                    <Send className="w-3.5 h-3.5" />
                    {confirmation.submit_label}
                </button>
                <button
                    type="button"
                    onClick={() => onSelect(confirmation.share_label)}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-gray-300 bg-white px-3.5 py-2 text-[13px] font-medium text-gray-800 transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
                >
                    <Share2 className="w-3.5 h-3.5" />
                    {confirmation.share_label}
                </button>
            </div>
            {confirmation.hint && <p className="text-xs text-gray-500">{confirmation.hint}</p>}
        </div>
    );
}

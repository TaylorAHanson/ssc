/**
 * "Ask in Genie One" hand-off: the agent writes the question it suggests in a
 * fence tagged `genie-one`; the chat renders that fence as a card with Copy and,
 * when allowed, a link that opens Genie One with the question filled in.
 *
 * The link uses Genie One's `q` query parameter, which isn't documented and only
 * works on a workspace's own Genie One (`<host>/one/chat`): account-level Genie One
 * on accounts.cloud.databricks.com has no `/one/chat` page and returns 404. If
 * Genie One ever ignores it, the link still opens Genie One and the question is
 * still on the card to copy. An admin can turn the link off in Admin → Settings
 * (`links.genie_one_prefill`), which leaves Copy only.
 */

/** Fence tag the agent uses; keep in sync with `GENIE_ONE_FENCE` in backend prompts.py. */
export const GENIE_ONE_FENCE = 'genie-one';

/** Longest question we put in a link; the card still shows the whole text. */
export const MAX_LINK_QUESTION_CHARS = 500;

export type ContentSegment =
    | { kind: 'markdown'; text: string }
    | { kind: 'genie-one'; question: string };

// A closed fence, or one still open at the end of a streaming message.
const FENCE_RE = new RegExp(
    '```[ \\t]*' + GENIE_ONE_FENCE + '[ \\t]*\\r?\\n([\\s\\S]*?)(?:```[ \\t]*(?=\\r?\\n|$)|$(?![\\s\\S]))',
    'gi'
);

/** Split an agent message into markdown runs and Genie One question cards. */
export function splitGenieOneBlocks(content: string): ContentSegment[] {
    if (!content || !content.toLowerCase().includes('```' + GENIE_ONE_FENCE)) {
        return [{ kind: 'markdown', text: content }];
    }
    const segments: ContentSegment[] = [];
    let last = 0;
    for (const match of content.matchAll(FENCE_RE)) {
        const start = match.index ?? 0;
        if (start > last) segments.push({ kind: 'markdown', text: content.slice(last, start) });
        const question = match[1].trim();
        if (question) segments.push({ kind: 'genie-one', question });
        last = start + match[0].length;
    }
    if (last < content.length) segments.push({ kind: 'markdown', text: content.slice(last) });
    return segments;
}

/**
 * The Genie One address that asks `question`, or null when there's no usable
 * base address.
 *
 * `https://x/one?account_id=1` → `https://x/one/chat?account_id=1&q=...`;
 * `https://host/one?o=123` → `https://host/one/chat?o=123&q=...`. The base's
 * own query parameters (which pick the account or workspace) are kept.
 */
export function genieOneAskUrl(baseUrl: string, question: string): string | null {
    const raw = (baseUrl || '').trim();
    const q = question.trim().slice(0, MAX_LINK_QUESTION_CHARS);
    if (!raw || !q) return null;
    let url: URL;
    try {
        url = new URL(raw);
    } catch {
        return null;
    }
    if (url.protocol !== 'https:' && url.protocol !== 'http:') return null;
    const path = url.pathname.replace(/\/+$/, '');
    if (/\/one$/i.test(path)) url.pathname = `${path}/chat`;
    else if (!/\/one\/chat$/i.test(path)) return null; // not a Genie One address
    url.hash = '';
    url.searchParams.delete('q');
    // encodeURIComponent rather than searchParams.set: spaces become %20, not
    // '+', which every query parser reads the same way.
    const sep = url.search ? '&' : '?';
    return `${url.toString()}${sep}q=${encodeURIComponent(q)}`;
}

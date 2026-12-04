/**
 * Recent chats for the main agent chat (the "unified" surface).
 *
 * Transcripts already live on the server (see `lib/chatPersistence.ts`); this
 * store is the list of them shown in the sidebar, plus the actions that move
 * the main chat between them: start a new one, open an old one, rename, delete.
 *
 * "New chat" used to delete the conversation it cleared. It now keeps it, so
 * it shows up here; deleting is an explicit action on the list.
 */
import { create } from 'zustand';

import { api, type ChatSessionSummary } from '../services/api';
import {
    adoptSession,
    getSessionId,
    loadSessionMessages,
    onSessionSaved,
    rememberChosenTitle,
    startNewSession,
} from '../lib/chatPersistence';
import { FULL_CHAT_STORAGE_KEY, getChatInternals, useChatSessionStore } from './chatSessionStore';

const SURFACE = 'unified';
const PAGE_SIZE = 20;

interface ChatHistoryStore {
    /** Newest first. */
    sessions: ChatSessionSummary[];
    limit: number;
    hasMore: boolean;
    loading: boolean;
    loaded: boolean;
    error: string | null;
    /** The session the main chat is showing. */
    activeId: string;
    refresh: () => Promise<void>;
    showMore: () => Promise<void>;
    newChat: () => void;
    /** Load a stored conversation into the main chat. Resolves false if it's gone. */
    open: (sessionId: string) => Promise<boolean>;
    rename: (sessionId: string, title: string) => Promise<void>;
    remove: (sessionId: string) => Promise<void>;
}

function byNewest(a: ChatSessionSummary, b: ChatSessionSummary): number {
    return (b.updated_at ?? '').localeCompare(a.updated_at ?? '');
}

/** The titles the server holds are the ones every later save must repeat. */
function rememberTitles(sessions: ChatSessionSummary[]): void {
    sessions.forEach((s) => rememberChosenTitle(s.id, s.title));
}

export const useChatHistoryStore = create<ChatHistoryStore>((set, get) => {
    const upsert = (summary: ChatSessionSummary) => {
        if (summary.surface !== SURFACE) return;
        rememberChosenTitle(summary.id, summary.title);
        set((s) => ({
            sessions: [summary, ...s.sessions.filter((x) => x.id !== summary.id)].sort(byNewest),
        }));
    };
    // Every save of the main chat (first message, each turn, a rename) updates
    // the list in place, so a new chat appears as soon as it has a title.
    onSessionSaved(upsert);

    return {
        sessions: [],
        limit: PAGE_SIZE,
        hasMore: false,
        loading: false,
        loaded: false,
        error: null,
        activeId: getSessionId(FULL_CHAT_STORAGE_KEY),

        refresh: async () => {
            const { limit } = get();
            set({ loading: true, error: null, activeId: getSessionId(FULL_CHAT_STORAGE_KEY) });
            try {
                // One extra row tells us whether "Show more" has anything to show.
                const { sessions } = await api.listChatSessions(SURFACE, limit + 1);
                rememberTitles(sessions);
                set({
                    sessions: sessions.slice(0, limit),
                    hasMore: sessions.length > limit,
                    loaded: true,
                });
            } catch {
                set({ error: 'Could not load your recent chats.' });
            } finally {
                set({ loading: false });
            }
        },

        showMore: async () => {
            set((s) => ({ limit: s.limit + PAGE_SIZE }));
            await get().refresh();
        },

        newChat: () => {
            const id = startNewSession(FULL_CHAT_STORAGE_KEY);
            getChatInternals(FULL_CHAT_STORAGE_KEY).persistKey = FULL_CHAT_STORAGE_KEY;
            useChatSessionStore.getState().replaceSession(FULL_CHAT_STORAGE_KEY, []);
            set({ activeId: id });
        },

        open: async (sessionId) => {
            if (sessionId === get().activeId) return true;
            const messages = await loadSessionMessages(sessionId);
            if (!messages) {
                // Deleted elsewhere or expired: drop it from the list.
                set((s) => ({ sessions: s.sessions.filter((x) => x.id !== sessionId) }));
                return false;
            }
            adoptSession(FULL_CHAT_STORAGE_KEY, sessionId, messages);
            getChatInternals(FULL_CHAT_STORAGE_KEY).persistKey = FULL_CHAT_STORAGE_KEY;
            useChatSessionStore.getState().replaceSession(FULL_CHAT_STORAGE_KEY, messages);
            set({ activeId: sessionId });
            return true;
        },

        rename: async (sessionId, title) => {
            const name = title.trim();
            if (!name) return;
            const previous = get().sessions.find((s) => s.id === sessionId)?.title ?? null;
            rememberChosenTitle(sessionId, name);
            set((s) => ({
                sessions: s.sessions.map((x) => (x.id === sessionId ? { ...x, title: name } : x)),
            }));
            try {
                // Title-only: leaves the transcript and its place in the list alone.
                upsert(await api.renameChatSession(sessionId, name));
            } catch {
                rememberChosenTitle(sessionId, previous);
                set((s) => ({
                    sessions: s.sessions.map((x) => (x.id === sessionId ? { ...x, title: previous } : x)),
                    error: 'Could not rename that chat.',
                }));
            }
        },

        remove: async (sessionId) => {
            try {
                if (sessionId === get().activeId) {
                    // Deletes the server copy, drops any queued save of it, and
                    // starts the main chat on a fresh session.
                    getChatInternals(FULL_CHAT_STORAGE_KEY).persistKey = FULL_CHAT_STORAGE_KEY;
                    useChatSessionStore.getState().resetSession(FULL_CHAT_STORAGE_KEY);
                    set({ activeId: getSessionId(FULL_CHAT_STORAGE_KEY) });
                } else {
                    await api.deleteChatSession(sessionId);
                }
                rememberChosenTitle(sessionId, null);
                set((s) => ({ sessions: s.sessions.filter((x) => x.id !== sessionId) }));
            } catch {
                set({ error: 'Could not delete that chat.' });
            }
        },
    };
});

/**
 * Chat history: a clock button on the "<brand> Agent" sidebar row, beside
 * "New chat", that opens a dropdown of the user's recent conversations.
 *
 * Lists the user's main-chat conversations (newest first), opens one into the
 * chat on click, and offers rename / delete inline on each row. Only the main
 * chat has history; Discover's inline agent and the workflow-authoring
 * assistant keep a single conversation each.
 *
 * The dropdown is portalled to <body> with fixed positioning: the sidebar nav
 * scrolls, and an absolutely positioned panel inside it would be clipped.
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocation, useNavigate } from 'react-router-dom';
import { Check, History, Loader2, Pencil, Trash2, X } from 'lucide-react';

import { cn } from '../../lib/utils';
import { useChatHistoryStore } from '../../stores/chatHistoryStore';
import { FULL_CHAT_STORAGE_KEY, useChatSessionStore } from '../../stores/chatSessionStore';
import { useUserStore } from '../../stores/userStore';

/** Where the main chat lives. */
const CHAT_PATH = '/request';
const PANEL_WIDTH = 320;

interface RecentChatsButtonProps {
    /** Class for the trigger, so it matches the New chat button beside it. */
    className?: string;
}

export function RecentChatsButton({ className }: RecentChatsButtonProps) {
    const navigate = useNavigate();
    const location = useLocation();
    const userEmail = useUserStore((s) => s.currentUser?.email ?? '');
    const sessions = useChatHistoryStore((s) => s.sessions);
    const activeId = useChatHistoryStore((s) => s.activeId);
    const hasMore = useChatHistoryStore((s) => s.hasMore);
    const loading = useChatHistoryStore((s) => s.loading);
    const loaded = useChatHistoryStore((s) => s.loaded);
    const error = useChatHistoryStore((s) => s.error);
    const { refresh, showMore, open, rename, remove } = useChatHistoryStore.getState();
    // The open chat's first question, so a brand-new chat is listed right away
    // instead of after its first save comes back with a title.
    const activeFirstQuestion = useChatSessionStore(
        (s) =>
            (s.sessions[FULL_CHAT_STORAGE_KEY]?.messages ?? []).find((m) => m.kind === 'user') as
                | { content: string }
                | undefined,
    )?.content;

    const [isOpen, setIsOpen] = useState(false);
    const [pos, setPos] = useState<{ top: number; left: number } | null>(null);
    const [renaming, setRenaming] = useState<{ id: string; title: string } | null>(null);
    const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
    const [opening, setOpening] = useState<string | null>(null);
    const triggerRef = useRef<HTMLButtonElement | null>(null);
    const panelRef = useRef<HTMLDivElement | null>(null);
    // Enter, Escape and blur can all end one rename; only the first one counts.
    const renameSettled = useRef(true);

    useEffect(() => {
        if (userEmail) void refresh();
    }, [userEmail, refresh]);

    // Refresh whenever the dropdown opens, so another tab's chats show up.
    useEffect(() => {
        if (isOpen && userEmail) void refresh();
    }, [isOpen, userEmail, refresh]);

    const close = () => {
        setIsOpen(false);
        setConfirmDelete(null);
        setRenaming(null);
        renameSettled.current = true;
    };

    // Anchor the panel under the trigger, kept inside the viewport.
    useLayoutEffect(() => {
        if (!isOpen) return;
        const place = () => {
            const r = triggerRef.current?.getBoundingClientRect();
            if (!r) return;
            const left = Math.max(8, Math.min(r.right - PANEL_WIDTH, window.innerWidth - PANEL_WIDTH - 8));
            setPos({ top: r.bottom + 6, left });
        };
        place();
        window.addEventListener('resize', place);
        // Capture: the sidebar nav is the element that scrolls.
        window.addEventListener('scroll', place, true);
        return () => {
            window.removeEventListener('resize', place);
            window.removeEventListener('scroll', place, true);
        };
    }, [isOpen]);

    // Close on an outside click or Escape.
    useEffect(() => {
        if (!isOpen) return;
        const onClick = (e: MouseEvent) => {
            const t = e.target as Node;
            if (panelRef.current?.contains(t) || triggerRef.current?.contains(t)) return;
            close();
        };
        const onKey = (e: KeyboardEvent) => {
            if (e.key !== 'Escape') return;
            if (renaming || confirmDelete) {
                setRenaming(null);
                setConfirmDelete(null);
                renameSettled.current = true;
                return;
            }
            close();
            triggerRef.current?.focus();
        };
        document.addEventListener('mousedown', onClick);
        document.addEventListener('keydown', onKey);
        return () => {
            document.removeEventListener('mousedown', onClick);
            document.removeEventListener('keydown', onKey);
        };
    }, [isOpen, renaming, confirmDelete]);

    const listed = sessions.filter((s) => s.message_count > 0);
    const showProvisional = !!activeFirstQuestion && !listed.some((s) => s.id === activeId);
    const onChatPage = location.pathname === '/' || location.pathname === CHAT_PATH;

    const handleOpen = async (id: string) => {
        setOpening(id);
        try {
            await open(id);
        } finally {
            setOpening(null);
        }
        close();
        if (!onChatPage) navigate(CHAT_PATH);
    };

    const submitRename = async () => {
        if (!renaming || renameSettled.current) return;
        renameSettled.current = true;
        const { id, title } = renaming;
        setRenaming(null);
        await rename(id, title);
    };

    const rowClass = (active: boolean) =>
        cn(
            'w-full flex items-center rounded-md pl-3 pr-16 py-2 text-left text-[13px] transition-colors',
            active && onChatPage ? 'bg-blue-50 text-blue-800 font-medium' : 'text-gray-700 hover:bg-gray-50',
        );

    const panel =
        isOpen && pos
            ? createPortal(
                  <div
                      ref={panelRef}
                      id="sidebar-recent-chats"
                      role="dialog"
                      aria-label="Recent chats"
                      style={{ top: pos.top, left: pos.left, width: PANEL_WIDTH }}
                      className="fixed z-50 rounded-xl border border-gray-200 bg-white shadow-xl"
                  >
                      <div className="px-3 pt-3 pb-2 text-[11px] font-semibold uppercase tracking-wide text-gray-500">
                          Recent chats
                      </div>
                      <ul className="max-h-[60vh] overflow-y-auto px-1.5 pb-1.5 space-y-0.5">
                          {showProvisional && (
                              <li>
                                  <button
                                      type="button"
                                      onClick={() => {
                                          close();
                                          if (!onChatPage) navigate(CHAT_PATH);
                                      }}
                                      aria-current={onChatPage ? 'page' : undefined}
                                      className={rowClass(true)}
                                      title={activeFirstQuestion}
                                  >
                                      <span className="truncate">{activeFirstQuestion}</span>
                                  </button>
                              </li>
                          )}
                          {listed.map((s) => {
                              const title = s.title || 'Untitled chat';
                              const active = s.id === activeId;
                              if (renaming?.id === s.id) {
                                  return (
                                      <li key={s.id} className="px-1 py-0.5">
                                          <input
                                              autoFocus
                                              value={renaming.title}
                                              maxLength={120}
                                              aria-label="Chat name"
                                              onFocus={(e) => e.currentTarget.select()}
                                              onChange={(e) => setRenaming({ id: s.id, title: e.target.value })}
                                              onBlur={() => void submitRename()}
                                              onKeyDown={(e) => {
                                                  if (e.key === 'Enter') void submitRename();
                                              }}
                                              className="w-full rounded-md border border-blue-300 px-2.5 py-1.5 text-[13px] text-gray-900 outline-none ring-2 ring-blue-100"
                                          />
                                      </li>
                                  );
                              }
                              if (confirmDelete === s.id) {
                                  return (
                                      <li
                                          key={s.id}
                                          className="flex items-center gap-2 rounded-md bg-red-50 px-3 py-1.5 text-[13px]"
                                      >
                                          <span className="flex-1 truncate text-red-800">Delete &ldquo;{title}&rdquo;?</span>
                                          <button
                                              type="button"
                                              onClick={() => setConfirmDelete(null)}
                                              aria-label="Keep this chat"
                                              title="Cancel"
                                              className="rounded p-1 text-gray-500 hover:bg-white"
                                          >
                                              <X className="w-3.5 h-3.5" />
                                          </button>
                                          <button
                                              type="button"
                                              onClick={() => {
                                                  setConfirmDelete(null);
                                                  void remove(s.id);
                                              }}
                                              aria-label={`Delete ${title}`}
                                              title="Delete"
                                              className="rounded p-1 text-white bg-red-600 hover:bg-red-700"
                                          >
                                              <Check className="w-3.5 h-3.5" />
                                          </button>
                                      </li>
                                  );
                              }
                              return (
                                  <li key={s.id} className="relative group/chat">
                                      <button
                                          type="button"
                                          onClick={() => void handleOpen(s.id)}
                                          aria-current={active && onChatPage ? 'page' : undefined}
                                          className={rowClass(active)}
                                          title={title}
                                      >
                                          <span className="truncate flex-1">{title}</span>
                                          {opening === s.id && <Loader2 className="w-3 h-3 ml-1 shrink-0 animate-spin" />}
                                      </button>
                                      <div className="absolute right-1.5 top-1/2 -translate-y-1/2 flex gap-0.5 opacity-0 group-hover/chat:opacity-100 focus-within:opacity-100 transition-opacity">
                                          <button
                                              type="button"
                                              onClick={() => {
                                                  renameSettled.current = false;
                                                  setRenaming({ id: s.id, title: s.title ?? '' });
                                              }}
                                              aria-label={`Rename ${title}`}
                                              title="Rename"
                                              className="rounded p-1 text-gray-400 hover:text-gray-700 hover:bg-gray-100"
                                          >
                                              <Pencil className="w-3.5 h-3.5" />
                                          </button>
                                          <button
                                              type="button"
                                              onClick={() => setConfirmDelete(s.id)}
                                              aria-label={`Delete ${title}`}
                                              title="Delete"
                                              className="rounded p-1 text-gray-400 hover:text-red-600 hover:bg-red-50"
                                          >
                                              <Trash2 className="w-3.5 h-3.5" />
                                          </button>
                                      </div>
                                  </li>
                              );
                          })}
                          {loaded && listed.length === 0 && !showProvisional && (
                              <li className="px-3 py-2 text-[13px] text-gray-500">
                                  No chats yet. Your conversations will show up here.
                              </li>
                          )}
                          {!loaded && loading && <li className="px-3 py-2 text-[13px] text-gray-500">Loading…</li>}
                          {error && <li className="px-3 py-2 text-[13px] text-red-600">{error}</li>}
                          {hasMore && (
                              <li>
                                  <button
                                      type="button"
                                      onClick={() => void showMore()}
                                      disabled={loading}
                                      className="w-full px-3 py-1.5 text-left text-[12px] font-medium text-blue-700 hover:underline disabled:text-gray-400"
                                  >
                                      {loading ? 'Loading…' : 'Show more'}
                                  </button>
                              </li>
                          )}
                      </ul>
                  </div>,
                  document.body,
              )
            : null;

    return (
        <>
            <button
                ref={triggerRef}
                type="button"
                onClick={() => (isOpen ? close() : setIsOpen(true))}
                title="Recent chats"
                aria-label="Recent chats"
                aria-haspopup="dialog"
                aria-expanded={isOpen}
                aria-controls={isOpen ? 'sidebar-recent-chats' : undefined}
                className={className}
            >
                <History className="w-4 h-4" />
            </button>
            {panel}
        </>
    );
}

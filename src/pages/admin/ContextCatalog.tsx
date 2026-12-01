import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '../../components/ui/card';
import { Button } from '../../components/ui/button';
import {
  Library,
  Plus,
  Trash2,
  Loader2,
  Save,
  Upload,
  Download,
  FileText,
  FolderTree,
  Search,
  X,
  Pencil,
  ChevronRight,
  CheckCircle2,
  Circle,
  Clock,
  AlertTriangle,
  Boxes,
  Tag,
  User,
  TrendingUp,
  BellRing,
  CheckCheck,
  Megaphone,
  Sparkles,
  Filter,
  UserCheck,
} from 'lucide-react';
import { api } from '../../services/api';
import type {
  ContextDomain,
  ContextDomainDetail,
  ContextDocument,
  ContextDocumentSummary,
  ContextReviewProgress,
  ContextReviewQueue,
  ContextAssignedDocuments,
  ContextReviewSummary,
  ContextSearchResult,
  ContextSearchStatus,
} from '../../services/api';
import { ImportContextCatalogModal } from '../../components/admin/ImportContextCatalogModal';
import { ContextStalenessPanel } from '../../components/admin/ContextStalenessPanel';
import { ContextReviewPanel } from '../../components/admin/ContextReviewPanel';
import { gradeStyle } from '../../lib/contextReview';
import { ContextCatalogGitPanel } from '../../components/admin/ContextCatalogGitPanel';
import { errorMessage } from '../../lib/errors';

const inputClass =
  'w-full border border-gray-300 rounded-md h-10 px-3 text-sm focus:outline-none focus:ring-2 focus:ring-accent';
const textareaClass =
  'w-full border border-gray-300 rounded-md p-3 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-accent';

interface DomainFormState {
  name: string;
  description: string;
  parent_id: string;
  domain_type: string;
  primary_owner: string;
  secondary_owner: string;
  reviewers: string;
  categories: string;
}

const emptyDomainForm: DomainFormState = {
  name: '',
  description: '',
  parent_id: '',
  domain_type: 'community',
  primary_owner: '',
  secondary_owner: '',
  reviewers: '',
  categories: '',
};

interface DocFormState {
  id: string | null;
  title: string;
  status: string;
  body_markdown: string;
  owner: string;
}

const emptyDocForm: DocFormState = {
  id: null,
  title: '',
  status: 'published',
  body_markdown: '',
  owner: '',
};

type DocSort = 'updated_desc' | 'updated_asc' | 'title' | 'owner';
const UNOWNED = '__unowned__';
const EMAIL_RE = /^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$/;

const splitList = (value: string): string[] =>
  value
    .split(',')
    .map((v) => v.trim())
    .filter(Boolean);

const DAY_MS = 86_400_000;
// Only until the first document payload arrives; the backend owns the threshold
// (Admin -> Settings -> Context Catalog) and computes is_stale itself.
const DEFAULT_STALE_DAYS = 90;

// When the document's content last changed (or, if later, it was marked reviewed).
const docActivity = (d: ContextDocumentSummary) => d.last_activity_at ?? d.content_updated_at ?? d.updated_at;

function relativeTime(iso: string | null): string {
  if (!iso) return '—';
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return '—';
  const diff = Date.now() - then;
  if (diff < 60_000) return 'just now';
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)}m ago`;
  if (diff < DAY_MS) return `${Math.floor(diff / 3_600_000)}h ago`;
  const days = Math.floor(diff / DAY_MS);
  if (days < 30) return `${days}d ago`;
  if (days < 365) return `${Math.floor(days / 30)}mo ago`;
  return `${Math.floor(days / 365)}y ago`;
}

interface QualityCheck {
  label: string;
  ok: boolean;
}

// Lightweight, heuristic completeness signal for a domain. No backend infra —
// just structural checks an admin can act on to improve agent answer quality.
function domainChecks(detail: ContextDomainDetail): QualityCheck[] {
  const docs = detail.documents || [];
  const published = docs.filter((d) => d.status === 'published').length;
  return [
    { label: 'Description', ok: !!detail.description?.trim() },
    { label: 'Primary owner', ok: !!detail.primary_owner },
    { label: 'Reviewers', ok: (detail.reviewers || []).length > 0 },
    { label: 'Categories', ok: (detail.categories || []).length > 0 },
    { label: 'Published doc', ok: published > 0 },
  ];
}

function scoreColor(ratio: number): string {
  if (ratio >= 0.999) return 'text-green-600';
  if (ratio >= 0.6) return 'text-amber-600';
  return 'text-red-600';
}

/**
 * A textarea that grows to fit its content instead of scrolling, so the editor pane is the only
 * thing that scrolls. ``rows`` is the minimum height.
 */
function AutoGrowTextarea(props: React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const { value, className, ...rest } = props;
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const fit = () => {
      el.style.height = 'auto';
      el.style.height = `${el.scrollHeight + 2}px`; // + the 1px top and bottom border
    };
    fit();
    // Wrapping, and so the height, changes with the pane's width.
    const observer = new ResizeObserver(fit);
    observer.observe(el.parentElement ?? el);
    return () => observer.disconnect();
  }, [value]);
  return <textarea ref={ref} value={value} className={`${className ?? ''} resize-none overflow-hidden`} {...rest} />;
}

function barColor(ratio: number): string {
  if (ratio >= 0.999) return 'bg-green-500';
  if (ratio >= 0.6) return 'bg-amber-500';
  return 'bg-red-500';
}

export function ContextCatalog() {
  const [domains, setDomains] = useState<ContextDomain[]>([]);
  const [isLoadingDomains, setIsLoadingDomains] = useState(true);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ContextDomainDetail | null>(null);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);

  const [showDomainForm, setShowDomainForm] = useState(false);
  const [domainForm, setDomainForm] = useState<DomainFormState>(emptyDomainForm);
  const [editingDomain, setEditingDomain] = useState(false);
  const [isSavingDomain, setIsSavingDomain] = useState(false);

  const [docForm, setDocForm] = useState<DocFormState | null>(null);
  const [isSavingDoc, setIsSavingDoc] = useState(false);
  const [isUploading, setIsUploading] = useState(false);

  // Collapsing or switching domains tears down the editor, so hold a snapshot of
  // the document as opened and ask before discarding real work.
  const docBaselineRef = useRef('');

  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState<ContextSearchResult[] | null>(null);
  const [isSearching, setIsSearching] = useState(false);
  // Words-only or words + meaning, and indexing progress. Best-effort: absent when it can't be loaded.
  const [searchStatus, setSearchStatus] = useState<ContextSearchStatus | null>(null);

  const [message, setMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null);
  const [showImport, setShowImport] = useState(false);
  const [showReminders, setShowReminders] = useState(false);
  // False when this environment's catalog is managed in Git (Admin → Settings).
  const [canEdit, setCanEdit] = useState(true);

  // The document open in the editor, for its owner/freshness details.
  const [docMeta, setDocMeta] = useState<ContextDocument | null>(null);
  const [isMarkingReviewed, setIsMarkingReviewed] = useState(false);
  const [isRequestingUpdate, setIsRequestingUpdate] = useState(false);
  const [docSort, setDocSort] = useState<DocSort>('updated_desc');
  const [docOwnerFilter, setDocOwnerFilter] = useState('');
  // Catalog-wide "Needs review" filter: published documents that are stale or were never marked
  // reviewed. The queue (id, domain, reason) comes from the backend so the whole tree can be filtered
  // without loading every domain; it's refreshed whenever the domain list is.
  const [needsReviewOnly, setNeedsReviewOnly] = useState(false);
  const [reviewQueue, setReviewQueue] = useState<ContextReviewQueue | null>(null);
  // Catalog-wide "Assigned to me" filter: documents whose effective owner (the document's owner, else
  // its domain's primary owner) is the signed-in user. Combines with "Needs review" for a personal queue.
  const [assignedOnly, setAssignedOnly] = useState(false);
  const [assigned, setAssigned] = useState<ContextAssignedDocuments | null>(null);
  const [reviewByDoc, setReviewByDoc] = useState<Record<string, ContextReviewSummary>>({});
  const [reviewProgress, setReviewProgress] = useState<ContextReviewProgress | null>(null);
  const [isStartingReviewAll, setIsStartingReviewAll] = useState(false);
  // Deep link from a Teams reminder: ?domain=<id>&doc=<id> opens that document.
  const pendingDocRef = useRef<string | null>(null);

  // The editor lives in the right pane, which is sticky on desktop and therefore
  // always in view. On narrow screens it stacks below the tree, so opening a
  // form has to bring it into view or the click looks like a no-op.
  const editorRef = useRef<HTMLDivElement>(null);
  const [editorTick, setEditorTick] = useState(0);

  useEffect(() => {
    if (editorTick === 0) return;
    if (window.matchMedia('(min-width: 1024px)').matches) return;
    editorRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, [editorTick]);

  // ---------------------------------------------------------------- load data

  const loadReviewQueue = () =>
    api
      .getContextReviewQueue()
      .then(setReviewQueue)
      .catch(() => setReviewQueue(null)); // the filter just isn't offered without it

  const loadAssigned = () =>
    api
      .getContextAssignedToMe()
      .then(setAssigned)
      .catch(() => setAssigned(null)); // likewise

  const loadDomains = async (selectAfter?: string | null) => {
    setIsLoadingDomains(true);
    loadReviewQueue();
    loadAssigned();
    try {
      const list = await api.listContextDomains();
      setDomains(list);
      if (selectAfter !== undefined) {
        setSelectedId(selectAfter);
      } else if (selectAfter === undefined && !selectedId && list.length > 0) {
        setSelectedId(list[0].id);
      }
    } catch (e) {
      setMessage({ type: 'error', text: errorMessage(e, 'Failed to load domains') });
    } finally {
      setIsLoadingDomains(false);
    }
  };

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const linkedDomain = params.get('domain');
    pendingDocRef.current = params.get('doc');
    loadDomains(linkedDomain ?? undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const loadReviews = async () => {
    try {
      const overview = await api.getContextReviews();
      setReviewByDoc(Object.fromEntries(overview.reviews.map((r) => [r.document_id, r])));
      setReviewProgress(overview.progress);
    } catch {
      /* grade badges are a nicety; the catalog works without them */
    }
  };

  useEffect(() => {
    loadReviews();
  }, []);

  const reviewsInFlight = Object.values(reviewByDoc).some((r) => r.status === 'queued' || r.status === 'running');
  useEffect(() => {
    if (!reviewsInFlight) return;
    const timer = window.setInterval(loadReviews, 5000);
    return () => window.clearInterval(timer);
  }, [reviewsInFlight]);

  const reviewAllActive = !!reviewProgress && reviewProgress.done < reviewProgress.total;

  useEffect(() => {
    let mounted = true;
    if (!selectedId) {
      setDetail(null);
      return;
    }
    setIsLoadingDetail(true);
    (async () => {
      try {
        const d = await api.getContextDomain(selectedId);
        if (mounted) setDetail(d);
      } catch (e) {
        if (mounted)
          setMessage({ type: 'error', text: errorMessage(e, 'Failed to load domain') });
      } finally {
        if (mounted) setIsLoadingDetail(false);
      }
    })();
    return () => {
      mounted = false;
    };
  }, [selectedId]);

  // Build a flat, depth-annotated tree for rendering / parent selection.
  const tree = useMemo(() => {
    const byParent: Record<string, ContextDomain[]> = {};
    for (const d of domains) {
      const key = d.parent_id || '__root__';
      (byParent[key] = byParent[key] || []).push(d);
    }
    const rows: { domain: ContextDomain; depth: number }[] = [];
    const walk = (parentKey: string, depth: number) => {
      const children = (byParent[parentKey] || []).sort((a, b) => a.name.localeCompare(b.name));
      for (const child of children) {
        rows.push({ domain: child, depth });
        walk(child.id, depth + 1);
      }
    };
    walk('__root__', 0);
    return rows;
  }, [domains]);

  const needsReviewTotal = reviewQueue?.documents.length ?? 0;
  const reviewFilterOn = needsReviewOnly && !!reviewQueue;
  const assignedTotal = assigned?.documents.length ?? 0;
  const assignedFilterOn = assignedOnly && !!assigned;
  const anyFilterOn = reviewFilterOn || assignedFilterOn;
  const assignedIds = useMemo(() => new Set((assigned?.documents ?? []).map((d) => d.id)), [assigned]);

  // Documents matching the active catalog-wide filters, per domain (direct documents only, as with
  // document_count).
  const matchCountByDomain = useMemo(() => {
    const counts: Record<string, number> = {};
    const source = reviewFilterOn
      ? (reviewQueue?.documents ?? []).filter((d) => !assignedFilterOn || assignedIds.has(d.id))
      : assignedFilterOn
        ? (assigned?.documents ?? [])
        : [];
    for (const d of source) counts[d.domain_id] = (counts[d.domain_id] ?? 0) + 1;
    return counts;
  }, [reviewFilterOn, assignedFilterOn, reviewQueue, assigned, assignedIds]);
  const matchNoun =
    reviewFilterOn && assignedFilterOn
      ? 'are assigned to you and need review'
      : reviewFilterOn
        ? 'need review'
        : 'are assigned to you';

  // With a filter on, keep domains that hold a matching document, plus the parents needed to reach
  // them, so the tree keeps its shape.
  const visibleTree = useMemo(() => {
    if (!anyFilterOn) return tree;
    const byId = new Map(domains.map((d) => [d.id, d]));
    const keep = new Set<string>();
    for (const id of Object.keys(matchCountByDomain)) {
      let cur = byId.get(id);
      while (cur && !keep.has(cur.id)) {
        keep.add(cur.id);
        cur = cur.parent_id ? byId.get(cur.parent_id) : undefined;
      }
    }
    return tree.filter(({ domain }) => keep.has(domain.id));
  }, [anyFilterOn, tree, domains, matchCountByDomain]);

  // Catalog-wide rollups for the overview strip. Computed from the cheap list
  // payload, so no extra requests.
  const stats = useMemo(() => {
    const totalDocs = domains.reduce((sum, d) => sum + (d.document_count ?? 0), 0);
    const withOwner = domains.filter((d) => !!d.primary_owner).length;
    const categories = new Set<string>();
    for (const d of domains) for (const c of d.categories || []) categories.add(c);
    const ownerCoverage = domains.length ? Math.round((withOwner / domains.length) * 100) : 0;
    return {
      domainCount: domains.length,
      totalDocs,
      ownerCoverage,
      categoryCount: categories.size,
    };
  }, [domains]);

  const docs = useMemo(() => detail?.documents ?? [], [detail]);
  const staleDays = docs[0]?.stale_after_days ?? DEFAULT_STALE_DAYS;
  const docOwners = useMemo(
    () => [...new Set(docs.map((d) => d.owner).filter((o): o is string => !!o))].sort(),
    [docs]
  );
  const visibleDocs = useMemo(() => {
    const time = (d: ContextDocumentSummary) => new Date(docActivity(d) ?? 0).getTime() || 0;
    const filtered = docs.filter(
      (d) =>
        (!reviewFilterOn || !!d.review_reason) &&
        (!assignedFilterOn || assignedIds.has(d.id)) &&
        (!docOwnerFilter || (docOwnerFilter === UNOWNED ? !d.owner : d.owner === docOwnerFilter))
    );
    const sorters: Record<DocSort, (a: ContextDocumentSummary, b: ContextDocumentSummary) => number> = {
      updated_desc: (a, b) => time(b) - time(a),
      updated_asc: (a, b) => time(a) - time(b),
      title: (a, b) => a.title.localeCompare(b.title),
      // Unowned last, so the gaps are easy to find at the bottom.
      owner: (a, b) =>
        (a.owner ? 0 : 1) - (b.owner ? 0 : 1) || (a.owner || '').localeCompare(b.owner || '') || time(b) - time(a),
    };
    return [...filtered].sort(sorters[docSort]);
  }, [docs, docSort, docOwnerFilter, reviewFilterOn, assignedFilterOn, assignedIds]);

  // ---------------------------------------------------------------- domain ops

  const docSnapshot = (f: DocFormState) => JSON.stringify([f.title, f.status, f.body_markdown, f.owner]);

  const confirmDiscardDoc = () =>
    !docForm ||
    docSnapshot(docForm) === docBaselineRef.current ||
    window.confirm('Discard unsaved changes to this document?');

  // Switching domains closes any open editor: a document form left over from the
  // previous domain would sit next to the newly selected one and imply it belongs
  // there.
  const selectDomain = (id: string) => {
    if (id === selectedId) return;
    if (!confirmDiscardDoc()) return;
    setDocForm(null);
    setShowDomainForm(false);
    setDocOwnerFilter('');
    setSelectedId(id);
  };

  const collapseDomain = () => {
    if (!confirmDiscardDoc()) return;
    setDocForm(null);
    setShowDomainForm(false);
    setSelectedId(null);
  };

  const openCreateDomain = () => {
    if (!confirmDiscardDoc()) return;
    setDocForm(null);
    setEditingDomain(false);
    setDomainForm({ ...emptyDomainForm, parent_id: selectedId || '' });
    setShowDomainForm(true);
    setEditorTick((t) => t + 1);
  };

  const openEditDomain = () => {
    if (!detail) return;
    if (!confirmDiscardDoc()) return;
    setDocForm(null);
    setEditingDomain(true);
    setDomainForm({
      name: detail.name,
      description: detail.description || '',
      parent_id: detail.parent_id || '',
      domain_type: detail.domain_type,
      primary_owner: detail.primary_owner || '',
      secondary_owner: detail.secondary_owner || '',
      reviewers: (detail.reviewers || []).join(', '),
      categories: (detail.categories || []).join(', '),
    });
    setShowDomainForm(true);
    setEditorTick((t) => t + 1);
  };

  const saveDomain = async () => {
    if (!domainForm.name.trim()) {
      setMessage({ type: 'error', text: 'Domain name is required' });
      return;
    }
    setIsSavingDomain(true);
    setMessage(null);
    try {
      const payload = {
        name: domainForm.name.trim(),
        description: domainForm.description.trim() || undefined,
        parent_id: domainForm.parent_id || null,
        domain_type: domainForm.domain_type,
        primary_owner: domainForm.primary_owner.trim() || undefined,
        secondary_owner: domainForm.secondary_owner.trim() || undefined,
        reviewers: splitList(domainForm.reviewers),
        categories: splitList(domainForm.categories),
      };
      if (editingDomain && detail) {
        const updated = await api.updateContextDomain(detail.id, payload);
        setMessage({ type: 'success', text: `Updated domain "${updated.name}"` });
        await loadDomains(detail.id);
        const d = await api.getContextDomain(detail.id);
        setDetail(d);
      } else {
        const created = await api.createContextDomain(payload);
        setMessage({ type: 'success', text: `Created domain "${created.name}"` });
        await loadDomains(created.id);
      }
      setShowDomainForm(false);
    } catch (e) {
      setMessage({ type: 'error', text: errorMessage(e, 'Failed to save domain') });
    } finally {
      setIsSavingDomain(false);
    }
  };

  const deleteDomain = async () => {
    if (!detail) return;
    if (
      !window.confirm(
        `Delete domain "${detail.name}"? This also deletes its sub-domains and all their documents. This cannot be undone.`
      )
    )
      return;
    try {
      await api.deleteContextDomain(detail.id);
      setMessage({ type: 'success', text: `Deleted domain "${detail.name}"` });
      setSelectedId(null);
      setDetail(null);
      await loadDomains(null);
    } catch (e) {
      setMessage({ type: 'error', text: errorMessage(e, 'Failed to delete domain') });
    }
  };

  // -------------------------------------------------------------- document ops

  const refreshDetail = async () => {
    if (!selectedId) return;
    const d = await api.getContextDomain(selectedId);
    setDetail(d);
    await loadDomains(selectedId);
  };

  const openNewDoc = () => {
    if (!confirmDiscardDoc()) return;
    setShowDomainForm(false);
    setDocForm({ ...emptyDocForm });
    setDocMeta(null);
    docBaselineRef.current = docSnapshot(emptyDocForm);
    setEditorTick((t) => t + 1);
  };

  const openEditDoc = async (summary: Pick<ContextDocumentSummary, 'id'>) => {
    if (!confirmDiscardDoc()) return;
    setShowDomainForm(false);
    try {
      const full: ContextDocument = await api.getContextDocument(summary.id);
      const form: DocFormState = {
        id: full.id,
        title: full.title,
        status: full.status,
        body_markdown: full.body_markdown || '',
        owner: full.owner || '',
      };
      setDocForm(form);
      setDocMeta(full);
      docBaselineRef.current = docSnapshot(form);
      setEditorTick((t) => t + 1);
    } catch (e) {
      setMessage({ type: 'error', text: errorMessage(e, 'Failed to open document') });
    }
  };

  useEffect(() => {
    const docId = pendingDocRef.current;
    if (!docId || !detail || detail.id !== selectedId) return;
    pendingDocRef.current = null;
    if (detail.documents.some((d) => d.id === docId)) openEditDoc({ id: docId });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail]);

  // From the reminders panel: jump to a document's domain and open it.
  const openLinkedDoc = (domainId: string, documentId: string) => {
    setShowReminders(false);
    if (domainId === selectedId && detail) {
      openEditDoc({ id: documentId });
      return;
    }
    if (!confirmDiscardDoc()) return;
    setDocForm(null);
    setShowDomainForm(false);
    setDocOwnerFilter('');
    pendingDocRef.current = documentId;
    setSelectedId(domainId);
  };

  const markReviewed = async () => {
    if (!docForm?.id) return;
    setIsMarkingReviewed(true);
    try {
      const updated = await api.markContextDocumentReviewed(docForm.id);
      setDocMeta(updated);
      setMessage({ type: 'success', text: `Marked "${updated.title}" reviewed` });
      if (selectedId) setDetail(await api.getContextDomain(selectedId));
      loadReviewQueue();
    } catch (e) {
      setMessage({ type: 'error', text: errorMessage(e, 'Failed to mark reviewed') });
    } finally {
      setIsMarkingReviewed(false);
    }
  };

  // Who a reminder about the open document goes to: its saved owner, else the domain's primary owner.
  const reminderOwner = (docMeta?.owner || '').trim() || (detail?.primary_owner || '').trim();

  const requestUpdate = async () => {
    if (!docForm?.id) return;
    const title = docMeta?.title || docForm.title || 'this document';
    const who = reminderOwner || "no one (it has no owner, so the Teams message can't mention anyone)";
    if (!window.confirm(`Ask ${who} in Teams to review "${title}" now?`)) return;
    setIsRequestingUpdate(true);
    try {
      const run = await api.requestContextDocumentReviews([docForm.id]);
      if (run.status === 'sent') {
        setMessage({ type: 'success', text: `Asked ${reminderOwner || 'the channel'} to review "${title}" in Teams` });
        setDocMeta(await api.getContextDocument(docForm.id));
      } else {
        const reason =
          run.status === 'not_configured'
            ? 'the Teams webhook is not configured'
            : run.status === 'busy'
              ? 'another reminder run is in progress, try again shortly'
              : run.errors.join('; ') || run.status;
        setMessage({ type: 'error', text: `Couldn't request an update: ${reason}` });
      }
    } catch (e) {
      setMessage({ type: 'error', text: errorMessage(e, 'Failed to request an update') });
    } finally {
      setIsRequestingUpdate(false);
    }
  };

  const reviewAll = async () => {
    if (
      !window.confirm(
        'Review every document that changed since its last AI review? Each one is read by the reviewer model ' +
          '(and checked against Confluence when connected), which takes a minute or two per document. Nothing is ' +
          'changed until you apply a suggestion.'
      )
    )
      return;
    setIsStartingReviewAll(true);
    setMessage(null);
    try {
      const run = await api.runContextReviews();
      const parts = [`Reviewing ${run.queued} document${run.queued === 1 ? '' : 's'}`];
      if (run.skipped_unchanged) parts.push(`${run.skipped_unchanged} unchanged since their last review skipped`);
      if (run.already_running) parts.push(`${run.already_running} already in progress`);
      setMessage({ type: 'success', text: parts.join(' · ') });
      await loadReviews();
    } catch (e) {
      setMessage({ type: 'error', text: errorMessage(e, 'Failed to start the reviews') });
    } finally {
      setIsStartingReviewAll(false);
    }
  };

  // The AI review panel saved the document (applied a suggestion or set an
  // owner): load what was saved into the form as the new clean baseline.
  const adoptSavedDoc = (doc: ContextDocument) => {
    const form: DocFormState = {
      id: doc.id,
      title: doc.title,
      status: doc.status,
      body_markdown: doc.body_markdown || '',
      owner: doc.owner || '',
    };
    setDocForm(form);
    setDocMeta(doc);
    docBaselineRef.current = docSnapshot(form);
    refreshDetail().catch(() => undefined);
    loadReviews();
  };

  const setOwnerFromReview = async (email: string) => {
    if (!docForm?.id) return;
    const saved = await api.updateContextDocument(docForm.id, { owner: email });
    setDocMeta(saved);
    const baseline = JSON.parse(docBaselineRef.current || '[]');
    baseline[3] = email;
    docBaselineRef.current = JSON.stringify(baseline);
    setDocForm((f) => (f ? { ...f, owner: email } : f));
    refreshDetail().catch(() => undefined);
  };

  const copyReviewToEditor = ({ title, body }: { title?: string; body?: string }) => {
    setDocForm((f) =>
      f ? { ...f, ...(title !== undefined ? { title } : {}), ...(body !== undefined ? { body_markdown: body } : {}) } : f
    );
    setMessage({ type: 'success', text: 'Suggestion copied into the editor. Adjust it, then Save.' });
    editorRef.current?.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const saveDoc = async () => {
    if (!docForm || !detail) return;
    if (!docForm.title.trim()) {
      setMessage({ type: 'error', text: 'Document title is required' });
      return;
    }
    const owner = docForm.owner.trim();
    if (owner && !EMAIL_RE.test(owner)) {
      setMessage({ type: 'error', text: 'Owner must be an email address, so reminders can mention them' });
      return;
    }
    setIsSavingDoc(true);
    setMessage(null);
    const submitted = docSnapshot(docForm);
    try {
      let saved: ContextDocument;
      if (docForm.id) {
        saved = await api.updateContextDocument(docForm.id, {
          title: docForm.title.trim(),
          status: docForm.status,
          body_markdown: docForm.body_markdown,
          owner,
        });
        setMessage({ type: 'success', text: 'Document saved' });
      } else {
        saved = await api.createContextDocument(detail.id, {
          title: docForm.title.trim(),
          status: docForm.status,
          body_markdown: docForm.body_markdown,
          doc_type: 'markdown',
          ...(owner ? { owner } : {}),
        });
        setMessage({ type: 'success', text: 'Document created' });
      }
      // Stay on the document so its review tools are still at hand. The saved version becomes the
      // clean baseline; anything typed while the save was in flight is kept (and stays unsaved).
      const savedForm: DocFormState = {
        id: saved.id,
        title: saved.title,
        status: saved.status,
        body_markdown: saved.body_markdown || '',
        owner: saved.owner || '',
      };
      docBaselineRef.current = docSnapshot(savedForm);
      setDocForm((f) => (!f || docSnapshot(f) === submitted ? savedForm : { ...f, id: saved.id }));
      setDocMeta(saved);
      await refreshDetail();
      loadReviews();
    } catch (e) {
      setMessage({ type: 'error', text: errorMessage(e, 'Failed to save document') });
    } finally {
      setIsSavingDoc(false);
    }
  };

  const deleteDoc = async (summary: ContextDocumentSummary) => {
    if (!window.confirm(`Delete document "${summary.title}"?`)) return;
    try {
      await api.deleteContextDocument(summary.id);
      setMessage({ type: 'success', text: 'Document deleted' });
      await refreshDetail();
    } catch (e) {
      setMessage({ type: 'error', text: errorMessage(e, 'Failed to delete document') });
    }
  };

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file || !detail) return;
    setIsUploading(true);
    setMessage(null);
    try {
      await api.uploadContextDocument(detail.id, file);
      setMessage({ type: 'success', text: `Uploaded "${file.name}"` });
      await refreshDetail();
    } catch (err) {
      setMessage({ type: 'error', text: errorMessage(err, 'Upload failed') });
    } finally {
      setIsUploading(false);
    }
  };

  // ------------------------------------------------------------- export/import

  const exportBundle = async (opts: { domainIds?: string[]; publishedOnly?: boolean } = {}) => {
    setMessage(null);
    try {
      const bundle = await api.exportContextCatalogBundle(opts);
      const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      const scope = opts.domainIds?.length ? 'domain' : 'catalog';
      a.download = `context-${scope}-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setMessage({ type: 'error', text: errorMessage(e, 'Failed to export catalog') });
    }
  };

  const handleImported = async () => {
    await loadDomains(selectedId ?? undefined);
    if (selectedId) {
      try {
        setDetail(await api.getContextDomain(selectedId));
      } catch {
        /* selection may have changed shape; list reload above is enough */
      }
    }
  };

  // ------------------------------------------------------------------- search

  const runSearch = async () => {
    if (searchQuery.trim().length < 2) return;
    setIsSearching(true);
    try {
      const res = await api.searchContextCatalog(searchQuery.trim());
      setSearchResults(res.results);
    } catch (e) {
      setMessage({ type: 'error', text: errorMessage(e, 'Search failed') });
    } finally {
      setIsSearching(false);
    }
    // Searching is when people wonder whether meaning-based search is on, so refresh its status too.
    refreshSearchStatus();
  };

  const refreshSearchStatus = () => {
    api.getContextSearchStatus().then(setSearchStatus).catch(() => setSearchStatus(null));
  };

  useEffect(() => {
    refreshSearchStatus();
  }, []);

  const searchStatusLine = (s: ContextSearchStatus): string => {
    if (!s.semantic) return `Search uses words only. ${s.reason ?? ''}`.trim();
    const progress = s.total === 0 ? '' : s.pending > 0 ? ` · ${s.indexed} of ${s.total} passages indexed` : ` · all ${s.total} passages indexed`;
    return `Search uses words and meaning (${s.model})${progress}`;
  };

  const matchLabel = (m?: ContextSearchResult['match']): string =>
    m === 'both' ? 'words + meaning' : m === 'semantic' ? 'meaning' : 'words';

  // -------------------------------------------------------------------- render

  return (
    // On desktop the page fills the window and doesn't scroll itself: the top stays compact and
    // the tree and the editor pane below each scroll on their own, only when their content is
    // longer than the window. Narrow screens stack and scroll as one page.
    <div className="space-y-6 lg:space-y-0 lg:h-full lg:flex lg:flex-col lg:gap-4">
      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between gap-3">
            <CardTitle className="flex items-center gap-2 text-heading">
              <Library className="w-6 h-6 text-accent" /> Context Catalog
            </CardTitle>
            <div className="flex items-center gap-2 shrink-0">
              <Button
                variant="outline"
                size="sm"
                onClick={reviewAll}
                disabled={isStartingReviewAll || reviewAllActive || stats.totalDocs === 0}
                title={
                  reviewAllActive
                    ? 'A Review all is in progress'
                    : 'AI review of every document changed since its last review: grades, fixes, owner suggestions and rewrites'
                }
              >
                {isStartingReviewAll || reviewAllActive ? (
                  <Loader2 className="w-4 h-4 mr-1 animate-spin" />
                ) : (
                  <Sparkles className="w-4 h-4 mr-1" />
                )}
                {reviewAllActive && reviewProgress
                  ? `Reviewing ${reviewProgress.done}/${reviewProgress.total}`
                  : 'Review all'}
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => setShowReminders(true)}
                title="Stale documents and their Microsoft Teams reminders"
              >
                <BellRing className="w-4 h-4 mr-1" /> Reminders
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => exportBundle()}
                disabled={domains.length === 0}
                title="Export the whole catalog as a portable bundle"
              >
                <Download className="w-4 h-4 mr-1" /> Export
              </Button>
              {canEdit && (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setShowImport(true)}
                  title="Import a bundle from another environment"
                >
                  <Upload className="w-4 h-4 mr-1" /> Import
                </Button>
              )}
            </div>
          </div>
          <CardDescription>
            Curate the knowledge the agent retrieves from. Organize context into domains and author markdown or
            upload documents (docx, pptx, pdf). Published documents become searchable by the agent.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="flex flex-col sm:flex-row gap-2">
            <div className="relative flex-1">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400" />
              <input
                className={`${inputClass} pl-9`}
                placeholder="Test retrieval — search the catalog the way the agent would..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && runSearch()}
              />
            </div>
            <Button onClick={runSearch} disabled={isSearching || searchQuery.trim().length < 2}>
              {isSearching ? <Loader2 className="w-4 h-4 animate-spin" /> : 'Search'}
            </Button>
            {searchResults !== null && (
              <Button variant="outline" onClick={() => setSearchResults(null)}>
                Clear
              </Button>
            )}
          </div>

          {searchStatus && (
            <p className="mt-2 text-xs text-gray-500">
              {searchStatusLine(searchStatus)}
              {searchStatus.lastError && <span className="text-amber-700"> · {searchStatus.lastError}</span>}
            </p>
          )}

          {searchResults !== null && (
            <div className="mt-4 space-y-2 lg:max-h-64 lg:overflow-y-auto">
              {searchResults.length === 0 ? (
                <p className="text-sm text-gray-500">No matching passages found.</p>
              ) : (
                searchResults.map((r, i) => (
                  <div key={`${r.document_id}-${r.chunk_index}-${i}`} className="border border-gray-200 rounded-md p-3 bg-gray-50">
                    <div className="flex items-center justify-between text-xs text-gray-500 mb-1">
                      <span className="font-semibold text-gray-700">{r.document_title}</span>
                      <span>
                        {r.domain_name} · matched by {matchLabel(r.match)} · score {r.score}
                      </span>
                    </div>
                    <p className="text-sm text-gray-700 whitespace-pre-wrap line-clamp-4">{r.content}</p>
                  </div>
                ))
              )}
            </div>
          )}
        </CardContent>
      </Card>

      <ContextCatalogGitPanel
        onStatusChange={(s) => setCanEdit(s.direct_editing_enabled)}
        onSynced={() => {
          (selectedId ? refreshDetail() : loadDomains()).catch(() => loadDomains(null));
        }}
      />

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          {reviewQueue && stats.totalDocs > 0 && (
            <button
              type="button"
              onClick={() => setNeedsReviewOnly((v) => !v)}
              aria-pressed={needsReviewOnly}
              title={`Published documents that are stale (not edited or marked reviewed in ${reviewQueue.stale_after_days} days) or have never been marked reviewed, across every domain`}
              className={`inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-sm font-medium transition-colors ${
                needsReviewOnly
                  ? 'border-orange-300 bg-orange-50 text-orange-700'
                  : 'border-gray-300 bg-white text-gray-700 hover:border-gray-400'
              }`}
            >
              <Filter className="w-4 h-4" />
              Needs review
              <span
                className={`rounded-full px-1.5 text-xs font-semibold ${
                  needsReviewTotal > 0 ? 'bg-orange-100 text-orange-700' : 'bg-gray-100 text-gray-500'
                }`}
              >
                {needsReviewTotal}
              </span>
              {needsReviewOnly && <X className="w-3.5 h-3.5" aria-hidden="true" />}
            </button>
          )}
          {assigned?.email && stats.totalDocs > 0 && (
            <button
              type="button"
              onClick={() => setAssignedOnly((v) => !v)}
              aria-pressed={assignedOnly}
              title={`Documents owned by ${assigned.email}, plus unowned documents in domains where you are the primary owner`}
              className={`inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-sm font-medium transition-colors ${
                assignedOnly
                  ? 'border-accent bg-accent-soft text-accent'
                  : 'border-gray-300 bg-white text-gray-700 hover:border-gray-400'
              }`}
            >
              <UserCheck className="w-4 h-4" />
              Assigned to me
              <span
                className={`rounded-full px-1.5 text-xs font-semibold ${
                  assignedTotal > 0 ? 'bg-white text-accent' : 'bg-gray-100 text-gray-500'
                }`}
              >
                {assignedTotal}
              </span>
              {assignedOnly && <X className="w-3.5 h-3.5" aria-hidden="true" />}
            </button>
          )}
          {anyFilterOn && (
            <span className="text-xs text-gray-500">Showing only domains and documents that {matchNoun}.</span>
          )}
          <div className="ml-auto flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-gray-500">
            <StatChip icon={<FolderTree className="w-3.5 h-3.5" />} label="domains" value={stats.domainCount} />
            <StatChip icon={<FileText className="w-3.5 h-3.5" />} label="documents" value={stats.totalDocs} />
            <StatChip
              icon={<User className="w-3.5 h-3.5" />}
              label="owner coverage"
              value={`${stats.ownerCoverage}%`}
              tone={stats.ownerCoverage >= 80 ? 'good' : stats.ownerCoverage >= 50 ? 'warn' : 'bad'}
            />
            <StatChip icon={<Tag className="w-3.5 h-3.5" />} label="categories" value={stats.categoryCount} />
          </div>
        </div>

      {message && (
        <div
          className={`rounded-md border p-3 text-sm flex items-center justify-between ${
            message.type === 'success'
              ? 'bg-green-50 border-green-200 text-green-800'
              : 'bg-red-50 border-red-200 text-red-800'
          }`}
        >
          <span>{message.text}</span>
          <button onClick={() => setMessage(null)} className="text-current opacity-60 hover:opacity-100">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 items-start lg:items-stretch lg:flex-1 lg:min-h-[24rem] lg:grid-rows-[minmax(0,1fr)]">
        {/* Left rail is the catalog tree: a domain owns its documents, so the
            selected domain expands in place instead of throwing its contents into
            a separate card the reader has to mentally re-associate. */}
        <Card className="lg:overflow-y-auto">
          <CardHeader className="pb-3 lg:sticky lg:top-0 lg:z-10 lg:bg-white lg:rounded-t-lg">
            <div className="flex items-center justify-between">
              <CardTitle className="text-base flex items-center gap-2">
                <FolderTree className="w-4 h-4 text-gray-600" /> Domains
                {domains.length > 0 && (
                  <span className="text-xs font-normal text-gray-400">{domains.length}</span>
                )}
              </CardTitle>
              {canEdit && (
                <Button size="sm" onClick={openCreateDomain}>
                  <Plus className="w-4 h-4 mr-1" /> Add
                </Button>
              )}
            </div>
          </CardHeader>
          <CardContent className="pt-0">
            {isLoadingDomains ? (
              <div className="flex justify-center py-6">
                <Loader2 className="w-5 h-5 animate-spin text-gray-400" />
              </div>
            ) : tree.length === 0 ? (
              <p className="text-sm text-gray-500 py-4">No domains yet. Create one to get started.</p>
            ) : visibleTree.length === 0 ? (
              <p className="text-sm text-gray-500 py-4">
                {reviewFilterOn && assignedFilterOn
                  ? 'Nothing assigned to you needs review.'
                  : reviewFilterOn
                    ? 'Nothing needs review: every published document has been marked reviewed recently.'
                    : 'No documents are assigned to you: you don’t own any document or the primary-owner domain of an unowned one.'}
              </p>
            ) : (
              <div className="space-y-0.5">
                {visibleTree.map(({ domain, depth }) => {
                  const isSelected = selectedId === domain.id;
                  return (
                    <div key={domain.id}>
                      {/* The chevron is its own control so an expanded domain can be
                          collapsed without having to select something else. */}
                      <div
                        style={{ paddingLeft: `${8 + depth * 16}px` }}
                        className={`flex items-center gap-1 pr-2 rounded-md text-sm transition-colors ${
                          isSelected
                            ? 'bg-accent-soft text-accent font-medium'
                            : 'text-gray-700 hover:bg-gray-100'
                        }`}
                      >
                        <button
                          onClick={() => (isSelected ? collapseDomain() : selectDomain(domain.id))}
                          aria-expanded={isSelected}
                          aria-label={`${isSelected ? 'Collapse' : 'Expand'} ${domain.name}`}
                          title={isSelected ? 'Collapse' : 'Expand'}
                          className="shrink-0 p-1 rounded hover:bg-black/5"
                        >
                          <ChevronRight
                            className={`w-3 h-3 transition-transform ${
                              isSelected ? 'rotate-90 text-accent' : 'text-gray-400'
                            }`}
                          />
                        </button>
                        <button
                          onClick={() => selectDomain(domain.id)}
                          className="flex-1 min-w-0 flex items-center gap-2 py-1.5 pr-1 text-left"
                        >
                          <span className="truncate flex-1">{domain.name}</span>
                          {!domain.primary_owner && (
                            <span
                              title="No owner assigned"
                              className="w-1.5 h-1.5 rounded-full bg-amber-400 shrink-0"
                            />
                          )}
                          {anyFilterOn ? (
                            matchCountByDomain[domain.id] ? (
                              <span
                                className={`text-xs font-medium ${reviewFilterOn ? 'text-orange-600' : 'text-accent'}`}
                                title={`${matchCountByDomain[domain.id]} of ${domain.document_count ?? 0} documents ${matchNoun}`}
                              >
                                {matchCountByDomain[domain.id]}
                              </span>
                            ) : null
                          ) : (
                            <span className="text-xs text-gray-400">{domain.document_count ?? 0}</span>
                          )}
                        </button>
                      </div>

                      {isSelected && (
                        <div
                          style={{ marginLeft: `${14 + depth * 16}px` }}
                          className="mt-1 mb-2 pl-3 border-l-2 border-accent"
                        >
                          {isLoadingDetail || !detail || detail.id !== domain.id ? (
                            <div className="py-3 flex justify-center">
                              <Loader2 className="w-4 h-4 animate-spin text-gray-400" />
                            </div>
                          ) : (
                            <div className="space-y-2.5">
                              {detail.description && (
                                <p className="text-xs text-gray-500 line-clamp-2">{detail.description}</p>
                              )}

                              <div className="flex items-center justify-between gap-2">
                                <MiniCompleteness detail={detail} />
                                <div className="flex items-center gap-0.5 shrink-0">
                                  {canEdit && (
                                    <Button
                                      size="sm"
                                      variant="ghost"
                                      className="h-7 w-7 p-0"
                                      onClick={openEditDomain}
                                      title="Edit this domain"
                                    >
                                      <Pencil className="w-3.5 h-3.5 text-gray-500" />
                                    </Button>
                                  )}
                                  <Button
                                    size="sm"
                                    variant="ghost"
                                    className="h-7 w-7 p-0"
                                    onClick={() => exportBundle({ domainIds: [detail.id] })}
                                    title="Export this domain and its sub-domains"
                                  >
                                    <Download className="w-3.5 h-3.5 text-gray-500" />
                                  </Button>
                                  {canEdit && (
                                    <Button
                                      size="sm"
                                      variant="ghost"
                                      className="h-7 w-7 p-0"
                                      onClick={deleteDomain}
                                      title="Delete this domain"
                                    >
                                      <Trash2 className="w-3.5 h-3.5 text-red-600" />
                                    </Button>
                                  )}
                                </div>
                              </div>

                              <div>
                                <div className="flex items-center justify-between gap-2 mb-1.5">
                                  <span className="inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide text-gray-400">
                                    <FileText className="w-3 h-3" /> Documents ({detail.documents.length})
                                  </span>
                                  {canEdit && (
                                  <div className="flex items-center gap-1">
                                    <Button
                                      size="sm"
                                      variant="ghost"
                                      className="h-7 px-2 text-xs"
                                      onClick={openNewDoc}
                                    >
                                      <Plus className="w-3.5 h-3.5 mr-1" /> New
                                    </Button>
                                    <label
                                      className={`inline-flex items-center h-7 px-2 rounded-md text-xs font-medium border border-gray-300 bg-white hover:bg-gray-50 cursor-pointer transition-colors ${
                                        isUploading ? 'opacity-50 pointer-events-none' : ''
                                      }`}
                                    >
                                      {isUploading ? (
                                        <Loader2 className="w-3.5 h-3.5 animate-spin mr-1" />
                                      ) : (
                                        <Upload className="w-3.5 h-3.5 mr-1" />
                                      )}
                                      Upload
                                      <input
                                        type="file"
                                        className="hidden"
                                        accept=".md,.markdown,.txt,.docx,.pptx,.pdf"
                                        onChange={handleUpload}
                                        disabled={isUploading}
                                      />
                                    </label>
                                  </div>
                                  )}
                                </div>

                                {detail.documents.length > 1 && (
                                  <div className="flex items-center gap-1.5 flex-wrap mb-1.5 text-[11px]">
                                    <select
                                      className="border border-gray-300 rounded h-6 px-1 bg-white"
                                      value={docSort}
                                      onChange={(e) => setDocSort(e.target.value as DocSort)}
                                      aria-label="Sort documents"
                                    >
                                      <option value="updated_desc">Last updated: newest</option>
                                      <option value="updated_asc">Last updated: oldest</option>
                                      <option value="title">Title</option>
                                      <option value="owner">Owner</option>
                                    </select>
                                    <select
                                      className="border border-gray-300 rounded h-6 px-1 bg-white max-w-[10rem]"
                                      value={docOwnerFilter}
                                      onChange={(e) => setDocOwnerFilter(e.target.value)}
                                      aria-label="Filter by owner"
                                    >
                                      <option value="">All owners</option>
                                      {docOwners.map((o) => (
                                        <option key={o} value={o}>
                                          {o}
                                        </option>
                                      ))}
                                      <option value={UNOWNED}>No owner</option>
                                    </select>
                                  </div>
                                )}

                                {detail.documents.length === 0 ? (
                                  <p className="text-xs text-gray-400 py-1">
                                    No documents yet — author one or upload a file.
                                  </p>
                                ) : visibleDocs.length === 0 ? (
                                  <p className="text-xs text-gray-400 py-1">No documents match these filters.</p>
                                ) : (
                                  <div className="space-y-1">
                                    {visibleDocs.map((doc) => {
                                      const isEditing = docForm?.id === doc.id;
                                      return (
                                        <div
                                          key={doc.id}
                                          className={`rounded-md border flex items-start gap-1 transition-colors ${
                                            isEditing
                                              ? 'border-accent bg-accent-soft'
                                              : 'border-gray-200 hover:border-gray-300 hover:bg-gray-50'
                                          }`}
                                        >
                                          <button
                                            onClick={() => openEditDoc(doc)}
                                            className="flex-1 min-w-0 text-left p-2"
                                            title="Open in the editor"
                                          >
                                            <div className="flex items-center gap-1.5 flex-wrap">
                                              <span
                                                className={`text-sm font-medium truncate ${
                                                  isEditing ? 'text-accent' : 'text-gray-800'
                                                }`}
                                              >
                                                {doc.title}
                                              </span>
                                              {doc.status === 'published' ? (
                                                <span className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-green-100 text-green-700">
                                                  published
                                                </span>
                                              ) : (
                                                <span className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-amber-100 text-amber-700">
                                                  {doc.status}
                                                </span>
                                              )}
                                              {doc.review_reason === 'never_reviewed' && (
                                                <span
                                                  title="No owner has marked this document reviewed yet"
                                                  className="inline-flex items-center gap-1 text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-amber-50 text-amber-700"
                                                >
                                                  <AlertTriangle className="w-3 h-3" /> never reviewed
                                                </span>
                                              )}
                                              {doc.is_stale && (
                                                <span
                                                  title={`Not edited or marked reviewed in over ${staleDays} days`}
                                                  className="inline-flex items-center gap-1 text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-orange-50 text-orange-600"
                                                >
                                                  <AlertTriangle className="w-3 h-3" /> stale
                                                </span>
                                              )}
                                              <ReviewBadge review={reviewByDoc[doc.id]} />
                                              {isEditing && (
                                                <span className="text-[10px] uppercase tracking-wide font-semibold text-accent">
                                                  editing
                                                </span>
                                              )}
                                            </div>
                                            {doc.preview && (
                                              <p className="text-xs text-gray-500 mt-0.5 line-clamp-1">
                                                {doc.preview}
                                              </p>
                                            )}
                                            <div className="flex items-center gap-2 flex-wrap mt-1 text-[11px] text-gray-400">
                                              <span
                                                className="inline-flex items-center gap-1"
                                                title={
                                                  doc.last_reviewed_at
                                                    ? `Content updated ${relativeTime(
                                                        doc.content_updated_at ?? null
                                                      )}; marked reviewed ${relativeTime(doc.last_reviewed_at)}`
                                                    : 'Content last updated'
                                                }
                                              >
                                                <Clock className="w-3 h-3" /> {relativeTime(docActivity(doc) ?? null)}
                                              </span>
                                              <span
                                                className={`inline-flex items-center gap-1 truncate max-w-[12rem] ${
                                                  doc.owner ? '' : 'text-amber-600'
                                                }`}
                                                title={doc.owner ? `Owner: ${doc.owner}` : 'No owner assigned'}
                                              >
                                                <User className="w-3 h-3" /> {doc.owner || 'no owner'}
                                              </span>
                                              <span
                                                className="inline-flex items-center gap-1"
                                                title={
                                                  doc.last_retrieved_at
                                                    ? `Last retrieved by the agent ${relativeTime(
                                                        doc.last_retrieved_at
                                                      )}`
                                                    : 'Never retrieved by the agent yet'
                                                }
                                              >
                                                <TrendingUp className="w-3 h-3" /> {doc.retrieval_count ?? 0}
                                              </span>
                                              <span className="uppercase tracking-wide">{doc.doc_type}</span>
                                              {(doc.tags || []).slice(0, 2).map((t) => (
                                                <span
                                                  key={t}
                                                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-gray-100 text-gray-500"
                                                >
                                                  <Tag className="w-3 h-3" /> {t}
                                                </span>
                                              ))}
                                            </div>
                                          </button>
                                          {canEdit && (
                                            <Button
                                              size="sm"
                                              variant="ghost"
                                              className="h-7 w-7 p-0 mt-1.5 mr-1 shrink-0"
                                              onClick={() => deleteDoc(doc)}
                                              title="Delete this document"
                                            >
                                              <Trash2 className="w-3.5 h-3.5 text-red-600" />
                                            </Button>
                                          )}
                                        </div>
                                      );
                                    })}
                                  </div>
                                )}
                              </div>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </CardContent>
        </Card>

        {/* One contextual pane, always showing whatever the left rail points at:
            the selected domain, or the form for the thing being edited. It scrolls on
            its own, so it stays put however far the tree scrolls. */}
        <div ref={editorRef} className="lg:col-span-2 lg:overflow-y-auto lg:rounded-lg">
          {showDomainForm ? (
            <Card>
              <CardHeader className="pb-3">
                <Crumbs
                  items={
                    editingDomain && detail
                      ? ['Domains', detail.name, 'Settings']
                      : ['Domains', 'New']
                  }
                />
                <CardTitle className="text-base">{editingDomain ? 'Edit Domain' : 'New Domain'}</CardTitle>
              </CardHeader>
              <CardContent className="space-y-3">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="text-xs font-medium text-gray-600">Name *</label>
                    <input
                      className={inputClass}
                      value={domainForm.name}
                      onChange={(e) => setDomainForm({ ...domainForm, name: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="text-xs font-medium text-gray-600">Parent domain</label>
                    <select
                      className={inputClass}
                      value={domainForm.parent_id}
                      onChange={(e) => setDomainForm({ ...domainForm, parent_id: e.target.value })}
                    >
                      <option value="">— None (top level) —</option>
                      {domains
                        .filter((d) => !(editingDomain && detail && d.id === detail.id))
                        .map((d) => (
                          <option key={d.id} value={d.id}>
                            {d.name}
                          </option>
                        ))}
                    </select>
                  </div>
                </div>
                <div>
                  <label className="text-xs font-medium text-gray-600">Description</label>
                  <textarea
                    className={`${textareaClass} font-sans`}
                    rows={2}
                    value={domainForm.description}
                    onChange={(e) => setDomainForm({ ...domainForm, description: e.target.value })}
                  />
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="text-xs font-medium text-gray-600">Primary owner</label>
                    <input
                      className={inputClass}
                      value={domainForm.primary_owner}
                      onChange={(e) => setDomainForm({ ...domainForm, primary_owner: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="text-xs font-medium text-gray-600">Secondary owner</label>
                    <input
                      className={inputClass}
                      value={domainForm.secondary_owner}
                      onChange={(e) => setDomainForm({ ...domainForm, secondary_owner: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="text-xs font-medium text-gray-600">Reviewers (comma-separated)</label>
                    <input
                      className={inputClass}
                      value={domainForm.reviewers}
                      onChange={(e) => setDomainForm({ ...domainForm, reviewers: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="text-xs font-medium text-gray-600">Categories (comma-separated)</label>
                    <input
                      className={inputClass}
                      value={domainForm.categories}
                      onChange={(e) => setDomainForm({ ...domainForm, categories: e.target.value })}
                    />
                  </div>
                </div>
                <div className="flex gap-2 pt-1">
                  <Button onClick={saveDomain} disabled={isSavingDomain}>
                    {isSavingDomain ? <Loader2 className="w-4 h-4 animate-spin mr-1" /> : <Save className="w-4 h-4 mr-1" />}
                    Save
                  </Button>
                  <Button variant="outline" onClick={() => setShowDomainForm(false)}>
                    Cancel
                  </Button>
                </div>
              </CardContent>
            </Card>
          ) : docForm && detail ? (
            <Card>
              <CardHeader className="pb-3">
                <Crumbs items={['Domains', detail.name, docForm.id ? 'Document' : 'New document']} />
                <CardTitle className="text-base">
                  {docForm.id ? (canEdit ? 'Edit Document' : 'Document') : 'New Document'}
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-3">
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                  <div className="sm:col-span-2">
                    <label className="text-xs font-medium text-gray-600">Title *</label>
                    <input
                      className={inputClass}
                      value={docForm.title}
                      readOnly={!canEdit}
                      onChange={(e) => setDocForm({ ...docForm, title: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="text-xs font-medium text-gray-600">Status</label>
                    <select
                      className={inputClass}
                      value={docForm.status}
                      disabled={!canEdit}
                      onChange={(e) => setDocForm({ ...docForm, status: e.target.value })}
                    >
                      <option value="published">Published</option>
                      <option value="draft">Draft</option>
                    </select>
                  </div>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 items-end">
                  <div className="sm:col-span-2">
                    <label className="text-xs font-medium text-gray-600">Owner (email)</label>
                    <input
                      className={inputClass}
                      type="email"
                      value={docForm.owner}
                      readOnly={!canEdit}
                      onChange={(e) => setDocForm({ ...docForm, owner: e.target.value })}
                      placeholder={docForm.id ? 'Falls back to the domain’s primary owner' : 'Defaults to you'}
                    />
                  </div>
                  {docForm.id && docMeta && (
                    <div className="flex flex-wrap gap-2">
                      <Button
                        variant="outline"
                        onClick={markReviewed}
                        disabled={isMarkingReviewed}
                        title="Confirm this document is still accurate without editing it"
                      >
                        {isMarkingReviewed ? (
                          <Loader2 className="w-4 h-4 animate-spin mr-1" />
                        ) : (
                          <CheckCheck className="w-4 h-4 mr-1" />
                        )}
                        Mark reviewed
                      </Button>
                      <Button
                        variant="outline"
                        onClick={requestUpdate}
                        disabled={isRequestingUpdate}
                        title={`Ask ${reminderOwner || 'the owner'} in the Teams reminders channel to review this document now`}
                      >
                        {isRequestingUpdate ? (
                          <Loader2 className="w-4 h-4 animate-spin mr-1" />
                        ) : (
                          <Megaphone className="w-4 h-4 mr-1" />
                        )}
                        Request update
                      </Button>
                    </div>
                  )}
                </div>
                {docForm.id && docMeta && (
                  <p className="text-xs text-gray-500 flex items-center gap-1.5 flex-wrap">
                    <Clock className="w-3.5 h-3.5" />
                    Content updated {relativeTime(docMeta.content_updated_at ?? null)}
                    {docMeta.last_reviewed_at && (
                      <>
                        <span className="text-gray-300">·</span>
                        Reviewed {relativeTime(docMeta.last_reviewed_at)}
                        {docMeta.last_reviewed_by ? ` by ${docMeta.last_reviewed_by}` : ''}
                      </>
                    )}
                    {docMeta.is_stale && (
                      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-orange-50 text-orange-600">
                        <AlertTriangle className="w-3 h-3" /> Stale — over {docMeta.stale_after_days ?? staleDays} days
                      </span>
                    )}
                  </p>
                )}
                <div>
                  <label className="text-xs font-medium text-gray-600">Markdown body</label>
                  <AutoGrowTextarea
                    className={textareaClass}
                    rows={24}
                    value={docForm.body_markdown}
                    readOnly={!canEdit}
                    onChange={(e) => setDocForm({ ...docForm, body_markdown: e.target.value })}
                    placeholder="# Heading&#10;&#10;Write the context the agent should know..."
                  />
                </div>
                {/* Pinned to the bottom of the pane: the editor grows with the document, so on a long
                    one Save would otherwise be far below the fold. */}
                <div className="flex gap-2 sticky bottom-0 z-10 -mx-6 px-6 py-3 bg-white border-t border-gray-100">
                  {canEdit && (
                    <Button onClick={saveDoc} disabled={isSavingDoc}>
                      {isSavingDoc ? (
                        <Loader2 className="w-4 h-4 animate-spin mr-1" />
                      ) : (
                        <Save className="w-4 h-4 mr-1" />
                      )}
                      Save
                    </Button>
                  )}
                  <Button variant="outline" onClick={() => setDocForm(null)}>
                    {canEdit ? 'Cancel' : 'Close'}
                  </Button>
                </div>
                {docForm.id && (
                  <ContextReviewPanel
                    documentId={docForm.id}
                    canEdit={canEdit}
                    isDirty={docSnapshot(docForm) !== docBaselineRef.current}
                    onApplied={adoptSavedDoc}
                    onSetOwner={setOwnerFromReview}
                    onUseInEditor={copyReviewToEditor}
                    onOpenDocument={openLinkedDoc}
                    onReviewChanged={loadReviews}
                  />
                )}
              </CardContent>
            </Card>
          ) : !selectedId ? (
            <Card>
              <CardContent className="py-16 text-center">
                <Library className="w-8 h-8 text-gray-300 mx-auto mb-3" />
                <p className="text-sm text-gray-500">
                  Pick a domain in the tree to see its details and documents here.
                </p>
              </CardContent>
            </Card>
          ) : isLoadingDetail || !detail ? (
            <Card>
              <CardContent className="py-16 flex justify-center">
                <Loader2 className="w-6 h-6 animate-spin text-gray-400" />
              </CardContent>
            </Card>
          ) : (
            <Card>
              <CardHeader className="pb-3">
                <Crumbs items={['Domains', detail.name]} />
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <CardTitle className="text-lg">{detail.name}</CardTitle>
                    {detail.description && (
                      <CardDescription className="mt-1">{detail.description}</CardDescription>
                    )}
                  </div>
                  {canEdit && (
                    <Button size="sm" variant="outline" onClick={openEditDomain} className="shrink-0">
                      <Pencil className="w-3.5 h-3.5 mr-1" /> Edit
                    </Button>
                  )}
                </div>
              </CardHeader>
              <CardContent className="pt-0">
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
                  <Meta label="Type" value={detail.domain_type} />
                  <Meta label="Primary owner" value={detail.primary_owner || '—'} />
                  <Meta label="Secondary owner" value={detail.secondary_owner || '—'} />
                  <Meta label="Reviewers" value={(detail.reviewers || []).join(', ') || '—'} />
                </div>
                {(detail.categories || []).length > 0 && (
                  <div className="mt-3 flex flex-wrap gap-1.5">
                    {detail.categories.map((c) => (
                      <span key={c} className="px-2 py-0.5 rounded-full bg-gray-100 text-gray-600 text-xs">
                        {c}
                      </span>
                    ))}
                  </div>
                )}
                <QualityStrip detail={detail} />
                <p className="mt-4 text-xs text-gray-400">
                  {detail.documents.length > 0
                    ? 'Pick one of this domain’s documents in the tree to edit it here.'
                    : 'Add a document under this domain in the tree to give the agent something to retrieve.'}
                </p>
              </CardContent>
            </Card>
          )}
        </div>
      </div>

      {showReminders && (
        <ContextStalenessPanel onClose={() => setShowReminders(false)} onOpenDocument={openLinkedDoc} />
      )}

      {showImport && (
        <ImportContextCatalogModal
          onClose={() => setShowImport(false)}
          onImported={handleImported}
        />
      )}
    </div>
  );
}

function ReviewBadge({ review }: { review?: ContextReviewSummary }) {
  if (!review) return null;
  if (review.status === 'queued' || review.status === 'running') {
    return (
      <span className="inline-flex items-center gap-1 text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-gray-100 text-gray-500">
        <Loader2 className="w-3 h-3 animate-spin" /> reviewing
      </span>
    );
  }
  if (review.status !== 'completed' || !review.grade) return null;
  const extras = [
    review.recommendation_count ? `${review.recommendation_count} recommendations` : '',
    review.owner_suggestion_count ? 'owner suggestions' : '',
    review.has_rewrite ? 'a proposed rewrite' : '',
  ].filter(Boolean);
  return (
    <span
      className={`text-[10px] font-bold px-1.5 py-0.5 rounded ${gradeStyle(review.grade)} ${
        review.is_outdated ? 'opacity-50' : ''
      }`}
      title={`AI review: ${review.overall_score}/100${extras.length ? `, with ${extras.join(', ')}` : ''}${
        review.is_outdated ? ' (edited since)' : ''
      }`}
    >
      {review.grade}
    </span>
  );
}

// Ties the right pane back to the tree selection on the left, so it always reads
// as "this is what you clicked" rather than a floating panel.
function Crumbs({ items }: { items: string[] }) {
  return (
    <p className="flex items-center gap-1 text-[11px] text-gray-400 min-w-0">
      {items.map((item, i) => (
        <span key={`${item}-${i}`} className="inline-flex items-center gap-1 min-w-0">
          {i > 0 && <ChevronRight className="w-3 h-3 shrink-0" />}
          <span className={`truncate ${i === items.length - 1 ? 'text-gray-600 font-medium' : ''}`}>
            {item}
          </span>
        </span>
      ))}
    </p>
  );
}

// One-line version of QualityStrip for the tree, where horizontal space is tight.
function MiniCompleteness({ detail }: { detail: ContextDomainDetail }) {
  const checks = domainChecks(detail);
  const passed = checks.filter((c) => c.ok).length;
  const ratio = checks.length ? passed / checks.length : 0;
  return (
    <div className="flex items-center gap-1.5 text-[11px] min-w-0" title="Domain completeness">
      <div className="w-12 h-1.5 rounded-full bg-gray-100 overflow-hidden shrink-0">
        <div className={`h-full ${barColor(ratio)}`} style={{ width: `${ratio * 100}%` }} />
      </div>
      <span className={`font-semibold shrink-0 ${scoreColor(ratio)}`}>
        {passed}/{checks.length}
      </span>
      <span className="text-gray-300 shrink-0">·</span>
      <span className="text-gray-500 truncate">{detail.primary_owner || 'no owner'}</span>
    </div>
  );
}

function Meta({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <p className="text-gray-400 uppercase tracking-wide text-[10px] font-semibold">{label}</p>
      <p className="text-gray-700 truncate mt-0.5">{value}</p>
    </div>
  );
}

function StatChip({
  icon,
  label,
  value,
  tone = 'neutral',
}: {
  icon: React.ReactNode;
  label: string;
  value: string | number;
  tone?: 'neutral' | 'good' | 'warn' | 'bad';
}) {
  const valueColor =
    tone === 'good'
      ? 'text-green-600'
      : tone === 'warn'
      ? 'text-amber-600'
      : tone === 'bad'
      ? 'text-red-600'
      : 'text-heading';
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
      <span className="text-accent">{icon}</span>
      <span className={`text-sm font-semibold ${valueColor}`}>{value}</span>
      {label}
    </span>
  );
}

function QualityStrip({ detail }: { detail: ContextDomainDetail }) {
  const checks = domainChecks(detail);
  const passed = checks.filter((c) => c.ok).length;
  const ratio = checks.length ? passed / checks.length : 0;
  const docs = detail.documents || [];
  const published = docs.filter((d) => d.status === 'published').length;
  const drafts = docs.length - published;
  const staleCount = docs.filter((d) => d.is_stale).length;

  return (
    <div className="mt-4 pt-4 border-t border-gray-100 space-y-3">
      <div className="flex items-center gap-4 flex-wrap text-xs">
        {/* Completeness meter */}
        <div className="flex items-center gap-2">
          <Boxes className="w-4 h-4 text-gray-400" />
          <span className="text-gray-500">Completeness</span>
          <div className="w-24 h-1.5 rounded-full bg-gray-100 overflow-hidden">
            <div className={`h-full ${barColor(ratio)}`} style={{ width: `${ratio * 100}%` }} />
          </div>
          <span className={`font-semibold ${scoreColor(ratio)}`}>
            {passed}/{checks.length}
          </span>
        </div>
        <span className="text-gray-300">·</span>
        <span className="text-gray-500">
          {docs.length} docs
          {docs.length > 0 && (
            <span className="text-gray-400">
              {' '}
              ({published} published{drafts > 0 ? `, ${drafts} draft` : ''})
            </span>
          )}
        </span>
        <span className="text-gray-300">·</span>
        <span className="inline-flex items-center gap-1 text-gray-500">
          <Clock className="w-3.5 h-3.5" /> Updated {relativeTime(detail.updated_at)}
          {staleCount > 0 && (
            <span
              className="inline-flex items-center gap-1 ml-1 px-1.5 py-0.5 rounded bg-orange-50 text-orange-600"
              title="Published documents not edited or marked reviewed within the stale threshold"
            >
              <AlertTriangle className="w-3 h-3" /> {staleCount} stale
            </span>
          )}
        </span>
      </div>

      {/* Checklist chips — green when satisfied, muted with what's missing */}
      <div className="flex flex-wrap gap-1.5">
        {checks.map((c) => (
          <span
            key={c.label}
            className={`inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full ${
              c.ok ? 'bg-green-50 text-green-700' : 'bg-gray-100 text-gray-400'
            }`}
          >
            {c.ok ? <CheckCircle2 className="w-3 h-3" /> : <Circle className="w-3 h-3" />}
            {c.label}
          </span>
        ))}
      </div>
    </div>
  );
}

import {
  lazy,
  Suspense,
  useCallback,
  useDeferredValue,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { createPortal } from 'react-dom';
import { useIsMutating, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useBlocker } from '@tanstack/react-router';
import { useTheme } from 'next-themes';
import {
  Copy,
  Download,
  BookMarked,
  ExternalLink,
  GitCompareArrows,
  History,
  Info,
  Lock,
  MoreHorizontal,
  Sparkles,
  SpellCheck2,
} from 'lucide-react';
import { toast } from 'sonner';
import type { EditorView } from '@codemirror/view';

import { auth } from '@/api/queries/auth';
import { citations as citationQueries } from '@/api/queries/citations';
import { ApiError, createRequestId } from '@/api/client';
import {
  outline as outlineQueries,
  useRestoreVersionMutation,
  useUpdateOutlineNodeMutation,
} from '@/api/queries/outline';
import { proofreadKey } from '@/api/queries/revisions';
import { runs as runQueries } from '@/api/queries/runs';
import type { OutlineNode, OutlineNodeUpdate, SectionVersion, Source } from '@/api/types';
import type { CitableSource } from '@/features/editor/wysiwyg/citation-picker';
import { referenceSummary, sourceSearchText } from '@/features/sources/lib/csl';
import { PaneToolbar } from '@/components/layout/pane-toolbar';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuShortcut,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { BINDINGS, shortcutLabel } from '@/features/commands/bindings';
import type { EditorCommandId } from '@/features/commands/keys';
import { useRegisterCommands, type Command } from '@/features/commands/registry';
import {
  ChapterOptionsPopover,
  type ChapterOptionsFocus,
} from '@/features/editor/components/chapter-options-popover';
import { EditorStatusBar } from '@/features/editor/components/editor-status-bar';
import { FigurePicker } from '@/features/editor/components/figure-picker';
import { HeaderIconButton } from '@/features/editor/components/header-icon-button';
import { LockContentButton } from '@/features/editor/components/lock-content-button';
import { SaveStatusBadge } from '@/features/editor/components/save-status-badge';
import { WriteBody } from '@/features/editor/components/write-body';
import { isWriteEditingEnabled } from '@/features/editor/lib/write-editing';
import { SourcesDrawer, type SourcesDrawerView } from '@/features/editor/components/sources-drawer';
import {
  CitationEvidenceDialog,
  type OpenCitation,
} from '@/features/editor/components/citation-evidence-dialog';
import { CitationPopover } from '@/features/editor/components/citation-popover';
import { CitationCheckButton } from '@/features/editor/components/citation-check-button';
import { useStartCitationCheck } from '@/features/editor/hooks/use-start-citation-check';
import { CitationStatusContext, citationStatuses } from '@/features/editor/lib/citation-evidence';
import { useCitationRendering } from '@/features/editor/hooks/use-citation-rendering';
import {
  CitationLabelContext,
  CitationRenderingContext,
  citationSignatures,
  clusterLabeler,
  entriesForClusters,
} from '@/features/editor/lib/citation-rendering';
import { SectionEditor } from '@/features/editor/components/section-editor';
import { selectSourceRange } from '@/features/editor/lib/select-source-range';
import { locateHit, locatePassage } from '@/features/commands/book-search';
import { REVEAL_TTL_MS, useRevealStore } from '@/features/commands/reveal-store';
import { SectionJumpSelect } from '@/features/editor/components/section-jump-select';
import { useEffectiveSources } from '@/features/editor/hooks/use-effective-sources';
import type { RagCitation } from '@/features/editor/lib/rag-citation';
import { FiguresContext } from '@/features/editor/lib/figure-context';
import { useFigureEnvironment } from '@/features/editor/hooks/use-figures';
import { useDebouncedMutation } from '@/features/editor/hooks/use-debounced-mutation';
import { useSectionComments } from '@/features/editor/hooks/use-section-comments';
import {
  anchorFocusedOf,
  anchorHighlightsMatch,
  setAnchorHighlights,
  setFocusedAnchor,
} from '@/features/editor/lib/cm-anchor-highlights';
import { normalizeEol } from '@/features/editor/lib/eol';
import { sha256Hex } from '@/lib/content-hash';
import { problemMessage } from '@/features/editor/margin/errors';
import {
  SectionConflictDialog,
  type SeenVersion,
} from '@/features/editor/components/section-conflict-dialog';
import { ConfirmDialog } from '@/components/confirm-dialog';
import { anchorFromUnitRange, CodePointIndex, type Anchor } from '@/features/editor/lib/anchors';
import type { MarkdownEditorHandle } from '@/features/editor/wysiwyg/markdown-editor';
import type { MarginCardContext } from '@/features/editor/margin/card-registry';
import { writeGeometry, sourceGeometry } from '@/features/editor/margin/geometry';
import { useMarginHost } from '@/features/editor/margin/margin-host';
import type { RewriteBlock } from '@/features/editor/margin/card-registry';
import { toServerAnchor } from '@/features/editor/lib/server-anchor';
import { useProjectRuns } from '@/features/runs/hooks/use-project-runs';
import { MarginPanel } from '@/features/editor/margin/margin-panel';
import { observePaperRegion } from '@/features/commands/paper-center';
import { useCopilot } from '@/features/editor/margin/use-copilot';
import { notAllowedReason, useProjectAccess } from '@/features/projects/access';
import { useSuggestionStreams } from '@/features/editor/margin/suggestion-progress';
import { parseReviewSummary } from '@/features/editor/lib/card-payloads';
import { useMarginStore } from '@/features/editor/margin/margin-store';
import { SelectionLayer } from '@/features/editor/margin/selection-layer';
import { isUnsavedStatus } from '@/features/editor/lib/save-status';
import { characterCount, wordCount } from '@/features/editor/lib/word-count';
import { findSectionArtifact } from '@/features/exports/lib/artifacts';
import { fileContentUrl } from '@/features/exports/lib/file-url';
import { isLeaf } from '@/features/outline/model';
import { useEditorSelectionStore } from '@/stores/editor-selection-store';
import { useRightColumn } from '@/components/layout/use-right-pane';
import { useEditorStore, useEditorView } from '@/stores/editor-store';

const SOURCES_DRAWER_ID = 'editor-sources-drawer';
const NO_CITATIONS: readonly RagCitation[] = [];

// What the review changed (issue #321): a dialog loaded with its first opening.
const RevisionChangesDialog = lazy(() => import('@/features/review/components/revision-changes'));
// The section's history (issue #364): loaded with its first opening.
const SectionHistoryDialog = lazy(() => import('./section-history-dialog'));

interface ManuscriptSheetProps {
  projectId: string;
  node: OutlineNode;
  projectTitle: string;
  lastRunId?: string | null;
  flatNodes: readonly OutlineNode[];
  outlineOpen: boolean;
  onSelectNode: (nodeId: string) => void;
  /** Open with the prompt window on Rewrite, with this instruction ("Regenerate again" on a run page). */
  initialRewrite?: { instruction: string } | null;
  onInitialRewriteConsumed?: () => void;
  /** Open Chapter options on this field (the outline row's brief action). */
  openOptions?: ChapterOptionsFocus | null;
  onOpenOptionsConsumed?: () => void;
  /** Open what the review changed (the review overview's Fixed cell). */
  openChanges?: boolean;
  onOpenChangesConsumed?: () => void;
}

/**
 * The centre pane's main content once a section is selected: a toolbar
 * (content lock, Write/Source toggle, Chapter options, Copilot, section jump select, copy,
 * "open in run", save status), the manuscript "sheet" (Write) or the raw `SectionEditor`
 * (Source), and the status bar.
 * Owns the debounced-autosave wiring (`useDebouncedMutation` over
 * `useUpdateOutlineNodeMutation`) so both the write and source views edit
 * the same in-memory draft.
 */

/** A source as the Write view's citation picker lists it. */
/** The section a location's search selects (`?node=`). */
function sectionOf(search: unknown): string | undefined {
  const node = (search as { node?: unknown } | null)?.node;
  return typeof node === 'string' ? node : undefined;
}

function citableSource(source: Source): CitableSource {
  const summary = referenceSummary(source);
  return {
    kbSourceId: source.kbSourceId,
    label: summary || source.name,
    detail:
      source.bibRecord?.title && source.bibRecord.title !== summary
        ? source.bibRecord.title
        : summary
          ? source.name
          : '',
    search: sourceSearchText(source),
    slides: source.type === 'ppt',
    locatorCount: source.locatorCount ?? null,
  };
}

export function ManuscriptSheet({
  projectId,
  node,
  projectTitle,
  lastRunId,
  flatNodes,
  outlineOpen,
  onSelectNode,
  initialRewrite = null,
  onInitialRewriteConsumed,
  openOptions = null,
  onOpenOptionsConsumed,
  openChanges = false,
  onOpenChangesConsumed,
}: ManuscriptSheetProps) {
  const view = useEditorView();
  const setView = useEditorStore((state) => state.setView);
  const { resolvedTheme } = useTheme();

  const useLatex = node.contentLatex.length > 0 && node.contentMarkdown.length === 0;
  const field = useLatex ? 'contentLatex' : 'contentMarkdown';
  // Read-only while a run writes it, and always for a role that may not edit (issue #341).
  const { can, role } = useProjectAccess();
  const notAllowed = notAllowedReason(role);
  const generating = node.status === 'drafting';
  // A full run replaces every section that is not content-locked when it finishes: what is typed
  // into one meanwhile would be lost, so the server refuses it (`run_active`, issue #364). Locking
  // the section keeps it out of the run and makes it editable again.
  const { runningRun, queuedRuns, activeRuns } = useProjectRuns(projectId);
  const lockedNow = (flatNodes.find((item) => item.id === node.id) ?? node).contentLocked;
  const rewriting = !generating && !lockedNow && activeRuns.some((run) => run.kind === 'full');
  const runWrites = generating || rewriting;
  const readOnly = runWrites || !can.edit;

  // Counted over LF text everywhere (CodeMirror normalises line endings, so anchors must too).
  const serverText = normalizeEol(node[field]);
  const [draft, setDraft] = useState(serverText);
  // The status bar's counts read the whole text; they may trail the typing by a frame.
  const countedDraft = useDeferredValue(draft);
  /** Bumped when the draft is replaced from outside (server content): anchors are re-resolved from their quotes. */
  const [resetKey, setResetKey] = useState(0);
  /** Another change to this section arrived while there were unsaved edits (shown, never applied silently). */
  const [incoming, setIncoming] = useState<string | null>(null);
  const [optionsOpen, setOptionsOpen] = useState(false);
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const [drawerView, setDrawerView] = useState<SourcesDrawerView>('sources');
  const sourcesButtonRef = useRef<HTMLButtonElement>(null);
  const [optionsFocus, setOptionsFocus] = useState<ChapterOptionsFocus>('brief');
  const setSelection = useEditorSelectionStore((state) => state.setSelection);
  const [composeTick, setComposeTick] = useState(0);
  /** Bumped after an outside replace-all so the highlights are pushed again onto the new text. */
  const [pushTick, setPushTick] = useState(0);
  // The text pane's scroll container (Write) and the CodeMirror view (Source): what the margin
  // measures anchors against.
  const [region, setRegion] = useState<HTMLElement | null>(null);
  // The header's search field lines up with the paper, which is centred in this region (#306).
  useEffect(() => (region ? observePaperRegion(region) : undefined), [region]);
  const [cmView, setCmView] = useState<EditorView | null>(null);
  /** The editable Write view, once it exists (the read-only first paint has none). */
  const [editor, setEditor] = useState<MarkdownEditorHandle | null>(null);
  const citeOnClose = useRef(false);
  /** Where the Source view puts its selection when it opens (from the Write view's selection or an atom). */
  const [sourceSelection, setSourceSelection] = useState<{
    from: number;
    to: number;
    reveal: boolean;
  } | null>(null);
  /** Where the Write view puts its selection when it opens (the Source view's), consumed once. */
  const writeSelectionRef = useRef<{ from: number; to: number; reveal: boolean } | null>(null);
  /** Where the text was scrolled to (as a fraction of its scroll range) when the view was switched. */
  const carryScrollRef = useRef<number | null>(null);
  const paneRef = useRef<HTMLDivElement>(null);

  // The outline's flat cache is what mutations patch optimistically, so the lock button and
  // Chapter options read their node from it (falling back to the fetched copy) to stay live.
  const liveNode = flatNodes.find((item) => item.id === node.id) ?? node;

  // The `sections/<cliKey>.md` artifact the last full run produced for this node, if any — lets
  // the toolbar offer a direct "Download section .md" link (issue #22) alongside "Copy Markdown".
  const { data: lastRunArtifacts } = useQuery({
    ...runQueries.artifacts(lastRunId ?? ''),
    enabled: !!lastRunId,
  });
  const sectionArtifact = findSectionArtifact(lastRunArtifacts?.items, node.cliKey);

  const updateMutation = useUpdateOutlineNodeMutation(projectId, node.id, { handlesErrors: true });
  /** Why the last save failed, when it was not a conflict (the badge says "Error saving", this says why). */
  const [saveError, setSaveError] = useState<string | null>(null);
  const queryClient = useQueryClient();
  // What this editor has sent (and so what coming back from the server is not "someone else's change").
  const sentRef = useRef(new Set<string>());
  // The text the draft is based on, as the SERVER holds it: raw (line endings included), its
  // `contentHash`, and the LF-normalised copy edits are compared against. Moved only when the
  // baseline itself moves - an adoption, this editor's own successful save, "Keep mine" - never
  // by whatever the query cache happens to hold when a save runs: a save made on top of text the
  // user has not seen (an accept that landed meanwhile) must be refused as a conflict, not pass
  // with the newer text's hash and overwrite it.
  const baselineRef = useRef(normalizeEol(node[field]));
  const baseRawRef = useRef(node[field]);
  const baseHashRef = useRef<string | null>(useLatex ? null : (node.contentHash ?? null));
  /** Hashes of baselines this editor has moved past, and the newest `updatedAt` it has seen. */
  const supersededRef = useRef(new Set<string>());
  const knownUpdatedAtRef = useRef(node.updatedAt);
  const moveBaseline = useCallback(
    (raw: string, hash: string | null | undefined, updatedAt?: string) => {
      const previous = baseHashRef.current;
      if (previous && previous !== hash) supersededRef.current.add(previous);
      baselineRef.current = normalizeEol(raw);
      baseRawRef.current = raw;
      // A node's `contentHash` is of its Markdown: a LaTeX section's baseline is hashed from its
      // raw LaTeX when a save needs it, never taken from there.
      baseHashRef.current = useLatex ? null : (hash ?? null);
      if (updatedAt && updatedAt > knownUpdatedAtRef.current) knownUpdatedAtRef.current = updatedAt;
    },
    [useLatex],
  );

  /** This editor instance, so its autosaves form one history version per editing session. */
  const [editSession] = useState(createRequestId);
  /** Fetches the other version after a refused save (set below, once its helpers exist). */
  const onConflictRef = useRef<() => void>(() => undefined);
  const { status, schedule, flush, cancel, hold, flushEdits, whenIdle } =
    useDebouncedMutation<string>({
      onSave: async (text) => {
        // Bounded: only the last few saves matter for recognising our own content coming back.
        sentRef.current.add(text);
        if (sentRef.current.size > 8)
          sentRef.current.delete(sentRef.current.values().next().value!);
        const body: OutlineNodeUpdate = useLatex
          ? { contentLatex: text }
          : { contentMarkdown: text };
        // Without the hash of the text this draft was based on the server would take the write as
        // last-write-wins and overwrite an accepted suggestion or another editor's save. A LaTeX
        // section's hash is of its LaTeX, which only this client hashes.
        const expectedContentHash =
          baseHashRef.current ?? (await sha256Hex(baseRawRef.current)) ?? undefined;
        if (expectedContentHash) body.expectedContentHash = expectedContentHash;
        // One history version per editing session of this editor (issue #364).
        if (!useLatex) body.editSession = editSession;
        try {
          const saved = await updateMutation.mutateAsync(body);
          // What this save wrote is the new baseline, with the hash the server gave it.
          moveBaseline(
            text,
            useLatex ? null : (saved.contentHash ?? (await sha256Hex(text))),
            saved.updatedAt,
          );
          setSaveError(null);
          return saved;
        } catch (error) {
          if (error instanceof ApiError && error.problem?.code === 'content_conflict') {
            // The section changed under this draft: fetch the other version. The effect below turns
            // it into the "changed elsewhere" notice (Compare / Take theirs) - the save is never
            // retried over it.
            sentRef.current.delete(text);
            setSaveError(null);
            onConflictRef.current();
          } else {
            setSaveError(problemMessage(error));
          }
          throw error;
        }
      },
    });

  // `EditorPane` mounts this component with `key={node.id}`, so a different
  // node selection remounts it fresh (new `useState` initial value) rather
  // than needing an effect to reset `draft` — see React's "resetting state
  // when a prop changes" guidance.
  const flushRef = useRef(flush);
  useEffect(() => {
    flushRef.current = flush;
  }, [flush]);

  // Stable identities (here, `closeSources` and the store's `setSelection`) keep `SectionEditor`'s
  // CodeMirror extensions from being reconfigured on every keystroke or caret move.
  const handleChange = useCallback(
    (value: string) => {
      if (readOnly) return;
      setDraft(value);
      schedule(value);
    },
    [readOnly, schedule],
  );

  // The selection (caret readout, selection toolbar) belongs to whichever view is showing;
  // clear it when that view goes away.
  useEffect(() => {
    return () => {
      setSelection(null);
      setCmView(null);
      setEditor(null);
    };
  }, [view, setSelection]);

  const closeSources = useCallback(() => setSourcesOpen(false), []);
  // A citation chip opens the sources drawer on its Citations list (where the old right-pane tab went).
  const showCitationSources = useCallback(() => {
    setDrawerView('citations');
    setSourcesOpen(true);
  }, []);
  // Issue #367: a chip opens what stands behind it; its dialog leads on to the sources drawer.
  const [openCitation, setOpenCitation] = useState<OpenCitation | null>(null);
  const handleCitationClick = (signature: string, offset: number | null) =>
    setOpenCitation({ signature, offset });

  function handleCopy() {
    navigator.clipboard
      .writeText(draft)
      .then(() => toast.success('Markdown copied to clipboard'))
      .catch(() => toast.error('Could not copy to clipboard'));
  }

  const citations = node.ragCitations ?? NO_CITATIONS;
  const effectiveSources = useEffectiveSources(projectId, node.id, flatNodes);
  const figureEnvironment = useFigureEnvironment(projectId, flatNodes, node.id, draft);
  const sectionSourceIds = useMemo(
    () => new Set(effectiveSources.sources.map((source) => source.id)),
    [effectiveSources.sources],
  );
  const citableSources = useMemo(
    () => effectiveSources.sources.map(citableSource),
    [effectiveSources.sources],
  );
  // Issue #176: the citations in the project's style, rendered by the API.
  const citationsById = useMemo(
    () => new Map(citations.map((citation) => [citation.id, citation])),
    [citations],
  );
  const signatures = useMemo(
    () => (useLatex ? [] : citationSignatures(countedDraft)),
    [useLatex, countedDraft],
  );
  // Issue #367: the excerpt and the check behind each citation the last run imported. Until they
  // load, chips show no status rather than a wrong one.
  const { data: evidence } = useQuery({
    ...citationQueries.evidence(projectId, node.id),
    enabled: citations.length > 0,
  });
  const evidenceByKey = useMemo(
    () => new Map((evidence ?? []).map((entry) => [entry.id, entry])),
    [evidence],
  );
  const statuses = useMemo(
    () =>
      useLatex || (citations.length > 0 && evidence === undefined)
        ? null
        : citationStatuses(draft, evidence ?? []),
    [useLatex, citations.length, evidence, draft],
  );
  const { rendering, payload: citationPayload } = useCitationRendering(
    projectId,
    liveNode.updatedAt,
  );
  // Reviewer text on the cards and in the Changes view names the citations as the chips do.
  const labelCluster = useMemo(
    () => clusterLabeler(effectiveSources.sourceNames, rendering, citationsById),
    [effectiveSources.sourceNames, rendering, citationsById],
  );
  const bibliography = useMemo(
    () => ({
      style: citationPayload?.style,
      section: entriesForClusters(
        signatures,
        citationsById,
        rendering,
        citationPayload?.bibliography ?? [],
      ),
      book: citationPayload?.bibliography ?? [],
      loading: citationPayload === undefined,
    }),
    [citationPayload, signatures, citationsById, rendering],
  );
  // Non-leaf nodes (chapters/parts with children) never get LLM-generated content — only leaf
  // sections do (book_builder.py's generate_contents walks leaves only) — so the empty-state
  // copy and the copilot must not offer generation for them (issue #77's 409 guard covers the API
  // side; this covers the UI so the offer isn't made in the first place).
  const nodeIsLeaf = isLeaf(node.id, flatNodes);
  /** The Write view can be typed into: Markdown (not LaTeX), not being generated, a leaf section. */
  const writeEditable = isWriteEditingEnabled() && !readOnly && !useLatex && nodeIsLeaf;

  // ---- server content changed under an open editor (an accepted suggestion, another user) ----------
  const draftRef = useRef(draft);
  useEffect(() => {
    draftRef.current = draft;
  }, [draft]);
  const nodeRef = useRef(node);
  useEffect(() => {
    nodeRef.current = node;
  }, [node]);
  /** The other version waiting for the user's choice, raw, with its hash (null until known). */
  const incomingRef = useRef<{ raw: string; hash: string | null } | null>(null);

  /** Set when the person chose to leave and discard: nothing is saved on the way out. */
  const discardRef = useRef(false);
  useEffect(
    () => () => {
      // Leaving saves what is pending - unless it was discarded on purpose, or the server's text moved
      // under it (the save would only be refused again).
      if (!discardRef.current && incomingRef.current === null) flushRef.current();
    },
    [],
  );

  const adoptServerContent = useCallback(
    (raw: string, hash?: string | null, updatedAt?: string) => {
      const next = normalizeEol(raw);
      cancel();
      moveBaseline(raw, hash, updatedAt);
      sentRef.current.clear();
      incomingRef.current = null;
      setIncoming(null);
      setDraft(next);
      setResetKey((key) => key + 1);
    },
    [cancel, moveBaseline],
  );

  /** Shows the "changed elsewhere" notice and holds autosave, at once (not after the next render). */
  const showIncoming = useCallback(
    (raw: string, hash: string | null | undefined) => {
      incomingRef.current = { raw, hash: hash ?? null };
      setIncoming(normalizeEol(raw));
      hold(true);
    },
    [hold],
  );

  useEffect(() => {
    const current = nodeRef.current;
    if (serverText === baselineRef.current) return;
    // A fetch that began before this editor's own save or adoption can answer with the text from
    // before it: never take a version older than what was last adopted or saved as "the server's".
    if (
      current.contentHash &&
      supersededRef.current.has(current.contentHash) &&
      current.updatedAt <= knownUpdatedAtRef.current
    ) {
      return;
    }
    const unsaved = draftRef.current !== baselineRef.current;
    const ours = sentRef.current.has(serverText) || serverText === draftRef.current;
    if (ours) {
      // Our own save coming back (or the other side reverted to what we have).
      moveBaseline(current[field], current.contentHash, current.updatedAt);
      incomingRef.current = null;
      setIncoming(null);
      // The server holds exactly the draft (a refused save whose other version turned out equal):
      // nothing is left to save, and a failed-save state would be stale.
      if (serverText === draftRef.current) cancel();
      return;
    }
    if (!unsaved) adoptServerContent(current[field], current.contentHash, current.updatedAt);
    else showIncoming(current[field], current.contentHash);
  }, [serverText, field, adoptServerContent, showIncoming, moveBaseline, cancel]);

  // After a refused save: fetch the other version. Cancelled by a save or an accept that starts
  // meanwhile: nothing to report. Handled here, not only by the effect above: when the cache already
  // held that version (a choice made in the comparison on an older one) the effect does not run again.
  useEffect(() => {
    onConflictRef.current = () => {
      queryClient
        .fetchQuery({ ...outlineQueries.node(projectId, node.id), staleTime: 0 })
        .then((fresh) => {
          const raw = fresh[field];
          const fetched = normalizeEol(raw);
          if (fetched === baselineRef.current || incomingRef.current !== null) return;
          if (fetched === draftRef.current) {
            moveBaseline(raw, fresh.contentHash, fresh.updatedAt);
            cancel();
          } else {
            showIncoming(raw, fresh.contentHash);
          }
        })
        .catch(() => undefined);
    };
  }, [queryClient, projectId, node.id, field, moveBaseline, cancel, showIncoming]);

  // A conflicting change from elsewhere is pending: nothing may be saved until the user has chosen.
  useEffect(() => {
    hold(incoming !== null);
    return () => hold(false);
  }, [incoming, hold]);

  /**
   * "Keep mine", chosen in the comparison: the version it showed is deliberately overwritten by the
   * draft, based on that version's hash - a newer one that arrived meanwhile is refused again.
   */
  const keepMine = useCallback(
    async (seen: SeenVersion) => {
      // Behind this editor's own save, if one is still in flight: its outcome can change what the
      // other version is (or whether there is one), and moving the baseline under it would race.
      await whenIdle();
      if (!incomingRef.current) return;
      moveBaseline(seen.raw, seen.hash);
      incomingRef.current = null;
      setIncoming(null);
      hold(false);
      schedule(draftRef.current);
      flush();
    },
    [hold, schedule, flush, moveBaseline, whenIdle],
  );
  /** The comparison of the draft with the other version (issue #364). */
  const [comparing, setComparing] = useState(false);
  if (comparing && incoming === null) setComparing(false);

  // ---- margin: comments anchored to ranges of the text (issue #182, phase 2) ------------------
  const marginHost = useMarginHost();
  const { data: me } = useQuery(auth.me());
  // The server anchors against `contentMarkdown` only: a LaTeX-only section gets no range comments.
  const anchorsEnabled = !useLatex;
  const section = useSectionComments(projectId, node.id, draft, {
    resetKey,
    anchorsEnabled,
  });
  const focusedId = useMarginStore((state) => state.focusedId);
  const focusThread = useMarginStore((state) => state.focus);
  const focusCard = useMarginStore((state) => state.focusCard);
  const openComposer = useMarginStore((state) => state.openComposer);
  const resetMargin = useMarginStore((state) => state.reset);
  const { revealMargin } = useRightColumn();

  // Margin state is per open section (the sheet is keyed by node id).
  const restoreComposer = useMarginStore((state) => state.restoreComposer);
  useEffect(() => {
    resetMargin();
    // The composer this section was left with (an unsent prompt or comment) comes back with it.
    restoreComposer(node.id);
    return () => resetMargin(node.id);
  }, [resetMargin, restoreComposer, node.id]);

  const reviewSummary = useMemo(
    () => parseReviewSummary(liveNode.reviewSummary),
    [liveNode.reviewSummary],
  );

  // What the review changed (issues #310, #321): offered only where the engine kept the revision's
  // rounds; a dialog, loaded with its first opening and kept for the close animation.
  const hasRounds = (reviewSummary?.revisionRounds ?? 0) > 0;
  const [changesOpen, setChangesOpen] = useState(false);
  const [changesLoaded, setChangesLoaded] = useState(false);
  // A run that leaves the section without rounds closes it (it must not come back by itself later).
  if (changesOpen && !hasRounds) setChangesOpen(false);
  // Where the focus goes when it closes: back to the control that opened it (a Radix dialog only
  // returns it to its own trigger, and this one has none), to where Fix with Copilot leads, else
  // (opened from the review overview, or its opener gone) to the text.
  const changesReturn = useRef<HTMLElement | (() => void) | null>(null);
  function showChanges() {
    const opener = document.activeElement;
    changesReturn.current =
      opener instanceof HTMLElement && opener !== document.body ? opener : null;
    setChangesLoaded(true);
    setChangesOpen(true);
  }

  // A section reviewed before review rows existed has only the old flattened notes: no summary and no cards.
  const legacyNotes =
    !reviewSummary &&
    liveNode.reviewerNotes?.trim() &&
    !section.threads.some((thread) => thread.kind === 'review')
      ? liveNode.reviewerNotes
      : null;

  const geometry = useMemo(() => {
    if (view === 'source') return cmView ? sourceGeometry(cmView) : null;
    return region ? writeGeometry(region, editor?.locateTop) : null;
  }, [view, cmView, region, editor]);

  // Source: the decoration field tracks every range through the editor's own change sets. Pushed to
  // only when the resolved set really differs from what it already holds (never per keystroke), and
  // never in the middle of an IME composition.
  useEffect(() => {
    if (view !== 'source' || !cmView) return undefined;
    const onCompositionEnd = () => setComposeTick((tick) => tick + 1);
    cmView.dom.addEventListener('compositionend', onCompositionEnd);
    if (!cmView.composing) {
      const effects = [];
      if (!anchorHighlightsMatch(cmView.state, section.highlights)) {
        effects.push(setAnchorHighlights.of(section.highlights));
      }
      if (anchorFocusedOf(cmView.state) !== focusedId) effects.push(setFocusedAnchor.of(focusedId));
      if (effects.length > 0) cmView.dispatch({ effects });
    }
    return () => cmView.dom.removeEventListener('compositionend', onCompositionEnd);
  }, [view, cmView, section.highlights, focusedId, composeTick, pushTick]);

  // The editor reports where tracked ranges went after each edit. A replace-all from outside says
  // nothing about that: the anchors are re-resolved from their quotes instead (`resetKey`).
  const { reportMapped } = section;
  const handleHighlightsMapped = useCallback(
    (ranges: Map<string, { start: number; end: number } | null>, external: boolean) => {
      if (!external) reportMapped(ranges);
      // The replace collapsed every tracked range: push the freshly resolved ones once it has landed.
      else setPushTick((tick) => tick + 1);
    },
    [reportMapped],
  );

  // Write: highlights are painted over the rendered text without touching it (or the selection).
  const writeMarks = useMemo(
    () => section.highlights.filter((highlight) => !highlight.hidden),
    [section.highlights],
  );

  const handleHighlightClick = useCallback(
    (ids: string[]) => {
      const id = ids[0];
      if (!id) return;
      focusThread(id);
      revealMargin();
    },
    [focusThread, revealMargin],
  );

  // ---- Write <-> Source: the draft is one string, so only the selection needs to travel -------------
  const selectionUnits = useCallback((): { from: number; to: number } | null => {
    const selection = useEditorSelectionStore.getState().selection;
    if (!selection) return null;
    const index = new CodePointIndex(draftRef.current);
    return { from: index.toUnit(selection.from), to: index.toUnit(selection.to) };
  }, []);

  const changeView = useCallback(
    (next: 'write' | 'source') => {
      if (next === view) return;
      const range = view === 'write' && editor ? editor.sourceSelection() : selectionUnits();
      const scroller = view === 'source' ? cmView?.scrollDOM : region;
      const focused =
        view === 'source'
          ? !!cmView?.hasFocus
          : !!editor && !!region?.contains(document.activeElement);
      // A caret that was only reported (nothing was selected or typed) does not move the text.
      const carried = range ? { ...range, reveal: range.from !== range.to || focused } : null;
      if (next === 'source') setSourceSelection(carried);
      else writeSelectionRef.current = carried;
      // Roughly the same place in the text: the same fraction of the scroll range.
      const max = scroller ? scroller.scrollHeight - scroller.clientHeight : 0;
      carryScrollRef.current = scroller && max > 0 ? scroller.scrollTop / max : null;
      setView(next);
    },
    [view, editor, cmView, region, selectionUnits, setView],
  );

  // After a switch, the new view is scrolled to the same fraction of its range (once).
  useEffect(() => {
    const fraction = carryScrollRef.current;
    if (fraction === null) return undefined;
    const scroller = view === 'source' ? cmView?.scrollDOM : region;
    if (!scroller) return undefined;
    const frame = requestAnimationFrame(() => {
      const max = scroller.scrollHeight - scroller.clientHeight;
      if (max > 0 && carryScrollRef.current === fraction) scroller.scrollTop = fraction * max;
      carryScrollRef.current = null;
    });
    return () => cancelAnimationFrame(frame);
  }, [view, cmView, region, editor]);

  /**
   * The Write view asks for its selection when it is created: the Source view's (a toggle: the caret
   * goes there, focus stays where the person put it), or what was selected in the read-only text it
   * replaces (an upgrade: the editor takes focus so the selection stays visible, unless the person has
   * moved on to something else).
   */
  const initialWriteSelection = useCallback(() => {
    const carried = writeSelectionRef.current;
    writeSelectionRef.current = null;
    if (carried) return { ...carried, focus: false };
    const own = selectionUnits();
    return own ? { ...own, focus: true } : null;
  }, [selectionUnits]);

  /** An atom (math, a table, a callout...) is edited in Source: switch there with its source selected. */
  const handleEditInSource = useCallback(
    (range: { from: number; to: number }) => {
      setSourceSelection({ ...range, reveal: true });
      setView('source');
    },
    [setView],
  );

  const handleRefused = useCallback(() => {
    toast.error('That change cannot be written as Markdown here. Make it in the Source view.', {
      id: 'write-refused',
    });
  }, []);

  const clearSourceSelection = useCallback(() => setSourceSelection(null), []);

  const restoreEditorFocus = useCallback(() => {
    if (view === 'source') cmView?.focus();
    else if (editor) editor.focus();
    else region?.focus();
  }, [view, cmView, editor, region]);

  // A hit of the book search (issue #291): selected and scrolled into view in the current view, once
  // its editor is there. A Write view that cannot be edited here (a LaTeX section, a section with
  // sub-sections, a read-only one) has no selection to show it with: the Source view does.
  const revealRequest = useRevealStore((state) =>
    state.request?.nodeId === node.id ? state.request : null,
  );
  const revealDone = useRevealStore((state) => state.done);
  useEffect(() => {
    if (!revealRequest) return;
    if (Date.now() - revealRequest.at > REVEAL_TTL_MS) {
      revealDone();
      return;
    }
    const range =
      revealRequest.passage !== undefined
        ? locatePassage(draftRef.current, revealRequest.passage, revealRequest.start)
        : locateHit(draftRef.current, revealRequest.query, revealRequest.start, revealRequest.end);
    if (!range) {
      revealDone();
      return;
    }
    const [from, to] = range;
    if (view === 'write' && !writeEditable) {
      setSourceSelection({ from, to, reveal: true });
      setView('source');
      revealDone();
      return;
    }
    if (view === 'source') {
      if (!cmView) return;
      selectSourceRange(cmView, from, to);
      cmView.focus();
    } else {
      if (!editor) return;
      editor.select(from, to);
      editor.focus();
    }
    revealDone();
  }, [revealRequest, revealDone, view, writeEditable, cmView, editor, setView]);

  const statusRef = useRef(status);
  useEffect(() => {
    statusRef.current = status;
  }, [status]);
  const hasUnsavedEdits = useCallback(
    () => draftRef.current !== baselineRef.current || isUnsavedStatus(statusRef.current),
    [],
  );

  /**
   * The server now holds `raw` (an accepted suggestion, its undo). Adopted at once when the editor
   * has nothing unsaved; otherwise the draft stays exactly as typed and the "changed elsewhere"
   * notice offers the choice - set before the caller releases its hold, so nothing can save over it.
   */
  const applyServerContent = useCallback(
    (raw: string, hash?: string | null) => {
      if (hasUnsavedEdits()) showIncoming(raw, hash);
      else adoptServerContent(raw, hash);
    },
    [hasUnsavedEdits, showIncoming, adoptServerContent],
  );

  // Holds autosave for a write the server makes to the section (an accept, its undo): the pending
  // edits are saved first, then nothing is saved until the returned function releases the hold.
  const holdCounter = useRef(0);
  const holdSaving = useCallback(async () => {
    await flushEdits();
    holdCounter.current += 1;
    const reason = `copilot:${holdCounter.current}`;
    hold(true, reason);
    return () => {
      hold(false, reason);
      // Edits typed meanwhile are saved now - unless the server's text moved under them, in which
      // case the notice owns them and saving waits for the user's choice.
      if (incomingRef.current === null) flush();
    };
  }, [flushEdits, hold, flush]);

  // ---- history (issue #364) -------------------------------------------------------------------
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyLoaded, setHistoryLoaded] = useState(false);
  const restoreMutation = useRestoreVersionMutation(projectId, node.id);
  const restoreVersion = useCallback(
    async (version: SectionVersion) => {
      // Like an accept: what is typed is saved first, then held while the server writes the text.
      const release = await holdSaving();
      try {
        const expectedContentHash = baseHashRef.current ?? (await sha256Hex(baseRawRef.current));
        if (!expectedContentHash) throw new Error('This browser cannot check the section text.');
        const saved = await restoreMutation.mutateAsync({
          versionId: version.id,
          expectedContentHash,
        });
        applyServerContent(saved.contentMarkdown, saved.contentHash);
      } finally {
        release();
      }
    },
    [holdSaving, restoreMutation, applyServerContent],
  );

  const getDraft = useCallback(() => draftRef.current, []);
  // The server stores the text as it was written: with CR LF endings the editor's (LF) offsets would
  // point at the wrong place, so they are left out and the server finds the quote itself.
  const serverAnchor = useCallback(
    (anchor: Parameters<typeof toServerAnchor>[0]) =>
      toServerAnchor(anchor, { crlf: baseRawRef.current.includes('\r') }),
    [],
  );
  const anchorFor = useCallback(
    (range: { start: number; end: number }) =>
      anchorFromUnitRange(draftRef.current, range.start, range.end),
    [],
  );
  const proofreading = useIsMutating({ mutationKey: proofreadKey(projectId) }) > 0;
  const copilot = useCopilot({
    projectId,
    nodeId: node.id,
    getText: getDraft,
    flushEdits,
    enabled: anchorsEnabled,
    serverAnchor,
  });
  useSuggestionStreams(projectId, node.id, section.threads);

  // The review overview's Fixed cell lands here (one navigation, like the brief below): the dialog
  // opens over this section, then the request is dropped from the URL. Its opener is gone with the
  // overview, so closing it gives the focus to the text.
  const [seenChanges, setSeenChanges] = useState(false);
  if (openChanges !== seenChanges) {
    setSeenChanges(openChanges);
    if (openChanges && hasRounds) {
      setChangesLoaded(true);
      setChangesOpen(true);
    }
  }
  useEffect(() => {
    if (!openChanges) return;
    changesReturn.current = null;
    onOpenChangesConsumed?.();
  }, [openChanges, onOpenChangesConsumed]);

  // The outline row's brief action lands here: Chapter options opens on the brief (state adjusted
  // while rendering, when the request arrives), then the request is dropped from the URL.
  const [seenOptions, setSeenOptions] = useState<ChapterOptionsFocus | null>(null);
  if (openOptions !== seenOptions) {
    setSeenOptions(openOptions);
    if (openOptions) {
      setOptionsFocus(openOptions);
      setOptionsOpen(true);
    }
  }
  useEffect(() => {
    if (openOptions) onOpenOptionsConsumed?.();
  }, [openOptions, onOpenOptionsConsumed]);

  // "Regenerate again" on a run page lands here: the window opens on Rewrite, once.
  const rewriteOpened = useRef(false);
  useEffect(() => {
    if (!initialRewrite || rewriteOpened.current || !can.suggest) return;
    rewriteOpened.current = true;
    copilot.openPrompt(null, 'header', {
      verb: 'rewrite',
      text: initialRewrite.instruction,
      explicit: true,
    });
    onInitialRewriteConsumed?.();
  }, [initialRewrite, copilot, onInitialRewriteConsumed, can.suggest]);

  // Why a whole-section Rewrite (a regenerate run) cannot start, found out before anything is sent.
  const queuedHere = queuedRuns.some(
    (run) => run.kind === 'regenerate_section' && run.targetNodeId === node.id,
  );
  // Issue #386: why the citation check cannot start (the API refuses the rest: no text, a changed
  // outline, a check already running).
  const { start: startCitationCheck } = useStartCitationCheck(projectId);
  const checkBlock = !can.run
    ? notAllowed
    : !lastRunId
      ? 'No finished run to check against yet.'
      : activeRuns.some((run) => run.kind === 'full')
        ? 'A full run is rewriting the book.'
        : null;
  const rewriteBlock = useMemo<RewriteBlock | null>(() => {
    // A rewrite is a regenerate run: a reviewer revises, only who may run rewrites.
    if (!can.run) return { reason: notAllowed, remedy: null };
    if (!nodeIsLeaf) {
      return {
        reason:
          'This is a container node — only leaf sections can be rewritten. Select a leaf section below it.',
        remedy: null,
      };
    }
    if (liveNode.contentLocked) {
      return {
        reason: 'This section’s content is locked — unlock it to rewrite it.',
        remedy: 'unlock',
      };
    }
    if (!node.cliKey) {
      return {
        reason: 'This section has no CLI key yet — it appears after the next full run.',
        remedy: 'start-run',
      };
    }
    if (!lastRunId) {
      return {
        reason: 'No successful prior run to resume from — start a full run first.',
        remedy: 'start-run',
      };
    }
    if (queuedHere) return { reason: 'This section already has a rewrite queued.', remedy: null };
    if (runningRun) return { reason: 'A run is currently running for this project.', remedy: null };
    return null;
  }, [
    can.run,
    notAllowed,
    nodeIsLeaf,
    liveNode.contentLocked,
    node.cliKey,
    lastRunId,
    queuedHere,
    runningRun,
  ]);

  const threadsRef = useRef(section.threads);
  useEffect(() => {
    threadsRef.current = section.threads;
  }, [section.threads]);
  const knownIds = useCallback(
    () =>
      new Set(
        threadsRef.current.flatMap((thread) => [
          thread.root.id,
          ...thread.replies.map((r) => r.id),
        ]),
      ),
    [],
  );

  const editBlockedReason =
    incoming !== null
      ? 'This section was changed elsewhere. Compare it with yours and choose first.'
      : null;

  const cardContext = useMemo<MarginCardContext>(
    () => ({
      projectId,
      nodeId: node.id,
      currentUserId: me?.id ?? null,
      restoreEditorFocus,
      // These read refs, but only when a card calls them (never while rendering).
      applyServerContent,
      hasUnsavedEdits,
      flushEdits,
      holdSaving,
      sectionNumber: node.sectionNumber,
      serverAnchor,
      anchorFor,
      editBlockedReason,
      revisable: anchorsEnabled,
      rewriteBlock,
      knownIds,
      startRevision: copilot.startRevision,
      onSendToCopilot: anchorsEnabled ? copilot.sendToCopilot : undefined,
      onFixWithCopilot: anchorsEnabled ? copilot.fixWithCopilot : undefined,
      onTryAgain: copilot.tryAgain,
      onCommentSent: anchorsEnabled ? copilot.commentSent : undefined,
    }),
    [
      projectId,
      node.id,
      node.sectionNumber,
      me?.id,
      restoreEditorFocus,
      applyServerContent,
      hasUnsavedEdits,
      flushEdits,
      holdSaving,
      serverAnchor,
      anchorFor,
      editBlockedReason,
      anchorsEnabled,
      rewriteBlock,
      knownIds,
      copilot,
    ],
  );

  const startComment = useCallback(
    (anchor: Anchor) => {
      openComposer({ kind: 'comment', anchor });
      revealMargin();
    },
    [openComposer, revealMargin],
  );
  const focusThreadCard = useCallback(
    (id: string) => {
      revealMargin();
      focusCard(id);
    },
    [revealMargin, focusCard],
  );
  // Fix with Copilot from what the review changed: the dialog closes onto the issue's card in the
  // margin, where the suggestion comes in over the text.
  function fixFromChanges(commentId: string) {
    const thread = section.threads.find((t) => t.id === commentId);
    if (!thread) return;
    changesReturn.current = () => focusThreadCard(commentId);
    setChangesOpen(false);
    copilot.fixWithCopilot(thread);
  }

  // Leaving with work the server does not have - typed and not yet saved, a save that failed, an
  // incoming version the person has not chosen about - asks first, for every way out of the section
  // (an outline row, Add chapter, a route change) and for closing the tab. "Leave and discard" saves
  // nothing on the way out.
  const unsavedWork = useCallback(
    () =>
      draftRef.current !== baselineRef.current ||
      incomingRef.current !== null ||
      statusRef.current === 'error' ||
      isUnsavedStatus(statusRef.current),
    [],
  );
  const blocker = useBlocker({
    // Only a way out of this section: a change of search that stays on it (opening its Chapter
    // options from the outline, consuming `?copilot=rewrite`) leaves the draft as it is.
    shouldBlockFn: ({ current, next }) =>
      (current.pathname !== next.pathname ||
        sectionOf(current.search) !== sectionOf(next.search)) &&
      unsavedWork(),
    enableBeforeUnload: unsavedWork,
    // Not `readOnly`: a run can make the section read-only while edits it refused are still here.
    disabled: !can.edit,
    withResolver: true,
  });

  // The section's actions as commands (issue #289): the palette lists them and the shortcut list
  // runs them. The palette gives the focus back to the text before a command runs, so the selection
  // they act on is the one the author left.
  const [figuresOpen, setFiguresOpen] = useState(false);
  const notInWrite =
    view !== 'write'
      ? 'Only in the Write view.'
      : readOnly
        ? runWrites
          ? 'Not while a run is writing this section.'
          : notAllowed
        : !writeEditable
          ? 'This section is not edited in the Write view.'
          : !editor
            ? 'The editor is still loading.'
            : undefined;
  const figureReason =
    view === 'write' && editor
      ? null
      : !nodeIsLeaf
        ? 'Figures go into the text of a section; select a leaf section'
        : 'Figures are placed in the Write view of a Markdown section';
  const writeCommand = (id: EditorCommandId, keywords: string[] = []): Command => ({
    id,
    title: BINDINGS[id].title,
    group: 'Editor',
    keywords,
    disabledReason: notInWrite,
    run: () => {
      // A command that does nothing where the caret is (a heading in a list, a link with nothing
      // selected) says so instead of closing the palette silently.
      if (editor && !editor.run(id)) {
        toast.message(`${BINDINGS[id].title} does not apply here.`);
      }
    },
  });
  const sectionCommands: Command[] = [
    {
      id: 'editor.toggleView',
      title: view === 'write' ? 'Switch to the Source view' : 'Switch to the Write view',
      group: 'Editor',
      keywords: ['markdown', 'source', 'write', 'view'],
      run: () => changeView(view === 'write' ? 'source' : 'write'),
    },
    {
      id: 'editor.changes',
      title: 'What the review changed',
      group: 'Editor',
      keywords: ['review', 'revision', 'diff', 'fixed', 'issues'],
      disabledReason: hasRounds ? undefined : 'The review did not revise this section.',
      run: () => showChanges(),
    },
    writeCommand('editor.bold'),
    writeCommand('editor.italic'),
    writeCommand('editor.code'),
    writeCommand('editor.link', ['url']),
    writeCommand('editor.paragraph', ['text', 'normal']),
    writeCommand('editor.heading1', ['title']),
    writeCommand('editor.heading2', ['title']),
    writeCommand('editor.heading3', ['title']),
    writeCommand('editor.heading4', ['title']),
    writeCommand('editor.heading5', ['title']),
    writeCommand('editor.heading6', ['title']),
    writeCommand('editor.bulletList'),
    writeCommand('editor.orderedList'),
    writeCommand('editor.quote', ['blockquote']),
    writeCommand('editor.undo'),
    writeCommand('editor.redo'),
    {
      ...writeCommand('editor.cite', ['reference', 'source', 'bibliography']),
      disabledReason:
        notInWrite ?? (citableSources.length === 0 ? 'No source to cite here.' : undefined),
    },
    {
      id: 'editor.figure',
      title: 'Insert figure or figure reference',
      group: 'Editor',
      keywords: ['image', 'picture', 'table'],
      disabledReason: figureReason ?? undefined,
      run: () => setFiguresOpen(true),
    },
    {
      id: 'editor.copilot',
      title: 'Prompt the copilot about this section',
      group: 'Editor',
      keywords: ['ai', 'rewrite', 'revise'],
      disabledReason: !can.suggest
        ? notAllowed
        : nodeIsLeaf
          ? undefined
          : 'The copilot works on the text of a leaf section.',
      run: () =>
        copilot.openPrompt(null, 'header', { verb: anchorsEnabled ? 'revise' : 'rewrite' }),
    },
    {
      id: 'editor.proofread',
      title: nodeIsLeaf ? 'Proofread this section' : 'Proofread every section of this chapter',
      group: 'Editor',
      keywords: ['spelling', 'grammar'],
      disabledReason: !can.suggest
        ? notAllowed
        : nodeIsLeaf && !anchorsEnabled
          ? 'Proofreading works on Markdown, not LaTeX.'
          : proofreading
            ? 'Proofreading is running.'
            : undefined,
      run: () => void copilot.proofreadNode(),
    },
    {
      id: 'editor.checkCitations',
      title: nodeIsLeaf
        ? 'Check the citations of this section'
        : 'Check the citations of every section of this chapter',
      group: 'Editor',
      keywords: ['sources', 'evidence', 'verify', 'support'],
      disabledReason:
        checkBlock ??
        (useLatex
          ? 'Citations are checked in Markdown, not LaTeX.'
          : nodeIsLeaf && !(liveNode.contentMarkdown ?? '').trim()
            ? 'This section has no text.'
            : activeRuns.some((run) => run.kind === 'citation_check')
              ? 'A citation check is running.'
              : undefined),
      run: () => startCitationCheck(node.id),
    },
    {
      id: 'project.checkCitations',
      title: 'Check the citations of the whole book',
      group: 'Project',
      keywords: ['sources', 'evidence', 'verify', 'support'],
      disabledReason:
        checkBlock ??
        (useLatex
          ? 'Citations are checked in Markdown, not LaTeX.'
          : activeRuns.some((run) => run.kind === 'citation_check')
            ? 'A citation check is running.'
            : undefined),
      run: () => startCitationCheck(null),
    },
    {
      id: 'editor.chapterOptions',
      title: 'Chapter options',
      group: 'Editor',
      keywords: ['brief', 'instructions', 'sources', 'scope'],
      disabledReason: can.edit ? undefined : notAllowed,
      run: () => setOptionsOpen(true),
    },
    {
      id: 'editor.save',
      title: BINDINGS['editor.save'].title,
      group: 'Editor',
      disabledReason: readOnly
        ? runWrites
          ? 'This section is read-only.'
          : notAllowed
        : undefined,
      run: () => {
        flush();
        restoreEditorFocus();
      },
    },
    {
      id: 'editor.copy',
      title: 'Copy the section as Markdown',
      group: 'Editor',
      keywords: ['clipboard'],
      run: handleCopy,
    },
    {
      id: 'editor.download',
      title: 'Download the section as Markdown',
      group: 'Editor',
      disabledReason: sectionArtifact ? undefined : 'No run has written this section yet.',
      run: () => {
        if (!sectionArtifact) return;
        const link = document.createElement('a');
        link.href = fileContentUrl(sectionArtifact.fileId);
        link.download = sectionArtifact.filename;
        link.click();
      },
    },
  ];
  useRegisterCommands(sectionCommands);

  return (
    <FiguresContext.Provider value={figureEnvironment}>
      <div className="flex h-full min-h-0 flex-col">
        <PaneToolbar className="@container">
          <div className="-mx-0.5 -my-1 flex min-w-0 flex-1 items-center gap-1.5 overflow-hidden px-0.5 py-1">
            {can.edit ? (
              <LockContentButton projectId={projectId} node={liveNode} flat={flatNodes} />
            ) : null}
            <ToggleGroup
              aria-label="Editor view"
              value={view}
              onValueChange={(value) => {
                if (value === 'write' || value === 'source') changeView(value);
              }}
            >
              <ToggleGroupItem value="write">Write</ToggleGroupItem>
              <ToggleGroupItem value="source">Source</ToggleGroupItem>
            </ToggleGroup>
            {can.edit ? (
              <ChapterOptionsPopover
                projectId={projectId}
                node={liveNode}
                flat={flatNodes}
                open={optionsOpen}
                focus={optionsFocus}
                onOpenChange={(open) => {
                  setOptionsOpen(open);
                  if (!open) setOptionsFocus('brief');
                }}
              />
            ) : null}
            {can.suggest ? (
              <>
                <HeaderIconButton
                  label="Copilot"
                  tooltip={
                    !nodeIsLeaf
                      ? 'The copilot works on the text of a section; select a leaf section'
                      : !anchorsEnabled
                        ? 'This section holds LaTeX: the copilot can only rewrite it from its brief'
                        : 'Prompt the copilot about this section'
                  }
                  disabled={!nodeIsLeaf}
                  copilotTrigger
                  onClick={() =>
                    copilot.openPrompt(null, 'header', {
                      verb: anchorsEnabled ? 'revise' : 'rewrite',
                    })
                  }
                >
                  <Sparkles />
                </HeaderIconButton>
                <HeaderIconButton
                  label="Proofread"
                  tooltip={
                    nodeIsLeaf
                      ? anchorsEnabled
                        ? 'Proofread this section'
                        : 'This section holds LaTeX: proofreading works on Markdown'
                      : 'Proofread every section of this chapter'
                  }
                  disabled={(nodeIsLeaf && !anchorsEnabled) || proofreading}
                  onClick={() => void copilot.proofreadNode()}
                >
                  <SpellCheck2 />
                </HeaderIconButton>
              </>
            ) : null}
            {can.run && !useLatex ? (
              <CitationCheckButton
                projectId={projectId}
                nodeId={node.id}
                activeRuns={activeRuns}
                disabledReason={checkBlock}
              />
            ) : null}
            {can.edit ? (
              <FigurePicker
                projectId={projectId}
                preferredSourceIds={sectionSourceIds}
                disabledReason={figureReason}
                open={figuresOpen}
                onOpenChange={setFiguresOpen}
                onPlace={(figure) => editor?.insertFigure(figure.key, '')}
                onReference={(figure) => editor?.insertFigureReference(figure.key)}
              />
            ) : null}
            {!outlineOpen ? (
              <SectionJumpSelect
                flat={flatNodes}
                selectedNodeId={node.id}
                onSelectNode={onSelectNode}
              />
            ) : null}
          </div>
          <div className="flex shrink-0 items-center gap-1.5">
            {!useLatex ? (
              <HeaderIconButton
                label="History"
                tooltip="History of this section"
                onClick={() => {
                  setHistoryLoaded(true);
                  setHistoryOpen(true);
                }}
              >
                <History />
              </HeaderIconButton>
            ) : null}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button type="button" variant="outline" size="icon-sm" aria-label="More actions">
                  <MoreHorizontal />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent
                align="end"
                onCloseAutoFocus={(event) => {
                  // "Insert citation": once the menu has closed, the picker takes the focus (not
                  // the menu's button, which Radix would focus).
                  if (!citeOnClose.current) return;
                  citeOnClose.current = false;
                  if (editor?.cite()) event.preventDefault();
                }}
              >
                {writeEditable && view === 'write' && editor && citableSources.length > 0 ? (
                  <DropdownMenuItem onSelect={() => (citeOnClose.current = true)}>
                    <BookMarked />
                    Insert citation
                    <DropdownMenuShortcut>{shortcutLabel('editor.cite')}</DropdownMenuShortcut>
                  </DropdownMenuItem>
                ) : null}
                <DropdownMenuItem onSelect={handleCopy}>
                  <Copy />
                  Copy Markdown
                </DropdownMenuItem>
                {sectionArtifact ? (
                  <DropdownMenuItem asChild>
                    <a
                      href={fileContentUrl(sectionArtifact.fileId)}
                      download={sectionArtifact.filename}
                    >
                      <Download />
                      Download section .md
                    </a>
                  </DropdownMenuItem>
                ) : null}
                {lastRunId ? (
                  <DropdownMenuItem asChild>
                    <Link to="/p/$projectId/runs/$runId" params={{ projectId, runId: lastRunId }}>
                      <ExternalLink />
                      Open in run
                    </Link>
                  </DropdownMenuItem>
                ) : null}
              </DropdownMenuContent>
            </DropdownMenu>
            {can.edit ? (
              // A save refused because the text changed elsewhere is not an error: the edits are
              // kept, unsaved, until the author chooses in the notice.
              <SaveStatusBadge
                status={incoming !== null && status === 'error' ? 'dirty' : status}
                collapsible
              />
            ) : null}
          </div>
        </PaneToolbar>

        {runWrites ? (
          <div className="flex items-center gap-2 border-b bg-warning/10 px-3 py-2 text-xs font-medium text-warning-text">
            <Lock className="size-3.5 shrink-0" />
            {generating
              ? 'This section is being generated by a run — editing is disabled until it finishes.'
              : useLatex
                ? 'A full run will replace this section — editing is disabled until it finishes.'
                : 'A full run will replace this section — lock it to keep editing.'}
          </div>
        ) : null}
        {incoming !== null ? (
          <div
            role="status"
            className="flex flex-wrap items-center gap-2 border-b bg-info/10 px-3 py-2 text-xs"
          >
            <Info className="size-3.5 shrink-0" aria-hidden="true" />
            <span className="min-w-0 flex-1">
              This section was changed elsewhere. Your edits are kept, unsaved.
            </span>
            <Button type="button" size="xs" onClick={() => setComparing(true)}>
              <GitCompareArrows aria-hidden="true" />
              Compare
            </Button>
            <Button
              type="button"
              size="xs"
              variant="outline"
              onClick={() =>
                adoptServerContent(incomingRef.current?.raw ?? incoming, incomingRef.current?.hash)
              }
            >
              Take theirs
            </Button>
          </div>
        ) : null}
        {comparing ? (
          <CitationLabelContext.Provider value={labelCluster}>
            <SectionConflictDialog
              open
              onOpenChange={setComparing}
              projectId={projectId}
              nodeId={node.id}
              draft={draft}
              onKeepMine={(seen) => {
                setComparing(false);
                void keepMine(seen);
              }}
              onTakeTheirs={(seen) => {
                setComparing(false);
                adoptServerContent(seen.raw, seen.hash);
              }}
            />
          </CitationLabelContext.Provider>
        ) : null}
        {saveError !== null && incoming === null ? (
          <div
            role="alert"
            className="border-b bg-destructive/10 px-3 py-2 text-xs text-foreground"
          >
            Your latest edits could not be saved: {saveError} They are kept here; they are saved
            again on your next edit or with {shortcutLabel('editor.save')}.
          </div>
        ) : null}
        <CitationRenderingContext.Provider value={rendering}>
          <CitationStatusContext.Provider value={statuses}>
            <CitationLabelContext.Provider value={labelCluster}>
              <div ref={paneRef} className="relative flex min-h-0 flex-1 flex-col">
                <div
                  ref={setRegion}
                  className="custom-scrollbar min-h-0 flex-1 overflow-auto"
                  // Scrollable region: focusable so keyboard users can scroll the manuscript (the editable
                  // Write view has a focusable textbox of its own, which scrolls it).
                  tabIndex={view === 'write' && editor ? undefined : 0}
                  role="region"
                  aria-label="Manuscript"
                >
                  {view === 'source' ? (
                    <SectionEditor
                      value={draft}
                      onChange={handleChange}
                      onFlush={flush}
                      readOnly={readOnly}
                      language={useLatex ? 'latex' : 'markdown'}
                      theme={resolvedTheme === 'dark' ? 'dark' : 'light'}
                      onSelectionChange={setSelection}
                      onCreateEditor={setCmView}
                      onHighlightClick={handleHighlightClick}
                      onHighlightsMapped={handleHighlightsMapped}
                      initialSelection={sourceSelection}
                      onInitialSelectionApplied={clearSourceSelection}
                      className="h-full"
                    />
                  ) : (
                    <div className="p-2 md:p-4">
                      <div className="mx-auto max-w-3xl rounded-xl border bg-card p-8 font-serif shadow-xs md:p-14">
                        <div className="mb-8 border-b pb-6 text-center">
                          <div className="mb-1 font-sans text-[11px] font-bold tracking-widest text-muted-foreground uppercase">
                            {projectTitle}
                          </div>
                          <h1 className="text-2xl font-bold tracking-tight text-foreground md:text-3xl">
                            {node.title}
                          </h1>
                          <div className="mt-2 font-sans text-xs font-medium text-muted-foreground">
                            Section {node.sectionNumber}
                          </div>
                        </div>

                        {draft.trim().length === 0 && !writeEditable ? (
                          <p className="text-center text-sm text-muted-foreground italic">Empty</p>
                        ) : (
                          <WriteBody
                            editable={writeEditable}
                            markdown={draft}
                            citations={citations}
                            sourceNames={effectiveSources.sourceNames}
                            anchorMarks={writeMarks}
                            focusedAnchorId={focusedId}
                            highlights={section.highlights}
                            onCitationClick={handleCitationClick}
                            onAnchorClick={handleHighlightClick}
                            emptyNote={null}
                            editorProps={{
                              onChange: handleChange,
                              onFlush: flush,
                              onHighlightsMapped: handleHighlightsMapped,
                              onSelectionChange: setSelection,
                              onEditInSource: handleEditInSource,
                              onRefused: handleRefused,
                              onReady: setEditor,
                              statuses,
                              citableSources,
                              citableSourcesLoading: effectiveSources.loading,
                              initialSelection: initialWriteSelection,
                              // The section's heading is `#` x (level + 1) in the assembled document.
                              firstHeadingLevel: node.level + 2,
                            }}
                          />
                        )}

                        <div className="mt-16 flex items-center justify-between border-t pt-6 font-sans text-xs text-muted-foreground">
                          <span>
                            Page ~{Math.max(1, Math.round(wordCount(countedDraft) / 320))}
                          </span>
                          <span>{node.title}</span>
                          <span>§{node.sectionNumber}</span>
                        </div>
                      </div>
                    </div>
                  )}
                </div>
                <SelectionLayer
                  view={view}
                  text={draft}
                  region={region}
                  cmView={cmView}
                  geometry={geometry}
                  paneRef={paneRef}
                  ownsSelection={editor !== null}
                  enabled={anchorsEnabled}
                  highlights={section.highlights}
                  {...(can.comment ? { onComment: startComment } : {})}
                  onFocusThread={focusThreadCard}
                  onPrompt={
                    anchorsEnabled && can.suggest
                      ? (anchor) => copilot.openPrompt(anchor, 'selection')
                      : undefined
                  }
                  onChip={anchorsEnabled && can.suggest ? copilot.runChip : undefined}
                />
                <CitationPopover
                  root={region}
                  citationsById={citationsById}
                  sourceNames={effectiveSources.sourceNames}
                  rendering={rendering}
                  evidenceByKey={evidenceByKey}
                  suppressed={openCitation !== null}
                />
                <CitationEvidenceDialog
                  open={openCitation}
                  onClose={() => setOpenCitation(null)}
                  citationsById={citationsById}
                  evidenceByKey={evidenceByKey}
                  sourceNames={effectiveSources.sourceNames}
                  rendering={rendering}
                  onShowSources={showCitationSources}
                />
              </div>
            </CitationLabelContext.Provider>
          </CitationStatusContext.Provider>
        </CitationRenderingContext.Provider>

        {marginHost
          ? createPortal(
              <CitationLabelContext.Provider value={labelCluster}>
                <MarginPanel
                  ctx={cardContext}
                  threads={section.threads}
                  visible={section.visible}
                  loading={section.loading}
                  error={section.error}
                  onRetry={section.retry}
                  composer={section.composer}
                  composerRange={section.composerRange}
                  composerQuote={section.composerQuote}
                  geometry={geometry}
                  reviewSummary={reviewSummary}
                  onShowChanges={hasRounds ? showChanges : undefined}
                  reviewerScore={liveNode.reviewerScore ?? null}
                  legacyNotes={legacyNotes}
                  anchorNote={
                    anchorsEnabled
                      ? undefined
                      : 'Comments on selected text are available for Markdown sections. This section holds LaTeX, so only whole-section comments can be added.'
                  }
                />
              </CitationLabelContext.Provider>,
              marginHost,
            )
          : null}

        {sourcesOpen ? (
          <SourcesDrawer
            id={SOURCES_DRAWER_ID}
            projectId={projectId}
            bibliography={bibliography}
            sources={effectiveSources.sources}
            failedSources={effectiveSources.failedSources}
            loading={effectiveSources.loading}
            error={effectiveSources.error}
            onRetry={effectiveSources.retry}
            scope={effectiveSources.scope}
            scopeFromLabel={
              effectiveSources.scopeFrom
                ? `§${effectiveSources.scopeFrom.sectionNumber} ${effectiveSources.scopeFrom.title}`
                : null
            }
            citations={citations}
            view={drawerView}
            onViewChange={setDrawerView}
            onChangeScope={() => {
              setSourcesOpen(false);
              setOptionsFocus('sources');
              setOptionsOpen(true);
            }}
            onClose={() => {
              closeSources();
              sourcesButtonRef.current?.focus();
            }}
          />
        ) : null}

        {historyLoaded ? (
          <Suspense fallback={null}>
            {/* Its diff names citations as the text does, never by their keys. */}
            <CitationLabelContext.Provider value={labelCluster}>
              <SectionHistoryDialog
                open={historyOpen}
                onOpenChange={setHistoryOpen}
                projectId={projectId}
                nodeId={node.id}
                currentHash={node.contentHash ?? null}
                restoreBlocked={
                  !can.edit
                    ? notAllowed
                    : runWrites
                      ? 'Not while a run is writing this section.'
                      : incoming !== null
                        ? 'This section was changed elsewhere. Compare it with yours and choose first.'
                        : null
                }
                onRestore={restoreVersion}
              />
            </CitationLabelContext.Provider>
          </Suspense>
        ) : null}
        {changesLoaded && hasRounds ? (
          <Suspense fallback={null}>
            <CitationLabelContext.Provider value={labelCluster}>
              <RevisionChangesDialog
                open={changesOpen}
                onOpenChange={setChangesOpen}
                sectionNumber={node.sectionNumber}
                title={liveNode.title}
                projectId={projectId}
                nodeId={node.id}
                currentText={draft}
                // The hash is of the imported Markdown: a LaTeX section's text is not comparable.
                importedHash={useLatex ? null : (reviewSummary?.textHash ?? null)}
                onFix={anchorsEnabled && can.suggest ? fixFromChanges : undefined}
                onCloseAutoFocus={(event) => {
                  const target = changesReturn.current;
                  changesReturn.current = null;
                  event.preventDefault();
                  if (typeof target === 'function') target();
                  else if (target?.isConnected) target.focus();
                  else restoreEditorFocus();
                }}
              />
            </CitationLabelContext.Provider>
          </Suspense>
        ) : null}

        <ConfirmDialog
          open={blocker.status === 'blocked'}
          onOpenChange={(open) => {
            if (!open && blocker.status === 'blocked') blocker.reset();
          }}
          tone="warning"
          title="You have edits that are not saved"
          description="Stay to keep them here (they can still be saved), or leave and discard them."
          confirmLabel="Leave and discard"
          cancelLabel="Stay"
          onConfirm={() => {
            discardRef.current = true;
            cancel();
            blocker.proceed?.();
          }}
        />

        <EditorStatusBar
          characters={characterCount(countedDraft)}
          words={wordCount(countedDraft)}
          sourceCount={effectiveSources.loading ? null : effectiveSources.sources.length}
          sourcesError={effectiveSources.error}
          sourcesButtonRef={sourcesButtonRef}
          sourcesOpen={sourcesOpen}
          sourcesDrawerId={SOURCES_DRAWER_ID}
          onToggleSources={() => {
            if (!sourcesOpen) setDrawerView('sources');
            setSourcesOpen((open) => !open);
          }}
          onCloseSources={closeSources}
          showCaret
        />
      </div>
    </FiguresContext.Provider>
  );
}

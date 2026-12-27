import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Bot,
  Check,
  CornerDownRight,
  History,
  ListChecks,
  LoaderCircle,
  Plus,
  Sparkles,
  Trash2,
  TriangleAlert,
  UserPen,
  X,
} from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { digestKeys, digests, useSaveDigestMutation } from '@/api/queries/digests';
import type { ChapterDigest, OutlineNode } from '@/api/types';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { HeaderIconButton } from '@/features/editor/components/header-icon-button';
import { problemMessage } from '@/features/editor/margin/errors';
import { useProjectAccess } from '@/features/projects/access';
import { useProjectRuns } from '@/features/runs/hooks/use-project-runs';
import { DigestHistoryDialog } from '@/features/digests/digest-history-dialog';
import { chapterSections, draftKey, type DraftTerm } from '@/features/digests/model';
import { useDraftDigests } from '@/features/digests/use-draft-digests';

const SAVE_DELAY_MS = 800;
const NO_POINTER = '__none__';

interface DigestViewProps {
  projectId: string;
  chapter: OutlineNode;
  flat: readonly OutlineNode[];
  /** Open a section (a key term's pointer). */
  onSelectNode: (nodeId: string) => void;
  onClose: () => void;
}

function toDraft(digest: ChapterDigest | undefined): { summary: string; terms: DraftTerm[] } {
  return {
    summary: digest?.summary ?? '',
    terms: (digest?.terms ?? []).map((t) => ({
      key: draftKey(),
      term: t.term,
      definition: t.definition,
      nodeId: t.nodeId ?? null,
    })),
  };
}

function sameAsSaved(
  draft: { summary: string; terms: DraftTerm[] },
  digest: ChapterDigest | undefined,
): boolean {
  const saved = toDraft(digest);
  return (
    draft.summary.trim() === saved.summary.trim() &&
    JSON.stringify(draft.terms.map((t) => [t.term.trim(), t.definition.trim(), t.nodeId])) ===
      JSON.stringify(saved.terms.map((t) => [t.term, t.definition, t.nodeId]))
  );
}

/** Who wrote the digest as it stands, and whether the chapter moved on since: one icon each. */
function DigestState({ digest }: { digest: ChapterDigest }) {
  const items: { key: string; icon: React.ReactNode; label: string }[] = [];
  if (digest.origin === 'person') {
    items.push({
      key: 'person',
      icon: <UserPen className="size-4" />,
      label: digest.editedBy ? `Edited by ${digest.editedBy}` : 'Edited by a person',
    });
  } else {
    items.push({
      key: 'system',
      icon: <Bot className="size-4" />,
      label: 'Drafted by the system from this chapter',
    });
  }
  if (digest.stale) {
    items.push({
      key: 'stale',
      icon: <TriangleAlert className="size-4 text-amber-600 dark:text-amber-400" />,
      label: 'The chapter changed since this was drafted',
    });
  }
  return (
    <>
      {items.map((item) => (
        <Tooltip key={item.key}>
          <TooltipTrigger asChild>
            <span
              role="img"
              aria-label={item.label}
              tabIndex={0}
              data-digest-state={item.key}
              className="inline-flex size-8 items-center justify-center rounded-md text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
            >
              {item.icon}
            </span>
          </TooltipTrigger>
          <TooltipContent>{item.label}</TooltipContent>
        </Tooltip>
      ))}
    </>
  );
}

/** A key term's pointer: the section number, one click from the section itself. */
function PointerButton({
  node,
  onSelectNode,
}: {
  node: OutlineNode;
  onSelectNode: (nodeId: string) => void;
}) {
  const label = `${node.sectionNumber} ${node.title}`;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="h-7 shrink-0 gap-1 px-1.5 font-mono text-xs text-muted-foreground"
          aria-label={`Open section ${label}`}
          onClick={() => onSelectNode(node.id)}
        >
          <CornerDownRight className="size-3.5" />
          {node.sectionNumber}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

/**
 * Issue #449: a chapter's summary and key terms, in the centre where a section's text goes. Each key
 * term points to the section that defines it (one click away: that is where a reviewer comments on a
 * wrong definition). People who may edit change it in place, saved as they type; the header says
 * who wrote it as it stands, whether the chapter changed since, drafts it again (a run on the
 * starter's key) and opens its history.
 */
export function DigestView({ projectId, chapter, flat, onSelectNode, onClose }: DigestViewProps) {
  const { can } = useProjectAccess();
  const queryClient = useQueryClient();
  const { data: list, isLoading } = useQuery(digests.list(projectId));
  const digest = list?.find((d) => d.nodeId === chapter.id);
  const sections = useMemo(() => chapterSections(chapter, flat), [chapter, flat]);
  const byId = useMemo(() => new Map(flat.map((n) => [n.id, n])), [flat]);
  const [draft, setDraft] = useState(() => toDraft(digest));
  const [historyOpen, setHistoryOpen] = useState(false);
  const save = useSaveDigestMutation(projectId, chapter.id);
  const [editSession] = useState(() => `digest-${Math.random().toString(36).slice(2)}`);
  const savedHash = useRef<string | null>(digest?.contentHash ?? null);
  // Typed and not saved yet; `edits` counts changes, so a save that returns after more typing
  // leaves the form dirty.
  const [dirty, setDirty] = useState(false);
  const edits = useRef(0);
  const { activeRuns } = useProjectRuns(projectId);
  const drafting = activeRuns.some(
    (run) =>
      run.kind === 'digest' && (run.targetNodeId === chapter.id || run.targetNodeId === null),
  );
  const { start: startDraft, pending: draftPending } = useDraftDigests(projectId);

  // The server's text replaces the form whenever nothing typed is waiting to be saved (a run, a
  // restore or another editor changed it): adjusted while rendering, when its hash moves.
  const serverHash = digest?.contentHash ?? null;
  const [shownHash, setShownHash] = useState(serverHash);
  if (serverHash !== shownHash) {
    setShownHash(serverHash);
    if (!dirty) setDraft(toDraft(digest));
  }
  useEffect(() => {
    savedHash.current = serverHash;
  }, [serverHash]);

  useEffect(() => {
    if (!can.edit || !dirty) return undefined;
    const timer = setTimeout(() => {
      if (sameAsSaved(draft, digest)) {
        setDirty(false);
        return;
      }
      const sent = edits.current;
      const terms = draft.terms
        .filter((t) => t.term.trim() || t.definition.trim())
        .map((t) => ({ term: t.term, definition: t.definition, nodeId: t.nodeId }));
      if (terms.some((t) => !t.term.trim() || !t.definition.trim())) return; // half a term: wait
      save.mutate(
        {
          summary: draft.summary,
          terms,
          expectedContentHash: savedHash.current ?? '',
          editSession,
        },
        {
          onSuccess: (saved) => {
            savedHash.current = saved.contentHash;
            if (edits.current === sent) setDirty(false);
          },
          onError: (error) => {
            setDirty(false);
            const code = error instanceof ApiError ? error.problem?.['code'] : undefined;
            toast.error(
              code === 'content_conflict'
                ? 'Someone else changed the summary; it was reloaded.'
                : problemMessage(error),
            );
            void queryClient.invalidateQueries({ queryKey: digestKeys.list(projectId) });
          },
        },
      );
    }, SAVE_DELAY_MS);
    return () => clearTimeout(timer);
    // `save` and `digest` change identity with every render/fetch; the draft is what schedules a save.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draft, dirty, can.edit]);

  function change(next: { summary: string; terms: DraftTerm[] }) {
    edits.current += 1;
    setDirty(true);
    setDraft(next);
  }

  function setTerm(key: string, patch: Partial<DraftTerm>) {
    change({
      ...draft,
      terms: draft.terms.map((t) => (t.key === key ? { ...t, ...patch } : t)),
    });
  }

  const editable = can.edit && !drafting;
  const title = `${chapter.sectionNumber} ${chapter.title}`;

  return (
    <div className="custom-scrollbar flex h-full flex-col overflow-auto" data-testid="digest-view">
      <div className="mx-auto w-full max-w-3xl px-4 py-6">
        <div className="flex items-center gap-2 border-b pb-3">
          <ListChecks aria-hidden="true" className="size-5 shrink-0 text-muted-foreground" />
          <h1 className="min-w-0 flex-1 truncate text-lg font-semibold" title={title}>
            <span className="sr-only">Summary and key terms: </span>
            {title}
          </h1>
          {save.isPending ? (
            <LoaderCircle role="img" aria-label="Saving" className="size-4 animate-spin" />
          ) : digest && !dirty && can.edit ? (
            <Check role="img" aria-label="Saved" className="size-4 text-muted-foreground" />
          ) : null}
          {digest ? <DigestState digest={digest} /> : null}
          {can.run ? (
            <HeaderIconButton
              label={drafting ? 'Drafting the summary' : digest ? 'Draft again' : 'Draft'}
              tooltip={
                drafting
                  ? 'Drafting the summary'
                  : digest?.origin === 'person'
                    ? 'Draft again (replaces the edited text; it stays in the history)'
                    : digest
                      ? 'Draft again'
                      : 'Draft'
              }
              disabled={drafting || draftPending}
              onClick={() => startDraft(chapter.id)}
            >
              {drafting ? <LoaderCircle className="animate-spin" /> : <Sparkles />}
            </HeaderIconButton>
          ) : null}
          {digest ? (
            <HeaderIconButton
              label="History"
              tooltip="History"
              onClick={() => setHistoryOpen(true)}
            >
              <History />
            </HeaderIconButton>
          ) : null}
          <HeaderIconButton label="Close" tooltip="Close" onClick={onClose}>
            <X />
          </HeaderIconButton>
        </div>

        {isLoading ? null : !digest && !can.edit ? (
          <div className="flex flex-col items-center gap-2 py-16 text-muted-foreground">
            <ListChecks aria-hidden="true" className="size-8" />
            <p className="text-sm">No summary yet</p>
          </div>
        ) : (
          <div className="space-y-6 pt-4">
            <section aria-labelledby={`digest-summary-${chapter.id}`} className="space-y-2">
              <h2
                id={`digest-summary-${chapter.id}`}
                className="text-xs font-semibold tracking-wide text-muted-foreground uppercase"
              >
                Summary
              </h2>
              {editable ? (
                <Textarea
                  aria-labelledby={`digest-summary-${chapter.id}`}
                  value={draft.summary}
                  rows={5}
                  onChange={(event) => change({ ...draft, summary: event.target.value })}
                  className="font-serif text-base leading-relaxed"
                />
              ) : (
                <p className="font-serif text-base leading-relaxed whitespace-pre-wrap">
                  {draft.summary}
                </p>
              )}
            </section>

            <section aria-labelledby={`digest-terms-${chapter.id}`} className="space-y-2">
              <h2
                id={`digest-terms-${chapter.id}`}
                className="text-xs font-semibold tracking-wide text-muted-foreground uppercase"
              >
                Key terms
              </h2>
              <ul className="space-y-3">
                {draft.terms.map((term, index) => {
                  const pointed = term.nodeId ? byId.get(term.nodeId) : undefined;
                  return (
                    <li
                      key={term.key}
                      className="flex flex-col gap-1.5 rounded-md border p-2"
                      data-testid="digest-term"
                    >
                      {editable ? (
                        <>
                          <div className="flex items-center gap-2">
                            <Input
                              aria-label={`Term ${index + 1}`}
                              value={term.term}
                              onChange={(event) => setTerm(term.key, { term: event.target.value })}
                              className="h-8 flex-1 font-semibold"
                            />
                            <Select
                              value={term.nodeId ?? NO_POINTER}
                              onValueChange={(value) =>
                                setTerm(term.key, { nodeId: value === NO_POINTER ? null : value })
                              }
                            >
                              <SelectTrigger
                                size="sm"
                                aria-label={`Section of term ${index + 1}`}
                                className="h-8 w-24 font-mono text-xs"
                              >
                                <SelectValue />
                              </SelectTrigger>
                              <SelectContent>
                                <SelectItem value={NO_POINTER}>–</SelectItem>
                                {sections.map((node) => (
                                  <SelectItem key={node.id} value={node.id}>
                                    {node.sectionNumber} {node.title}
                                  </SelectItem>
                                ))}
                              </SelectContent>
                            </Select>
                            {pointed ? (
                              <PointerButton node={pointed} onSelectNode={onSelectNode} />
                            ) : null}
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon-sm"
                              aria-label={`Remove term ${index + 1}`}
                              onClick={() =>
                                change({
                                  ...draft,
                                  terms: draft.terms.filter((t) => t.key !== term.key),
                                })
                              }
                            >
                              <Trash2 />
                            </Button>
                          </div>
                          <Textarea
                            aria-label={`Definition ${index + 1}`}
                            value={term.definition}
                            rows={2}
                            onChange={(event) =>
                              setTerm(term.key, { definition: event.target.value })
                            }
                            className="font-serif"
                          />
                        </>
                      ) : (
                        <div className="flex items-start gap-2">
                          <p className="min-w-0 flex-1 font-serif">
                            <span className="font-semibold">{term.term}</span>: {term.definition}
                          </p>
                          {pointed ? (
                            <PointerButton node={pointed} onSelectNode={onSelectNode} />
                          ) : null}
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
              {editable ? (
                <Button
                  type="button"
                  variant="outline"
                  size="icon-sm"
                  aria-label="Add a key term"
                  onClick={() =>
                    change({
                      ...draft,
                      terms: [
                        ...draft.terms,
                        { key: draftKey(), term: '', definition: '', nodeId: null },
                      ],
                    })
                  }
                >
                  <Plus />
                </Button>
              ) : null}
            </section>
          </div>
        )}
      </div>
      {digest ? (
        <DigestHistoryDialog
          projectId={projectId}
          chapterId={chapter.id}
          contentHash={digest.contentHash}
          canRestore={can.edit}
          open={historyOpen}
          onOpenChange={setHistoryOpen}
        />
      ) : null}
    </div>
  );
}

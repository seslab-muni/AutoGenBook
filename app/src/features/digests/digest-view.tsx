import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Bot,
  Check,
  CircleAlert,
  CircleDashed,
  CornerDownRight,
  History,
  ListChecks,
  LoaderCircle,
  Plus,
  RotateCcw,
  Save,
  Sparkles,
  Trash2,
  TriangleAlert,
  UserPen,
  X,
} from 'lucide-react';

import { digests } from '@/api/queries/digests';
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
import { useProjectAccess } from '@/features/projects/access';
import { useProjectRuns } from '@/features/runs/hooks/use-project-runs';
import { DigestHistoryDialog } from '@/features/digests/digest-history-dialog';
import { chapterSections, draftKey, type DraftTerm } from '@/features/digests/model';
import { useDigestDraft, type SaveState } from '@/features/digests/use-digest-draft';
import { useDraftDigests } from '@/features/digests/use-draft-digests';

const NO_POINTER = '__none__';
const MAX_TERMS = 40;

interface DigestViewProps {
  projectId: string;
  chapter: OutlineNode;
  flat: readonly OutlineNode[];
  /** Open a section (a key term's pointer). */
  onSelectNode: (nodeId: string) => void;
  onClose: () => void;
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

const SAVE_ICONS: Record<
  Exclude<SaveState, 'conflict'>,
  { icon: React.ReactNode; label: string }
> = {
  saved: { icon: <Check className="size-4" />, label: 'Saved' },
  saving: { icon: <LoaderCircle className="size-4 animate-spin" />, label: 'Saving' },
  pending: { icon: <LoaderCircle className="size-4" />, label: 'Not saved yet' },
  incomplete: {
    icon: <CircleDashed className="size-4" />,
    label: 'A key term needs both the term and its definition',
  },
  error: { icon: <CircleAlert className="size-4 text-destructive" />, label: 'Not saved' },
};

/** Where the edit stands, said by one icon (a live region); a conflict offers its two ways out. */
function SaveStatus({
  state,
  error,
  ready,
  onKeepMine,
  onTakeTheirs,
}: {
  state: SaveState;
  error: string | null;
  /** The other text has arrived: the conflict's ways out may be taken. */
  ready: boolean;
  onKeepMine: () => void;
  onTakeTheirs: () => void;
}) {
  if (state === 'conflict') {
    return (
      <span role="status" className="flex items-center gap-1">
        <span className="sr-only">Someone else changed the summary</span>
        <TriangleAlert aria-hidden="true" className="size-4 text-amber-600 dark:text-amber-400" />
        <HeaderIconButton
          label="Keep mine"
          tooltip="Keep mine"
          disabled={!ready}
          onClick={onKeepMine}
        >
          <Save />
        </HeaderIconButton>
        <HeaderIconButton
          label="Load theirs"
          tooltip="Load theirs"
          disabled={!ready}
          onClick={onTakeTheirs}
        >
          <RotateCcw />
        </HeaderIconButton>
      </span>
    );
  }
  const { icon, label } = SAVE_ICONS[state];
  const text = state === 'error' && error ? `${label}: ${error}` : label;
  return (
    // Announced when it settles (saved, not saved), not at every pause while typing.
    <span
      role={state === 'saved' || state === 'error' ? 'status' : undefined}
      className="inline-flex"
    >
      <Tooltip>
        <TooltipTrigger asChild>
          <span
            tabIndex={0}
            data-save-state={state}
            className="inline-flex size-8 items-center justify-center rounded-md text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
          >
            {icon}
            <span className="sr-only">{text}</span>
          </span>
        </TooltipTrigger>
        <TooltipContent>{text}</TooltipContent>
      </Tooltip>
    </span>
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
  const { data: list, isLoading } = useQuery(digests.list(projectId));
  const digest = list?.find((d) => d.nodeId === chapter.id);
  const sections = useMemo(() => chapterSections(chapter, flat), [chapter, flat]);
  const byId = useMemo(() => new Map(flat.map((n) => [n.id, n])), [flat]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const { activeRuns } = useProjectRuns(projectId);
  const drafting = activeRuns.some(
    (run) =>
      run.kind === 'digest' && (run.targetNodeId === chapter.id || run.targetNodeId === null),
  );
  const { start: startDraft, pending: draftPending } = useDraftDigests(projectId);
  const editable = can.edit && !drafting;
  const form = useDigestDraft(projectId, chapter.id, digest, editable);
  const { draft } = form;
  const addRef = useRef<HTMLButtonElement>(null);
  const focusKey = useRef<string | null>(null);

  function change(next: { summary: string; terms: DraftTerm[] }) {
    form.change(next);
  }

  // A term added or one next to a removed term takes the cursor once it is on the page.
  useEffect(() => {
    if (!focusKey.current) return;
    document.querySelector<HTMLInputElement>(`input[data-term-key="${focusKey.current}"]`)?.focus();
    focusKey.current = null;
  }, [draft.terms]);

  function setTerm(key: string, patch: Partial<DraftTerm>) {
    change({
      ...draft,
      terms: draft.terms.map((t) => (t.key === key ? { ...t, ...patch } : t)),
    });
  }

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
          {can.edit ? (
            <SaveStatus
              state={form.state}
              error={form.error}
              ready={form.theirsArrived}
              onKeepMine={form.keepMine}
              onTakeTheirs={form.takeTheirs}
            />
          ) : null}
          {digest ? <DigestState digest={digest} /> : null}
          {can.run ? (
            <HeaderIconButton
              label={drafting ? 'Drafting the summary' : digest ? 'Draft again' : 'Draft'}
              tooltip={
                drafting
                  ? 'Drafting the summary'
                  : form.dirty || form.busy
                    ? form.incomplete
                      ? 'A key term needs both the term and its definition'
                      : 'Not while an edit is being saved'
                    : digest?.origin === 'person'
                      ? 'Draft again (replaces the edited text; it stays in the history)'
                      : digest
                        ? 'Draft again'
                        : 'Draft'
              }
              disabled={drafting || draftPending || form.dirty || form.busy}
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
          <div role="status" className="flex justify-center py-16 text-muted-foreground">
            <ListChecks aria-hidden="true" className="size-8" />
            <span className="sr-only">No summary yet</span>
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
                  maxLength={6000}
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
                              maxLength={200}
                              data-term-key={term.key}
                              aria-invalid={!term.term.trim() && Boolean(term.definition.trim())}
                              onChange={(event) => setTerm(term.key, { term: event.target.value })}
                              className="h-8 flex-1 font-semibold"
                            />
                            <Select
                              value={term.nodeId ?? NO_POINTER}
                              onValueChange={(value) =>
                                setTerm(term.key, { nodeId: value === NO_POINTER ? null : value })
                              }
                            >
                              {/* The number in the trigger, the title in its name and tooltip:
                                  a cut title ("1.1 Arc") says nothing, even at 768 px. */}
                              <Tooltip>
                                {/* On a wrapper: the trigger keeps its own state and name. */}
                                <TooltipTrigger asChild>
                                  <span className="inline-flex shrink-0">
                                    <SelectTrigger
                                      size="sm"
                                      aria-label={
                                        pointed
                                          ? `Section of term ${index + 1}: ${pointed.sectionNumber} ${pointed.title}`
                                          : `Section of term ${index + 1}: none`
                                      }
                                      className="h-8 w-auto shrink-0 font-mono text-xs"
                                    >
                                      <SelectValue>
                                        {pointed ? (
                                          pointed.sectionNumber
                                        ) : (
                                          <span aria-hidden="true">–</span>
                                        )}
                                      </SelectValue>
                                    </SelectTrigger>
                                  </span>
                                </TooltipTrigger>
                                <TooltipContent>
                                  {pointed
                                    ? `${pointed.sectionNumber} ${pointed.title}`
                                    : 'No section'}
                                </TooltipContent>
                              </Tooltip>
                              <SelectContent>
                                <SelectItem value={NO_POINTER}>
                                  <span aria-hidden="true">–</span>
                                  <span className="sr-only">No section</span>
                                </SelectItem>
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
                            <Tooltip>
                              <TooltipTrigger asChild>
                                <Button
                                  type="button"
                                  variant="ghost"
                                  size="icon-sm"
                                  aria-label={`Remove term ${index + 1}`}
                                  onClick={() => {
                                    const next = draft.terms[index + 1] ?? draft.terms[index - 1];
                                    change({
                                      ...draft,
                                      terms: draft.terms.filter((t) => t.key !== term.key),
                                    });
                                    // Focus goes to the next term (or back to Add), never to the page.
                                    if (next) focusKey.current = next.key;
                                    else addRef.current?.focus();
                                  }}
                                >
                                  <Trash2 />
                                </Button>
                              </TooltipTrigger>
                              <TooltipContent>Remove</TooltipContent>
                            </Tooltip>
                          </div>
                          <Textarea
                            aria-label={`Definition ${index + 1}`}
                            value={term.definition}
                            maxLength={1200}
                            aria-invalid={!term.definition.trim() && Boolean(term.term.trim())}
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
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      ref={addRef}
                      type="button"
                      variant="outline"
                      size="icon-sm"
                      aria-label="Add a key term"
                      aria-disabled={draft.terms.length >= MAX_TERMS || undefined}
                      onClick={() => {
                        if (draft.terms.length >= MAX_TERMS) return;
                        const key = draftKey();
                        focusKey.current = key;
                        change({
                          ...draft,
                          terms: [...draft.terms, { key, term: '', definition: '', nodeId: null }],
                        });
                      }}
                    >
                      <Plus />
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>Add a key term</TooltipContent>
                </Tooltip>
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
          canRestore={editable && !form.dirty && !form.busy}
          open={historyOpen}
          onOpenChange={setHistoryOpen}
        />
      ) : null}
    </div>
  );
}

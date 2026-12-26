import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  ArrowRight,
  BookCheck,
  CircleAlert,
  CircleCheck,
  LocateFixed,
  PenLine,
  Pencil,
  Sparkles,
  TriangleAlert,
  Undo2,
  Unlink,
} from 'lucide-react';

import { useResolveCommentMutation } from '@/api/queries/comments';
import { review } from '@/api/queries/review';
import type { ReviewRound } from '@/api/types';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Skeleton } from '@/components/ui/skeleton';
import { useCitationLabels } from '@/features/editor/lib/citation-rendering';
import { ReviewTypeBadge } from '@/features/editor/margin/review-type-badge';
import { changePieces, outcomeCounts, wordCounts } from '@/features/review/changes-model';
import { sha256Hex } from '@/lib/content-hash';
import { cn } from '@/lib/utils';
import { useProjectAccess } from '@/features/projects/access';

type Issue = ReviewRound['issues'][number];

const OUTCOME_LABEL: Record<Issue['outcome'], string> = {
  fixed: 'Fixed',
  open: 'Still open',
  unchecked: 'Still open',
  // Issue #363: the round removed the unsupported citation and kept its sentence, uncited.
  citation_removed: 'Citation removed',
  // A2b: repaired before the reviser - another excerpt that states it, or the sentence rewritten to it.
  recited: 'Re-cited',
  rewritten: 'Rewritten to the source',
};

/** Whether the issue's outcome is a resolution (the verifier's fix or the engine's repair). */
function resolved(outcome: Issue['outcome']): boolean {
  return outcome === 'fixed' || outcome === 'recited' || outcome === 'rewritten';
}

function OutcomeIcon({ outcome }: { outcome: Issue['outcome'] }) {
  if (outcome === 'fixed') return <CircleCheck aria-hidden="true" />;
  if (outcome === 'citation_removed') return <Unlink aria-hidden="true" />;
  if (outcome === 'recited') return <BookCheck aria-hidden="true" />;
  if (outcome === 'rewritten') return <PenLine aria-hidden="true" />;
  return <CircleAlert aria-hidden="true" />;
}

/** Whether the text now differs from what the run imported with this review (`null`: unknown). */
function useEditedSince(text: string, importedHash: string | null): boolean | null {
  const [hash, setHash] = useState<{ text: string; hash: string | null } | null>(null);
  useEffect(() => {
    let live = true;
    void sha256Hex(text).then((value) => {
      if (live) setHash({ text, hash: value });
    });
    return () => {
      live = false;
    };
  }, [text]);
  if (!importedHash || !hash || hash.text !== text || hash.hash === null) return null;
  return hash.hash !== importedHash;
}

function SeverityBadge({ severity }: { severity: 'major' | 'minor' }) {
  const major = severity === 'major';
  const Icon = major ? TriangleAlert : CircleAlert;
  return (
    <Badge
      variant="outline"
      className={cn(
        'text-foreground',
        major ? 'border-destructive/50 bg-destructive/15' : 'border-warning/60 bg-warning/20',
      )}
    >
      <Icon aria-hidden="true" />
      {major ? 'Major' : 'Minor'}
    </Badge>
  );
}

function OutcomeBadge({ outcome }: { outcome: Issue['outcome'] }) {
  const fixed = resolved(outcome);
  return (
    <Badge
      variant="outline"
      data-outcome={outcome}
      className={cn(
        'text-foreground',
        fixed ? 'border-success/50 bg-success/15' : 'border-warning/60 bg-warning/20',
      )}
    >
      <OutcomeIcon outcome={outcome} />
      {OUTCOME_LABEL[outcome]}
    </Badge>
  );
}

/** The issue a pointer or a key last asked for; a new `nonce` scrolls to its change again. */
interface ActiveIssue {
  number: number;
  nonce: number;
  /** Bring its change into view in the text (not when its number in the text asked for it). */
  scroll: boolean;
}

/** Gives the focus to an issue of the panel: its jump to the text, else the item itself. */
function focusIssue(number: number) {
  const item = document.getElementById(`round-issue-${number}`);
  const target = item?.querySelector<HTMLElement>('[data-jump]') ?? item;
  target?.scrollIntoView({ block: 'nearest' });
  target?.focus();
}

function prefersReducedMotion(): boolean {
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
}

/** Marks a run of the text as the active issue's change: an outline, not colour alone. */
const ACTIVE_RUN = 'outline-2 outline-offset-2 outline-foreground';

/** The round's text: removed words struck through, added ones underlined, issue numbers in place. */
function ChangedText({
  round,
  active,
  onMarker,
}: {
  round: ReviewRound;
  active: number | null;
  onMarker: (number: number) => void;
}) {
  const pieces = useMemo(() => changePieces(round), [round]);
  return (
    <div className="font-serif text-[15px] leading-7 whitespace-pre-wrap text-foreground">
      {pieces.map((piece, index) => {
        if (piece.kind === 'marker') {
          const on = piece.number === active;
          return (
            <button
              key={index}
              type="button"
              aria-label={`Issue ${piece.number}, ${OUTCOME_LABEL[piece.outcome].toLowerCase()}`}
              data-marker={piece.number}
              data-active={on ? '' : undefined}
              onClick={() => onMarker(piece.number)}
              className={cn(
                'mx-0.5 inline-flex size-5 -translate-y-1.5 items-center justify-center rounded-full font-sans text-[10px] font-bold',
                resolved(piece.outcome)
                  ? 'bg-success/20 text-success-text'
                  : 'bg-warning/25 text-warning-text ring-1 ring-warning-text',
                on && 'ring-2 ring-foreground ring-offset-1 ring-offset-card',
              )}
            >
              {piece.number}
            </button>
          );
        }
        const on = active !== null && piece.issues.includes(active);
        const mark = on ? { 'data-active': '' } : {};
        if (piece.kind === 'same')
          return (
            <span key={index} {...mark} className={cn(on && cn(ACTIVE_RUN, 'rounded-sm bg-muted'))}>
              {piece.text}
            </span>
          );
        if (piece.kind === 'removed')
          return (
            <del
              key={index}
              {...mark}
              className={cn(
                'rounded-sm bg-destructive/10 text-foreground/70 decoration-destructive-text decoration-2',
                on && ACTIVE_RUN,
              )}
            >
              <span className="sr-only">Removed: </span>
              {piece.text}
            </del>
          );
        return (
          <ins
            key={index}
            {...mark}
            className={cn(
              'rounded-sm bg-success/15 underline decoration-success-text decoration-2 underline-offset-2',
              on && ACTIVE_RUN,
            )}
          >
            <span className="sr-only">Added: </span>
            {piece.text}
          </ins>
        );
      })}
    </div>
  );
}

interface RevisionChangesProps {
  projectId: string;
  nodeId: string;
  /** The section's text as it is now (the draft): tells whether it was edited since the run. */
  currentText: string;
  /** sha256 of the text the run imported with this review (`reviewSummary.textHash`). */
  importedHash: string | null;
  /** Fix a still-open issue with the copilot, by its review card; absent where it cannot. */
  onFix?: ((commentId: string) => void) | undefined;
}

/**
 * What the review changed (issue #310): the text before a revision round against the revised text,
 * word by word, with each issue's number where it was addressed, and beside it the issues of the
 * round - fixed or still open, as the verifier found them after the revision - with the round's
 * numbers. A number in the text goes to its issue; an issue with a place in the text brings its
 * change into view and marks it (issue #321). Still-open issues keep their card's Fix with Copilot /
 * Dismiss. The rounds are what the engine's revision did, never a diff against today's text: when
 * the text was edited since the run imported it, the panel says so, and a round the engine undid
 * (issue #319: it left the section worse) shows what it tried and that its text was not kept.
 */
function RevisionChanges({
  projectId,
  nodeId,
  currentText,
  importedHash,
  onFix,
}: RevisionChangesProps) {
  const { data: rounds, isPending, isError } = useQuery(review.rounds(projectId, nodeId));
  const [selected, setSelected] = useState<number | null>(null);
  const [active, setActive] = useState<ActiveIssue | null>(null);
  const dismiss = useResolveCommentMutation(projectId, nodeId);
  // Issue #341: dismissing a reviewer issue needs `dismissReview`.
  const mayDismiss = useProjectAccess().can.dismissReview;
  const edited = useEditedSince(currentText, importedHash);
  const text = useRef<HTMLElement>(null);

  // An issue's jump brings its change into view and gives the focus to its number there, so a
  // screen reader lands at the change too (the number leads back to the issue).
  useEffect(() => {
    if (!active?.scroll) return;
    text.current?.querySelector('[data-active]')?.scrollIntoView({
      block: 'center',
      behavior: prefersReducedMotion() ? 'auto' : 'smooth',
    });
    text.current
      ?.querySelector<HTMLElement>(`[data-marker="${active.number}"]`)
      ?.focus({ preventScroll: true });
  }, [active]);
  const labels = useCitationLabels();

  if (isPending) {
    return (
      <div role="status" aria-label="Loading" className="flex flex-1 flex-col gap-3">
        <Skeleton className="h-6 w-1/3" />
        <Skeleton className="w-full flex-1" />
      </div>
    );
  }
  if (isError || !rounds || rounds.length === 0) {
    return (
      <p role="status" className="p-6 text-center text-sm text-muted-foreground">
        {isError ? 'The changes could not be loaded.' : 'No revision of this section was kept.'}
      </p>
    );
  }
  const round = rounds.find((r) => r.round === selected) ?? rounds[0]!;
  const { raised, fixed, open } = outcomeCounts(round);
  const { added, removed } = wordCounts(round);
  const activeNumber = active?.number ?? null;
  const show = (number: number, scroll: boolean) =>
    setActive((previous) => ({ number, scroll, nonce: (previous?.nonce ?? 0) + 1 }));

  return (
    // Narrow: the text above, the issues below it, each scrolling on its own; wide: side by side.
    <div className="flex min-h-0 flex-1 flex-col gap-3 lg:grid lg:grid-cols-[minmax(0,1fr)_20rem] lg:gap-4">
      <article
        ref={text}
        // Scrolls by itself: focusable, so the keyboard scrolls it too.
        tabIndex={0}
        aria-labelledby="round-text"
        className="custom-scrollbar min-h-0 flex-1 overflow-auto rounded-xl border bg-card p-5 shadow-xs outline-none focus-visible:ring-[2px] focus-visible:ring-ring/50 md:p-8"
      >
        <h3 id="round-text" className="sr-only">
          Round {round.round}: the text before and after the revision
        </h3>
        <ChangedText
          round={round}
          active={activeNumber}
          onMarker={(number) => {
            show(number, false);
            focusIssue(number);
          }}
        />
      </article>

      <aside
        aria-label="What the revision addressed"
        tabIndex={0}
        className="custom-scrollbar flex max-h-[45%] min-h-0 shrink-0 flex-col gap-3 overflow-auto rounded-sm outline-none focus-visible:ring-[2px] focus-visible:ring-ring/50 lg:max-h-none"
      >
        <section className="flex flex-col gap-2 rounded-lg border bg-card p-3 text-sm">
          {rounds.length > 1 ? (
            <div
              role="group"
              aria-label="Round"
              className="flex gap-0.5 self-start rounded-lg border bg-muted p-0.5"
            >
              {rounds.map((r) => (
                <Button
                  key={r.round}
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-pressed={r.round === round.round}
                  aria-label={r.kept ? undefined : `Round ${r.round}, undone`}
                  title={r.kept ? undefined : 'Undone'}
                  className="h-7 rounded-md px-2.5 aria-pressed:bg-background aria-pressed:shadow-sm"
                  onClick={() => {
                    setSelected(r.round);
                    setActive(null);
                  }}
                >
                  Round {r.round}
                  {r.kept ? null : <Undo2 aria-hidden="true" className="size-3.5" />}
                </Button>
              ))}
            </div>
          ) : null}
          <p className="flex flex-wrap items-center gap-x-2 gap-y-1 font-medium">
            <span>{raised} raised</span>
            <ArrowRight aria-label="then" className="size-3.5 text-muted-foreground" />
            <span className="flex items-center gap-1">
              <CircleCheck aria-hidden="true" className="size-3.5 text-success-text" />
              {fixed} fixed
            </span>
            <span className="flex items-center gap-1">
              <CircleAlert aria-hidden="true" className="size-3.5 text-warning-text" />
              {open} open
            </span>
          </p>
          <p className="flex gap-3 font-mono text-xs text-foreground/75">
            <span>+{added} words</span>
            <span>−{removed} words</span>
          </p>
          {round.kept ? null : (
            // The engine undid this round: it left the section worse (issue #319).
            <p
              className="flex items-center gap-1.5 text-xs text-foreground/75"
              data-undone=""
              title="The section kept its text from before this round"
            >
              <Undo2 aria-hidden="true" className="size-3.5" />
              Undone
            </p>
          )}
          {edited ? (
            <p
              className="flex items-center gap-1.5 text-xs text-foreground/75"
              data-edited-since=""
            >
              <Pencil aria-hidden="true" className="size-3.5" />
              Edited since this revision
            </p>
          ) : null}
        </section>

        <ol className="flex flex-col gap-2">
          {round.issues.map((issue) => {
            const card = issue.commentId ?? null;
            const live = card !== null && issue.commentStatus !== 'resolved';
            // Whole-section issues have no place in the text: nothing to jump to.
            const placed = issue.start != null && issue.end != null;
            const on = issue.number === activeNumber;
            // An undone round fixed nothing in the text: each issue may still need its card's actions.
            const pending = !resolved(issue.outcome) || (issue.outcome === 'fixed' && !round.kept);
            return (
              <li
                key={issue.number}
                id={`round-issue-${issue.number}`}
                // The target of its number in the text, and where focus goes after a dismiss.
                tabIndex={-1}
                data-active={on ? '' : undefined}
                className={cn(
                  'relative flex scroll-mt-4 flex-col gap-2 rounded-lg border bg-card p-3 text-sm outline-none focus-visible:ring-[2px] focus-visible:ring-ring/50',
                  placed &&
                    'hover:bg-accent/50 has-[[data-jump]:focus-visible]:ring-[2px] has-[[data-jump]:focus-visible]:ring-ring/50',
                  // The issue whose change is marked: a bar at its edge, as the text has its outline.
                  on &&
                    'border-foreground/60 before:absolute before:inset-y-2 before:left-0 before:w-1 before:rounded-full before:bg-foreground',
                )}
              >
                <div className="flex flex-wrap items-center gap-1.5">
                  <span
                    aria-hidden="true"
                    className="inline-flex size-5 items-center justify-center rounded-full bg-muted text-[11px] font-bold"
                  >
                    {issue.number}
                  </span>
                  <span className="sr-only">Issue {issue.number}:</span>
                  <OutcomeBadge outcome={issue.outcome} />
                  <ReviewTypeBadge type={issue.type} />
                  <SeverityBadge severity={issue.severity} />
                  {card !== null && issue.commentStatus === 'resolved' ? (
                    <Badge variant="secondary">Dismissed</Badge>
                  ) : null}
                  {placed ? (
                    <LocateFixed
                      aria-hidden="true"
                      className="ml-auto size-3.5 shrink-0 text-muted-foreground"
                    />
                  ) : null}
                </div>
                {placed ? (
                  <button
                    type="button"
                    data-jump=""
                    aria-current={on ? 'true' : undefined}
                    onClick={() => show(issue.number, true)}
                    // The whole card answers the pointer; the keyboard reaches it here.
                    className="text-left break-words outline-none after:absolute after:inset-0 after:rounded-lg after:content-['']"
                  >
                    <span className="sr-only">Show in the text:</span> {labels(issue.description)}
                  </button>
                ) : (
                  <p className="break-words">{labels(issue.description)}</p>
                )}
                {issue.outcome !== 'fixed' && issue.note ? (
                  <p className="text-xs break-words text-foreground/75">{labels(issue.note)}</p>
                ) : null}
                {issue.repair && issue.repair.before !== issue.repair.after ? (
                  // A2b: what the repair changed, word for word (the round's diff starts after it).
                  <p data-repair="" className="text-xs break-words">
                    <del className="text-foreground/60">{labels(issue.repair.before)}</del>{' '}
                    <ArrowRight aria-hidden="true" className="inline size-3" />{' '}
                    <ins className="no-underline">{labels(issue.repair.after)}</ins>
                  </p>
                ) : null}
                {pending && live && (onFix || mayDismiss) ? (
                  <div className="relative z-10 flex flex-wrap gap-1.5">
                    {onFix ? (
                      <Button type="button" variant="outline" size="xs" onClick={() => onFix(card)}>
                        <Sparkles />
                        Fix with Copilot
                      </Button>
                    ) : null}
                    {mayDismiss ? (
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        disabled={dismiss.isPending}
                        onClick={() =>
                          dismiss.mutate(
                            { commentId: card, resolved: true },
                            // The button goes away with the refetch: focus stays on its issue.
                            { onSettled: () => focusIssue(issue.number) },
                          )
                        }
                      >
                        Dismiss
                      </Button>
                    ) : null}
                  </div>
                ) : null}
              </li>
            );
          })}
        </ol>

        {round.newIssues.length > 0 ? (
          <section aria-labelledby="round-new" className="flex flex-col gap-2">
            <h3 id="round-new" className="text-xs font-semibold text-foreground/75">
              Introduced by the revision
            </h3>
            <ul className="flex flex-col gap-2">
              {round.newIssues.map((issue, index) => (
                <li
                  key={index}
                  className="flex flex-col gap-2 rounded-lg border bg-card p-3 text-sm"
                >
                  <div className="flex flex-wrap items-center gap-1.5">
                    <ReviewTypeBadge type={issue.type} />
                    <SeverityBadge severity={issue.severity} />
                  </div>
                  <p className="break-words">{labels(issue.description)}</p>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
      </aside>
    </div>
  );
}

interface RevisionChangesDialogProps extends RevisionChangesProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The section, which the title names. */
  sectionNumber: string;
  title: string;
  /** Where the focus goes on close; by default back to the control that opened it. */
  onCloseAutoFocus?: ((event: Event) => void) | undefined;
}

/**
 * What the review changed, as a dialog over the studio (issue #321): opened from the section's
 * review strip, its Fixed cell in the review overview or the palette, never a view of the editor
 * (whose Write/Source state it leaves alone). Loaded lazily with the first opening.
 */
export default function RevisionChangesDialog({
  open,
  onOpenChange,
  sectionNumber,
  title,
  onCloseAutoFocus,
  ...body
}: RevisionChangesDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="flex h-[calc(100dvh-2rem)] flex-col gap-4 overflow-hidden p-4 sm:max-w-6xl sm:p-6"
        onCloseAutoFocus={onCloseAutoFocus}
      >
        <DialogHeader className="flex-row flex-wrap items-baseline gap-x-3 gap-y-0.5 pr-8 text-left">
          <DialogTitle className="min-w-0 text-lg break-words">
            <span className="mr-2 font-mono text-sm font-medium text-muted-foreground">
              {sectionNumber}
            </span>{' '}
            {title}
          </DialogTitle>
          <DialogDescription>What the review changed</DialogDescription>
        </DialogHeader>
        <RevisionChanges {...body} />
      </DialogContent>
    </Dialog>
  );
}

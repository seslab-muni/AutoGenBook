import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  ArrowRight,
  CircleAlert,
  CircleCheck,
  Pencil,
  Sparkles,
  TriangleAlert,
} from 'lucide-react';

import { useResolveCommentMutation } from '@/api/queries/comments';
import { review } from '@/api/queries/review';
import type { ReviewRound } from '@/api/types';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { reviewTypeLabel } from '@/features/editor/lib/card-payloads';
import { changePieces, outcomeCounts, wordCounts } from '@/features/review/changes-model';
import { sha256Hex } from '@/lib/content-hash';
import { cn } from '@/lib/utils';

type Issue = ReviewRound['issues'][number];

const OUTCOME_LABEL: Record<Issue['outcome'], string> = {
  fixed: 'Fixed',
  open: 'Still open',
  unchecked: 'Still open',
};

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
  const fixed = outcome === 'fixed';
  return (
    <Badge
      variant="outline"
      data-outcome={outcome}
      className={cn(
        'text-foreground',
        fixed ? 'border-success/50 bg-success/15' : 'border-warning/60 bg-warning/20',
      )}
    >
      {fixed ? <CircleCheck aria-hidden="true" /> : <CircleAlert aria-hidden="true" />}
      {OUTCOME_LABEL[outcome]}
    </Badge>
  );
}

/** Scrolls to an issue of the panel and gives it the focus (its number in the text leads there). */
function focusIssue(number: number) {
  const item = document.getElementById(`round-issue-${number}`);
  item?.scrollIntoView({ block: 'nearest' });
  item?.focus();
}

/** The round's text: removed words struck through, added ones underlined, issue numbers in place. */
function ChangedText({ round }: { round: ReviewRound }) {
  const pieces = useMemo(() => changePieces(round), [round]);
  return (
    <div className="font-serif text-[15px] leading-7 whitespace-pre-wrap text-foreground">
      {pieces.map((piece, index) => {
        if (piece.kind === 'same') return <span key={index}>{piece.text}</span>;
        if (piece.kind === 'removed')
          return (
            <del
              key={index}
              className="rounded-sm bg-destructive/10 text-foreground/70 decoration-destructive-text decoration-2"
            >
              <span className="sr-only">Removed: </span>
              {piece.text}
            </del>
          );
        if (piece.kind === 'added')
          return (
            <ins
              key={index}
              className="rounded-sm bg-success/15 underline decoration-success-text decoration-2 underline-offset-2"
            >
              <span className="sr-only">Added: </span>
              {piece.text}
            </ins>
          );
        return (
          <button
            key={index}
            type="button"
            aria-label={`Issue ${piece.number}, ${OUTCOME_LABEL[piece.outcome].toLowerCase()}`}
            data-marker={piece.number}
            onClick={() => focusIssue(piece.number)}
            className={cn(
              'mx-0.5 inline-flex size-5 -translate-y-1.5 items-center justify-center rounded-full font-sans text-[10px] font-bold',
              piece.outcome === 'fixed'
                ? 'bg-success/20 text-success-text'
                : 'bg-warning/25 text-warning-text ring-1 ring-warning-text',
            )}
          >
            {piece.number}
          </button>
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
 * numbers. Still-open issues keep their card's Fix with Copilot / Dismiss. The rounds are what the
 * engine's revision did, never a diff against today's text: when the text was edited since the run
 * imported it, the view says so.
 */
export function RevisionChanges({
  projectId,
  nodeId,
  currentText,
  importedHash,
  onFix,
}: RevisionChangesProps) {
  const { data: rounds, isPending, isError } = useQuery(review.rounds(projectId, nodeId));
  const [selected, setSelected] = useState<number | null>(null);
  const dismiss = useResolveCommentMutation(projectId, nodeId);
  const edited = useEditedSince(currentText, importedHash);

  if (isPending) {
    return (
      <div role="status" aria-label="Loading" className="flex flex-col gap-3 p-4">
        <Skeleton className="h-6 w-1/3" />
        <Skeleton className="h-64 w-full" />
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

  return (
    <div className="grid gap-4 p-2 md:p-4 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <article
        aria-label={`Round ${round.round}: the text before and after the revision`}
        className="rounded-xl border bg-card p-6 shadow-xs md:p-10"
      >
        <h2 className="sr-only">Round {round.round}: the text before and after the revision</h2>
        <ChangedText round={round} />
      </article>

      <aside aria-label="What the revision addressed" className="flex flex-col gap-3">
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
                  className="h-7 rounded-md px-2.5 aria-pressed:bg-background aria-pressed:shadow-sm"
                  onClick={() => setSelected(r.round)}
                >
                  Round {r.round}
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
            return (
              <li
                key={issue.number}
                id={`round-issue-${issue.number}`}
                // The target of its number in the text, and where focus goes after a dismiss.
                tabIndex={-1}
                className="flex scroll-mt-4 flex-col gap-2 rounded-lg border bg-card p-3 text-sm outline-none focus-visible:ring-[2px] focus-visible:ring-ring/50"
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
                  <Badge variant="secondary">{reviewTypeLabel(issue.type)}</Badge>
                  <SeverityBadge severity={issue.severity} />
                  {card !== null && issue.commentStatus === 'resolved' ? (
                    <Badge variant="secondary">Dismissed</Badge>
                  ) : null}
                </div>
                <p className="break-words">{issue.description}</p>
                {issue.outcome !== 'fixed' && issue.note ? (
                  <p className="text-xs break-words text-foreground/75">{issue.note}</p>
                ) : null}
                {issue.outcome !== 'fixed' && live ? (
                  <div className="flex flex-wrap gap-1.5">
                    {onFix ? (
                      <Button type="button" variant="outline" size="xs" onClick={() => onFix(card)}>
                        <Sparkles />
                        Fix with Copilot
                      </Button>
                    ) : null}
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
                  </div>
                ) : null}
              </li>
            );
          })}
        </ol>

        {round.newIssues.length > 0 ? (
          <section aria-labelledby="round-new" className="flex flex-col gap-2">
            <h2 id="round-new" className="text-xs font-semibold text-foreground/75">
              Introduced by the revision
            </h2>
            <ul className="flex flex-col gap-2">
              {round.newIssues.map((issue, index) => (
                <li
                  key={index}
                  className="flex flex-col gap-2 rounded-lg border bg-card p-3 text-sm"
                >
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge variant="secondary">{reviewTypeLabel(issue.type)}</Badge>
                    <SeverityBadge severity={issue.severity} />
                  </div>
                  <p className="break-words">{issue.description}</p>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
      </aside>
    </div>
  );
}

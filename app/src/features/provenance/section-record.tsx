import {
  BookOpen,
  ListChecks,
  MessageSquare,
  Pencil,
  Sparkles,
  type LucideIcon,
} from 'lucide-react';

import type { DigestProvenance, SectionProvenance } from '@/api/types';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';

import { ORIGINS } from './origins';

export function Fact({
  icon: Icon,
  label,
  children,
}: {
  icon: LucideIcon;
  label: string;
  children: React.ReactNode;
}) {
  return (
    <li className="flex min-w-0 items-start gap-1.5">
      <Tooltip>
        <TooltipTrigger asChild>
          <span
            role="img"
            tabIndex={0}
            aria-label={label}
            className="mt-0.5 shrink-0 rounded-sm focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none"
          >
            <Icon className="size-3.5 text-muted-foreground" aria-hidden="true" />
          </span>
        </TooltipTrigger>
        <TooltipContent>{label}</TooltipContent>
      </Tooltip>
      <span className="min-w-0">{children}</span>
    </li>
  );
}

/**
 * One section's record as facts with icons: how it came to be, the draft (model, who started the
 * run, review rounds that changed it, the sources it cites), who changed it since, accepted
 * suggestions and comments. Nothing it does not know.
 */
export function SectionRecordFacts({ record }: { record: SectionProvenance }) {
  const origin = ORIGINS[record.origin];
  const draft = record.drafts.at(-1);
  const rounds = draft?.reviewRounds ?? 0;
  const sources = draft?.sources ?? [];
  return (
    <ul className="flex flex-col gap-1 text-xs" aria-label={`Record of ${record.title}`}>
      <Fact icon={origin.icon} label={origin.label}>
        {origin.label}
        {draft?.model ? ` · ${draft.model}` : ''}
        {draft?.startedBy ? ` · ${draft.startedBy}` : ''}
        {draft?.at ? ` · ${new Date(draft.at).toLocaleDateString()}` : ''}
      </Fact>
      {draft && rounds > 0 ? (
        <Fact icon={ListChecks} label="Automated review: rounds that changed the text / rounds">
          {draft.revisedRounds ?? 0} / {rounds}
        </Fact>
      ) : null}
      {sources.length > 0 ? (
        <Fact icon={BookOpen} label="Sources the draft cites">
          {sources.join(', ')}
        </Fact>
      ) : null}
      {record.editors.length > 0 ? (
        <Fact
          icon={Pencil}
          label={record.changedAfterDraft ? 'Changed after the draft by' : 'Written by'}
        >
          {record.editors.join(', ')}
        </Fact>
      ) : null}
      {record.suggestions.length > 0 ? (
        <Fact icon={Sparkles} label="Assistant suggestions accepted">
          {record.suggestions
            .map((s) =>
              [
                s.acceptedBy,
                s.requestedBy && s.requestedBy !== s.acceptedBy ? `(${s.requestedBy})` : '',
              ]
                .filter(Boolean)
                .join(' '),
            )
            .join(', ')}
        </Fact>
      ) : null}
      {record.commenters.length > 0 ? (
        <Fact icon={MessageSquare} label="Commented on by">
          {record.commenters.join(', ')}
        </Fact>
      ) : null}
    </ul>
  );
}

/** A chapter's summary and key terms (issue #449): drafted by the system, or a person's text since. */
export function DigestRecordFacts({ record }: { record: DigestProvenance }) {
  const draft = record.drafts.at(-1);
  const system = record.origin === 'system';
  return (
    <ul
      className="flex flex-col gap-1 text-xs"
      aria-label={`Record of the summary of ${record.title}`}
    >
      {draft ? (
        <Fact icon={ORIGINS.system.icon} label={ORIGINS.system.label}>
          {ORIGINS.system.label}
          {draft.model ? ` · ${draft.model}` : ''}
          {draft.startedBy ? ` · ${draft.startedBy}` : ''}
          {draft.at ? ` · ${new Date(draft.at).toLocaleDateString()}` : ''}
        </Fact>
      ) : null}
      {!system || record.editors.length > 0 ? (
        <Fact icon={Pencil} label={draft ? 'Changed after the draft by' : 'Written by'}>
          {record.editors.join(', ') || ORIGINS.people.label}
        </Fact>
      ) : null}
    </ul>
  );
}

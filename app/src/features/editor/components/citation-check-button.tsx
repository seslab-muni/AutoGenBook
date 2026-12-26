import { useQuery } from '@tanstack/react-query';
import { LoaderCircle, ScanSearch } from 'lucide-react';

import { runKeys } from '@/api/queries/keys';
import { useCancelRunMutation } from '@/api/queries/runs';
import type { Run, RunEvent } from '@/api/types';
import { HeaderIconButton } from '@/features/editor/components/header-icon-button';
import { useStartCitationCheck } from '@/features/editor/hooks/use-start-citation-check';

/** `n/m` of the check's last progress line ("3/12 Checked the citations of ..."), when there is one. */
function progressOf(events: readonly RunEvent[] | undefined): string | null {
  for (let i = (events?.length ?? 0) - 1; i >= 0; i--) {
    const match = /^(\d+)\/(\d+)\b/.exec(events![i]!.message);
    if (match) return `${match[1]}/${match[2]}`;
  }
  return null;
}

interface CitationCheckButtonProps {
  projectId: string;
  nodeId: string;
  /** The project's queued or running runs. */
  activeRuns: readonly Run[];
  /** Why the check cannot start here; null when it can. */
  disabledReason: string | null;
}

/**
 * The section header's citation check: starts it for this section (a chapter: every section under
 * it); while the book's check is queued or running (from any section, or the whole book's) it
 * spins, with its progress in the tooltip, and a click cancels it.
 */
export function CitationCheckButton({
  projectId,
  nodeId,
  activeRuns,
  disabledReason,
}: CitationCheckButtonProps) {
  const { start: startCheck, pending } = useStartCitationCheck(projectId);
  const cancel = useCancelRunMutation();
  const active = activeRuns.find((run) => run.kind === 'citation_check');
  const { data: events } = useQuery<RunEvent[]>({
    queryKey: active ? runKeys.liveEvents(active.id) : ['runs', 'liveEvents', 'none'],
    queryFn: () => [],
    enabled: false,
  });
  if (active) {
    const progress = active.status === 'running' ? progressOf(events) : null;
    return (
      <HeaderIconButton
        label="Cancel the citation check"
        tooltip={`Cancel citation check${progress ? ` ${progress}` : ''}`}
        onClick={() => cancel.mutate(active.id)}
      >
        <LoaderCircle className="animate-spin" />
      </HeaderIconButton>
    );
  }
  return (
    <HeaderIconButton
      label="Check citations"
      tooltip={disabledReason ?? 'Check citations'}
      disabled={disabledReason !== null || pending}
      onClick={() => startCheck(nodeId)}
    >
      <ScanSearch />
    </HeaderIconButton>
  );
}

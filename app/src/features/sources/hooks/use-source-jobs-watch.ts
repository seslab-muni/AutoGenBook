import { useQuery } from '@tanstack/react-query';

import { activeJobsSignature, sources, useSourceJobsPolling } from '@/api/queries/sources';
import type { Source } from '@/api/types';
import { useFigureJobsSettled } from '@/features/sources/hooks/use-figure-jobs-settled';
import { isActiveJob } from '@/features/sources/lib/source-status';
import { useUiStore } from '@/stores/ui-store';

/** While a job stays queued (behind others), the watch keeps checking at this pace. */
const STALLED_POLL_MS = 30_000;

/**
 * Follows the project's upload-time jobs wherever the user is in the studio, not only while the
 * Sources dialog is open (which watches them itself): while a source has a queued or running job -
 * as the source list last said, else as the project detail listed them - the list is polled (the
 * Sources table's backoff, then every 30 s for a job that waits), and the figures are refetched
 * when a `figures` job finishes, so the editor's figure list fills in after mining (close-out item
 * 4d). Mounted once, in the project layout.
 */
export function useSourceJobsWatch(projectId: string, projectSources: readonly Source[]): void {
  const pollJobs = useSourceJobsPolling();
  const dialogOpen = useUiStore((state) => state.activeModal === 'sources');
  const detailBusy = projectSources.some((source) => source.jobs.some(isActiveJob));
  const { data } = useQuery({
    ...sources.list(projectId),
    enabled: !dialogOpen && detailBusy,
    refetchInterval: (query) =>
      activeJobsSignature(query.state.data) ? pollJobs(query) || STALLED_POLL_MS : false,
  });
  useFigureJobsSettled(projectId, dialogOpen ? [] : (data?.items ?? []));
}

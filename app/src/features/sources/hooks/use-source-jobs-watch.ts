import { useQuery } from '@tanstack/react-query';

import { sources, useSourceJobsPolling } from '@/api/queries/sources';
import type { Source } from '@/api/types';
import { useFigureJobsSettled } from '@/features/sources/hooks/use-figure-jobs-settled';
import { isActiveJob } from '@/features/sources/lib/source-status';

/**
 * Follows the project's upload-time jobs wherever the user is in the studio, not only while the
 * Sources dialog is open: while the project's sources (as the project detail last listed them)
 * have a queued or running job, the source list is polled, and the figures are refetched when a
 * `figures` job finishes - so the editor's figure list fills in after mining (close-out item 4d).
 * Mounted once, in the project layout.
 */
export function useSourceJobsWatch(projectId: string, projectSources: readonly Source[]): void {
  const pollJobs = useSourceJobsPolling();
  const busy = projectSources.some((source) => source.jobs.some(isActiveJob));
  const { data } = useQuery({
    ...sources.list(projectId),
    enabled: busy,
    refetchInterval: pollJobs,
  });
  useFigureJobsSettled(projectId, data?.items ?? []);
}

import { useQuery } from '@tanstack/react-query';

import { activeJobsSignature, sources, useSourceJobsPolling } from '@/api/queries/sources';
import { useFigureJobsSettled } from '@/features/sources/hooks/use-figure-jobs-settled';
import { useUiStore } from '@/stores/ui-store';

/** While a job stays queued (behind others), the watch keeps checking at this pace. */
const STALLED_POLL_MS = 30_000;

/**
 * Follows the project's upload-time jobs wherever the user is in the studio, not only while the
 * Sources dialog is open (which watches them itself): the source list (the cache entry the editor
 * shares) is read once the project has sources, and polled while a source has a queued or running
 * job (the Sources table's backoff, then every 30 s for a job that waits); the figures are
 * refetched when a `figures` job finishes, so the editor's figure list fills in after mining
 * (close-out item 4d). Mounted once, in the project layout.
 */
export function useSourceJobsWatch(projectId: string, sourcesCount: number): void {
  const pollJobs = useSourceJobsPolling();
  const dialogOpen = useUiStore((state) => state.activeModal === 'sources');
  const { data } = useQuery({
    ...sources.list(projectId),
    enabled: !dialogOpen && sourcesCount > 0,
    // A background watch: a failed read must never replace the studio with the error view.
    throwOnError: false,
    refetchInterval: (query) =>
      activeJobsSignature(query.state.data) ? pollJobs(query) || STALLED_POLL_MS : false,
  });
  useFigureJobsSettled(projectId, dialogOpen ? [] : (data?.items ?? []));
}

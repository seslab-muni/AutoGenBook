import { activeJobsSignature, sources, useSourceJobsPolling } from '@/api/queries/sources';
import { useAllPages } from '@/api/queries/use-all-pages';
import type { Page, Source } from '@/api/types';
import { useFigureJobsSettled } from '@/features/sources/hooks/use-figure-jobs-settled';
import { useUiStore } from '@/stores/ui-store';

/** While a job stays queued (behind others), the watch keeps checking at this pace. */
const STALLED_POLL_MS = 30_000;

/**
 * Follows the project's upload-time jobs wherever the user is in the studio, not only while the
 * Sources dialog is open (which watches them itself): the source list (the cache entries the editor
 * shares, every page of it) is read once the project has sources, and a page is polled while one of
 * its sources has a queued or running job (the Sources table's backoff, then every 30 s for a job
 * that waits); the figures are refetched when a `figures` job finishes, so the editor's figure list
 * fills in after mining (close-out item 4d). Mounted once, in the project layout.
 */
export function useSourceJobsWatch(projectId: string, sourcesCount: number): void {
  const pollJobs = useSourceJobsPolling();
  const dialogOpen = useUiStore((state) => state.activeModal === 'sources');
  const refetchInterval = (query: {
    queryHash: string;
    state: { data: Page<Source> | undefined };
  }): number | false =>
    activeJobsSignature(query.state.data) ? pollJobs(query) || STALLED_POLL_MS : false;
  // A background watch: a failed read must never replace the studio with the error view.
  const { items } = useAllPages(
    { ...sources.list(projectId), refetchInterval, throwOnError: false },
    (params) => ({ ...sources.list(projectId, params), refetchInterval, throwOnError: false }),
    !dialogOpen && sourcesCount > 0,
  );
  useFigureJobsSettled(projectId, dialogOpen ? [] : items);
}

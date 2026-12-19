import { useEffect, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import { projectKeys } from '@/api/queries/keys';
import type { Source } from '@/api/types';

/** Whether the source's `figures` job is queued or running. */
export function mining(source: Source): boolean {
  return source.jobs.some(
    (job) => job.kind === 'figures' && (job.status === 'queued' || job.status === 'running'),
  );
}

/**
 * Refetches the project's figures (kept-figure pages, each source's list) when a source's
 * `figures` job stops running: its figures appeared, or changed. Attaching and removing a source
 * already refetch them (their mutations invalidate the project, which holds the figure keys).
 */
export function useFigureJobsSettled(projectId: string, sources: readonly Source[]): void {
  const queryClient = useQueryClient();
  const active = useRef<ReadonlySet<string>>(new Set());
  useEffect(() => {
    const now = new Set(sources.filter(mining).map((source) => source.id));
    const settled = [...active.current].some((id) => !now.has(id));
    active.current = now;
    if (settled) void queryClient.invalidateQueries({ queryKey: projectKeys.figures(projectId) });
  }, [projectId, queryClient, sources]);
}

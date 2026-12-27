import { lazy, Suspense, useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { createFileRoute, notFound, Outlet } from '@tanstack/react-router';

import { outline } from '@/api/queries/outline';
import { projects } from '@/api/queries/projects';
import { ApiError } from '@/api/client';
import { requireAuth } from '@/auth/require-auth';
import { AppHeader } from '@/components/layout/app-header';
import { NotFoundView } from '@/components/layout/not-found-view';
import { ProjectAccessProvider } from '@/features/projects/project-access-provider';
import { Skeleton } from '@/components/ui/skeleton';
import { useProjectRuns } from '@/features/runs/hooks/use-project-runs';
import { useSourceJobsWatch } from '@/features/sources/hooks/use-source-jobs-watch';
import { ProjectCommands } from '@/features/commands/project-commands';
import { type ModalKind, useActiveModal } from '@/stores/ui-store';

// The dialogs only a click opens: loaded the first time they open (kept mounted afterwards, so
// they close with their animation and reopen at once), not with the studio; fetched while the
// browser is idle once the studio is up, so the first click does not wait either.
const dialogLoaders: (() => Promise<unknown>)[] = [];

/** `lazy` for a named export, tolerant of a stale build's failed import (the reload handles it). */
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- any dialog's props
function lazyDialog<C extends React.ComponentType<any>>(
  load: () => Promise<C | undefined>,
): React.LazyExoticComponent<C> {
  dialogLoaders.push(load);
  // A failed import (a deploy replaced the chunk) renders nothing: the stale-build handler reloads.
  return lazy(async () => ({
    default: (await load().catch(() => undefined)) ?? ((() => null) as unknown as C),
  }));
}

const ProjectSettingsDialog = lazyDialog(() =>
  import('@/features/projects/components/project-settings-dialog').then(
    (m) => m?.ProjectSettingsDialog,
  ),
);
const SourcesDialog = lazyDialog(() =>
  import('@/features/sources/components/sources-dialog').then((m) => m?.SourcesDialog),
);
const StartRunDialog = lazyDialog(() =>
  import('@/features/runs/components/start-run-dialog').then((m) => m?.StartRunDialog),
);
const AccountDialog = lazyDialog(() =>
  import('@/features/account/components/account-dialog').then((m) => m?.AccountDialog),
);
const MembersDialog = lazyDialog(() =>
  import('@/features/projects/components/members-dialog').then((m) => m?.MembersDialog),
);
const ExportDialog = lazyDialog(() =>
  import('@/features/exports/components/export-dialog').then((m) => m?.ExportDialog),
);
const ProvenanceDialog = lazyDialog(() =>
  import('@/features/provenance/provenance-dialog').then((m) => m?.ProvenanceDialog),
);
const ReviewOverviewDialog = lazyDialog(() =>
  import('@/features/review/components/review-overview-dialog').then(
    (m) => m?.ReviewOverviewDialog,
  ),
);
const RunsPanel = lazyDialog(() =>
  import('@/features/runs/components/runs-panel').then((m) => m?.RunsPanel),
);
const FiguresDialog = lazyDialog(() =>
  import('@/features/alt-texts/figures-dialog').then((m) => m?.FiguresDialog),
);

/** Mounts `children` once the modal `kind` has been opened, and keeps it mounted. */
function WhenOpened({ kind, children }: { kind: ModalKind; children: React.ReactNode }) {
  const active = useActiveModal();
  const [opened, setOpened] = useState(false);
  if (active === kind && !opened) setOpened(true);
  return opened || active === kind ? <Suspense fallback={null}>{children}</Suspense> : null;
}

export interface ProjectSearch {
  node?: string;
  /** `rewrite`: open the section with the prompt window on Rewrite ("Regenerate again" on a run page). */
  copilot?: 'rewrite';
  /** The instruction to put in that window. */
  instruction?: string;
  /** `brief`: open the section's Chapter options on its brief (the outline row's brief action). */
  options?: 'brief';
  /** `changes`: open the section with what the review changed over it (the overview's Fixed cell). */
  review?: 'changes';
  /** Issue #449: the chapter whose summary and key terms fill the centre. */
  digest?: string;
  /** Issue #449: the book's glossary fills the centre. */
  glossary?: true;
}

// Old links may still carry `?tab=copilot|review|citations|settings` from when the right pane had
// tabs: it is an unknown search value now, dropped here, and the studio opens as usual.
function validateSearch(search: Record<string, unknown>): ProjectSearch {
  const result: ProjectSearch = {};
  if (typeof search.node === 'string') {
    result.node = search.node;
  }
  if (search.copilot === 'rewrite') {
    result.copilot = 'rewrite';
    if (typeof search.instruction === 'string') result.instruction = search.instruction;
  }
  if (search.options === 'brief') result.options = 'brief';
  if (search.review === 'changes') result.review = 'changes';
  if (typeof search.digest === 'string') result.digest = search.digest;
  else if (search.glossary === true || search.glossary === 'true' || search.glossary === 1) {
    result.glossary = true;
  }
  return result;
}

export const Route = createFileRoute('/p/$projectId')({
  validateSearch,
  beforeLoad: requireAuth,
  loader: async ({ context, params }) => {
    try {
      const [project] = await Promise.all([
        context.queryClient.ensureQueryData(projects.detail(params.projectId)),
        context.queryClient.ensureQueryData(outline.flat(params.projectId)),
      ]);
      return { project };
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        throw notFound();
      }
      throw error;
    }
  },
  pendingComponent: ProjectPendingSkeleton,
  notFoundComponent: () => <NotFoundView message="This project doesn't exist or was removed." />,
  component: ProjectLayout,
});

function ProjectLayout() {
  const { projectId } = Route.useParams();
  // The loader ensures this is already in the cache; re-subscribing here (rather than
  // reading `Route.useLoaderData()` alone) picks up settings/duplicate/delete mutations
  // without needing a full route reload.
  const { project } = Route.useLoaderData();
  const { data: liveProject, error } = useQuery(projects.detail(projectId));

  const current = liveProject ?? project;
  // Mounted once here (rather than in AppHeader individually) so the SSE
  // subscription and outline/header wiring stay alive across the whole project layout,
  // not just while a particular pane happens to be mounted.
  const { runningRun, queuedRuns } = useProjectRuns(projectId);
  useSourceJobsWatch(projectId, current.sourcesCount ?? 0);
  useEffect(() => {
    const prefetch = () => dialogLoaders.forEach((load) => void load().catch(() => undefined));
    if (typeof window.requestIdleCallback !== 'function') {
      const timer = window.setTimeout(prefetch, 2000); // Safari: no idle callback
      return () => window.clearTimeout(timer);
    }
    const handle = window.requestIdleCallback(prefetch, { timeout: 5000 });
    return () => window.cancelIdleCallback(handle);
  }, []);

  // Removed from the project since it loaded (issue #341): its refetch answers 404.
  if (error instanceof ApiError && error.status === 404) {
    return <NotFoundView message="This project doesn't exist or was removed." />;
  }

  return (
    // What the signed-in user may do here (issue #341): every control below reads it.
    <ProjectAccessProvider project={current}>
      <div className="flex h-screen flex-col overflow-hidden">
        <AppHeader
          project={current}
          {...(runningRun ? { runningRun } : {})}
          queuedCount={queuedRuns.length}
        />
        <Outlet />
        <WhenOpened kind="settings">
          <ProjectSettingsDialog project={current} />
        </WhenOpened>
        <WhenOpened kind="sources">
          <SourcesDialog projectId={projectId} />
        </WhenOpened>
        <WhenOpened kind="start-run">
          <StartRunDialog project={current} />
        </WhenOpened>
        <WhenOpened kind="account">
          <AccountDialog />
        </WhenOpened>
        <WhenOpened kind="members">
          <MembersDialog projectId={projectId} />
        </WhenOpened>
        <WhenOpened kind="export">
          <ExportDialog project={current} />
        </WhenOpened>
        <WhenOpened kind="provenance">
          <ProvenanceDialog projectId={projectId} />
        </WhenOpened>
        <WhenOpened kind="figures">
          <FiguresDialog projectId={projectId} />
        </WhenOpened>
        <WhenOpened kind="review">
          <ReviewOverviewDialog projectId={projectId} projectTitle={current.title} />
        </WhenOpened>
        <WhenOpened kind="run-history">
          <RunsPanel projectId={projectId} />
        </WhenOpened>
        <ProjectCommands project={current} running={runningRun !== undefined} />
      </div>
    </ProjectAccessProvider>
  );
}

function ProjectPendingSkeleton() {
  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <div className="flex h-16 shrink-0 items-center gap-3 border-b px-5">
        <Skeleton className="size-8 rounded-lg" />
        <Skeleton className="h-4 w-48" />
      </div>
      <div className="flex flex-1 overflow-hidden">
        <div className="hidden w-72 shrink-0 border-r p-3 lg:block lg:w-80">
          <Skeleton className="h-full w-full" />
        </div>
        <div className="flex-1 p-3">
          <Skeleton className="h-full w-full" />
        </div>
      </div>
    </div>
  );
}

import { useQuery } from '@tanstack/react-query';
import { createFileRoute, notFound, Outlet } from '@tanstack/react-router';

import { outline } from '@/api/queries/outline';
import { projects } from '@/api/queries/projects';
import { ApiError } from '@/api/client';
import { requireAuth } from '@/auth/require-auth';
import { AppHeader } from '@/components/layout/app-header';
import { NotFoundView } from '@/components/layout/not-found-view';
import { MembersDialog } from '@/features/projects/components/members-dialog';
import { ProjectAccessProvider } from '@/features/projects/project-access-provider';
import { Skeleton } from '@/components/ui/skeleton';
import { ProjectSettingsDialog } from '@/features/projects/components/project-settings-dialog';
import { ExportDialog } from '@/features/exports/components/export-dialog';
import { ProvenanceDialog } from '@/features/provenance/provenance-dialog';
import { useProjectRuns } from '@/features/runs/hooks/use-project-runs';
import { useSourceJobsWatch } from '@/features/sources/hooks/use-source-jobs-watch';
import { RunsPanel } from '@/features/runs/components/runs-panel';
import { AccountDialog } from '@/features/account/components/account-dialog';
import { ProjectCommands } from '@/features/commands/project-commands';
import { StartRunDialog } from '@/features/runs/components/start-run-dialog';
import { SourcesDialog } from '@/features/sources/components/sources-dialog';
import { ReviewOverviewDialog } from '@/features/review/components/review-overview-dialog';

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
        <ProjectSettingsDialog project={current} />
        <SourcesDialog projectId={projectId} />
        <StartRunDialog project={current} />
        <AccountDialog />
        <MembersDialog projectId={projectId} />
        <ExportDialog project={current} />
        <ProvenanceDialog projectId={projectId} />
        <ReviewOverviewDialog projectId={projectId} projectTitle={current.title} />
        <RunsPanel projectId={projectId} />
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

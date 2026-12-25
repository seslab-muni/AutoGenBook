import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from '@tanstack/react-router';
import { BookOpen, Plus, Search, UsersRound } from 'lucide-react';

import { auth } from '@/api/queries/auth';

import { projects } from '@/api/queries/projects';
import type { ProjectSummary } from '@/api/types';
import { EmptyState } from '@/components/empty-state';
import { ThemeToggle } from '@/components/layout/theme-toggle';
import { CommandField } from '@/features/commands/command-field';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { accountsLabel, useNewAccessRequests } from '@/features/accounts/new-access-requests';
import { CountDot } from '@/components/count-dot';
import { NotificationsBell } from '@/features/notifications/notifications-bell';
import { ProjectCard } from '@/features/projects/components/project-card';
import { APP_NAME } from '@/lib/app-name';
import { includesFolded } from '@/lib/text-match';
import { useUiStore } from '@/stores/ui-store';

const LIST_PARAMS = { limit: 100 };

function matchesSearch(project: ProjectSummary, query: string): boolean {
  if (!query.trim()) return true;
  return [project.title, project.subtitle, project.topic, ...project.authors].some((text) =>
    includesFolded(text, query),
  );
}

export function ProjectsHub() {
  const [search, setSearch] = useState('');
  const openModal = useUiStore((state) => state.openModal);
  const { data, isPending } = useQuery(projects.list(LIST_PARAMS));
  const { data: me } = useQuery(auth.me());
  const newRequests = useNewAccessRequests();
  const items = data?.items ?? [];
  const filtered = items.filter((project) => matchesSearch(project, search));

  let hubBody: React.ReactNode;
  if (isPending) {
    hubBody = (
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {['a', 'b', 'c'].map((key) => (
          <Skeleton key={key} className="h-36 w-full rounded-xl" />
        ))}
      </div>
    );
  } else if (filtered.length === 0 && items.length === 0) {
    hubBody = (
      <EmptyState
        icon={BookOpen}
        title="No projects yet"
        description={`Create your first ${APP_NAME} project to get started.`}
        action={
          <Button size="sm" onClick={() => openModal('new-project')}>
            <Plus />
            New project
          </Button>
        }
      />
    );
  } else if (filtered.length === 0) {
    hubBody = (
      <EmptyState
        icon={Search}
        title="No matching projects"
        description={`Nothing matches "${search}".`}
      />
    );
  } else {
    // Issue #341: one's own projects, then the ones shared with one (in sections only when there
    // are both kinds).
    const mine = filtered.filter(
      (project) => project.myRole === 'owner' || project.myRole === null,
    );
    const shared = filtered.filter(
      (project) => project.myRole !== 'owner' && project.myRole !== null,
    );
    const grid = (list: ProjectSummary[]) => (
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {list.map((project) => (
          <ProjectCard key={project.id} project={project} />
        ))}
      </div>
    );
    hubBody =
      shared.length === 0 ? (
        grid(mine)
      ) : (
        <div className="flex flex-col gap-8">
          {mine.length > 0 ? (
            <section aria-labelledby="hub-mine" className="flex flex-col gap-3">
              <h2 id="hub-mine" className="text-xs font-semibold text-muted-foreground">
                My projects
              </h2>
              {grid(mine)}
            </section>
          ) : null}
          <section aria-labelledby="hub-shared" className="flex flex-col gap-3">
            <h2 id="hub-shared" className="text-xs font-semibold text-muted-foreground">
              Shared with me
            </h2>
            {grid(shared)}
          </section>
        </div>
      );
  }

  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <header className="flex h-16 shrink-0 items-center justify-between gap-3 border-b bg-background px-4 sm:px-6">
        <div className="flex items-center gap-2.5">
          <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-sm font-bold text-primary-foreground">
            Ω
          </span>
          <h1 className="text-sm font-bold text-foreground">{APP_NAME} Studio</h1>
        </div>
        <CommandField />
        <div className="flex shrink-0 items-center gap-2">
          <Button size="sm" onClick={() => openModal('new-project')}>
            <Plus />
            <span className="hidden sm:inline">New Project</span>
          </Button>
          <NotificationsBell />
          {me?.isAdmin ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  asChild
                  variant="ghost"
                  size="icon-sm"
                  aria-label={accountsLabel('Accounts', newRequests)}
                  className="relative"
                >
                  <Link to="/accounts">
                    <UsersRound />
                    <CountDot count={newRequests} />
                  </Link>
                </Button>
              </TooltipTrigger>
              <TooltipContent>Accounts</TooltipContent>
            </Tooltip>
          ) : null}
          <ThemeToggle />
        </div>
      </header>

      <main className="custom-scrollbar mx-auto flex w-full max-w-6xl flex-1 flex-col gap-5 overflow-y-auto p-4 sm:p-8">
        <div className="flex items-center justify-between gap-4">
          <div className="relative max-w-sm flex-1">
            <Search className="absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search projects by title, topic, or author…"
              className="pl-9"
              aria-label="Search projects"
            />
          </div>
          <p className="shrink-0 text-xs font-medium text-muted-foreground">
            {filtered.length} {filtered.length === 1 ? 'project' : 'projects'}
          </p>
        </div>

        {hubBody}
      </main>
    </div>
  );
}

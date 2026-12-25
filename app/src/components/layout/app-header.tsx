import { useQuery } from '@tanstack/react-query';
import { Link, useNavigate } from '@tanstack/react-router';
import {
  ChevronDown,
  Database,
  Download,
  History,
  LogOut,
  Loader2,
  Play,
  Plus,
  Settings,
  UserRound,
  Users,
  UsersRound,
  KeyRound,
} from 'lucide-react';

import { auth } from '@/api/queries/auth';
import { projects } from '@/api/queries/projects';
import type { Project, Run } from '@/api/types';
import { signOut } from '@/auth/session';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { LanguageMenu } from '@/features/projects/components/language-menu';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { ThemeToggle } from '@/components/layout/theme-toggle';
import { CommandField } from '@/features/commands/command-field';
import { ROLE_ICONS, useProjectAccess } from '@/features/projects/access';
import { accountsLabel, useNewAccessRequests } from '@/features/accounts/new-access-requests';
import { NewRequestsDot } from '@/features/accounts/new-requests-dot';
import { useUiStore } from '@/stores/ui-store';

interface AppHeaderProps {
  project: Project;
  /** The project's currently running run, if any (from `useProjectRuns`); unset shows a plain "Run" action even if runs are queued behind it. */
  runningRun?: Run;
  /** How many runs are queued behind `runningRun` — folded into the running button's label. */
  queuedCount: number;
}

/** `h-16` top bar: home/logo, project title + switcher, and the project-level actions. */
export function AppHeader({ project, runningRun, queuedCount }: AppHeaderProps) {
  const navigate = useNavigate();
  const openModal = useUiStore((state) => state.openModal);
  const { data: projectList } = useQuery(projects.list({ limit: 50 }));
  // `requireAuth`'s `beforeLoad` has already populated this cache, so this reads it without
  // another round trip rather than re-deriving it from route context.
  const { data: currentUser } = useQuery(auth.me());
  // Issue #355: administrators see how many requests for an account wait.
  const newRequests = useNewAccessRequests();
  const { role, can } = useProjectAccess();
  const roleBadge = role && role !== 'owner' ? ROLE_ICONS[role] : null;

  return (
    <header className="flex h-16 shrink-0 items-center justify-between gap-3 border-b bg-background px-3 sm:px-5">
      <div className="flex max-w-[40%] min-w-0 items-center gap-2.5">
        <Link
          to="/"
          title="Back to projects"
          className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-sm font-bold text-primary-foreground"
        >
          Ω
        </Link>

        <div className="min-w-0">
          <div className="flex items-center gap-1">
            <h1 className="truncate text-sm font-bold text-foreground">{project.title}</h1>
            {roleBadge ? (
              <Tooltip>
                <TooltipTrigger asChild>
                  <span
                    role="img"
                    tabIndex={0}
                    aria-label={`Your role: ${roleBadge.label}`}
                    className="flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none"
                  >
                    <roleBadge.icon className="size-3.5" aria-hidden="true" />
                  </span>
                </TooltipTrigger>
                <TooltipContent>Your role: {roleBadge.label}</TooltipContent>
              </Tooltip>
            ) : null}
            {can.settings ? (
              <LanguageMenu projectId={project.id} language={project.language ?? null} />
            ) : null}
            {projectList && projectList.items.length > 1 ? (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button variant="ghost" size="icon-xs" aria-label="Switch project">
                    <ChevronDown />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="start">
                  <DropdownMenuLabel>Switch project</DropdownMenuLabel>
                  <DropdownMenuSeparator />
                  {projectList.items.map((item) => (
                    <DropdownMenuItem
                      key={item.id}
                      disabled={item.id === project.id}
                      onSelect={() =>
                        void navigate({ to: '/p/$projectId', params: { projectId: item.id } })
                      }
                    >
                      {item.title}
                    </DropdownMenuItem>
                  ))}
                </DropdownMenuContent>
              </DropdownMenu>
            ) : null}
          </div>
          <p className="truncate text-xs font-medium text-muted-foreground">
            {project.authors[0] ?? project.topic}
            {/* Plain `text-muted-foreground`, not the `/70`-dimmed variant this used to be:
                  the extra opacity dropped this span's contrast below WCAG AA at its `text-xs`
                  size (axe's `color-contrast`, issue #23). */}
            <span className="font-normal text-muted-foreground">
              {' '}
              · Created by {project.ownerName}
            </span>
          </p>
        </div>
      </div>

      <CommandField />

      <div className="flex shrink-0 items-center gap-2">
        <Button variant="outline" size="sm" onClick={() => openModal('sources')}>
          <Database />
          Sources
          <Badge variant="secondary">{project.sourcesCount ?? 0}</Badge>
        </Button>

        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Run history"
          onClick={() => openModal('run-history')}
        >
          <History />
        </Button>

        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Members"
          title="Members"
          onClick={() => openModal('members')}
        >
          <Users />
        </Button>

        {!can.run ? (
          runningRun ? (
            <Badge variant="secondary" className="gap-1.5">
              <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
              Generating…
            </Badge>
          ) : null
        ) : runningRun ? (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button size="sm" variant="secondary">
                <Loader2 className="animate-spin" />
                Generating…{queuedCount > 0 ? ` · ${queuedCount} queued` : ''}
                <ChevronDown />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuLabel>Running</DropdownMenuLabel>
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => openModal('start-run')}>
                <Plus />
                Queue another run
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => openModal('run-history')}>
                <History />
                View queue
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        ) : (
          <Button size="sm" onClick={() => openModal('start-run')}>
            <Play />
            Run
          </Button>
        )}

        <Button variant="outline" size="sm" onClick={() => openModal('export')}>
          <Download />
          <span className="hidden md:inline">Export</span>
        </Button>

        {can.settings ? (
          <Button variant="outline" size="sm" onClick={() => openModal('settings')}>
            <Settings />
            <span className="hidden lg:inline">Settings</span>
          </Button>
        ) : null}

        <Button variant="secondary" size="sm" onClick={() => openModal('new-project')}>
          <Plus />
          <span className="hidden md:inline">New Project</span>
        </Button>

        <ThemeToggle />

        {currentUser ? (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                variant="ghost"
                size="icon-sm"
                aria-label={accountsLabel('Account menu', newRequests)}
                className="relative"
              >
                <UserRound />
                <NewRequestsDot count={newRequests} />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuLabel className="flex flex-col">
                <span className="font-semibold text-foreground">{currentUser.displayName}</span>
                <span className="font-normal text-muted-foreground">{currentUser.email}</span>
              </DropdownMenuLabel>
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => openModal('account')}>
                <KeyRound />
                Account settings
              </DropdownMenuItem>
              {currentUser.isAdmin ? (
                <DropdownMenuItem onSelect={() => void navigate({ to: '/accounts' })}>
                  <UsersRound />
                  Accounts
                  {newRequests > 0 ? (
                    <span
                      aria-label={`${newRequests} new access request${newRequests === 1 ? '' : 's'}`}
                      className="ml-auto rounded-full bg-primary px-1.5 text-[11px] leading-5 font-semibold text-primary-foreground"
                    >
                      {newRequests}
                    </span>
                  ) : null}
                </DropdownMenuItem>
              ) : null}
              <DropdownMenuItem onSelect={() => signOut()}>
                <LogOut />
                Sign out
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        ) : null}
      </div>
    </header>
  );
}

import { useQuery } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { useMemo } from 'react';

import { citations } from '@/api/queries/citations';
import { projects, useUpdateProjectMutation } from '@/api/queries/projects';
import type { Project } from '@/api/types';
import { useUiStore, type ExportFormat } from '@/stores/ui-store';

import { SEARCH_PREFIX, usePaletteStore } from './palette-store';
import { useRegisterCommands, type Command } from './registry';
import { notAllowedReason, useProjectAccess } from '@/features/projects/access';

const EXPORT_FORMATS: readonly { id: ExportFormat; title: string }[] = [
  { id: 'markdown', title: 'Markdown' },
  { id: 'bib', title: 'BibTeX' },
  { id: 'tex', title: 'LaTeX' },
  { id: 'pdf', title: 'PDF' },
  { id: 'docx', title: 'Word' },
];

/** The commands of an open project (mounted by its layout): its dialogs and settings. */
export function ProjectCommands({ project, running }: { project: Project; running: boolean }) {
  const navigate = useNavigate();
  const openModal = useUiStore((state) => state.openModal);
  const openExport = useUiStore((state) => state.openExport);
  const { data: projectList } = useQuery(projects.list({ limit: 100 }));
  const { data: styles } = useQuery(citations.styles());
  const { mutate: updateProject } = useUpdateProjectMutation(project.id);
  const currentStyle = project.citationStyle;
  // Issue #341: commands stay listed for every role, refused with the reason where it lacks the right.
  const { can, role } = useProjectAccess();
  const notAllowed = notAllowedReason(role);

  const commands = useMemo<readonly Command[]>(() => {
    const others = (projectList?.items ?? []).filter((item) => item.id !== project.id);
    return [
      {
        id: 'project.run',
        title: running ? 'Queue another run' : 'Start a run',
        group: 'Project',
        keywords: ['generate', 'run'],
        disabledReason: can.run ? undefined : notAllowed,
        run: () => openModal('start-run'),
      },
      {
        id: 'project.runHistory',
        title: 'Run history',
        group: 'Project',
        keywords: ['runs', 'queue'],
        run: () => openModal('run-history'),
      },
      {
        id: 'project.review',
        title: 'Review overview',
        group: 'Project',
        keywords: ['issues', 'reviewer', 'major', 'minor'],
        run: () => openModal('review'),
      },
      {
        id: 'project.members',
        title: 'Members',
        group: 'Project',
        keywords: ['share', 'people', 'roles', 'owner', 'leave'],
        run: () => openModal('members'),
      },
      {
        // Issue #459: every picture of the book and its text alternative.
        id: 'project.figures',
        title: 'Text alternatives of figures',
        group: 'Project',
        keywords: ['alt text', 'text alternative', 'images', 'pictures', 'accessibility'],
        run: () => openModal('figures'),
      },
      {
        id: 'project.sources',
        title: 'Sources',
        group: 'Project',
        keywords: ['upload', 'bibliography'],
        run: () => openModal('sources'),
      },
      {
        id: 'project.export',
        title: 'Export',
        group: 'Project',
        keywords: ['download', 'pdf', 'latex', 'markdown'],
        choose: {
          placeholder: 'Format',
          choices: () => EXPORT_FORMATS,
          run: (id) => openExport(id as ExportFormat),
        },
      },
      {
        id: 'project.citationStyle',
        title: 'Citation style',
        group: 'Project',
        keywords: ['bibliography', 'references', 'csl'],
        disabledReason: !can.settings
          ? notAllowed
          : styles && styles.length > 0
            ? undefined
            : 'The citation styles are loading.',
        choose: {
          placeholder: 'Citation style',
          choices: () =>
            (styles ?? []).map((style) => ({
              id: style.id,
              title: style.title,
              current: style.id === currentStyle,
            })),
          run: (citationStyle) => updateProject({ citationStyle }),
        },
      },
      {
        id: 'palette.search',
        title: 'Search in the book',
        group: 'Project',
        keywords: ['find', 'text'],
        run: () => usePaletteStore.getState().openPalette(SEARCH_PREFIX),
      },
      {
        id: 'project.settings',
        title: 'Project settings',
        group: 'Project',
        disabledReason: can.settings ? undefined : notAllowed,
        run: () => openModal('settings'),
      },
      {
        id: 'project.switch',
        title: 'Switch project',
        group: 'Project',
        disabledReason: others.length > 0 ? undefined : 'There is no other project.',
        choose: {
          placeholder: 'Project',
          choices: () => others.map((item) => ({ id: item.id, title: item.title })),
          run: (projectId) => void navigate({ to: '/p/$projectId', params: { projectId } }),
        },
      },
      {
        id: 'app.account',
        title: 'Account settings',
        group: 'App',
        keywords: ['password', 'key'],
        run: () => openModal('account'),
      },
    ];
  }, [
    can.run,
    can.settings,
    notAllowed,
    projectList,
    project.id,
    running,
    openModal,
    openExport,
    styles,
    currentStyle,
    updateProject,
    navigate,
  ]);
  useRegisterCommands(commands);
  return null;
}

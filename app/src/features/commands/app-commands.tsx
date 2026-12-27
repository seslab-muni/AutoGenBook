import { useQuery } from '@tanstack/react-query';
import { useNavigate, useRouterState } from '@tanstack/react-router';
import { useTheme } from 'next-themes';
import { useMemo } from 'react';

import { auth } from '@/api/queries/auth';
import { signOut } from '@/auth/session';
import { useUiStore } from '@/stores/ui-store';

import { SHORTCUTS_PREFIX, usePaletteStore } from './palette-store';
import { useRegisterCommands, type Command } from './registry';

const THEMES = [
  { id: 'light', title: 'Light' },
  { id: 'dark', title: 'Dark' },
  { id: 'system', title: 'System' },
] as const;

/** The commands of the whole app (mounted once, at the root). */
export function AppCommands() {
  const navigate = useNavigate();
  const atHub = useRouterState({ select: (state) => state.location.pathname === '/' });
  const openModal = useUiStore((state) => state.openModal);
  const { theme, setTheme } = useTheme();
  // Only where a session exists (not on /login or /join): an anonymous 401 is not retried.
  const { data: me } = useQuery({ ...auth.me(), enabled: false });
  const isAdmin = me?.isAdmin === true;

  const commands = useMemo<readonly Command[]>(
    () => [
      {
        id: 'app.newProject',
        title: 'New project',
        group: 'App',
        run: () => openModal('new-project'),
      },
      ...(atHub
        ? []
        : [
            {
              id: 'app.projects',
              title: 'Go to projects',
              group: 'App',
              keywords: ['home', 'hub'],
              run: () => void navigate({ to: '/' }),
            } satisfies Command,
          ]),
      {
        id: 'app.theme',
        title: 'Theme',
        group: 'App',
        keywords: ['dark', 'light', 'color'],
        choose: {
          placeholder: 'Theme',
          choices: () =>
            THEMES.map((item) => ({ ...item, current: item.id === (theme ?? 'system') })),
          run: setTheme,
        },
      },
      {
        id: 'app.shortcuts',
        title: 'Keyboard shortcuts',
        group: 'App',
        keywords: ['keys', 'hotkeys', 'help'],
        run: () => usePaletteStore.getState().openPalette(SHORTCUTS_PREFIX),
      },
      ...(isAdmin
        ? [
            {
              id: 'app.accounts',
              title: 'Accounts',
              group: 'App',
              keywords: ['users', 'people', 'admin', 'password'],
              run: () => void navigate({ to: '/accounts' }),
            } satisfies Command,
          ]
        : []),
      // The studio registers its own (project-commands.tsx); the hub mounts the dialog too (#442).
      ...(atHub
        ? [
            {
              id: 'app.account',
              title: 'Account settings',
              group: 'App',
              keywords: ['password', 'key'],
              run: () => openModal('account'),
            } satisfies Command,
          ]
        : []),
      { id: 'app.signOut', title: 'Sign out', group: 'App', keywords: ['log out'], run: signOut },
    ],
    [atHub, isAdmin, navigate, openModal, theme, setTheme],
  );
  useRegisterCommands(commands);
  return null;
}

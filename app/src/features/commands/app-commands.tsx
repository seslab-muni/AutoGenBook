import { useNavigate, useRouterState } from '@tanstack/react-router';
import { useTheme } from 'next-themes';
import { useMemo } from 'react';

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
      { id: 'app.signOut', title: 'Sign out', group: 'App', keywords: ['log out'], run: signOut },
    ],
    [atHub, navigate, openModal, theme, setTheme],
  );
  useRegisterCommands(commands);
  return null;
}

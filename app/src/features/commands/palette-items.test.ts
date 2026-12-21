import { describe, expect, it, vi } from 'vitest';

import type { OutlineNode } from '@/api/types';

import { shortcutAria, shortcutLabels, type ShortcutId } from './bindings';
import {
  rankChoices,
  rankCommands,
  rankProjects,
  rankSections,
  shortcutGroups,
} from './palette-items';
import type { Command } from './registry';

function node(id: string, sectionNumber: string, title: string): OutlineNode {
  return { id, sectionNumber, title } as OutlineNode;
}

const nodes = [
  node('a', '1', 'Úvod'),
  node('b', '2', 'Metody'),
  node('c', '2.3', 'Výsledky měření'),
  node('d', '2.3.1', 'Kalibrace'),
  node('e', '3', 'Závěr'),
];

const command = (id: string, title: string, group: Command['group'] = 'App'): Command => ({
  id,
  title,
  group,
  run: vi.fn(),
});

describe('palette ranking', () => {
  it('goes to a section by title without accents, or by number first', () => {
    expect(rankSections(nodes, 'uvod', []).map((row) => row.item.id)).toEqual(['a']);
    expect(rankSections(nodes, 'vysledky', [])[0]?.item.id).toBe('c');
    expect(rankSections(nodes, '2.3', []).map((row) => row.item.id)).toEqual(['c', 'd']);
    expect(rankSections(nodes, '2.3.', [])[0]?.item.id).toBe('c');
  });

  it('lists the recently visited sections first when the box is empty, then the book in order', () => {
    expect(rankSections(nodes, '', ['e', 'b']).map((row) => row.item.id)).toEqual([
      'e',
      'b',
      'a',
      'c',
      'd',
    ]);
  });

  it('lists recently run commands first, and finds commands by group, title and keywords', () => {
    const commands = [
      command('x', 'Theme'),
      command('y', 'Hide outline pane', 'View'),
      { ...command('z', 'Sign out'), keywords: ['log out'] },
    ];
    expect(rankCommands(commands, '', ['z']).map((row) => row.item.id)).toEqual(['z', 'x', 'y']);
    expect(rankCommands(commands, 'view hide', []).map((row) => row.item.id)).toEqual(['y']);
    expect(rankCommands(commands, 'logout', []).map((row) => row.item.id)).toEqual(['z']);
    expect(rankCommands(commands, 'theme', [])[0]?.ranges).toEqual([[5, 10]]);
  });

  it('filters choices and projects, leaving the open project out', () => {
    const choices = [
      { id: 'light', title: 'Light' },
      { id: 'dark', title: 'Dark' },
    ];
    expect(rankChoices(choices, 'da').map((row) => row.item.id)).toEqual(['dark']);
    const projects = [
      { id: 'p1', title: 'Kvantová kryptografie' },
      { id: 'p2', title: 'Consensus' },
    ];
    expect(rankProjects(projects, 'kvantova', null).map((row) => row.item.id)).toEqual(['p1']);
    expect(rankProjects(projects, '', 'p1').map((row) => row.item.id)).toEqual(['p2']);
  });

  it('finds a shortcut by name, place or key, spelled out on a Mac too', () => {
    const labels = (id: ShortcutId) => shortcutLabels(id, 'mac');
    const spelled = (id: ShortcutId) => shortcutAria(id, 'mac');
    const ids = (query: string) =>
      shortcutGroups(query, labels, spelled).flatMap((group) => group.rows.map((row) => row.id));
    expect(ids('insert citation')).toEqual(['editor.cite']);
    expect(ids('cmd shift b')).toContain('editor.cite');
    expect(shortcutGroups('', labels, spelled).map((group) => group.title)).toEqual([
      'Anywhere',
      'Outline',
      'Write view',
      'Source view',
      'Selected text in either view',
      'Comment and prompt boxes',
    ]);
  });
});

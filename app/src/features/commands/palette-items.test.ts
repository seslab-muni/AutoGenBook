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

  it('finds a project by its subtitle, topic, authors and owner too, the title matches first (#427)', () => {
    const projects = [
      {
        id: 'a',
        title: 'Služby a jejich řízení',
        subtitle: 'Skripta pro PA194',
        topic: 'Service science',
        authors: ['Jana Nováková'],
        ownerName: 'Petr Černý',
      },
      {
        id: 'b',
        title: 'Service Science, druhé vydání',
        subtitle: '',
        topic: 'Služby',
        authors: [],
        ownerName: 'Jana Nováková',
      },
      { id: 'c', title: 'Kvantová kryptografie', ownerName: 'Ondřej Dvořák' },
    ];
    const ids = (query: string) => rankProjects(projects, query, null).map((row) => row.item.id);
    // The title's match first, then the topic's.
    expect(ids('service')).toEqual(['b', 'a']);
    expect(ids('sluzby')).toEqual(['a', 'b']);
    // Author or owner, case and accents aside; the subtitle.
    expect(ids('NOVAKOVA')).toEqual(['a', 'b']);
    expect(ids('cerny')).toEqual(['a']);
    expect(ids('pa194')).toEqual(['a']);
    // Words over several fields: one in the title, one in the owner's name.
    expect(ids('kvant dvorak')).toEqual(['c']);
    expect(ids('kvant novakova')).toEqual([]);
    // A fuzzy title word with an owner's: "kk" are the initials of "Kvantová kryptografie".
    expect(ids('kk dvorak')).toEqual(['c']);
    // Blank, or nothing but an accent: every project, nothing marked; never cut to a number.
    for (const blank of ['   ', '\u0301']) {
      expect(rankProjects(projects, blank, null)).toEqual(
        projects.map((item) => ({ item, ranges: [], ownerRanges: [] })),
      );
    }
    const many = Array.from({ length: 30 }, (_, n) => ({ id: `m${n}`, title: `Svazek ${n}` }));
    expect(rankProjects(many, 'svazek', null)).toHaveLength(30);
    // What the row marks: the title's match, and the owner's.
    const [row] = rankProjects(projects, 'kvant dvorak', null);
    expect(row?.ranges).toEqual([[0, 5]]);
    expect(row?.ownerRanges).toEqual([[7, 13]]);
  });

  it('finds a shortcut by name, place or key, spelled out on a Mac too', () => {
    const labels = (id: ShortcutId) => shortcutLabels(id, 'mac');
    const spelled = (id: ShortcutId) => shortcutAria(id, 'mac');
    const ids = (query: string) =>
      shortcutGroups(query, labels, spelled).flatMap((group) => group.rows.map((row) => row.id));
    expect(ids('insert citation')).toEqual(['editor.cite', 'editor.cite']);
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

/**
 * What the palette lists first: the commands run and the sections visited lately, kept in this
 * browser only (`localStorage`), newest first.
 */
const KEY = 'autogenbook-recents';
const LIMIT = 12;

interface Recents {
  commands: string[];
  /** Per project id. */
  sections: Record<string, string[]>;
}

function read(): Recents {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) ?? 'null') as Partial<Recents> | null;
    return {
      commands: Array.isArray(raw?.commands)
        ? raw.commands.filter((id) => typeof id === 'string')
        : [],
      sections:
        raw?.sections && typeof raw.sections === 'object'
          ? (raw.sections as Recents['sections'])
          : {},
    };
  } catch {
    return { commands: [], sections: {} };
  }
}

function write(recents: Recents): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(recents));
  } catch {
    // A full or blocked storage only costs the ordering.
  }
}

function pushFront(list: readonly string[], id: string): string[] {
  return [id, ...list.filter((item) => item !== id)].slice(0, LIMIT);
}

export function recentCommands(): string[] {
  return read().commands;
}

export function recordCommand(id: string): void {
  const recents = read();
  write({ ...recents, commands: pushFront(recents.commands, id) });
}

export function recentSections(projectId: string): string[] {
  const list = read().sections[projectId];
  return Array.isArray(list) ? list : [];
}

export function recordSection(projectId: string, nodeId: string): void {
  const recents = read();
  const current = recents.sections[projectId];
  write({
    ...recents,
    sections: {
      ...recents.sections,
      [projectId]: pushFront(Array.isArray(current) ? current : [], nodeId),
    },
  });
}

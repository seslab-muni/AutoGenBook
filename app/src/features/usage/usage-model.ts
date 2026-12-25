import type { UsageRow } from '@/api/types';

export type GroupBy = 'project' | 'person';

export interface Totals {
  key: string;
  name: string;
  runs: number;
  ownKeyRuns: number;
  ownKeyCostUsd: number | null;
  suggestions: number;
  tokens: number;
  costUsd: number | null;
  unpriced: number;
}

function empty(key: string, name: string): Totals {
  return {
    key,
    name,
    runs: 0,
    ownKeyRuns: 0,
    ownKeyCostUsd: null,
    suggestions: 0,
    tokens: 0,
    costUsd: null,
    unpriced: 0,
  };
}

function add(total: Totals, row: UsageRow): void {
  total.runs += row.runs;
  total.ownKeyRuns += row.ownKeyRuns;
  if (row.ownKeyCostUsd != null)
    total.ownKeyCostUsd = (total.ownKeyCostUsd ?? 0) + row.ownKeyCostUsd;
  total.suggestions += row.suggestions;
  total.tokens += row.tokens;
  total.unpriced += row.unpriced;
  if (row.costUsd != null) total.costUsd = (total.costUsd ?? 0) + row.costUsd;
}

/** Rows summed per project or per person, largest spend first, and the grand total. */
export function groupUsage(
  rows: readonly UsageRow[],
  by: GroupBy,
): { groups: Totals[]; total: Totals } {
  const groups = new Map<string, Totals>();
  const total = empty('total', 'Total');
  for (const row of rows) {
    const key = by === 'project' ? row.projectId : (row.userId ?? 'unknown');
    const name = by === 'project' ? row.projectTitle : (row.userName ?? 'Unknown');
    const group = groups.get(key) ?? empty(key, name);
    add(group, row);
    groups.set(key, group);
    add(total, row);
  }
  const sorted = [...groups.values()].sort(
    (a, b) =>
      (b.costUsd ?? 0) - (a.costUsd ?? 0) || b.tokens - a.tokens || a.name.localeCompare(b.name),
  );
  return { groups: sorted, total };
}

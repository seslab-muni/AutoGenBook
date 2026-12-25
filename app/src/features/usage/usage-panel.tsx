import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { CircleHelp, KeyRound } from 'lucide-react';

import { usage, type UsageScope } from '@/api/queries/usage';
import { Skeleton } from '@/components/ui/skeleton';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { problemMessage } from '@/features/editor/margin/errors';
import { groupUsage, type GroupBy, type Totals } from '@/features/usage/usage-model';

const PERIODS = [
  { value: '30', label: '30 days', days: 30 },
  { value: '90', label: '90 days', days: 90 },
  { value: 'all', label: 'All time', days: null },
] as const;

function money(value: number | null): string {
  return value == null ? '—' : `$${value.toFixed(value < 1 ? 3 : 2)}`;
}

function Cells({ row, ownKeyLabel }: { row: Totals; ownKeyLabel: string }) {
  return (
    <>
      <td className="px-2 py-1.5 text-right tabular-nums">
        {row.runs.toLocaleString()}
        {row.ownKeyRuns > 0 ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <span className="ml-1.5 inline-flex items-center gap-0.5 text-muted-foreground">
                <KeyRound className="size-3" aria-hidden="true" />
                <span className="sr-only">{ownKeyLabel}:</span>
                {row.ownKeyRuns.toLocaleString()}
              </span>
            </TooltipTrigger>
            <TooltipContent>
              {row.ownKeyCostUsd != null
                ? `${ownKeyLabel}: ${money(row.ownKeyCostUsd)}`
                : ownKeyLabel}
            </TooltipContent>
          </Tooltip>
        ) : null}
      </td>
      <td className="px-2 py-1.5 text-right tabular-nums">{row.suggestions.toLocaleString()}</td>
      <td className="px-2 py-1.5 text-right tabular-nums">{row.tokens.toLocaleString()}</td>
      <td className="px-2 py-1.5 text-right tabular-nums">
        {money(row.costUsd)}
        {row.unpriced > 0 ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <span className="ml-1 inline-flex align-middle text-muted-foreground">
                <CircleHelp className="size-3" aria-hidden="true" />
                <span className="sr-only">{`${row.unpriced} without a price`}</span>
              </span>
            </TooltipTrigger>
            <TooltipContent>{`${row.unpriced} without a price`}</TooltipContent>
          </Tooltip>
        ) : null}
      </td>
    </>
  );
}

/**
 * What runs and copilot requests consumed over a period (issue #364), per project or per person,
 * with the total. The columns are what is counted: runs (with how many ran on their starter's own
 * key) and copilot requests; nothing else is recorded.
 */
export function UsagePanel({ scope, groupBy }: { scope: UsageScope; groupBy: GroupBy | 'choose' }) {
  const [period, setPeriod] = useState<(typeof PERIODS)[number]['value']>('30');
  const [by, setBy] = useState<GroupBy>(groupBy === 'person' ? 'person' : 'project');
  // Day-aligned, so the query key stays put while the panel is open.
  const since = useMemo(() => {
    const days = PERIODS.find((p) => p.value === period)?.days;
    if (days == null) return undefined;
    const start = new Date();
    start.setUTCHours(0, 0, 0, 0);
    start.setUTCDate(start.getUTCDate() - days);
    return start.toISOString();
  }, [period]);
  const query = useQuery(usage.report(scope, since));
  const { groups, total } = useMemo(() => groupUsage(query.data?.rows ?? [], by), [query.data, by]);
  const ownKeyLabel = scope.kind === 'mine' ? 'On your own key' : "On the starter's own key";

  return (
    <section className="flex flex-col gap-2" aria-label="Usage">
      <div className="flex flex-wrap items-center gap-2">
        <ToggleGroup
          value={period}
          onValueChange={(value) => {
            if (value) setPeriod(value as typeof period);
          }}
          aria-label="Period"
        >
          {PERIODS.map((p) => (
            <ToggleGroupItem key={p.value} value={p.value}>
              {p.label}
            </ToggleGroupItem>
          ))}
        </ToggleGroup>
        {groupBy === 'choose' ? (
          <ToggleGroup
            value={by}
            onValueChange={(value) => {
              if (value) setBy(value as GroupBy);
            }}
            aria-label="Group by"
          >
            <ToggleGroupItem value="person">Accounts</ToggleGroupItem>
            <ToggleGroupItem value="project">Projects</ToggleGroupItem>
          </ToggleGroup>
        ) : null}
      </div>
      {query.isPending ? (
        <Skeleton className="h-16 w-full" />
      ) : query.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {problemMessage(query.error)}
        </p>
      ) : (
        <div className="overflow-x-auto rounded-md border">
          <table className="w-full text-xs">
            <thead className="bg-muted/50 text-muted-foreground">
              <tr>
                <th scope="col" className="px-2 py-1.5 text-left font-medium">
                  {by === 'project' ? 'Project' : 'Account'}
                </th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">
                  Runs
                </th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">
                  Copilot
                </th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">
                  Tokens
                </th>
                <th scope="col" className="px-2 py-1.5 text-right font-medium">
                  Cost
                </th>
              </tr>
            </thead>
            <tbody>
              {groups.map((row) => (
                <tr key={row.key} className="border-t">
                  <th scope="row" className="max-w-64 truncate px-2 py-1.5 text-left font-normal">
                    {row.name}
                  </th>
                  <Cells row={row} ownKeyLabel={ownKeyLabel} />
                </tr>
              ))}
            </tbody>
            <tfoot className="border-t bg-muted/30 font-medium">
              <tr>
                <th scope="row" className="px-2 py-1.5 text-left">
                  Total
                </th>
                <Cells row={total} ownKeyLabel={ownKeyLabel} />
              </tr>
            </tfoot>
          </table>
        </div>
      )}
    </section>
  );
}

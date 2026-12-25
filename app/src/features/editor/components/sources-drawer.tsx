import { BookMarked, Database } from 'lucide-react';

import type { BibliographyEntry, CitationStyle, Source } from '@/api/types';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { BibliographyPanel } from '@/features/editor/components/bibliography-panel';
import { countBySource, type RagCitation } from '@/features/editor/lib/rag-citation';
import type { EffectiveSourceScope } from '@/features/outline/source-scope';
import { SourceTypeTile } from '@/features/sources/components/source-type-tile';
import { useProjectAccess } from '@/features/projects/access';

export type SourcesDrawerView = 'sources' | 'citations';

interface SourcesDrawerProps {
  id: string;
  projectId: string;
  /** Sources the section can actually retrieve from. */
  sources: readonly Source[];
  /** In-scope sources whose indexing failed — listed, but not searched. */
  failedSources: readonly Source[];
  loading: boolean;
  /** The source list failed to load. */
  error: boolean;
  onRetry: () => void;
  scope: EffectiveSourceScope;
  /** The node the scope comes from, when it is an ancestor or the section itself. */
  scopeFromLabel: string | null;
  citations: readonly RagCitation[];
  /** The citations view: the works cited, in the project's style (`useCitationRendering`). */
  bibliography: {
    style: CitationStyle | undefined;
    section: readonly BibliographyEntry[];
    book: readonly BibliographyEntry[];
    loading: boolean;
  };
  /** Which list is showing; the Citations list is what the old right-pane tab held. Defaults to sources. */
  view?: SourcesDrawerView;
  onViewChange?: (view: SourcesDrawerView) => void;
  onChangeScope: () => void;
  onClose: () => void;
}

function describeScope(scope: EffectiveSourceScope, from: string | null): string {
  if (scope.kind === 'all') return 'all project sources';
  if (scope.own) return 'selected on this section';
  return from ? `inherited from ${from}` : 'inherited';
}

/**
 * The drawer above the editor status bar (opened by its "N sources" button): the sources this
 * section retrieves from, how many passages of each the last run cited, and a link into Chapter
 * options to change the scope. Not modal — the editor stays usable — so it closes on Escape
 * pressed inside it, or via the status bar button, rather than trapping focus. It sits in the
 * pane's flex column, so the editor above it shrinks instead of being covered.
 */
export function SourcesDrawer({
  id,
  projectId,
  sources,
  failedSources,
  loading,
  error,
  onRetry,
  scope,
  scopeFromLabel,
  citations,
  bibliography,
  view = 'sources',
  onViewChange,
  onChangeScope,
  onClose,
}: SourcesDrawerProps) {
  const { can } = useProjectAccess();
  // `ragCitations` is what the last run recorded for this section (one entry per cited key) — not
  // a live count of occurrences in the current text.
  const citedBy = countBySource(citations);
  const empty = sources.length === 0 && failedSources.length === 0;

  return (
    <section
      id={id}
      aria-label="Sources for this section"
      className="flex max-h-64 shrink-0 flex-col gap-2 border-t bg-popover px-4 py-3 text-xs text-popover-foreground"
      onKeyDown={(event) => {
        if (event.key === 'Escape' && !event.defaultPrevented) {
          event.stopPropagation();
          onClose();
        }
      }}
    >
      <div className="flex shrink-0 items-center justify-between gap-3">
        <span className="flex items-center gap-2 font-semibold">
          {view === 'sources' ? (
            <Database className="size-3.5 text-muted-foreground" aria-hidden="true" />
          ) : (
            <BookMarked className="size-3.5 text-muted-foreground" aria-hidden="true" />
          )}
          {view === 'sources' ? 'Sources for this section' : 'Citations in this section'}
        </span>
        <ToggleGroup
          aria-label="Drawer content"
          value={view}
          onValueChange={(next) => onViewChange?.(next as SourcesDrawerView)}
          className="h-7"
        >
          <ToggleGroupItem value="sources" className="px-2 text-xs">
            Sources
          </ToggleGroupItem>
          <ToggleGroupItem value="citations" className="px-2 text-xs">
            Citations ({bibliography.section.length})
          </ToggleGroupItem>
        </ToggleGroup>
        {view === 'sources' ? (
          <span className="flex items-center gap-2 text-muted-foreground">
            Scope: {describeScope(scope, scopeFromLabel)}
            {can.edit ? (
              <Button
                type="button"
                variant="link"
                size="xs"
                className="h-auto p-0"
                onClick={onChangeScope}
              >
                Change scope
              </Button>
            ) : null}
          </span>
        ) : null}
      </div>
      {view === 'citations' ? (
        <BibliographyPanel
          projectId={projectId}
          style={bibliography.style}
          sectionEntries={bibliography.section}
          bookEntries={bibliography.book}
          loading={bibliography.loading}
        />
      ) : error ? (
        <p role="alert" className="flex items-center gap-2 text-destructive">
          Couldn&apos;t load this project&apos;s sources.
          <Button type="button" variant="link" size="xs" className="h-auto p-0" onClick={onRetry}>
            Retry
          </Button>
        </p>
      ) : loading ? (
        <p className="text-muted-foreground">Loading sources…</p>
      ) : empty ? (
        <p className="text-muted-foreground">No sources</p>
      ) : (
        <ul
          aria-label="Effective sources"
          // Scrollable region: keyboard users need to be able to focus it to scroll.
          tabIndex={0}
          className="custom-scrollbar grid min-h-0 grid-cols-[repeat(auto-fill,minmax(14rem,1fr))] gap-2 overflow-y-auto"
        >
          {[...sources, ...failedSources].map((source) => {
            const failed = source.status === 'error';
            const cited = citedBy.get(source.kbSourceId) ?? 0;
            return (
              <li key={source.id} className="flex items-start gap-2 rounded-lg border p-2">
                <SourceTypeTile type={source.type} />
                <div className="min-w-0">
                  <div className="truncate font-medium" title={source.name}>
                    {source.name}
                  </div>
                  <div className="text-muted-foreground">
                    {failed ? (
                      <Badge variant="destructive">Indexing failed, not searched</Badge>
                    ) : (
                      <>
                        {source.chunksCount != null ? `${source.chunksCount} chunks · ` : null}
                        {cited > 0
                          ? `${cited} ${cited === 1 ? 'passage' : 'passages'} cited (last run)`
                          : 'not cited in last run'}
                      </>
                    )}
                  </div>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { BookA, CornerDownRight, ListChecks, TriangleAlert, X } from 'lucide-react';

import { digests } from '@/api/queries/digests';
import type { OutlineNode } from '@/api/types';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { HeaderIconButton } from '@/features/editor/components/header-icon-button';

interface GlossaryViewProps {
  projectId: string;
  flat: readonly OutlineNode[];
  onSelectNode: (nodeId: string) => void;
  /** Open a chapter's summary and key terms (where a term's definition is changed). */
  onSelectDigest: (chapterId: string) => void;
  onClose: () => void;
}

/**
 * Issue #449: the glossary an export prints, built from every chapter's key terms, in the book
 * language's alphabetical order. A term chapters define differently shows each definition with a
 * warning, never one picked for the author; each definition links to the section it points to and
 * to its chapter's key terms, where it is changed.
 */
export function GlossaryView({
  projectId,
  flat,
  onSelectNode,
  onSelectDigest,
  onClose,
}: GlossaryViewProps) {
  const { data } = useQuery(digests.glossary(projectId));
  const byId = useMemo(() => new Map(flat.map((n) => [n.id, n])), [flat]);
  const entries = data?.entries ?? [];
  return (
    <div
      className="custom-scrollbar flex h-full flex-col overflow-auto"
      data-testid="glossary-view"
    >
      <div className="mx-auto w-full max-w-3xl px-4 py-6">
        <div className="flex items-center gap-2 border-b pb-3">
          <BookA aria-hidden="true" className="size-5 shrink-0 text-muted-foreground" />
          <h1 className="flex-1 text-lg font-semibold">Glossary</h1>
          <HeaderIconButton label="Close" tooltip="Close" onClick={onClose}>
            <X />
          </HeaderIconButton>
        </div>
        {data && entries.length === 0 ? (
          <div role="status" className="flex justify-center py-16 text-muted-foreground">
            <BookA aria-hidden="true" className="size-8" />
            <span className="sr-only">No key terms yet</span>
          </div>
        ) : (
          <dl className="divide-y">
            {entries.map((entry) => (
              <div key={entry.term} className="py-3" data-testid="glossary-entry">
                <dt className="flex items-center gap-2 font-serif font-semibold">
                  {entry.term}
                  {entry.conflict ? (
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <span
                          role="img"
                          tabIndex={0}
                          aria-label="Chapters define this term differently"
                          className="inline-flex rounded-sm text-amber-600 outline-none focus-visible:ring-2 focus-visible:ring-ring/50 dark:text-amber-400"
                        >
                          <TriangleAlert className="size-4" />
                        </span>
                      </TooltipTrigger>
                      <TooltipContent>Chapters define this term differently</TooltipContent>
                    </Tooltip>
                  ) : null}
                </dt>
                {entry.senses.map((sense, index) => (
                  <dd key={index} className="mt-1 flex items-start gap-2 font-serif">
                    {entry.conflict ? (
                      <span className="text-muted-foreground tabular-nums">{index + 1}.</span>
                    ) : null}
                    <span className="min-w-0 flex-1">{sense.definition}</span>
                    {sense.sections.map((pointer) => {
                      const node = byId.get(pointer.nodeId);
                      if (!node) return null;
                      const label = `${node.sectionNumber} ${node.title}`;
                      return (
                        <Tooltip key={pointer.nodeId}>
                          <TooltipTrigger asChild>
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              className="h-7 shrink-0 gap-1 px-1.5 font-mono text-xs text-muted-foreground"
                              aria-label={`Open section ${label}`}
                              onClick={() => onSelectNode(node.id)}
                            >
                              <CornerDownRight className="size-3.5" />
                              {node.sectionNumber}
                            </Button>
                          </TooltipTrigger>
                          <TooltipContent>{label}</TooltipContent>
                        </Tooltip>
                      );
                    })}
                    {sense.chapterIds.map((chapterId) => {
                      const chapter = byId.get(chapterId);
                      if (!chapter) return null;
                      return (
                        <Tooltip key={chapterId}>
                          <TooltipTrigger asChild>
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon-sm"
                              aria-label={`Key terms of chapter ${chapter.sectionNumber} ${chapter.title}`}
                              onClick={() => onSelectDigest(chapterId)}
                            >
                              <ListChecks />
                            </Button>
                          </TooltipTrigger>
                          <TooltipContent>
                            {chapter.sectionNumber} {chapter.title}
                          </TooltipContent>
                        </Tooltip>
                      );
                    })}
                  </dd>
                ))}
              </div>
            ))}
          </dl>
        )}
      </div>
    </div>
  );
}

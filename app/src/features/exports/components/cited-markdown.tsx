import { LazyMarkdownView } from '@/features/editor/components/markdown-view-lazy';
import { useCitationRendering } from '@/features/editor/hooks/use-citation-rendering';
import { useProjectSources } from '@/features/editor/hooks/use-effective-sources';
import { CitationRenderingContext } from '@/features/editor/lib/citation-rendering';

/**
 * A run's Markdown as the Write view reads it: each citation chip shows the citation in the
 * project's style (else its sources' names and pages), never its key.
 */
export function CitedMarkdown({ projectId, markdown }: { projectId: string; markdown: string }) {
  const { sourceNames } = useProjectSources(projectId);
  const { rendering } = useCitationRendering(projectId, '');
  return (
    <CitationRenderingContext.Provider value={rendering}>
      <LazyMarkdownView markdown={markdown} sourceNames={sourceNames} />
    </CitationRenderingContext.Provider>
  );
}

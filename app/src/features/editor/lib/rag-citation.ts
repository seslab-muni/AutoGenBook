import type { components } from '@/api/schema.gen';

/** One citation key a section's text cites (`OutlineNode.ragCitations`), as the last run recorded it. */
export type RagCitation = components['schemas']['RagCitation'];

/** How many recorded citations point at each source, keyed by `Source.kbSourceId`. */
export function countBySource(
  citations: Iterable<RagCitation>,
  counts: Map<string, number> = new Map(),
): Map<string, number> {
  for (const citation of citations) {
    const sourceId = citation.kbSourceId;
    if (sourceId) counts.set(sourceId, (counts.get(sourceId) ?? 0) + 1);
  }
  return counts;
}

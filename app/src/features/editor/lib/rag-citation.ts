import type { components } from '@/api/schema.gen';
import { parseKbKey } from '@/features/editor/lib/citation-keys';

/** One citation key a section's text cites (`OutlineNode.ragCitations`), as the last run recorded it. */
export type RagCitation = components['schemas']['RagCitation'];

/**
 * How many recorded citations point at each source, keyed by `Source.kbSourceId` (read from the
 * citation's key, so two sources with the same file name are told apart).
 */
export function countBySource(
  citations: Iterable<RagCitation>,
  counts: Map<string, number> = new Map(),
): Map<string, number> {
  for (const citation of citations) {
    const sourceId = parseKbKey(citation.id)?.sourceId;
    if (sourceId) counts.set(sourceId, (counts.get(sourceId) ?? 0) + 1);
  }
  return counts;
}

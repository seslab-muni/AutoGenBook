import { describe, expect, it } from 'vitest';

import cases from '../__fixtures__/citation-counts.json';
import { citationStatuses, type CitationEvidence } from './citation-evidence';

// Issue #386 (A3b): one fixture for both rules. `tests/api/test_citation_counts.py` runs the same
// cases through the review overview's server count, so the overview and the chips cannot drift.
describe('the chips count as the review overview does', () => {
  for (const c of cases) {
    it(c.name, () => {
      const counts = { checked: 0, partial: 0, flagged: 0, unchecked: 0 };
      for (const cluster of citationStatuses(
        c.content,
        c.evidence as CitationEvidence[],
      ).values()) {
        counts[cluster.status] += 1;
      }
      expect(counts).toEqual('chips' in c ? c.chips : c.expected);
    });
  }
});

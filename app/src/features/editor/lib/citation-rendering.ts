import { createContext, useCallback, useContext } from 'react';

import type { BibliographyEntry, ProjectCitations, RenderedCitation } from '@/api/types';
import {
  clusterSignature,
  describeCitation,
  findCitations,
  keyLocator,
  mergeAdjacent,
  parseKbKey,
  type SourceNames,
} from '@/features/editor/lib/citation-keys';
import type { RagCitation } from '@/features/editor/lib/rag-citation';

/**
 * The project's citations as the API renders them in its style (issue #176): each cluster's
 * in-text form by signature, and the bibliography entry of each cited work by its CSL item id. The
 * browser runs no citeproc; what it shows is what the engine prints.
 */
export interface CitationRendering {
  clusters: Readonly<Record<string, RenderedCitation>>;
  /** By `BibliographyEntry.kbSourceId` (the CSL item id). */
  entries: ReadonlyMap<string, BibliographyEntry>;
  /** The book's language, as the API rendered in it (locator terms follow it). */
  language: string | null;
}

export const NO_RENDERING: CitationRendering = { clusters: {}, entries: new Map(), language: null };

export function toRendering(payload: ProjectCitations | undefined): CitationRendering {
  if (!payload) return NO_RENDERING;
  return {
    clusters: payload.clusters,
    entries: new Map(payload.bibliography.map((entry) => [entry.kbSourceId, entry])),
    language: payload.language,
  };
}

/**
 * Read by every citation chip (the read-only view's `CitationChip` and the Write view's atoms), so
 * the rendering reaches them without being threaded through the views' props.
 */
export const CitationRenderingContext = createContext<CitationRendering>(NO_RENDERING);

/**
 * The text inside a cluster rendered as one parenthesis ("(9, s. 1)" -> "9, s. 1"); null for any
 * other form ("[9]", a footnote, "(a) and (b)"). Such a cluster takes a figure reference in
 * parentheses right after it in: "(9, s. 1; tab. 2.1)" (issue #337, the engine's
 * `engine/assemble/citeproc.py:parenthetical_inner`, the same rule).
 */
export function parentheticalInner(rendered: string): string | null {
  if (rendered.length < 2 || !rendered.startsWith('(') || !rendered.endsWith(')')) return null;
  let depth = 0;
  for (let i = 0; i < rendered.length; i++) {
    const ch = rendered[i];
    depth += ch === '(' ? 1 : ch === ')' ? -1 : 0;
    if (depth === 0 && i < rendered.length - 1) return null;
  }
  return depth === 0 ? rendered.slice(1, -1) : null;
}

export function signatureKeys(signature: string): string[] {
  return signature.split('|').filter(Boolean);
}

/**
 * The bibliography entry a key cites: its KB source's item, else the source the last run recorded
 * for it, else the key itself (a web reference), else the API's placeholder for an unknown key.
 */
export function entryFor(
  key: string,
  citation: RagCitation | undefined,
  rendering: CitationRendering,
): BibliographyEntry | undefined {
  const candidates = [parseKbKey(key)?.sourceId, citation?.kbSourceId, key, `unresolved:${key}`];
  for (const id of candidates) {
    const entry = id ? rendering.entries.get(id) : undefined;
    if (entry) return entry;
  }
  return undefined;
}

export interface ClusterDisplay {
  label: string;
  /** The API rendered the cluster, or some key of it names a source or recorded passage. */
  resolved: boolean;
}

/**
 * How a cluster's chip reads: the style's in-text rendering (`(Vargo & Akaka, 2009, p. 3)`,
 * `[1]`); a cluster the API has not rendered yet (just typed) falls back to its sources' file names.
 */
export function describeCluster(
  signature: string,
  citationsById: ReadonlyMap<string, RagCitation>,
  sourceNames: SourceNames,
  rendering: CitationRendering,
): ClusterDisplay {
  const rendered = rendering.clusters[signature]?.text;
  if (rendered) return { label: rendered, resolved: true };
  const fallback = signatureKeys(signature).map((key) =>
    describeCitation(key, citationsById.get(key), sourceNames, rendering.language),
  );
  return {
    label: fallback.map((display) => display.label).join('; '),
    resolved: fallback.some((display) => display.resolved),
  };
}

export interface ClusterReference {
  /** The work's formatted entry in the project's style, when the API rendered it. */
  entry: BibliographyEntry | undefined;
  /** The work's name when there is no entry yet (file name or key). */
  fallback: string;
  /** Each place of the work the cluster cites: the locator and the passage the last run recorded. */
  passages: { key: string; locator: string | null; snippet: string | null }[];
}

/** The works a cluster cites, in its order, each with the passages it points at. */
export function clusterReferences(
  signature: string,
  citationsById: ReadonlyMap<string, RagCitation>,
  sourceNames: SourceNames,
  rendering: CitationRendering,
): ClusterReference[] {
  const out = new Map<string, ClusterReference>();
  for (const key of signatureKeys(signature)) {
    const citation = citationsById.get(key);
    const entry = entryFor(key, citation, rendering);
    const work = entry?.kbSourceId ?? parseKbKey(key)?.sourceId ?? citation?.kbSourceId ?? key;
    let reference = out.get(work);
    if (!reference) {
      const sourceId = parseKbKey(key)?.sourceId ?? citation?.kbSourceId;
      const name = (sourceId ? sourceNames.get(sourceId) : undefined) ?? citation?.sourceDoc;
      reference = { entry, fallback: name ?? key, passages: [] };
      out.set(work, reference);
    }
    reference.passages.push({
      key,
      locator: keyLocator(key, citation, rendering.language),
      snippet: citation?.sectionSnippet || null,
    });
  }
  return [...out.values()];
}

/**
 * The works the clusters cite, as bibliography entries in the style's order (the API's), first
 * occurrence only; keys with no entry yet are left out.
 */
export function entriesForClusters(
  signatures: Iterable<string>,
  citationsById: ReadonlyMap<string, RagCitation>,
  rendering: CitationRendering,
  order: readonly BibliographyEntry[],
): BibliographyEntry[] {
  const cited = new Set<string>();
  for (const signature of signatures) {
    for (const key of signatureKeys(signature)) {
      const entry = entryFor(key, citationsById.get(key), rendering);
      if (entry) cited.add(entry.kbSourceId);
    }
  }
  return order.filter((entry) => cited.has(entry.kbSourceId));
}

// Fenced blocks and inline code spans, as the engine skips them (`engine/assemble/citations.py:CODE_RE`).
const CODE = /```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]+`/g;

/** The signatures of the citation clusters a section's Markdown holds, in order. */
export function citationSignatures(markdown: string): string[] {
  // Code is blanked with a non-space character, so markers on either side never merge across it.
  const prose = markdown.replace(CODE, (code) => '\u0000'.repeat(code.length));
  return mergeAdjacent(prose, findCitations(prose)).map((match) => clusterSignature(match.keys));
}

/** How a cluster reads in running text, or null to leave its marker as it stands (nothing names it). */
export type ClusterLabeler = (signature: string) => string | null;

/**
 * `text` with each citation cluster written out the way the chips name it (`label`, by signature):
 * reviewer issues and their fixes quote the section's markers (`[kb_<source>_page_11_1]`), and are
 * shown as plain text. Code spans keep their markers, as for the engine.
 */
export function citationsAsLabels(text: string, label: ClusterLabeler): string {
  const prose = text.replace(CODE, (code) => '\u0000'.repeat(code.length));
  let out = '';
  let position = 0;
  for (const match of mergeAdjacent(prose, findCitations(prose))) {
    const named = label(clusterSignature(match.keys));
    if (named === null) continue;
    out += text.slice(position, match.index) + named;
    position = match.index + match.length;
  }
  return out + text.slice(position);
}

/**
 * The cluster's in-text form when the API rendered it in the project's style; else its sources'
 * names and pages in parentheses (a chip's border sets them apart, running text needs the
 * brackets); null while no key of it names a known source (a stale key, or the sources loading).
 */
export function clusterLabeler(
  sourceNames: SourceNames,
  rendering: CitationRendering,
  citationsById: ReadonlyMap<string, RagCitation> = new Map(),
): ClusterLabeler {
  return (signature) => {
    const rendered = rendering.clusters[signature]?.text;
    if (rendered) return rendered;
    const { label, resolved } = describeCluster(signature, citationsById, sourceNames, rendering);
    return resolved ? `(${label})` : null;
  };
}

/**
 * How the text around the cards names a citation cluster (`clusterLabeler`): provided by the
 * manuscript sheet for the margin and the Changes view, and by the review overview for its rows.
 * Without one, markers stay as they are.
 */
export const CitationLabelContext = createContext<ClusterLabeler>(() => null);

/** `citationsAsLabels` with the labels of the surrounding `CitationLabelContext`. */
export function useCitationLabels(): (text: string) => string {
  const label = useContext(CitationLabelContext);
  return useCallback((text: string) => citationsAsLabels(text, label), [label]);
}

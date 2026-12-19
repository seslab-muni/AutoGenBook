import { http, HttpResponse } from 'msw';

import type {
  BibliographyEntry,
  CitationStyle,
  CslItem,
  ProjectCitations,
  Source,
} from '@/api/types';
import { keyLocator, parseKbKey } from '@/features/editor/lib/citation-keys';
import { citationSignatures, signatureKeys } from '@/features/editor/lib/citation-rendering';
import { shortAuthors, issuedYear } from '@/features/sources/lib/csl';

import { db } from './db';
import { notFound, problemResponse } from './problem';

/** A few of the engine's styles (`engine/styles/`), enough for the picker. */
export const MOCK_CITATION_STYLES: CitationStyle[] = [
  { id: 'apa', title: 'APA 7th edition', format: 'author-date' },
  { id: 'harvard-cite-them-right', title: 'Harvard (Cite Them Right)', format: 'author-date' },
  { id: 'ieee', title: 'IEEE', format: 'numeric' },
  { id: 'iso690-numeric-cs', title: 'ISO 690 (numeric, Czech)', format: 'numeric' },
  { id: 'iso690-numeric-en', title: 'ISO 690 (numeric)', format: 'numeric' },
];

function defaultStyle(projectId: string): string {
  const row = db.projects.get(projectId);
  return row?.citationStyle ?? 'iso690-numeric-en';
}

/** As the engine: only a verified or confirmed record is cited; a suggestion cites the file name. */
function itemOf(source: Source): CslItem {
  const established = source.bibStatus === 'verified' || source.bibStatus === 'manual';
  return (
    (established ? source.bibRecord : null) ?? {
      id: source.kbSourceId,
      type: 'document',
      title: source.name,
    }
  );
}

function referenceMarkdown(item: CslItem): string {
  const names = (item.author ?? [])
    .map((name) => name.literal ?? [name.family, name.given].filter(Boolean).join(', '))
    .join(', ');
  const year = issuedYear(item);
  return [names, year ? `(${year})` : '', `*${item.title}*`, item['container-title'] ?? '']
    .filter(Boolean)
    .join('. ')
    .concat('.');
}

/**
 * A stand-in for the API's preview (`engine.assemble.citeproc.render_document` through pandoc):
 * every cluster of the project's sections in outline order, numbered by first citation in numeric
 * styles, `(Author, year, p. n)` in author-date ones.
 */
export function renderProjectCitations(projectId: string, styleId: string): ProjectCitations {
  const style = MOCK_CITATION_STYLES.find((option) => option.id === styleId)!;
  const sources = new Map(
    db.sourcesForProject(projectId).map((source) => [source.kbSourceId, source]),
  );
  const order: string[] = [];
  const clusters: ProjectCitations['clusters'] = {};
  const unresolved = new Map<string, string[]>();
  for (const node of db.outlineFlatForProject(projectId)) {
    for (const signature of citationSignatures(node.contentMarkdown)) {
      const parts: string[] = [];
      for (const key of signatureKeys(signature)) {
        const sourceId = parseKbKey(key)?.sourceId;
        const id = sourceId && sources.has(sourceId) ? sourceId : `unresolved:${key}`;
        if (!sources.has(sourceId ?? '')) {
          unresolved.set(key, [...(unresolved.get(key) ?? []), node.id]);
        }
        if (!order.includes(id)) order.push(id);
        const locator = keyLocator(key, undefined);
        if (style.format === 'numeric') {
          parts.push(String(order.indexOf(id) + 1));
        } else {
          const source = sources.get(id);
          const item = source ? itemOf(source) : null;
          const who = item ? shortAuthors(item.author) || item.title : key;
          const year = item ? issuedYear(item) : undefined;
          parts.push([who, year ?? 'n.d.', locator].filter(Boolean).join(', '));
        }
      }
      const text = style.format === 'numeric' ? `[${parts.join(', ')}]` : `(${parts.join('; ')})`;
      clusters[signature] ??= { markdown: text, text };
    }
  }
  const bibliography: BibliographyEntry[] = order.map((id, index) => {
    const source = sources.get(id);
    const markdown = source ? referenceMarkdown(itemOf(source)) : id.replace(/^unresolved:/, '');
    return {
      kbSourceId: id,
      sourceId: source?.id ?? null,
      label: style.format === 'numeric' ? `[${index + 1}]` : '',
      markdown,
      text: markdown.replace(/\*/g, ''),
      status: source?.bibStatus ?? null,
    };
  });
  if (style.format !== 'numeric') {
    bibliography.sort((a, b) => a.text.localeCompare(b.text));
  }
  return {
    style,
    language: db.projects.get(projectId)?.language ?? 'en',
    clusters,
    bibliography,
    unresolved: [...unresolved].map(([key, nodeIds]) => ({ key, nodeIds })),
  };
}

export const citationHandlers = [
  http.get('*/api/v1/citation-styles', () => HttpResponse.json(MOCK_CITATION_STYLES)),

  http.get('*/api/v1/projects/:projectId/citations', ({ params, request }) => {
    const projectId = params.projectId as string;
    const url = new URL(request.url);
    if (!db.projects.has(projectId)) return notFound('Project', url.pathname);
    const style = url.searchParams.get('style') ?? defaultStyle(projectId);
    if (!MOCK_CITATION_STYLES.some((option) => option.id === style)) {
      return problemResponse(
        422,
        'Unknown citation style',
        url.pathname,
        undefined,
        'unknown_citation_style',
      );
    }
    return HttpResponse.json(renderProjectCitations(projectId, style));
  }),
];

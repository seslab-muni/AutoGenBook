import { http, HttpResponse } from 'msw';

import type { BookProvenance, SectionProvenance } from '@/api/types';

import { db } from './db';

/**
 * Issue #384, as the API answers, simplified: every section with text was drafted by the system
 * (model `mock-model`), unless a test sets `db.provenance`.
 */
function sectionsOf(projectId: string): SectionProvenance[] {
  return [...db.outlineNodes.values()]
    .filter((n) => n.projectId === projectId && (n.contentMarkdown ?? '').trim())
    .map((n) => ({
      nodeId: n.id,
      number: n.sectionNumber ?? '',
      title: n.title,
      origin: 'system',
      drafts: [{ model: 'mock-model', reviewRounds: 0, revisedRounds: 0, sources: [] }],
      changedAfterDraft: false,
      editors: [],
      suggestions: [],
      commenters: [],
    }));
}

function bookOf(projectId: string): BookProvenance {
  if (db.provenance) return db.provenance;
  const sections = sectionsOf(projectId);
  return {
    sections,
    facts: {
      sections: sections.length,
      drafted: sections.length,
      revised: 0,
      edited: 0,
      byPeople: 0,
      byAssistant: 0,
      unknown: 0,
      suggestions: 0,
      runs: 1,
      web: false,
      models: ['mock-model'],
      editors: 0,
      commenters: 0,
    },
    language: 'en',
    statement: [
      '## How this text was prepared {.unnumbered}',
      `The system drafted ${sections.length} of the ${sections.length} sections.`,
      'The authors are responsible for the content of this text.',
    ],
    enabled: Boolean(db.projects.get(projectId)?.aiStatement),
  };
}

export const provenanceHandlers = [
  http.get('*/api/v1/projects/:projectId/provenance', ({ params }) =>
    HttpResponse.json({
      ...bookOf(params.projectId as string),
      enabled: Boolean(db.projects.get(params.projectId as string)?.aiStatement),
    }),
  ),
  http.get('*/api/v1/projects/:projectId/outline/:nodeId/provenance', ({ params }) => {
    const section = bookOf(params.projectId as string).sections.find(
      (s) => s.nodeId === params.nodeId,
    );
    return section ? HttpResponse.json(section) : new HttpResponse(null, { status: 204 });
  }),
];

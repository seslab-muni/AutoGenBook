import { http, HttpResponse } from 'msw';

import type { ChapterDigest, ChapterDigestUpdate, Glossary } from '@/api/types';

import { db } from './db';
import { problemResponse } from './problem';

/** Issue #449, as the API answers, simplified: a save is a person's text, the hash a counter. */
let saves = 0;
const collapseText = (text: string) => text.split(/\s+/).filter(Boolean).join(' ');

function digestsOf(projectId: string): ChapterDigest[] {
  const chapters = [...db.outlineNodes.values()]
    .filter((n) => n.projectId === projectId && !n.parentId)
    .sort((a, b) => a.orderIndex - b.orderIndex);
  return chapters.flatMap((c) => {
    const digest = db.digests.get(c.id);
    return digest ? [digest] : [];
  });
}

export const digestHandlers = [
  http.get('*/api/v1/projects/:projectId/digests', ({ params }) =>
    HttpResponse.json({ items: digestsOf(params.projectId as string) }),
  ),
  http.put('*/api/v1/projects/:projectId/digests/:nodeId', async ({ params, request }) => {
    const body = (await request.json()) as ChapterDigestUpdate;
    const nodeId = params.nodeId as string;
    const current = db.digests.get(nodeId);
    const path = new URL(request.url).pathname;
    if ((current?.contentHash ?? '') !== body.expectedContentHash) {
      return problemResponse(409, 'Conflict', path, 'the summary changed', 'content_conflict', {
        currentContentHash: current?.contentHash ?? '',
      });
    }
    if (db.digestSaveFailure) {
      const failure = db.digestSaveFailure;
      db.digestSaveFailure = null;
      return problemResponse(failure, 'Validation Failed', path, 'the summary is too long');
    }
    const same =
      current &&
      current.summary === body.summary.trim() &&
      JSON.stringify(current.terms.map((t) => [t.term, t.definition, t.nodeId ?? null])) ===
        JSON.stringify(
          body.terms.map((t) => [
            collapseText(t.term),
            collapseText(t.definition),
            t.nodeId ?? null,
          ]),
        );
    if (same) return HttpResponse.json(current);
    saves += 1;
    // As the server stores it: the summary trimmed, terms with whitespace collapsed.
    const collapse = (text: string) => text.split(/\s+/).filter(Boolean).join(' ');
    const saved: ChapterDigest = {
      nodeId,
      summary: body.summary.trim(),
      terms: body.terms.map((t) => ({
        term: collapse(t.term),
        definition: collapse(t.definition),
        nodeId: t.nodeId ?? null,
        support: '',
      })),
      origin: 'person',
      drafted: current?.drafted ?? false,
      stale: false,
      editedBy: 'Mock User',
      editedAt: new Date().toISOString(),
      checks: { stats: {} },
      contentHash: `hash-${saves}`,
      updatedAt: new Date().toISOString(),
    };
    db.digests.set(nodeId, saved);
    return HttpResponse.json(saved);
  }),
  http.get('*/api/v1/projects/:projectId/digests/:nodeId/versions', ({ params }) => {
    const digest = db.digests.get(params.nodeId as string);
    return HttpResponse.json({
      items: digest
        ? [
            {
              id: 'v1',
              kind: digest.origin === 'person' ? 'edit' : 'run',
              origin: digest.origin,
              summary: digest.summary,
              terms: digest.terms,
              author: digest.editedBy ?? null,
              createdAt: digest.updatedAt,
              updatedAt: digest.updatedAt,
            },
          ]
        : [],
    });
  }),
  http.get('*/api/v1/projects/:projectId/glossary', ({ params }) => {
    const entries = new Map<string, Glossary['entries'][number]>();
    for (const digest of digestsOf(params.projectId as string)) {
      for (const term of digest.terms) {
        const key = term.term.toLowerCase();
        const entry = entries.get(key) ?? { term: term.term, senses: [], conflict: false };
        let sense = entry.senses.find((s) => s.definition === term.definition);
        if (!sense) {
          sense = { definition: term.definition, sections: [], chapterIds: [] };
          entry.senses.push(sense);
        }
        if (term.nodeId) sense.sections.push({ nodeId: term.nodeId, chapterId: digest.nodeId });
        if (!sense.chapterIds.includes(digest.nodeId)) sense.chapterIds.push(digest.nodeId);
        entry.conflict = entry.senses.length > 1;
        entries.set(key, entry);
      }
    }
    const glossary: Glossary = {
      language: 'en',
      entries: [...entries.values()].sort((a, b) => a.term.localeCompare(b.term)),
    };
    return HttpResponse.json(glossary);
  }),
];

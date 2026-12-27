import { http, HttpResponse } from 'msw';

import type { AltTextUpdate, PlacedFigure } from '@/api/types';

import { db } from './db';
import { problemResponse } from './problem';

/** Issue #459, as the API answers, simplified. */
const PLACEMENT = /!\[((?:[^[\]\n]|\[[^[\]\n]*\])*)\]\(fig:([A-Za-z0-9_]+)\)/g;
const REFERENCE = /(?<![!\w])\[fig:([A-Za-z0-9_]+)\](?!\()/g;

function referringSentence(text: string, key: string): string {
  const paragraph = text.split(/\n\s*\n/).find((p) => p.includes(`[fig:${key}]`)) ?? '';
  const sentence =
    paragraph.split(/(?<=[.!?])\s+/).find((s) => s.includes(`[fig:${key}]`)) ?? paragraph;
  return sentence.replace(REFERENCE, '(▣)').replace(/\s+/g, ' ').trim();
}

export function placedFigures(projectId: string): PlacedFigure[] {
  const flat = db.outlineFlatForProject(projectId);
  const parents = new Set(flat.map((n) => n.parentId).filter(Boolean));
  const seen = new Set<string>();
  const out: PlacedFigure[] = [];
  for (const node of flat) {
    if (parents.has(node.id)) continue;
    const text = node.contentMarkdown ?? '';
    for (const match of text.matchAll(PLACEMENT)) {
      const key = match[2]!;
      if (seen.has(key)) continue;
      seen.add(key);
      const figure = [...db.figures.values()].find(
        (f) => f.projectId === projectId && f.key === key,
      );
      if (!figure || figure.excluded) continue;
      out.push({
        key,
        figureId: figure.id,
        sourceId: figure.sourceId,
        nodeId: node.id,
        sectionNumber: node.sectionNumber,
        sectionTitle: node.title,
        caption: match[1]?.trim() || figure.caption || '',
        sentence: referringSentence(text, key),
        isTable: (figure.table ?? []).length > 0,
        altText: figure.altText ?? null,
        altState: (figure.altState ?? 'none') as PlacedFigure['altState'],
        altDrafted: db.altDrafted.get(key) ?? false,
        altAt: null,
      });
    }
  }
  return out;
}

export function setAlt(
  projectId: string,
  key: string,
  altText: string | null,
  altState: PlacedFigure['altState'],
  drafted: boolean,
): void {
  for (const [id, figure] of db.figures) {
    if (figure.projectId === projectId && figure.key === key) {
      db.figures.set(id, { ...figure, altText, altState });
    }
  }
  db.altDrafted.set(key, drafted);
}

export const altTextHandlers = [
  http.get('*/api/v1/projects/:projectId/figures/placed', ({ params }) => {
    const items = placedFigures(params.projectId as string);
    return HttpResponse.json({
      items,
      unconfirmed: items.filter((f) => !f.isTable && f.altState !== 'confirmed').length,
    });
  }),
  http.put('*/api/v1/projects/:projectId/figures/:key/alt', async ({ params, request }) => {
    const projectId = params.projectId as string;
    const key = params.key as string;
    const body = (await request.json()) as AltTextUpdate;
    const current = placedFigures(projectId).find((f) => f.key === key);
    if (!current) {
      return problemResponse(404, 'Not Found', new URL(request.url).pathname, `figure ${key}`);
    }
    if (db.altSaveFailure) {
      const status = db.altSaveFailure;
      db.altSaveFailure = null;
      return problemResponse(status, 'Server Error', new URL(request.url).pathname, 'try again');
    }
    const text = (body.altText ?? current.altText ?? '').split(/\s+/).filter(Boolean).join(' ');
    if (text.length > 600) {
      return problemResponse(422, 'Validation Failed', new URL(request.url).pathname, 'too long');
    }
    if (!text) setAlt(projectId, key, null, 'none', false);
    else {
      const changed = text !== (current.altText ?? '');
      setAlt(
        projectId,
        key,
        text,
        body.confirmed || changed ? 'confirmed' : current.altState,
        current.altDrafted && Boolean(current.altText),
      );
    }
    return HttpResponse.json(placedFigures(projectId).find((f) => f.key === key));
  }),
];

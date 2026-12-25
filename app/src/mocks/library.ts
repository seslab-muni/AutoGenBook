import { http, HttpResponse } from 'msw';

import type { LibraryDecision } from '@/api/types';

import { db } from './db';
import { problemResponse } from './problem';

/**
 * Issue #375, as the API answers. The mock does not read files: `db.libraryPreview` is what a
 * preview returns (a test sets it), and an import records its decisions in
 * `db.libraryImports` and lists the "no file yet" ones in `db.libraryEntries`.
 */
export const libraryHandlers = [
  http.get('*/api/v1/projects/:projectId/library', () =>
    HttpResponse.json({ items: db.libraryEntries }),
  ),
  http.post('*/api/v1/projects/:projectId/library/preview', ({ request }) => {
    if (!db.libraryPreview) {
      return problemResponse(
        422,
        'Unprocessable',
        new URL(request.url).pathname,
        'the file could not be read as a reference library: not a BibTeX, CSL-JSON or RIS export',
        'library_unreadable',
      );
    }
    return HttpResponse.json(db.libraryPreview);
  }),
  http.post('*/api/v1/projects/:projectId/library/import', async ({ request }) => {
    const body = (await request.json()) as { decisions: LibraryDecision[] };
    db.libraryImports.push(body.decisions);
    const listed = body.decisions.filter((d) => !d.sourceId);
    for (const decision of listed) {
      const entry = db.libraryPreview?.entries.find((e) => e.index === decision.index);
      if (entry) {
        db.libraryEntries.push({
          id: crypto.randomUUID(),
          record: entry.record,
          createdAt: db.now(),
        });
      }
    }
    return HttpResponse.json({
      updated: body.decisions.length - listed.length,
      listed: listed.length,
      alreadyListed: 0,
    });
  }),
  http.delete('*/api/v1/projects/:projectId/library/:entryId', ({ params }) => {
    db.libraryEntries = db.libraryEntries.filter((e) => e.id !== params.entryId);
    return new HttpResponse(null, { status: 204 });
  }),
];

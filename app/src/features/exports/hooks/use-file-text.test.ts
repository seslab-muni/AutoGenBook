import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';

import { ApiError } from '@/api/client';
import { createQueryClient } from '@/app/query-client';
import { server } from '@/mocks/server';
import { renderWithQueryClient, waitFor } from '@/test/query-test-utils';

import { useFileText } from './use-file-text';

describe('useFileText', () => {
  it('reads a file the store holds', async () => {
    server.use(
      http.get('*/api/v1/files/:fileId/content', () => HttpResponse.text('# Book\n\nText.')),
    );
    const { result } = renderWithQueryClient(() => useFileText('file-1', { maxBytes: 6 }), {
      queryClient: createQueryClient(),
    });
    await waitFor(() => expect(result.current.data).toBe('# Book'));
  });

  it('stays an inline error, with the app defaults, when the file is gone (404)', async () => {
    let reads = 0;
    server.use(
      http.get('*/api/v1/files/:fileId/content', () => {
        reads += 1;
        return new HttpResponse(null, { status: 404 });
      }),
    );
    // The app's own client: with its default `throwOnError` a thrown query would make this render
    // throw (in the app: the route's error view in place of the studio or the run page).
    const { result } = renderWithQueryClient(() => useFileText('file-gone'), {
      queryClient: createQueryClient(),
    });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.error).toBeInstanceOf(ApiError);
    expect((result.current.error as ApiError).status).toBe(404);
    // A 4xx is not retried.
    expect(reads).toBe(1);
  });

  it('stays an inline error for a server failure too', async () => {
    server.use(
      http.get('*/api/v1/files/:fileId/content', () => new HttpResponse(null, { status: 503 })),
    );
    const queryClient = createQueryClient();
    queryClient.setDefaultOptions({
      queries: { ...queryClient.getDefaultOptions().queries, retry: false },
    });
    const { result } = renderWithQueryClient(() => useFileText('file-down'), { queryClient });
    await waitFor(() => expect(result.current.isError).toBe(true));
  });
});

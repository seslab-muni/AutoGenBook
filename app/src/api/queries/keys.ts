/**
 * Hierarchical query keys so `invalidateQueries({ queryKey: projectKeys.detail(id) })`
 * cascades to every nested query (sources, outline, runs) for that project.
 */
export const projectKeys = {
  all: ['projects'] as const,
  lists: () => [...projectKeys.all, 'list'] as const,
  list: (params?: { limit?: number; offset?: number }) =>
    [...projectKeys.lists(), params ?? {}] as const,
  details: () => [...projectKeys.all, 'detail'] as const,
  detail: (projectId: string) => [...projectKeys.details(), projectId] as const,
  sources: (projectId: string) => [...projectKeys.detail(projectId), 'sources'] as const,
  /** How the book's text came to be (issue #384): its record and statement. */
  provenance: (projectId: string) => [...projectKeys.detail(projectId), 'provenance'] as const,
  /** Imported library entries no source is yet (issue #375). */
  library: (projectId: string) => [...projectKeys.detail(projectId), 'library'] as const,
  /** Who is in the project (issue #341). */
  members: (projectId: string) => [...projectKeys.detail(projectId), 'members'] as const,
  /** The project's pending invite links (issue #348), the owner's view. */
  invites: (projectId: string) => [...projectKeys.detail(projectId), 'invites'] as const,
  /** The project's citations rendered in a style (`citations.preview`), every style. */
  citations: (projectId: string) => [...projectKeys.detail(projectId), 'citations'] as const,
  source: (projectId: string, sourceId: string) =>
    [...projectKeys.sources(projectId), sourceId] as const,
  /** Every figure query of a project: the kept-figure pages and each source's figure list. */
  figures: (projectId: string) => [...projectKeys.detail(projectId), 'figures'] as const,
  sourceFigures: (projectId: string, sourceId: string) =>
    [...projectKeys.figures(projectId), 'source', sourceId] as const,
  outline: (projectId: string) => [...projectKeys.detail(projectId), 'outline'] as const,
  outlineList: (projectId: string, format: 'flat' | 'tree') =>
    [...projectKeys.outline(projectId), format] as const,
  outlineNode: (projectId: string, nodeId: string) =>
    [...projectKeys.outline(projectId), 'node', nodeId] as const,
  comments: (projectId: string) => [...projectKeys.detail(projectId), 'comments'] as const,
  nodeComments: (projectId: string, nodeId: string) =>
    [...projectKeys.comments(projectId), 'node', nodeId] as const,
  runs: (projectId: string) => [...projectKeys.detail(projectId), 'runs'] as const,
  /** The book-wide review overview (`GET .../review`): moves with the review cards. */
  review: (projectId: string) => [...projectKeys.comments(projectId), 'review'] as const,
  /** Server-side searches in the book's text (`search.book`), every query. */
  search: (projectId: string) => [...projectKeys.detail(projectId), 'search'] as const,
  /** A section's revision rounds (`GET .../review-rounds`): their cards' states move with the cards. */
  reviewRounds: (projectId: string, nodeId: string) =>
    [...projectKeys.review(projectId), 'rounds', nodeId] as const,
};

export const runKeys = {
  all: ['runs'] as const,
  detail: (runId: string) => [...runKeys.all, runId] as const,
  events: (runId: string) => [...runKeys.detail(runId), 'events'] as const,
  artifacts: (runId: string) => [...runKeys.detail(runId), 'artifacts'] as const,
  artifactsSummary: (runId: string) => [...runKeys.detail(runId), 'artifacts', 'summary'] as const,
  /**
   * `useRunStream`'s live, deduped, seq-ordered accumulation of everything
   * seen over a run's SSE stream — distinct from `runs.events(runId, params)`
   * (a one-shot paged `GET .../events` fetch keyed by `[...events(runId),
   * params]`) so the two caches never collide.
   */
  liveEvents: (runId: string) => [...runKeys.detail(runId), 'liveEvents'] as const,
  /** Node/cli keys `useRunStream` has seen a `section` event for, this run — drives per-node "still generating" spinners. */
  sectionNodeIds: (runId: string) => [...runKeys.detail(runId), 'sectionNodeIds'] as const,
};

export const fileKeys = {
  all: ['files'] as const,
  list: (params?: { limit?: number; offset?: number }) =>
    [...fileKeys.all, 'list', params ?? {}] as const,
  detail: (fileId: string) => [...fileKeys.all, fileId] as const,
};

export const authKeys = {
  all: ['auth'] as const,
  me: () => [...authKeys.all, 'me'] as const,
};

/** The administrators' accounts screen (issue #348). */
export const accountKeys = {
  all: ['accounts'] as const,
  list: () => [...accountKeys.all, 'list'] as const,
  /** Issue #355: requests for an account from the public page. */
  accessRequests: () => [...accountKeys.all, 'access-requests'] as const,
};

/** The signed-in person's in-app notifications (issue #383). */
export const notificationKeys = {
  all: ['notifications'] as const,
  unread: () => [...notificationKeys.all, 'unread'] as const,
  list: () => [...notificationKeys.all, 'list'] as const,
};

export const systemKeys = {
  all: ['system'] as const,
  models: () => [...systemKeys.all, 'models'] as const,
};

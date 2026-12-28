import { delay, http, HttpResponse, sse } from 'msw';

import { resolveAnchor } from '@/features/editor/lib/anchors';
import { citationStatuses } from '@/features/editor/lib/citation-evidence';
import { applyPlacement } from '@/features/outline/commands';
import { assignPositions } from '@/features/outline/model';
import { sha256Hex } from '@/lib/content-hash';
import { claimNextQueued, driveFakeRun, scheduleFakeRunStep } from './fakeRun';
import { applyHunksTo, fakeRevise } from './fakeRevise';
import { OWNER_ACCESS, db, mockRevisionConfig, stripProjectId, type ProjectRow } from './db';
import { fakeKbSourceId } from './kb-source-id';
import { DEFAULT_MOCK_LLM_MODEL, MOCK_MODELS, MOCK_USER, MOCK_USER_PASSWORD } from './fixtures';
import { citationHandlers } from './citations';
import { accountHandlers } from './accounts';
import { notificationHandlers } from './notifications';
import { libraryHandlers } from './library';
import { provenanceHandlers } from './provenance';
import { altTextHandlers, placedFigures } from './alt-texts';
import { digestHandlers } from './digests';
import { memberHandlers } from './members';
import { notFound, problemResponse } from './problem';
import type {
  OutlineDraftNode,
  BibliographyConfirm,
  BibliographyLookup,
  Comment,
  CommentCreate,
  CslItem,
  ExportRequest,
  FileDto,
  HealthStatus,
  LoginRequest,
  ModelList,
  OutlineNode,
  OutlineNodeCreate,
  OutlineNodeTree,
  OutlineNodeUpdate,
  OutlineTreeReplace,
  OutlineTreeReplaceNode,
  Page,
  Problem,
  ProjectCreate,
  ProjectUpdate,
  ReadyStatus,
  SectionVersionDetail,
  RegenerateRequest,
  RevisionCreate,
  Run,
  RunEvent,
  RunEventPage,
  RunOptionsIn,
  Source,
  SourceCreate,
  SourceJob,
  SourceType,
  SourceFigure,
  SourceFigureUpdate,
  SourceUpdate,
  SuggestionAccept,
  SuggestionProgress,
  SuggestionTerminal,
} from '@/api/types';

function paginate<T>(items: T[], url: URL): Page<T> {
  const limit = Math.min(Math.max(Number(url.searchParams.get('limit') ?? 50), 1), 200);
  const offset = Math.max(Number(url.searchParams.get('offset') ?? 0), 0);
  return { items: items.slice(offset, offset + limit), total: items.length, limit, offset };
}

/** `Settings.max_queued_runs_per_project`'s mock-side default (`api/core/settings.py`). */
const MAX_QUEUED_RUNS_PER_PROJECT = 5;

/** Every queued-or-running run for `projectId`, oldest first — `db.runs` (a `Map`) iterates in
 * insertion/creation order, which tracks `queuedAt` closely enough for the mock's own ordering
 * to never need a timestamp comparison (and the ties one risks under fast, synchronous test
 * `POST`s). Mirrors `RunRepository.list_active_for_project`. */
function laneRunsFor(projectId: string): Run[] {
  return [...db.runs.values()].filter(
    (run) => run.projectId === projectId && (run.status === 'queued' || run.status === 'running'),
  );
}

/** Mirrors `queue_admission_blocker` (`api/application/runs.py`, issue #134) so the mock's
 * admission rules can't drift from the real API's — the 409 reason a new run should be refused
 * given its project's current lane, or `null` if admission is allowed. `blockedByFullRun`: `true`
 * for `regenerate`/`export`/`retry` (relative to a fixed base work dir/`project.lastRunId` a
 * later `full` run would rewrite out from under them), `false` for `create`'s own `full` run
 * (always reads the project/outline fresh when it starts, so it's never blocked by the lane,
 * only the cap). */
function queueAdmissionBlocker(blockedByFullRun: boolean, lane: Run[]): string | null {
  if (blockedByFullRun && lane.some((run) => run.kind === 'full')) {
    return 'a full run is queued or running for this project; wait for it to finish or cancel it';
  }
  const queuedCount = lane.filter((run) => run.status === 'queued').length;
  if (queuedCount >= MAX_QUEUED_RUNS_PER_PROJECT) {
    return `project's run queue is full (${MAX_QUEUED_RUNS_PER_PROJECT} queued); wait for one to start or cancel one`;
  }
  return null;
}

/** 1-based position of `run` among its project's other `queued` runs, or `null` once it's
 * running/terminal — computed on read rather than stored, mirroring `RunRepository.queue_position`.
 * Every handler that returns a `Run` to the client goes through this. */
function withQueuePosition(run: Run): Run {
  if (run.status !== 'queued') return { ...run, queuePosition: null };
  const queuedIds = [...db.runs.values()]
    .filter((other) => other.projectId === run.projectId && other.status === 'queued')
    .map((other) => other.id);
  const position = queuedIds.indexOf(run.id);
  return { ...run, queuePosition: position === -1 ? null : position + 1 };
}

const EXTENSION_KB_ELIGIBLE = new Set([
  'pdf',
  'docx',
  'pptx',
  'md',
  'txt',
  'png',
  'jpg',
  'jpeg',
  'webp',
  'gif',
]);
const EXTENSION_SOURCE_TYPE: Record<string, SourceType> = {
  pdf: 'pdf',
  docx: 'doc',
  pptx: 'ppt',
  md: 'md',
  txt: 'txt',
  png: 'image',
  jpg: 'image',
  jpeg: 'image',
  webp: 'image',
  gif: 'image',
};

function extensionOf(filename: string): string {
  return filename.slice(filename.lastIndexOf('.') + 1).toLowerCase();
}

// ---------------------------------------------------------------------------
// system
// ---------------------------------------------------------------------------

const systemHandlers = [
  http.get('*/api/v1/health', () => HttpResponse.json({ status: 'ok' } satisfies HealthStatus)),
  http.get('*/api/v1/ready', () => HttpResponse.json({ status: 'ready' } satisfies ReadyStatus)),
  http.get('*/api/v1/system/models', () =>
    HttpResponse.json({ items: MOCK_MODELS, warning: null } satisfies ModelList),
  ),
];

// ---------------------------------------------------------------------------
// auth
// ---------------------------------------------------------------------------

/**
 * Mirrors `queue_admission_blocker`'s `llm_key_missing` rule: under policy `required` every
 * endpoint that calls a model (a run of any kind, a revision, a proofread) answers 409
 * `llm_key_required` for a user without a stored key.
 */
function llmKeyRequiredProblem(request: Request) {
  if (db.llmKeyPolicy !== 'required' || db.llmKey) return null;
  return problemResponse(
    409,
    'Conflict',
    new URL(request.url).pathname,
    'This needs your own LLM API key. Add it in your account settings.',
    'llm_key_required',
  );
}

/**
 * MSW doesn't enforce the real httpOnly-cookie mechanism, so — like every other mock handler —
 * these default to "signed in as `MOCK_USER`" rather than actually tracking a session; a test
 * exercising logged-out behavior (`require-auth`, the 401 response middleware) overrides
 * `GET /auth/me` with `server.use(...)` to return a 401 instead.
 */
const authHandlers = [
  http.post('*/api/v1/auth/login', async ({ request }) => {
    const body = (await request.json()) as LoginRequest;
    if (body.email === MOCK_USER.email && body.password === MOCK_USER_PASSWORD) {
      return HttpResponse.json(MOCK_USER);
    }
    return problemResponse(401, 'Invalid email or password', new URL(request.url).pathname);
  }),

  http.get('*/api/v1/auth/me', () =>
    HttpResponse.json({
      ...MOCK_USER,
      llmKeyConfigurable: db.llmKeyConfigurable,
      llmKeyPolicy: db.llmKeyPolicy,
      llmKey: db.llmKey,
      isAdmin: db.isAdmin,
    }),
  ),

  // Per-user LLM key. Mirrors the real API: 409 `llm_key_disabled` when the deployment has no
  // encryption key, 422 for a blank key, and the response only ever carries the last four chars.
  http.put('*/api/v1/auth/me/llm-key', async ({ request }) => {
    const instance = new URL(request.url).pathname;
    if (!db.llmKeyConfigurable) {
      return problemResponse(
        409,
        'Conflict',
        instance,
        'per-user LLM keys are not enabled on this deployment (LLM_KEY_ENCRYPTION_KEY is not set)',
        'llm_key_disabled',
      );
    }
    const body = (await request.json()) as { apiKey: string };
    const key = body.apiKey.trim();
    if (!key) {
      return problemResponse(
        422,
        'Validation Failed',
        instance,
        'apiKey must not be empty or blank',
      );
    }
    if (key.length > 512) {
      return problemResponse(
        422,
        'Validation Failed',
        instance,
        'apiKey must be at most 512 characters',
      );
    }
    db.llmKey = { last4: key.slice(-4), updatedAt: db.now() };
    return HttpResponse.json({
      ...MOCK_USER,
      llmKeyConfigurable: db.llmKeyConfigurable,
      llmKeyPolicy: db.llmKeyPolicy,
      llmKey: db.llmKey,
    });
  }),

  http.delete('*/api/v1/auth/me/llm-key', () => {
    db.llmKey = null;
    return new HttpResponse(null, { status: 204 });
  }),

  http.post('*/api/v1/auth/logout', () => new HttpResponse(null, { status: 204 })),
];

// ---------------------------------------------------------------------------
// files
// ---------------------------------------------------------------------------

const fileHandlers = [
  http.get('*/api/v1/files', ({ request }) => {
    const url = new URL(request.url);
    return HttpResponse.json(paginate([...db.files.values()], url));
  }),

  http.post('*/api/v1/files', async ({ request }) => {
    const formData = await request.formData();
    const file = formData.get('file');
    if (!(file instanceof File)) {
      return problemResponse(422, 'Missing "file" field', new URL(request.url).pathname);
    }
    const ext = extensionOf(file.name);
    const id = db.nextId();
    const dto: FileDto = {
      id,
      filename: file.name,
      contentType: file.type || 'application/octet-stream',
      sizeBytes: file.size,
      sha256: id,
      kind: 'upload',
      kbEligible: EXTENSION_KB_ELIGIBLE.has(ext),
      createdAt: db.now(),
    };
    db.files.set(id, dto);
    return HttpResponse.json(dto, { status: 201 });
  }),

  http.get('*/api/v1/files/:fileId', ({ params, request }) => {
    const file = db.files.get(params.fileId as string);
    if (!file) return notFound('File', new URL(request.url).pathname);
    return HttpResponse.json(file);
  }),

  http.delete('*/api/v1/files/:fileId', ({ params, request }) => {
    const fileId = params.fileId as string;
    const file = db.files.get(fileId);
    if (!file) return notFound('File', new URL(request.url).pathname);
    const referenced =
      [...db.sources.values()].some((source) => source.fileId === fileId) ||
      [...db.runArtifacts.values()].some((artifacts) =>
        artifacts.some((artifact) => artifact.fileId === fileId),
      );
    if (referenced) {
      return problemResponse(409, 'File is still referenced', new URL(request.url).pathname);
    }
    db.files.delete(fileId);
    return new HttpResponse(null, { status: 204 });
  }),

  http.get('*/api/v1/files/:fileId/content', ({ params, request }) => {
    const file = db.files.get(params.fileId as string);
    if (!file) return notFound('File', new URL(request.url).pathname);
    const body = new TextEncoder().encode(`Mock content for ${file.filename}`);
    return new HttpResponse(body, {
      headers: {
        'Content-Type': file.contentType,
        'Content-Disposition': `attachment; filename="${file.filename}"`,
        'Content-Length': String(body.byteLength),
        ETag: `"${file.sha256}"`,
      },
    });
  }),
];

// ---------------------------------------------------------------------------
// projects
// ---------------------------------------------------------------------------

function createProjectRow(body: ProjectCreate): ProjectRow {
  const id = db.nextId();
  const now = db.now();
  return {
    id,
    // MSW doesn't enforce the real auth mechanism, so every project created through the mock
    // API is attributed to `MOCK_USER` — the same "always signed in" assumption every other
    // handler makes.
    ownerId: MOCK_USER.id,
    ownerName: MOCK_USER.displayName,
    title: body.title,
    subtitle: body.subtitle ?? '',
    authors: body.authors?.length ? body.authors : [MOCK_USER.displayName],
    topic: body.topic,
    // A stand-in for the API's default: the user's last project's language, else a crude detection.
    language:
      body.language ??
      [...db.projects.values()].at(-1)?.language ??
      (/[ěščřžýáíéůú]/i.test(`${body.title} ${body.topic}`) ? 'cs' : 'en'),
    targetAudience: body.targetAudience ?? 'graduate',
    totalPagesBudget: body.totalPagesBudget ?? 15,
    equationFrequencyLevel: body.equationFrequencyLevel ?? 4,
    doConsiderOutline: body.doConsiderOutline ?? true,
    doConsiderPreviousSections: body.doConsiderPreviousSections ?? true,
    outputFormat: body.outputFormat ?? 'markdown',
    maxOutlineLevels: body.maxOutlineLevels ?? 3,
    additionalRequirements: body.additionalRequirements ?? null,
    llmModel: body.llmModel ?? DEFAULT_MOCK_LLM_MODEL,
    extendedReviews: body.extendedReviews ?? false,
    chapterDigests: body.chapterDigests ?? true,
    aiStatement: body.aiStatement ?? false,
    lastRunId: null,
    createdAt: now,
    updatedAt: now,
    ...OWNER_ACCESS,
  };
}

function insertOutlineTree(
  nodes: OutlineTreeReplace,
  projectId: string,
  parentId: string | null,
  depth: number,
  numberPrefix: string,
  cliPrefix: string,
  maxOutlineLevels: number,
): { error?: string } {
  if (depth > maxOutlineLevels) {
    return { error: `Outline depth exceeds maxOutlineLevels (${maxOutlineLevels})` };
  }
  for (const [index, node] of nodes.entries()) {
    const id = db.nextId();
    const sectionNumber = numberPrefix ? `${numberPrefix}.${index + 1}` : `${index + 1}`;
    const cliKey = cliPrefix ? `${cliPrefix}-${index + 1}` : `${index + 1}`;
    const now = db.now();
    const row: OutlineNode & { projectId: string } = {
      projectId,
      id,
      parentId,
      orderIndex: index,
      cliKey,
      title: node.title,
      summary: node.summary ?? '',
      level: depth,
      sectionNumber,
      status: 'not_started',
      targetPages: node.targetPages ?? 1,
      wordBudget: Math.round((node.targetPages ?? 1) * 350),
      actualWords: 0,
      equationDensityLevel: node.equationDensityLevel ?? 3,
      mathLevel: node.mathLevel ?? 'rigorous',
      subPrompt: node.subPrompt ?? null,
      contentMarkdown: '',
      contentLatex: '',
      ragCitations: [],
      reviewerScore: null,
      reviewerNotes: null,
      contentLocked: false,
      sourceScope: 'inherit',
      sourceIds: [],
      createdAt: now,
      updatedAt: now,
    };
    db.outlineNodes.set(id, row);
    if (node.children?.length) {
      const result = insertOutlineTree(
        node.children,
        projectId,
        id,
        depth + 1,
        sectionNumber,
        cliKey,
        maxOutlineLevels,
      );
      if (result.error) return result;
    }
  }
  return {};
}

/**
 * Mirrors `OutlineService.update`'s source-scope rules (issue #138): `inherit`/`all` clear
 * `sourceIds` (non-empty ids alongside them is a 422), `selected` needs at least one id of a live
 * source of the node's project (de-duplicated), and `sourceIds` sent alone implies `selected`.
 * Returns the node's (possibly unchanged) scope fields, or an error title for a 422.
 */
/** Mirrors `OutlineService._normalize_content_lock` (issue #113). */
function normalizeContentLock(
  node: OutlineNode & { projectId: string },
  body: OutlineNodeUpdate,
): { contentLocked: boolean } | { status: 409 | 422; error: string } {
  const content = body.contentMarkdown ?? node.contentMarkdown;
  const wantsLock = body.contentLocked ?? node.contentLocked;
  if (!wantsLock) return { contentLocked: false };
  if (content.trim().length === 0) {
    if (body.contentLocked != null) {
      return {
        status: 422,
        error: 'contentLocked requires the node to have content; write the section first',
      };
    }
    return { contentLocked: false };
  }
  if (
    body.contentLocked != null &&
    [...db.outlineNodes.values()].some((other) => other.parentId === node.id)
  ) {
    return {
      status: 409,
      error: `outline node ${node.id} has child sections; only a leaf's content can be locked`,
    };
  }
  return { contentLocked: true };
}

function normalizeSourceScope(
  node: OutlineNode & { projectId: string },
  body: OutlineNodeUpdate,
): Pick<OutlineNode, 'sourceScope' | 'sourceIds'> | { error: string } {
  const ids = body.sourceIds ?? undefined;
  const scope = body.sourceScope ?? (ids !== undefined ? 'selected' : undefined);
  if (scope === undefined) return { sourceScope: node.sourceScope, sourceIds: node.sourceIds };
  if (scope !== 'selected') {
    if (ids?.length) return { error: `sourceIds must be empty when sourceScope is "${scope}"` };
    return { sourceScope: scope, sourceIds: [] };
  }
  const unique = [...new Set(ids ?? [])];
  if (unique.length === 0) return { error: 'sourceScope "selected" needs at least one source' };
  const unknown = unique.filter((id) => db.sources.get(id)?.projectId !== node.projectId);
  if (unknown.length)
    return { error: `Unknown source ids for this project: ${unknown.join(', ')}` };
  return { sourceScope: 'selected', sourceIds: unique };
}

/** Detaching a source prunes it from every node's `sourceIds`; a node left empty falls back to `inherit`. */
function pruneSourceFromOutline(projectId: string, sourceId: string): void {
  for (const node of db.outlineNodes.values()) {
    if (node.projectId !== projectId || !node.sourceIds.includes(sourceId)) continue;
    const sourceIds = node.sourceIds.filter((id) => id !== sourceId);
    db.outlineNodes.set(node.id, {
      ...node,
      sourceIds,
      sourceScope: sourceIds.length > 0 ? node.sourceScope : 'inherit',
    });
  }
}

function deleteOutlineSubtree(nodeId: string): void {
  const children = [...db.outlineNodes.values()].filter((node) => node.parentId === nodeId);
  for (const child of children) {
    deleteOutlineSubtree(child.id);
  }
  const node = db.outlineNodes.get(nodeId);
  if (node) db.deletedOutlineNodes.set(nodeId, node);
  db.outlineNodes.delete(nodeId);
}

/** Recomputes `level`/`sectionNumber`/`cliKey` of a project's rows from `parentId`/`orderIndex`. */
function renumberOutline(projectId: string): void {
  const rows = [...db.outlineNodes.values()].filter((node) => node.projectId === projectId);
  for (const node of assignPositions(rows)) {
    db.outlineNodes.set(node.id, { ...node, projectId });
  }
}

/** `PUT /outline` (issue #185): keep or revive nodes by id, create the rest, soft-delete the others. */
function reconcileOutline(
  body: OutlineTreeReplace,
  projectId: string,
  maxOutlineLevels: number,
  equationDensityLevel: number,
): { error?: string } {
  const known = new Map<string, OutlineNode & { projectId: string }>();
  for (const store of [db.deletedOutlineNodes, db.outlineNodes]) {
    for (const node of store.values()) if (node.projectId === projectId) known.set(node.id, node);
  }
  const next = new Map<string, OutlineNode & { projectId: string }>();
  function walk(
    entries: OutlineTreeReplace,
    parentId: string | null,
    depth: number,
  ): string | undefined {
    if (entries.length && depth > maxOutlineLevels) {
      return `Outline depth exceeds maxOutlineLevels (${maxOutlineLevels})`;
    }
    for (const [orderIndex, entry] of entries.entries()) {
      if (entry.id && !known.has(entry.id))
        return `outline node id ${entry.id} is not in this project`;
      const base = entry.id ? known.get(entry.id) : undefined;
      const now = db.now();
      const pages = entry.targetPages ?? base?.targetPages ?? 1;
      const row: OutlineNode & { projectId: string } = {
        ...(base ?? {
          projectId,
          id: db.nextId(),
          cliKey: null,
          summary: '',
          level: depth,
          sectionNumber: '',
          status: 'not_started' as const,
          actualWords: 0,
          equationDensityLevel,
          mathLevel: 'rigorous' as const,
          subPrompt: null,
          contentMarkdown: '',
          contentLatex: '',
          ragCitations: [],
          reviewerScore: null,
          reviewerNotes: null,
          contentLocked: false,
          sourceScope: 'inherit' as const,
          sourceIds: [],
          createdAt: now,
        }),
        parentId,
        orderIndex,
        title: entry.title,
        ...(entry.summary !== undefined ? { summary: entry.summary } : {}),
        targetPages: pages,
        wordBudget: Math.round(pages * 350),
        updatedAt: now,
      };
      next.set(row.id, row);
      const error = walk(entry.children ?? [], row.id, depth + 1);
      if (error) return error;
    }
    return undefined;
  }
  const error = walk(body, null, 1);
  if (error) return { error };
  for (const node of [...db.outlineNodes.values()]) {
    if (node.projectId === projectId && !next.has(node.id)) {
      db.deletedOutlineNodes.set(node.id, node);
      db.outlineNodes.delete(node.id);
    }
  }
  for (const node of next.values()) {
    db.deletedOutlineNodes.delete(node.id);
    db.outlineNodes.set(node.id, node);
  }
  renumberOutline(projectId);
  return {};
}

function outlineDepthOf(nodeId: string | null): number {
  let depth = 0;
  let current = nodeId;
  while (current) {
    depth += 1;
    current = db.outlineNodes.get(current)?.parentId ?? null;
  }
  return depth;
}

const projectHandlers = [
  http.get('*/api/v1/projects', ({ request }) => {
    const url = new URL(request.url);
    return HttpResponse.json(paginate(db.listProjectSummaries(), url));
  }),

  http.post('*/api/v1/projects', async ({ request }) => {
    const body = (await request.json()) as ProjectCreate;
    const row = createProjectRow(body);
    db.projects.set(row.id, row);
    if (body.sources?.length) {
      for (const sourceCreate of body.sources) {
        attachSource(row.id, sourceCreate);
      }
    }
    if (body.outline?.length) {
      insertOutlineTree(body.outline, row.id, null, 1, '', '', row.maxOutlineLevels);
    }
    const project = db.getProject(row.id);
    return HttpResponse.json(project, { status: 201 });
  }),

  http.get('*/api/v1/projects/:projectId', ({ params, request }) => {
    const project = db.getProject(params.projectId as string);
    if (!project) return notFound('Project', new URL(request.url).pathname);
    return HttpResponse.json(project);
  }),

  http.patch('*/api/v1/projects/:projectId', async ({ params, request }) => {
    const projectId = params.projectId as string;
    const row = db.projects.get(projectId);
    if (!row) return notFound('Project', new URL(request.url).pathname);
    const body = (await request.json()) as ProjectUpdate & { sources?: unknown; outline?: unknown };
    if ('sources' in body || 'outline' in body) {
      return problemResponse(
        422,
        '"sources"/"outline" have their own endpoints',
        new URL(request.url).pathname,
      );
    }
    db.projects.set(projectId, {
      ...row,
      ...body,
      title: body.title ?? row.title,
      subtitle: body.subtitle ?? row.subtitle,
      authors: body.authors ?? row.authors,
      topic: body.topic ?? row.topic,
      targetAudience: body.targetAudience ?? row.targetAudience,
      totalPagesBudget: body.totalPagesBudget ?? row.totalPagesBudget,
      equationFrequencyLevel: body.equationFrequencyLevel ?? row.equationFrequencyLevel,
      doConsiderOutline: body.doConsiderOutline ?? row.doConsiderOutline,
      doConsiderPreviousSections: body.doConsiderPreviousSections ?? row.doConsiderPreviousSections,
      outputFormat: body.outputFormat ?? row.outputFormat,
      maxOutlineLevels: body.maxOutlineLevels ?? row.maxOutlineLevels,
      llmModel: body.llmModel ?? row.llmModel,
      extendedReviews: body.extendedReviews ?? row.extendedReviews ?? false,
      chapterDigests: body.chapterDigests ?? row.chapterDigests ?? true,
      aiStatement: body.aiStatement ?? row.aiStatement ?? false,
      updatedAt: db.now(),
    });
    return HttpResponse.json(db.getProject(projectId));
  }),

  http.delete('*/api/v1/projects/:projectId', ({ params, request }) => {
    const projectId = params.projectId as string;
    if (!db.projects.has(projectId)) return notFound('Project', new URL(request.url).pathname);
    db.projects.delete(projectId);
    for (const [id, source] of db.sources)
      if (source.projectId === projectId) db.sources.delete(id);
    for (const [id, node] of db.outlineNodes)
      if (node.projectId === projectId) db.outlineNodes.delete(id);
    for (const [id, run] of db.runs) if (run.projectId === projectId) db.runs.delete(id);
    return new HttpResponse(null, { status: 204 });
  }),

  http.post('*/api/v1/projects/:projectId/duplicate', ({ params, request }) => {
    const source = db.getProject(params.projectId as string);
    if (!source) return notFound('Project', new URL(request.url).pathname);
    const row = createProjectRow({
      title: `${source.title} (Copy)`,
      subtitle: source.subtitle,
      authors: source.authors,
      topic: source.topic,
      targetAudience: source.targetAudience,
      totalPagesBudget: source.totalPagesBudget,
      equationFrequencyLevel: source.equationFrequencyLevel,
      doConsiderOutline: source.doConsiderOutline,
      doConsiderPreviousSections: source.doConsiderPreviousSections,
      outputFormat: source.outputFormat,
      maxOutlineLevels: source.maxOutlineLevels,
      llmModel: source.llmModel,
      extendedReviews: source.extendedReviews ?? false,
      chapterDigests: source.chapterDigests ?? true,
      aiStatement: source.aiStatement ?? false,
      ...(source.additionalRequirements
        ? { additionalRequirements: source.additionalRequirements }
        : {}),
    });
    db.projects.set(row.id, row);
    for (const src of db.sourcesForProject(source.id)) {
      const id = db.nextId();
      db.sources.set(id, { ...src, id, projectId: row.id });
    }
    insertOutlineTree(
      treeToReplace(db.outlineTreeForProject(source.id)),
      row.id,
      null,
      1,
      '',
      '',
      row.maxOutlineLevels,
    );
    return HttpResponse.json(db.getProject(row.id), { status: 201 });
  }),
];

function treeToReplace(nodes: OutlineNodeTree[]): OutlineTreeReplace {
  return nodes.map((node): OutlineTreeReplaceNode => ({
    title: node.title,
    summary: node.summary,
    targetPages: node.targetPages,
    mathLevel: node.mathLevel,
    equationDensityLevel: node.equationDensityLevel,
    ...(node.subPrompt ? { subPrompt: node.subPrompt } : {}),
    ...(node.children?.length ? { children: treeToReplace(node.children) } : {}),
  }));
}

// ---------------------------------------------------------------------------
// sources
// ---------------------------------------------------------------------------

function attachSource(
  projectId: string,
  body: SourceCreate,
): { source?: Source; error?: { status: number; title: string } } {
  const file = db.files.get(body.fileId);
  if (!file) return { error: { status: 404, title: 'File not found' } };
  if (!file.kbEligible) return { error: { status: 422, title: 'File is not KB-eligible' } };
  const alreadyAttached = [...db.sources.values()].some(
    (s) => s.projectId === projectId && s.fileId === body.fileId,
  );
  if (alreadyAttached)
    return { error: { status: 409, title: 'File is already attached to the project' } };
  const id = db.nextId();
  const type = body.type ?? EXTENSION_SOURCE_TYPE[extensionOf(file.filename)] ?? 'notes';
  const source: Source & { projectId: string } = {
    projectId,
    id,
    fileId: file.id,
    name: file.filename,
    sizeBytes: file.sizeBytes,
    type,
    chunksCount: null,
    status: 'ready',
    uploadDate: file.createdAt,
    authors: body.authors ?? null,
    year: body.year ?? null,
    doi: body.doi ?? null,
    url: body.url ?? null,
    description: body.description ?? null,
    kbSourceId: fakeKbSourceId(id, file.filename),
    bibStatus: 'missing',
    bibSource: null,
    bibRecord: null,
    bibResolvedAt: null,
    // Like the API, an upload queues the record lookup (`api/application/bibliography.py`).
    jobs: [queuedJob('bibliography')],
  };
  db.sources.set(id, source);
  return { source };
}

function queuedJob(kind: string): SourceJob {
  const now = new Date().toISOString();
  return {
    id: db.nextId(),
    kind,
    status: 'queued',
    attempts: 0,
    maxAttempts: 3,
    error: null,
    availableAt: now,
    updatedAt: now,
  };
}

/** How long the mock's worker takes over a source job: queued for 1 s, then running for 3 s. */
const MOCK_JOB_QUEUED_MS = 1_000;
const MOCK_JOB_DONE_MS = 4_000;

/**
 * The mock's worker: on every read of a project's source list, each active job moves on by the
 * time since it was queued (its `availableAt`). A finished lookup leaves the record as it was
 * (there is no file to resolve here).
 */
function advanceSourceJobs(projectId: string) {
  const now = Date.now();
  for (const source of db.sources.values()) {
    if (source.projectId !== projectId) continue;
    source.jobs = source.jobs.map((job) => {
      if (job.status !== 'queued' && job.status !== 'running') return job;
      const age = now - new Date(job.availableAt).getTime();
      const status =
        age >= MOCK_JOB_DONE_MS ? 'succeeded' : age >= MOCK_JOB_QUEUED_MS ? 'running' : 'queued';
      if (status === job.status) return job;
      return {
        ...job,
        status,
        attempts: status === 'queued' ? job.attempts : 1,
        updatedAt: new Date(now).toISOString(),
      };
    });
  }
}

/** The mock's stand-in for the API's signed lookup token: the identifier kind and the record. */
function mockLookupToken(record: object, kind: string): string {
  return `${kind}.${JSON.stringify(record)}`;
}

/** What the mock's lookup knows: a few identifiers, and any BibTeX entry with a title. */
const LOOKUP_RECORDS: Record<string, CslItem> = {
  'doi:10.1145/357172.357176': {
    type: 'article-journal',
    title: 'The Byzantine Generals Problem',
    author: [
      { family: 'Lamport', given: 'Leslie' },
      { family: 'Shostak', given: 'Robert' },
      { family: 'Pease', given: 'Marshall' },
    ],
    issued: { 'date-parts': [[1982]] },
    'container-title': 'ACM Transactions on Programming Languages and Systems',
    DOI: '10.1145/357172.357176',
  },
  'isbn:9780262039246': {
    type: 'book',
    title: 'Reinforcement Learning: An Introduction',
    author: [
      { family: 'Sutton', given: 'Richard S.' },
      { family: 'Barto', given: 'Andrew G.' },
    ],
    issued: { 'date-parts': [[2018]] },
    publisher: 'MIT Press',
    ISBN: '9780262039246',
  },
  'arxiv:1706.03762': {
    type: 'article',
    title: 'Attention Is All You Need',
    author: [{ family: 'Vaswani', given: 'Ashish' }],
    issued: { 'date-parts': [[2017]] },
    URL: 'https://arxiv.org/abs/1706.03762',
  },
};

function bibtexRecord(entry: string): CslItem | null {
  const field = (name: string) =>
    new RegExp(`\\b${name}\\s*=\\s*[{"]([^}"]*)[}"]`, 'i').exec(entry)?.[1]?.trim();
  const title = field('title');
  if (!title) return null;
  const year = field('year');
  const authors = field('author');
  return {
    type: /^@book/i.test(entry.trim()) ? 'book' : 'article-journal',
    title,
    ...(authors
      ? {
          author: authors.split(/\s+and\s+/).map((name) => {
            const [family, given] = name.split(',').map((part) => part.trim());
            return given ? { family: family!, given } : { literal: family! };
          }),
        }
      : {}),
    ...(year ? { issued: { 'date-parts': [[Number(year)]] } } : {}),
  };
}

const sourceHandlers = [
  http.get('*/api/v1/projects/:projectId/sources', ({ params, request }) => {
    const projectId = params.projectId as string;
    if (!db.projects.has(projectId)) return notFound('Project', new URL(request.url).pathname);
    advanceSourceJobs(projectId);
    return HttpResponse.json(paginate(db.sourcesForProject(projectId), new URL(request.url)));
  }),

  http.post('*/api/v1/projects/:projectId/sources', async ({ params, request }) => {
    const projectId = params.projectId as string;
    if (!db.projects.has(projectId)) return notFound('Project', new URL(request.url).pathname);
    const body = (await request.json()) as SourceCreate;
    // Issue #375: a file for a "no file yet" entry takes its record and the entry leaves the list.
    const entry = body.libraryEntryId
      ? db.libraryEntries.find((e) => e.id === body.libraryEntryId)
      : undefined;
    if (body.libraryEntryId && !entry) {
      return problemResponse(
        404,
        'Not Found',
        new URL(request.url).pathname,
        undefined,
        'library_entry_not_found',
      );
    }
    const { source, error } = attachSource(projectId, body);
    if (error) return problemResponse(error.status, error.title, new URL(request.url).pathname);
    if (entry && source) {
      Object.assign(source, { bibRecord: entry.record, bibStatus: 'manual', bibSource: 'import' });
      db.libraryEntries = db.libraryEntries.filter((e) => e.id !== entry.id);
    }
    db.touchProject(projectId);
    return HttpResponse.json(source && db.sourceDto({ ...source, projectId }), { status: 201 });
  }),

  http.get('*/api/v1/projects/:projectId/sources/:sourceId', ({ params, request }) => {
    const source = db.sources.get(params.sourceId as string);
    if (!source || source.projectId !== params.projectId)
      return notFound('Source', new URL(request.url).pathname);
    return HttpResponse.json(db.sourceDto(source));
  }),

  http.patch('*/api/v1/projects/:projectId/sources/:sourceId', async ({ params, request }) => {
    const source = db.sources.get(params.sourceId as string);
    if (!source || source.projectId !== params.projectId)
      return notFound('Source', new URL(request.url).pathname);
    const { bibRecord, bibLookupToken, ...body } = (await request.json()) as SourceUpdate;
    // `SourceUpdate.type` is `SourceType | null | undefined` on the wire
    // (only present when the caller actually wants to change it) - fall
    // back to the existing value so the map never stores a `null` type.
    const updated = {
      ...source,
      ...body,
      type: body.type ?? source.type,
      ownWork: body.ownWork ?? source.ownWork ?? false,
    };
    // A record makes the source `manual` (`user`), or keeps it `verified` when it is exactly what
    // a lookup returned (its token); `null` clears it back to `missing`.
    if (bibRecord !== undefined) {
      const record = bibRecord ? { ...bibRecord, id: source.kbSourceId } : null;
      const kind = bibLookupToken?.split('.')[0];
      const lookedUp =
        record && kind && bibLookupToken === mockLookupToken(record, kind) ? kind : null;
      Object.assign(
        updated,
        record
          ? {
              bibRecord: record,
              bibStatus: lookedUp ? 'verified' : 'manual',
              bibSource: lookedUp ?? 'user',
              bibResolvedAt: new Date().toISOString(),
            }
          : { bibRecord: null, bibStatus: 'missing', bibSource: null, bibResolvedAt: null },
      );
    }
    db.sources.set(source.id, updated);
    return HttpResponse.json(db.sourceDto(updated));
  }),

  http.post(
    '*/api/v1/projects/:projectId/sources/:sourceId/bibliography/confirm',
    async ({ params, request }) => {
      const source = db.sources.get(params.sourceId as string);
      const path = new URL(request.url).pathname;
      if (!source || source.projectId !== params.projectId) return notFound('Source', path);
      if (source.bibStatus !== 'suggested')
        return problemResponse(
          409,
          'Only a suggested record can be confirmed',
          path,
          undefined,
          'bib_not_suggested',
        );
      const { bibResolvedAt } = (await request.json()) as BibliographyConfirm;
      if (bibResolvedAt !== source.bibResolvedAt)
        return problemResponse(
          409,
          'The suggested record changed since it was shown',
          path,
          undefined,
          'bib_changed',
        );
      const updated = { ...source, bibStatus: 'manual' as const };
      db.sources.set(source.id, updated);
      return HttpResponse.json(stripProjectId(updated));
    },
  ),

  http.post(
    '*/api/v1/projects/:projectId/sources/:sourceId/bibliography/lookup',
    async ({ params, request }) => {
      const source = db.sources.get(params.sourceId as string);
      const path = new URL(request.url).pathname;
      if (!source || source.projectId !== params.projectId) return notFound('Source', path);
      const body = (await request.json()) as BibliographyLookup;
      const given = Object.entries(body).filter(([, value]) => value != null);
      if (given.length !== 1)
        return problemResponse(422, 'Give exactly one of doi, isbn, arxiv, bibtex', path);
      const [kind, value] = given[0] as [keyof BibliographyLookup, string];
      const record = kind === 'bibtex' ? bibtexRecord(value) : LOOKUP_RECORDS[`${kind}:${value}`];
      if (!record)
        return kind === 'bibtex'
          ? problemResponse(422, 'Not a BibTeX entry', path)
          : problemResponse(404, `No record for this ${kind}`, path);
      const found = { ...record, id: source.kbSourceId };
      return HttpResponse.json({
        record: found,
        status: kind === 'bibtex' ? 'manual' : 'verified',
        source: kind,
        lookupToken: kind === 'bibtex' ? null : mockLookupToken(found, kind),
      });
    },
  ),

  http.post('*/api/v1/projects/:projectId/sources/:sourceId/jobs', async ({ params, request }) => {
    const source = db.sources.get(params.sourceId as string);
    if (!source || source.projectId !== params.projectId)
      return notFound('Source', new URL(request.url).pathname);
    const { kind } = (await request.json()) as { kind: string };
    const active = source.jobs.find(
      (job) => job.kind === kind && (job.status === 'queued' || job.status === 'running'),
    );
    if (active) return HttpResponse.json(active, { status: 200 });
    const job = queuedJob(kind);
    db.sources.set(source.id, {
      ...source,
      jobs: [...source.jobs.filter((existing) => existing.kind !== kind), job],
    });
    return HttpResponse.json(job, { status: 202 });
  }),

  http.delete('*/api/v1/projects/:projectId/sources/:sourceId', ({ params, request }) => {
    const source = db.sources.get(params.sourceId as string);
    if (!source || source.projectId !== params.projectId)
      return notFound('Source', new URL(request.url).pathname);
    db.sources.delete(source.id);
    pruneSourceFromOutline(source.projectId, source.id);
    return new HttpResponse(null, { status: 204 });
  }),
];

// ---------------------------------------------------------------------------
// figures (issue #187)
// ---------------------------------------------------------------------------

/** A stand-in picture: a tinted card with the figure's key, as SVG (any `<img>` shows it). */
function figurePicture(key: string, size: 'thumb' | 'full'): string {
  const [width, height] = size === 'thumb' ? [320, 240] : [1280, 960];
  let hash = 0;
  for (const char of key) hash = (hash * 31 + char.charCodeAt(0)) % 360;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 320 240"><rect width="320" height="240" fill="hsl(${hash} 55% 85%)"/><circle cx="110" cy="110" r="48" fill="hsl(${hash} 55% 55%)"/><rect x="170" y="70" width="90" height="80" rx="8" fill="hsl(${(hash + 120) % 360} 55% 60%)"/><text x="160" y="210" font-family="sans-serif" font-size="13" text-anchor="middle" fill="#333">${key}</text></svg>`;
}

function figureMatches(figure: SourceFigure, query: string): boolean {
  const haystack = `${figure.caption} ${figure.label} ${figure.description}`.toLowerCase();
  return query
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((word) => haystack.includes(word));
}

const figureHandlers = [
  http.get('*/api/v1/projects/:projectId/sources/:sourceId/figures', ({ params, request }) => {
    const source = db.sources.get(params.sourceId as string);
    if (!source || source.projectId !== params.projectId)
      return notFound('Source', new URL(request.url).pathname);
    return HttpResponse.json(db.figuresOfSource(source.id).map(stripProjectId));
  }),

  http.patch(
    '*/api/v1/projects/:projectId/sources/:sourceId/figures/:figureId',
    async ({ params, request }) => {
      const figure = db.figures.get(params.figureId as string);
      if (!figure || figure.projectId !== params.projectId || figure.sourceId !== params.sourceId)
        return notFound('Figure', new URL(request.url).pathname);
      const body = (await request.json()) as SourceFigureUpdate;
      const updated = { ...figure, updatedAt: db.now() };
      if (body.caption !== undefined) {
        const caption = body.caption?.trim() ?? '';
        updated.caption = caption || figure.originalCaption;
      }
      if (body.excluded != null) {
        updated.excluded = body.excluded;
        updated.excludeReason = body.excluded ? 'user' : null;
      }
      db.figures.set(figure.id, updated);
      return HttpResponse.json(stripProjectId(updated));
    },
  ),

  http.get('*/api/v1/projects/:projectId/figures', ({ params, request }) => {
    const projectId = params.projectId as string;
    const url = new URL(request.url);
    if (!db.projects.has(projectId)) return notFound('Project', url.pathname);
    const query = url.searchParams.get('q') ?? '';
    const sourceOrder = db.sourcesForProject(projectId).map((source) => source.id);
    const kept = sourceOrder
      .flatMap((sourceId) => db.figuresOfSource(sourceId))
      .filter((figure) => !figure.excluded && figureMatches(figure, query))
      .map(stripProjectId);
    return HttpResponse.json(paginate(kept, url));
  }),

  http.get('*/api/v1/projects/:projectId/figures/:key/image', ({ params, request }) => {
    const url = new URL(request.url);
    const figure = [...db.figures.values()].find(
      (item) => item.projectId === params.projectId && item.key === params.key,
    );
    if (!figure) return notFound('Figure', url.pathname);
    const size = url.searchParams.get('size') === 'thumb' ? 'thumb' : 'full';
    return new HttpResponse(figurePicture(figure.key, size), {
      headers: { 'Content-Type': 'image/svg+xml', 'Cache-Control': 'private, max-age=3600' },
    });
  }),
];

// ---------------------------------------------------------------------------
// outline
// ---------------------------------------------------------------------------

/** Stands in for the API's re-anchoring on every `contentMarkdown` PATCH. */
function reanchorComments(nodeId: string, content: string): void {
  for (const comment of db.comments.values()) {
    if (comment.nodeId !== nodeId || comment.parentId !== null || !comment.anchor) continue;
    if (
      comment.kind === 'suggestion' &&
      comment.status !== 'pending' &&
      comment.status !== 'running'
    )
      continue;
    const resolved = resolveAnchor(content, comment.anchor);
    const orphaned = resolved.start === null;
    const status: Comment['status'] =
      comment.status === 'resolved'
        ? 'resolved'
        : comment.kind === 'comment' || comment.kind === 'review'
          ? orphaned
            ? 'orphaned'
            : 'open'
          : comment.status;
    const next = { ...comment, anchor: resolved, status, updatedAt: db.now() };
    db.comments.set(comment.id, next);
    for (const reply of db.comments.values()) {
      // A suggestion in the thread keeps its own status (and, like the server, is re-anchored only
      // by its own rules); the root's status is not written onto it.
      if (reply.threadId === comment.id && reply.id !== comment.id && reply.kind !== 'suggestion') {
        db.comments.set(reply.id, { ...reply, anchor: resolved, status });
      }
    }
  }
}

/**
 * `POST .../regenerate`: queues a `regenerate_section` run for one node. Shared with the copilot's
 * `Rewrite` verb, which the real API turns into exactly this call.
 */
async function startRegenerate(
  request: Request,
  projectId: string,
  nodeId: string,
  promptModifier: string | undefined,
): Promise<Response> {
  const project = db.projects.get(projectId);
  const node = db.outlineNodes.get(nodeId);
  if (!project || !node || node.projectId !== projectId) {
    return notFound('Project or node', new URL(request.url).pathname);
  }
  const keyRequired = llmKeyRequiredProblem(request);
  if (keyRequired) return keyRequired;
  if (!project.lastRunId || !db.runs.get(project.lastRunId)?.resumable) {
    return problemResponse(
      409,
      'No successful prior run to resume from',
      new URL(request.url).pathname,
    );
  }
  if (node.status === 'drafting') {
    return problemResponse(
      409,
      `outline node ${node.id} already has a regenerate queued or running; wait for it to finish or cancel it`,
      new URL(request.url).pathname,
    );
  }
  if (node.contentLocked) {
    return problemResponse(
      409,
      `outline node ${node.id} is content-locked; unlock it first to regenerate it`,
      new URL(request.url).pathname,
    );
  }
  const admissionBlocker = queueAdmissionBlocker(true, laneRunsFor(projectId));
  if (admissionBlocker) {
    return problemResponse(409, admissionBlocker, new URL(request.url).pathname);
  }
  const runId = db.nextId();
  const run: Run = {
    id: runId,
    projectId,
    kind: 'regenerate_section',
    status: 'queued',
    options: {
      outline: 'project',
      outputFormat: project.outputFormat,
      allowSubdivision: true,
      enableWebRag: false,
      auditBook: false,
      auditBookMode: 'warn',
      legacyTex: false,
      rebuildKb: false,
      failFastSchema: false,
      resume: true,
      exportTexOnly: false,
      promptModifier: promptModifier ?? null,
      llmModel:
        (project.lastRunId && db.runs.get(project.lastRunId)?.options.llmModel) || project.llmModel,
    },
    baseRunId: project.lastRunId,
    targetNodeId: node.id,
    exitCode: null,
    error: null,
    totalTokens: null,
    totalCostUsd: null,
    resumable: true,
    // A `regenerate_section` run is never retryable (issue #124: only `kind === 'full'` is).
    retryable: false,
    queuedAt: db.now(),
    startedAt: null,
    finishedAt: null,
    startedById: MOCK_USER.id,
    startedByName: MOCK_USER.displayName,
  };
  db.runs.set(runId, run);
  db.outlineNodes.set(node.id, { ...node, status: 'drafting' });
  driveFakeRun(runId);
  return HttpResponse.json(withQueuePosition(run), { status: 202 });
}

/** The cli keys of the sections a check of `nodeId` (null: the book) checks: those with text. */
function checkedKeys(projectId: string, nodeId: string | null): string[] {
  const flat = db.outlineFlatForProject(projectId);
  const parents = new Set(flat.map((node) => node.parentId).filter(Boolean));
  const under = (id: string | null): boolean => {
    for (let n = id ? db.outlineNodes.get(id) : undefined; n;) {
      if (n.id === nodeId) return true;
      n = n.parentId ? db.outlineNodes.get(n.parentId) : undefined;
    }
    return false;
  };
  return flat
    .filter((n) => !parents.has(n.id) && (n.contentMarkdown ?? '').trim() && n.cliKey)
    .filter((n) => nodeId === null || under(n.id))
    .map((n) => n.cliKey!);
}

/**
 * `POST .../citation-checks` (issue #386): queues a `citation_check` run of a section, a chapter or
 * the whole book; the fake run records evidence for the citations of their current text.
 */
async function startCitationCheck(request: Request, projectId: string): Promise<Response> {
  const project = db.projects.get(projectId);
  const path = new URL(request.url).pathname;
  if (!project) return notFound('Project', path);
  const body = (await request.json().catch(() => ({}))) as { nodeId?: string | null };
  const nodeId = body.nodeId ?? null;
  if (nodeId !== null && db.outlineNodes.get(nodeId)?.projectId !== projectId) {
    return notFound('Outline node', path);
  }
  const keyRequired = llmKeyRequiredProblem(request);
  if (keyRequired) return keyRequired;
  if (!project.lastRunId || !db.runs.get(project.lastRunId)?.resumable) {
    return problemResponse(409, 'No successful prior run to check against', path);
  }
  const lane = laneRunsFor(projectId);
  const admissionBlocker = queueAdmissionBlocker(true, lane);
  if (admissionBlocker) return problemResponse(409, admissionBlocker, path);
  if (lane.some((run) => run.kind === 'citation_check')) {
    return problemResponse(
      409,
      'a citation check is already queued or running',
      path,
      undefined,
      'check_active',
    );
  }
  const base = db.runs.get(project.lastRunId)!;
  const runId = db.nextId();
  const run: Run = {
    ...base,
    id: runId,
    kind: 'citation_check',
    status: 'queued',
    options: {
      ...base.options,
      resume: true,
      exportTexOnly: false,
      promptModifier: null,
      checkKeys: checkedKeys(projectId, nodeId),
    },
    baseRunId: base.id,
    targetNodeId: nodeId,
    exitCode: null,
    error: null,
    totalTokens: null,
    totalCostUsd: null,
    resumable: true,
    retryable: false,
    queuedAt: db.now(),
    startedAt: null,
    finishedAt: null,
    startedById: MOCK_USER.id,
    startedByName: MOCK_USER.displayName,
  };
  db.runs.set(runId, run);
  driveFakeRun(runId);
  return HttpResponse.json(withQueuePosition(run), { status: 202 });
}

/** `POST .../digest-runs` (issue #449): queues a `digest` run of a chapter or of every chapter. */
async function startDigestRun(request: Request, projectId: string): Promise<Response> {
  const project = db.projects.get(projectId);
  const path = new URL(request.url).pathname;
  if (!project) return notFound('Project', path);
  if (project.chapterDigests === false) {
    return problemResponse(
      409,
      'chapter summaries are switched off',
      path,
      undefined,
      'digests_off',
    );
  }
  const body = (await request.json().catch(() => ({}))) as { nodeId?: string | null };
  const nodeId = body.nodeId ?? null;
  const chapters = db
    .outlineFlatForProject(projectId)
    .filter((n) => !n.parentId && (nodeId === null || n.id === nodeId));
  const keyRequired = llmKeyRequiredProblem(request);
  if (keyRequired) return keyRequired;
  if (!project.lastRunId || !db.runs.get(project.lastRunId)?.resumable) {
    return problemResponse(409, 'No successful prior run to summarise from', path);
  }
  const lane = laneRunsFor(projectId);
  if (
    lane.some(
      (run) => run.kind === 'citation_check' || run.kind === 'digest' || run.kind === 'alt_text',
    )
  ) {
    return problemResponse(409, 'a summary is already running', path, undefined, 'check_active');
  }
  const base = db.runs.get(project.lastRunId)!;
  const runId = db.nextId();
  const run: Run = {
    ...base,
    id: runId,
    kind: 'digest',
    status: 'queued',
    options: {
      ...base.options,
      resume: true,
      digests: true,
      digestKeys: chapters.map((c) => c.cliKey ?? ''),
    },
    baseRunId: base.id,
    targetNodeId: nodeId,
    exitCode: null,
    error: null,
    totalTokens: null,
    totalCostUsd: null,
    resumable: true,
    retryable: false,
    queuedAt: db.now(),
    startedAt: null,
    finishedAt: null,
    startedById: MOCK_USER.id,
  };
  db.runs.set(runId, run);
  driveFakeRun(runId);
  return HttpResponse.json(withQueuePosition(run), { status: 202 });
}

/** Issue #459: an `alt_text` run drafting the figures asked for, or every unconfirmed picture. */
async function startAltTextRun(request: Request, projectId: string): Promise<Response> {
  const project = db.projects.get(projectId);
  const path = new URL(request.url).pathname;
  if (!project) return notFound('Project', path);
  const body = (await request.json().catch(() => ({}))) as { figureKeys?: string[] | null };
  const placed = placedFigures(projectId).filter((f) => !f.isTable);
  const unknown = (body.figureKeys ?? []).filter((key) => !placed.some((f) => f.key === key));
  if (unknown.length) return notFound('Figure', path);
  const keys = body.figureKeys?.length
    ? placed.filter((f) => body.figureKeys!.includes(f.key)).map((f) => f.key)
    : placed.filter((f) => f.altState !== 'confirmed').map((f) => f.key);
  if (keys.length === 0) {
    return problemResponse(409, 'no figure to describe', path, undefined, 'nothing_to_describe');
  }
  const keyRequired = llmKeyRequiredProblem(request);
  if (keyRequired) return keyRequired;
  if (!project.lastRunId || !db.runs.get(project.lastRunId)?.resumable) {
    return problemResponse(409, 'No successful prior run to describe from', path);
  }
  const lane = laneRunsFor(projectId);
  if (
    lane.some(
      (run) => run.kind === 'citation_check' || run.kind === 'digest' || run.kind === 'alt_text',
    )
  ) {
    return problemResponse(409, 'a check is already running', path, undefined, 'check_active');
  }
  const base = db.runs.get(project.lastRunId)!;
  const runId = db.nextId();
  const run: Run = {
    ...base,
    id: runId,
    kind: 'alt_text',
    status: 'queued',
    options: { ...base.options, resume: true, figureKeys: keys },
    baseRunId: base.id,
    targetNodeId: null,
    exitCode: null,
    error: null,
    totalTokens: null,
    totalCostUsd: null,
    resumable: true,
    retryable: false,
    queuedAt: db.now(),
    startedAt: null,
    finishedAt: null,
    startedById: MOCK_USER.id,
  };
  db.runs.set(runId, run);
  driveFakeRun(runId);
  return HttpResponse.json(withQueuePosition(run), { status: 202 });
}

/** The review overview's citation counts (A3b): each leaf's chips by status, and open unsupported claims. */
function citationCountsFor(projectId: string, open: Comment[]) {
  const counts = { checked: 0, partial: 0, flagged: 0, unchecked: 0 };
  const flat = db.outlineFlatForProject(projectId);
  const parents = new Set(flat.map((node) => node.parentId).filter(Boolean));
  for (const node of flat) {
    if (parents.has(node.id)) continue;
    const statuses = citationStatuses(
      node.contentMarkdown ?? '',
      db.citationEvidence.get(node.id) ?? [],
    );
    for (const cluster of statuses.values()) counts[cluster.status] += 1;
  }
  const unsupportedClaims = open.filter(
    (row) => row.payload['type'] === 'unsupported_claim',
  ).length;
  return { ...counts, unsupportedClaims };
}

/** The single-node responses carry `contentHash`; lists and trees do not (as in the API). */
/** Mirrors `section_history.record_text`, minus coalescing: the text replaced first, if unrecorded. */
async function recordVersion(
  before: OutlineNode,
  text: string,
  kind: 'edit' | 'restore',
  restoredFrom: string | null,
): Promise<void> {
  const list = db.sectionVersions.get(before.id) ?? [];
  const entry = async (k: SectionVersionDetail['kind'], content: string, from: string | null) => {
    const at = db.now();
    return {
      id: db.nextId(),
      kind: k,
      authorId: null,
      authorName: 'Mock User',
      runId: null,
      round: null,
      restoredFrom: from,
      createdAt: at,
      updatedAt: at,
      words: content.split(/\s+/).filter(Boolean).length,
      contentHash: (await sha256Hex(content)) ?? '',
      current: false,
      contentMarkdown: content,
    } satisfies SectionVersionDetail;
  };
  if (before.contentMarkdown && list.at(-1)?.contentMarkdown !== before.contentMarkdown) {
    list.push(await entry('earlier', before.contentMarkdown, null));
  }
  list.push(await entry(kind, text, restoredFrom));
  db.sectionVersions.set(before.id, list);
}

async function withContentHash<T extends OutlineNode>(node: T): Promise<T> {
  return { ...node, contentHash: await sha256Hex(node.contentMarkdown) };
}

const outlineHandlers = [
  http.get('*/api/v1/projects/:projectId/outline', ({ params, request }) => {
    const projectId = params.projectId as string;
    if (!db.projects.has(projectId)) return notFound('Project', new URL(request.url).pathname);
    const url = new URL(request.url);
    const format = url.searchParams.get('format') ?? 'flat';
    const flat = db.outlineFlatForProject(projectId);
    if (format === 'tree') {
      const tree = db.outlineTreeForProject(projectId);
      return HttpResponse.json({ ...paginate(tree, url), total: flat.length });
    }
    // Issue #445: the heavy fields' digest, the head list and the rows by id, as the API does.
    const withRev = flat.map((node) => ({
      ...node,
      rev: [
        node.subPrompt ?? '',
        node.contentMarkdown,
        node.contentLatex,
        JSON.stringify(node.ragCitations ?? []),
        node.reviewerNotes ?? '',
        JSON.stringify(node.reviewSummary ?? null),
      ].join('\u0000'),
    }));
    const ids = url.searchParams.getAll('ids');
    if (ids.length > 0) {
      const rows = withRev.filter((node) => ids.includes(node.id));
      return HttpResponse.json({ ...paginate(rows, url), total: rows.length });
    }
    if (url.searchParams.get('fields') === 'head') {
      const heads = withRev.map((node) => {
        const {
          subPrompt: _a,
          contentMarkdown: _b,
          contentLatex: _c,
          ragCitations: _d,
          reviewerNotes: _e,
          reviewSummary: _f,
          ...head
        } = node;
        void [_a, _b, _c, _d, _e, _f];
        return head;
      });
      const page = paginate(heads, url);
      const json = JSON.stringify(page);
      let hash = 0;
      for (let i = 0; i < json.length; i += 1) hash = (hash * 31 + json.charCodeAt(i)) | 0;
      const etag = `"h${(hash >>> 0).toString(16)}"`;
      if (request.headers.get('If-None-Match') === etag) {
        return new HttpResponse(null, { status: 304, headers: { ETag: etag } });
      }
      return HttpResponse.json(page, {
        headers: { ETag: etag, 'Cache-Control': 'private, no-cache' },
      });
    }
    return HttpResponse.json(paginate(withRev, url), {
      headers: { ETag: db.outlineEtag(projectId) },
    });
  }),

  http.put('*/api/v1/projects/:projectId/outline', async ({ params, request }) => {
    const projectId = params.projectId as string;
    const row = db.projects.get(projectId);
    if (!row) return notFound('Project', new URL(request.url).pathname);
    const body = (await request.json()) as OutlineTreeReplace;
    const ifMatch = request.headers.get('If-Match');
    if (ifMatch && ifMatch !== db.outlineEtag(projectId)) {
      return problemResponse(
        412,
        'the outline changed since it was loaded',
        new URL(request.url).pathname,
      );
    }
    const result = reconcileOutline(
      body,
      projectId,
      row.maxOutlineLevels,
      row.equationFrequencyLevel,
    );
    if (result.error) return problemResponse(422, result.error, new URL(request.url).pathname);
    return HttpResponse.json(paginate(db.outlineFlatForProject(projectId), new URL(request.url)), {
      headers: { ETag: db.bumpOutline(projectId) },
    });
  }),

  http.post('*/api/v1/projects/:projectId/outline', async ({ params, request }) => {
    const projectId = params.projectId as string;
    const row = db.projects.get(projectId);
    if (!row) return notFound('Project', new URL(request.url).pathname);
    const body = (await request.json()) as OutlineNodeCreate;
    if (body.parentId && !db.outlineNodes.get(body.parentId)) {
      return notFound('Parent node', new URL(request.url).pathname);
    }
    if (body.parentId && db.outlineNodes.get(body.parentId)?.contentLocked) {
      return problemResponse(
        409,
        `outline node ${body.parentId} is content-locked; unlock it before adding sections under it`,
        new URL(request.url).pathname,
      );
    }
    const depth = outlineDepthOf(body.parentId ?? null) + 1;
    if (depth > row.maxOutlineLevels) {
      return problemResponse(
        422,
        `Depth would exceed maxOutlineLevels (${row.maxOutlineLevels})`,
        new URL(request.url).pathname,
      );
    }
    if (body.id && (db.outlineNodes.has(body.id) || db.deletedOutlineNodes.has(body.id))) {
      return problemResponse(
        409,
        `outline node ${body.id} already exists`,
        new URL(request.url).pathname,
      );
    }
    const siblings = [...db.outlineNodes.values()].filter(
      (n) => n.projectId === projectId && n.parentId === (body.parentId ?? null),
    );
    const orderIndex = Math.min(body.orderIndex ?? siblings.length, siblings.length);
    for (const sibling of siblings) {
      if (sibling.orderIndex >= orderIndex) {
        db.outlineNodes.set(sibling.id, { ...sibling, orderIndex: sibling.orderIndex + 1 });
      }
    }
    const parent = body.parentId ? db.outlineNodes.get(body.parentId) : undefined;
    const sectionNumber = parent
      ? `${parent.sectionNumber}.${orderIndex + 1}`
      : `${orderIndex + 1}`;
    const cliKey = parent?.cliKey ? `${parent.cliKey}-${orderIndex + 1}` : `${orderIndex + 1}`;
    const id = body.id ?? db.nextId();
    const now = db.now();
    // What the parent's budget leaves (a stand-in for `engine.outline.place_new_node`).
    const left =
      (parent?.targetPages ?? row.totalPagesBudget) -
      siblings.reduce((total, sibling) => total + sibling.targetPages, 0);
    const pages = body.targetPages ?? (left >= 0.1 ? Math.round(left * 10) / 10 : 1);
    const node: OutlineNode & { projectId: string } = {
      projectId,
      id,
      parentId: body.parentId ?? null,
      orderIndex,
      cliKey,
      title: body.title,
      summary: body.summary ?? '',
      level: depth,
      sectionNumber,
      status: 'not_started',
      targetPages: pages,
      wordBudget: Math.round(pages * 350),
      actualWords: 0,
      equationDensityLevel: body.equationDensityLevel ?? row.equationFrequencyLevel,
      mathLevel: body.mathLevel ?? 'rigorous',
      subPrompt: body.subPrompt ?? null,
      contentMarkdown: '',
      contentLatex: '',
      ragCitations: [],
      reviewerScore: null,
      reviewerNotes: null,
      contentLocked: false,
      sourceScope: 'inherit',
      sourceIds: [],
      createdAt: now,
      updatedAt: now,
    };
    db.outlineNodes.set(id, node);
    renumberOutline(projectId);
    return HttpResponse.json(stripProjectId(db.outlineNodes.get(id) ?? node), {
      status: 201,
      headers: { ETag: db.bumpOutline(projectId) },
    });
  }),

  http.get('*/api/v1/projects/:projectId/outline/:nodeId', async ({ params, request }) => {
    const node = db.outlineNodes.get(params.nodeId as string);
    if (!node || node.projectId !== params.projectId)
      return notFound('Outline node', new URL(request.url).pathname);
    const body = await withContentHash(db.withCommentCounts(stripProjectId(node)));
    if (mockRevisionConfig.nodeGetDelayMs > 0) await delay(mockRevisionConfig.nodeGetDelayMs);
    return HttpResponse.json(body);
  }),

  // The section history (issue #364): GET list (newest first, no texts), GET one, POST restore.
  http.get('*/api/v1/projects/:projectId/outline/:nodeId/versions', ({ params, request }) => {
    const node = db.outlineNodes.get(params.nodeId as string);
    if (!node || node.projectId !== params.projectId)
      return notFound('Outline node', new URL(request.url).pathname);
    const items = [...(db.sectionVersions.get(node.id) ?? [])]
      .reverse()
      .map(({ contentMarkdown, ...entry }) => ({
        ...entry,
        current: false,
        words: contentMarkdown.split(/\s+/).filter(Boolean).length,
      }));
    const currentAt = items.findIndex(
      (entry) =>
        db.sectionVersions.get(node.id)?.find((v) => v.id === entry.id)?.contentMarkdown ===
        node.contentMarkdown,
    );
    if (currentAt >= 0) items[currentAt]!.current = true;
    return HttpResponse.json({ items });
  }),

  http.get(
    '*/api/v1/projects/:projectId/outline/:nodeId/versions/:versionId',
    ({ params, request }) => {
      const entry = db.sectionVersions
        .get(params.nodeId as string)
        ?.find((v) => v.id === params.versionId);
      if (!entry) return notFound('Version', new URL(request.url).pathname);
      return HttpResponse.json(entry);
    },
  ),

  http.post(
    '*/api/v1/projects/:projectId/outline/:nodeId/versions/:versionId/restore',
    async ({ params, request }) => {
      const node = db.outlineNodes.get(params.nodeId as string);
      const entry = db.sectionVersions
        .get(params.nodeId as string)
        ?.find((v) => v.id === params.versionId);
      if (!node || !entry) return notFound('Version', new URL(request.url).pathname);
      const body = (await request.json()) as { expectedContentHash?: string };
      const stored = await sha256Hex(node.contentMarkdown);
      if (body.expectedContentHash && body.expectedContentHash !== stored) {
        return problemResponse(
          409,
          'Conflict',
          new URL(request.url).pathname,
          'The section changed since you loaded it.',
          'content_conflict',
          { currentContentHash: stored },
        );
      }
      const updated = { ...node, contentMarkdown: entry.contentMarkdown, updatedAt: db.now() };
      db.outlineNodes.set(node.id, updated);
      await recordVersion(node, entry.contentMarkdown, 'restore', entry.id);
      return HttpResponse.json(
        await withContentHash(db.withCommentCounts(stripProjectId(updated))),
      );
    },
  ),

  // The API diffs word by word (`engine.util.textdiff`); one hunk over the whole text is enough here.
  http.post('*/api/v1/projects/:projectId/outline/:nodeId/compare', async ({ params, request }) => {
    const node = db.outlineNodes.get(params.nodeId as string);
    if (!node || node.projectId !== params.projectId)
      return notFound('Outline node', new URL(request.url).pathname);
    const { text } = (await request.json()) as { text: string };
    const content =
      node.contentMarkdown || !node.contentLatex ? node.contentMarkdown : node.contentLatex;
    const hunks =
      content === text
        ? []
        : [{ start: 0, end: Array.from(content).length, removed: content, added: text }];
    return HttpResponse.json({ content, contentHash: await sha256Hex(content), hunks });
  }),

  http.patch('*/api/v1/projects/:projectId/outline/:nodeId', async ({ params, request }) => {
    if (mockRevisionConfig.patchDelayMs > 0) await delay(mockRevisionConfig.patchDelayMs);
    if (mockRevisionConfig.failPatch) {
      return problemResponse(500, 'Internal Server Error', new URL(request.url).pathname);
    }
    const node = db.outlineNodes.get(params.nodeId as string);
    if (!node || node.projectId !== params.projectId)
      return notFound('Outline node', new URL(request.url).pathname);
    const body = (await request.json()) as OutlineNodeUpdate & Record<string, unknown>;
    if (body.contentMarkdown === null) {
      return problemResponse(
        422,
        'contentMarkdown must not be null',
        new URL(request.url).pathname,
      );
    }
    const writesText = body.contentMarkdown != null || body.contentLatex != null;
    const storedText =
      body.contentMarkdown != null ? node.contentMarkdown : (node.contentLatex ?? '');
    const sentText = body.contentMarkdown ?? body.contentLatex ?? '';
    if (writesText && body.expectedContentHash != null) {
      // Mirrors the API: checked whenever the text is part of the request, even if identical.
      if (!/^[0-9a-f]{64}$/.test(body.expectedContentHash)) {
        return problemResponse(
          422,
          'expectedContentHash must be 64 lowercase hex characters',
          new URL(request.url).pathname,
        );
      }
      const stored = await sha256Hex(storedText);
      if (stored !== body.expectedContentHash) {
        return problemResponse(
          409,
          'The section changed since this edit was based on it',
          new URL(request.url).pathname,
          'Reload the section and apply the edit again.',
          'content_conflict',
          { currentContentHash: stored },
        );
      }
    }
    // Mirrors `OutlineService._guard_text_write`: a run is about to replace a changed text.
    if (writesText && sentText !== storedText) {
      if (node.status === 'drafting') {
        return problemResponse(
          409,
          'Conflict',
          new URL(request.url).pathname,
          'A run is generating this section.',
          'node_generating',
        );
      }
      const locks = node.contentLocked || body.contentLocked === true;
      if (!locks && laneRunsFor(node.projectId).some((run) => run.kind === 'full')) {
        return problemResponse(
          409,
          'Conflict',
          new URL(request.url).pathname,
          'A full run is queued or running for this project.',
          'run_active',
        );
      }
    }
    const forbidden = ['level', 'sectionNumber', 'cliKey', 'actualWords'].filter(
      (key) => key in body,
    );
    if (forbidden.length) {
      return problemResponse(
        422,
        `Server-derived fields cannot be set: ${forbidden.join(', ')}`,
        new URL(request.url).pathname,
      );
    }
    const scope = normalizeSourceScope(node, body);
    if ('error' in scope) {
      return problemResponse(422, scope.error, new URL(request.url).pathname);
    }
    const lock = normalizeContentLock(node, body);
    if ('error' in lock) {
      return problemResponse(lock.status, lock.error, new URL(request.url).pathname);
    }
    if (
      body.parentId &&
      body.parentId !== node.parentId &&
      db.outlineNodes.get(body.parentId)?.contentLocked
    ) {
      return problemResponse(
        409,
        `outline node ${body.parentId} is content-locked; unlock it before adding sections under it`,
        new URL(request.url).pathname,
      );
    }
    const updated: OutlineNode & { projectId: string } = {
      ...node,
      ...(body as Partial<OutlineNode>),
      ...scope,
      ...lock,
      actualWords:
        body.contentMarkdown != null
          ? body.contentMarkdown.trim().split(/\s+/).filter(Boolean).length
          : node.actualWords,
      updatedAt: db.now(),
    };
    delete (updated as { expectedContentHash?: unknown }).expectedContentHash;
    delete (updated as { editSession?: unknown }).editSession;
    db.outlineNodes.set(node.id, updated);
    if (body.parentId !== undefined || body.orderIndex != null) {
      // The server's move: both sibling groups renumbered contiguously.
      const rows = [...db.outlineNodes.values()]
        .filter((row) => row.projectId === node.projectId)
        .map((row) =>
          row.id === node.id
            ? { ...row, parentId: node.parentId, orderIndex: node.orderIndex }
            : row,
        );
      const placed = applyPlacement(rows, node.id, {
        parentId: updated.parentId,
        orderIndex: body.orderIndex ?? Number.MAX_SAFE_INTEGER,
      });
      for (const row of placed) db.outlineNodes.set(row.id, { ...row, projectId: node.projectId });
      renumberOutline(node.projectId);
    }
    if (body.contentMarkdown != null) reanchorComments(node.id, updated.contentMarkdown);
    if (body.contentMarkdown != null && body.contentMarkdown !== node.contentMarkdown) {
      await recordVersion(node, body.contentMarkdown, 'edit', null);
    }
    const saved = db.outlineNodes.get(node.id) ?? updated;
    const moved = body.parentId !== undefined || body.orderIndex != null;
    return HttpResponse.json(await withContentHash(db.withCommentCounts(stripProjectId(saved))), {
      headers: { ETag: moved ? db.bumpOutline(node.projectId) : db.outlineEtag(node.projectId) },
    });
  }),

  http.delete('*/api/v1/projects/:projectId/outline/:nodeId', ({ params, request }) => {
    const node = db.outlineNodes.get(params.nodeId as string);
    if (!node || node.projectId !== params.projectId)
      return notFound('Outline node', new URL(request.url).pathname);
    deleteOutlineSubtree(node.id);
    return new HttpResponse(null, {
      status: 204,
      headers: { ETag: db.bumpOutline(node.projectId) },
    });
  }),

  // Issue #185: a stand-in for `engine.outline.parse` + `merge` - one node per non-empty line,
  // nested by indentation, matched to current nodes by exact title.
  http.post('*/api/v1/projects/:projectId/outline/parse', async ({ params, request }) => {
    const projectId = params.projectId as string;
    if (!db.projects.has(projectId)) return notFound('Project', new URL(request.url).pathname);
    const body = (await request.json()) as { text?: string; fileId?: string };
    const text = body.text ?? (body.fileId ? '- Imported chapter' : '');
    const existing = db.outlineFlatForProject(projectId);
    const used = new Set<string>();
    type Draft = OutlineDraftNode & { children: OutlineDraftNode[] };
    const roots: Draft[] = [];
    const stack: { indent: number; node: Draft }[] = [];
    for (const raw of text.split('\n')) {
      const title = raw.trim().replace(/^(?:[-*•]|\d+(?:\.\d+)*[.)]?)\s+/, '');
      if (!title) continue;
      const indent = raw.length - raw.trimStart().length;
      const match = existing.find((node) => node.title === title && !used.has(node.id));
      if (match) used.add(match.id);
      const node: Draft = {
        id: match?.id ?? null,
        title,
        summary: '',
        targetPages: null,
        state: match ? 'matched' : 'added',
        renamedFrom: null,
        moved: false,
        children: [],
      };
      while (stack.length && (stack.at(-1)?.indent ?? 0) >= indent) stack.pop();
      (stack.at(-1)?.node.children ?? roots).push(node);
      stack.push({ indent, node });
    }
    for (const node of existing) {
      if (node.parentId === null && !used.has(node.id)) {
        roots.push({
          id: node.id,
          title: node.title,
          summary: node.summary,
          targetPages: node.targetPages,
          state: 'removed',
          renamedFrom: null,
          moved: false,
          children: [],
        });
      }
    }
    return HttpResponse.json(
      { nodes: roots, warnings: roots.length ? [] : ['empty'] },
      { headers: { ETag: db.outlineEtag(projectId) } },
    );
  }),

  // Issue #185: outline proposals. A stand-in for the `plan` run: the first read shows the chapters
  // still being planned, the second the finished proposal (two sections per chapter, or two new
  // sections under the proposed node).
  http.post('*/api/v1/projects/:projectId/outline/proposals', async ({ params, request }) => {
    const projectId = params.projectId as string;
    const project = db.projects.get(projectId);
    if (!project) return notFound('Project', new URL(request.url).pathname);
    const keyRequired = llmKeyRequiredProblem(request);
    if (keyRequired) return keyRequired;
    const body = (await request.json()) as { nodeId?: string; hint?: string };
    const runId = db.nextId();
    const run: Run = {
      id: runId,
      projectId,
      kind: 'plan',
      status: 'running',
      options: {
        outline: body.nodeId ? 'project' : 'generate',
        outputFormat: 'markdown',
        allowSubdivision: true,
        enableWebRag: false,
        auditBook: false,
        auditBookMode: 'warn',
        legacyTex: false,
        rebuildKb: false,
        failFastSchema: false,
        resume: false,
        exportTexOnly: false,
        llmModel: project.llmModel,
      },
      baseRunId: null,
      targetNodeId: body.nodeId ?? null,
      exitCode: null,
      error: null,
      totalTokens: null,
      totalCostUsd: null,
      resumable: true,
      retryable: false,
      queuedAt: db.now(),
      startedAt: db.now(),
      finishedAt: null,
      startedById: MOCK_USER.id,
    } as Run;
    db.runs.set(runId, run);
    db.proposalReads.set(runId, 0);
    return HttpResponse.json({ ...run, queuePosition: null }, { status: 202 });
  }),

  http.get('*/api/v1/projects/:projectId/outline/proposals/:runId', ({ params, request }) => {
    const projectId = params.projectId as string;
    const run = db.runs.get(params.runId as string);
    if (!run || run.kind !== 'plan' || run.projectId !== projectId) {
      return notFound('Proposal', new URL(request.url).pathname);
    }
    const reads = (db.proposalReads.get(run.id) ?? 0) + 1;
    db.proposalReads.set(run.id, reads);
    const done = run.status === 'cancelled' ? false : reads >= 2;
    if (done && run.status === 'running')
      db.runs.set(run.id, { ...run, status: 'succeeded', finishedAt: db.now() });
    const existing = db.outlineFlatForProject(projectId);
    const section = (title: string, index: number): OutlineDraftNode => ({
      id: null,
      title: `${title}: part ${index}`,
      summary: '',
      targetPages: 1,
      state: 'added',
      renamedFrom: null,
      moved: false,
      children: [],
    });
    let nodes: OutlineDraftNode[];
    if (run.targetNodeId) {
      nodes = existing
        .filter((node) => node.parentId === null)
        .map((node) => ({
          id: node.id,
          title: node.title,
          summary: node.summary,
          targetPages: node.targetPages,
          state: 'matched',
          renamedFrom: null,
          moved: false,
          children:
            node.id === run.targetNodeId && done
              ? [section(node.title, 1), section(node.title, 2)]
              : [],
        }));
    } else {
      nodes = ['Foundations', 'Methods', 'Applications'].map((title) => ({
        id: null,
        title,
        summary: `About ${title}.`,
        targetPages: 2,
        state: 'added',
        renamedFrom: null,
        moved: false,
        children: done ? [section(title, 1), section(title, 2)] : [],
      }));
    }
    const status = db.runs.get(run.id)?.status ?? run.status;
    return HttpResponse.json(
      { status, error: null, nodes: status === 'cancelled' ? [] : nodes },
      {
        headers: { ETag: db.outlineEtag(projectId) },
      },
    );
  }),

  // Issue #185: a proportional stand-in for `engine.outline.fit` (the top level sums to the budget).
  http.post('*/api/v1/projects/:projectId/outline/fit-budget', ({ params, request }) => {
    const projectId = params.projectId as string;
    const project = db.projects.get(projectId);
    if (!project) return notFound('Project', new URL(request.url).pathname);
    const rows = [...db.outlineNodes.values()].filter((node) => node.projectId === projectId);
    function fit(parentId: string | null, budget: number) {
      const siblings = rows.filter((node) => node.parentId === parentId);
      const sum = siblings.reduce((total, node) => total + node.targetPages, 0) || 1;
      for (const node of siblings) {
        const pages = Math.round((node.targetPages / sum) * budget * 10) / 10;
        db.outlineNodes.set(node.id, {
          ...node,
          targetPages: pages,
          wordBudget: Math.round(pages * 350),
        });
        fit(node.id, pages);
      }
    }
    fit(null, project.totalPagesBudget);
    const flat = db.outlineFlatForProject(projectId);
    return HttpResponse.json({
      items: flat,
      total: flat.length,
      limit: Math.max(flat.length, 1),
      offset: 0,
    });
  }),

  // Issue #113: one bulk clear of every content lock; idempotent, returns the whole outline.
  http.post('*/api/v1/projects/:projectId/outline/unlock-all', ({ params, request }) => {
    const projectId = params.projectId as string;
    if (!db.projects.has(projectId)) return notFound('Project', new URL(request.url).pathname);
    const now = db.now();
    for (const node of db.outlineNodes.values()) {
      if (node.projectId === projectId && node.contentLocked) {
        db.outlineNodes.set(node.id, { ...node, contentLocked: false, updatedAt: now });
      }
    }
    const flat = db.outlineFlatForProject(projectId);
    return HttpResponse.json({
      items: flat,
      total: flat.length,
      limit: Math.max(flat.length, 1),
      offset: 0,
    });
  }),

  http.post('*/api/v1/projects/:projectId/citation-checks', ({ params, request }) =>
    startCitationCheck(request, params.projectId as string),
  ),

  http.post('*/api/v1/projects/:projectId/digest-runs', ({ params, request }) =>
    startDigestRun(request, params.projectId as string),
  ),

  http.post('*/api/v1/projects/:projectId/alt-text-runs', ({ params, request }) =>
    startAltTextRun(request, params.projectId as string),
  ),

  http.post(
    '*/api/v1/projects/:projectId/outline/:nodeId/regenerate',
    async ({ params, request }) => {
      const body = (await request.json().catch(() => ({}))) as RegenerateRequest;
      return startRegenerate(
        request,
        params.projectId as string,
        params.nodeId as string,
        body.promptModifier ?? undefined,
      );
    },
  ),
];

// ---------------------------------------------------------------------------
// runs
// ---------------------------------------------------------------------------

const runHandlers = [
  http.get('*/api/v1/projects/:projectId/runs', ({ params, request }) => {
    const projectId = params.projectId as string;
    if (!db.projects.has(projectId)) return notFound('Project', new URL(request.url).pathname);
    const url = new URL(request.url);
    const statusFilter = url.searchParams.getAll('status');
    const kindFilter = url.searchParams.getAll('kind');
    const runs = [...db.runs.values()]
      .filter((run) => run.projectId === projectId)
      .filter((run) => statusFilter.length === 0 || statusFilter.includes(run.status))
      .filter((run) => kindFilter.length === 0 || kindFilter.includes(run.kind))
      .sort((a, b) => b.queuedAt.localeCompare(a.queuedAt))
      .map(withQueuePosition);
    return HttpResponse.json(paginate(runs, url));
  }),

  http.post('*/api/v1/projects/:projectId/runs', async ({ params, request }) => {
    const projectId = params.projectId as string;
    if (!db.projects.has(projectId)) return notFound('Project', new URL(request.url).pathname);
    const keyRequired = llmKeyRequiredProblem(request);
    if (keyRequired) return keyRequired;
    const admissionBlocker = queueAdmissionBlocker(false, laneRunsFor(projectId));
    if (admissionBlocker) {
      return problemResponse(409, admissionBlocker, new URL(request.url).pathname);
    }
    const body = (await request.json().catch(() => ({}))) as RunOptionsIn;
    if (
      body.legacyTex &&
      !body.unlockAll &&
      (body.outline ?? 'project') === 'project' &&
      db.outlineFlatForProject(projectId).some((node) => node.contentLocked)
    ) {
      return problemResponse(
        422,
        'legacyTex cannot be combined with content-locked sections (their text is Markdown); unlock them first or run without legacyTex',
        new URL(request.url).pathname,
      );
    }
    if (body.unlockAll) {
      // Issue #113: cleared only now, after every check above has passed.
      for (const node of db.outlineNodes.values()) {
        if (node.projectId === projectId && node.contentLocked) {
          db.outlineNodes.set(node.id, { ...node, contentLocked: false, updatedAt: db.now() });
        }
      }
    }
    const runId = db.nextId();
    const run: Run = {
      id: runId,
      projectId,
      kind: 'full',
      status: 'queued',
      options: {
        outline: body.outline ?? 'project',
        outputFormat: body.outputFormat ?? db.projects.get(projectId)?.outputFormat ?? 'markdown',
        allowSubdivision: body.allowSubdivision ?? true,
        enableWebRag: body.enableWebRag ?? false,
        auditBook: body.auditBook ?? false,
        auditBookMode: body.auditBookMode ?? 'warn',
        legacyTex: body.legacyTex ?? false,
        rebuildKb: false,
        failFastSchema: body.failFastSchema ?? false,
        resume: false,
        exportTexOnly: false,
        llmModel: body.llmModel ?? db.projects.get(projectId)?.llmModel ?? DEFAULT_MOCK_LLM_MODEL,
      },
      baseRunId: null,
      targetNodeId: null,
      exitCode: null,
      error: null,
      totalTokens: null,
      totalCostUsd: null,
      resumable: true,
      // Just queued, not `failed`/`cancelled` yet (issue #124).
      retryable: false,
      queuedAt: db.now(),
      startedAt: null,
      finishedAt: null,
      startedById: MOCK_USER.id,
      startedByName: MOCK_USER.displayName,
    };
    db.runs.set(runId, run);
    driveFakeRun(runId);
    return HttpResponse.json(withQueuePosition(run), { status: 202 });
  }),

  http.get('*/api/v1/runs/:runId', ({ params, request }) => {
    const run = db.runs.get(params.runId as string);
    if (!run) return notFound('Run', new URL(request.url).pathname);
    return HttpResponse.json(withQueuePosition(run));
  }),

  http.post('*/api/v1/runs/:runId/cancel', ({ params, request }) => {
    const run = db.runs.get(params.runId as string);
    if (!run) return notFound('Run', new URL(request.url).pathname);
    if (run.status === 'succeeded' || run.status === 'failed' || run.status === 'cancelled') {
      return problemResponse(
        409,
        'Run is already in a terminal state',
        new URL(request.url).pathname,
      );
    }
    const cancelled: Run = { ...run, status: 'cancelled', finishedAt: db.now() };
    db.runs.set(run.id, cancelled);
    // The lane's running slot may have just been freed (cancelling a `running` run) — let the
    // next queued run in this project's lane claim it (issue #134); a no-op if `run` was only
    // ever `queued` itself, or if the project's lane is still busy with something else.
    claimNextQueued(run.projectId);
    db.publishRunEvent(run.id, 'done', {
      seq: db.nextSeq(run.id),
      ts: db.now(),
      level: 'warn',
      stage: '',
      message: 'Run cancelled.',
    });
    return HttpResponse.json(withQueuePosition(cancelled), { status: 202 });
  }),

  http.get('*/api/v1/runs/:runId/events', ({ params, request }) => {
    const run = db.runs.get(params.runId as string);
    if (!run) return notFound('Run', new URL(request.url).pathname);
    const url = new URL(request.url);
    const afterSeq = Number(url.searchParams.get('afterSeq') ?? 0);
    const limit = Math.min(Math.max(Number(url.searchParams.get('limit') ?? 200), 1), 500);
    const matching = (db.runEvents.get(run.id) ?? []).filter((event) => event.seq > afterSeq);
    const items = matching.slice(0, limit);
    const page: RunEventPage = {
      items,
      total: matching.length,
      limit,
      afterSeq: items.at(-1)?.seq ?? afterSeq,
    };
    return HttpResponse.json(page);
  }),

  http.get('*/api/v1/runs/:runId/artifacts', ({ params, request }) => {
    const run = db.runs.get(params.runId as string);
    if (!run) return notFound('Run', new URL(request.url).pathname);
    const url = new URL(request.url);
    // `?kind=` (issue #129 review, fix 6) - mirrors `list_run_artifacts`'s own filter, applied
    // before pagination so a kind-scoped fetch (`ArtifactsList`'s per-kind queries) gets that
    // kind's own full page instead of racing every other kind for the same 200 rows.
    const kind = url.searchParams.get('kind');
    const all = db.runArtifacts.get(run.id) ?? [];
    const filtered = kind ? all.filter((artifact) => artifact.kind === kind) : all;
    return HttpResponse.json(paginate(filtered, url));
  }),

  http.get('*/api/v1/runs/:runId/artifacts/summary', ({ params, request }) => {
    const run = db.runs.get(params.runId as string);
    if (!run) return notFound('Run', new URL(request.url).pathname);
    const countsByKind: Record<string, number> = {};
    for (const artifact of db.runArtifacts.get(run.id) ?? []) {
      countsByKind[artifact.kind] = (countsByKind[artifact.kind] ?? 0) + 1;
    }
    return HttpResponse.json({ countsByKind });
  }),

  http.post('*/api/v1/runs/:runId/exports', async ({ params, request }) => {
    const baseRun = db.runs.get(params.runId as string);
    if (!baseRun) return notFound('Run', new URL(request.url).pathname);
    const keyRequired = llmKeyRequiredProblem(request);
    if (keyRequired) return keyRequired;
    if (baseRun.status !== 'succeeded' || !baseRun.resumable) {
      return problemResponse(
        409,
        'Base run is not succeeded, or its work dir is gone',
        new URL(request.url).pathname,
      );
    }
    const exportsAdmissionBlocker = queueAdmissionBlocker(true, laneRunsFor(baseRun.projectId));
    if (exportsAdmissionBlocker) {
      return problemResponse(409, exportsAdmissionBlocker, new URL(request.url).pathname);
    }
    const body = (await request.json()) as ExportRequest;
    const runId = db.nextId();
    const run: Run = {
      id: runId,
      projectId: baseRun.projectId,
      kind: 'export',
      // Mirrors `RunService.export` (`api/application/runs.py`): the base run's options carried
      // forward, with `outputFormat` overridden to the requested export format, `resume`/
      // `exportTexOnly` forced on, and `promptModifier` cleared.
      status: 'queued',
      options: {
        ...baseRun.options,
        outputFormat: body.format,
        resume: true,
        exportTexOnly: true,
        promptModifier: null,
      },
      baseRunId: baseRun.id,
      targetNodeId: null,
      exitCode: null,
      error: null,
      totalTokens: null,
      totalCostUsd: null,
      resumable: true,
      // An `export` run is never retryable (issue #124: only `kind === 'full'` is).
      retryable: false,
      queuedAt: db.now(),
      startedAt: null,
      finishedAt: null,
      startedById: MOCK_USER.id,
      startedByName: MOCK_USER.displayName,
    };
    db.runs.set(runId, run);
    driveFakeRun(runId);
    return HttpResponse.json(withQueuePosition(run), { status: 202 });
  }),

  http.post('*/api/v1/runs/:runId/retry', ({ params, request }) => {
    const baseRun = db.runs.get(params.runId as string);
    if (!baseRun) return notFound('Run', new URL(request.url).pathname);
    const keyRequired = llmKeyRequiredProblem(request);
    if (keyRequired) return keyRequired;
    if (baseRun.kind !== 'full') {
      return problemResponse(
        409,
        'Only a full run can be resumed; re-run regenerate/export instead',
        new URL(request.url).pathname,
      );
    }
    if (baseRun.status !== 'failed' && baseRun.status !== 'cancelled') {
      return problemResponse(
        409,
        baseRun.status === 'succeeded'
          ? 'Run succeeded; nothing to resume; use export/regenerate'
          : 'Run is still active; cancel it first',
        new URL(request.url).pathname,
      );
    }
    if (!baseRun.resumable) {
      return problemResponse(
        409,
        "Run's work directory no longer exists; start a full run",
        new URL(request.url).pathname,
      );
    }
    const retryAdmissionBlocker = queueAdmissionBlocker(true, laneRunsFor(baseRun.projectId));
    if (retryAdmissionBlocker) {
      return problemResponse(409, retryAdmissionBlocker, new URL(request.url).pathname);
    }
    const runId = db.nextId();
    const run: Run = {
      ...baseRun,
      id: runId,
      status: 'queued',
      options: { ...baseRun.options, resume: true, exportTexOnly: false, promptModifier: null },
      baseRunId: baseRun.id,
      targetNodeId: null,
      exitCode: null,
      error: null,
      totalTokens: null,
      totalCostUsd: null,
      resumable: true,
      retryable: false,
      queuedAt: db.now(),
      startedAt: null,
      finishedAt: null,
      startedById: MOCK_USER.id,
      startedByName: MOCK_USER.displayName,
    };
    db.runs.set(runId, run);
    driveFakeRun(runId);
    return HttpResponse.json(withQueuePosition(run), { status: 202 });
  }),
];

// ---------------------------------------------------------------------------
// comments (margin cards, issue #182)
// ---------------------------------------------------------------------------

/** Whole threads (root first, replies oldest first), ordered by root creation, optionally filtered like the API. */
function threadRows(rows: Comment[], url: URL): Comment[] {
  const kind = url.searchParams.get('kind');
  const status = url.searchParams.get('status');
  const roots = rows
    .filter((row) => row.parentId === null)
    .sort((a, b) => a.createdAt.localeCompare(b.createdAt) || a.id.localeCompare(b.id));
  const out: Comment[] = [];
  for (const root of roots) {
    const thread = rows
      .filter((row) => row.threadId === root.id)
      .sort((a, b) => a.createdAt.localeCompare(b.createdAt) || a.id.localeCompare(b.id));
    if (kind && !thread.some((row) => row.kind === kind)) continue;
    if (status) {
      const subject = kind ? thread.filter((row) => row.kind === kind) : [root];
      if (!subject.some((row) => row.status === status)) continue;
    }
    out.push(...thread);
  }
  return out;
}

/** The list endpoints leave a suggestion's heavy texts out (the project-wide one always, the node one once it is finished). */
function listRow(row: Comment, projectWide: boolean): Comment {
  if (row.kind !== 'suggestion') return row;
  const finished = ['accepted', 'rejected', 'failed', 'cancelled'].includes(row.status);
  if (!projectWide && !finished) return row;
  const { originalMarkdown: _o, replacementMarkdown: _r, ...payload } = row.payload;
  void _o;
  void _r;
  return { ...row, payload };
}

function commentPage(rows: Comment[], projectWide = false): Page<Comment> {
  const items = rows.map((row) => listRow(row, projectWide));
  return {
    items,
    total: items.filter((row) => row.parentId === null).length,
    limit: items.length,
    offset: 0,
  };
}

function projectNode(projectId: string, nodeId: string) {
  const node = db.outlineNodes.get(nodeId);
  return node && node.projectId === projectId ? node : undefined;
}

/** `CommentAnchorIn`'s rules, as the server enforces them (a 422 detail, or `null` when the anchor is fine). */
function anchorProblem(anchor: unknown): string | null {
  if (anchor === null || anchor === undefined) return null;
  if (typeof anchor !== 'object') return 'anchor must be an object';
  const raw = anchor as Record<string, unknown>;
  const extra = Object.keys(raw).filter(
    (key) => !['quote', 'prefix', 'suffix', 'start', 'end'].includes(key),
  );
  if (extra.length > 0) return `anchor has unknown fields: ${extra.join(', ')}`;
  if (typeof raw['quote'] !== 'string' || raw['quote'].length < 1) {
    return 'anchor.quote must not be empty';
  }
  const start = raw['start'] ?? null;
  const end = raw['end'] ?? null;
  if ((start === null) !== (end === null))
    return 'anchor start and end must both be set or both null';
  if (typeof start === 'number' && typeof end === 'number') {
    if (end - start !== Array.from(raw['quote']).length) {
      return 'anchor end - start must equal the quote length in code points';
    }
  }
  return null;
}

const commentHandlers = [
  http.get('*/api/v1/comments/:commentId', ({ params, request }) => {
    const comment = db.comments.get(params.commentId as string);
    if (!comment) return notFound('Comment', new URL(request.url).pathname);
    return HttpResponse.json(comment);
  }),

  http.get('*/api/v1/projects/:projectId/comments', ({ params, request }) => {
    const projectId = params.projectId as string;
    if (!db.projects.has(projectId)) return notFound('Project', new URL(request.url).pathname);
    const rows = [...db.comments.values()].filter((row) => row.projectId === projectId);
    return HttpResponse.json(commentPage(threadRows(rows, new URL(request.url)), true));
  }),

  // What stands behind each citation of a section (issue #367): seeded per node in
  // `db.citationEvidence`, else its ragCitations with no excerpt and no checks.
  http.get(
    '*/api/v1/projects/:projectId/outline/:nodeId/citation-evidence',
    ({ params, request }) => {
      const node = projectNode(params.projectId as string, params.nodeId as string);
      if (!node) return notFound('Outline node', new URL(request.url).pathname);
      const seeded = db.citationEvidence.get(node.id);
      const citations =
        seeded ??
        (node.ragCitations ?? []).map((citation) => ({ ...citation, excerpt: '', checks: [] }));
      return HttpResponse.json({ citations });
    },
  ),

  // A section's revision rounds (issue #310), each issue's card state as it is now.
  http.get('*/api/v1/projects/:projectId/outline/:nodeId/review-rounds', ({ params, request }) => {
    const node = projectNode(params.projectId as string, params.nodeId as string);
    if (!node) return notFound('Outline node', new URL(request.url).pathname);
    const rounds = (db.reviewRounds.get(node.id) ?? []).map((round) => ({
      ...round,
      issues: round.issues.map((issue) => {
        const card = issue.commentId ? db.comments.get(issue.commentId) : undefined;
        return {
          ...issue,
          commentStatus: card ? card.status : null,
          commentId: card ? card.id : null,
        };
      }),
    }));
    return HttpResponse.json({ rounds });
  }),

  // The book-wide review overview (issue #310), as `api/application/review_overview.py` builds it.
  http.get('*/api/v1/projects/:projectId/review', ({ params, request }) => {
    const projectId = params.projectId as string;
    if (!db.projects.has(projectId)) return notFound('Project', new URL(request.url).pathname);
    const open = [...db.comments.values()].filter(
      (row) =>
        row.projectId === projectId &&
        row.kind === 'review' &&
        row.parentId === null &&
        (row.status === 'open' || row.status === 'orphaned'),
    );
    const severity = (row: Comment) => (row.payload['severity'] === 'major' ? 'major' : 'minor');
    const type = (row: Comment) => {
      const value = row.payload['type'];
      return typeof value === 'string' && value.trim() ? value.trim() : 'other';
    };
    const order = (row: Comment) =>
      [severity(row) === 'major' ? 0 : 1, row.anchor?.start ?? -1, row.createdAt] as const;
    const firstByNode = new Map<string, Comment>();
    const byType = new Map<string, { major: number; minor: number }>();
    for (const row of open) {
      const known = firstByNode.get(row.nodeId);
      const [s1, p1, c1] = order(row);
      if (!known) firstByNode.set(row.nodeId, row);
      else {
        const [s2, p2, c2] = order(known);
        if (s1 < s2 || (s1 === s2 && (p1 < p2 || (p1 === p2 && c1 < c2))))
          firstByNode.set(row.nodeId, row);
      }
      const family = type(row).split(':')[0]!.trim().toLowerCase() || 'other';
      const counts = byType.get(family) ?? { major: 0, minor: 0 };
      counts[severity(row)] += 1;
      byType.set(family, counts);
    }
    return HttpResponse.json({
      sections: [...firstByNode.entries()].map(([nodeId, row]) => ({
        nodeId,
        firstIssue: {
          commentId: row.id,
          type: type(row),
          severity: severity(row),
          description: ((text) =>
            text.length <= 280 ? text : `${text.slice(0, 279).trimEnd()}\u2026`)(
            row.bodyMarkdown.split(/\s+/).filter(Boolean).join(' '),
          ),
        },
      })),
      types: [...byType.entries()]
        .map(([t, c]) => ({ type: t, ...c }))
        .sort(
          (a, b) =>
            b.major + b.minor - (a.major + a.minor) ||
            b.major - a.major ||
            a.type.localeCompare(b.type),
        ),
      // Issue #386 (A3b): the citations by chip status, by the editor's own rule.
      citations: citationCountsFor(projectId, open),
    });
  }),

  http.get('*/api/v1/projects/:projectId/outline/:nodeId/comments', ({ params, request }) => {
    const node = projectNode(params.projectId as string, params.nodeId as string);
    if (!node) return notFound('Outline node', new URL(request.url).pathname);
    const rows = [...db.comments.values()].filter((row) => row.nodeId === node.id);
    return HttpResponse.json(commentPage(threadRows(rows, new URL(request.url))));
  }),

  http.post(
    '*/api/v1/projects/:projectId/outline/:nodeId/comments',
    async ({ params, request }) => {
      const instance = new URL(request.url).pathname;
      const node = projectNode(params.projectId as string, params.nodeId as string);
      if (!node) return notFound('Outline node', instance);
      const body = (await request.json()) as CommentCreate;
      const badAnchor = anchorProblem(body.anchor);
      if (badAnchor) return problemResponse(422, 'Validation Failed', instance, badAnchor);
      if (!body.bodyMarkdown || !body.bodyMarkdown.trim()) {
        return problemResponse(
          422,
          'Validation Failed',
          instance,
          'bodyMarkdown must not be blank',
        );
      }
      const now = db.now();
      const id = db.nextId();
      if (body.parentId) {
        const parent = db.comments.get(body.parentId);
        if (!parent || parent.nodeId !== node.id) return notFound('Comment', instance);
        if (parent.kind === 'suggestion') {
          return problemResponse(
            409,
            'Conflict',
            instance,
            'replies under a suggestion are not allowed',
          );
        }
        const root = db.comments.get(parent.threadId) ?? parent;
        const status =
          root.status === 'resolved'
            ? root.anchor && root.anchor.start == null
              ? 'orphaned'
              : 'open'
            : root.status;
        if (status !== root.status) {
          for (const row of db.comments.values()) {
            if (row.threadId === root.id)
              db.comments.set(row.id, { ...row, status, updatedAt: now });
          }
        }
        const reply: Comment = {
          id,
          projectId: node.projectId,
          nodeId: node.id,
          kind: 'comment',
          authorId: MOCK_USER.id,
          authorName: MOCK_USER.displayName,
          anchor: root.anchor,
          status,
          threadId: root.id,
          parentId: root.id,
          bodyMarkdown: body.bodyMarkdown,
          payload: {},
          createdAt: now,
          updatedAt: now,
          editedAt: null,
        };
        db.comments.set(id, reply);
        return HttpResponse.json(reply, { status: 201 });
      }
      let anchor: Comment['anchor'] = null;
      let status: Comment['status'] = 'open';
      if (body.anchor) {
        const resolved = resolveAnchor(node.contentMarkdown, body.anchor);
        anchor = resolved;
        if (resolved.start === null) status = 'orphaned';
      }
      const comment: Comment = {
        id,
        projectId: node.projectId,
        nodeId: node.id,
        kind: 'comment',
        authorId: MOCK_USER.id,
        authorName: MOCK_USER.displayName,
        anchor,
        status,
        threadId: id,
        parentId: null,
        bodyMarkdown: body.bodyMarkdown,
        payload: {},
        createdAt: now,
        updatedAt: now,
        editedAt: null,
      };
      db.comments.set(id, comment);
      return HttpResponse.json(comment, { status: 201 });
    },
  ),

  http.patch('*/api/v1/comments/:commentId', async ({ params, request }) => {
    const instance = new URL(request.url).pathname;
    const comment = db.comments.get(params.commentId as string);
    if (!comment) return notFound('Comment', instance);
    if (comment.authorId !== MOCK_USER.id || comment.kind !== 'comment') {
      return problemResponse(403, 'Forbidden', instance, 'only the author can edit a comment');
    }
    const body = (await request.json()) as { bodyMarkdown: string };
    if (!body.bodyMarkdown.trim()) {
      return problemResponse(422, 'Validation Failed', instance, 'bodyMarkdown must not be blank');
    }
    const now = db.now();
    const updated = { ...comment, bodyMarkdown: body.bodyMarkdown, editedAt: now, updatedAt: now };
    db.comments.set(comment.id, updated);
    return HttpResponse.json(updated);
  }),

  http.delete('*/api/v1/comments/:commentId', ({ params, request }) => {
    const instance = new URL(request.url).pathname;
    const comment = db.comments.get(params.commentId as string);
    if (!comment) return notFound('Comment', instance);
    if (comment.authorId !== null && comment.authorId !== MOCK_USER.id) {
      return problemResponse(403, 'Forbidden', instance, 'only the author can delete a comment');
    }
    for (const row of [...db.comments.values()]) {
      if (row.id === comment.id || (comment.parentId === null && row.threadId === comment.id)) {
        db.comments.delete(row.id);
      }
    }
    return new HttpResponse(null, { status: 204 });
  }),

  http.post('*/api/v1/comments/:commentId/resolve', async ({ params, request }) => {
    const instance = new URL(request.url).pathname;
    const comment = db.comments.get(params.commentId as string);
    if (!comment) return notFound('Comment', instance);
    if (comment.parentId !== null || comment.kind === 'suggestion') {
      return problemResponse(
        409,
        'Conflict',
        instance,
        'only a comment or review thread can be resolved',
      );
    }
    const body = (await request.json().catch(() => ({}))) as { resolved?: boolean };
    const resolved = body.resolved ?? true;
    const now = db.now();
    const status: Comment['status'] = resolved
      ? 'resolved'
      : comment.anchor && comment.anchor.start == null
        ? 'orphaned'
        : 'open';
    for (const row of [...db.comments.values()]) {
      if (row.threadId === comment.id && row.kind !== 'suggestion') {
        db.comments.set(row.id, { ...row, status, updatedAt: now });
      }
    }
    return HttpResponse.json(db.comments.get(comment.id));
  }),
];

// ---------------------------------------------------------------------------
// revisions and suggestions (the copilot, issue #182 phase 4)
// ---------------------------------------------------------------------------

const MAX_INSTRUCTION_CHARS = 4000;
const MAX_SECTION_CHARS = 60_000;
const MAX_REVISIONS_PER_USER = 3;

function allParams(
  params: RevisionCreate['params'],
): Required<NonNullable<RevisionCreate['params']>> {
  return {
    moreProofs: params?.moreProofs ?? false,
    moreExamples: params?.moreExamples ?? false,
    moreRigorous: params?.moreRigorous ?? false,
    shorter: params?.shorter ?? false,
    longer: params?.longer ?? false,
    citeSources: params?.citeSources ?? false,
    fixIssueIds: params?.fixIssueIds ?? [],
    addressCommentIds: params?.addressCommentIds ?? [],
  };
}

function setSuggestion(id: string, patch: (row: Comment) => Comment): Comment | undefined {
  const row = db.comments.get(id);
  if (!row) return undefined;
  const next = patch(row);
  db.comments.set(id, next);
  return next;
}

function terminalEventOf(status: Comment['status']): 'done' | 'failed' | 'cancelled' {
  return status === 'failed' ? 'failed' : status === 'cancelled' ? 'cancelled' : 'done';
}

/** Plays a revision's timeline: retrieve -> revise -> diff -> pending (or the failure the instruction asks for). */
function driveFakeRevision(
  id: string,
  original: string,
  range: { start: number; end: number } | null,
  request: { instruction: string; params: ReturnType<typeof allParams> },
): void {
  const step = mockRevisionConfig.stepMs;
  const running = () => db.comments.get(id)?.status === 'running';
  const progress = (stage: string, message: string, payload: Record<string, unknown>) => {
    if (running()) db.publishSuggestionProgress(id, stage, message, payload);
  };
  const later = (callback: () => void, delay: number) =>
    scheduleFakeRunStep(() => {
      if (running()) callback();
    }, delay);

  progress('retrieve', 'Searching the sources of the section', { phase: 'start' });
  later(() => {
    progress('retrieve', 'Found 3 relevant passages', { phase: 'done', count: 3 });
    progress('revise', 'Asking the model to revise the text', { phase: 'start', model: 'mock' });
  }, step);
  // "slow" never finishes by itself (cancel it); "fail" ends in a provider timeout.
  if (/\bslow\b/i.test(request.instruction)) return;
  if (/\bfail\b/i.test(request.instruction)) {
    later(() => {
      const row = setSuggestion(id, (current) => ({
        ...current,
        status: 'failed',
        updatedAt: db.now(),
        payload: {
          ...current.payload,
          finishedAt: db.now(),
          error: { code: 'llm_timeout', message: 'The language model took too long.' },
        },
      }));
      db.publishSuggestionTerminal(id, 'failed', { status: 'failed', suggestion: row });
    }, 2 * step);
    return;
  }
  later(() => {
    progress('revise', 'The model answered', { phase: 'done' });
    progress('diff', 'Comparing the revision with the original', { phase: 'start' });
  }, 2 * step);
  later(() => {
    const revision = fakeRevise(original, range, request);
    progress('diff', `${revision.hunks.length} changes`, {
      phase: 'done',
      hunks: revision.hunks.length,
    });
    const row = setSuggestion(id, (current) => ({
      ...current,
      status: 'pending',
      bodyMarkdown: revision.summary,
      updatedAt: db.now(),
      payload: {
        ...current.payload,
        originalMarkdown: original,
        replacementMarkdown: revision.replacement,
        hunks: revision.hunks,
        anchor: current.anchor,
        summary: revision.summary,
        changesMade: revision.changesMade,
        warnings: revision.warnings,
        droppedCitations: revision.droppedCitations,
        usage: { totalTokens: 1840, costUsd: 0.004 },
        finishedAt: db.now(),
      },
    }));
    db.publishSuggestionTerminal(id, 'done', { status: 'pending', suggestion: row });
  }, 3 * step);
}

/**
 * The mock proofread: typography of the text (or the range) as the engine's deterministic layer
 * does it for a few rules - a spaced hyphen as a dash, straight double quotes, doubled spaces - one
 * hunk per correction, kind `typography`. Text without any of them has nothing to correct.
 */
export function fakeProofread(original: string, range: { start: number; end: number } | null) {
  const from = range?.start ?? 0;
  const to = range?.end ?? original.length;
  const hunks: { start: number; end: number; removed: string; added: string; kind: string }[] = [];
  const rules: [RegExp, (m: RegExpExecArray) => string][] = [
    [/(?<=\S) - (?=\S)/g, () => ' – '],
    [/"([^"\n]{1,200})"/g, (m) => `“${m[1]}”`],
    [/(?<=\S) {2,}(?=\S)/g, () => ' '],
  ];
  for (const [pattern, replace] of rules) {
    pattern.lastIndex = from;
    for (
      let m = pattern.exec(original);
      m && m.index + m[0].length <= to;
      m = pattern.exec(original)
    ) {
      const start = m.index;
      const end = start + m[0].length;
      if (!hunks.some((h) => h.start < end && start < h.end)) {
        hunks.push({ start, end, removed: m[0], added: replace(m), kind: 'typography' });
      }
    }
  }
  hunks.sort((a, b) => a.start - b.start);
  let replacement = original;
  for (const hunk of [...hunks].reverse()) {
    replacement = replacement.slice(0, hunk.start) + hunk.added + replacement.slice(hunk.end);
  }
  return { hunks, replacement };
}

function driveFakeProofread(
  id: string,
  original: string,
  range: { start: number; end: number } | null,
): void {
  const step = mockRevisionConfig.stepMs;
  const running = () => db.comments.get(id)?.status === 'running';
  const progress = (stage: string, message: string, payload: Record<string, unknown>) => {
    if (running()) db.publishSuggestionProgress(id, stage, message, payload);
  };
  progress('revise', 'Proofreading', { phase: 'start' });
  scheduleFakeRunStep(() => {
    if (!running()) return;
    const proofread = fakeProofread(original, range);
    progress('revise', 'Proofread ready', { phase: 'done', hunks: proofread.hunks.length });
    progress('diff', `${proofread.hunks.length} changes`, {
      phase: 'done',
      hunks: proofread.hunks.length,
    });
    const row = setSuggestion(id, (current) => ({
      ...current,
      status: 'pending',
      updatedAt: db.now(),
      payload: {
        ...current.payload,
        originalMarkdown: original,
        replacementMarkdown: proofread.replacement,
        hunks: proofread.hunks,
        anchor: current.anchor,
        summary: '',
        changesMade: [],
        warnings: [],
        droppedCitations: [],
        usage: { totalTokens: 600, costUsd: 0.001 },
        finishedAt: db.now(),
      },
    }));
    db.publishSuggestionTerminal(id, 'done', { status: 'pending', suggestion: row });
  }, 2 * step);
}

const revisionHandlers = [
  http.post(
    '*/api/v1/projects/:projectId/outline/:nodeId/proofread',
    async ({ params, request }) => {
      const instance = new URL(request.url).pathname;
      const node = projectNode(params.projectId as string, params.nodeId as string);
      if (!node) return notFound('Outline node', instance);
      const keyRequired = llmKeyRequiredProblem(request);
      if (keyRequired) return keyRequired;
      const all = [...db.outlineNodes.values()].filter((n) => n.projectId === node.projectId);
      const leaves: OutlineNode[] = [];
      const collect = (current: OutlineNode) => {
        const kids = all
          .filter((n) => n.parentId === current.id)
          .sort((a, b) => a.orderIndex - b.orderIndex);
        if (kids.length === 0) leaves.push(current);
        kids.forEach(collect);
      };
      collect(node);
      const busy = (leaf: OutlineNode) =>
        [...db.comments.values()].some(
          (row) => row.nodeId === leaf.id && row.kind === 'suggestion' && row.status === 'running',
        );
      const blocked = (leaf: OutlineNode): [string, string] | null =>
        leaf.contentMarkdown.trim() === ''
          ? ['This section has no text to proofread.', 'section_empty']
          : leaf.status === 'drafting'
            ? ['A run is generating this section.', 'node_generating']
            : busy(leaf)
              ? ['A revision of this section is already running.', 'revision_in_progress']
              : null;
      const targets = leaves.filter((leaf) => blocked(leaf) === null);
      const ownReason = leaves.length === 1 && leaves[0]!.id === node.id ? blocked(node) : null;
      if (ownReason) return problemResponse(409, 'Conflict', instance, ownReason[0], ownReason[1]);
      if (targets.length === 0)
        return problemResponse(
          409,
          'Conflict',
          instance,
          'There is no section text to proofread here.',
          'section_empty',
        );
      const suggestions: Comment[] = [];
      for (const leaf of targets) {
        const now = db.now();
        const id = db.nextId();
        const row: Comment = {
          id,
          projectId: node.projectId,
          nodeId: leaf.id,
          kind: 'suggestion',
          authorId: MOCK_USER.id,
          authorName: MOCK_USER.displayName,
          anchor: null,
          status: 'running',
          threadId: id,
          parentId: null,
          bodyMarkdown: '',
          payload: {
            verb: 'proofread',
            scope: 'section',
            instruction: '',
            params: allParams(undefined),
            threadId: null,
            baseContentHash: await sha256Hex(leaf.contentMarkdown),
            model: 'mock-model',
            startedAt: now,
          },
          createdAt: now,
          updatedAt: now,
          editedAt: null,
        };
        db.comments.set(id, row);
        driveFakeProofread(id, leaf.contentMarkdown, null);
        suggestions.push(row);
      }
      return HttpResponse.json({ suggestions }, { status: 202 });
    },
  ),

  http.post(
    '*/api/v1/projects/:projectId/outline/:nodeId/revisions',
    async ({ params, request }) => {
      const instance = new URL(request.url).pathname;
      const node = projectNode(params.projectId as string, params.nodeId as string);
      if (!node) return notFound('Outline node', instance);
      const body = (await request.json()) as RevisionCreate;
      const verb = body.verb ?? 'revise';
      const scope = body.scope ?? 'section';
      const instruction = body.instruction ?? '';
      const invalid = (detail: string) =>
        problemResponse(422, 'Validation Failed', instance, detail);

      if (instruction.length > MAX_INSTRUCTION_CHARS) return invalid('instruction is too long');
      const badAnchor = anchorProblem(body.anchor);
      if (badAnchor) return invalid(badAnchor);
      const proofread = verb === 'proofread';
      if (proofread && body.threadId) return invalid('a proofread takes no threadId');
      if (
        proofread &&
        (instruction ||
          Object.values(allParams(body.params)).some((value) =>
            Array.isArray(value) ? value.length > 0 : value === true,
          ))
      )
        return invalid('a proofread takes no instruction or parameters');
      if (verb === 'rewrite') {
        const extras =
          scope === 'range' ||
          body.anchor ||
          body.threadId ||
          Object.values(allParams(body.params)).some((value) =>
            Array.isArray(value) ? value.length > 0 : value === true,
          );
        if (extras) return invalid('only an instruction is allowed with rewrite');
        const response = await startRegenerate(
          request,
          node.projectId,
          node.id,
          instruction || undefined,
        );
        if (response.status !== 202) return response;
        const run = (await response.clone().json()) as Run;
        return HttpResponse.json({ kind: 'run', runId: run.id, run }, { status: 202 });
      }

      const full = allParams(body.params);
      if (full.shorter && full.longer) return invalid('shorter and longer cannot both be set');
      // The server adds the thread's root to one of the lists: 25 in total per list.
      const threadRow = body.threadId ? db.comments.get(body.threadId) : undefined;
      const fixCount = full.fixIssueIds.length + (threadRow?.kind === 'review' ? 1 : 0);
      const addressCount = full.addressCommentIds.length + (threadRow?.kind === 'comment' ? 1 : 0);
      if (fixCount > 25 || addressCount > 25) return invalid('at most 25 ids per list');
      if (
        !proofread &&
        instruction.trim() === '' &&
        !body.threadId &&
        !Object.values(full).some((v) => (Array.isArray(v) ? v.length > 0 : v === true))
      ) {
        return invalid('nothing to do: give an instruction or choose an option');
      }
      if (scope === 'section' && body.anchor) return invalid('a section revision takes no anchor');
      const rows = [...db.comments.values()].filter((row) => row.nodeId === node.id);
      for (const id of full.fixIssueIds) {
        const row = rows.find((candidate) => candidate.id === id);
        if (!row || row.kind !== 'review' || row.parentId !== null)
          return invalid('fixIssueIds must be review cards of this section');
      }
      for (const id of full.addressCommentIds) {
        const row = rows.find((candidate) => candidate.id === id);
        if (!row || row.kind !== 'comment' || row.parentId !== null)
          return invalid('addressCommentIds must be comment threads of this section');
      }
      const thread = body.threadId ? rows.find((row) => row.id === body.threadId) : undefined;
      if (body.threadId && (!thread || thread.parentId !== null || thread.kind === 'suggestion')) {
        return invalid('threadId must be a comment or review thread of this section');
      }
      const anchorIn = body.anchor ?? (scope === 'range' ? thread?.anchor : null) ?? null;
      if (scope === 'range' && !anchorIn) return invalid('a range revision needs an anchor');

      const conflict = (detail: string, code: string, status = 409) =>
        problemResponse(
          status,
          status === 429 ? 'Too Many Requests' : 'Conflict',
          instance,
          detail,
          code,
        );
      const keyRequired = llmKeyRequiredProblem(request);
      if (keyRequired) return keyRequired;
      if (node.status === 'drafting')
        return conflict('A run is generating this section.', 'node_generating');
      if (node.contentMarkdown.trim() === '')
        return conflict('This section has no text to revise.', 'section_empty');
      if (!proofread && scope === 'section' && node.contentMarkdown.length > MAX_SECTION_CHARS)
        return conflict(
          'This section is too long to revise at once; select a passage.',
          'section_too_large',
        );
      if (rows.some((row) => row.kind === 'suggestion' && row.status === 'running'))
        return conflict('A revision of this section is already running.', 'revision_in_progress');
      if (
        [...db.comments.values()].filter(
          (row) =>
            row.kind === 'suggestion' && row.status === 'running' && row.authorId === MOCK_USER.id,
        ).length >= MAX_REVISIONS_PER_USER
      )
        return conflict('You already have revisions running.', 'too_many_revisions', 429);

      let anchor: Comment['anchor'] = null;
      let range: { start: number; end: number } | null = null;
      if (scope === 'range' && anchorIn) {
        const resolved = resolveAnchor(node.contentMarkdown, anchorIn);
        if (resolved.start === null || resolved.end === null)
          return conflict('The selected text no longer matches the section.', 'anchor_orphaned');
        anchor = resolved;
        range = { start: resolved.start, end: resolved.end };
      }

      const now = db.now();
      const id = db.nextId();
      const baseContentHash = await sha256Hex(node.contentMarkdown);
      const row: Comment = {
        id,
        projectId: node.projectId,
        nodeId: node.id,
        kind: 'suggestion',
        authorId: MOCK_USER.id,
        authorName: MOCK_USER.displayName,
        anchor: thread && scope === 'range' ? thread.anchor : anchor,
        status: 'running',
        threadId: thread ? thread.id : id,
        parentId: thread ? thread.id : null,
        bodyMarkdown: '',
        payload: {
          verb,
          scope,
          instruction,
          params: full,
          threadId: thread ? thread.id : null,
          baseContentHash,
          model: 'mock-model',
          startedAt: now,
        },
        createdAt: now,
        updatedAt: now,
        editedAt: null,
      };
      db.comments.set(id, row);
      if (proofread) {
        driveFakeProofread(id, node.contentMarkdown, range);
        return HttpResponse.json({ kind: 'suggestion', suggestion: row }, { status: 202 });
      }
      // A thread's own text is what the copilot is asked to act on when nothing else was said.
      driveFakeRevision(id, node.contentMarkdown, range, {
        instruction: instruction || thread?.bodyMarkdown || '',
        params: full,
      });
      return HttpResponse.json({ kind: 'suggestion', suggestion: row }, { status: 202 });
    },
  ),

  http.post('*/api/v1/suggestions/:suggestionId/reject', ({ params, request }) => {
    const instance = new URL(request.url).pathname;
    const row = db.comments.get(params.suggestionId as string);
    if (!row || row.kind !== 'suggestion') return notFound('Suggestion', instance);
    if (row.status !== 'pending')
      return problemResponse(
        409,
        'Conflict',
        instance,
        'Only a pending suggestion can be rejected.',
        'not_pending',
      );
    const next = setSuggestion(row.id, (current) => ({
      ...current,
      status: 'rejected',
      updatedAt: db.now(),
      payload: { ...current.payload, rejectedAt: db.now(), rejectedBy: MOCK_USER.id },
    }));
    return HttpResponse.json(next);
  }),

  http.post('*/api/v1/suggestions/:suggestionId/cancel', ({ params, request }) => {
    const instance = new URL(request.url).pathname;
    const row = db.comments.get(params.suggestionId as string);
    if (!row || row.kind !== 'suggestion') return notFound('Suggestion', instance);
    if (row.authorId !== MOCK_USER.id)
      return problemResponse(
        403,
        'Forbidden',
        instance,
        'Only the person who started it can cancel.',
      );
    if (row.status === 'cancelled') return HttpResponse.json(row);
    if (row.status !== 'running')
      return problemResponse(
        409,
        'Conflict',
        instance,
        'The revision is not running.',
        'not_running',
      );
    const next = setSuggestion(row.id, (current) => ({
      ...current,
      status: 'cancelled',
      updatedAt: db.now(),
      payload: { ...current.payload, finishedAt: db.now(), cancelledBy: MOCK_USER.id },
    }));
    db.publishSuggestionTerminal(row.id, 'cancelled', { status: 'cancelled', suggestion: next });
    return HttpResponse.json(next);
  }),

  http.post('*/api/v1/suggestions/:suggestionId/accept', async ({ params, request }) => {
    if (mockRevisionConfig.acceptDelayMs > 0) await delay(mockRevisionConfig.acceptDelayMs);
    const instance = new URL(request.url).pathname;
    const row = db.comments.get(params.suggestionId as string);
    if (!row || row.kind !== 'suggestion') return notFound('Suggestion', instance);
    const body = ((await request.json().catch(() => null)) ?? {}) as SuggestionAccept;
    const node = db.outlineNodes.get(row.nodeId);
    if (!node) return notFound('Outline node', instance);
    const payload = row.payload as {
      originalMarkdown?: string;
      hunks?: { start: number; end: number; removed: string; added: string }[];
      scope?: string;
      threadId?: string | null;
      params?: { fixIssueIds?: string[]; addressCommentIds?: string[] };
    };
    const hunks = payload.hunks ?? [];
    if (body.hunkIndexes) {
      const unique = new Set(body.hunkIndexes);
      if (
        body.hunkIndexes.length === 0 ||
        unique.size !== body.hunkIndexes.length ||
        body.hunkIndexes.some((i) => i < 0 || i >= hunks.length) ||
        payload.scope === 'range'
      ) {
        return problemResponse(422, 'Validation Failed', instance, 'invalid hunkIndexes');
      }
    }
    if (row.status !== 'pending')
      return problemResponse(
        409,
        'Conflict',
        instance,
        'The suggestion is not pending.',
        'not_pending',
      );
    if (hunks.length === 0) {
      // Nothing to change (issue #434): the text stays; what it settles is dismissed, with the
      // copilot's explanation as an authorless reply in each settled thread.
      const now = db.now();
      const accepted = setSuggestion(row.id, (current) => ({
        ...current,
        status: 'accepted',
        updatedAt: now,
        payload: {
          ...current.payload,
          acceptedAt: now,
          acceptedBy: MOCK_USER.id,
          appliedHunks: null,
        },
      }));
      const settle = new Set<string>([
        ...(row.parentId ? [row.threadId] : []),
        ...(payload.params?.fixIssueIds ?? []),
        ...(payload.params?.addressCommentIds ?? []),
      ]);
      for (const root of [...db.comments.values()]) {
        if (!settle.has(root.id) || root.nodeId !== row.nodeId || root.parentId !== null) continue;
        if (root.status === 'resolved' || (root.kind !== 'comment' && root.kind !== 'review'))
          continue;
        db.comments.set(root.id, {
          ...root,
          status: 'resolved',
          updatedAt: now,
          payload: root.kind === 'review' ? { ...root.payload, dismissed: true } : root.payload,
        });
        if (row.bodyMarkdown && root.id !== row.threadId) {
          const replyId = crypto.randomUUID();
          db.comments.set(replyId, {
            id: replyId,
            projectId: root.projectId,
            nodeId: root.nodeId,
            kind: 'comment',
            parentId: root.id,
            threadId: root.id,
            authorId: null,
            authorName: null,
            anchor: null,
            status: 'open',
            bodyMarkdown: row.bodyMarkdown,
            payload: { suggestionId: row.id, acceptedBy: MOCK_USER.id },
            createdAt: now,
            updatedAt: now,
            editedAt: null,
          });
        }
      }
      return HttpResponse.json({
        suggestion: accepted,
        node: await withContentHash(db.withCommentCounts(stripProjectId(node))),
      });
    }
    if (node.status === 'drafting')
      return problemResponse(
        409,
        'Conflict',
        instance,
        'A run is generating this section.',
        'node_generating',
      );
    // A full run that is queued or running would overwrite an unlocked section.
    if (!node.contentLocked && laneRunsFor(node.projectId).some((run) => run.kind === 'full')) {
      return problemResponse(
        409,
        'Conflict',
        instance,
        'A full run is queued or running for this project.',
        'run_active',
      );
    }
    const stored = await sha256Hex(node.contentMarkdown);
    if (body.expectedContentHash && body.expectedContentHash !== stored) {
      return problemResponse(
        409,
        'Conflict',
        instance,
        'The section changed since you last saw it.',
        'content_conflict',
        { currentContentHash: stored },
      );
    }
    const chosen = body.hunkIndexes ? body.hunkIndexes.map((i) => hunks[i]!) : hunks;
    const text = applyHunksTo(payload.originalMarkdown ?? '', chosen, node.contentMarkdown);
    if (text === null) {
      return problemResponse(
        409,
        'Conflict',
        instance,
        'The text changed since this was suggested.',
        'stale',
      );
    }
    const now = db.now();
    const updated: OutlineNode & { projectId: string } = {
      ...node,
      contentMarkdown: text,
      actualWords: text.trim().split(/\s+/).filter(Boolean).length,
      updatedAt: now,
    };
    db.outlineNodes.set(node.id, updated);
    const accepted = setSuggestion(row.id, (current) => ({
      ...current,
      status: 'accepted',
      updatedAt: now,
      payload: {
        ...current.payload,
        acceptedAt: now,
        acceptedBy: MOCK_USER.id,
        appliedHunks: body.hunkIndexes ?? null,
      },
    }));
    // Only an accept of everything settles the thread and the issues it was asked to address.
    if (!body.hunkIndexes) {
      const settle = new Set<string>([
        ...(payload.threadId ? [payload.threadId] : []),
        ...(payload.params?.fixIssueIds ?? []),
        ...(payload.params?.addressCommentIds ?? []),
      ]);
      for (const other of [...db.comments.values()]) {
        if (settle.has(other.threadId) && other.kind !== 'suggestion') {
          db.comments.set(other.id, { ...other, status: 'resolved', updatedAt: now });
        }
      }
    }
    reanchorComments(node.id, text);
    return HttpResponse.json({
      suggestion: accepted,
      node: await withContentHash(db.withCommentCounts(stripProjectId(updated))),
    });
  }),
];

const suggestionStreamHandler = sse<{
  progress: SuggestionProgress;
  done: SuggestionTerminal;
  failed: SuggestionTerminal;
  cancelled: SuggestionTerminal;
}>('*/api/v1/suggestions/:suggestionId/events/stream', ({ params, client, request }) => {
  const id = params.suggestionId as string;
  const row = db.comments.get(id);
  if (!row || row.kind !== 'suggestion') {
    client.error();
    return;
  }
  const last = Number(request.headers.get('last-event-id') ?? 0);
  const events = db.suggestionEvents.get(id) ?? [];
  for (const event of events) {
    if (event.seq > last) client.send({ id: String(event.seq), event: 'progress', data: event });
  }
  if (row.status !== 'running') {
    client.send({
      id: String(events.length + 1),
      event: terminalEventOf(row.status),
      data: { status: row.status, suggestion: row },
    });
    client.close();
    return;
  }
  const stop = db.onSuggestionEvent(id, (event) => {
    if ('terminal' in event) {
      client.send({
        id: String((db.suggestionEvents.get(id)?.length ?? 0) + 1),
        event: event.terminal,
        data: event.data as SuggestionTerminal,
      });
      client.close();
      stop();
    } else {
      client.send({ id: String(event.seq), event: 'progress', data: event });
    }
  });
  request.signal.addEventListener('abort', stop);
});

const streamHandler = sse<Record<'log' | 'stage' | 'section' | 'done', RunEvent>>(
  '*/api/v1/runs/:runId/events/stream',
  ({ params, client, request }) => {
    const runId = params.runId as string;
    if (!db.runs.has(runId)) {
      client.error();
      return;
    }
    const url = new URL(request.url);
    const lastEventId = Number(
      url.searchParams.get('lastEventId') ?? request.headers.get('last-event-id') ?? 0,
    );

    for (const event of db.runEvents.get(runId) ?? []) {
      if (event.seq > lastEventId) {
        client.send({ id: String(event.seq), event: 'log', data: event });
      }
    }

    const unsubscribe = db.onRunEvent(runId, (event, name) => {
      client.send({ id: String(event.seq), event: name, data: event });
      if (name === 'done') client.close();
    });
    request.signal.addEventListener('abort', unsubscribe);
  },
);

/**
 * `POST /projects/{id}/search` (issue #292). A stand-in for the server's hybrid search: every
 * paragraph sharing a word of four letters or more with the query, as a passage found by meaning
 * (offsets into `contentMarkdown`, which are UTF-16 indices as in the API).
 */
const searchHandlers = [
  http.post('*/api/v1/projects/:projectId/search', async ({ params, request }) => {
    const projectId = params.projectId as string;
    if (!db.projects.has(projectId)) return notFound('Project', new URL(request.url).pathname);
    const { query, limit = 20 } = (await request.json()) as { query: string; limit?: number };
    const sections = db
      .outlineFlatForProject(projectId)
      .filter((node) => node.contentMarkdown.trim());
    const words = query
      .toLowerCase()
      .split(/\s+/)
      .filter((word) => word.length >= 4);
    const results = [];
    if (query.trim().length >= 3) {
      for (const node of sections) {
        for (const match of node.contentMarkdown.matchAll(/[^\n]+(?:\n[^\n]+)*/g)) {
          const text = match[0];
          if (!words.some((word) => text.toLowerCase().includes(word))) continue;
          results.push({
            nodeId: node.id,
            sectionNumber: node.sectionNumber,
            title: node.title,
            start: match.index,
            end: match.index + text.length,
            snippet: text.replace(/\s+/g, ' ').slice(0, 300),
            score: 1 / (61 + results.length),
            match: 'meaning' as const,
          });
        }
      }
    }
    return HttpResponse.json({
      results: results.slice(0, limit),
      index: { state: 'ready', sections: sections.length, indexed: sections.length },
    });
  }),
];

export const handlers = [
  ...searchHandlers,
  ...systemHandlers,
  ...citationHandlers,
  ...authHandlers,
  ...fileHandlers,
  ...projectHandlers,
  ...memberHandlers,
  ...accountHandlers,
  ...notificationHandlers,
  ...libraryHandlers,
  ...provenanceHandlers,
  ...digestHandlers,
  ...altTextHandlers,
  ...sourceHandlers,
  ...figureHandlers,
  ...outlineHandlers,
  ...commentHandlers,
  ...revisionHandlers,
  ...runHandlers,
  streamHandler,
  suggestionStreamHandler,
];

export type { Problem };

import type {
  AccessRequest,
  Account,
  Comment,
  Notification,
  LibraryDecision,
  LibraryEntry,
  LibraryPreview,
  BookProvenance,
  ChapterDigest,
  FileDto,
  Invite,
  InviteDomain,
  Member,
  MemberRole,
  OutlineNode,
  OutlineNodeTree,
  Project,
  LastRun,
  ProjectSummary,
  Run,
  RunArtifact,
  RunEvent,
  Source,
  SourceFigure,
  SuggestionProgress,
  ReviewRound,
  SectionVersionDetail,
  UsageRow,
} from '@/api/types';
import type { CitationEvidence } from '@/features/editor/lib/citation-evidence';

/** Project metadata only — `sourcesCount` is counted from the sources table on read. */
export type ProjectRow = Omit<Project, 'sourcesCount'>;

/** What the mock signed-in user may do in a project they own (the API's owner row of
 * `ROLE_CAPABILITIES`): everything. */
export const OWNER_ACCESS: Pick<Project, 'myRole' | 'can'> = {
  myRole: 'owner',
  can: {
    comment: true,
    resolveOwn: true,
    resolve: true,
    dismissReview: true,
    suggest: true,
    acceptSuggestions: true,
    edit: true,
    sources: true,
    run: true,
    cancelRuns: true,
    settings: true,
    duplicate: true,
    share: true,
    delete: true,
    transfer: true,
    usage: true,
  },
};

type Role = NonNullable<Project['myRole']>;
type Capability = keyof Project['can'];

/** The API's `ROLE_CAPABILITIES` (`api/application/access.py`) for the mock API's projects: the
 * app itself never derives `can` from a role, only these mocks stand in for the server. */
const ROLE_CAPABILITIES: Record<Role, readonly Capability[]> = {
  owner: Object.keys(OWNER_ACCESS.can) as Capability[],
  editor: (Object.keys(OWNER_ACCESS.can) as Capability[]).filter(
    (cap) => !['share', 'delete', 'transfer', 'usage'].includes(cap),
  ),
  reviewer: ['comment', 'resolveOwn', 'suggest'],
  reader: [],
};

/** `myRole`/`can` of a project the mock user holds `role` in. */
export function accessFor(role: Role): Pick<Project, 'myRole' | 'can'> {
  const allowed = new Set(ROLE_CAPABILITIES[role]);
  const can = Object.fromEntries(
    (Object.keys(OWNER_ACCESS.can) as Capability[]).map((cap) => [cap, allowed.has(cap)]),
  ) as Project['can'];
  return { myRole: role, can };
}

interface RunEventListener {
  (event: RunEvent, name: 'log' | 'stage' | 'section' | 'done'): void;
}

/** Drops the `projectId` field this in-memory store attaches to rows for filtering, before returning a DTO. */
export function stripProjectId<T extends { projectId: string }>(row: T): Omit<T, 'projectId'> {
  const dto: Omit<T, 'projectId'> & { projectId?: string } = { ...row };
  delete dto.projectId;
  return dto;
}

/** Pace of the mock copilot's progress events; tests set it to a few milliseconds. */
export const mockRevisionConfig = {
  stepMs: 700,
  /** Extra latency of the accept endpoint and of content PATCHes: tests and browser checks widen race windows with it. */
  acceptDelayMs: 0,
  patchDelayMs: 0,
  /** Content PATCHes answer 500 (a save that fails). */
  failPatch: false,
  /**
   * A node GET answers with the node as it was when the request arrived, this many ms later: a read
   * that overlaps a save and lands after it (what an invalidation during a save produces).
   */
  nodeGetDelayMs: 0,
};

export type SuggestionTerminalEvent = 'done' | 'failed' | 'cancelled';
interface SuggestionListener {
  (event: SuggestionProgress | { terminal: SuggestionTerminalEvent; data: unknown }): void;
}

/** A one-time link the mock API handed out (issue #348). */
export interface MockLink {
  kind: 'password' | 'invite';
  email: string;
  userId?: string;
  projectId?: string;
  inviteId?: string;
  role?: MemberRole;
}

class MockDatabase {
  files = new Map<string, FileDto>();
  projects = new Map<string, ProjectRow>();
  /** Members of each project besides its owner (issue #341). */
  members = new Map<string, Member[]>();
  sources = new Map<string, Source & { projectId: string }>();
  /** Figures mined from sources (issue #187), by figure id. */
  figures = new Map<string, SourceFigure & { projectId: string }>();
  outlineNodes = new Map<string, OutlineNode & { projectId: string }>();
  /** Soft-deleted outline rows (issue #185): `PUT /outline` revives one by id. */
  deletedOutlineNodes = new Map<string, OutlineNode & { projectId: string }>();
  /** How often each outline proposal's draft was read (the mock plan run finishes on the 2nd). */
  proposalReads = new Map<string, number>();
  /** Each project's outline version (the `ETag` of `GET/PUT /outline`, issue #185). */
  outlineVersions = new Map<string, number>();

  bumpOutline(projectId: string): string {
    const next = (this.outlineVersions.get(projectId) ?? 0) + 1;
    this.outlineVersions.set(projectId, next);
    return `"${next}"`;
  }

  outlineEtag(projectId: string): string {
    return `"${this.outlineVersions.get(projectId) ?? 0}"`;
  }
  comments = new Map<string, Comment>();
  /** A section's revision rounds (issue #310, `node_review_rounds`), by node id. */
  reviewRounds = new Map<string, ReviewRound[]>();
  /** What runs and copilot requests consumed (issue #364): the rows `GET /usage` & co. filter. */
  usageRows: UsageRow[] = [];
  /** A section's history (issue #364, `section_versions`), oldest first, by node id. */
  sectionVersions = new Map<string, SectionVersionDetail[]>();
  /** Issue #367: a section's citation evidence (`GET .../citation-evidence`), by node id. */
  citationEvidence = new Map<string, CitationEvidence[]>();
  runs = new Map<string, Run>();
  runEvents = new Map<string, RunEvent[]>();
  /** Progress events of mock revisions (the real API persists them in `revision_events`). */
  suggestionEvents = new Map<string, SuggestionProgress[]>();
  private suggestionListeners = new Map<string, Set<SuggestionListener>>();
  runArtifacts = new Map<string, RunArtifact[]>();
  /** Per-user LLM key state behind `GET /auth/me` / `PUT|DELETE /auth/me/llm-key` (never the key itself, like the real API). */
  llmKey: { last4: string; updatedAt: string } | null = null;
  llmKeyConfigurable = true;
  llmKeyPolicy: 'optional' | 'required' = 'optional';
  /** Issue #348: whether the mock user is an administrator, whether the deployment uses invite
   * links, the projects' pending invites, and every one-time link by token. */
  isAdmin = false;
  invitesEnabled = true;
  /** Issue #355: the domains invites are limited to (`ACCOUNT_EMAIL_DOMAINS`; empty = any). */
  inviteDomains: InviteDomain[] = [];
  /** Issue #355: requests for an account from the public page, newest last. */
  accessRequests: AccessRequest[] = [];
  /** Issue #383: the mock user's stored notifications, newest first. */
  notifications: Notification[] = [];
  /** Issue #375: what a library preview answers, the imports made, the "no file yet" entries. */
  libraryPreview: LibraryPreview | null = null;
  libraryImports: LibraryDecision[][] = [];
  libraryEntries: LibraryEntry[] = [];
  /** Issue #384: what the book's record answers, when a test sets it. */
  provenance: BookProvenance | null = null;
  /** Issue #449: chapter digests by chapter id. */
  digests = new Map<string, ChapterDigest>();
  /** Issue #459: whether the system drafted a figure's text alternative, by figure key. */
  altDrafted = new Map<string, boolean>();
  /** A status the next text-alternative save fails with (tests), then cleared. */
  altSaveFailure: number | null = null;
  /** The next digest save fails with this status (a test sets it). */
  digestSaveFailure: number | null = null;
  invites = new Map<string, Invite[]>();
  links = new Map<string, MockLink>();
  createdAccounts: Account[] = [];
  deactivatedAccounts = new Set<string>();
  private runListeners = new Map<string, Set<RunEventListener>>();

  reset(): void {
    this.members.clear();
    this.files.clear();
    this.projects.clear();
    this.sources.clear();
    this.figures.clear();
    this.outlineNodes.clear();
    this.deletedOutlineNodes.clear();
    this.outlineVersions.clear();
    this.proposalReads.clear();
    this.comments.clear();
    this.reviewRounds.clear();
    this.usageRows = [];
    this.sectionVersions.clear();
    this.citationEvidence.clear();
    this.runs.clear();
    this.runEvents.clear();
    this.suggestionEvents.clear();
    this.suggestionListeners.clear();
    this.runArtifacts.clear();
    this.runListeners.clear();
    this.llmKey = null;
    this.llmKeyConfigurable = true;
    this.llmKeyPolicy = 'optional';
    this.isAdmin = false;
    this.invitesEnabled = true;
    this.inviteDomains = [];
    this.accessRequests = [];
    this.notifications = [];
    this.libraryPreview = null;
    this.libraryImports = [];
    this.libraryEntries = [];
    this.provenance = null;
    this.digests.clear();
    this.altDrafted.clear();
    this.altSaveFailure = null;
    this.digestSaveFailure = null;
    this.invites.clear();
    this.links.clear();
    this.createdAccounts = [];
    this.deactivatedAccounts.clear();
  }

  nextId(): string {
    return crypto.randomUUID();
  }

  now(): string {
    return new Date().toISOString();
  }

  sourcesForProject(projectId: string): Source[] {
    return [...this.sources.values()]
      .filter((source) => source.projectId === projectId)
      .map((source) => this.sourceDto(source));
  }

  /** A source as the API returns it: `figuresCount` counts its kept figures. */
  sourceDto(source: Source & { projectId: string }): Source {
    const figuresCount = this.figuresOfSource(source.id).filter(
      (figure) => !figure.excluded,
    ).length;
    return { ...stripProjectId(source), ownWork: source.ownWork ?? false, figuresCount };
  }

  /** A source's figures in reading order (page/slide, then position). */
  figuresOfSource(sourceId: string): (SourceFigure & { projectId: string })[] {
    return [...this.figures.values()]
      .filter((figure) => figure.sourceId === sourceId)
      .sort((a, b) => (a.number ?? 0) - (b.number ?? 0) || a.key.localeCompare(b.key));
  }

  /**
   * The badge counts the real API derives from `node_comments` (`openCommentCount`,
   * `pendingSuggestionCount`, and the open review issues by severity).
   */
  withCommentCounts<T extends OutlineNode>(node: T): T {
    let open = 0;
    let pending = 0;
    let major = 0;
    let minor = 0;
    for (const comment of this.comments.values()) {
      if (comment.nodeId !== node.id) continue;
      const isOpenRoot =
        comment.parentId === null && (comment.status === 'open' || comment.status === 'orphaned');
      if (comment.kind === 'comment' && isOpenRoot) open += 1;
      if (comment.kind === 'review' && isOpenRoot) {
        if (comment.payload['severity'] === 'major') major += 1;
        else minor += 1;
      }
      if (
        comment.kind === 'suggestion' &&
        (comment.status === 'running' || comment.status === 'pending')
      )
        pending += 1;
    }
    return {
      ...node,
      openCommentCount: open,
      pendingSuggestionCount: pending,
      openMajorIssueCount: major,
      openMinorIssueCount: minor,
    };
  }

  outlineFlatForProject(projectId: string): OutlineNode[] {
    return [...this.outlineNodes.values()]
      .filter((node) => node.projectId === projectId)
      .map(stripProjectId)
      .map((node) => this.withCommentCounts(node))
      .sort((a, b) => a.sectionNumber.localeCompare(b.sectionNumber, undefined, { numeric: true }));
  }

  outlineTreeForProject(projectId: string): OutlineNodeTree[] {
    const flat = this.outlineFlatForProject(projectId);
    const byParent = new Map<string | null, OutlineNode[]>();
    for (const node of flat) {
      const siblings = byParent.get(node.parentId) ?? [];
      siblings.push(node);
      byParent.set(node.parentId, siblings);
    }
    function build(parentId: string | null): OutlineNodeTree[] {
      return (byParent.get(parentId) ?? [])
        .sort((a, b) => a.orderIndex - b.orderIndex)
        .map((node) => ({ ...node, children: build(node.id) }));
    }
    return build(null);
  }

  /** Gives the mock user `role` in a seeded project (role tests, issue #341). */
  setRole(id: string, role: NonNullable<Project['myRole']>): void {
    const row = this.projects.get(id);
    if (row) this.projects.set(id, { ...row, ...accessFor(role) });
  }

  getProject(id: string): Project | undefined {
    const row = this.projects.get(id);
    if (!row) return undefined;
    return { ...row, sourcesCount: this.sourcesForProject(id).length };
  }

  getProjectSummary(id: string): ProjectSummary | undefined {
    const row = this.projects.get(id);
    if (!row) return undefined;
    return {
      id: row.id,
      ownerId: row.ownerId,
      ownerName: row.ownerName,
      title: row.title,
      subtitle: row.subtitle,
      authors: row.authors,
      topic: row.topic,
      targetAudience: row.targetAudience,
      totalPagesBudget: row.totalPagesBudget,
      sourcesCount: this.sourcesForProject(id).length,
      outlineNodeCount: this.outlineFlatForProject(id).length,
      lastRunId: row.lastRunId ?? null,
      lastRun: this.lastRunOf(row.lastRunId ?? null),
      createdAt: row.createdAt,
      updatedAt: row.updatedAt,
      myRole: row.myRole,
      can: row.can,
    };
  }

  private lastRunOf(runId: string | null): LastRun | null {
    const run = runId ? this.runs.get(runId) : undefined;
    if (!run) return null;
    const { status, queuedAt, startedAt, finishedAt, totalCostUsd } = run;
    return { status, queuedAt, startedAt, finishedAt, totalCostUsd };
  }

  listProjectSummaries(): ProjectSummary[] {
    return [...this.projects.keys()]
      .map((id) => this.getProjectSummary(id))
      .filter((project): project is ProjectSummary => project !== undefined)
      .sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
  }

  touchProject(id: string): void {
    const row = this.projects.get(id);
    if (row) this.projects.set(id, { ...row, updatedAt: this.now() });
  }

  onRunEvent(runId: string, listener: RunEventListener): () => void {
    const listeners = this.runListeners.get(runId) ?? new Set();
    listeners.add(listener);
    this.runListeners.set(runId, listeners);
    return () => listeners.delete(listener);
  }

  publishRunEvent(
    runId: string,
    name: 'log' | 'stage' | 'section' | 'done',
    event: RunEvent,
  ): void {
    const events = this.runEvents.get(runId) ?? [];
    events.push(event);
    this.runEvents.set(runId, events);
    for (const listener of this.runListeners.get(runId) ?? []) {
      listener(event, name);
    }
  }

  onSuggestionEvent(suggestionId: string, listener: SuggestionListener): () => void {
    const listeners = this.suggestionListeners.get(suggestionId) ?? new Set();
    listeners.add(listener);
    this.suggestionListeners.set(suggestionId, listeners);
    return () => listeners.delete(listener);
  }

  publishSuggestionProgress(
    suggestionId: string,
    stage: string,
    message: string,
    payload: Record<string, unknown> = {},
    level = 'info',
  ): void {
    const events = this.suggestionEvents.get(suggestionId) ?? [];
    const event: SuggestionProgress = {
      seq: events.length + 1,
      ts: this.now(),
      stage,
      level,
      message,
      payload,
    };
    events.push(event);
    this.suggestionEvents.set(suggestionId, events);
    for (const listener of this.suggestionListeners.get(suggestionId) ?? []) listener(event);
  }

  publishSuggestionTerminal(
    suggestionId: string,
    terminal: SuggestionTerminalEvent,
    data: unknown,
  ): void {
    for (const listener of this.suggestionListeners.get(suggestionId) ?? [])
      listener({ terminal, data });
  }

  nextSeq(runId: string): number {
    return (this.runEvents.get(runId) ?? []).length + 1;
  }
}

export const db = new MockDatabase();

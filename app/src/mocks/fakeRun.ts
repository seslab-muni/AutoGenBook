import { setAlt } from './alt-texts';
import { db } from './db';
import type { Run, RunArtifact } from '@/api/types';

/**
 * Every real `setTimeout` handle any in-flight `driveFakeRun` chain is
 * currently waiting on. A test whose assertions stop watching a run before
 * its timeline finishes (e.g. one that only checks the transient "queued"/
 * "drafting" state, or one that fails/times out mid-`waitFor`) used to leave
 * that chain's remaining callbacks armed on the real timer queue with
 * nothing left to cancel them - each is a cheap no-op once `db.reset()`
 * (`seedDatabase`, called in every test's `beforeEach`) makes `db.runs.get`
 * return `undefined` for a run id from a torn-down test, but they still
 * occupy the same real event-loop `setTimeout` queue every *other* real
 * timer in the process shares (React Query's own `refetchInterval` polling
 * included), so they were a source of CI-only flakiness under load rather
 * than a hazard to any single test's own correctness. `resetFakeRuns`
 * (called from `src/test/setup.ts`'s `afterEach`) clears them all between
 * tests so no test ever starts with the previous one's leftovers still
 * ticking.
 */
const pendingTimers = new Set<ReturnType<typeof setTimeout>>();

export function resetFakeRuns(): void {
  for (const timer of pendingTimers) clearTimeout(timer);
  pendingTimers.clear();
}

export function scheduleFakeRunStep(callback: () => void, delayMs: number): void {
  const timer = setTimeout(() => {
    pendingTimers.delete(timer);
    callback();
  }, delayMs);
  pendingTimers.add(timer);
}

function isProjectBusy(projectId: string): boolean {
  return [...db.runs.values()].some(
    (run) => run.projectId === projectId && run.status === 'running',
  );
}

const TERMINAL_STATUSES = new Set<Run['status']>(['succeeded', 'failed', 'cancelled']);

/**
 * Starts `projectId`'s oldest still-`queued` run if the project's single running slot is free
 * (issue #134: one running run per project, `db.runs` iterates in creation order so the first
 * match is the oldest by `queuedAt`) — a no-op otherwise. Called once, 300ms after a run is
 * created (`driveFakeRun`), and again whenever a run leaves the running state (finishes here, or
 * is cancelled directly by `handlers.ts`'s cancel handler), so the lane's FIFO keeps draining on
 * its own the way `SqlAlchemyRunQueue.claim`'s per-project gate does against the real queue.
 */
export function claimNextQueued(projectId: string): void {
  if (isProjectBusy(projectId)) return;
  const next = [...db.runs.values()].find(
    (run) => run.projectId === projectId && run.status === 'queued',
  );
  if (next) startRun(next.id);
}

/**
 * Schedules `runId`'s project lane to be (re-)checked shortly after `runId` is created — it
 * starts immediately if the lane is free, or stays `queued` until `claimNextQueued` picks it up
 * once whatever's running finishes. Fire-and-forget: callers observe progress via
 * `db.onRunEvent` / polling `db.runEvents`.
 */
export function driveFakeRun(runId: string): void {
  const run = db.runs.get(runId);
  if (!run) return;
  scheduleFakeRunStep(() => claimNextQueued(run.projectId), 300);
}

/**
 * Drives a just-claimed `Run` through `running -> succeeded`, emitting
 * `stage`/`log`/`section`/`done` events like the real worker + CLI would
 * (`api/worker`, `autogenbook/orchestrator.py`), and mutates the target
 * node's content/status on a `regenerate_section` run. Claims the project's
 * next queued run (if any) once this one reaches a terminal status.
 */
function startRun(runId: string): void {
  const claimed = db.runs.get(runId);
  if (!claimed) return;
  const timeline = buildTimeline(claimed);
  let index = 0;

  function step(): void {
    const run = db.runs.get(runId);
    if (!run || run.status === 'cancelled') return;

    const entry = timeline[index];
    if (!entry) return;
    index += 1;

    if (entry.status) {
      db.runs.set(runId, {
        ...run,
        status: entry.status,
        startedAt: entry.status === 'running' && !run.startedAt ? db.now() : run.startedAt,
        finishedAt:
          entry.status === 'succeeded' || entry.status === 'failed' ? db.now() : run.finishedAt,
        totalTokens: entry.status === 'succeeded' ? 128_450 : run.totalTokens,
        totalCostUsd: entry.status === 'succeeded' ? 1.82 : run.totalCostUsd,
      });
      if (TERMINAL_STATUSES.has(entry.status)) {
        claimNextQueued(run.projectId);
      }
    }

    if (entry.event) {
      db.publishRunEvent(runId, entry.event.name, {
        seq: db.nextSeq(runId),
        ts: db.now(),
        level: entry.event.level ?? 'info',
        stage: entry.event.stage ?? '',
        message: entry.event.message,
        payload: entry.event.payload ?? null,
      });
    }

    if (entry.onComplete) {
      entry.onComplete();
    }

    if (index < timeline.length) {
      scheduleFakeRunStep(step, entry.delayMs);
    }
  }

  scheduleFakeRunStep(step, 0);
}

interface TimelineEntry {
  delayMs: number;
  status?: Run['status'];
  event?: {
    name: 'log' | 'stage' | 'section' | 'done';
    message: string;
    level?: string;
    stage?: string;
    payload?: Record<string, unknown>;
  };
  onComplete?: () => void;
}

function buildTimeline(run: Run): TimelineEntry[] {
  if (run.kind === 'regenerate_section' && run.targetNodeId) {
    const nodeId = run.targetNodeId;
    // The real worker's `"section"` events carry `nodeKey` (== `OutlineNode.cliKey`), not the
    // node's own id — emit the same shape here so `use-run-stream.ts`'s `rememberSectionNode`
    // populates `sectionNodeIds` the way it would against the real API.
    const nodeKey = db.outlineNodes.get(nodeId)?.cliKey ?? nodeId;
    return [
      {
        delayMs: 400,
        status: 'running',
        event: { name: 'stage', stage: 'drafting', message: 'Regenerating section.' },
      },
      {
        delayMs: 900,
        event: {
          name: 'section',
          stage: 'drafting',
          message: 'Section regenerated.',
          payload: { nodeKey },
        },
        onComplete: () => completeNode(nodeId),
      },
      {
        delayMs: 0,
        status: 'succeeded',
        event: { name: 'done', stage: 'drafting', message: 'Run succeeded.' },
      },
    ];
  }

  if (run.kind === 'citation_check') {
    const keys = checkedNodes(run);
    return [
      {
        delayMs: 300,
        status: 'running',
        event: { name: 'stage', stage: 'check', message: 'Checking citations.' },
      },
      ...keys.map((nodeId, i) => ({
        delayMs: 300,
        event: {
          name: 'log' as const,
          stage: 'check',
          message: `${i + 1}/${keys.length} Checked the citations of section '${db.outlineNodes.get(nodeId)?.title ?? nodeId}'`,
        },
        onComplete: () => recordEvidence(nodeId),
      })),
      {
        delayMs: 0,
        status: 'succeeded',
        event: { name: 'done', stage: 'check', message: 'Citation check finished.' },
      },
    ];
  }

  if (run.kind === 'alt_text') {
    // Issue #459: each figure asked for gets a drafted text alternative.
    const keys = run.options.figureKeys ?? [];
    return [
      {
        delayMs: 300,
        status: 'running',
        event: { name: 'stage', stage: 'alt', message: 'Drafting text alternatives.' },
      },
      ...keys.map((key, i) => ({
        delayMs: 300,
        event: {
          name: 'log' as const,
          stage: 'alt',
          message: `${i + 1}/${keys.length} Drafted the text alternative of figure ${key}`,
        },
        onComplete: () =>
          setAlt(run.projectId, key, `Three boxes in a row for ${key}.`, 'drafted', true),
      })),
      {
        delayMs: 0,
        status: 'succeeded',
        event: { name: 'done', stage: 'alt', message: 'Text alternatives drafted.' },
      },
    ];
  }

  if (run.kind === 'digest') {
    // Issue #449: each chapter asked for gets a drafted summary and one key term pointing to its first section.
    const chapters = (run.options.digestKeys ?? [])
      .map((key) =>
        [...db.outlineNodes.values()].find(
          (n) => n.projectId === run.projectId && !n.parentId && n.cliKey === key,
        ),
      )
      .filter((n): n is NonNullable<typeof n> => Boolean(n));
    return [
      {
        delayMs: 300,
        status: 'running',
        event: { name: 'stage', stage: 'digest', message: 'Summarising chapters.' },
      },
      ...chapters.map((chapter, i) => ({
        delayMs: 300,
        event: {
          name: 'log' as const,
          stage: 'digest',
          message: `${i + 1}/${chapters.length} Summarised chapter '${chapter.title}'`,
        },
        onComplete: () => draftDigest(chapter.id),
      })),
      {
        delayMs: 0,
        status: 'succeeded',
        event: { name: 'done', stage: 'digest', message: 'Summaries drafted.' },
      },
    ];
  }

  if (run.kind === 'export') {
    // Shorter than the other timelines below (still two visibly distinct steps for anyone
    // driving this by hand against the mocks in `pnpm dev`) - `export-dialog.test.tsx`'s own
    // "swaps to a download link" test has to sit through this real delay plus a couple of the
    // dialog's 400ms `refetchInterval` polls on top, entirely on real timers (issue #124 PR
    // #125/#126's CI-only flake), so keeping it short buys real margin against a slow runner
    // without proportionally shrinking every other timeline's pacing too.
    return [
      {
        delayMs: 150,
        status: 'running',
        event: { name: 'stage', stage: 'export', message: 'Rendering LaTeX/PDF export.' },
      },
      {
        delayMs: 350,
        status: 'succeeded',
        event: { name: 'done', stage: 'export', message: 'Export succeeded.' },
        onComplete: () => appendExportArtifact(run),
      },
    ];
  }

  const nodeIds = db.outlineFlatForProject(run.projectId).map((node) => node.id);
  const entries: TimelineEntry[] = [
    {
      delayMs: 400,
      status: 'running',
      event: { name: 'stage', stage: 'planning', message: 'Building document graph from outline.' },
    },
    {
      delayMs: 700,
      event: { name: 'stage', stage: 'drafting', message: 'Drafting leaf sections.' },
    },
  ];
  for (const nodeId of nodeIds) {
    // See the `regenerate_section` branch above: `nodeKey` (== `cliKey`), not `nodeId`, is what
    // the real worker sends.
    const nodeKey = db.outlineNodes.get(nodeId)?.cliKey ?? nodeId;
    entries.push({
      delayMs: 500,
      event: {
        name: 'section',
        stage: 'drafting',
        message: `Section drafted.`,
        payload: { nodeKey },
      },
      onComplete: () => completeNode(nodeId),
    });
  }
  entries.push(
    {
      delayMs: 500,
      event: { name: 'stage', stage: 'assembly', message: 'Assembling Markdown output.' },
    },
    {
      delayMs: 0,
      status: 'succeeded',
      event: { name: 'done', stage: 'assembly', message: 'Run succeeded.' },
    },
  );
  return entries;
}

function completeNode(nodeId: string): void {
  const node = db.outlineNodes.get(nodeId);
  if (!node) return;
  // `compiled`, not `review_ready`: the real worker's graph-import step
  // (`api/application/graph_import.py`) sets `NodeStatus.COMPILED` once it
  // folds a finished run's `sections/*.md` back into a node - `review_ready`
  // is reserved for a human reviewer marking a section reviewed and is never
  // set automatically by any backend code path.
  db.outlineNodes.set(nodeId, {
    ...node,
    status: 'compiled',
    actualWords: node.wordBudget,
    contentMarkdown: node.contentMarkdown || `*(Drafted by the fake run for "${node.title}".)*`,
    updatedAt: db.now(),
  });
}

const EXPORT_FILES = {
  pdf: { filename: 'book.pdf', contentType: 'application/pdf', sizeBytes: 1_048_576 },
  tex: { filename: 'book.tex', contentType: 'text/x-tex', sizeBytes: 65_536 },
  docx: {
    filename: 'book.docx',
    contentType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    sizeBytes: 524_288,
  },
} as const;

function appendExportArtifact(run: Run): void {
  const format =
    run.options.outputFormat === 'pdf'
      ? 'pdf'
      : run.options.outputFormat === 'docx'
        ? 'docx'
        : 'tex';
  const { filename, contentType, sizeBytes } = EXPORT_FILES[format];
  const artifacts: RunArtifact[] = db.runArtifacts.get(run.id) ?? [];
  const fileId = `${run.id}-artifact-${format}`;
  artifacts.push({
    kind: format,
    relativePath: filename,
    fileId,
    filename,
    sizeBytes,
    contentType,
  });
  db.runArtifacts.set(run.id, artifacts);
  db.files.set(fileId, {
    id: fileId,
    filename,
    contentType,
    sizeBytes,
    sha256: fileId,
    kind: 'artifact',
    kbEligible: false,
    createdAt: db.now(),
  });
}

/** The sections a `citation_check` run checks: its node (a chapter: its leaves) or every leaf. */
function checkedNodes(run: Run): string[] {
  const flat = db.outlineFlatForProject(run.projectId);
  const parents = new Set(flat.map((node) => node.parentId).filter(Boolean));
  const under = (id: string): boolean => {
    for (
      let node = db.outlineNodes.get(id);
      node;
      node = node.parentId ? db.outlineNodes.get(node.parentId) : undefined
    ) {
      if (node.id === run.targetNodeId) return true;
    }
    return false;
  };
  return flat
    .filter((node) => !parents.has(node.id) && (node.contentMarkdown ?? '').trim())
    .filter((node) => run.targetNodeId === null || under(node.id))
    .map((node) => node.id);
}

/**
 * What the fake check records for a section (as `import_citation_check` does): per cited key its
 * excerpt and, per paragraph it is cited in, a verdict - `unsupported` in a paragraph holding
 * "UNSUPPORTED", `partial` in one holding "PARTLY", else `supported`.
 */
function recordEvidence(nodeId: string): void {
  const node = db.outlineNodes.get(nodeId);
  if (!node) return;
  const text = (node.contentMarkdown ?? '').trim();
  const byKey = new Map(
    (node.ragCitations ?? []).map((c) => [
      c.id,
      {
        ...c,
        excerpt: c.sectionSnippet ?? '',
        checks: [] as {
          span: string;
          at: number;
          verdict: 'supported' | 'partial' | 'unsupported';
        }[],
      },
    ]),
  );
  for (const span of text.split(/\n\n+/)) {
    const verdict = span.includes('UNSUPPORTED')
      ? 'unsupported'
      : span.includes('PARTLY')
        ? 'partial'
        : 'supported';
    for (const match of span.matchAll(/\[([^\]]+)\]/g)) {
      for (const key of match[1]!.split(/;\s*/)) {
        byKey.get(key.replace(/^@/, ''))?.checks.push({ span, at: match.index, verdict });
      }
    }
  }
  db.citationEvidence.set(nodeId, [...byKey.values()]);
}

/** What the fake `digest` run drafts for a chapter (issue #449). */
function draftDigest(chapterId: string): void {
  const chapter = db.outlineNodes.get(chapterId);
  if (!chapter) return;
  const first = [...db.outlineNodes.values()]
    .filter((n) => n.parentId === chapterId)
    .sort((a, b) => a.orderIndex - b.orderIndex)[0];
  const now = db.now();
  db.digests.set(chapterId, {
    nodeId: chapterId,
    summary: `${chapter.title} in two sentences. It rests on the chapter's own text.`,
    terms: [
      {
        term: `${chapter.title.split(' ')[0]?.toLowerCase() ?? 'term'} model`,
        definition: 'What the chapter calls it.',
        nodeId: first?.id ?? chapterId,
        support: 'supported',
      },
    ],
    origin: 'system',
    drafted: true,
    stale: false,
    checks: { stats: { summary: { drafted: 2, kept: 2 }, terms: { drafted: 2, kept: 1 } } },
    contentHash: `drafted-${chapterId}-${now}`,
    updatedAt: now,
  });
}

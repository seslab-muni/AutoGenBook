import { useQuery } from '@tanstack/react-query';
import { createFileRoute, useNavigate, useRouter, useRouterState } from '@tanstack/react-router';

import { outline } from '@/api/queries/outline';
import { projects } from '@/api/queries/projects';
import { StudioLayout } from '@/components/layout/studio-layout';
import { lazy, Suspense, useCallback, useEffect, useMemo, useState } from 'react';

import { MarginHeaderHostContext, MarginHostContext } from '@/features/editor/margin/margin-host';
import { RightColumn } from '@/features/editor/margin/right-pane';
import { EditorPane } from '@/features/editor/components/editor-pane';
import { OutlineComposer } from '@/features/outline/components/outline-composer';
import { OutlinePane } from '@/features/outline/components/outline-pane';
// Issue #449: loaded once a chapter's summary or the glossary is opened.
const DigestView = lazy(() =>
  import('@/features/digests/digest-view').then((m) => ({ default: m.DigestView })),
);
const GlossaryView = lazy(() =>
  import('@/features/digests/glossary-view').then((m) => ({ default: m.GlossaryView })),
);
import { chaptersOf } from '@/features/digests/model';
import { useRegisterCommands, type Command } from '@/features/commands/registry';
import { useProjectDraft } from '@/stores/outline-draft-store';
import { useOutlineOpen, useUiStore } from '@/stores/ui-store';
import { useDocumentTitle } from '@/lib/use-document-title';
import { recordSection } from '@/features/commands/recents';

import { Route as ProjectRoute } from './p.$projectId';
import { useProjectAccess } from '@/features/projects/access';
import { Skeleton } from '@/components/ui/skeleton';

/** How long a section stays selected before it counts as visited. */
const VISIT_MS = 1500;

/** While a back-matter view's chunk loads: the shape of its header, as the editor pane shows. */
function BackMatterLoading() {
  return (
    <div className="mx-auto w-full max-w-3xl space-y-4 px-4 py-6">
      <Skeleton className="h-8 w-2/3" />
      <Skeleton className="h-32 w-full" />
    </div>
  );
}

export const Route = createFileRoute('/p/$projectId/')({
  component: StudioPage,
});

function StudioPage() {
  const { projectId } = Route.useParams();
  const { node, copilot, instruction, options, review, digest, glossary } =
    ProjectRoute.useSearch();
  const { project: loaderProject } = ProjectRoute.useLoaderData();
  // Re-subscribe (rather than relying on the loader snapshot alone) so a run finishing — which
  // sets/updates `lastRunId` — is reflected here without a full route reload; see `p.$projectId.tsx`.
  const { data: liveProject } = useQuery(projects.detail(projectId));
  const project = liveProject ?? loaderProject;
  const navigate = useNavigate({ from: Route.fullPath });
  useDocumentTitle(project.title);

  const outlineOpen = useOutlineOpen();
  // The slot in the right column the open section portals its margin into.
  const [marginHost, setMarginHost] = useState<HTMLElement | null>(null);
  // ...and the start of the column's header row, where the margin puts its controls (#504).
  const [marginHeaderHost, setMarginHeaderHost] = useState<HTMLElement | null>(null);
  const { data } = useQuery(outline.flat(projectId));
  const flatNodes = data?.items ?? [];
  // Issue #185: an empty outline - or an import being prepared - fills the centre with the composer.
  const draft = useProjectDraft(projectId);
  // Only for who may write the outline (issue #341): proposing is a run, importing an edit.
  const { can } = useProjectAccess();
  const composing = can.edit && (draft.open || (data !== undefined && flatNodes.length === 0));
  // The draft is shown in the outline pane: composing opens it.
  const toggleOutline = useUiStore((state) => state.toggleOutline);
  useEffect(() => {
    if (composing && !outlineOpen) toggleOutline();
  }, [composing, outlineOpen, toggleOutline]);

  // An old `?tab=` link is dropped by the search validation but would stay in the address bar: rewrite
  // the URL once without it.
  const router = useRouter();
  const searchStr = useRouterState({ select: (state) => state.location.searchStr });
  useEffect(() => {
    const params = new URLSearchParams(searchStr);
    if (!params.has('tab')) return;
    // The router already ignores it (its search state is validated), so a navigation would be a
    // no-op: replace the history entry itself (the history's own path, which keeps the router's
    // basepath).
    params.delete('tab');
    const rest = params.toString();
    router.history.replace(`${router.history.location.pathname}${rest ? `?${rest}` : ''}`);
  }, [searchStr, router]);

  const initialRewrite = copilot === 'rewrite' ? { instruction: instruction ?? '' } : null;
  const consumeRewrite = useCallback(() => {
    void navigate({
      search: (prev) => {
        const rest = { ...prev };
        delete rest.copilot;
        delete rest.instruction;
        return rest;
      },
      replace: true,
    });
  }, [navigate]);

  // `?copilot=rewrite` is for one section: with none selected nothing would consume it, and it would
  // open on whichever section is picked next (and come back with Back/Forward).
  useEffect(() => {
    if (copilot && !node) consumeRewrite();
  }, [copilot, node, consumeRewrite]);

  const consumeOptions = useCallback(() => {
    void navigate({
      search: (prev) => {
        const rest = { ...prev };
        delete rest.options;
        return rest;
      },
      replace: true,
    });
  }, [navigate]);
  useEffect(() => {
    if (options && !node) consumeOptions();
  }, [options, node, consumeOptions]);

  const consumeChanges = useCallback(() => {
    void navigate({
      search: (prev) => {
        const rest = { ...prev };
        delete rest.review;
        return rest;
      },
      replace: true,
    });
  }, [navigate]);
  useEffect(() => {
    if (review && !node) consumeChanges();
  }, [review, node, consumeChanges]);

  function handleSelectNode(nodeId: string | null) {
    void navigate({
      search: (prev) => {
        const rest = { ...prev };
        delete rest.node;
        // A brief request nobody consumed (its section never opened) must not follow to this one.
        delete rest.options;
        delete rest.review;
        delete rest.digest;
        delete rest.glossary;
        return nodeId ? { ...rest, node: nodeId } : rest;
      },
      // Walking the outline with the arrow keys must not fill the browser history.
      replace: true,
    });
  }

  // Issue #449: a chapter's summary and key terms, or the glossary, in place of a section.
  // The outline's chapter icon and Glossary button toggle; the palette and the glossary's links open.
  function handleToggleDigest(chapterId: string) {
    if (digest === chapterId) handleCloseBackMatter();
    else handleOpenDigest(chapterId);
  }
  function handleToggleGlossary() {
    if (glossary) handleCloseBackMatter();
    else handleOpenGlossary();
  }
  function handleOpenDigest(chapterId: string) {
    void navigate({
      search: (prev) => {
        const rest = { ...prev };
        delete rest.node;
        delete rest.options;
        delete rest.review;
        delete rest.glossary;
        return { ...rest, digest: chapterId };
      },
    });
  }
  function handleOpenGlossary() {
    void navigate({
      search: (prev) => {
        const rest = { ...prev };
        delete rest.node;
        delete rest.options;
        delete rest.review;
        delete rest.digest;
        return { ...rest, glossary: true as const };
      },
    });
  }
  function handleCloseBackMatter() {
    void navigate({
      search: (prev) => {
        const rest = { ...prev };
        delete rest.digest;
        delete rest.glossary;
        return rest;
      },
      replace: true,
    });
  }

  // The outline row's brief action: the section, with its Chapter options open on the brief. One
  // navigation, so a section with unsaved edits that blocks leaving blocks both.
  function handleEditBrief(nodeId: string) {
    void navigate({
      search: (prev) => {
        const rest = { ...prev };
        delete rest.digest;
        delete rest.glossary;
        return { ...rest, node: nodeId, options: 'brief' as const };
      },
      replace: true,
    });
  }

  // A pointer from a key term or the glossary to its section: a step Back returns from.
  function handleOpenSection(nodeId: string) {
    void navigate({
      search: (prev) => {
        const rest = { ...prev };
        delete rest.digest;
        delete rest.glossary;
        delete rest.options;
        delete rest.review;
        return { ...rest, node: nodeId };
      },
    });
  }

  const selectedNode = node ? (flatNodes.find((n) => n.id === node) ?? null) : null;
  const digestsOn = project.chapterDigests ?? true;
  const digestChapter =
    digestsOn && digest ? (flatNodes.find((n) => n.id === digest && !n.parentId) ?? null) : null;
  const glossaryOpen = digestsOn && Boolean(glossary) && !digestChapter;
  // Issue #449: the palette's way to the back matter (the outline's chapter icons are mouse targets).
  const backMatterCommands = useMemo<Command[]>(
    () =>
      digestsOn && flatNodes.length > 0
        ? [
            {
              id: 'project.glossary',
              title: 'Glossary',
              group: 'Project',
              keywords: ['terms', 'definitions', 'key terms'],
              run: handleOpenGlossary,
            },
            {
              id: 'project.digest',
              title: 'Summary and key terms of a chapter',
              group: 'Project',
              keywords: ['digest', 'key terms', 'chapter summary'],
              choose: {
                placeholder: 'Chapter',
                choices: () =>
                  chaptersOf(flatNodes).map((c) => ({
                    id: c.id,
                    title: `${c.sectionNumber} ${c.title}`,
                    current: c.id === digestChapter?.id,
                  })),
                run: handleOpenDigest,
              },
            },
          ]
        : [],
    // The handlers navigate with the latest search: stable enough for the palette's list.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [digestsOn, flatNodes, digestChapter?.id],
  );
  useRegisterCommands(backMatterCommands);
  // The palette's go-to lists the sections visited lately first: one that stayed open a moment, not
  // every row the arrow keys passed.
  useEffect(() => {
    if (!node) return undefined;
    const timer = setTimeout(() => recordSection(projectId, node), VISIT_MS);
    return () => clearTimeout(timer);
  }, [projectId, node]);

  return (
    <MarginHostContext.Provider value={marginHost}>
      <MarginHeaderHostContext.Provider value={marginHeaderHost}>
        <StudioLayout
          outlinePane={
            <OutlinePane
              projectId={projectId}
              maxOutlineLevels={project.maxOutlineLevels}
              totalPagesBudget={project.totalPagesBudget}
              equationFrequencyLevel={project.equationFrequencyLevel}
              selectedNodeId={node ?? null}
              onSelectNode={handleSelectNode}
              onEditBrief={handleEditBrief}
              chapterDigests={digestsOn}
              openDigestId={digestChapter?.id ?? null}
              glossaryOpen={glossaryOpen}
              onOpenDigest={handleToggleDigest}
              onOpenGlossary={handleToggleGlossary}
            />
          }
          editorPane={
            composing ? (
              <OutlineComposer projectId={projectId} hasOutline={flatNodes.length > 0} />
            ) : digestChapter ? (
              <Suspense fallback={<BackMatterLoading />}>
                <DigestView
                  key={digestChapter.id}
                  projectId={projectId}
                  chapter={digestChapter}
                  flat={flatNodes}
                  onSelectNode={handleOpenSection}
                  onClose={handleCloseBackMatter}
                />
              </Suspense>
            ) : glossaryOpen ? (
              <Suspense fallback={<BackMatterLoading />}>
                <GlossaryView
                  projectId={projectId}
                  flat={flatNodes}
                  onSelectNode={handleOpenSection}
                  onSelectDigest={handleOpenDigest}
                  onClose={handleCloseBackMatter}
                />
              </Suspense>
            ) : (
              <EditorPane
                projectId={projectId}
                nodeId={node ?? null}
                projectTitle={project.title}
                lastRunId={project.lastRunId ?? null}
                flatNodes={flatNodes}
                outlineOpen={outlineOpen}
                onSelectNode={handleSelectNode}
                initialRewrite={initialRewrite}
                onInitialRewriteConsumed={consumeRewrite}
                openOptions={options ?? null}
                onOpenOptionsConsumed={consumeOptions}
                openChanges={review === 'changes'}
                onOpenChangesConsumed={consumeChanges}
              />
            )
          }
          marginPane={
            <RightColumn
              node={selectedNode}
              onMarginHost={setMarginHost}
              onHeaderHost={setMarginHeaderHost}
            />
          }
        />
      </MarginHeaderHostContext.Provider>
    </MarginHostContext.Provider>
  );
}

import { useQuery } from '@tanstack/react-query';
import { createFileRoute, useNavigate, useRouter, useRouterState } from '@tanstack/react-router';

import { outline } from '@/api/queries/outline';
import { projects } from '@/api/queries/projects';
import { StudioLayout } from '@/components/layout/studio-layout';
import { useCallback, useEffect, useState } from 'react';

import { MarginHostContext } from '@/features/editor/margin/margin-host';
import { RightColumn } from '@/features/editor/margin/right-pane';
import { EditorPane } from '@/features/editor/components/editor-pane';
import { OutlineComposer } from '@/features/outline/components/outline-composer';
import { OutlinePane } from '@/features/outline/components/outline-pane';
import { useProjectDraft } from '@/stores/outline-draft-store';
import { useOutlineOpen, useUiStore } from '@/stores/ui-store';
import { useDocumentTitle } from '@/lib/use-document-title';
import { recordSection } from '@/features/commands/recents';

import { Route as ProjectRoute } from './p.$projectId';
import { useProjectAccess } from '@/features/projects/access';

/** How long a section stays selected before it counts as visited. */
const VISIT_MS = 1500;

export const Route = createFileRoute('/p/$projectId/')({
  component: StudioPage,
});

function StudioPage() {
  const { projectId } = Route.useParams();
  const { node, copilot, instruction, options, review } = ProjectRoute.useSearch();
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
        return nodeId ? { ...rest, node: nodeId } : rest;
      },
      // Walking the outline with the arrow keys must not fill the browser history.
      replace: true,
    });
  }

  // The outline row's brief action: the section, with its Chapter options open on the brief. One
  // navigation, so a section with unsaved edits that blocks leaving blocks both.
  function handleEditBrief(nodeId: string) {
    void navigate({
      search: (prev) => ({ ...prev, node: nodeId, options: 'brief' as const }),
      replace: true,
    });
  }

  const selectedNode = node ? (flatNodes.find((n) => n.id === node) ?? null) : null;
  // The palette's go-to lists the sections visited lately first: one that stayed open a moment, not
  // every row the arrow keys passed.
  useEffect(() => {
    if (!node) return undefined;
    const timer = setTimeout(() => recordSection(projectId, node), VISIT_MS);
    return () => clearTimeout(timer);
  }, [projectId, node]);

  return (
    <MarginHostContext.Provider value={marginHost}>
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
          />
        }
        editorPane={
          composing ? (
            <OutlineComposer projectId={projectId} hasOutline={flatNodes.length > 0} />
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
        marginPane={<RightColumn node={selectedNode} onMarginHost={setMarginHost} />}
      />
    </MarginHostContext.Provider>
  );
}

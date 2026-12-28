import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { ListChecks } from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { auth } from '@/api/queries/auth';
import { outline } from '@/api/queries/outline';
import { useCreateRunMutation } from '@/api/queries/runs';
import type { AuditMode, OutputFormat, Project, RunOptionsIn } from '@/api/types';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { ModelSelect } from '@/components/model-select';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { handleLlmKeyRequired } from '@/features/account/lib/llm-key-error';
import { CONTENT_UNLOCK_DURING_RUN_MESSAGE, lockedNodes } from '@/features/outline/content-lock';
import { useFullRunActive } from '@/features/runs/hooks/use-project-runs';
import { isLeaf } from '@/features/outline/model';
import { scopedNodes } from '@/features/outline/source-scope';
import { OUTPUT_FORMAT_LABELS } from '@/features/projects/lib/labels';
import { useUiStore } from '@/stores/ui-store';

const AUDIT_MODE_LABELS: Record<AuditMode, string> = {
  off: 'Off — skip citation/figure/claim checks',
  warn: 'Warn — flag issues, still emit output',
  strict: 'Strict — block PDF emission on errors',
};
const AUDIT_MODE_OPTIONS = Object.keys(AUDIT_MODE_LABELS) as AuditMode[];
const OUTPUT_FORMAT_OPTIONS = Object.keys(OUTPUT_FORMAT_LABELS) as OutputFormat[];
// Issue #484: what drafting the chapter summaries adds to a full run (`docs/ENGINE_REWRITE.md` A.15).
const DIGESTS_COST = 'Chapter summaries and key terms: about 6–10 % more tokens and time';

interface StartRunDialogProps {
  project: Project;
}

/**
 * Form over `RunOptionsIn` (`docs/openapi.yaml`'s `POST /projects/{id}/runs`
 * body) — opened from `AppHeader`'s Run action and the outline pane's
 * empty state. `outline` only ever sends `"project"`: the generated schema
 * (`src/api/schema.gen.ts`'s `RunOptionsIn.outline`) has no other member yet,
 * so a planner-authored outline source (mentioned in issue #21) isn't a
 * real option until the API adds one — shown here as a fixed, disabled
 * choice rather than invented.
 */
export function StartRunDialog({ project }: StartRunDialogProps) {
  const activeModal = useUiStore((state) => state.activeModal);
  const closeModal = useUiStore((state) => state.closeModal);
  const openModal = useUiStore((state) => state.openModal);
  const open = activeModal === 'start-run';
  const navigate = useNavigate();

  // No `limit` override: shares the route loader's cache entry (`p.$projectId.tsx` already
  // `ensureQueryData`s `outline.flat(project.id)`) instead of firing a second, redundant fetch.
  const { data: outlineData } = useQuery({
    ...outline.flat(project.id),
    enabled: open,
  });
  const nodeCount = outlineData?.total ?? 0;
  const flatNodes = outlineData?.items ?? [];
  const scoped = scopedNodes(flatNodes);
  // Issue #113: only leaves can be locked, so the banner counts against leaves ("sections").
  const leafCount = flatNodes.filter((node) => isLeaf(node.id, flatNodes)).length;
  const lockedCount = lockedNodes(flatNodes).length;
  // No lock is lifted while a full run is active (issue #364): its import reads them when it ends.
  const fullRunActive = useFullRunActive(project.id);

  const [outputFormat, setOutputFormat] = useState<OutputFormat>(project.outputFormat);
  const [allowSubdivision, setAllowSubdivision] = useState(true);
  const [auditBookMode, setAuditBookMode] = useState<AuditMode>('warn');
  const [llmModel, setLlmModel] = useState(project.llmModel);

  const createMutation = useCreateRunMutation(project.id);

  // Per-user LLM key: under policy `required` a run without the user's own key is refused by the
  // API (409 `llm_key_required`), so block it here and point at the account dialog.
  const { data: currentUser } = useQuery({ ...auth.me(), enabled: open });
  const hasUserKey = Boolean(currentUser?.llmKey);
  const keyRequiredMissing = currentUser?.llmKeyPolicy === 'required' && !hasUserKey;

  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setOutputFormat(project.outputFormat);
      setAllowSubdivision(true);
      setAuditBookMode('warn');
      setLlmModel(project.llmModel);
    }
  }

  /**
   * `unlockAll` rides the run request itself (issue #113) rather than being a separate
   * `unlock-all` call first: the API clears the locks only once the run has passed every
   * validation/admission check, so a 409/422 here never leaves the project unlocked with no run.
   */
  function handleSubmit(extra: Pick<RunOptionsIn, 'unlockAll'> = {}) {
    const body: RunOptionsIn = {
      outline: 'project',
      outputFormat,
      allowSubdivision,
      auditBookMode,
      ...(llmModel.trim() && llmModel.trim() !== project.llmModel
        ? { llmModel: llmModel.trim() }
        : {}),
      ...extra,
    };
    createMutation.mutate(body, {
      onSuccess: (run) => {
        const position = run.queuePosition ?? 1;
        toast.success(`Queued, position ${position} of ${position}`);
        closeModal();
        void navigate({
          to: '/p/$projectId/runs/$runId',
          params: { projectId: project.id, runId: run.id },
        });
      },
      onError: (error) => {
        // The cached `auth.me()` may be stale (e.g. the policy changed) - surface the same gate.
        if (handleLlmKeyRequired(error)) return;
        if (error instanceof ApiError && error.status === 409) {
          toast.error(error.problem?.title ?? 'Could not queue this run', {
            description: error.problem?.detail ?? undefined,
            action: {
              label: 'View queue',
              onClick: () => {
                closeModal();
                openModal('run-history');
              },
            },
          });
          return;
        }
        const problem = error instanceof ApiError ? error.problem : undefined;
        toast.error(problem?.detail ?? problem?.title ?? 'Could not start the run');
      },
    });
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !next && closeModal()}>
      <DialogContent
        className="sm:max-w-lg"
        // The dialog itself takes the focus on opening, not the summaries' cost (whose tooltip
        // would open and take the first Escape).
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          (event.currentTarget as HTMLElement).focus();
        }}
      >
        <DialogHeader>
          <DialogTitle>Start a run</DialogTitle>
          <DialogDescription className="sr-only">
            Generate the book from the current outline and sources.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          {keyRequiredMissing ? (
            <div
              role="alert"
              data-testid="start-run-llm-key-required"
              className="space-y-2 rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-xs text-foreground"
            >
              <p className="font-medium">Your own LLM API key is required.</p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => openModal('account')}
              >
                Open account settings
              </Button>
            </div>
          ) : null}
          <div className="space-y-2 rounded-lg border bg-muted/30 p-3 text-xs text-muted-foreground">
            <p>
              <span className="font-medium text-foreground">Estimated size:</span> {nodeCount}{' '}
              outline node{nodeCount === 1 ? '' : 's'} · ~{project.totalPagesBudget} pages
              {(project.chapterDigests ?? true) ? (
                <>
                  {' · '}
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        aria-label={DIGESTS_COST}
                        data-testid="start-run-digests"
                        className="inline-flex items-center gap-0.5 rounded-sm align-middle outline-none hover:text-foreground focus-visible:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50"
                      >
                        <ListChecks aria-hidden="true" className="size-3.5" />
                        <span aria-hidden="true">+6–10 %</span>
                      </button>
                    </TooltipTrigger>
                    <TooltipContent className="max-w-64">{DIGESTS_COST}</TooltipContent>
                  </Tooltip>
                </>
              ) : null}
            </p>
            {scoped.length > 0 ? (
              <p className="border-t pt-2 font-medium text-foreground">
                Scoped sources: {scoped.map((node) => `§${node.sectionNumber}`).join(', ')}
              </p>
            ) : null}
            {lockedCount > 0 ? (
              <div className="space-y-2 border-t pt-2" data-testid="start-run-locked-banner">
                <p className="font-medium text-foreground">
                  {lockedCount} of {leafCount} section{leafCount === 1 ? '' : 's'}{' '}
                  {lockedCount === 1 ? 'is' : 'are'} locked.
                </p>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={createMutation.isPending || keyRequiredMissing || fullRunActive}
                  title={fullRunActive ? CONTENT_UNLOCK_DURING_RUN_MESSAGE : undefined}
                  onClick={() => handleSubmit({ unlockAll: true })}
                >
                  Unlock all and regenerate everything
                </Button>
              </div>
            ) : null}
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <label className="text-xs font-semibold text-foreground" htmlFor="start-run-outline">
                Outline source
              </label>
              <Select value="project" disabled>
                <SelectTrigger id="start-run-outline" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="project">This project&apos;s outline</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-1.5">
              <label className="text-xs font-semibold text-foreground" htmlFor="start-run-format">
                Output format
              </label>
              <Select
                value={outputFormat}
                onValueChange={(value) => setOutputFormat(value as OutputFormat)}
              >
                <SelectTrigger id="start-run-format" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {OUTPUT_FORMAT_OPTIONS.map((option) => (
                    <SelectItem key={option} value={option}>
                      {OUTPUT_FORMAT_LABELS[option]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="space-y-1.5">
            <label className="text-xs font-semibold text-foreground" htmlFor="start-run-model">
              LLM model
            </label>
            <ModelSelect id="start-run-model" value={llmModel} onChange={setLlmModel} />
          </div>

          <div className="space-y-1.5">
            <label className="text-xs font-semibold text-foreground" htmlFor="start-run-audit">
              Audit mode
            </label>
            <Select
              value={auditBookMode}
              onValueChange={(value) => setAuditBookMode(value as AuditMode)}
            >
              <SelectTrigger id="start-run-audit" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {AUDIT_MODE_OPTIONS.map((option) => (
                  <SelectItem key={option} value={option}>
                    {AUDIT_MODE_LABELS[option]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <label
            title="Split sections longer than 1.5 pages into subsections"
            className="flex items-start gap-2 rounded-lg border bg-muted/30 p-3 text-xs font-medium text-foreground"
          >
            <Checkbox
              checked={allowSubdivision}
              onCheckedChange={(checked) => setAllowSubdivision(checked === true)}
            />
            <span>Allow subdivision</span>
          </label>
        </div>

        <DialogFooter>
          <Button type="button" variant="outline" onClick={closeModal}>
            Cancel
          </Button>
          <Button
            type="button"
            onClick={() => handleSubmit()}
            disabled={createMutation.isPending || keyRequiredMissing}
          >
            {createMutation.isPending ? 'Starting…' : 'Start run'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

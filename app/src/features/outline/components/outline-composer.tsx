import { useRef, useState, type DragEvent } from 'react';
import { AlertTriangle, FileUp, Layers, Loader2, Sparkles, Square, X } from 'lucide-react';

import type { OutlineDraftWarning } from '@/api/types';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { useOutlineImport } from '@/features/outline/hooks/use-outline-import';
import { discardDraft, useOutlineProposal } from '@/features/outline/hooks/use-outline-proposal';
import { cn } from '@/lib/utils';
import { useProjectDraft } from '@/stores/outline-draft-store';

const ACCEPT = '.txt,.md,.markdown,.docx,.pdf,.pptx,.json';

/** An example, not an instruction: what the field accepts, shown by what it looks like. */
const PLACEHOLDER = `1. Foundations
   1.1 What a service is
   1.2 Service-dominant logic (6 pages)
2. Value co-creation
   - Actors and resources`;

const WARNINGS: Record<OutlineDraftWarning, string> = {
  depth_clamped: 'Deeper levels were folded into the briefs of their sections',
  truncated: 'Cut at 1,000 sections',
  empty: 'No outline found',
};

interface OutlineComposerProps {
  projectId: string;
  /** Whether the project already has an outline (the composer then closes back to the editor). */
  hasOutline: boolean;
}

/**
 * The one place an outline comes from (issue #185): type or paste it, or drop a syllabus file
 * (DOCX, PDF, PPTX, Markdown, text, JSON). The engine parses it as it changes and the outline
 * pane shows the result as a draft - diffed against the outline when there is one - to apply.
 */
export function OutlineComposer({ projectId, hasOutline }: OutlineComposerProps) {
  const draft = useProjectDraft(projectId);
  const { start, stop } = useOutlineProposal(projectId);
  const proposing =
    draft.proposal !== null && ['queued', 'running'].includes(draft.proposal.status);
  const { setText, importFile } = useOutlineImport(projectId);
  const fileInput = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    const file = event.dataTransfer.files[0];
    if (file) void importFile(file);
  }

  return (
    <div
      className="flex h-full min-h-0 flex-col items-center overflow-auto p-6"
      onDragOver={(event) => {
        if (event.dataTransfer.types.includes('Files')) {
          event.preventDefault();
          setDragging(true);
        }
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={onDrop}
    >
      <div className="flex w-full max-w-2xl flex-1 flex-col gap-3">
        <div className="flex items-center justify-end gap-1">
          <span role="status" className="flex items-center">
            {draft.pending ? (
              <>
                <Loader2 aria-hidden="true" className="size-4 animate-spin text-muted-foreground" />
                <span className="sr-only">Reading</span>
              </>
            ) : null}
          </span>
          {draft.warnings.map((warning) => (
            <Tooltip key={warning}>
              <TooltipTrigger asChild>
                <span
                  role="img"
                  tabIndex={0}
                  aria-label={WARNINGS[warning]}
                  className="rounded text-warning-foreground outline-none focus-visible:ring-[2px] focus-visible:ring-ring/50"
                >
                  {warning === 'depth_clamped' ? (
                    <Layers className="size-4" />
                  ) : (
                    <AlertTriangle className="size-4" />
                  )}
                </span>
              </TooltipTrigger>
              <TooltipContent>{WARNINGS[warning]}</TooltipContent>
            </Tooltip>
          ))}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                type="button"
                variant={proposing ? 'outline' : 'ghost'}
                size="icon-sm"
                aria-label={proposing ? 'Stop the proposal' : 'Propose an outline'}
                onClick={() => (proposing ? stop() : void start({ hint: draft.text }))}
              >
                {proposing ? <Square className="size-3.5" /> : <Sparkles className="size-4" />}
              </Button>
            </TooltipTrigger>
            <TooltipContent>
              {proposing
                ? 'Stop the proposal'
                : 'Propose an outline from the topic, this text and the sources'}
            </TooltipContent>
          </Tooltip>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label="Import a file"
                onClick={() => fileInput.current?.click()}
              >
                <FileUp className="size-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>Import a file (DOCX, PDF, PPTX, Markdown, text, JSON)</TooltipContent>
          </Tooltip>
          {hasOutline ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  aria-label="Close"
                  onClick={() => discardDraft(projectId)}
                >
                  <X className="size-4" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Close</TooltipContent>
            </Tooltip>
          ) : null}
          <input
            ref={fileInput}
            type="file"
            accept={ACCEPT}
            className="hidden"
            aria-hidden="true"
            tabIndex={-1}
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = '';
              if (file) void importFile(file);
            }}
          />
        </div>
        <Textarea
          autoFocus
          aria-label="Outline"
          aria-invalid={draft.error ? true : undefined}
          aria-describedby={draft.error ? `outline-composer-error-${projectId}` : undefined}
          value={draft.text}
          placeholder={PLACEHOLDER}
          onChange={(event) => setText(event.target.value)}
          className={cn(
            'min-h-80 flex-1 resize-none font-mono text-sm leading-6',
            dragging && 'border-primary ring-2 ring-primary/40',
          )}
        />
        {draft.error ? (
          <p
            id={`outline-composer-error-${projectId}`}
            role="alert"
            className="flex items-center gap-1.5 text-xs text-destructive"
          >
            <AlertTriangle aria-hidden="true" className="size-3.5" />
            {draft.error}
          </p>
        ) : null}
      </div>
    </div>
  );
}

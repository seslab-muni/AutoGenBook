import { PanelRightClose } from 'lucide-react';

import type { OutlineNode } from '@/api/types';
import { EmptyState } from '@/components/empty-state';
import { useRightColumn } from '@/components/layout/use-right-pane';
import { PaneToolbar } from '@/components/layout/pane-toolbar';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';

interface RightColumnProps {
  node: OutlineNode | null;
  /** Receives the slot the open section renders its margin into (null when it is not showing). */
  onMarginHost: (element: HTMLElement | null) => void;
  /** Receives the start of the header row, where the margin puts its controls (issue #504). */
  onHeaderHost?: (element: HTMLElement | null) => void;
}

/**
 * The studio's right column: the margin workspace. The open section renders its margin into the
 * slot this hands out by portal, because the section owns the comment data and the text geometry.
 * One header row (issue #504): the margin's own controls at its start (a second portal), the
 * column's close button at its far right, a thin separator between them when there are any.
 */
export function RightColumn({ node, onMarginHost, onHeaderHost }: RightColumnProps) {
  const { close } = useRightColumn();

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PaneToolbar className="group/head gap-1 bg-muted pr-2" data-pane-header="margin">
        <div ref={onHeaderHost} className="flex h-full min-w-0 flex-1 items-center" />
        <div
          aria-hidden="true"
          className="hidden h-5 w-px shrink-0 bg-border group-has-[[data-margin-header]]/head:block"
        />
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              aria-label="Close right pane"
              className="shrink-0"
              onClick={() => {
                close();
                // The column goes; the focus goes to the rail's button that brings it back.
                requestAnimationFrame(() =>
                  document.querySelector<HTMLElement>('[data-pane-rail="right"] button')?.focus(),
                );
              }}
            >
              <PanelRightClose />
            </Button>
          </TooltipTrigger>
          <TooltipContent>Close right pane</TooltipContent>
        </Tooltip>
      </PaneToolbar>
      {node ? (
        <div ref={onMarginHost} className="min-h-0 flex-1" />
      ) : (
        <EmptyState title="No section selected" />
      )}
    </div>
  );
}

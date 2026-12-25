import { BookOpen, Copy, MoreVertical, Trash2 } from 'lucide-react';
import { toast } from 'sonner';

import type { Source } from '@/api/types';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { sourceMarker } from '@/features/editor/lib/citation-keys';
import { useProjectAccess } from '@/features/projects/access';

interface SourceActionsMenuProps {
  source: Source;
  onEditRecord: () => void;
  onDetach: () => void;
}

export function SourceActionsMenu({ source, onEditRecord, onDetach }: SourceActionsMenuProps) {
  // The marker that cites this source as a whole: pasted into a section, it renders as the
  // source's chip and the engine numbers it with the source's other citations.
  function handleCopyCitation() {
    navigator.clipboard
      .writeText(sourceMarker(source.kbSourceId))
      .then(() => toast.success('Citation copied'))
      .catch(() => toast.error('Could not copy to clipboard'));
  }

  const { can } = useProjectAccess();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon-xs"
          aria-label={`${source.name} actions`}
          onClick={(event) => event.stopPropagation()}
        >
          <MoreVertical />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" onClick={(event) => event.stopPropagation()}>
        {can.sources ? (
          <DropdownMenuItem onSelect={onEditRecord}>
            <BookOpen />
            Bibliographic record
          </DropdownMenuItem>
        ) : null}
        <DropdownMenuItem onSelect={handleCopyCitation}>
          <Copy />
          Copy citation
        </DropdownMenuItem>
        {can.sources ? (
          <DropdownMenuItem variant="destructive" onSelect={onDetach}>
            <Trash2 />
            Detach
          </DropdownMenuItem>
        ) : null}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

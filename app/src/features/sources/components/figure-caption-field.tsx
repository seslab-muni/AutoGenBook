import { useEffect, useState } from 'react';

import { useUpdateFigureMutation } from '@/api/queries/figures';
import type { SourceFigure } from '@/api/types';
import { Textarea } from '@/components/ui/textarea';
import { useDebouncedMutation } from '@/features/editor/hooks/use-debounced-mutation';
import { cn } from '@/lib/utils';
import { useProjectAccess } from '@/features/projects/access';

interface FigureCaptionFieldProps {
  projectId: string;
  sourceId: string;
  figure: SourceFigure;
  rows?: number;
  className?: string;
}

/**
 * A figure's caption, edited in place and saved as it is typed (debounced; at once on blur and when
 * the field goes away). Emptied, the source's own caption comes back. The server's caption replaces
 * the text only while the field is not being edited.
 */
export function FigureCaptionField({
  projectId,
  sourceId,
  figure,
  rows = 2,
  className,
}: FigureCaptionFieldProps) {
  const mutation = useUpdateFigureMutation(projectId, sourceId);
  const [value, setValue] = useState(figure.caption);
  const [seen, setSeen] = useState(figure.caption);
  const [editing, setEditing] = useState(false);
  const { status, schedule, flush } = useDebouncedMutation<string>({
    onSave: (caption) => mutation.mutateAsync({ figureId: figure.id, body: { caption } }),
  });
  const dirty = status === 'dirty' || status === 'saving';

  if (figure.caption !== seen && !dirty) {
    setSeen(figure.caption);
    if (!editing) setValue(figure.caption);
  }

  useEffect(() => flush, [flush]);
  const { can } = useProjectAccess();

  if (!can.sources) {
    return (
      <p className={cn('px-2 py-1 text-xs leading-snug text-foreground', className)}>
        {figure.caption || figure.originalCaption || figure.label}
      </p>
    );
  }
  return (
    <Textarea
      value={value}
      rows={rows}
      aria-label="Caption"
      aria-invalid={status === 'error' || undefined}
      placeholder={figure.originalCaption || figure.label}
      className={cn('min-h-0 resize-none px-2 py-1 text-xs leading-snug', className)}
      onFocus={() => setEditing(true)}
      onBlur={() => {
        setEditing(false);
        flush();
      }}
      onChange={(event) => {
        setValue(event.target.value);
        schedule(event.target.value);
      }}
    />
  );
}

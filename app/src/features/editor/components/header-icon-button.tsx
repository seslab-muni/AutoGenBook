import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';

interface HeaderIconButtonProps {
  label: string;
  tooltip: string;
  disabled?: boolean;
  pressed?: boolean | undefined;
  /** Marks the button the prompt window returns keyboard focus to when it closes. */
  copilotTrigger?: boolean | undefined;
  onClick?: (() => void) | undefined;
  /** E.g. `preventDefault` so a click does not take the focus from a field (issue #459). */
  onMouseDown?: ((event: React.MouseEvent) => void) | undefined;
  children: React.ReactNode;
}

/**
 * An icon-only button in the editor header with a tooltip. "Disabled" is `aria-disabled`, not the
 * `disabled` attribute: the button stays focusable and hoverable, so the tooltip that says why it
 * does nothing is reachable by keyboard and pointer, while a click is a no-op.
 */
export function HeaderIconButton({
  label,
  tooltip,
  disabled = false,
  pressed,
  copilotTrigger,
  onClick,
  onMouseDown,
  children,
}: HeaderIconButtonProps) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          type="button"
          variant="outline"
          size="icon-sm"
          aria-label={label}
          aria-pressed={pressed}
          aria-disabled={disabled || undefined}
          data-copilot-trigger={copilotTrigger || undefined}
          className={disabled ? 'cursor-not-allowed opacity-50' : undefined}
          onClick={disabled ? undefined : onClick}
          onMouseDown={onMouseDown}
        >
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{tooltip}</TooltipContent>
    </Tooltip>
  );
}

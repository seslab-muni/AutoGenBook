import { Button } from '@/components/ui/button';
import { useUiStore } from '@/stores/ui-store';

/** The way to the account dialog under a refusal for want of an LLM key (issue #481). */
export function AccountSettingsLink() {
  return (
    <Button
      type="button"
      variant="link"
      size="xs"
      className="h-auto p-0 text-xs text-foreground"
      onClick={() => useUiStore.getState().openModal('account')}
    >
      Account settings
    </Button>
  );
}

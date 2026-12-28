import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { useUiStore } from '@/stores/ui-store';

/** The API's problem `code` for a model call refused because `LLM_KEY_POLICY=required` and the user has no key. */
export const LLM_KEY_REQUIRED_CODE = 'llm_key_required';

export function isLlmKeyRequiredError(error: unknown): error is ApiError {
  return error instanceof ApiError && error.problem?.code === LLM_KEY_REQUIRED_CODE;
}

/**
 * Shared by every action that calls a model (runs of every kind, copilot, proofread): when `error` is the
 * `llm_key_required` 409, shows a toast with an "Account settings" shortcut and returns `true` so
 * the caller skips its own generic handling; otherwise returns `false`.
 */
export function handleLlmKeyRequired(error: unknown): boolean {
  if (!isLlmKeyRequiredError(error)) return false;
  toast.error(
    error.problem?.detail ?? 'This needs your own LLM API key. Add it in your account settings.',
    { action: ACCOUNT_SETTINGS_ACTION },
  );
  return true;
}

/** A toast action that opens the account dialog (issue #481). */
export const ACCOUNT_SETTINGS_ACTION = {
  label: 'Account settings',
  onClick: () => useUiStore.getState().openModal('account'),
};

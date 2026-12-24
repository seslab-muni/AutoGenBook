import type { NodeStatus } from '@/api/types';

/** A section's status as the outline and the editor name it. */
export const STATUS_LABEL: Record<NodeStatus, string> = {
  not_started: 'Not started',
  drafting: 'Drafting',
  review_ready: 'Review ready',
  compiled: 'Compiled',
};

/**
 * Which projects' outlines are being edited in this tab right now (issue #185): writes queued or in
 * flight, a title being typed. The outline's background poll skips a busy project, so a refetch
 * can never land between two optimistic edits and briefly undo them, or remount a row being named.
 */
const busy = new Map<string, Set<string>>();

export function setOutlineBusy(projectId: string, reason: string, on: boolean): void {
  const reasons = busy.get(projectId) ?? new Set<string>();
  if (on) reasons.add(reason);
  else reasons.delete(reason);
  if (reasons.size > 0) busy.set(projectId, reasons);
  else busy.delete(projectId);
}

export function isOutlineBusy(projectId: string): boolean {
  return busy.has(projectId);
}

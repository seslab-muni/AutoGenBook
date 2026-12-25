/** A moment as "25 Dec, 14:05" (callers say "until"). */
export function untilText(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

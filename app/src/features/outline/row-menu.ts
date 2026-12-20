/**
 * Opens an outline row's menu from the keyboard (Shift+F10, the menu key): the menu is attached
 * to the row's line, while the keyboard acts on the row itself, so the event is sent on to the
 * line, with a position under the row's start for the menu to open at.
 */
export function openRowMenu(row: HTMLElement): void {
  const line = row.querySelector<HTMLElement>('[data-row-line]');
  if (!line) return;
  const box = line.getBoundingClientRect();
  line.dispatchEvent(
    new MouseEvent('contextmenu', {
      bubbles: true,
      cancelable: true,
      clientX: box.left + 24,
      clientY: box.bottom,
    }),
  );
}

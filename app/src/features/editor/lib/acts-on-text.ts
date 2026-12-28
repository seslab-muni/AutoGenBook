/**
 * Marks a control that acts on the text's selection without being the text (issue #506): the
 * formatting row and its menus, the selection toolbar. A press or focus there leaves the
 * selection toolbar open; anywhere else outside the text closes it (`SelectionLayer`).
 */
export const ACTS_ON_TEXT = { 'data-acts-on-text': '' } as const;

const ACTS_ON_TEXT_SELECTOR = '[data-acts-on-text]';

/** `target` is in the text (`text`) or in a control that acts on its selection. */
export function belongsToText(target: EventTarget | null, text: Element | null): boolean {
  if (!(target instanceof Node)) return false;
  if (text?.contains(target)) return true;
  const element = target instanceof Element ? target : target.parentElement;
  return Boolean(element?.closest(ACTS_ON_TEXT_SELECTOR));
}

/**
 * A press on a scroll container's own scrollbar (not on its content): scrolling, not a press
 * outside. Its target is the container, and the point lies past its client area.
 */
export function onScrollbar(event: PointerEvent): boolean {
  const target = event.target;
  if (!(target instanceof HTMLElement)) return false;
  return (
    (target.clientWidth > 0 && event.offsetX >= target.clientWidth) ||
    (target.clientHeight > 0 && event.offsetY >= target.clientHeight)
  );
}

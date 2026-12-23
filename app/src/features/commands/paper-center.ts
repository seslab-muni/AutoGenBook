/**
 * Where the paper's horizontal centre is on screen (issue #306): the manuscript publishes it, the
 * header's search field lines up with it. A plain value with listeners rather than store state:
 * it changes every frame while a pane is dragged, and only the field's own style follows it.
 */
let center: number | null = null;
const listeners = new Set<() => void>();

export function paperCenter(): number | null {
  return center;
}

/** The paper's centre in viewport px, or null when no paper is shown. */
export function publishPaperCenter(next: number | null) {
  if (next === center) return;
  center = next;
  for (const listener of listeners) listener();
}

export function subscribePaperCenter(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Publishes the centre of `region` (the paper is centred in it) while it is mounted. */
export function observePaperRegion(region: HTMLElement): () => void {
  const update = () => {
    const box = region.getBoundingClientRect();
    // `clientWidth` leaves the scrollbar out, as the paper's `mx-auto` does.
    publishPaperCenter(box.left + region.clientWidth / 2);
  };
  update();
  const observer = new ResizeObserver(update);
  observer.observe(region);
  window.addEventListener('resize', update);
  return () => {
    observer.disconnect();
    window.removeEventListener('resize', update);
    publishPaperCenter(null);
  };
}

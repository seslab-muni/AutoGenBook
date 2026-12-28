import type { Node as PMNode } from 'prosemirror-model';
import type { EditorView, NodeView } from 'prosemirror-view';

import { cn } from '@/lib/utils';
import {
  CHIP_CLASS,
  CHIP_RESOLVED,
  CHIP_STATUS,
  CHIP_UNRESOLVED,
  ICON_NODES,
} from '@/features/editor/lib/citation-chip-classes';
import {
  chipStatus,
  STATUS_LABEL,
  type CitationStatus,
  type CitationStatuses,
} from '@/features/editor/lib/citation-evidence';
import {
  clusterSignature,
  NO_SOURCE_NAMES,
  type SourceNames,
} from '@/features/editor/lib/citation-keys';
import {
  describeCluster,
  NO_RENDERING,
  type CitationRendering,
} from '@/features/editor/lib/citation-rendering';
import type { RagCitation } from '@/features/editor/lib/rag-citation';
import { figureKeyOfUrl, lonePlacement } from '@/features/editor/lib/figures';
import { resolveImageSrc } from '@/features/editor/lib/resolve-image-src';

import { CITATION_DESELECT_EVENT, CITATION_SELECT_EVENT } from './citation-events';

/**
 * Atoms: what the editable Write view cannot represent faithfully is shown with the read-only
 * view's own renderers, cannot be typed into, and carries its exact source (issue #182, phase 5).
 * Inline atoms are plain DOM (KaTeX, citation chips, images); block atoms are rendered by React
 * (`MarkdownView` of their source, through `AtomPortals`) into a container this module owns.
 *
 * Atoms are *selectable*, not focusable: a selected atom (arrow keys, a click) opens in the
 * Source view with Enter or a double click, and the visible "Edit in Source" label does the same
 * on a click. Nothing inside the editable region is a tab stop, so keyboard users are never trapped
 * and the region stays one labelled textbox.
 */

export interface BlockAtomRecord {
  /** Stable for the life of the atom: the React key of its portal. */
  id: number;
  source: string;
  kind: string;
  label: string;
  /** The atom's editor position (block atoms; a figure's caption is edited through it). */
  pos?: (() => number | undefined) | undefined;
}

export class AtomHost {
  private readonly blocks = new Map<HTMLElement, BlockAtomRecord>();
  private readonly chips = new Map<
    HTMLElement,
    { keys: string[]; pos: () => number | undefined }
  >();
  private version = 0;
  private nextId = 0;
  private readonly listeners = new Set<() => void>();
  citations = new Map<string, RagCitation>();
  sourceNames: SourceNames = NO_SOURCE_NAMES;
  rendering: CitationRendering = NO_RENDERING;
  /** Called with a cluster's signature (and its marker's source offset) when its chip is clicked. */
  onCitationClick: ((signature: string, offset: number | null) => void) | undefined;
  /** The section's citation statuses (issue #367), by marker offset; null: none shown. */
  statuses: CitationStatuses | null = null;
  /** The source offset (UTF-16) of editor position `pos`: set by the controller. */
  sourceStart: (pos: number) => number | null = () => null;
  /** Opens the Source view on the atom at editor position `pos`. */
  onEditInSource: ((pos: number) => void) | undefined;
  /** Figure key -> the figure's own caption: names a placement whose written caption is empty. */
  private figureCaptions = new Map<string, string>();
  private readonly figureViews = new Set<() => void>();

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };
  getSnapshot = () => this.version;

  private bump() {
    this.version += 1;
    for (const listener of this.listeners) listener();
  }

  blockEntries(): [HTMLElement, BlockAtomRecord][] {
    return [...this.blocks];
  }

  setBlock(target: HTMLElement, record: Omit<BlockAtomRecord, 'id'>) {
    const previous = this.blocks.get(target);
    if (
      previous &&
      previous.source === record.source &&
      previous.kind === record.kind &&
      previous.label === record.label
    ) {
      return;
    }
    this.blocks.set(target, { ...record, id: previous?.id ?? this.nextId++ });
    this.bump();
  }

  removeBlock(target: HTMLElement) {
    if (this.blocks.delete(target)) this.bump();
  }

  /** A new citation list, set of source names or style rendering: chips are re-labelled in place. */
  setCitations(
    citations: Map<string, RagCitation>,
    sourceNames: SourceNames,
    rendering: CitationRendering,
  ) {
    this.citations = citations;
    this.sourceNames = sourceNames;
    this.rendering = rendering;
    this.refillChips();
  }

  /** New statuses (the text or its evidence changed): chips are re-marked in place. */
  setStatuses(statuses: CitationStatuses | null) {
    if (statuses === this.statuses) return;
    this.statuses = statuses;
    this.refillChips();
    this.bump(); // block atoms (React) re-render their chips too
  }

  refillChips() {
    for (const [el, chip] of this.chips) fillChips(el, chip.keys, this, chip.pos);
  }

  /** The source offset of the chip at editor position `pos()`, if it is placed. */
  offsetOf(pos: () => number | undefined): number | null {
    const at = pos();
    return at === undefined ? null : this.sourceStart(at);
  }

  /** The cluster's chip names a known source or passage (and opens it on a click). */
  resolves(signature: string): boolean {
    return describeCluster(signature, this.citations, this.sourceNames, this.rendering).resolved;
  }

  /** The project's figure captions changed: figure atoms are renamed in place. */
  setFigureCaptions(captions: Map<string, string>) {
    this.figureCaptions = captions;
    for (const relabel of this.figureViews) relabel();
  }

  figureCaption(key: string): string | undefined {
    return this.figureCaptions.get(key);
  }

  watchFigures(relabel: () => void): () => void {
    this.figureViews.add(relabel);
    return () => {
      this.figureViews.delete(relabel);
    };
  }

  registerChips(el: HTMLElement, keys: string[], pos: () => number | undefined) {
    this.chips.set(el, { keys, pos });
  }

  unregisterChips(el: HTMLElement) {
    this.chips.delete(el);
  }
}

/** One chip for the atom's cluster, reading as the project's style renders it. */
const SVG = 'http://www.w3.org/2000/svg';

/** The status icon as DOM: a lucide icon's nodes drawn into an `svg` (no React in the editor). */
function statusIcon(status: CitationStatus): SVGSVGElement {
  const svg = document.createElementNS(SVG, 'svg');
  for (const [name, value] of Object.entries({
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    'stroke-width': '2',
    'stroke-linecap': 'round',
    'stroke-linejoin': 'round',
    class: 'size-3 shrink-0',
    'aria-hidden': 'true',
  })) {
    svg.setAttribute(name, value);
  }
  for (const [tag, attrs] of ICON_NODES[status]) {
    const child = document.createElementNS(SVG, tag);
    for (const [name, value] of Object.entries(attrs)) child.setAttribute(name, String(value));
    svg.append(child);
  }
  return svg;
}

/** One chip for the atom's cluster, reading as the project's style renders it, with its status. */
function fillChips(
  container: HTMLElement,
  keys: string[],
  host: AtomHost,
  pos: () => number | undefined = () => undefined,
) {
  container.textContent = '';
  const signature = clusterSignature(keys);
  const { label, resolved } = describeCluster(
    signature,
    host.citations,
    host.sourceNames,
    host.rendering,
  );
  const offset = host.offsetOf(pos);
  // A cluster no source answers has nothing the check could have read: no status.
  const status = resolved ? (chipStatus(host.statuses, signature, offset)?.status ?? null) : null;
  const chip = document.createElement('span');
  // Merged as the read-only chip's are (`cn`), so a status's colours replace the passed chip's.
  chip.className = cn(
    CHIP_CLASS,
    resolved ? `${CHIP_RESOLVED} cursor-pointer` : CHIP_UNRESOLVED,
    resolved && status && CHIP_STATUS[status],
  );
  chip.setAttribute('data-testid', `citation-chip-${signature}`);
  chip.setAttribute('data-cite-signature', signature);
  if (status) chip.setAttribute('data-cite-status', status);
  if (offset !== null) chip.setAttribute('data-cite-offset', String(offset));
  if (status) chip.append(statusIcon(status));
  const text = document.createElement('span');
  text.className = 'truncate';
  text.textContent = label;
  chip.append(text);
  container.append(chip);
  // The atom is `role="img"`, so its children are not read: its name says what the chip shows -
  // the citation as rendered, the check's status - and what the keys do (issue #367, the raw key
  // is never read out).
  container.setAttribute('aria-label', citationName(spokenLabel(label, keys), status, resolved));
  // No native tooltip: the chip's card is its one surface on hover (issue #485).
  container.removeAttribute('title');
}

/**
 * A cluster's label as read out: a key no source names is shown as itself, one whole part of the
 * label (between the brackets and the `; ` that join the parts); read, it is "an unknown source".
 * Only whole parts are replaced, so a short key never touches a source's name it occurs in.
 */
export function spokenLabel(label: string, keys: readonly string[]): string {
  const raw = new Set(keys);
  return label
    .split(/(; |^\(|\)$)/)
    .map((part) => (raw.has(part) ? 'an unknown source' : part))
    .join('');
}

/** The accessible name of a citation atom of the Write view. */
export function citationName(
  label: string,
  status: CitationStatus | null,
  resolved: boolean,
): string {
  const read = status ? `Citation ${label}, ${STATUS_LABEL[status]}` : `Citation ${label}`;
  return resolved
    ? `${read}. Press Space to open the passage and its check, Enter to edit in Source.`
    : `${read}, not found among the sources. Press Enter to edit in Source.`;
}

function describe(kind: string, label: string, block = false): string {
  switch (kind) {
    case 'math':
      return `Formula: ${label}`;
    case 'citation':
      return `Citation: ${label}`;
    case 'figure':
      return `Figure: ${label || 'no caption'}`;
    case 'figref':
      return 'Figure reference';
    case 'image':
      return `Image: ${label || 'no description'}`;
    case 'footnote':
      return block ? 'Footnote text' : `Footnote reference ${label}`;
    case 'definition':
      return 'Link definition';
    case 'html':
      return 'HTML';
    case 'callout':
      return `Callout: ${label}`;
    case 'table':
      return 'Table';
    case 'rule':
      return 'Horizontal rule';
    default:
      return label || 'Markdown that this view cannot edit';
  }
}

const HINT = 'Edit in Source';

const CONTROL_EVENTS = new Set(['keydown', 'keyup', 'keypress', 'mousedown', 'mouseup', 'click']);

/**
 * Whether `event` belongs to a control the atom's rendering contains (a figure's caption button, a
 * reference's link): the editor leaves it to the control, so Enter and Space activate it and a
 * click does not select the atom first.
 */
function fromControl(event: Event, dom: HTMLElement): boolean {
  if (!CONTROL_EVENTS.has(event.type) || !(event.target instanceof Element)) return false;
  const control = event.target.closest('button, a[href], input, textarea, select');
  return control !== null && control !== dom && dom.contains(control);
}

class AtomInlineView implements NodeView {
  dom: HTMLElement;
  /** The element React renders into (a formula, a figure reference), if any. */
  private portal: HTMLElement | null = null;
  private node: PMNode;
  private readonly host: AtomHost;
  private readonly getPos: () => number | undefined;

  constructor(node: PMNode, getPos: () => number | undefined, host: AtomHost) {
    this.node = node;
    this.getPos = getPos;
    this.host = host;
    this.dom = document.createElement('span');
    this.dom.setAttribute('data-md-atom-inline', '');
    this.dom.setAttribute('contenteditable', 'false');
    this.dom.addEventListener('dblclick', (event) => {
      event.preventDefault();
      this.edit();
    });
    this.dom.addEventListener('click', (event) => {
      const chip = (event.target as HTMLElement).closest<HTMLElement>('[data-cite-signature]');
      const signature = chip?.getAttribute('data-cite-signature');
      if (signature && this.host.resolves(signature)) {
        this.host.onCitationClick?.(signature, this.host.offsetOf(this.getPos));
      }
    });
    this.render();
  }

  private edit() {
    const pos = this.getPos();
    if (pos !== undefined) this.host.onEditInSource?.(pos);
  }

  private render() {
    const { dom } = this;
    const kind = this.node.attrs['kind'] as string;
    const label = this.node.attrs['label'] as string;
    const source = this.node.attrs['source'] as string;
    this.host.unregisterChips(dom);
    if (this.portal) this.host.removeBlock(this.portal);
    this.portal = null;
    dom.textContent = '';
    dom.setAttribute('data-md-kind', kind);
    if (kind === 'figref') {
      // Its rendering is a link that reads as the reference ("obr. 3.2"): no image role over it.
      dom.removeAttribute('role');
      dom.removeAttribute('aria-label');
    } else {
      dom.setAttribute('role', 'img');
      // A citation's name and title are its chip's (`fillChips`).
      dom.setAttribute('aria-label', `${describe(kind, label)}. Press Enter to edit in Source.`);
    }
    // A citation's card and a figure reference's picture are what they show on hover: no native
    // tooltip on top of them (issue #485); the other atoms say how to edit them.
    if (kind === 'citation' || kind === 'figref') dom.removeAttribute('title');
    else dom.title = HINT;
    dom.className = `md-atom-inline md-atom-${kind}`;
    switch (kind) {
      case 'math':
      case 'figref': {
        // Rendered by React (the read-only view's own renderers, through `AtomPortals`).
        const body = document.createElement('span');
        dom.append(body);
        this.portal = body;
        this.host.setBlock(body, { source, kind: `inline-${kind}`, label });
        break;
      }
      case 'citation': {
        const keys = label.split(', ').filter(Boolean);
        fillChips(dom, keys, this.host, this.getPos);
        this.host.registerChips(dom, keys, this.getPos);
        break;
      }
      case 'image': {
        const src = /\(\s*<?([^)\s>]+)/.exec(source)?.[1] ?? '';
        const figure = figureKeyOfUrl(src);
        if (figure !== null) {
          // A figure inside a line (a list item, a quote): drawn by React from the project's figures.
          const body = document.createElement('span');
          dom.append(body);
          this.portal = body;
          this.host.setBlock(body, { source: figure, kind: 'inline-figure', label });
          break;
        }
        const img = document.createElement('img');
        img.src = resolveImageSrc(src);
        img.alt = label;
        img.className = 'my-1 inline-block max-w-full rounded-md border align-bottom';
        dom.append(img);
        break;
      }
      case 'footnote': {
        const sup = document.createElement('sup');
        sup.textContent = `[${label}]`;
        dom.append(sup);
        break;
      }
      case 'link':
        dom.textContent = label.replace(/^<|>$/g, '');
        dom.classList.add('text-primary', 'underline', 'underline-offset-2');
        break;
      default:
        dom.textContent = kind === 'html' ? source : label || source;
        dom.classList.add('font-mono', 'text-[0.85em]', 'text-muted-foreground');
    }
  }

  update(node: PMNode): boolean {
    if (node.type !== this.node.type) return false;
    const changed =
      node.attrs['source'] !== this.node.attrs['source'] ||
      node.attrs['kind'] !== this.node.attrs['kind'] ||
      node.attrs['label'] !== this.node.attrs['label'];
    this.node = node;
    if (changed) this.render();
    return true;
  }

  stopEvent(event: Event): boolean {
    return event.type === 'dblclick' || fromControl(event, this.dom);
  }

  selectNode() {
    this.dom.classList.add('ProseMirror-selectednode');
    this.chipOf()?.dispatchEvent(new CustomEvent(CITATION_SELECT_EVENT, { bubbles: true }));
  }

  deselectNode() {
    this.dom.classList.remove('ProseMirror-selectednode');
    this.chipOf()?.dispatchEvent(new CustomEvent(CITATION_DESELECT_EVENT, { bubbles: true }));
  }

  private chipOf(): HTMLElement | null {
    return this.dom.querySelector<HTMLElement>('[data-cite-signature]');
  }

  ignoreMutation(): boolean {
    return true;
  }

  destroy() {
    this.host.unregisterChips(this.dom);
    if (this.portal) this.host.removeBlock(this.portal);
  }
}

class AtomBlockView implements NodeView {
  dom: HTMLElement;
  private readonly body: HTMLElement;
  private node: PMNode;
  private readonly host: AtomHost;
  private readonly getPos: () => number | undefined;
  private readonly unwatch: () => void;

  constructor(node: PMNode, getPos: () => number | undefined, host: AtomHost) {
    this.node = node;
    this.getPos = getPos;
    this.host = host;
    this.unwatch = host.watchFigures(() => this.name());
    this.dom = document.createElement('div');
    this.dom.setAttribute('data-md-atom-block', '');
    this.dom.setAttribute('contenteditable', 'false');
    this.dom.className = 'md-atom-block';
    this.body = document.createElement('div');
    this.body.className = 'md-atom-body';
    const hint = document.createElement('span');
    hint.className = 'md-atom-hint';
    hint.setAttribute('aria-hidden', 'true');
    hint.setAttribute('data-md-edit', '');
    hint.textContent = HINT;
    this.dom.append(this.body, hint);
    this.dom.addEventListener('dblclick', (event) => {
      event.preventDefault();
      this.edit();
    });
    hint.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
      this.edit();
    });
    this.sync();
  }

  private edit() {
    const pos = this.getPos();
    if (pos !== undefined) this.host.onEditInSource?.(pos);
  }

  /** The atom's accessible name; a figure placed without a caption is named by its own. */
  private name() {
    const kind = this.node.attrs['kind'] as string;
    let label = this.node.attrs['label'] as string;
    if (kind === 'figure' && !label) {
      const key = lonePlacement(this.node.attrs['source'] as string)?.key;
      label = (key && this.host.figureCaption(key)) || '';
    }
    this.dom.setAttribute(
      'aria-label',
      `${describe(kind, kind === 'math' ? 'display formula' : label, true)}. Press Enter to edit in Source.`,
    );
  }

  private sync() {
    const kind = this.node.attrs['kind'] as string;
    const label = this.node.attrs['label'] as string;
    this.dom.setAttribute('data-md-kind', kind);
    this.dom.setAttribute('role', 'group');
    this.name();
    const source = this.node.attrs['source'] as string;
    if (kind === 'footnote' || kind === 'definition' || kind === 'html') {
      // The read-only view draws nothing for these (definitions, footnote texts, HTML it will not
      // render): here they would be invisible and impossible to find, so their source is shown.
      this.host.removeBlock(this.body);
      this.body.textContent = source;
      this.body.className = 'md-atom-body md-atom-source';
    } else {
      this.host.setBlock(this.body, { source, kind, label, pos: this.getPos });
    }
  }

  update(node: PMNode): boolean {
    if (node.type !== this.node.type) return false;
    this.node = node;
    this.sync();
    return true;
  }

  stopEvent(event: Event): boolean {
    return (
      event.type === 'dblclick' ||
      (event.type === 'click' && (event.target as HTMLElement).hasAttribute('data-md-edit')) ||
      fromControl(event, this.dom)
    );
  }

  ignoreMutation(): boolean {
    return true;
  }

  destroy() {
    this.unwatch();
    this.host.removeBlock(this.body);
  }
}

export function nodeViews(host: AtomHost) {
  return {
    atom_inline: (node: PMNode, _view: EditorView, getPos: () => number | undefined) =>
      new AtomInlineView(node, getPos, host),
    atom_block: (node: PMNode, _view: EditorView, getPos: () => number | undefined) =>
      new AtomBlockView(node, getPos, host),
  };
}

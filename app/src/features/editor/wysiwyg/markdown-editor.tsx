import {
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from 'react';
import { createPortal } from 'react-dom';
import type { EditorView } from 'prosemirror-view';

import { FigureInline, FigureRef } from '@/features/editor/components/figure-view';
import { FigureEditContext, FiguresContext } from '@/features/editor/lib/figure-context';
import { InlineMarkdown, MarkdownView } from '@/features/editor/components/markdown-view';
import { cleanCaption, lonePlacement, parseFigrefLabel } from '@/features/editor/lib/figures';
import type { TextRange } from '@/features/editor/lib/anchors';
import { NO_SOURCE_NAMES, type SourceNames } from '@/features/editor/lib/citation-keys';
import { CitationRenderingContext } from '@/features/editor/lib/citation-rendering';
import {
  CitationOffsetBase,
  CitationStatusContext,
  type CitationStatuses,
} from '@/features/editor/lib/citation-evidence';
import type { RagCitation } from '@/features/editor/lib/rag-citation';
import type { EditorSelection } from '@/stores/editor-selection-store';
import { useTextSurfaceStore } from '@/stores/text-surface-store';
import { backToText, belongsToText, onPressOutside } from '@/features/editor/lib/acts-on-text';

import type { EditorCommandId } from '@/features/commands/keys';
import type { FormatId, FormatState } from '@/features/editor/format/format-ids';

import { EditorController, type ControllerProps } from './controller';
import type { HighlightInput } from './editor-highlights';
import { FigureCaptionPopover, type CaptionRequest } from './figure-caption-popover';
import type { CitationAnchor } from './citation-insert';
import { CitationPicker, type CitableSource, type CitationRequest } from './citation-picker';
import { LinkPopover, type LinkRequest } from './link-popover';
import { AtomHost, type BlockAtomRecord } from './node-views';

/** What the sheet gets once the editor exists. */
export interface MarkdownEditorHandle {
  view: EditorView;
  focus: () => void;
  /** Source offsets (UTF-16) of the current selection. */
  sourceSelection: () => { from: number; to: number };
  /** Client `y` of a source offset, from its block (for text the browser has not laid out). */
  locateTop: (start: number) => number | null;
  /** Places a figure as its own paragraph after the current block; false when it cannot. */
  insertFigure: (key: string, caption: string) => boolean;
  /** Puts a reference to a figure at the caret; false when it cannot (in code, read-only). */
  insertFigureReference: (key: string) => boolean;
  /** Open the citation picker at the selection (what Ctrl/Cmd+Alt+K does); false when it cannot. */
  cite: () => boolean;
  /** Selects source offsets `[from, to)` (UTF-16) and scrolls them into view. */
  select: (from: number, to: number) => void;
  /** Runs a Write view command by its id (what its keys do) on the selection; false when it cannot. */
  run: (id: EditorCommandId) => boolean;
  /** The formatting toolbar's (issue #487): runs a formatting command; false when it does nothing. */
  format: (id: FormatId) => boolean;
  /** What the formatting toolbar shows for the selection now. */
  formatState: () => FormatState;
  /** Calls the listener after every change of the document or the selection. */
  subscribe: (listener: () => void) => () => void;
}

export interface MarkdownEditorProps {
  value: string;
  onChange: (value: string) => void;
  onFlush: () => void;
  readOnly?: boolean;
  citations?: readonly RagCitation[];
  /** `Source.kbSourceId` -> file name, for the citation chips' labels. */
  sourceNames?: SourceNames;
  onCitationClick?: ((signature: string, offset: number | null) => void) | undefined;
  /** The section's citation statuses by marker offset (issue #367); null or absent: none shown. */
  statuses?: CitationStatuses | null;
  highlights?: readonly HighlightInput[];
  focusedAnchorId?: string | null;
  onHighlightClick?: (ids: string[]) => void;
  onHighlightsMapped?: (ranges: Map<string, TextRange | null>, external: boolean) => void;
  onSelectionChange?: (selection: EditorSelection | null) => void;
  onEditInSource?: (range: { from: number; to: number }) => void;
  onRefused?: () => void;
  /** Ask for a link target (Ctrl+K); `null` cancels, an empty string removes the link. */
  requestLink?: (current: string | null) => Promise<string | null> | string | null;
  /** The sources the section can cite: `[@` and Ctrl/Cmd+Alt+K pick one. Empty: no picker. */
  citableSources?: readonly CitableSource[];
  /**
   * The section's sources are still loading: `[@` opens the picker anyway and they fill it when
   * they come (a citation typed right after the section opened used to be plain text, issue #255).
   */
  citableSourcesLoading?: boolean;
  onReady?: (handle: MarkdownEditorHandle | null) => void;
  /**
   * The document level of the section's heading 1: its body's headings sit below the section's own
   * heading (`formatting.ts`). 1 by default.
   */
  firstHeadingLevel?: number;
  placeholder?: string;
  ariaLabel?: string;
  initialSelection?: () => { from: number; to: number; focus?: boolean; reveal?: boolean } | null;
  /** Keys typed while the editor was loading (see `WriteBody`): replayed once, when it is created. */
  initialInput?: readonly string[];
  className?: string;
}

const NO_CITATIONS: readonly RagCitation[] = [];
const NO_HIGHLIGHTS: readonly HighlightInput[] = [];

/** Renders the block atoms (callouts, tables, display math, figures...) with the read-only view's renderers. */

function AtomPortals({
  host,
  citations,
  sourceNames,
  onCitationClick,
  onEditCaption,
}: {
  host: AtomHost;
  citations: readonly RagCitation[];
  sourceNames: SourceNames;
  onCitationClick: ((signature: string, offset: number | null) => void) | undefined;
  onEditCaption: (record: BlockAtomRecord, anchor: HTMLElement) => void;
}) {
  useSyncExternalStore(host.subscribe, host.getSnapshot);
  const entries = host.blockEntries();
  // Figure atoms that repeat an earlier placement of their figure (document order): not printed.
  const repeated = new Set<number>();
  const seen = new Set<string>();
  entries
    .map(([, record]) => record)
    .filter((record) => record.kind === 'figure')
    .map((record) => ({ record, pos: record.pos?.() ?? -1 }))
    .sort((a, b) => a.pos - b.pos)
    .forEach(({ record }) => {
      const key = lonePlacement(record.source)?.key;
      if (!key) return;
      if (seen.has(key)) repeated.add(record.id);
      seen.add(key);
    });
  const render = (record: BlockAtomRecord) => {
    if (record.kind === 'inline-math') return <InlineMarkdown markdown={record.source} />;
    if (record.kind === 'inline-figure') {
      return <FigureInline figureKey={record.source} caption={record.label} />;
    }
    if (record.kind === 'inline-figref') {
      const { key, sentenceStart, form } = parseFigrefLabel(record.label);
      return <FigureRef figureKey={key} sentenceStart={sentenceStart} form={form} />;
    }
    // Its chips' offsets count from the block's start in the section (none known: no statuses).
    const base = record.pos ? host.offsetOf(record.pos) : null;
    const view = (
      <CitationOffsetBase.Provider value={base ?? 0}>
        <CitationStatusContext.Provider value={base === null ? null : host.statuses}>
          <MarkdownView
            markdown={record.source}
            citations={citations}
            sourceNames={sourceNames}
            {...(onCitationClick ? { onCitationClick } : {})}
          />
        </CitationStatusContext.Provider>
      </CitationOffsetBase.Provider>
    );
    if (record.kind !== 'figure') return view;
    return (
      <FigureEditContext.Provider
        value={{
          editCaption: (anchor) => onEditCaption(record, anchor),
          repeated: repeated.has(record.id),
        }}
      >
        {view}
      </FigureEditContext.Provider>
    );
  };
  return (
    <>
      {entries.map(([target, record]) => createPortal(render(record), target, String(record.id)))}
    </>
  );
}

/**
 * The Write view when the section is editable (issue #182, phase 5): a ProseMirror editor over the
 * section's Markdown, written back to `onChange` as Markdown with untouched blocks byte-identical
 * (see `source-model.ts`). All behaviour lives in `EditorController`; this component creates it,
 * forwards props and renders the atoms' read-only output.
 */
export function MarkdownEditor(props: MarkdownEditorProps) {
  const [host] = useState(() => new AtomHost());
  const rendering = useContext(CitationRenderingContext);
  const containerRef = useRef<HTMLDivElement>(null);
  const controllerRef = useRef<EditorController | null>(null);
  const readyRef = useRef(props.onReady);
  const [linkRequest, setLinkRequest] = useState<LinkRequest | null>(null);
  const [captionRequest, setCaptionRequest] = useState<CaptionRequest | null>(null);

  /** A figure's caption button: a small form below it; the caption is written into the placement. */
  const editCaption = useCallback((record: BlockAtomRecord, anchor: HTMLElement) => {
    const placed = lonePlacement(record.source);
    const pos = record.pos?.();
    if (!placed || pos === undefined) return;
    const rect = anchor.getBoundingClientRect();
    setCaptionRequest({
      current: placed.caption,
      x: rect.left,
      y: rect.bottom,
      resolve: (value) => {
        setCaptionRequest(null);
        const controller = controllerRef.current;
        // (The figure may have been removed meanwhile: then there is nothing to write.)
        const at = record.pos?.();
        if (value !== null && controller && at !== undefined)
          controller.setFigureCaption(at, value);
        backToText(() => controller?.focus());
      },
    });
  }, []);
  const [citationRequest, setCitationRequest] = useState<CitationRequest | null>(null);

  const openCitation = useRef<CitationRequest | null>(null);
  const [citationSeq, setCitationSeq] = useState(0); // a fresh picker (empty search) per request

  /** The citation picker, next to the caret; settles once, with a marker or `null`. */
  const askForCitation = useCallback(
    (anchor: CitationAnchor) =>
      new Promise<string | null>((resolve) => {
        // A picker already open settles as cancelled first: no promise is left hanging.
        openCitation.current?.resolve(null);
        let settled = false;
        const request: CitationRequest = {
          ...anchor,
          resolve: (marker) => {
            if (settled) return;
            settled = true;
            if (openCitation.current === request) openCitation.current = null;
            setCitationRequest((current) => (current === request ? null : current));
            resolve(marker);
          },
        };
        openCitation.current = request;
        setCitationSeq((n) => n + 1);
        setCitationRequest(request);
      }),
    [],
  );

  /** The link shortcut's prompt: a small form next to the selection (`LinkPopover`). */
  const askForLink = useCallback((current: string | null) => {
    return new Promise<string | null>((resolve) => {
      const view = controllerRef.current?.view;
      let x = 80;
      let y = 80;
      if (view) {
        try {
          const coords = view.coordsAtPos(view.state.selection.to);
          x = coords.left;
          y = coords.bottom;
        } catch {
          // (no layout: the form opens at a fixed place)
        }
      }
      setLinkRequest({
        current,
        x,
        y,
        resolve: (value) => {
          setLinkRequest(null);
          resolve(value);
          // Back to the text, whatever was decided - unless the person moved on elsewhere.
          backToText(() => controllerRef.current?.focus());
        },
      });
    });
  }, []);

  const controllerProps = (p: MarkdownEditorProps): ControllerProps => ({
    value: p.value,
    onChange: p.onChange,
    onFlush: p.onFlush,
    readOnly: p.readOnly ?? false,
    citations: p.citations ?? NO_CITATIONS,
    sourceNames: p.sourceNames ?? NO_SOURCE_NAMES,
    rendering,
    onCitationClick: p.onCitationClick,
    statuses: p.statuses ?? null,
    highlights: p.highlights ?? NO_HIGHLIGHTS,
    focusedId: p.focusedAnchorId ?? null,
    onHighlightClick: (ids) => p.onHighlightClick?.(ids),
    onHighlightsMapped: (ranges) => p.onHighlightsMapped?.(ranges, false),
    onSelectionChange: (selection) => p.onSelectionChange?.(selection),
    onEditInSource: (range) => p.onEditInSource?.(range),
    onRefused: () => p.onRefused?.(),
    requestLink: p.requestLink ?? askForLink,
    requestCitation:
      p.citableSources?.length || p.citableSourcesLoading ? askForCitation : undefined,
    firstHeadingLevel: p.firstHeadingLevel ?? 1,
    placeholder: p.placeholder ?? 'Start writing…',
    ariaLabel: p.ariaLabel ?? 'Section text',
    initialSelection: p.initialSelection,
    initialInput: p.initialInput,
  });

  useLayoutEffect(() => {
    readyRef.current = props.onReady;
  });

  // A figure placed without a caption is named by its own (the atoms' accessible names).
  const projectFigures = useContext(FiguresContext)?.figures;
  useLayoutEffect(() => {
    host.setFigureCaptions(
      new Map(
        [...(projectFigures ?? new Map())].map(
          ([key, figure]) => [key, cleanCaption(figure.caption) || figure.label] as const,
        ),
      ),
    );
  }, [host, projectFigures]);

  useLayoutEffect(() => {
    const container = containerRef.current;
    if (!container) return undefined;
    const controller = new EditorController(container, controllerProps(props), host);
    controllerRef.current = controller;
    readyRef.current?.({
      view: controller.view,
      focus: () => controller.focus(),
      sourceSelection: () => controller.sourceSelection(),
      locateTop: (start) => controller.locateTop(start),
      insertFigure: (key, caption) => controller.insertFigure(key, caption),
      insertFigureReference: (key) => controller.insertFigureReference(key),
      cite: () => controller.cite(),
      select: (from, to) => controller.select(from, to),
      run: (id) => controller.run(id),
      format: (id) => controller.format(id),
      formatState: () => controller.formatState(),
      subscribe: (listener) => controller.subscribe(listener),
    });
    // A selected block's "Edit in Source" hint shows while the person is in the text (issue
    // #506): it goes with a press outside, even where the browser keeps the editor focused (a tap
    // on iOS), and comes back with a press or focus in the text.
    const dom = controller.view.dom;
    const inside = (target: EventTarget | null) =>
      target instanceof Node && (dom.contains(target) || belongsToText(target, null));
    const enter = (event: Event) => {
      if (inside(event.target)) dom.removeAttribute('data-pressed-outside');
    };
    const stopPresses = onPressOutside(inside, () => () => {
      dom.setAttribute('data-pressed-outside', '');
    });
    document.addEventListener('pointerdown', enter, true);
    document.addEventListener('focusin', enter, true);
    return () => {
      stopPresses();
      document.removeEventListener('pointerdown', enter, true);
      document.removeEventListener('focusin', enter, true);
      readyRef.current?.(null);
      controller.destroy();
      controllerRef.current = null;
    };
    // Created once; props are forwarded by the effect below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [host]);

  useLayoutEffect(() => {
    controllerRef.current?.setProps(controllerProps(props));
  });

  // One surface over the text (issue #485): while a form is open the toolbar and peeks give way.
  const formOpen = linkRequest !== null || captionRequest !== null || citationRequest !== null;
  const setForm = useTextSurfaceStore((state) => state.setForm);
  useEffect(() => {
    setForm(formOpen);
    return () => setForm(false);
  }, [formOpen, setForm]);

  return (
    <>
      <div ref={containerRef} className={props.className} />
      {linkRequest ? <LinkPopover request={linkRequest} /> : null}
      {captionRequest ? <FigureCaptionPopover request={captionRequest} /> : null}
      {citationRequest ? (
        <CitationPicker
          key={citationSeq}
          request={citationRequest}
          sources={props.citableSources ?? []}
          loading={props.citableSourcesLoading ?? false}
        />
      ) : null}
      <AtomPortals
        host={host}
        citations={props.citations ?? NO_CITATIONS}
        sourceNames={props.sourceNames ?? NO_SOURCE_NAMES}
        onCitationClick={props.onCitationClick}
        onEditCaption={editCaption}
      />
    </>
  );
}

export default MarkdownEditor;

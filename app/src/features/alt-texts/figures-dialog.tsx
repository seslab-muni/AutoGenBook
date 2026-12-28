import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Check,
  ChevronDown,
  ChevronUp,
  CircleCheck,
  CircleDashed,
  Images,
  LoaderCircle,
  Sparkles,
  Image as ImageIcon,
} from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { handleLlmKeyRequired } from '@/features/account/lib/llm-key-error';
import { figureImageUrl } from '@/api/queries/figures';
import {
  altTexts,
  useDraftAltTextsMutation,
  useSaveAltTextMutation,
} from '@/api/queries/alt-texts';
import type { PlacedFigure } from '@/api/types';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import { HeaderIconButton } from '@/features/editor/components/header-icon-button';
import { problemMessage } from '@/features/editor/margin/errors';
import { useProjectAccess } from '@/features/projects/access';
import { trackRun } from '@/features/runs/hooks/use-run-stream';
import { useProjectRuns } from '@/features/runs/hooks/use-project-runs';
import { cn } from '@/lib/utils';
import { useUiStore } from '@/stores/ui-store';

/** Why an `alt_text` run was refused, by the API's problem `code`. */
const REFUSALS: Record<string, string> = {
  check_active: 'A check, a summary or a drafting run is already running.',
  outline_changed: 'The outline changed since the last run. Start a full run first.',
  nothing_to_describe: 'Every figure has a confirmed text alternative.',
  vision_unavailable: 'No vision model is configured on this server.',
};

function refusal(error: unknown): string {
  const code = error instanceof ApiError ? error.problem?.['code'] : undefined;
  return (typeof code === 'string' && REFUSALS[code]) || problemMessage(error);
}

const STATE = {
  none: { label: 'No text alternative', Icon: CircleDashed, tone: 'text-muted-foreground' },
  drafted: { label: 'Drafted, not confirmed', Icon: Sparkles, tone: 'text-warning-text' },
  confirmed: { label: 'Confirmed', Icon: CircleCheck, tone: 'text-success-text' },
} as const;

function StateIcon({ state }: { state: PlacedFigure['altState'] }) {
  const { label, Icon, tone } = STATE[state];
  return <Icon role="img" aria-label={label} className={cn('size-3.5 shrink-0', tone)} />;
}

/** The sentence of the book that refers to the figure, `▣` drawn as the figure's icon. */
function Sentence({ text }: { text: string }) {
  const parts = text.split('▣');
  return (
    <blockquote className="border-l-2 pl-3 text-sm text-muted-foreground">
      {parts.map((part, index) => (
        <span key={index}>
          {part}
          {index < parts.length - 1 ? (
            <ImageIcon
              role="img"
              aria-label="this figure"
              className="inline size-3.5 align-[-2px]"
            />
          ) : null}
        </span>
      ))}
    </blockquote>
  );
}

/** One line, words as the API keeps them: a text that differs only in spacing is not an edit. */
const normalise = (text: string) => text.split(/\s+/).filter(Boolean).join(' ');

interface Edit {
  text: string;
  /** The text it was typed over. */
  base: string;
}

/** A figure's typed text, unless it is back to what it was typed over. */
function typedText(edits: ReadonlyMap<string, Edit>, key: string): string | undefined {
  const edit = edits.get(key);
  return edit && normalise(edit.text) !== normalise(edit.base) ? edit.text : undefined;
}

/**
 * Issue #459: every picture the book places, one after another from the keyboard - the picture,
 * its caption, the sentence that refers to it and its text alternative, which a person confirms,
 * corrects or writes, and which the vision model can draft.
 */
export function FiguresDialog({ projectId }: { projectId: string }) {
  const open = useUiStore((state) => state.activeModal === 'figures');
  const closeModal = useUiStore((state) => state.closeModal);
  // The body handles Escape inside the text itself (back to the list) before Radix closes.
  const onEscape = useRef<(() => boolean) | null>(null);
  const registerEscape = useCallback((handler: (() => boolean) | null) => {
    onEscape.current = handler;
  }, []);
  return (
    <Dialog open={open} onOpenChange={(next) => !next && closeModal()}>
      <DialogContent
        className="flex max-h-[88vh] flex-col gap-4 overflow-hidden sm:max-w-5xl"
        onOpenAutoFocus={(event) => {
          // The dialog itself until the list is there (which then takes the keyboard).
          event.preventDefault();
          (event.currentTarget as HTMLElement).focus();
        }}
        onEscapeKeyDown={(event) => {
          if (event.isComposing)
            event.preventDefault(); // Escape cancels the composition only
          else if (onEscape.current?.()) event.preventDefault();
        }}
      >
        {open ? <FiguresBody projectId={projectId} registerEscape={registerEscape} /> : null}
      </DialogContent>
    </Dialog>
  );
}

function FiguresBody({
  projectId,
  registerEscape,
}: {
  projectId: string;
  registerEscape: (handler: (() => boolean) | null) => void;
}) {
  const { can } = useProjectAccess();
  const queryClient = useQueryClient();
  const { data, isPending, error } = useQuery(altTexts.placed(projectId));
  const pictures = useMemo(() => (data?.items ?? []).filter((f) => !f.isTable), [data]);
  // Opened on one figure (the export dialog's warning: the first unconfirmed one), else the first.
  const [selectedKey, setSelectedKey] = useState<string | null>(
    () => useUiStore.getState().figureKey,
  );
  const index = Math.max(
    0,
    pictures.findIndex((f) => f.key === selectedKey),
  );
  const figure = pictures[index];
  const selectedRef = useRef<string | undefined>(undefined);
  const { activeRuns } = useProjectRuns(projectId);
  const drafting = activeRuns.some((run) => run.kind === 'alt_text');
  const save = useSaveAltTextMutation(projectId);
  const draft = useDraftAltTextsMutation(projectId);
  // A person's edits are saved during a drafting run too: the run keeps what changed meanwhile.
  const editable = can.edit;

  // What a person typed, by figure, until the server has it (a failed save keeps it, with its
  // error), and the text it was typed over: an edit back to that text is no edit, so a draft that
  // arrives meanwhile shows.
  const [edits, setEdits] = useState<ReadonlyMap<string, Edit>>(new Map());
  const [errors, setErrors] = useState<ReadonlyMap<string, string>>(new Map());
  const inFlight = useRef(new Set<string>());
  const textRef = useRef<HTMLTextAreaElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const skipBlur = useRef(false);

  // Authors see a draft to check it; anyone else only a confirmed text (what an export prints).
  const serverText = (f: PlacedFigure) =>
    can.edit || f.altState === 'confirmed' ? (f.altText ?? '') : '';
  const text = figure ? (typedText(edits, figure.key) ?? serverText(figure)) : '';
  const isDirty = (f: PlacedFigure, from: ReadonlyMap<string, Edit> = edits) => {
    const edit = typedText(from, f.key);
    return edit !== undefined && normalise(edit) !== normalise(f.altText ?? '');
  };
  const dirty = figure !== undefined && isDirty(figure);

  const setEdit = (f: PlacedFigure, value: string | null) =>
    setEdits((current) => {
      const next = new Map(current);
      if (value === null) next.delete(f.key);
      else next.set(f.key, { text: value, base: current.get(f.key)?.base ?? f.altText ?? '' });
      return next;
    });

  /** Saves a figure's text (deduplicated while the same request is in flight). */
  const flush = useCallback(
    async (target: PlacedFigure, confirmed: boolean, typed: string | undefined) => {
      const altText = typed ?? target.altText ?? '';
      const id = `${target.key}\u0000${normalise(altText)}\u0000${confirmed}`;
      if (inFlight.current.has(id)) return;
      inFlight.current.add(id);
      setErrors((current) => {
        if (!current.has(target.key)) return current;
        const next = new Map(current);
        next.delete(target.key);
        return next;
      });
      try {
        const saved = await save.mutateAsync({
          figureKey: target.key,
          body: { altText, confirmed },
        });
        setEdits((current) => {
          const edit = current.get(target.key);
          if (edit === undefined || normalise(edit.text) !== normalise(saved.altText ?? ''))
            return current;
          const next = new Map(current);
          next.delete(target.key);
          return next;
        });
      } catch (err) {
        const message = problemMessage(err);
        setErrors((current) => new Map(current).set(target.key, message));
        // A figure no longer in view (or a dialog already closed) says so in a toast.
        if (target.key !== selectedRef.current) toast.error(`${target.sectionNumber}: ${message}`);
      } finally {
        inFlight.current.delete(id);
      }
    },
    [save],
  );

  const select = useCallback(
    (step: number) => {
      if (!figure) return;
      if (editable && isDirty(figure)) void flush(figure, false, typedText(edits, figure.key));
      const next = pictures[Math.min(pictures.length - 1, Math.max(0, index + step))];
      if (next) setSelectedKey(next.key);
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps -- isDirty reads `edits`, listed
    [figure, editable, flush, pictures, index, edits],
  );

  const confirm = useCallback(() => {
    if (!figure || !editable || !normalise(text)) return;
    if (isDirty(figure) || figure.altState !== 'confirmed') {
      void flush(figure, true, typedText(edits, figure.key));
    }
    const next = pictures[Math.min(pictures.length - 1, index + 1)];
    if (next) setSelectedKey(next.key);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- isDirty reads `edits`, listed
  }, [figure, editable, text, flush, pictures, index, edits]);

  const startDraft = useCallback(
    (figureKeys: string[] | null) => {
      if (draft.isPending) return;
      draft.mutate(
        { figureKeys },
        {
          onSuccess: (run) => trackRun(run.id, queryClient, projectId),
          onError: (err) => {
            if (!handleLlmKeyRequired(err)) toast.error(refusal(err));
          },
        },
      );
    },
    [draft, queryClient, projectId],
  );

  // Escape in the text: back to the list, the edit dropped (any change of words would confirm).
  useEffect(() => {
    registerEscape(() => {
      if (document.activeElement !== textRef.current || !figure) return false;
      skipBlur.current = true; // the blur that follows must not save what is being dropped
      setEdit(figure, null);
      setErrors((current) => {
        if (!current.has(figure.key)) return current;
        const next = new Map(current);
        next.delete(figure.key);
        return next;
      });
      listRef.current?.focus();
      return true;
    });
    return () => registerEscape(null);
  }, [registerEscape, figure]);

  // For the handlers that run after a render (a save settling, the dialog closing).
  const latest = useRef({ pictures, edits });
  useEffect(() => {
    selectedRef.current = figure?.key;
    latest.current = { pictures, edits };
  });

  // The list takes the keyboard once the figures are there.
  const ready = figure !== undefined;
  useEffect(() => {
    if (ready) listRef.current?.focus();
  }, [ready]);

  // The selected row stays in view as the keyboard moves through the list.
  useEffect(() => {
    listRef.current
      ?.querySelector<HTMLElement>('[aria-selected="true"]')
      ?.scrollIntoView({ block: 'nearest' });
  }, [index]);

  // Closing the dialog saves what was typed and not yet saved.
  useEffect(
    () => () => {
      selectedRef.current = undefined; // any failure from here on is reported in a toast
      if (!editable) return;
      const { pictures: all, edits: typed } = latest.current;
      for (const f of all) if (isDirty(f, typed)) void flush(f, false, typedText(typed, f.key));
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps -- on unmount only
    [],
  );

  // The list: Up/Down move, Enter confirms the text as it stands and moves on, E (or F2) edits it.
  const onListKey = (event: React.KeyboardEvent) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      select(event.key === 'ArrowDown' ? 1 : -1);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      confirm();
    } else if ((event.key === 'e' || event.key === 'E' || event.key === 'F2') && editable) {
      event.preventDefault();
      textRef.current?.focus();
      textRef.current?.select();
    }
  };
  // The text: Enter confirms and moves on, back to the list (Escape: see `onEscape`).
  const onTextKey = (event: React.KeyboardEvent) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      skipBlur.current = true; // confirm() saves it; the blur that follows must not again
      confirm();
      listRef.current?.focus();
    } else if (event.altKey && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
      event.preventDefault();
      select(event.key === 'ArrowDown' ? 1 : -1);
    }
  };
  // Buttons and rows do not take the focus from the text: their click saves it, not a blur first.
  const keepFocus = (event: React.MouseEvent) => event.preventDefault();

  const unconfirmed = pictures.filter((f) => f.altState !== 'confirmed');
  const saveError = figure ? errors.get(figure.key) : undefined;

  return (
    <>
      <DialogHeader className="flex-row items-center justify-between gap-2 pr-8">
        <DialogTitle className="flex items-center gap-2">
          <Images className="size-4" aria-hidden="true" />
          Figures
        </DialogTitle>
        <DialogDescription className="sr-only">
          Every picture of the book with the sentence that refers to it and its text alternative.
        </DialogDescription>
        {can.run && pictures.length > 0 ? (
          <HeaderIconButton
            label={drafting ? 'Drafting text alternatives' : 'Draft the unconfirmed ones'}
            tooltip={
              drafting
                ? 'Drafting text alternatives'
                : `Draft the unconfirmed ones (${unconfirmed.length})`
            }
            disabled={drafting || draft.isPending || unconfirmed.length === 0}
            onClick={() => startDraft(null)}
          >
            {drafting ? <LoaderCircle className="animate-spin" /> : <Sparkles />}
          </HeaderIconButton>
        ) : null}
      </DialogHeader>
      {isPending ? (
        <Skeleton className="h-72 w-full" />
      ) : error ? (
        <p role="alert" className="text-sm text-destructive-text">
          {problemMessage(error)}
        </p>
      ) : pictures.length === 0 || !figure ? (
        <div className="flex h-40 items-center justify-center text-muted-foreground">
          <ImageIcon className="size-6" role="img" aria-label="No figures in the book" />
        </div>
      ) : (
        <div className="grid min-h-0 grid-cols-[13rem_1fr] gap-4">
          <div
            ref={listRef}
            role="listbox"
            aria-label="Figures"
            aria-activedescendant={`alt-option-${figure.key}`}
            tabIndex={0}
            onKeyDown={onListKey}
            className="custom-scrollbar flex min-h-0 flex-col gap-1 overflow-y-auto rounded-md border p-1 outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
          >
            {pictures.map((f, i) => (
              <div
                key={f.key}
                id={`alt-option-${f.key}`}
                role="option"
                aria-selected={i === index}
                onMouseDown={keepFocus}
                onClick={() => select(i - index)}
                className={cn(
                  'flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-sm',
                  i === index ? 'bg-accent text-accent-foreground' : 'hover:bg-muted',
                )}
              >
                <img
                  src={figureImageUrl(projectId, f.key, 'thumb')}
                  alt=""
                  className="size-9 shrink-0 rounded border bg-white object-contain"
                />
                <span className="min-w-0 flex-1 truncate">
                  <span className="font-mono text-xs">{f.sectionNumber}</span> {f.caption}
                </span>
                <StateIcon state={f.altState} />
              </div>
            ))}
          </div>
          <div className="custom-scrollbar grid min-h-0 grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-4 overflow-y-auto pr-1">
            <img
              src={figureImageUrl(projectId, figure.key, 'full')}
              alt={(figure.altState === 'confirmed' && figure.altText) || figure.caption}
              className="max-h-[60vh] w-full rounded border bg-white object-contain"
            />
            <div className="flex min-w-0 flex-col gap-3">
              <div className="flex items-start justify-between gap-2">
                <p className="text-sm">
                  <span className="font-mono text-xs text-muted-foreground">
                    {figure.sectionNumber}
                  </span>{' '}
                  <span className="italic">{figure.caption}</span>
                </p>
                <div className="flex shrink-0 items-center gap-1">
                  <HeaderIconButton
                    label="Previous figure"
                    onMouseDown={keepFocus}
                    tooltip="Previous figure (↑)"
                    disabled={index === 0}
                    onClick={() => select(-1)}
                  >
                    <ChevronUp />
                  </HeaderIconButton>
                  <HeaderIconButton
                    label="Next figure"
                    onMouseDown={keepFocus}
                    tooltip="Next figure (↓)"
                    disabled={index === pictures.length - 1}
                    onClick={() => select(1)}
                  >
                    <ChevronDown />
                  </HeaderIconButton>
                </div>
              </div>
              {figure.sentence ? <Sentence text={figure.sentence} /> : null}
              <div className="flex items-start gap-2">
                <Textarea
                  ref={textRef}
                  aria-label="Text alternative"
                  value={text}
                  readOnly={!editable}
                  maxLength={600}
                  rows={4}
                  onChange={(event) => setEdit(figure, event.target.value)}
                  onKeyDown={onTextKey}
                  onBlur={() => {
                    if (skipBlur.current) skipBlur.current = false;
                    else if (editable && isDirty(figure)) {
                      void flush(figure, false, typedText(edits, figure.key));
                    }
                  }}
                  className="min-h-24 flex-1 resize-y"
                />
                <div className="flex flex-col items-center gap-1">
                  {dirty ? null : <StateIcon state={figure.altState} />}
                  {can.edit ? (
                    <HeaderIconButton
                      label="Confirm"
                      onMouseDown={keepFocus}
                      tooltip="Confirm (Enter)"
                      disabled={!editable || !normalise(text)}
                      onClick={confirm}
                    >
                      <Check />
                    </HeaderIconButton>
                  ) : null}
                  {can.run ? (
                    <HeaderIconButton
                      label={figure.altText ? 'Draft again' : 'Draft'}
                      tooltip={figure.altText ? 'Draft again' : 'Draft'}
                      disabled={drafting || draft.isPending || dirty}
                      onClick={() => startDraft([figure.key])}
                    >
                      <Sparkles />
                    </HeaderIconButton>
                  ) : null}
                </div>
              </div>
              {saveError ? (
                <p role="alert" className="text-sm text-destructive-text">
                  {saveError}
                </p>
              ) : null}
            </div>
          </div>
        </div>
      )}
    </>
  );
}

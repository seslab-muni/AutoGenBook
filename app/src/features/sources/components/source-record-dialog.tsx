import { useState, type FormEvent, type KeyboardEvent } from 'react';
import { flushSync } from 'react-dom';
import { Building2, Check, Plus, RotateCw, Sparkles, UserRound, X } from 'lucide-react';

import { ApiError } from '@/api/client';
import {
  useConfirmSourceRecordMutation,
  useLookupSourceRecordMutation,
  useResolveSourceRecordMutation,
  useUpdateSourceMutation,
} from '@/api/queries/sources';
import type { CslItem, CslType, Source } from '@/api/types';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { RecordStatusTooltipIcon } from '@/features/sources/components/source-status-icons';
import {
  detectIdentifier,
  IDENTIFIER_LABELS,
  lookupBody,
  type IdentifierKind,
} from '@/features/sources/lib/identifier';
import {
  COMMON_TYPES,
  defaultType,
  draftFromRecord,
  emptyName,
  errorsFromValidation,
  fieldLabel,
  firstInvalidField,
  MAX_CSL_NAMES,
  recordFromDraft,
  sameRecord,
  showsAccessed,
  toggleOrganisation,
  validateDraft,
  visibleFields,
  type DraftErrors,
  type DraftField,
  type NameDraft,
  type RecordDraft,
  type RecordField,
} from '@/features/sources/lib/record-draft';
import { recordState } from '@/features/sources/lib/source-status';
import { cn } from '@/lib/utils';

const LABEL = 'text-xs font-semibold text-foreground';

function lookupError(error: unknown, kind: IdentifierKind): string {
  const name = IDENTIFIER_LABELS[kind];
  if (error instanceof ApiError) {
    if (error.status === 404) return `No record found for this ${name}`;
    if (error.status === 422) return error.problem?.detail ?? `Not a valid ${name}`;
    if (error.status === 429) return 'Too many lookups; try again in a minute';
    if (error.status === 503) return 'Lookups are unavailable right now';
  }
  return 'Lookup failed';
}

function confirmError(error: unknown): string {
  if (error instanceof ApiError && error.problem?.code === 'bib_changed') {
    return 'The suggestion changed meanwhile; check it again';
  }
  return error instanceof ApiError
    ? (error.problem?.title ?? 'Could not confirm')
    : 'Could not confirm';
}

function saveError(error: unknown): string {
  if (error instanceof ApiError) {
    const detail = error.problem?.detail;
    return typeof detail === 'string' && detail
      ? detail
      : (error.problem?.title ?? 'Could not save');
  }
  return 'Could not save';
}

/** The element a field's error sends focus to. */
function fieldId(field: DraftField): string {
  return field === 'authors' ? 'record-author-0' : `record-${field}`;
}

function IconAction({
  label,
  children,
  ...props
}: React.ComponentProps<typeof Button> & { label: string }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button type="button" variant="ghost" size="icon-sm" aria-label={label} {...props}>
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

interface QuickFillProps {
  projectId: string;
  sourceId: string;
  /** The form from a lookup; `found` is the record as looked up, with its `lookupToken`. */
  onFilled: (draft: RecordDraft, found: LookedUp) => void;
}

/** A record an identifier lookup returned: saved unchanged it stays `verified`. */
interface LookedUp {
  record: CslItem;
  token: string | null;
  draft: RecordDraft;
}

/** One box for a DOI, ISBN, arXiv id or BibTeX entry: recognised as typed, looked up on Enter. */
function QuickFill({ projectId, sourceId, onFilled }: QuickFillProps) {
  const [text, setText] = useState('');
  const [error, setError] = useState<string | null>(null);
  const lookup = useLookupSourceRecordMutation(projectId, sourceId);
  const detected = detectIdentifier(text);
  const actionLabel = detected ? `Fill from ${IDENTIFIER_LABELS[detected.kind]}` : 'Fill';

  function run() {
    if (lookup.isPending) return;
    if (!detected) {
      if (text.trim()) setError('Not a DOI, ISBN, arXiv ID or BibTeX entry');
      return;
    }
    setError(null);
    lookup.mutate(lookupBody(detected), {
      onSuccess: (result) => {
        setText('');
        const draft = draftFromRecord(result.record);
        onFilled(draft, { record: result.record, token: result.lookupToken ?? null, draft });
      },
      onError: (failure) => setError(lookupError(failure, detected.kind)),
    });
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // A BibTeX entry spans lines; anything else is looked up on Enter.
    if (event.key === 'Enter' && !event.shiftKey && detected?.kind !== 'bibtex') {
      event.preventDefault();
      run();
    }
  }

  return (
    <div className="space-y-1">
      <div className="flex items-start gap-2">
        <Textarea
          rows={1}
          value={text}
          onChange={(event) => {
            setText(event.target.value);
            setError(null);
          }}
          onKeyDown={handleKeyDown}
          placeholder="DOI, ISBN, arXiv ID or BibTeX"
          aria-label="DOI, ISBN, arXiv ID or BibTeX"
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? 'record-quick-fill-error' : undefined}
          className="max-h-40 min-h-9 resize-none font-mono text-xs md:text-xs"
        />
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              type="button"
              variant="outline"
              size="icon"
              aria-label={actionLabel}
              disabled={!detected || lookup.isPending}
              onClick={run}
            >
              <Sparkles className={cn(lookup.isPending && 'animate-pulse')} />
            </Button>
          </TooltipTrigger>
          <TooltipContent>{actionLabel}</TooltipContent>
        </Tooltip>
      </div>
      {error ? (
        <p id="record-quick-fill-error" role="alert" className="text-xs text-destructive-text">
          {error}
        </p>
      ) : null}
    </div>
  );
}

interface AuthorRowProps {
  name: NameDraft;
  index: number;
  onChange: (name: NameDraft) => void;
  onRemove: () => void;
}

function AuthorRow({ name, index, onChange, onRemove }: AuthorRowProps) {
  const position = index + 1;
  return (
    <div className="flex items-center gap-1.5">
      <IconAction
        label={`Author ${position}: organisation`}
        aria-pressed={name.organisation}
        onClick={() => onChange(toggleOrganisation(name))}
      >
        {name.organisation ? <Building2 /> : <UserRound />}
      </IconAction>
      {name.organisation ? (
        <Input
          id={`record-author-${index}`}
          value={name.literal}
          onChange={(event) => onChange({ ...name, literal: event.target.value })}
          placeholder="Organisation"
          aria-label={`Author ${position} organisation`}
          className="h-8 text-xs"
        />
      ) : (
        <>
          <Input
            id={`record-author-${index}`}
            value={name.family}
            onChange={(event) => onChange({ ...name, family: event.target.value })}
            placeholder="Family name"
            aria-label={`Author ${position} family name`}
            className="h-8 text-xs"
          />
          <Input
            value={name.given}
            onChange={(event) => onChange({ ...name, given: event.target.value })}
            placeholder="Given names"
            aria-label={`Author ${position} given names`}
            className="h-8 text-xs"
          />
        </>
      )}
      <IconAction label={`Remove author ${position}`} onClick={onRemove}>
        <X />
      </IconAction>
    </div>
  );
}

interface TextFieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  error?: string | undefined;
  type?: string;
  inputMode?: React.HTMLAttributes<HTMLInputElement>['inputMode'];
}

function TextField({ id, label, value, onChange, error, type, inputMode }: TextFieldProps) {
  return (
    <div className="space-y-1">
      <label htmlFor={id} className={LABEL}>
        {label}
      </label>
      <Input
        id={id}
        value={value}
        type={type ?? 'text'}
        {...(inputMode ? { inputMode } : {})}
        onChange={(event) => onChange(event.target.value)}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? `${id}-error` : undefined}
        className="h-8 text-xs"
      />
      {error ? (
        <p id={`${id}-error`} className="text-[11px] text-destructive-text">
          {error}
        </p>
      ) : null}
    </div>
  );
}

/** The form's rows of variables; a row shows the ones `visibleFields` keeps, in fixed columns. */
const FIELD_ROWS: readonly { fields: readonly RecordField[]; columns: string }[] = [
  { fields: ['container-title'], columns: 'grid-cols-1' },
  { fields: ['publisher', 'publisher-place'], columns: 'grid-cols-2' },
  { fields: ['volume', 'issue', 'page'], columns: 'grid-cols-3' },
  { fields: ['DOI', 'ISBN'], columns: 'grid-cols-2' },
  { fields: ['URL'], columns: 'grid-cols-1' },
];

interface SourceRecordDialogProps {
  projectId: string;
  /** The live source (refetched while a lookup runs), so the dialog follows its record state. */
  source: Source;
  onClose: () => void;
}

/**
 * The source's bibliographic record as a CSL-JSON form (issue #175): a quick fill from an
 * identifier or BibTeX, a suggested record to confirm, a lookup to run again. Saving stores the
 * form as the source's `manual` record, or keeps a looked-up record `verified` when saved unchanged.
 */
export function SourceRecordDialog({ projectId, source, onClose }: SourceRecordDialogProps) {
  const [initial, setInitial] = useState<RecordDraft>(() =>
    draftFromRecord(source.bibRecord, defaultType(source.type)),
  );
  const [draft, setDraft] = useState<RecordDraft>(initial);
  const [filled, setFilled] = useState(false);
  const [lookedUp, setLookedUp] = useState<LookedUp | null>(null);
  const [errors, setErrors] = useState<DraftErrors>({});
  const [saveFailure, setSaveFailure] = useState<string | null>(null);
  const [shownRecord, setShownRecord] = useState(source.bibRecord);

  const update = useUpdateSourceMutation(projectId, source.id);
  const confirm = useConfirmSourceRecordMutation(projectId, source.id);
  const resolve = useResolveSourceRecordMutation(projectId, source.id);

  const dirty = filled || !sameRecord(draft, initial);
  // A lookup that finishes while the dialog is open replaces an untouched form.
  if (source.bibRecord !== shownRecord) {
    setShownRecord(source.bibRecord);
    if (!dirty) {
      const next = draftFromRecord(source.bibRecord, defaultType(source.type));
      setInitial(next);
      setDraft(next);
    }
  }

  const state = recordState(source);
  const confirmedAt = source.bibResolvedAt;
  const canConfirm = state === 'suggested' && !dirty && confirmedAt != null;
  const busy = update.isPending || confirm.isPending;
  const typeOptions = COMMON_TYPES.some((option) => option.type === draft.type)
    ? COMMON_TYPES
    : [{ type: draft.type, label: draft.type }, ...COMMON_TYPES];

  function patch(changes: Partial<RecordDraft>) {
    setDraft((current) => ({ ...current, ...changes }));
  }

  function setField(field: RecordField, value: string) {
    setDraft((current) => ({ ...current, fields: { ...current.fields, [field]: value } }));
  }

  function setAuthor(index: number, name: NameDraft) {
    setDraft((current) => ({
      ...current,
      authors: current.authors.map((existing, i) => (i === index ? name : existing)),
    }));
  }

  /** Shows `found` and moves focus to the first invalid field, whose error it then announces. */
  function showErrors(found: DraftErrors): boolean {
    flushSync(() => setErrors(found));
    const first = firstInvalidField(found);
    if (first) document.getElementById(fieldId(first))?.focus();
    return first !== undefined;
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (canConfirm) {
      confirm.mutate(confirmedAt, { onSuccess: onClose });
      return;
    }
    setSaveFailure(null);
    if (showErrors(validateDraft(draft))) return;
    // Saved exactly as looked up, the record keeps the lookup's `verified`; any edit makes it the user's.
    const unchanged = lookedUp?.token && sameRecord(draft, lookedUp.draft);
    update.mutate(
      unchanged
        ? { bibRecord: lookedUp.record, bibLookupToken: lookedUp.token }
        : { bibRecord: recordFromDraft(draft) },
      {
        onSuccess: onClose,
        onError: (failure) => {
          const found =
            failure instanceof ApiError && failure.status === 422
              ? errorsFromValidation(failure.problem?.detail)
              : null;
          if (!found || !showErrors(found)) setSaveFailure(saveError(failure));
        },
      },
    );
  }

  const fields = visibleFields(draft);

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="custom-scrollbar max-h-[calc(100vh-4rem)] overflow-y-auto sm:max-w-2xl [&>*]:min-w-0">
        <DialogHeader>
          <DialogTitle className="flex min-w-0 items-center gap-2 pr-6 text-base">
            <RecordStatusTooltipIcon source={source} />
            <span className="min-w-0 truncate" title={source.name}>
              {source.name}
            </span>
          </DialogTitle>
          <DialogDescription className="sr-only">Bibliographic record</DialogDescription>
        </DialogHeader>

        <QuickFill
          projectId={projectId}
          sourceId={source.id}
          onFilled={(next, found) => {
            setDraft(next);
            setLookedUp(found);
            setFilled(true);
            setErrors({});
          }}
        />

        <form id="source-record-form" className="space-y-3" onSubmit={handleSubmit} noValidate>
          <div className="grid grid-cols-[1fr_7rem] gap-3">
            <div className="space-y-1">
              <label htmlFor="record-type" className={LABEL}>
                Type
              </label>
              <Select value={draft.type} onValueChange={(type) => patch({ type: type as CslType })}>
                <SelectTrigger id="record-type" size="sm" className="w-full text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {typeOptions.map((option) => (
                    <SelectItem key={option.type} value={option.type} className="text-xs">
                      {option.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <TextField
              id="record-year"
              label="Year"
              inputMode="numeric"
              value={draft.year}
              onChange={(year) => patch({ year })}
              error={errors.year}
            />
          </div>

          <TextField
            id="record-title"
            label="Title"
            value={draft.title}
            onChange={(title) => patch({ title })}
            error={errors.title}
          />

          <fieldset
            className="space-y-1.5"
            aria-describedby={errors.authors ? 'record-authors-error' : undefined}
          >
            <div className="flex items-center justify-between">
              <legend className={LABEL}>Authors</legend>
              <IconAction
                label="Add author"
                disabled={draft.authors.length >= MAX_CSL_NAMES}
                onClick={() => patch({ authors: [...draft.authors, emptyName()] })}
              >
                <Plus />
              </IconAction>
            </div>
            {draft.authors.map((name, index) => (
              <AuthorRow
                key={name.key}
                name={name}
                index={index}
                onChange={(next) => setAuthor(index, next)}
                onRemove={() => patch({ authors: draft.authors.filter((_, i) => i !== index) })}
              />
            ))}
            {errors.authors ? (
              <p id="record-authors-error" className="text-[11px] text-destructive-text">
                {errors.authors}
              </p>
            ) : null}
          </fieldset>

          {FIELD_ROWS.map((row) => {
            const shown = row.fields.filter((field) => fields.includes(field));
            if (shown.length === 0) return null;
            return (
              <div key={row.fields.join()} className={cn('grid gap-3', row.columns)}>
                {shown.map((field) => (
                  <TextField
                    key={field}
                    id={`record-${field}`}
                    label={fieldLabel(field, draft.type)}
                    value={draft.fields[field]}
                    onChange={(value) => setField(field, value)}
                    error={errors[field]}
                    {...(field === 'URL' ? { type: 'url' } : {})}
                  />
                ))}
              </div>
            );
          })}
          {showsAccessed(draft) ? (
            <div className="grid grid-cols-2 gap-3">
              <TextField
                id="record-accessed"
                label="Accessed"
                type="date"
                value={draft.accessed}
                onChange={(accessed) => patch({ accessed })}
              />
            </div>
          ) : null}
        </form>

        {confirm.isError || saveFailure ? (
          <p role="alert" className="text-xs text-destructive-text">
            {confirm.isError ? confirmError(confirm.error) : saveFailure}
          </p>
        ) : null}

        <DialogFooter className="items-center sm:justify-between">
          {state !== 'manual' ? (
            <IconAction
              label="Look up again"
              disabled={state === 'resolving' || resolve.isPending}
              onClick={() => resolve.mutate()}
            >
              <RotateCw className={cn(state === 'resolving' && 'animate-spin')} />
            </IconAction>
          ) : (
            <span />
          )}
          <div className="flex gap-2">
            <Button type="button" variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button
              type="submit"
              form="source-record-form"
              disabled={busy || (!dirty && !canConfirm)}
            >
              {canConfirm ? <Check /> : null}
              {canConfirm ? 'Confirm' : 'Save'}
            </Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

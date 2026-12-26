import {
  BookAlert,
  BookCheck,
  BookMarked,
  BookX,
  CircleCheck,
  CircleDot,
  LoaderCircle,
  OctagonX,
  ScanText,
  TriangleAlert,
  type LucideIcon,
} from 'lucide-react';

import type { Source, SourceJob } from '@/api/types';

/** The source job that resolves a source's bibliographic record (`api/application/bibliography.py:KIND`). */
export const BIBLIOGRAPHY_JOB = 'bibliography';

/**
 * Where a source stands in the knowledge base. `pending` is a source no run has indexed yet
 * (`status: ready`, issue #10); `processing` is any upload-time job other than the record lookup
 * still queued or running on it.
 */
export type IndexState = 'indexed' | 'processing' | 'pending' | 'error';

/**
 * Where a source's bibliographic record stands: the API's `bibStatus`, except that a queued or
 * running lookup reads `resolving`, a failed one that left no record reads `failed`, and a scan
 * that gave the lookup no text to read (the job's `reason`, issue #401) reads `unread`.
 */
export type RecordState =
  'verified' | 'manual' | 'suggested' | 'missing' | 'unread' | 'resolving' | 'failed';

/** The lookup's reasons that say a scan's pages could not be read (well). */
const UNREAD_REASONS: ReadonlySet<SourceJob['reason']> = new Set([
  'scan',
  'ocr_failed',
  'ocr_language',
]);

export interface StatePresentation {
  label: string;
  icon: LucideIcon;
  /** Text colour from the theme's `*-text` tokens, which hold contrast in light and dark. */
  className: string;
  spin?: boolean;
}

export function isActiveJob(job: Pick<SourceJob, 'status'>): boolean {
  return job.status === 'queued' || job.status === 'running';
}

export function hasActiveJobs(source: Pick<Source, 'jobs'>): boolean {
  return source.jobs.some(isActiveJob);
}

export function bibliographyJob(source: Pick<Source, 'jobs'>): SourceJob | undefined {
  return source.jobs.find((job) => job.kind === BIBLIOGRAPHY_JOB);
}

export function indexState(source: Pick<Source, 'status' | 'jobs'>): IndexState {
  if (source.status === 'error') return 'error';
  if (source.jobs.some((job) => job.kind !== BIBLIOGRAPHY_JOB && isActiveJob(job))) {
    return 'processing';
  }
  return source.status === 'indexed' ? 'indexed' : 'pending';
}

export function recordState(source: Pick<Source, 'bibStatus' | 'jobs'>): RecordState {
  const job = bibliographyJob(source);
  if (job && isActiveJob(job)) return 'resolving';
  if (source.bibStatus === 'missing' && job?.status === 'failed') return 'failed';
  if (source.bibStatus === 'missing' && UNREAD_REASONS.has(job?.reason)) return 'unread';
  return source.bibStatus;
}

/** A record the user still has to supply or confirm. */
export function needsAttention(state: RecordState): boolean {
  return state === 'missing' || state === 'unread' || state === 'suggested' || state === 'failed';
}

export const INDEX_STATE_PRESENTATION: Record<IndexState, StatePresentation> = {
  indexed: { label: 'Indexed', icon: CircleCheck, className: 'text-success-text' },
  processing: {
    label: 'Processing',
    icon: LoaderCircle,
    className: 'text-warning-text',
    spin: true,
  },
  pending: { label: 'Indexed on the next run', icon: CircleDot, className: 'text-warning-text' },
  error: { label: 'Not indexed', icon: OctagonX, className: 'text-destructive-text' },
};

export const RECORD_STATE_PRESENTATION: Record<RecordState, StatePresentation> = {
  verified: { label: 'Record verified', icon: BookCheck, className: 'text-success-text' },
  manual: { label: 'Record confirmed', icon: BookMarked, className: 'text-success-text' },
  suggested: { label: 'Record to confirm', icon: BookAlert, className: 'text-warning-text' },
  missing: { label: 'No record', icon: BookX, className: 'text-warning-text' },
  unread: { label: 'No record', icon: ScanText, className: 'text-warning-text' },
  resolving: {
    label: 'Looking up the record',
    icon: LoaderCircle,
    className: 'text-muted-foreground',
    spin: true,
  },
  failed: {
    label: 'Record lookup failed',
    icon: TriangleAlert,
    className: 'text-destructive-text',
  },
};

export function indexLabel(source: Pick<Source, 'status' | 'jobs' | 'chunksCount'>): string {
  const state = indexState(source);
  const label = INDEX_STATE_PRESENTATION[state].label;
  return state === 'indexed' && source.chunksCount != null
    ? `${label} · ${source.chunksCount} chunks`
    : label;
}

/** The record state's wording, with a failed lookup's error appended (for tooltips). */
export function recordLabel(source: Pick<Source, 'bibStatus' | 'jobs'>): string {
  const state = recordState(source);
  const label = RECORD_STATE_PRESENTATION[state].label;
  const job = bibliographyJob(source);
  if (state === 'failed' && job?.error) return `${label}: ${job.error}`;
  // No record, and why: the services did not answer the last attempt, or a scan was not read.
  if ((state === 'missing' || state === 'unread') && job?.note) return `${label}: ${job.note}`;
  return label;
}

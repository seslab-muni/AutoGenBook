import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import { ApiError } from '@/api/client';
import { digestKeys, useSaveDigestMutation } from '@/api/queries/digests';
import type { ChapterDigest } from '@/api/types';
import { problemMessage } from '@/features/editor/margin/errors';
import { draftKey, type DraftTerm } from '@/features/digests/model';

const SAVE_DELAY_MS = 800;

export interface DigestDraft {
  summary: string;
  terms: DraftTerm[];
}

export type SaveState = 'saved' | 'saving' | 'pending' | 'incomplete' | 'error' | 'conflict';

const collapse = (text: string) => text.split(/\s+/).filter(Boolean).join(' ');
const complete = (t: DraftTerm) => collapse(t.term) !== '' && collapse(t.definition) !== '';
const blank = (t: DraftTerm) => collapse(t.term) === '' && collapse(t.definition) === '';

/** What a save sends: the summary and the complete terms, as the server stores them. */
function payloadOf(draft: DigestDraft) {
  return {
    summary: draft.summary.trim(),
    terms: draft.terms.filter(complete).map((t) => ({
      term: collapse(t.term),
      definition: collapse(t.definition),
      nodeId: t.nodeId,
    })),
  };
}

function snapshot(
  summary: string,
  terms: { term: string; definition: string; nodeId?: string | null }[],
) {
  return JSON.stringify([
    summary.trim(),
    terms.map((t) => [t.term, t.definition, t.nodeId ?? null]),
  ]);
}

/** The digest as a form: its terms keep the keys they had (by position), so nothing remounts. */
export function toDraft(digest: ChapterDigest | undefined, previous?: DigestDraft): DigestDraft {
  return {
    summary: digest?.summary ?? '',
    terms: (digest?.terms ?? []).map((t, i) => ({
      key: previous?.terms[i]?.key ?? draftKey(),
      term: t.term,
      definition: t.definition,
      nodeId: t.nodeId ?? null,
    })),
  };
}

/**
 * Issue #449: a chapter digest edited in place and saved as it is typed.
 *
 * - One save is in flight at a time; what was typed meanwhile goes in the next. Each save names the
 *   text it was based on (`expectedContentHash`), so someone else's change is never overwritten.
 * - The form follows the server only while nothing typed is waiting. A text this form saved itself
 *   never replaces it, so typing goes on across an autosave.
 * - A term without its definition (or the other way round) stays in the form and is not sent: the
 *   state says `incomplete`.
 * - A conflict keeps what was typed: `keepMine` saves it over the other text, `takeTheirs` loads it.
 * - A failed save keeps the form dirty and says why. Leaving the view saves what is waiting.
 */
export function useDigestDraft(
  projectId: string,
  chapterId: string,
  digest: ChapterDigest | undefined,
  enabled: boolean,
) {
  const save = useSaveDigestMutation(projectId, chapterId);
  const [draft, setDraft] = useState<DigestDraft>(() => toDraft(digest));
  const [editSession] = useState(() => `digest-${Math.random().toString(36).slice(2)}`);
  // The server text the form is based on: its hash (the next save's precondition) and its content.
  const [base, setBase] = useState(() => ({
    hash: digest?.contentHash ?? '',
    snap: digest ? snapshot(digest.summary, digest.terms) : snapshot('', []),
  }));
  // What this form last sent: a server text with that content is this form's own save, whatever
  // order the cache update and the save's own callbacks arrive in.
  const [sent, setSent] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  // The hash of the other text a conflict named (`currentContentHash`): what Keep mine saves over.
  const [theirs, setTheirs] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  // What the save callbacks read: the latest form and base (refs, written after each render).
  const refs = useRef({ draft, base, saving });
  useEffect(() => {
    refs.current = { draft, base, saving };
  });

  const sendable = payloadOf(draft);
  const dirty = snapshot(sendable.summary, sendable.terms) !== base.snap;
  const incomplete = draft.terms.some((t) => !complete(t) && !blank(t));

  // A new server text: the form's own save changes nothing here; another one replaces the form when
  // nothing typed waits, and is a conflict otherwise.
  const serverHash = digest?.contentHash ?? '';
  const [seenHash, setSeenHash] = useState(serverHash);
  if (serverHash !== seenHash) {
    setSeenHash(serverHash);
    if (digest) {
      const arrived = snapshot(digest.summary, digest.terms);
      if (arrived === sent || arrived === base.snap) {
        setBase({ hash: digest.contentHash, snap: arrived });
      } else if (dirty) {
        setConflict(true);
      } else {
        setDraft(toDraft(digest, draft));
        setBase({ hash: digest.contentHash, snap: arrived });
      }
    }
  }

  const send = useCallback(() => {
    const { draft: current, base: on, saving: busy } = refs.current;
    if (busy) return;
    const payload = payloadOf(current);
    const snap = snapshot(payload.summary, payload.terms);
    if (snap === on.snap) return;
    setSent(snap);
    setSaving(true);
    refs.current = { ...refs.current, saving: true };
    save.mutate(
      { ...payload, expectedContentHash: on.hash, editSession },
      {
        onSuccess: (saved) => {
          setBase({ hash: saved.contentHash, snap: snapshot(saved.summary, saved.terms) });
          setError(null);
        },
        onError: (failure) => {
          const code = failure instanceof ApiError ? failure.problem?.['code'] : undefined;
          if (code === 'content_conflict') {
            const problem =
              failure instanceof ApiError
                ? (failure.problem as Record<string, unknown> | undefined)
                : undefined;
            const current = problem?.['currentContentHash'];
            setTheirs(typeof current === 'string' ? current : null);
            setConflict(true);
            // The other text, for Load theirs.
            void queryClient.invalidateQueries({ queryKey: digestKeys.list(projectId) });
          } else {
            setError(problemMessage(failure));
          }
        },
        onSettled: () => setSaving(false),
      },
    );
  }, [save, editSession, queryClient, projectId]);

  useEffect(() => {
    if (!enabled || !dirty || conflict || saving || error) return undefined;
    const timer = setTimeout(send, SAVE_DELAY_MS);
    return () => clearTimeout(timer);
  }, [draft, enabled, dirty, conflict, saving, error, send]);

  // Leaving the view (a pointer, Close, another chapter) saves what waits; closing the tab asks.
  const leaving = useRef({ enabled, dirty, conflict, send });
  useEffect(() => {
    leaving.current = { enabled, dirty, conflict, send };
  });
  useEffect(
    () => () => {
      const { enabled: on, dirty: waiting, conflict: clash, send: go } = leaving.current;
      if (on && waiting && !clash) go();
    },
    [],
  );
  useEffect(() => {
    if (!dirty && !incomplete) return undefined;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty, incomplete]);

  const change = useCallback((next: DigestDraft) => {
    setError(null);
    setDraft(next);
  }, []);

  /** Save what was typed over the other text. */
  const keepMine = useCallback(() => {
    const over = theirs ?? digest?.contentHash ?? '';
    setBase((current) => ({ ...current, hash: over }));
    setConflict(false);
  }, [digest, theirs]);

  /** Load the other text, dropping what was typed. */
  const takeTheirs = useCallback(() => {
    if (digest) setBase({ hash: digest.contentHash, snap: snapshot(digest.summary, digest.terms) });
    setDraft((current) => toDraft(digest, current));
    setConflict(false);
  }, [digest]);

  const state: SaveState = conflict
    ? 'conflict'
    : error
      ? 'error'
      : saving
        ? 'saving'
        : dirty
          ? 'pending'
          : incomplete
            ? 'incomplete'
            : 'saved';
  return {
    draft,
    change,
    state,
    error,
    dirty: dirty || incomplete,
    busy: saving,
    keepMine,
    takeTheirs,
  };
}

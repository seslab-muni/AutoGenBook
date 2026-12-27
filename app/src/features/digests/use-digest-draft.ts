import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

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
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<DigestDraft>(() => toDraft(digest));
  const [editSession] = useState(() => `digest-${Math.random().toString(36).slice(2)}`);
  // The server text the form is based on: its hash (the next save's precondition), its content and
  // when it was written (an older text arriving later - a fetch that started before a save - is
  // ignored).
  const [base, setBase] = useState<Base>(() => baseOf(digest));
  // What this form last sent: a server text with that content is this form's own save, whatever
  // order the cache update and the save's own callbacks arrive in.
  const [sent, setSent] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  // The hash of the other text a conflict named (`currentContentHash`): what its ways out wait for.
  const [theirs, setTheirs] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  // What the save callbacks read: the latest form and base (written after each render, and at once
  // by a save's own success, so a save chained after it starts from it).
  const refs = useRef({ draft, base, saving });
  useEffect(() => {
    refs.current = { draft, base, saving };
  });
  const inFlight = useRef<Promise<unknown> | null>(null);

  const sendable = payloadOf(draft);
  const dirty = snapshot(sendable.summary, sendable.terms) !== base.snap;
  const incomplete = draft.terms.some((t) => !complete(t) && !blank(t));

  // A new server text: the form's own save changes nothing here; an older one is ignored; another
  // one replaces the form when nothing typed waits (not even half a term), and is a conflict
  // otherwise.
  const serverHash = digest?.contentHash ?? '';
  const [seenHash, setSeenHash] = useState(serverHash);
  if (serverHash !== seenHash) {
    setSeenHash(serverHash);
    if (digest && (Date.parse(digest.updatedAt) || 0) >= base.at) {
      const arrived = snapshot(digest.summary, digest.terms);
      if (arrived === sent || arrived === base.snap) {
        setBase(baseOf(digest));
      } else if (dirty || incomplete) {
        setConflict(true);
      } else {
        setDraft(toDraft(digest, draft));
        setBase(baseOf(digest));
      }
    }
  }

  const post = useCallback(
    (on: Base, current: DigestDraft) => {
      const payload = payloadOf(current);
      const snap = snapshot(payload.summary, payload.terms);
      if (snap === on.snap) return null;
      setSent(snap);
      setSaving(true);
      refs.current = { ...refs.current, saving: true };
      const request = save
        .mutateAsync({ ...payload, expectedContentHash: on.hash, editSession })
        .then((saved) => {
          const next = baseOf(saved);
          refs.current = { ...refs.current, base: next };
          setBase(next);
          setError(null);
          return saved;
        })
        .catch((failure: unknown) => {
          const problem =
            failure instanceof ApiError
              ? (failure.problem as Record<string, unknown> | undefined)
              : undefined;
          if (problem?.['code'] === 'content_conflict') {
            const current = problem['currentContentHash'];
            setTheirs(typeof current === 'string' ? current : null);
            setConflict(true);
            // The other text, for Load theirs.
            void queryClient.invalidateQueries({ queryKey: digestKeys.list(projectId) });
          } else {
            setError(problemMessage(failure));
          }
          throw failure;
        })
        .finally(() => {
          refs.current = { ...refs.current, saving: false };
          setSaving(false);
          inFlight.current = null;
        });
      inFlight.current = request;
      return request;
    },
    [save, editSession, queryClient, projectId],
  );

  const send = useCallback(() => {
    const { draft: current, base: on, saving: busy } = refs.current;
    if (busy) return;
    void post(on, current)?.catch(() => undefined);
  }, [post]);

  useEffect(() => {
    if (!enabled || !dirty || conflict || saving || error) return undefined;
    const timer = setTimeout(send, SAVE_DELAY_MS);
    return () => clearTimeout(timer);
  }, [draft, enabled, dirty, conflict, saving, error, send]);

  // Leaving the view (a pointer, Close, another chapter): what waits is saved after any save still
  // in flight; a failure then, or a half term left behind, is said in a toast (the view is gone).
  const leaving = useRef({ enabled, conflict, incomplete, post });
  useEffect(() => {
    leaving.current = { enabled, conflict, incomplete, post };
  });
  useEffect(
    () => () => {
      const { enabled: on, conflict: clash, incomplete: half, post: go } = leaving.current;
      if (!on) return;
      if (half) toast.warning('A key term without its definition was not saved.');
      if (clash) return;
      const after = inFlight.current ?? Promise.resolve();
      void after
        .catch(() => undefined)
        .then(() => go(refs.current.base, refs.current.draft))
        .catch(() => toast.error('The chapter summary was not saved.'));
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

  // A conflict's ways out wait for the other text to arrive (the refetch the 409 started).
  const theirsArrived = !theirs || digest?.contentHash === theirs;

  /** Save what was typed over the other text. */
  const keepMine = useCallback(() => {
    if (digest) setBase((current) => ({ ...baseOf(digest), snap: current.snap }));
    setConflict(false);
  }, [digest]);

  /** Load the other text, dropping what was typed. */
  const takeTheirs = useCallback(() => {
    if (digest) setBase(baseOf(digest));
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
    incomplete,
    busy: saving,
    keepMine,
    takeTheirs,
    theirsArrived,
  };
}

interface Base {
  hash: string;
  snap: string;
  /** When the server wrote it (ms); 0 for none. */
  at: number;
}

function baseOf(digest: ChapterDigest | undefined): Base {
  return digest
    ? {
        hash: digest.contentHash,
        snap: snapshot(digest.summary, digest.terms),
        at: Date.parse(digest.updatedAt) || 0,
      }
    : { hash: '', snap: snapshot('', []), at: 0 };
}

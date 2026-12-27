/**
 * DTO aliases re-exported from the generated `schema.gen.ts` — nothing here
 * is hand-written, so these types can never drift from `docs/openapi.yaml`,
 * with two deliberate exceptions called out below (`Problem`, `Page<T>`).
 * Import from here (not `schema.gen.ts`) everywhere else in the app.
 */
import type { components, operations } from './schema.gen';

/**
 * RFC 9457 problem-details error body (`api/core/errors.py`'s
 * `_problem_response`). Hand-written: error responses come from exception
 * handlers, which FastAPI doesn't capture in the OpenAPI schema, so there is
 * no `components['schemas']` entry to point at.
 */
export interface Problem {
  type: string;
  title: string;
  status: number;
  instance: string;
  detail?: string | null;
  /** Optional machine-readable discriminator (`api/core/errors.py`'s `ApiError.code`), e.g. `llm_key_required`. */
  code?: string | null;
}

/** Neither `/health` nor `/ready` declares a `response_model`, so these come from the untyped operation response rather than a named component — still codegen-backed, just not via `components['schemas']`. */
export type HealthStatus =
  operations['system-health']['responses'][200]['content']['application/json'];
export type ReadyStatus =
  operations['system-ready']['responses'][200]['content']['application/json'];

/**
 * Common page envelope (`{ items, total, limit, offset }`). The API used to
 * expose this as a single shared `PageBase` component; it now generates one
 * component per resource (`Page_File_`, `Page_Run_`, ...) since each is a
 * distinct instantiation of the backend's generic `Page[T]`. They're all
 * still structurally identical, so this stays a hand-written structural type
 * rather than re-exporting each one individually.
 */
export type Page<T> = { items: T[]; total: number; limit: number; offset: number };

export type FileKind = components['schemas']['FileKind'];
/** Named `FileDto`, not `File` — that would shadow the DOM `File` type used for actual upload blobs. */
export type FileDto = components['schemas']['File'];

/** Renamed `TargetAudience` in the API; kept as `AudienceLevel` here to avoid churning every consumer. */
export type AudienceLevel = components['schemas']['TargetAudience'];
export type OutputFormat = components['schemas']['OutputFormat'];
export type Project = components['schemas']['Project'];
export type ProjectSummary = components['schemas']['ProjectSummary'];
/** Issue #341: the owner (`role: owner`) or a member of a project. */
export type Member = components['schemas']['Member'];
export type MemberList = components['schemas']['MemberList'];
export type InviteDomain = components['schemas']['InviteDomain'];
/** Issue #355: a request for an account from the public page. */
export type AccessRequest = components['schemas']['AccessRequestOut'];
export type LibraryPreview = components['schemas']['LibraryPreview'];
export type BookProvenance = components['schemas']['BookProvenance'];
export type SectionProvenance = components['schemas']['SectionProvenance'];
export type LibraryPreviewEntry = components['schemas']['LibraryPreviewEntry'];
export type LibraryDecision = components['schemas']['LibraryDecision'];
export type LibraryImportResult = components['schemas']['LibraryImportResult'];
export type LibraryEntry = components['schemas']['LibraryEntryOut'];
export type AccessRequestList = components['schemas']['AccessRequestList'];
export type AccessRequestApproval = components['schemas']['AccessRequestApproval'];
export type Notification = components['schemas']['NotificationOut'];
export type NotificationKind = Notification['kind'];
export type NotificationList = components['schemas']['NotificationList'];
export type NotificationUnread = components['schemas']['UnreadCount'];
export type MemberCreate = components['schemas']['MemberCreate'];
export type MemberRole = MemberCreate['role'];
export type Invite = components['schemas']['Invite'];
export type InviteLink = components['schemas']['InviteLink'];
export type Account = components['schemas']['Account'];
export type OneTimeLink = components['schemas']['OneTimeLink'];
export type JoinInfo = components['schemas']['JoinInfo'];
export type LastRun = components['schemas']['LastRun'];
export type ProjectCreate = components['schemas']['ProjectCreate'];
export type ProjectUpdate = components['schemas']['ProjectUpdate'];

/** `GET /system/models`'s response — the models the configured LLM endpoint offers. */
export type ModelInfo = components['schemas']['ModelInfo'];
export type ModelList = components['schemas']['ModelList'];

export type SourceType = components['schemas']['SourceType'];
export type SourceStatus = components['schemas']['SourceStatus'];
export type Source = components['schemas']['Source'];
export type SourceCreate = components['schemas']['SourceCreate'];
export type SourceUpdate = components['schemas']['SourceUpdate'];
export type SourceJob = components['schemas']['SourceJob'];
/** How a source's bibliographic record came to be (issue #175). */
export type BibStatus = components['schemas']['BibStatus'];
/** One source's bibliographic record, a CSL-JSON item (keys are CSL's own: `container-title`, `DOI`). */
export type CslItem = components['schemas']['CslItem'];
export type CslName = components['schemas']['CslName'];
export type CslDate = components['schemas']['CslDate'];
export type CslType = CslItem['type'];
/** Issue #176: the API's citation rendering (`GET /projects/{id}/citations`) and styles. */
export type CitationStyle = components['schemas']['CitationStyle'];
export type ProjectCitations = components['schemas']['ProjectCitations'];
export type RenderedCitation = components['schemas']['RenderedCitation'];
export type BibliographyEntry = components['schemas']['BibliographyEntry'];
export type BibliographyConfirm = components['schemas']['BibliographyConfirm'];
export type BibliographyLookup = components['schemas']['BibliographyLookup'];
export type BibliographyLookupResult = components['schemas']['BibliographyLookupResult'];
/** A picture, chart or diagram mined from a source (issue #187). */
export type SourceFigure = components['schemas']['SourceFigure'];
export type SourceFigureUpdate = components['schemas']['SourceFigureUpdate'];

export type NodeStatus = components['schemas']['NodeStatus'];
export type MathLevel = components['schemas']['MathLevel'];
/** Which project sources a node's sections retrieve from (issue #138) — `inherit` defers to the nearest ancestor. */
export type SourceScope = components['schemas']['SourceScope'];
export type OutlineNode = components['schemas']['OutlineNode'];
export type OutlineNodeTree = components['schemas']['OutlineNodeTree'];
export type OutlineNodeHead = components['schemas']['OutlineNodeHead'];
export type OutlineNodeCreate = components['schemas']['OutlineNodeCreate'];
export type OutlineNodeUpdate = components['schemas']['OutlineNodeUpdate'];
export type OutlineTreeReplaceNode = components['schemas']['OutlineTreeReplaceNode'];
/** `PUT /outline`'s body is a bare array now — the old wrapper object is gone. */
export type OutlineTreeReplace = components['schemas']['OutlineTreeReplaceNode'][];
export type OutlineDraft = components['schemas']['OutlineDraft'];
export type OutlineDraftNode = components['schemas']['OutlineDraftNode'];
export type OutlineDraftWarning = OutlineDraft['warnings'][number];
export type LanguageCode = NonNullable<components['schemas']['ProjectCreate']['language']>;

/** Margin cards (issue #182): human comments and replies now; suggestions and review issues later. */
export type Comment = components['schemas']['Comment'];
export type CommentKind = components['schemas']['CommentKind'];
export type ReviewOverview = components['schemas']['ReviewOverview'];
export type ReviewRound = components['schemas']['ReviewRoundOut'];
/** The section's stored text and the edits that turn it into a given text (`POST .../compare`). */
export type SectionCompare = components['schemas']['SectionCompare'];
/** One earlier text of a section (`GET .../versions`, issue #364). */
export type SectionVersion = components['schemas']['SectionVersion'];
export type SectionVersionDetail = components['schemas']['SectionVersionDetail'];
/** One person's usage in one project (`GET /usage`, issue #364). */
export type UsageRow = components['schemas']['UsageRow'];
/** Response anchor: every field may be missing or `null` (orphaned) — see `features/editor/lib/anchors.ts`. */
export type CommentAnchor = components['schemas']['CommentAnchorOut'];
export type CommentAnchorIn = components['schemas']['CommentAnchorIn'];
export type CommentCreate = components['schemas']['CommentCreate'];
export type CommentStatus = components['schemas']['CommentStatus'];

/** The copilot (issue #182 phase 4): a revision request, its parameter chips and the answers. */
export type RevisionCreate = components['schemas']['RevisionCreate'];
export type RevisionParams = components['schemas']['RevisionParams'];
export type SuggestionStarted = components['schemas']['SuggestionStarted'];
/** `verb: 'rewrite'` answers with the regenerate run it became instead of a suggestion. */
export type RunStarted = components['schemas']['RunStarted'];
/** What `POST .../revisions` answers: the new suggestion (revise) or the run it became (rewrite). */
export type StartedRevision = SuggestionStarted | RunStarted;
export type SuggestionAccept = components['schemas']['SuggestionAccept'];
export type SuggestionAccepted = components['schemas']['SuggestionAccepted'];
export type SuggestionProgress = components['schemas']['SuggestionProgress'];
export type SuggestionTerminal = components['schemas']['SuggestionTerminal'];

export type RunKind = components['schemas']['RunKind'];
export type RunStatus = components['schemas']['RunStatus'];
/** Inlined identically on both `RunOptionsIn`/`RunOptionsOut` now; no shared component. */
export type AuditMode = components['schemas']['RunOptionsOut']['auditBookMode'];
/** Request body of `POST /projects/{id}/runs` — every field optional, server applies defaults. */
export type RunOptionsIn = components['schemas']['RunOptionsIn'];
/** `Run.options` as returned by every response — all fields populated except `promptModifier`. */
export type RunOptionsOut = components['schemas']['RunOptionsOut'];
export type Run = components['schemas']['Run'];
export type RunEvent = components['schemas']['RunEvent'];
/** `GET /runs/{id}/events`'s envelope — pages by `afterSeq` cursor, not `offset` like `Page<T>`. */
export type RunEventPage = components['schemas']['RunEventPage'];
export type ArtifactKind = components['schemas']['ArtifactKind'];
export type RunArtifact = components['schemas']['RunArtifact'];
/** `GET /runs/{id}/artifacts/summary` — each `ArtifactKind` this run has produced at least one artifact for, with its total count (issue #129 review, fix 6). */
export type RunArtifactSummary = components['schemas']['RunArtifactSummary'];
export type RegenerateRequest = components['schemas']['RegenerateRequestIn'];
export type CitationCheckRequest = components['schemas']['CitationCheckRequestIn'];
export type ExportFormat = components['schemas']['ExportRequestIn']['format'];
export type ExportRequest = components['schemas']['ExportRequestIn'];

/** The signed-in user, as returned by `POST /auth/login` and `GET /auth/me`. */
export type AuthUser = components['schemas']['UserOut'];
export type LoginRequest = components['schemas']['LoginRequest'];
/** The user's own LLM API key as the API reveals it: last four characters + when it was set, never the key. */
export type LlmKeyInfo = components['schemas']['LlmKeyOut'];

/** `POST /projects/{id}/search` (issue #292): passages of the book found by words and by meaning. */
export type BookSearchResponse = components['schemas']['BookSearchResponse'];
export type BookSearchResult = components['schemas']['BookSearchResult'];

/** Issue #449: a chapter's summary and key terms, their history, the book's glossary. */
export type ChapterDigest = components['schemas']['ChapterDigest'];
export type DigestTerm = components['schemas']['DigestTerm'];
export type ChapterDigestUpdate = components['schemas']['ChapterDigestUpdate'];
export type ChapterDigestVersion = components['schemas']['ChapterDigestVersion'];
export type Glossary = components['schemas']['Glossary'];
export type GlossaryEntry = components['schemas']['GlossaryEntry'];
export type DigestRunRequest = components['schemas']['DigestRunRequestIn'];
export type DigestProvenance = components['schemas']['DigestProvenance'];

/** Issue #459: the figures the book places and their text alternatives. */
export type PlacedFigure = components['schemas']['PlacedFigure'];
export type PlacedFigures = components['schemas']['PlacedFigures'];
export type AltTextUpdate = components['schemas']['AltTextUpdate'];
export type AltTextRunRequest = components['schemas']['AltTextRunRequestIn'];

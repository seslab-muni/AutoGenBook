# Web API Reference (HTTP/REST)

This document describes the HTTP API exposed by the FastAPI service in `api/` (`api/main.py:create_app`), reached through the nginx-fronted Docker Compose stack at `/api/...` (`docker-compose.yml`, `app/nginx.conf.template`). A machine-readable companion spec lives at `openapi.yaml` in this same directory.

This is a different document from [`API_REFERENCE.md`](API_REFERENCE.md), which covers the Python **CLI** (`main.py:parse_args`) — the two do not overlap.

## Status

Every endpoint below is implemented in `api/` today and has request/response coverage in `tests/api/` (some cross-cutting concerns — `Last-Event-ID` resume semantics on the SSE stream, the `worker` process itself, and the real MinIO/S3 adapter behind the storage interface — are exercised only indirectly or with fakes, not end-to-end). `docs/openapi.yaml` is a **generated artifact** (`scripts/export_openapi.py`, dumping `api.main:create_app().openapi()`) — regenerate it after any router/schema change instead of hand-editing it; this file carries the request/response prose and design notes the raw schema doesn't.

## Transport & deployment notes

- nginx (`app/nginx.conf.template`) only reverse-proxies `location /api/` to `http://api:8000` (the FastAPI container). Hashed `/assets/*` files are served immutable (a missing one is a `404`); everything else falls through to the SPA (`try_files ... /index.html`, served `Cache-Control: no-cache`).
- Every API response carries `Cache-Control: no-store` unless the route set its own policy (`api/core/cache_headers.py:NoStoreMiddleware`), alongside the `X-Request-Id` echo: API responses are never to be answered from a browser cache.
- Every versioned route is mounted under `/api/v1` (`api/main.py:create_app`, `APIRouter(prefix="/api/v1")`). Unversioned `/api/health` and `/api/ready` aliases also exist (`include_in_schema=False`, kept only for the Compose healthcheck) but are not part of the documented contract.
- FastAPI's auto-generated `/docs` (Swagger UI), `/redoc`, and `/openapi.json` are enabled in-process but served at unprefixed paths, so they are **not reachable** through the nginx-proxied public URL — only routes under `/api/...` are forwarded. To browse the spec, use `openapi.yaml` in this directory (e.g. load it into a local Swagger UI/Redoc instance), or hit the `api` container directly during local development.
- Every `/api/v1` route requires a valid session cookie except `POST /auth/login`, `GET /health`, and `GET /ready` (see **Authentication** below), and checks the caller's role in the project it touches (see **Authorization**) — the session is enforced as a router-level dependency (`api/main.py`'s `guarded_router`) and checked structurally by a route-walk test (`tests/api/test_auth.py`) so a newly added route is guarded by default. There is still no CORS middleware; the frontend and API are always same-origin (nginx/Vite proxy), so none is needed. `ProjectRecord.owner_id` / `RunRecord.started_by` are set from the authenticated user on create (`ownerId`/`ownerName`, `startedById`/`startedByName` in responses). A project always has an owner (`ownerId`/`ownerName` never null, migration 0046); `startedById` is `null` on a run predating it.
- The `api` container is reachable only from other containers on the Compose `frontend`/`backend` networks (`docker-compose.yml`); it has no published host port. `web` (nginx) is the only container exposed to the host, on `${WEB_PORT:-8080}`.
- Error responses use RFC 9457 problem details, `Content-Type: application/problem+json`, body `{type, title, status, detail?, instance}` (`api/core/errors.py`). `NotFound`→404, `Conflict`→409, `ValidationFailed`/request validation→422, `PayloadTooLarge`→413, `StorageError`→503, anything unexpected→500.
- List endpoints return `{items, total, limit, offset}` (`api/presentation/schemas/common.py:Page`); `limit` defaults to 50 and is capped at 200 unless a route documents a different default/cap below.
- All request/response bodies are camelCase on the wire, snake_case in Python (`api/presentation/schemas/common.py:BaseSchema`, `alias_generator=to_camel`).

## Authentication

Email + password login issuing a JWT in an httpOnly, `SameSite=Lax` session cookie (`AUTH_COOKIE_NAME`, default `autogenbook_session`; `AUTH_TOKEN_TTL_H`, default 24). No self-service signup or password reset — accounts are managed with `python -m api.scripts.users` (`create`/`set-password`/`activate`/`deactivate`/`list`). What a signed-in user may see and do depends on their role in each project (see **Authorization** below). `set-password` bumps `password_changed_at`, which invalidates every token issued before that moment on its next request (the only revocation story this needs, with 4 trusted users). Non-GET/HEAD/OPTIONS requests additionally require header `X-Requested-With: XMLHttpRequest` or get a `403`; a custom header can't be sent cross-origin without a CORS preflight, and this API has no CORS middleware, so a foreign `<form>` POST relying on the ambient cookie can never carry it.

#### `POST /api/v1/auth/login`

No auth required (this is the one route that must work with no session). Body `{email, password}`.

| Field | Type | Description |
| --- | --- | --- |
| `id` | `uuid` | |
| `email` | `string` | |
| `displayName` | `string` | |

Status codes:
- `200` — sets the session cookie, body is the user above.
- `401` — wrong password, unknown email, or a deactivated account; body is always the same generic `"Invalid email or password"` detail so a caller can't enumerate which of the 4 accounts exist.

Source: `api/presentation/routers/auth.py:login`, `api/application/auth.py:AuthService`

#### `POST /api/v1/auth/logout`

No path/query/body. Clears the session cookie.

Status codes: `204` always (idempotent even with no active session).

Source: `api/presentation/routers/auth.py:logout`

#### `GET /api/v1/auth/me`

No path/query/body. Returns the caller's own account.

| Field | Type | Description |
| --- | --- | --- |
| `id` | `uuid` | |
| `email` | `string` | |
| `displayName` | `string` | |
| `llmKeyConfigurable` | `boolean` | Per-user LLM key: whether the deployment can store personal keys (`LLM_KEY_ENCRYPTION_KEY` set). |
| `llmKeyPolicy` | `"optional" \| "required"` | `LLM_KEY_POLICY`: whether a run needs the user's own key. |
| `llmKey` | `{last4, updatedAt} \| null` | The user's stored key as the API reveals it: its last four characters and when it was set. The key and its ciphertext are never returned. |

Status codes:
- `200` — body is the user above.
- `401` — missing, expired, or invalidated (post `set-password`) session; header `WWW-Authenticate: Cookie`.

Source: `api/presentation/routers/auth.py:me`

#### `PUT /api/v1/auth/me/llm-key`

Body (`SetLlmKeyRequest`, `extra="forbid"`): `apiKey` (string; trimmed, must be non-blank, at most 512 characters). Stores it Fernet-encrypted as the caller's own LLM key (replacing any previous one); their runs then use it instead of the shared key.

Status codes: `200` — the updated user (as `GET /auth/me`); `401`; `409` code `llm_key_disabled` if the deployment has no `LLM_KEY_ENCRYPTION_KEY`; `422` for a blank/too-long key (the error never echoes the value). The body is never logged (`RequestIdMiddleware` logs only method, path and status).

Source: `api/presentation/routers/auth.py:set_llm_key`, `api/application/auth.py:AuthService.set_llm_key`

#### `DELETE /api/v1/auth/me/llm-key`

Clears the caller's stored key (works even when the feature is disabled, so leftovers can be removed). Status codes: `204`; `401`.

Source: `api/presentation/routers/auth.py:clear_llm_key`

## Authorization

Issue #341. Every project has one **owner** (`projects.owner_id`; `ownerId`/`ownerName` in responses) and any number of members, each an **editor**, **reviewer** or **reader** (`project_members`; managed today with `python -m api.scripts.projects`). A user who is neither sees nothing of the project: it is not listed, and every route addressed by its id - or by the id of anything in it (`/runs/{runId}`, `/comments/{commentId}`, `/suggestions/{suggestionId}`, `/files/{fileId}`) - answers `404` with the same body as an id that does not exist. A member whose role lacks what a route needs gets `403` with `code: role_forbidden`.

What each role may do (`api/application/access.py:ROLE_CAPABILITIES`, the one place this is decided):

| Capability | Owner | Editor | Reviewer | Reader | Routes |
| --- | --- | --- | --- | --- | --- |
| `read` | ✓ | ✓ | ✓ | ✓ | every `GET` of the project, its run events/artifacts and file contents; `POST .../search` |
| `comment` | ✓ | ✓ | ✓ | | create/reply; edit and delete one's own |
| `resolveOwn` | ✓ | ✓ | ✓ | | resolve/reopen a thread one started |
| `resolve` | ✓ | ✓ | | | resolve/reopen any comment thread |
| `dismissReview` | ✓ | ✓ | | | resolve/reopen/delete reviewer (and copilot) cards |
| `suggest` | ✓ | ✓ | ✓ | | copilot `revise`, proofread (on one's own key); withdraw (reject) or cancel one's own suggestion |
| `acceptSuggestions` | ✓ | ✓ | | | accept or reject anyone's suggestion |
| `edit` | ✓ | ✓ | | | outline and text writes, outline import, fit-budget, unlock-all |
| `sources` | ✓ | ✓ | | | sources, their jobs, bibliography, figures |
| `run` | ✓ | ✓ | | | runs, regenerate, copilot `rewrite`, outline proposals, retry, export builds |
| `cancelRuns` | ✓ | ✓ | | | cancel any run of the project |
| `settings` | ✓ | ✓ | | | `PATCH /projects/{id}` |
| `duplicate` | ✓ | ✓ | | | `POST .../duplicate` (the copy is the caller's; members are not copied) |
| `share`, `transfer`, `delete` | ✓ | | | | membership, ownership, `DELETE /projects/{id}` |
| `usage` | ✓ | | | | `GET /projects/{id}/usage` (what the project consumed, per person) |

`Project` and `ProjectSummary` carry the caller's `myRole` and `can` (one boolean per capability above but `read`); clients show controls by `can` and never re-derive it from the role.

Files: a file can be read by whoever uploaded it (`files.uploadedBy`) and by everyone who can read a project holding it as a live source or a run's artifact; only its uploader may delete it (`403 not_uploader` for a member who can read it). A request body may name only the caller's own upload (`fileId` in `POST /projects`, `POST .../sources`, `POST .../outline/parse`): any other id answers like one that does not exist. `GET /files` lists the caller's own uploads.

Streams (`GET /runs/{id}/events/stream`, `GET /suggestions/{id}/events/stream`) re-check access on every poll while open and end without a terminal event once the reader lost it. Figure images are served `Cache-Control: private, max-age=3600`, so a removed member's browser may still show thumbnails it already loaded for up to an hour.

**By construction**: every `/api/v1` route declares exactly one access rule (`api/presentation/access.py`); `create_app` refuses to start when a route has none, two, or one that does not fit the ids in its path, and publishes each rule as the operation's `x-access` in `docs/openapi.yaml` (`public`, `user`, `project:<capability>`, `run:<capability>`, `comment:<capability>`, `suggestion:<capability>`, `file:read|uploader`). `tests/api/test_access.py` walks every operation as an outsider and as each role.

`PROJECT_ACCESS=observe` (default `enforce`) computes every decision and logs the denials (`access would deny ...`, logger `api.access`) but refuses nothing and lists every project (`myRole: null`, every `can` true, for a project the caller is not in) - for a first deploy on a live database. Two things are refused even then, because they would outlast the switch back to `enforce`: a body naming someone else's upload, and an outsider duplicating a project.

Author-only actions (edit or delete one's own comment, cancel one's own revision) answer `403` with `code: not_author`. A duplicate's sources keep pointing at the original files, so a file can stay readable through a copy in a project its uploader does not see, and cannot be deleted while the copy holds it (`409`). An editor can re-attach only their own uploads.

## Accounts (administrators)

Issue #348. Accounts still have no self-service signup and no mail. An **administrator** (`users.is_admin`, granted only with `python -m api.scripts.users set-admin --email …`; `GET /auth/me` reports `isAdmin`) manages them from the app. Every `/api/v1/admin/...` route has the access rule `admin` and answers `403 not_admin` to anyone else.

`Account`: `id`, `email`, `displayName`, `isActive`, `isAdmin`, `hasLlmKey` (whether a personal LLM key is stored - never the key or any part of it), `ownedProjects` (live projects), `createdAt`. A **one-time link** is `{token, expiresAt}`: the app shows `<origin>/app/join#<token>` once, for the administrator to hand over; only the token's SHA-256 is stored, and it stops working once used, when replaced, when its account is deactivated, or at `expiresAt` (`PASSWORD_LINK_TTL_H`, default 24).

#### Usage: `GET /api/v1/usage`, `GET /api/v1/projects/{projectId}/usage`, `GET /api/v1/admin/usage`

What models consumed, from what is stored already (issue #364; `api/application/usage.py`): one's own (any signed-in user), a project's (`usage`: its owner) and everyone's (administrators, `403 not_admin` otherwise). Query `since` (inclusive) and `until` (exclusive), ISO times, both optional (`422` unless `until` is after `since`). `200` `{"since", "until", "rows"}`, one row per person and project, largest spend first: `runs`, `runTokens`, `runCostUsd` - the runs they started (every kind; the engine's ledger of each run's requests, the citation check inside it included), dated by when they finished, else started, else were queued; `ownKeyRuns`, `ownKeyTokens`, `ownKeyCostUsd` - of those, the ones that ran on their own key (the run's `llmKeySource: "user"` setup event), the rest on the deployment's key; `suggestions`, `suggestionTokens`, `suggestionCostUsd` - their copilot requests (revisions, rewrites, proofreads: the usage stored on the suggestion), dated by when asked (which key one used is not recorded); `tokens`, `costUsd` (sums; a cost is `null` when nothing in the row reported one); `unpriced` - runs and requests with tokens but no cost at all (a run some of whose requests were priced has the cost of those and is not counted here; a run requeued after a lost worker keeps its last attempt's totals). A time without a zone is UTC. Soft-deleted projects are included. **Not recorded, so not counted:** the source jobs' model calls (bibliographic records, figure descriptions, locators) and the book search's embeddings.

#### `GET /api/v1/admin/users`

`{items: Account[]}`, by name.

#### `POST /api/v1/admin/users`

Body `{email, displayName}`. `201` with `{account, link}`: an active account with no usable password, and the link that sets one. `409 account_exists`.

#### `PATCH /api/v1/admin/users/{userId}`

Body `{isActive}`. Deactivating ends the account's sessions at once and for good (reactivating does not bring back a cookie issued before; the CLI's `deactivate` does the same) and its unused password links; the projects it owns stay its own. `422 cannot_deactivate_self`, `404 user_not_found`.

#### `POST /api/v1/admin/users/{userId}/password-link`

A new one-time link that sets a new password; it replaces the account's earlier unused links, and using it signs the account out everywhere else. `422 inactive_user`.

#### `GET /api/v1/admin/access-requests`

Issue #355. Requests for an account from the public page: `{items: AccessRequest[], newCount}`, the `new` ones first, then newest first. `AccessRequest`: `id`, `email`, `displayName`, `note` (null when none), `status` (`new`, `approved`, `dismissed`), `createdAt`, `decidedAt`, `decidedBy`, `userId` (the account an approval made or found). Every text is plain text from a stranger.

#### `DELETE /api/v1/admin/access-requests?status=new&status=dismissed`

Deletes every request with the given status(es) for good - `new`, `dismissed` or both (at least one; `approved` is refused with `422`): `{deleted}`. For a flood, or what was dealt with.

#### `POST /api/v1/admin/access-requests/{requestId}/approve`

Creates the account (the request's address and name) and its one-time password link, as `POST /admin/users` does: `{request, account, link, accountExisted: false}`. When the address has an account by then, the request is approved with that account and there is no link: `{..., link: null, accountExisted: true}`. A dismissed request can still be approved. `409 access_request_decided` (approved already), `404 access_request_not_found`.

#### `POST /api/v1/admin/access-requests/{requestId}/dismiss`

Marks a new request `dismissed` (it stays). `409 access_request_decided`, `404 access_request_not_found`.

#### `DELETE /api/v1/admin/access-requests/{requestId}`

Deletes a new or dismissed request for good (`204`): its person never became a user. `409 access_request_approved` (an approved request stays), `404 access_request_not_found`.

## Access requests (public)

#### `POST /api/v1/access-requests`

Issue #355. The public page's form: body `{displayName, email, note?, website?}` (`displayName` 1-200 characters with at least one letter or digit, `note` up to 500, each one line without control, format or invisible characters; `email` ASCII; `website` is a hidden trap field a person leaves empty; any other field is refused). `202` with no body **whatever happens**: stored as a `new` request, the address already waiting (repeats collapse into one), outside `ACCOUNT_EMAIL_DOMAINS`, an account with that address, `ACCESS_REQUESTS=off`, the trap filled in, the sender (IPv4 address or IPv6 /64) with `ACCESS_REQUEST_MAX_PER_SOURCE` waiting already, or `ACCESS_REQUEST_MAX_PENDING` requests kept (new or dismissed) - every answer after at least 0.4 s. `422` for a malformed body, never echoing what was sent. No session; the CSRF header is required. Behind nginx's own zone for the route (5 a minute per visitor, burst 5, the marked `429` with `Retry-After: 60`) and a 4 KB body limit (`413`); nothing it receives is logged.

## Invites

Issue #348. A project owner (`share`) brings people in by e-mail with an **invite link**, `<origin>/app/join#<token>`, handed over by the owner (there is no mail). `ACCOUNT_INVITES=off` turns them off: the routes below answer `403 invites_disabled`, links already handed out stop working while it is off (they work again within their lifetime if it is turned back on), and the app adds existing accounts directly (`POST .../members`). `GET .../members` carries `invitesEnabled`.

#### `POST /api/v1/projects/{projectId}/invites`

Body `{email, role}` (`editor`, `reviewer`, `reader`). `201 {invite, token}`, **the same whether or not the e-mail has an account**. Whoever holds the link does learn that (`/join/lookup`'s `accountExists`), as the owner could already from `POST .../members` (`404 user_not_found`, phase 1) - neither tells anyone without a project more. It replaces that e-mail's pending invite to the project, and lasts `INVITE_TTL_H` (default 168). `422 already_owner` for the owner's own address, `422 email_domain_not_allowed` for an address outside `ACCOUNT_EMAIL_DOMAINS` (issue #355; `GET .../members` carries the list as `inviteDomains: [{domain, subdomains}]`, empty = any address; adding an existing account is not limited).

`Invite`: `id`, `email`, `role`, `createdAt`, `expiresAt`, `invitedBy`.

#### `GET /api/v1/projects/{projectId}/invites`

`{items: Invite[]}`: the pending ones (not used, revoked or expired), newest first.

#### `DELETE /api/v1/projects/{projectId}/invites/{inviteId}`

`204`; its link stops working. `404 invite_not_found`.

## Join (one-time links)

Public (no session; the CSRF header is still required), and behind nginx's login rate limit per visitor (5 a minute, burst 5, answered with the marked `429` and `Retry-After: 60`, which the app reports instead of retrying). The page `<origin>/app/join#<token>` keeps the token in the URL fragment - never in a server log or a `Referer` - and posts it in the body. A link handed out before the app moved under `/app` (issue #355), `<origin>/join#<token>`, is redirected by nginx to `/app/join` with the fragment kept by the browser (it is never sent). Every unusable link (unknown, used, expired, replaced, its account deactivated) answers the same `404 link_invalid`.

#### `POST /api/v1/join/lookup`

Body `{token}`. What the link is for: `{kind, email, accountExists, projectTitle, role}` (`kind` `password` or `invite`; for a password link `accountExists` is true and the project fields are null).

#### `POST /api/v1/join`

Body `{token, password}` for a password link: sets the password (at least 10 characters, else `422 password_too_short`; without one `422 password_required`), signs the account out everywhere else, and signs the caller in (session cookie, as `POST /auth/login`); `200 {user}`.


For an **invite**: `{token, displayName, password}` when its e-mail has no account - the account is created with the invite's e-mail (it cannot be changed; `422 name_and_password_required`), joins the project with the invite's role and is signed in; or `{token}` alone from the invited account's own session (`409 sign_in_required` otherwise). Someone already in the project keeps their place. A lost race answers `409 account_exists` (the e-mail got an account meanwhile) and leaves the link usable. The answer's `projectId` is the project (null for a password link). Spending the link, creating the account and adding the membership is one commit.

Every unusable token - unknown, expired, revoked, replaced, used, its account (or the invited e-mail's account) deactivated, its project deleted, invites turned off - gets the same `404 link_invalid` on both routes (the body differs only in `instance`).
## System endpoints

#### `GET /api/v1/health`

No path/query parameters, no request body, no auth.

| Field | Type | Description |
| --- | --- | --- |
| `status` | `string` | Always `"ok"`. |

Status codes: `200` always.

Source: `api/presentation/routers/system.py:health`

#### `GET /api/v1/ready`

No path/query parameters, no request body, no auth. Runs `SELECT 1` through the async SQLAlchemy session, then calls the object-storage adapter's `healthcheck()`.

| Field | Type | Description |
| --- | --- | --- |
| `status` | `string` | `"ready"` when both checks succeed. |

Status codes:
- `200` — DB and object-storage checks both succeeded, body `{"status": "ready"}`.
- `503` — a dependency is unreachable; `api/core/errors.py:StorageError` rendered as `application/problem+json`.

This is also the endpoint Docker Compose's healthcheck polls for the `api` service, via the unversioned `/api/ready` alias.

Source: `api/presentation/routers/system.py:ready`

#### `GET /api/v1/system/models`

Auth required (unlike `health`/`ready` above — this reaches out to the deployment's own configured LLM endpoint on every cache miss). No path/query/body. Queries `GET {baseUrl}/models` on the OpenAI-compatible endpoint the CLI itself would use (`AUTOGENBOOK_LLM_BASE_URL`, then `OPENROUTER_BASE_URL`, then OpenRouter's own default; API key from `AUTOGENBOOK_LLM_API_KEY` then `OPENROUTER_API_KEY`), and returns its model ids/names for the project-settings/start-run pickers. When the endpoint is a LiteLLM gateway (e-INFRA), ids its `GET {baseUrl}/model/info` declares as embedding, rerank, transcription, speech, image-generation, moderation or evaluation models are left out; any other endpoint's list is returned whole. The result is cached in-process for ~5 minutes (`CachingModelCatalog`) so opening either dialog repeatedly doesn't re-hit the network every time; a failed fetch is never cached, so the next call retries immediately.

| Field | Type | Description |
| --- | --- | --- |
| `items` | `{id: string, name: string \| null}[]` | The endpoint's own model ids (what `llmModel` actually stores) and, where the endpoint returns one, a human-readable name. |
| `warning` | `string \| null` | Set (with `items: []`) when the endpoint couldn't be reached, returned an error, or an unexpected response shape — never a 5xx. |

Status codes: `200` always (network/HTTP/parse failures degrade to `{items: [], warning: "..."}` rather than an error status).

The pickers (`app/src/components/model-select.tsx`) mark a value that is not among a non-empty `items` (a model the gateway retired since a project stored it, issue #431) as not offered - an alert icon, `aria-invalid` and a tooltip - and never replace it; with `warning` set nothing is marked.

Source: `api/application/system.py:SystemService`, `api/infrastructure/llm/model_catalog.py`, `api/presentation/routers/system.py:list_models`

## Files

Standalone file storage (MinIO/S3-backed via `api/infrastructure/storage/s3.py`); every other resource (sources, run artifacts) references a file by `fileId` only. Files are never soft-deleted — `DELETE` is a hard delete, blocked while anything still references the file.

#### `POST /api/v1/files`

Multipart upload (`file` field). Rejects a body over `MAX_UPLOAD_MB` (env-configured; default in `api/core/settings.py`) mid-stream — bytes already read still count against the client's bandwidth, but nothing partial is left in storage.

| Field | Type | Description |
| --- | --- | --- |
| `id` | `uuid` | |
| `filename` | `string` | Sanitized to `[A-Za-z0-9._-]`; path separators stripped. |
| `contentType` | `string` | From the multipart part, or guessed from the filename when the client sent `application/octet-stream`/nothing. |
| `sizeBytes` | `integer` | |
| `sha256` | `string` | Hex digest, computed while streaming to storage. |
| `kind` | `string` | Always `"upload"` here (`"artifact"` is used internally for run-produced files). |
| `kbEligible` | `boolean` | `true` for `.pdf`/`.docx`/`.pptx`/`.md`/`.txt` (the extensions the CLI's knowledge base indexes) and `.png`/`.jpg`/`.jpeg`/`.webp`/`.gif` (pictures, one figure each, issue #187). |
| `createdAt` | `datetime` | |

Status codes: `201`; `413` if the upload exceeds the configured size limit.

Source: `api/application/files.py:FileService.upload`, `api/presentation/routers/files.py:upload_file`

#### `GET /api/v1/files`

Query: `limit` (default 50, max 200), `offset` (default 0). Returns a `Page<File>` of the caller's own uploads (issue #341; run artifacts are listed per run).

Status codes: `200`.

Source: `api/presentation/routers/files.py:list_files`

#### `GET /api/v1/files/{fileId}`

Returns the same `File` shape as upload. Status codes: `200`; `404` if the id doesn't exist.

Source: `api/presentation/routers/files.py:get_file`

#### `GET /api/v1/files/{fileId}/content`

Streams the raw bytes from object storage. `Content-Type` is the file's stored `contentType`; `Content-Disposition: attachment; filename*=UTF-8''<name>`, `Content-Length`, and `ETag: "<sha256>"` headers are set.

Status codes: `200`; `404` if the id doesn't exist.

Source: `api/presentation/routers/files.py:get_file_content`

#### `DELETE /api/v1/files/{fileId}`

Uploader only (issue #341). Status codes: `204`; `404` if the id doesn't exist or the caller cannot read it; `403 not_uploader` for someone who can read it but did not upload it; `409` if the file is still referenced (`FileRepository.is_referenced` — attached as a project source, a run artifact, etc.).

Source: `api/application/files.py:FileService.delete`

## Projects

A project is a book/paper spec: metadata, its sources, and its outline, all addressable through their own sub-resources below. Neither shape embeds them: `ProjectSummary` (the list shape) reports `sourcesCount`/`outlineNodeCount`, `Project` (the detail shape) `sourcesCount` (the live sources). Read the sources from `GET .../sources` and the outline from `GET .../outline` (issue #240: the embedded outline made the detail ~2 MB on a big book; the embedded sources ~79 kB at 100 sources).

Shared fields (both `ProjectCreate`/`ProjectUpdate` and the `Project`/`ProjectSummary` responses): `title`, `subtitle` (default `""`), `authors: string[]` (on create, default `[the creator's display name]`), `topic`, `language` (issue #185: the book's output language, one of `cs|sk|en|de|pl|fr|es|it|pt|nl|hu|uk` (`engine.spec.language.LANGUAGE_NAMES`); on create, default the creator's most recent live project's language, else the language `title` + `topic` are written in (`engine.spec.language.detect_language`); rendered into the engine's spec as `Language:` and `book_structure.json`'s `language`; `null` only on projects from before it, which leaves the engine to detect it - `Project` only), `targetAudience` (`undergraduate|graduate|phd_researcher|industry_practitioner`, default `graduate`), `totalPagesBudget` (5–2000, default 15), `equationFrequencyLevel` (1–5, default 4), `doConsiderOutline`/`doConsiderPreviousSections` (booleans, default `true`), `outputFormat` (`markdown|latex|pdf`, default `markdown`), `maxOutlineLevels` (1–5, default 3), `additionalRequirements` (nullable string).

`llmModel` (issue #128) is on `ProjectCreate`/`ProjectUpdate` as an optional string, but always a concrete, non-null string on `Project` (not on `ProjectSummary`): `ProjectCreate.llmModel` omitted/null is resolved once, at creation, to `AUTOGENBOOK_LLM_MODEL` (or `openai/gpt-5-mini` if that's also unset) - the env var is never consulted again for that project afterward. `POST /projects/{id}/duplicate` copies the source project's `llmModel` verbatim rather than re-resolving the deployment default. See `GET /system/models` below for the model picker's data source, and `POST /projects/{id}/runs`'s `llmModel` for the per-run override.

`citationStyle` (issue #176) is a CSL style id from `GET /citation-styles` (aliases such as `harvard`, `numeric`, `mla`, `vancouver`, `chicago` are accepted and stored as the style they name; anything else is `422`), optional on `ProjectCreate`/`ProjectUpdate` and nullable on `Project`: `null` (the default; `PATCH` with `null` resets it) means the engine's default for the book's `language` (`iso690-numeric-cs` for `cs`/`sk`, else `iso690-numeric-en`). Every run queued afterwards (full, regenerate, export, retry) snapshots it into `Run.options.citationStyle` and the worker passes it as `--citation-style`; `duplicate` copies it.

`extendedReviews` (issue #249, "Extended reviews" in the project settings) is a boolean, default `false`, optional on `ProjectCreate`/`ProjectUpdate` (`PATCH` with `null` leaves it unchanged) and always present on `Project`; `POST /projects/{id}/duplicate` copies it. Every run queued afterwards snapshots it into `Run.options.extendedReviews`, and the worker passes `--extended-reviews` when it is on: a section then gets a second revision round whenever a major issue is still open after the first, instead of only for a critical issue or a major grounding/citation issue (longer runs).

`aiStatement` (issue #384) is a boolean, default `false`, like `extendedReviews` (optional on create/update, `null` leaves it, copied by duplicate, snapshotted into `Run.options.aiStatement`). On, an **export** run (`POST /runs/{id}/exports`) of the project's current text writes `ai_use.json` into its work directory from the project's record (`GET /projects/{id}/provenance`, `facts`) and the worker passes `--ai-use`: the Markdown, LaTeX/PDF and Word outputs close with an unnumbered "Jak text vznikl" / "How this text was prepared" section after the references (Czech for a Czech book, else English; `engine.assemble.ai_statement`). An export that falls back to the base run's text (the outline changed), a deployment on the legacy CLI (`main.py`), or facts that cannot be read leave it out with a warning event; the statement names no one. Its last paragraph is the authors' declaration, in every variant (also with no AI text, or a book from before the record): "Za obsah textu odpovídají jeho autoři." / "The authors are responsible for the content of this text." - switching the statement on is making that declaration, and the title page names the authors. Full, regenerate and plan runs never carry it.

`chapterDigests` (issue #449) is a boolean, default `true` (issue #484; migration `0057` turned it on for every existing project, and drafts nothing), like `aiStatement` (copied by duplicate - the digests themselves are not - and snapshotted into `Run.options.digests`): runs draft a summary and key terms for each chapter they write and exports print them with a glossary; see [Chapter summaries and the glossary](#chapter-summaries-and-the-glossary).

#### `GET /api/v1/projects`

Query: `limit` (default 50, max 200), `offset` (default 0). Returns a `Page<ProjectSummary>`, each row adding `sourcesCount`, `outlineNodeCount`, `lastRunId`, `lastRun` (that run's `status`, `queuedAt`, `startedAt`, `finishedAt` and `totalCostUsd`, or `null` without one - read in the page query, so the projects hub needs no request per card; issue #327), `createdAt`, `updatedAt`.

Status codes: `200`.

Source: `api/application/projects.py:ProjectService.list`, `api/presentation/routers/projects.py:list_projects`

#### `POST /api/v1/projects`

Body: the shared fields above, plus two wizard-only conveniences popped off before `ProjectService.create` ever sees them:
- `sources: SourceCreate[]` — attached atomically with creation; if any entry fails (unknown `fileId`, not KB-eligible, duplicate), the just-created project is deleted and the error is re-raised so the client never sees a half-populated project.
- `outline: OutlineTreeReplaceNode[]` — authored atomically via `OutlineService.replace`.

Returns the full `Project` (`sourcesCount`, no sources or outline).

Status codes: `201`; `422` on validation failure (including a source that isn't KB-eligible); `409` if a source's file is already attached to the project.

Source: `api/presentation/routers/projects.py:create_project`

#### `GET /api/v1/projects/{projectId}`

Returns the full `Project` with `sourcesCount`; the sources are `GET /projects/{projectId}/sources`, the outline `GET /projects/{projectId}/outline` (issue #240).

Status codes: `200`; `404` if the id doesn't exist.

Source: `api/presentation/routers/projects.py:get_project`

#### `PATCH /api/v1/projects/{projectId}`

Body: any subset of the shared fields above (`extra="forbid"` — `sources`/`outline` have their own endpoints and are rejected with `422` if sent here, as is any other unknown key). Partial update (`exclude_unset`).

Status codes: `200`; `404`; `422`.

Source: `api/application/projects.py:ProjectService.update`, `api/presentation/routers/projects.py:update_project`

#### `DELETE /api/v1/projects/{projectId}`

Status codes: `204`; `404`.

Source: `api/presentation/routers/projects.py:delete_project`

#### `POST /api/v1/projects/{projectId}/duplicate`

Deep-copies metadata, sources (by reference to the same files), and the outline tree (fresh ids, `cliKey` cleared) into a new project titled `"<original> (Copy)"`. Returns the new `Project`.

Status codes: `201`; `404` if the source project doesn't exist.

Source: `api/application/projects.py:ProjectService.duplicate`, `api/application/outline.py:OutlineService.duplicate_from`, `api/presentation/routers/projects.py:duplicate_project`

#### `GET /api/v1/projects/{projectId}/spec`

Renders the project + its current outline into a CLI-consumable spec — the same shape a `POST /runs` prepares internally, exposed here for inspection/download.

Query: `format` (`txt` default | `json`), `includeOutline` (bool, default `true`, `txt` only).

- `format=txt` — the natural-language spec (`SpecRenderer.render`); `includeOutline=false` omits outline headings so the CLI's own outline-structuring LLM step runs instead of parsing the embedded headings verbatim. Returned as `text/plain`.
- `format=json` — the CLI's `book_structure.json` shape (`StructureBuilder.build`), outline nodes locked against further LLM subdivision. Returned as `application/json`.

Status codes: `200`; `404` if the project doesn't exist.

Source: `api/application/book_spec.py:SpecRenderer,StructureBuilder`, `api/presentation/routers/projects.py:get_project_spec`

## Members

Who is in a project (issue #341; see **Authorization** for what each role may do). `Member`: `userId`, `email`, `displayName`, `role` (`owner|editor|reviewer|reader`), `isActive` (false for a deactivated account, which keeps its place until removed), `addedAt` (null for the owner). Every change is a soft delete or insert in `project_members`; the owner is `projects.owner_id`, never a member row.

#### `GET /api/v1/projects/{projectId}/members`

Any member. `{items: Member[]}`: the owner first, then the members, oldest first.

#### `POST /api/v1/projects/{projectId}/members`

Owner only (`share`). Body `{email, role}` (`role`: `editor|reviewer|reader`; anything else is a request-validation `422`). `201` with the `Member`. `404 user_not_found` when no active account has that e-mail (there is no signup; accounts come from `python -m api.scripts.users`), `409 already_member` (also when a concurrent share won; `409 membership_conflict` when the project or account went away meanwhile), `422 already_owner`.

#### `PATCH /api/v1/projects/{projectId}/members/{userId}`

Owner only. Body `{role}`. `404 member_not_found`. A member who loses `run` has the runs they queued in this project and that have not started cancelled; one who loses `suggest` their running copilot revisions (a revision or proofread started in the same moment is cancelled by its own request, which re-checks the right once it exists). A run already running finishes (an editor may cancel it) - unless its worker dies and the run is handed to another, which then refuses it as below; pending suggestions stay. Cancelling a revision that runs in this API process waits up to a few seconds for it to stop.

#### `DELETE /api/v1/projects/{projectId}/members/{userId}`

The owner removes anyone; any member removes themselves (leave). `204`; `403 role_forbidden` for a member removing someone else; `409 owner_cannot_leave` for the owner (transfer first); `404 member_not_found` for someone who is not a member (a repeated removal also makes sure their work here is stopped). The removed member's queued runs and running revisions here are cancelled, as above. The worker also refuses, at preparation, a run whose starter may no longer start runs in the project (`run.error`: "The person who started this run can no longer start runs in this project").

#### `POST /api/v1/projects/{projectId}/owner`

Owner only (`transfer`). Body `{userId}`, a current member. In one transaction the member becomes the owner and the previous owner an editor; `200` with the new `{items}`. `404 member_not_found` (checked first), `422 inactive_user`, `422 already_owner` (the caller themselves), `409 owner_changed` when another transfer won.

## Notifications

Issue #383. A person's own in-app notifications; there is no mail. Every route is the signed-in user's (rule `user`): nobody reads or marks anyone else's, and an id that is not one of the caller's visible notifications answers `404 notification_not_found`. `Notification`: `id`, `kind`, `createdAt`, `read`, and what the kind names - `projectId`/`projectTitle`, `nodeId`/`nodeTitle`, `commentId`, `runId`/`runKind`, `actorName` (who did it; for `access_request` the name the request gives), `role` (`member_added`, `role_changed`, `invite_accepted`), `excerpt` (the first 160 characters of a comment, on one line), `count` (how many comments one line stands for).

| `kind` | Who gets it | When |
|---|---|---|
| `run_succeeded`, `run_failed` | whoever started the run | it ends - a failed, generation or regenerate run always; an export, citation check or outline proposal only after two minutes or more from the click (`notifies_starter`, issue #410); a cancelled run tells nobody |
| `member_added`, `role_changed`, `member_removed` | the member | the owner (or the admin CLI) adds them, changes their role, removes them; a transfer tells the new owner and, unless they did it, the previous one; leaving tells nobody |
| `invite_accepted` | the project's owner | someone joins through an invite link |
| `comment_reply` | everyone who wrote in the thread | someone replies in it |
| `section_comment` | everyone whose text is in the section's history (a run they started, a save, an accepted suggestion, a restore) | someone comments or replies on the section |
| `suggestion_pending` | those writers of the section who may accept suggestions; the owner when there is none and the person who asked may not accept it either | a copilot suggestion someone asked for is ready |
| `access_request` | administrators | a request for an account is `new` - read from `access_requests`, not stored, unread until it is decided |

Nobody is told about what they did themselves. At the time of writing a recipient must be in the project. Repeated comments by one person in one section fold into the recipient's unread line: it points at and quotes the newest of them still there and counts those (`count`); a line whose comments are all gone is not listed. Suggestions are not folded. **What a list shows is authorized when it is read**: someone no longer in the project (removed, left, or the project deleted) sees only `member_removed`, which carries the project's title as it was when they were removed and no id; a line whose section, comment or run is gone is not listed; `invite_accepted` is listed to the owner only, `suggestion_pending` only while the suggestion is `pending` and to someone who may still accept it. Lines older than `NOTIFICATIONS_KEEP_DAYS` (90) are never listed; each person keeps their newest `NOTIFICATIONS_PER_USER` (200).

#### `GET /api/v1/notifications`

`?limit` (1-200, 50) `&offset`. `{items: Notification[], total, limit, offset, unread}`, newest first, read and unread; `unread` is the number `GET /notifications/unread` gives.

#### `GET /api/v1/notifications/unread`

`{unread, accessRequests}`: how many lines are unread, and how many of them are waiting access requests (0 for anyone but an administrator). What the app polls, once a minute while its tab is visible; the bell shows `unread`, the Accounts entry `accessRequests`.

#### `POST /api/v1/notifications/read`

Mark every notification the caller can see read (hidden ones are left as they are; waiting access requests stay unread). `{changed}`: how many visible lines changed.

#### `PATCH /api/v1/notifications/{notificationId}`

Body `{read}` (nothing else). `200` with the `Notification`. `404 notification_not_found` for anyone else's, a hidden one, or an access request.

## How the text came to be

Issue #384. Built from what is stored already - section history, the runs and review rounds behind it, accepted copilot suggestions, comments - and nothing else. `SectionProvenance`: `nodeId`, `number`, `title`, `origin` (`system`: a run drafted it - a run version in its history or a review a run imported; `assistant`: only accepted copilot suggestions wrote it; `people`: written by people, no draft; `unknown`: its history starts with the text it had before the record began, or there is none), `drafts` (each run that wrote it: `runId`, `at`, `startedBy`, `model`, `reviewRounds`, `revisedRounds` - rounds of its live review and those kept, i.e. that changed the text - and for the newest draft `sources`, the file names of the sources its text cites), `changedAfterDraft` (the text differs from the newest draft; a restore of the draft is no change), `editors` (whose saves, restores or accepted suggestions can be in the text: after the newest draft, or all for a section without one), `suggestions` (`acceptedBy`, `requestedBy`, `model`, `at`), `commenters`.

#### `GET /api/v1/projects/{projectId}/provenance`

Any member. `{sections: SectionProvenance[], digests: DigestProvenance[], facts, language, statement, enabled}` - every section an export prints (leaves with text) in outline order; `facts` the book summed (`sections`, `drafted`, `revised`, `edited`, `byPeople`, `byAssistant`, `unknown`, `suggestions`: counts of sections, never shares of authorship; `runs`: succeeded generation runs, also from before the record; `web`: a drafting run searched the web; `models`: the drafting runs' and the assistant's main models; `editors`, `commenters`: how many people); `statement` the statement as an export writes it (Markdown parts, the first an unnumbered heading) in `language` (the project's, else the one its text is written in); `enabled` the project's `aiStatement`. `digests` (issue #449): every chapter digest with text, in book order: `nodeId`, `number`, `title`, `origin` (`system`: its text is a run's draft; `people`: a person's), `drafts` (the runs that drafted it: `runId`, `at`, `startedBy`, `model`), `editors` (who saved or restored a person's text since the newest draft). With `chapterDigests` on, `facts.digests` counts the printed digests the system drafted and `facts.digestsEdited` those of them people edited (a restored digest counts by the version restored), and the statement says so.

#### `GET /api/v1/projects/{projectId}/outline/{nodeId}/provenance`

Any member. The section's `SectionProvenance`, read for that section alone; `204` when it has no text or is not printed (an inner node); `404` for a node of another project.

## Chapter summaries and the glossary

Issue #449, the engine's `--digests` (`docs/ENGINE_REWRITE.md` A.15). With the project setting `chapterDigests` on, every chapter (a top-level outline node) can have a **digest**: a short summary and its key terms, each term with a one-sentence definition and a pointer to the section that defines it (else the one that first uses it). Runs draft them from the chapter's own text. Every summary sentence and every definition rests on a verbatim passage of a named section, and the citation-support judge must find it supported, or it is not written. Exports print them, and the book's glossary is built from the key terms.

Digests are stored beside the outline (`chapter_digests`), not as outline nodes, so numbering, page budgets, cli keys and the outline's ETag never see them. `ChapterDigest`:
- `nodeId`: the chapter.
- `summary`.
- `terms`: `{term, definition, nodeId, support}`; `nodeId` is the section the term points to, `support` the judge's verdict on a drafted definition (empty once a person wrote it).
- `origin`: `system` while the text is a run's draft, `person` once someone saved a change, or restored a person's version.
- `drafted`: a run drafted it at some point.
- `stale`: the chapter's text changed since the draft (`engine.digest.basis_hash` of the chapter's sections with text).
- `editedBy`, `editedAt`.
- `runId`: the run that drafted it last.
- `checks.stats`: per `summary` and `terms`, `drafted`, `kept` and a count per reason an item was dropped (`quote_not_found`, `unsupported`, `partial`, `no_verdict`, `term_not_in_section`, `duplicate`, `unknown_section`).
- `contentHash`: the precondition of a save or a restore.
- `updatedAt`.

#### `GET /api/v1/projects/{projectId}/digests`
Any member. `{items: ChapterDigest[]}` in book order. A chapter without a digest, a soft-deleted chapter, and a node that is no longer top-level are left out.

#### `PUT /api/v1/projects/{projectId}/digests/{nodeId}`
Needs `edit`. Body (`extra="forbid"`):
- `summary` (at most 6000 characters).
- `terms` (at most 40): `{term, definition, nodeId?}`. Both texts are required; `nodeId`, when given, must be the chapter or one of its sections (or a pointer the digest already had).
- `expectedContentHash` (required): the `contentHash` the edit was based on, `""` for a chapter that had no digest.
- `editSession`: saves of one editor instance within ten minutes form one version.

The digest's `origin` becomes `person` and its `basis` the chapter's text as it is now (so `stale` clears). From then on a run never redrafts it; only a digest run someone starts for that chapter does. A term whose wording and pointer are unchanged keeps its `support`. Errors:
- 409 `content_conflict` (with `currentContentHash`): `expectedContentHash` is not the stored hash (also when another save or a run created the digest meanwhile).
- 409 `not_a_chapter`: the node is not top-level.
- 422: a term is invalid, or it points outside the chapter.

#### `GET /api/v1/projects/{projectId}/digests/{nodeId}/versions`
Any member. `{items}`, newest first: `id`, `kind` (`run`, `edit`, `restore`), `origin`, `summary`, `terms`, `author` (whoever started the run, saved or restored), `runId`, `createdAt`, `updatedAt`.

#### `POST /api/v1/projects/{projectId}/digests/{nodeId}/versions/{versionId}/restore`
Needs `edit`. Body `{expectedContentHash}`. Makes the version's text the digest's again, with that version's `origin`: restoring a run's draft makes it the system's text again (the statement counts it so), with that draft's `basis`, checks and `runId`. A person chose it, though, so no run redrafts it unasked (`editedBy`, `editedAt` are the restorer and now). It is recorded as a `restore` version, and nothing is removed. A version of another chapter is 404.

#### `GET /api/v1/projects/{projectId}/glossary`
Any member. `{language, entries}`: every key term of every digest, in the book language's alphabetical order (Czech collation for a Czech book). Each entry is `{term, senses, conflict}`. A sense is `{definition, sections: [{nodeId, chapterId}], chapterIds}`. More than one sense means chapters define the term differently (`conflict`); the glossary shows that and never picks one.

#### `POST /api/v1/projects/{projectId}/digest-runs`
Needs `run`. Body `{nodeId?}`: one chapter, or every chapter with text when omitted.
- It queues a `digest` run on the starter's LLM key. Whoever starts it pays, as for every run.
- It runs in the work directory of the project's last full run, with every section's current text and the authors' current digests (whose definitions the new drafts keep).
- The engine runs `--draft-digests --digest-keys ...`, one request at a time. Nothing is generated and no artifact is uploaded.
- For the whole book, chapters whose digest a person wrote or touched are left out (`options.digestKeys` lists the others); asking for one chapter redrafts it whatever its origin, and a warning event says when a person's text was replaced (it stays in the history).
- The import replaces each requested chapter's digest with the new draft. A digest someone changed after the run was queued is kept, and a draft of a text that changed meanwhile is not saved, each with a warning event. Afterwards the work directory's `digests.json` is the project's again.
- Admission is the citation check's: one citation check, digest or alt-text run at a time per project, per person and on the shared key (409 `check_active`), and the outline must be unchanged since the last run (409 `outline_changed`).
- Other errors (the setting first, before any admission rule): 409 `digests_off` while the setting is off; 409 `digests_unsupported` on a deployment of the legacy CLI; 409 `not_a_chapter`; 409 `nothing_to_summarise`; 404 for an unknown node.
- `options.digestKeys` lists the chapters' cli keys.
- Events, cancel, usage, queueing and the starter's notification are those of any run.

### Text alternatives of figures (issue #459)

Each figure the book places has a text alternative: the text a screen reader says instead of the picture. Exports print only one a person confirmed or wrote (a draft nobody checked is not printed, and the caption stands in; see `docs/ENGINE_REWRITE.md` A.16 for why), and the export's warnings name the sections whose pictures carry only their caption (issue #480), as `alt` in Markdown, as the picture's description in Word, and as `\includegraphics[alt=…]` in LaTeX. The PDF is not tagged, so a screen reader gets nothing from it in the PDF (see `docs/ENGINE_REWRITE.md` A.16).

Its `altState` is one of:
- `none`: there is none yet, and the caption stands in for it.
- `drafted`: the vision model's draft, which nobody has confirmed.
- `confirmed`: a person confirmed it, corrected it or wrote it.

`altDrafted` says whether the system drafted it. `facts.alts` counts those, and `facts.altsConfirmed` the confirmed ones among them; only the latter are printed, so only they are declared in the statement of AI use. Rebuilt tables print as text and have no text alternative.

#### `GET /api/v1/projects/{projectId}/figures/placed`
Any member. Returns `{items, unconfirmed}`: every figure the sections place, in book order, each once (its first placement). An item is:
- `key`: the image is at `/figures/{key}/image`;
- `figureId`, `sourceId`, `nodeId`, `sectionNumber`, `sectionTitle`;
- `caption`: the caption the section prints;
- `sentence`: the sentence of the book that refers to the figure, with `▣` where the reference stands;
- `isTable`;
- `altText`, `altState`, `altDrafted`, `altAt`.

`unconfirmed` counts the pictures (not tables) whose text alternative is not confirmed. A role without `edit` gets `altText` only once it is confirmed (what an export prints); the same holds for `altText` in the figure lists.

#### `PUT /api/v1/projects/{projectId}/figures/{figureKey}/alt`
Needs `edit`. Body `{altText?, confirmed}`. Returns the figure as the list shows it.
- Without `altText` the current text stays: `{"confirmed": true}` confirms the draft as it is.
- An empty `altText` clears it (`none`). A save that changes nothing records nothing; a confirmation cannot be taken back (correct the text instead).
- Changing the words confirms them.
- Keeping the draft's words with `confirmed: true` confirms it, and it is still counted as the system's draft.
- At most 600 characters (422).
- 404 for a figure the book does not place.

#### `POST /api/v1/projects/{projectId}/alt-text-runs`
Needs `run`. Body `{figureKeys?}`. Queues an `alt_text` run: one vision request per figure, one at a time, in the work directory of the project's last run that built the book (a full or regenerate run), with every section's current text. The requests go on the starter's key, unless the deployment sets a vision endpoint with its own key (`AUTOGENBOOK_VISION_BASE_URL` and `AUTOGENBOOK_VISION_API_KEY`), which then pays.
- With `figureKeys`, those figures are redrafted, confirmed ones included.
- Without it, every placed picture that has no confirmed text alternative is drafted. `options.figureKeys` lists the figures in both cases.
- The import writes the drafts as `drafted`. A confirmed text is replaced only when that figure was asked for; a text a person changed, cleared or confirmed after the run was queued is always kept (warning event).
- A run that fails or is cancelled leaves nothing to print: the work directory's `figure_alts.json` is the project's again.
- Admission is the citation check's: 409 `check_active` and 409 `outline_changed`.
- Other errors: 409 `vision_unavailable` when the engine could not draft on this deployment (no `AUTOGENBOOK_VISION_MODEL`, or a vision endpoint on another host without its own key); 409 `alt_texts_unsupported` on the legacy CLI; 409 `nothing_to_describe`; 404 for a figure the book does not place.
- Events, cancel, usage, queueing and the starter's notification are those of any run.

Every export (also one of an older text), every regenerate run and every full run of the project's outline writes the current text alternatives to the work directory's `figure_alts.json`, marked `"source": "authors"`. Excluded figures are not listed, counted or drafted; rebuilt tables are listed (`isTable`) but not counted or drafted. When re-mining a source finds a different picture under a figure whose text alternative was confirmed, the text goes back to `drafted`.

**In other runs.** `Run.options.digests` is the project's `chapterDigests` when the run was queued; for a regenerate run only once the project has a digest, and then for its section's chapter alone (`digestKeys`, `--digest-keys`; issue #484: a book whose setting was just turned on gets its digests from its next full run or from a `digest` run, not from regenerating one section).
- A full run on the project's outline and a regenerate run first write the authors' current digests into the work directory (each marked `"edited"` when a person wrote or touched it), and pass `--digests`: the engine prints a person's digest as it is and never redrafts it, and drafts a digest for each other chapter it wrote a section of, after the consistency pass (a regenerate drafts its own chapter's only; it works on the base run's text of the other sections, so its draft of a chapter whose other sections were edited since is refused as a draft of an older text).
- The import (only after the run's graph was imported) writes those drafts, never over a digest a person wrote or touched and never a draft of a text that changed meanwhile (warning events count them, and also a person's digest whose chapter text changed since: the run's book prints it as it is).
- An export of the current text writes the authors' digests to `out/digests.json` (the file and each entry marked `"source": "authors"`, so a chapter without a digest is no warning: the outline shows it); an export of the base run's text (the outline changed) prints none. The engine prints each chapter's summary and key terms at the chapter's end, and the glossary before the references, in all four formats.
- With `aiStatement` on, the statement counts the printed digests the system drafted and how many of them people edited (`AiUse.digests`, `digestsEdited`).
- With the setting off, runs draft none and exports print none. The stored digests stay.
- A duplicated project copies the setting, not the digests.

## Citations

Issue #176. Stored section Markdown keeps style-neutral markers (`[kb_<kbSourceId>_page_3_1]`); the style is applied when a run assembles the book and, for the editor, by the API through the same engine renderer (`engine.assemble.citeproc.render_document`, pandoc's citeproc), so the preview prints what the PDF prints. The browser runs no citeproc.

#### `GET /api/v1/citation-styles`

The CSL styles shipped in `engine/styles/` (see `docs/CONFIGURATION.md`): `[{id, title, format}]`, `format` one of `numeric|author-date|author|note|label` (the style's `citation-format`).

#### `GET /api/v1/projects/{projectId}/citations`

Query: `style` (optional style id or alias, default the project's `citationStyle`, else the language default; unknown -> `422 unknown_citation_style`). Every citation cluster of the outline's live nodes' `contentMarkdown`, walked in outline order (the engine's depth-first order, so numbered styles number by first citation in the book and author-date styles disambiguate `2008a`/`2008b` across it), rendered in one pass:

| Field | Type | Meaning |
| --- | --- | --- |
| `style` | `{id, title, format}` | The style rendered. |
| `language` | string | The locale's language: the project's `language`, else the latest imported run's graph language, else the one the content is written in. |
| `clusters` | `{[signature]: {markdown, text}}` | One entry per distinct cluster; the signature is the cluster's marker keys as written, `|`-joined (adjacent markers `[a] [b]` are one cluster `a|b`). Page locators come from the keys. |
| `bibliography` | `{kbSourceId, sourceId, label, markdown, text, status}[]` | The cited works in the style's order. `kbSourceId` is the CSL item id (a source's `kbSourceId`, a web reference's key, or `unresolved:<key>`); `sourceId`/`status` (`bibStatus`) are set for the project's own sources, `null` otherwise; `label` is `[1]`/`1.` in numbered styles, else `""`. |
| `unresolved` | `{key, nodeIds}[]` | Markers no source answers (still rendered, titled with the key). |

Items: a source's `bibRecord` when its `bibStatus` is not `missing` (the record a run would stage), else a minimal item named after its file. Markers resolve through the citation index of the project's latest imported run (`<workDir>/out/kb_sources.json`: chunk pages, web references, sources the project no longer has); sources that index does not know (added since, or no run yet) resolve from the key itself. Responses carry `ETag` (a digest of style, language, ordered contents and resolved items) and `Cache-Control: private, no-cache`; `If-None-Match` with the current tag answers `304` without rendering. Renderings are cached in-process (LRU) and at most two pandoc processes run at once. `503 pandoc_missing` when the server has no pandoc, `503 citeproc_failed` when it fails.

## Search in the book

Issue #292. Passages of the project's own text found by their words and by meaning, for the app's search list (exact matches in the browser are the app's own; these join them).

#### `POST /api/v1/projects/{projectId}/search`

Body `{query, limit}`: `query` up to 500 characters (a query under 3 characters after trimming gets `results: []` and asks no model), `limit` 1-50 (default 20). `404` for a missing or deleted project. Answer:

| Field | Type | Meaning |
| --- | --- | --- |
| `results` | `{nodeId, sectionNumber, title, start, end, snippet, score, match}[]` | Ranked passages (a paragraph, a list, a table, a code block or a figure caption of one section). `start`/`end`: the passage in the section's current `contentMarkdown`, in UTF-16 code units (JavaScript string indices). `snippet`: its plain text, cut to about 300 characters around the part sharing most words with the query. `score`: rank score, higher first. `match`: `exact` (every query word occurs in the passage, in some inflected form), `partial` (some of them do: listed only while the query could not be embedded, or for passages not embedded yet), `meaning` (only the embeddings found it), `both` (exact, and found by the embeddings), `weak` (one of the closest passages by meaning, at most three and none more than 0.05 in cosine under the closest: listed only when the query was embedded and nothing else was found - no passage holds every word and none reaches the similarity floor; never next to other matches). |
| `index` | `{state, sections, indexed}` | `sections`: live sections with text; `indexed`: those whose passages are indexed as the text is now (words and embeddings). `state`: `ready` (all of them), `building` (some are not yet: results come from what is indexed), `unavailable` (no meaning search: the searching user has no usable LLM key under `LLM_KEY_POLICY`, the project's passages cannot be embedded with its owner's key, or the query embedding failed - results come from the word index alone, `match: exact` or `partial`). A section with text but no passage (only headings) counts as indexed. |

The index is built by the worker (`docs/OPERATIONS.md`, **Search in the book**), never on request. A hit whose passage was edited since it was indexed is located again in the current text (the same passage elsewhere in the section) or left out. The query is embedded with the searching user's own key, else the deployment key (`AUTOGENBOOK_EMBED_API_KEY` wins when set): one embedding request per query, ~0.2 s at p50 on e-INFRA. The database connection is released before that request. The word side answers names, numbers and citation keys; once the query was embedded, only passages holding every query word (and passages not embedded yet) take part from the word side (measured in `docs/ENGINE_REWRITE.md` A.7). A hyphenated compound with a one-letter part is one word with its letter ("T-shape" finds "T-shaped", not a passage that only says "shape"; "X-ray", "e-mail", "S-D logic").

## Sources

Files attached to a project as RAG sources, mounted under `/api/v1/projects/{projectId}/sources`. Soft-deleted: `remove` sets `deletedAt` rather than issuing a SQL `DELETE`, so a removed source disappears from every read (`get`/`list`/the project's `sourcesCount`) but the row (and its `fileId` reference) survives for audit and so a file can't be re-attached over a stale row.

`Source` fields: `id`, `fileId`, `name`/`sizeBytes` (from the referenced `File`), `type` (`pdf|doc|ppt|md|txt|slides|arxiv|notes|bibtex|latex|url|book|dataset|image` — inferred from the file extension when omitted on create; `image` for a png/jpg/jpeg/webp/gif picture, which yields one figure and no text chunks), `chunksCount` (nullable — populated once a run indexes it into the KB), `status` (`ready|indexed|error`), `uploadDate`, plus free-text `authors`/`year`/`doi`/`url`/`description`, `kbSourceId` (read-only — the engine's KB `source_id` of the file as a run stages it, `engine.retrieval.ids.source_id_from_path("<source id>/<file name>")`: every citation marker of this source reads `[kb_<kbSourceId>_…]`, and `[kb_<kbSourceId>]` cites the source as a whole), the bibliographic record (issue #175): `bibStatus` (`verified` from a DOI/ISBN/arXiv lookup or a title search whose DOI record agrees on title, first author and printed year, `suggested` from another title-search hit or the LLM and awaiting confirmation - runs and the citation preview cite it by the file name until it is confirmed (issue #241), `manual` entered or confirmed by a user, `missing`), `bibRecord` (nullable — one CSL-JSON item, keys as CSL spells them (`container-title`, `DOI`), `id` always the `kbSourceId`; `type` and `title` always present), `bibSource` (nullable — `doi|isbn|arxiv|crossref-search|openalex-search|llm|bibtex|user`) and `bibResolvedAt` (nullable — when the record was last stored), `ownWork` (the user made the source's pictures: its figures get no credit line in generated text), `figuresCount` (its kept figures, see **Figures** below), `locatorCount` (nullable - pages of a PDF or slides of a PPTX, 0 for a format without pages, recorded by the `bibliography` job when it reads the file, for sources attached before that existed by the `locators` job a migration queued; the citation picker checks page numbers against it), and `jobs`: the latest background job of each kind on the source (issue #175; upload-time kinds, plus `locators` where a migration queued it), each a `SourceJob` `{id, kind, status, attempts, maxAttempts, error, reason, note, availableAt, updatedAt}` with `status` one of `queued|running|succeeded|failed|cancelled`; `error` is the last failed attempt's user-facing message (never raw exception text) and stays set while a retry is queued, which becomes due at `availableAt`. `reason` (a code) and `note` (its words) say why a job that succeeded left nothing, both null otherwise: for `bibliography` with the source left `missing`, `lookups_unanswered` (the services did not answer its last attempt) or, for a scan (issue #401), `scan` (no text layer and OCR is off), `ocr_failed` (OCR failed on a page) or `ocr_language` (read without an OCR model for the project's language); `no_llm_key` (issue #481, `bibliography` with the source left `missing`, and `figures` with figures mined but not described) when the person the job is for has no LLM key under `LLM_KEY_POLICY=required`, or a stored one that no longer decrypts, so no model read the file or described its figures. Attaching a source queues one job for every registered kind that applies to the file (`api/application/source_job_kinds.py:SOURCE_JOB_HANDLERS`: `bibliography` for PDF/DOCX/PPTX/MD/TXT files, which resolves the record and stores it - never over a `manual` record, never replacing a record with none - and fills the free-text authors/year/DOI/URL from it where they are empty, and `figures` for PDF/PPTX/DOCX and pictures); the worker runs them (see **Source jobs** in `docs/OPERATIONS.md`). Removing the source cancels its queued and running jobs.

#### `GET /api/v1/projects/{projectId}/sources`

Query: `limit` (default 50, max 200), `offset` (default 0). Returns `Page<Source>`.

Status codes: `200`; `404` if the project doesn't exist.

#### `POST /api/v1/projects/{projectId}/sources`

Body: `fileId` (required) + optional `type`/`authors`/`year`/`doi`/`url`/`description`, and `libraryEntryId` (issue #375): the file is that "no file yet" entry's - the source gets the entry's record (`manual`, `bibSource` `import`; its `bibliography` job only counts the file's pages) and the entry leaves the list (`404 library_entry_not_found` when it is gone).

Status codes: `201`; `404` if the project or `fileId` doesn't exist; `422` if the file isn't KB-eligible (`kbEligible=false`); `409` if the file is already attached to this project.

#### `GET /api/v1/projects/{projectId}/sources/{sourceId}`

Status codes: `200`; `404` if the project or source doesn't exist (including a soft-deleted one).

#### `PATCH /api/v1/projects/{projectId}/sources/{sourceId}`

Body: any subset of `authors`/`year`/`doi`/`url`/`description`/`bibRecord`/`ownWork` (partial update; `ownWork: null` leaves it unchanged). `type`/`fileId` are immutable after creation.

`bibRecord` is a CSL-JSON item (`CslItemInput`): `type` one of the CSL item types, a non-empty `title`, the common variables typed (`author`/`editor` as `[{family, given} | {literal}]`, `issued`/`accessed` as `{"date-parts": [[y, m, d]]}`, `container-title`, `publisher`, `DOI`, `ISBN`, `URL`, ...); other CSL variables are accepted and kept when the engine knows them, anything else is dropped, text is stripped of markup, and `id` is replaced by the source's `kbSourceId`. At most 16 KiB of JSON, 200 names per role, 2000 characters per text variable. The bounds are the engine's own (`engine/bibliography/csl.py:MAX_NAMES/MAX_TEXT_CHARS/MAX_ITEM_BYTES`), which every resolved record is cut to as well (a longer author list keeps its first names and ends with `{"literal": "others"}`), so a record read from the API can always be sent back. It becomes the user's own record: `bibStatus` `manual`, `bibSource` `user`, which no job overwrites (unless it is exactly a lookup's result sent with that result's `bibLookupToken`: then `verified`, `bibSource` the identifier kind); its authors/year/DOI/URL replace the free-text fields (over values sent in the same request). `bibRecord: null` clears the record back to `missing` (the free-text fields stay); re-queue the `bibliography` job afterwards to resolve it again.

Status codes: `200`; `404`; `422` for an invalid record.

#### `POST /api/v1/projects/{projectId}/sources/{sourceId}/bibliography/confirm`

Body: `bibResolvedAt` - the `bibResolvedAt` of the suggestion as the client read it. Accepts that `suggested` record as it is: `bibStatus` becomes `manual` (`bibSource` keeps where the record came from). Returns the `Source`. The version check matters because the record can be re-resolved (a re-queued `bibliography` job) between the user's read and their confirm; the user must never confirm a record they did not see.

Status codes: `200`; `404`; `409` with `code: bib_not_suggested` when the record is not `suggested`, or `code: bib_changed` when it was re-resolved since `bibResolvedAt` (read the source again and show the new suggestion); `422` without `bibResolvedAt`.

#### `POST /api/v1/projects/{projectId}/sources/{sourceId}/bibliography/lookup`

Body: exactly one of `doi` (bare or as a `doi.org` URL), `isbn` (ISBN-10/13, checksum verified), `arxiv` (new- or old-style id) or `bibtex` (an entry; the first one with a title is used). Returns `{record, status, source}` - the CSL-JSON item with the source's `kbSourceId` as `id`, `status` `verified` for an identifier (`manual` for BibTeX), `source` `doi|isbn|arxiv|bibtex` - **without storing it**: `PATCH` it as `bibRecord` to keep it. An identifier result also carries `lookupToken` (a signature over the record, `null` for BibTeX): sent back as `bibLookupToken` with the record unchanged, the record is stored `verified` with the identifier as `bibSource`; any change, or a token of another record or source, stores it as the user's (`manual`). The API process makes the lookup itself (`docs/OPERATIONS.md`, "Outbound hosts of the bibliographic resolver"); BibTeX needs none.

Every error is a problem body with a `code`; clients branch on `code`, never on the status alone (a `404` means either case below).

Each user may make `BIB_LOOKUP_PER_MINUTE` (20) identifier lookups a minute per API process (BibTeX entries are not counted); the API process keeps one resolver (one HTTP client, paced per host) for all of them.

Status codes: `200`; `404` (`code: bib_record_not_found`) when the service knows no such work, or when the project/source doesn't exist (no `code` then); `422` for a malformed identifier (`invalid_identifier`) or entry (`invalid_bibtex`), or not exactly one field; `503` when lookups are switched off (`bib_lookup_disabled`, `AUTOGENBOOK_BIB_LOOKUP=0`) or the service did not answer (`bib_lookup_unavailable`); `429` (`too_many_lookups`) over the per-user limit.

#### `DELETE /api/v1/projects/{projectId}/sources/{sourceId}`

Soft delete (see above). The source's id is also removed from every outline node's `sourceIds`; a node left with none falls back to `sourceScope: inherit` (issue #138).

Status codes: `204`; `404`.

#### `POST /api/v1/projects/{projectId}/sources/{sourceId}/jobs`

Body: `kind` (a registered job kind). Queues that job again, e.g. after it `failed` - with a fresh attempt budget - and returns it as a `SourceJob` (`202`). For `bibliography` this re-resolves a `verified`, `suggested` or `missing` record (a result without a record keeps the existing one); a `manual` record is left alone - clear it with `PATCH {bibRecord: null}` first to hand it back to the resolver. Idempotent: when a job of that kind is already `queued` or `running` for the source, that job is returned instead and nothing new is queued (`200`).

Status codes: `202` (queued), `200` (already active); `404` if the project or source doesn't exist; `422` if `kind` is not registered or does not apply to the source's file.

Source (all eight): `api/application/sources.py:SourceService`, `api/application/bibliography.py`, `api/presentation/routers/sources.py`

### Reference library (issue #375)

A person's literature from Zotero, Citavi or similar, as an export: BibTeX (`.bib`), CSL-JSON (`.json`) or RIS (`.ris`), up to 10 MB and 5000 entries, read on the server by `engine.bibliography.library` (no account, no API key, no network). Entries without a title are skipped (`skipped`). A braced BibTeX organisation and a CSL-JSON literal stay one name, comma or not; in RIS a name without a comma, or whose part after the comma starts with a small letter, is an organisation.

**Matching**, one source per entry and one entry per source, best pairs first. A wrong record silently given to a source is the worst outcome, so `sure` is kept for what cannot be two works: the same DOI; the same ISBN unless one side is a part of a book (a chapter carries its book's ISBN) and the titles differ; the same whole title (folded, without punctuation, at least 0.92 alike - never just the part before a colon) with the same year, or no year on either side and the same first author, and no conflicting DOI or ISBN. Anything weaker - a title alike with a year missing or different, a title only 0.8 alike, a source without a record by its file name - is not sure (the author confirms). An entry that cannot be read is skipped and counted; the reading goes on at the next one. Reading and matching run off the request loop.

**"No file yet"**: an entry the author imports without a source is listed, not citable - citations are checked against the text of uploaded sources, and a reference without one cannot be checked. Attaching a file makes it a source with the entry's record. An entry already listed (same DOI/ISBN, or the same title, year and first author) is not listed twice; imports into one project take turns (a lock held until each commits), so two at once cannot list one twice either.

#### `POST /api/v1/projects/{projectId}/library/preview`

`sources`. Body `{fileName, text}`. `{format, skipped, unreadable, entries: [{index, record, match: {sourceId, basis: doi|isbn|title|file_name, sure} | null, source: {id, name, bibStatus, bibRecord} | null, listedEntryId}]}` - `source` is the matched source as it is now, `listedEntryId` the "no file yet" entry this one already is. Nothing is stored. `422 library_unreadable`.

#### `POST /api/v1/projects/{projectId}/library/import`

`sources`. Body `{fileName, text, decisions: [{index, sourceId?, expectedStatus?}]}` - the same file again (records are read on the server, never taken from the client) and the author's decision per entry index: `sourceId` gives that source the entry's record as the author's own (`manual`, `bibSource` `import`, which no job overwrites), none lists the entry as "no file yet". Entries not named are left alone; a listed entry whose record goes to a source leaves the list. `expectedStatus` is the source's `bibStatus` the author saw: `409 library_source_changed` when it changed since (a lookup finished meanwhile). One transaction. `{updated, listed, alreadyListed}`. `422 library_unreadable`, `library_entry_out_of_range`, `library_decision_twice`, `library_source_twice`, `library_full` (at most 5000 entries without a file per project); `404` for a source not in the project.

#### `GET /api/v1/projects/{projectId}/library`

`read`. `{items: [{id, record, createdAt}]}`: the "no file yet" entries, oldest first.

#### `DELETE /api/v1/projects/{projectId}/library/{entryId}`

`sources`. Removes an entry from the list (soft delete). `204`; `404 library_entry_not_found`.

### Figures

Pictures, charts and diagrams mined from a source (issue #187) by its `figures` job, which runs `python -m engine.figures` on the file (staged as `<tmp>/<sourceId>/<file name>`, the layout a run's `kb/` has, so figure ids are the ids runs and generated Markdown use) with `FIGURES_MINE_MEMORY_MB` and `FIGURES_MINE_TIMEOUT_S` as limits. Images and 320 px JPEG thumbnails are stored under `figures/<projectId>/<sourceId>/`. Figures are described by the vision model (`AUTOGENBOOK_VISION_MODEL`) at upload only when an LLM key usable for the job's payer exists under `LLM_KEY_POLICY` (the payer's own key, else - policy `optional` - the deployment's); otherwise the engine describes them during a run, with the key of whoever starts it. The payer is whoever attached the source or re-queued the job, while they may still change the project's sources; otherwise the project's owner (issue #341). Without descriptions the miner runs with no API keys in its environment. Mining again (`POST .../jobs` with `kind: figures`) keeps each figure's user caption and exclusion. The job's `result` is `{figures, kept}`.

`SourceFigure` fields: `id`, `sourceId`, `key` (the engine's figure id `fig_<kb source id>_<page_N|slide_N|figure_N|image>_<n>`; generated Markdown places a figure as `![caption](fig:<key>)`), `locator` (`page|slide|figure|image`), `number` (page/slide/picture number, null for a picture source), `label` (as printed, "Figure 3.2"), `caption` (the user's when set, else `originalCaption`, the source's own), `description` (vision model), `kind` (`diagram|chart|photo|screenshot|map|table|equation|decorative|other`, or empty), `width`/`height` (pixels), `excluded`, `excludeReason` (`user` when the user set the figure aside, else the miner's reason: `repeated|duplicate|blank|decorative|small`), `updatedAt`, `table` (a table picture rebuilt as a table when a check confirmed every cell - its rows, header first, as the book prints them; `[]` for every other figure and for a table printed as its picture), `altText`/`altState` (its text alternative in the book and `none|drafted|confirmed`, issue #459). Excluded figures are never offered to the writer.

A run stages each source's figures next to it as the engine's sidecar (`kb/<sourceId>/.figures/figures.json` plus the kept figures' images, user captions and exclusions applied, with the source's `ownWork`); the engine uses it while its `sha256` matches the file and mines sources without one itself.

#### `GET /api/v1/projects/{projectId}/sources/{sourceId}/figures`

Every figure of the source, excluded ones included, in reading order. Returns `SourceFigure[]`.

Status codes: `200`; `404` if the project or source doesn't exist.

#### `PATCH /api/v1/projects/{projectId}/sources/{sourceId}/figures/{figureId}`

Body: `caption` (at most 2000 characters; blank or `null` restores the source's own) and/or `excluded` (`null` leaves it unchanged). Returns the `SourceFigure`.

Status codes: `200`; `404`; `422`.

#### `GET /api/v1/projects/{projectId}/figures`

Query: `q` (optional; every word must occur, case-insensitively, in the caption, label or description), `limit`/`offset`. The project's kept figures across all its sources. Returns `Page<SourceFigure>`.

Status codes: `200`; `404` if the project doesn't exist.

#### `GET /api/v1/projects/{projectId}/figures/{key}/image`

Query: `size` (`full`, default, or `thumb`: a JPEG at most 320 px on its long edge). Streams the image with its content type (`image/png` or `image/jpeg`), `X-Content-Type-Options: nosniff` and `Cache-Control: private, max-age=3600`. Excluded figures are served too.

Status codes: `200`; `404` if the project or figure doesn't exist (or its source was removed); `422` for a malformed key.

Source: `api/application/figures.py:FigureService`, `api/application/figure_job.py:FiguresJob`, `api/presentation/routers/figures.py`

## Outline

Outline nodes, mounted under `/api/v1/projects/{projectId}/outline`. The **flat** shape (`parentId` + `orderIndex`) is canonical; `?format=tree` (nested `children`) is a rendering convenience derived from it on every read. `level`, `sectionNumber`, and `cliKey` are always server-derived from the current tree shape (`api/domain/outline.py:assign_positions`) — never client-supplied. Deletes are soft (`deletedAt` set on the whole subtree via `delete_subtree`); reads only ever see live rows.

`OutlineNode` fields: `id`, `parentId`, `orderIndex`, `cliKey` (nullable — set once a run's CLI graph is imported back), `title`, `summary`, `level`, `sectionNumber`, `status` (`not_started|drafting|review_ready|compiled`), `targetPages`, `wordBudget` (`= 350 × targetPages` when not explicit), `actualWords` (word count of `contentMarkdown`, recomputed server-side whenever it changes), `equationDensityLevel` (1–5), `mathLevel` (`introductory|rigorous|formal_proof|applied`), `subPrompt`, `contentMarkdown`/`contentLatex`, `ragCitations` (read-only, written by the graph import with the engine's citation resolver: one `{id, sourceDoc, sectionSnippet, pageNumber, relevanceScore}` per distinct key the text cites — `id` is the key as written, `pageNumber` an integer or null, `relevanceScore` null), `reviewerScore`/`reviewerNotes`, `contentLocked` (issue #113 — keep this leaf's `contentMarkdown` as-is across full runs while still feeding it into the cross-section context; only a leaf with non-blank content can be locked), `sourceScope` (`inherit|all|selected`, issue #138 — which project sources this node's sections retrieve from; `inherit` uses the nearest ancestor's scope, i.e. all sources at the top level), `sourceIds` (non-empty only when `sourceScope` is `selected`), timestamps.

#### `GET /api/v1/projects/{projectId}/outline`

Query: `format` (`flat` default | `tree`), `limit` (default 1000, max 5000 — a whole outline is read/edited as one unit, unlike files/projects there's no natural page size), `offset` (default 0). Returns `Page<OutlineNode>` or `Page<OutlineNodeTree>`. The flat items are in the book's order (pre-order: 1, 1.1, 1.1.1, 1.2, 2 - siblings by `orderIndex`, orphaned subtrees last; issue #410), so a page cuts the book where it reads; so are the flat lists `PUT /outline`, budget fitting and unlocking return.

Issue #445, for clients that poll an outline they hold: `fields=head` (flat only) returns `Page<OutlineNodeHead>`, each row without its heavy fields (`subPrompt`, `contentMarkdown`, `contentLatex`, `ragCitations`, `reviewerNotes`, `reviewSummary`) and with `rev`, a digest of exactly those fields (every `OutlineNode` carries the same `rev`). A head list carries `ETag: "h…"` naming its whole content (badges included) and `Cache-Control: private, no-cache`; `If-None-Match` with it answers an empty `304` while nothing in it changed. `ids` (flat only, repeatable, at most 200) returns just those full rows, in the book's order and with their positions in the whole outline (`total` stays the whole outline's). `fields=head` or `ids` with `format=tree` is `422 outline_format`. The app's studio refreshes its outline this way: a 300-page book's head list is ~100 kB (the full list ~1.3 MB), an unchanged one 0 bytes, and a changed section is fetched alone.

Status codes: `200`; `304` (head lists only); `404` if the project doesn't exist. A full list carries `ETag: "<outlineVersion>"`: the outline's structural version, bumped by every insert, delete, move and replace (not by renames or other field edits). `POST`, `PATCH` and `DELETE` on a node return it too (read back after the write), so a client can undo its own last edit with `PUT` + `If-Match` and get `412` if anyone changed the structure since (issue #185).

#### `PUT /api/v1/projects/{projectId}/outline`

Makes the body (`OutlineTreeReplaceNode[]`, nested, pre-order) the whole outline in one transaction (issue #185):

- A node with `id` of a node of this project - live, or soft-deleted (how a client undoes a delete) - is **kept**: written in place (revived if deleted) with its position and the fields the entry sends (`title`, `summary`, `targetPages`, `subPrompt`, `mathLevel`, `equationDensityLevel`); its content, comments, locks, source scope and review state stay. A field the entry leaves out keeps its value.
- A node without `id` is new.
- Every live node not in the body is soft-deleted, with its comments stranded until it is revived.
- Page budgets the body does not state (a new node without `targetPages`, or `targetPages: null`) are filled from `totalPagesBudget` by `engine.outline.distribute`: what the stated budgets leave is shared by leaf count, a parent whose children all have a budget gets their sum. Stated budgets are never changed.

Enforces `project.maxOutlineLevels` and at most 2,000 nodes. Optional `If-Match: <ETag from GET>` makes the write conditional on the structure (renames and other field edits do not change the version, so a stale body can still overwrite a concurrent rename of a node it names). Returns the new flat `Page<OutlineNode>` (`limit=offset=` sized to the result, not paginated) and the new `ETag`.

Status codes: `200`; `404`; `409` if a run is active, or if a kept content-locked node would get children; `412` (`code: outline_changed`) if `If-Match` does not name the current version; `422` if the tree would exceed `maxOutlineLevels` or 2,000 nodes, or an `id` is unknown to this project or appears twice.

#### `POST /api/v1/projects/{projectId}/outline/parse`

Previews an import without writing anything (issue #185). Body: exactly one of `text` (pasted text, up to 200,000 characters) or `fileId` (an uploaded `File`: `.txt`, `.md`, `.markdown`, `.docx`, `.pdf`, `.pptx` or `.json`, up to `OUTLINE_IMPORT_MAX_MB`, default 20; parsed by `python -m engine.outline` in a child process limited to `OUTLINE_IMPORT_MEMORY_MB` (default 1536) and `OUTLINE_IMPORT_TIMEOUT_S` (default 60)). The engine (`engine/outline/parse.py`) reads headings, numbered/keyword/bulleted/indented lists, schedule tables (DOCX), font-size headings and indentation (PDF), slide titles (PPTX) or `book_structure.json`/nested `children` (JSON); prose under an item becomes its `summary`, `(12 pages)`-style hints its `targetPages`, reading lists are skipped. The result is diffed against the current outline (`engine/outline/merge.py`).

Returns `OutlineDraft`: `nodes: OutlineDraftNode[]` (`id` (null for a new node), `title`, `summary`, `targetPages` (null = unstated), `state` (`added|matched|removed`), `renamedFrom`, `moved`, `children`) - a `removed` node is a current node nothing matched, placed where it was - and `warnings` (`depth_clamped`: levels below `maxOutlineLevels` folded into their parent's summary; `truncated`: cut at 1,000 nodes; `empty`). The response's `ETag` is the version of the outline the draft was diffed against - send it as `If-Match` when applying the draft. Commit a draft with `PUT /outline`, sending `id` for `matched` nodes and leaving `removed` ones out (or in, to keep them).

Status codes: `200`; `404` if the project or file doesn't exist; `413` (`outline_file_too_large`); `415` (`unsupported_outline_file`); `422` if both or neither input is sent, or the file cannot be read in time and memory (`unreadable_outline_file`).

#### `POST /api/v1/projects/{projectId}/outline/proposals`

Queues an outline proposal (issue #185): a `Run` of kind `plan`, the engine's `--plan-only`. Body (`OutlineProposalRequest`, all optional): `nodeId` (propose only this node's sections; without it the whole outline - chapters, then each chapter's sections), `hint` (up to 20,000 characters: the author's draft or syllabus to build on; a whole-outline proposal builds on the current outline when there is none), `instruction` (up to 500 characters). The planner reads the spec (topic, readers, language, budget), the hint, each source's own heading map and passages retrieved for the topic, then plans each chapter's sections from passages retrieved for that chapter; with no sources it plans from the topic alone. A proposal never writes the outline. It replaces the project's unfinished proposal (cancelled), is claimed before other queued work, and does not block outline edits while it runs. Cancel it with `POST /runs/{runId}/cancel`.

Status codes: `202` (the `Run`); `404` if the project or `nodeId` doesn't exist; `409` while a `full`/`regenerate_section`/`export` run of the project is queued or running, or `llm_key_required` under the per-user key policy.

#### `GET /api/v1/projects/{projectId}/outline/proposals/{runId}`

The proposal so far (`OutlineProposal`): `status` (the run's), `error`, and `nodes` - the proposed outline as `OutlineDraftNode`s diffed against the current outline exactly like `POST .../outline/parse` (chapters appear first, each chapter's sections as they are planned; empty until the first chapters land). `ETag` is the outline version it was diffed against: apply it with `PUT /outline` + `If-Match`. Poll while `status` is `queued`/`running`.

Status codes: `200`; `404` if the project or run doesn't exist, or the run is not a proposal of this project.

#### `POST /api/v1/projects/{projectId}/outline/fit-budget`

Rescales every node's `targetPages` (and `wordBudget`) so the top level adds up to `totalPagesBudget` and each node's children to the node, keeping proportions (`engine.outline.fit`), in tenths of a page. The explicit "fit to budget" action: nothing rescales budgets on its own, so an outline created node by node (one page each) stays as it is until this is called. Not a structural write (allowed during a run, no `ETag` change). Returns the whole flat outline like `PUT`.

Status codes: `200`; `404`.

#### `POST /api/v1/projects/{projectId}/outline`

Creates one node. Body: `id` (optional, a client-minted UUID for an optimistic row; `409` if any node, live or deleted, has it), `parentId` (nullable), `title`, `orderIndex` (nullable — appended after existing siblings when omitted), `summary`, `targetPages`, `subPrompt`, `mathLevel` (default `rigorous`), `equationDensityLevel` (defaults to the project's `equationFrequencyLevel`).

Status codes: `201`; `404` if the project or `parentId` doesn't exist; `409` if `parentId` is a content-locked node (issue #113 — a lock only means something on a leaf; unlock it first); `422` if the new depth would exceed `maxOutlineLevels`.

#### `GET /api/v1/projects/{projectId}/outline/{nodeId}`

Status codes: `200`; `404` if the project or node doesn't exist.

#### `GET /api/v1/projects/{projectId}/outline/{nodeId}/citation-evidence`

What stands behind each citation the last run imported for the section (issue #367), read access (every member): `{citations: CitationEvidence[]}`, one per key of the node's `ragCitations` - its fields plus `excerpt` (the text the key names as the engine read it for the citation check: the writer's excerpt under that key, else the knowledge-base chunk with its neighbours or a page window; never a new search; empty for a key that names a whole source, or a section imported before the run recorded it) and `checks: [{span, at, verdict, excerpt}]`, one per citation of the key in the imported text: `span` is the block the citation stands in (the paragraph, the list item after its bullet, the line: the check judges a sentence with its neighbours) exactly as the text had it, `at` the marker's start in `span` in code points, `verdict` the check's `supported` / `partial` / `unsupported`, or null when it did not judge it (a line that is not prose, the check off or failed), `excerpt` the text this citation read when it differs from the key's (an over-long chunk's window depends on the sentence; empty: the key's). A `span` that is no longer a whole block of the current `contentMarkdown` means the block was edited since: the app shows its citations as not checked. Imported from the engine's `section_citations/<key>.json` with the section's text (`api/application/graph_import.py:_extract_citations`, stored on the node's `rag_citations` rows; up to 8,000 characters per excerpt, 20,000 per span - a longer or non-text one is left out, never cut -, 50 checks per key, 400,000 characters per section, beyond which citations keep their verdicts without excerpts); the outline and node responses never carry `excerpt`/`checks`. `404` for an unknown project or node. Source: `api/presentation/routers/outline.py:get_citation_evidence`.

#### `PATCH /api/v1/projects/{projectId}/outline/{nodeId}`

Partial update (`extra="forbid"` — `level`/`sectionNumber`/`cliKey`/`actualWords` are server-derived and rejected with `422` if sent, as is any other unknown key). Sending `parentId` and/or `orderIndex` re-parents/reorders the node (and re-sequences old and new sibling lists); moving a node into its own subtree, or to a depth that would exceed `maxOutlineLevels`, is rejected. `sourceScope`/`sourceIds` (issue #138): setting `sourceScope` to `inherit`/`all` clears `sourceIds`; `selected` requires at least one id of a live source of this project (duplicates are dropped, order kept); sending only `sourceIds` implies `selected`. Unlike structural edits, a scope change is allowed while a run is active — it takes effect on the next run, regenerate, or retry (`GenerationService` syncs current scopes into a reused `structure_graph.json`). The CLI receives them as `kb_scope`/`kb_sources` (`kb_sources` = source ids, i.e. the `kb/<sourceId>/` directories) in `book_structure.json`.

`contentLocked` (issue #113): `true` marks the leaf as content-locked — the next full run ships its `contentMarkdown` into the work dir (`out/locked_sections/<nodeId>.md`, referenced from `book_structure.json` as `content_locked`/`content_file`) and the CLI keeps it byte-for-byte instead of re-writing it, while still folding it into `context_memory.json`/`previous_sections` so later sections stop re-covering it; `graph_import` never overwrites a locked node's content on the way back. Setting it to `true` is rejected with `422` when `contentMarkdown` is blank and with `409` when the node has children (the CLI only writes section files for leaves); `null` leaves it unchanged. A `contentMarkdown` write that blanks a locked node clears the lock in the same write rather than failing a debounced autosave. Editing a locked node's text is allowed — the edited text is what the next run sees. Locking is allowed while a run is active (it applies from the next run, and a full run's import keeps a section locked by then); **lifting** a lock - `contentLocked: false`, a text write that blanks a locked node, or `unlock-all` - is refused with `409 run_active` while a full run is queued or running, since its import reads the lock when it finishes and would replace what was edited under it (issue #364). The lock is deliberately *not* part of the spec the regenerate drift check hashes, so toggling it never invalidates `--resume`/regenerate.

A `contentMarkdown` write also re-anchors the node's margin cards (see **Comments**) in the same transaction, and takes the node row lock first (`SELECT ... FOR UPDATE`, the same order `POST /suggestions/{id}/accept` uses), so a save cannot interleave with an accept.

**A PATCH without `expectedContentHash` is last-write-wins**: it overwrites whatever text is stored, including text an accepted suggestion or a run just wrote. Clients must send `expectedContentHash` on every autosave of `contentMarkdown` and on every accept. `contentMarkdown: null` is `422` (send `""` to clear a section).

`editSession` (optional, 1-64 characters, issue #364): the editor instance making a `contentMarkdown` write; its saves fold into one history entry per editing session (see `GET .../versions`).

`expectedContentHash` (optional, 64 lowercase hex characters, else `422`): the `contentHash` of the text the edit was based on. When `contentMarkdown` is being written and the stored text hashes differently the write is refused with `409` `code: "content_conflict"` and the problem body carries `currentContentHash`; nothing is written. Checked whenever `contentMarkdown` is part of the request, even if the new text is identical; ignored otherwise. A LaTeX-only section's `contentLatex` write is checked the same way against the sha256 of the stored `contentLatex` (issue #364) - note that `contentHash` in responses is always of `contentMarkdown`, so a client hashes the LaTeX it loaded itself (or takes `contentHash` from `POST .../compare`, which hashes the stored text it compares). Clients should flush their autosave, then save with the hash they last received, and on `content_conflict` show the author what differs (`POST .../compare`) before anything is saved over the other version.

A text write that **changes** the text is also refused while a run is about to replace it (issue #364; the same rules as `POST /suggestions/{id}/accept`): `409 node_generating` while a regenerate run writes the section (`status: drafting`, or a queued/running `regenerate_section` run targets it), and `409 run_active` while a full run is queued or running and the section is not content-locked (the run's import replaces every unlocked leaf, so the edit would be lost; a `contentLocked: true` in the same request, or a lock set before, lets it through). A write that leaves the text as it is passes.

`contentHash` (issue #182): every **single-node** response (`GET .../outline/{nodeId}`, `PATCH`, and the `node` of `POST /suggestions/{id}/accept`) carries `contentHash`, the sha256 hex of the UTF-8 `contentMarkdown` - the same hashing as a suggestion's `baseContentHash`. It is computed on demand (not stored) and is `null` in lists, trees, create/replace/unlock responses, so a list costs no hash per node.

Status codes: `200`; `404` if the project/node/new-parent doesn't exist; `409` if `contentLocked: true` targets a node with children, or if `parentId` moves the node under a content-locked node, and `content_conflict`/`node_generating`/`run_active` on a text write as above; `422` on the validation cases above.

#### `GET /api/v1/projects/{projectId}/outline/{nodeId}/versions`

The section's history, newest first (issue #364; `api/application/section_history.py`). `200` `{"items": [SectionVersion]}`, texts left out. Each entry: `id` (a uuid string for a recorded version; `<roundId>.before` / `<roundId>.after` for a text inside a run's review), `kind`, `authorId`/`authorName` (who wrote it - for a run's texts, who started the run; `null` when unknown), `runId`, `round` (for `review`), `restoredFrom` (the entry a restore took its text from), `createdAt`, `updatedAt` (moves while one editing session's autosaves are folded in), `words`, `contentHash` (sha256 of the text), `current` (the newest entry whose text is the section's text now). Kinds:

- `run`: what a run's import wrote (after its review); `draft` and `review`: the run's text before its review and after each kept revision round, taken from the stored revision rounds (`node_review_rounds`, issue #310) rather than copied, listed just before the run's own entry;
- `edit`: a person's saves - one entry per editing session: a save is folded into the latest entry when that is an `edit` by the same person from the same editor instance (`editSession` on the `PATCH`; two tabs are two instances, and a save without one is never folded), its last save was under 10 minutes ago and it started under an hour ago;
- `suggestion`: an accepted suggestion (by whoever accepted it); `restore`: a restore;
- `earlier`: the text a section had before its first recorded change (written once, when that text is first replaced, so nothing that was ever current is lost unless `SECTION_HISTORY_KEEP` prunes it).

By default (`SECTION_HISTORY_KEEP=0`) everything is kept for the life of the section; a soft-deleted section keeps its history (an outline undo brings it back). With `SECTION_HISTORY_KEEP=N` each section keeps its `N` newest recorded versions (every kind above but `draft`/`review`, which belong to their run's version), the one holding its current text and its newest `run` version; older ones, with the replaced draft/review rounds of their runs, are deleted for good (`docs/OPERATIONS.md`). Only `contentMarkdown` is recorded: a LaTeX-only section (legacy runs) has none. Needs `read`, so reviewers and readers see it too. `404` unless a live node of the project.

#### `GET /api/v1/projects/{projectId}/outline/{nodeId}/versions/{versionId}`

One entry with its `contentMarkdown`. `404` for an unknown entry.

#### `POST /api/v1/projects/{projectId}/outline/{nodeId}/versions/{versionId}/restore`

Body `{"expectedContentHash": "<64 hex>"}` (required: a restore never replaces a text its author has not seen; `422` without it). Makes the entry's text the section's text again: an ordinary text write - the same `content_conflict`, `node_generating` and `run_active` refusals and content-lock rules as `PATCH` - recorded as a new `restore` entry (nothing in the history is removed). `200` with the `OutlineNode` (with `contentHash`). Needs `edit`.

#### `POST /api/v1/projects/{projectId}/outline/{nodeId}/compare`

What saving a text over the section would change (issue #364); writes nothing. Body `{"text": "..."}` (at most 2,000,000 characters). `200` `{"content", "contentHash", "hunks"}`: the stored text (`contentMarkdown`, or a LaTeX-only section's `contentLatex`), its sha256 hex, and the word-level edits that turn it into `text` (`engine.util.textdiff`, the suggestions' own diff: `content[start:end] == removed` in code points, replaced by `added`; `[]` when the texts are equal). Needs `read` (a reader or reviewer may compare too). The editor sends its unsaved draft after a `content_conflict` and offers *Keep mine* based on the `contentHash` it got here. `404` unless a live node of the project; `422` without `text`.

#### `POST /api/v1/projects/{projectId}/outline/unlock-all`

Clears `contentLocked` on every node of the project in one `UPDATE` (issue #113's "Unlock all", the way to get a clean-slate full run — a normal run always honours locks; there is no "ignore locks" run kind). Idempotent; content itself is untouched. Returns the whole flat outline as `Page<OutlineNode>` (sized to the result, like `PUT /outline`).

Status codes: `200`; `404` if the project doesn't exist; `409 run_active` while a full run is queued or running (issue #364, see `contentLocked` above).

#### `DELETE /api/v1/projects/{projectId}/outline/{nodeId}`

Soft-deletes the node and its entire subtree.

Status codes: `204`; `404`.

Source: `api/application/outline.py:OutlineService`, `api/application/outline_import.py`, `api/domain/outline.py`, `api/presentation/routers/outline.py`, `engine/outline/`

Every `OutlineNode` (flat, tree, single, create/update/replace responses) also carries two derived badge counts (issue #182), computed from `node_comments` with one grouped query per request: `openCommentCount` (root `comment` threads whose status is `open` or `orphaned`, i.e. not resolved) and `pendingSuggestionCount` (`suggestion` rows that are `running` or `pending`). Soft-deleted rows are never counted. Reviewer issues (`kind=review`) are in neither count; they have their own two (issue #310), from the same query: `openMajorIssueCount` and `openMinorIssueCount`, the node's own `review` roots that are `open` or `orphaned` (not dismissed), by `payload.severity` (the import folds every severity into `major`/`minor`). They count the node's own rows only: a parent's roll-up over its sections is the client's, which has the tree. The book-wide rest of the review is `GET /projects/{projectId}/review` (see **Reviewer issues**).

Every `OutlineNode` also carries `reviewSummary` (read-only, nullable): the section's latest reviewer verdict written by the graph import, `{okToKeep: bool, issueCount: int, suggestedEdits: string[], retrievalQueries: string[], runId: string|null, reviewedAt: ISO string, revisionRounds: int, raisedIssues: int, fixedIssues: int, textHash: string}` (`textHash`, since issue #310: sha256 of the text the run imported with this review - the same hash as `contentHash` - so a client can tell the author's later edits; `revisionRounds`, `raisedIssues`, `fixedIssues`, since issue #310, absent on older reviews: the revision rounds the section went through, the issues the first review raised plus the serious ones the rounds introduced - without a revision, the review's own issue count - and the verifier's `fixed` verdicts over all rounds (a round the engine undid counts in `revisionRounds` only, issue #319); see `GET .../review-rounds`); `null` = never reviewed. It is replaced wholesale by every new review of the node (it is a property of the latest review, with no card lifecycle) and is where the frontend reads the per-section verdict; the individual issues are `kind=review` cards.

## Comments

Margin cards of an outline node (issue #182): human comments and replies, reviewer issues (`kind=review`, see **Reviewer issues**) and AI suggestions (`kind=suggestion`, see **Revisions and suggestions**), all in table `node_comments` (soft delete via `deletedAt`, never exposed). Readable by every member of the project; writing needs `comment` (see **Authorization**). Rows of a soft-deleted node or project are never listed and their `/comments/{id}` routes 404. Replacing the outline (`PUT /outline`, or a run that generates one) soft-deletes the old nodes, so their comments are stranded along with their content.

`Comment`: `id`, `projectId`, `nodeId`, `kind` (`comment|suggestion|review`), `authorId` (nullable: copilot/reviewer), `authorName` (nullable, the author's current display name), `anchor` (nullable = the whole section), `status`, `threadId` (the root row's id; a root's own id), `parentId` (nullable; always the thread root's id), `bodyMarkdown`, `payload` (object; review/suggestion fields, `{}` for comments), `createdAt`, `updatedAt` (moves on any change), `editedAt` (nullable; set only by a body edit).

Statuses (a DB CHECK enforces the kind/status pairing): comment and review rows use `open | resolved | orphaned` (`orphaned` = the anchor's quote cannot be found any more; a resolved row stays `resolved`). Suggestion rows use `running` (job in flight, cancellable), `pending` (finished, awaiting accept/reject), `accepted`, `rejected`, `failed`, `cancelled`.

**Threads are flat.** A reply's `parentId` and `threadId` are both the root's id, even when it answers another reply. A reply stores no anchor or status of its own: responses show the root's `anchor` and `status`. Replying to a resolved thread reopens it (`open`, or `orphaned` if its anchor has null offsets). Replies are allowed under `comment` and `review` roots, `409` under a suggestion. Lists return whole threads (root plus all live replies, oldest first); the `kind`/`status` filters select **threads**: `kind` matches a thread whose root or any live row is of that kind (a copilot suggestion may sit inside the comment thread that prompted it), `status` then matches rows of that kind, or the root's own status when no `kind` is given. Lists are ordered by root `createdAt` (then id), with each thread's rows contiguous, oldest first.

`anchor` is a W3C text-quote selector over the node's `contentMarkdown`: `{quote, prefix, suffix, start, end}`. `start`/`end` are offsets in **Unicode code points** (Python `str` indices; not JS UTF-16 units), `end` exclusive, both `null` = orphaned; `prefix`/`suffix` are up to 32 code points of context (default `""`). Request validation (`422`): non-empty `quote`, `start`/`end` both set or both null, `end - start == len(quote)`, no extra keys. Responses are not re-validated with these rules (a stored anchor always serialises; a fuzzy re-anchor rewrites `quote` to the text actually matched). The server resolves every anchor with the engine's resolver (`engine/util/anchors.py`, ENGINE_REWRITE.md 4.9; `api/application/comment_anchors.py:resolve_anchor`): the client's offsets are a hint, kept only if the quote still sits there (and is unique or its `prefix`/`suffix` agree), else an exact match, a whitespace-/NFC-normalised match, or a bounded fuzzy match near the stored offset is used; anything ambiguous is orphaned (`start`/`end` stored `null`, status `orphaned`) - a false-positive match is worse than an orphan. A found anchor's `quote` is the text actually matched and `prefix`/`suffix` are refreshed from the content.

**Re-anchoring.** Whenever a node's `contentMarkdown` changes, one function (`api/application/reanchor.py:reanchor_node_cards`) re-resolves every live anchored card of that node against the new text, in the same transaction as the content write, with one query for the cards and one bulk write for the changed ones (the CPU work runs in a thread for big inputs). It is called from every content writer: the `PATCH .../outline/{nodeId}` content write, the graph import (`_merge_cli_graph_into_outline`, `import_single_node`, i.e. full runs, resumes and regenerate runs), and `POST /suggestions/{id}/accept`. Cards covered: root `comment` and `review` rows with an anchor (any status), and `suggestion` rows that are `running` or `pending`. The anchor moves with the text; for comment and review rows the status follows (`open` <-> `orphaned`; a `resolved` row stays `resolved`, an `orphaned` one whose quote reappears is `open` again). A pending suggestion keeps its status whatever happens to its text (it is never rewritten or dropped); accepting it re-validates it against the current text.

Limits (`422`): `bodyMarkdown` 1-20 000 characters and non-blank, anchor `quote` 1-20 000 characters; NUL (`\u0000`) is rejected in `bodyMarkdown` and in the anchor's `quote`/`prefix`/`suffix`.

#### `GET /api/v1/comments/{commentId}`

One live card with its full payload (a suggestion's `originalMarkdown`/`replacementMarkdown` included), as presented in lists (a reply shows its root's anchor/status). `404` for an unknown, deleted or deleted-node card.

#### `GET /api/v1/projects/{projectId}/outline/{nodeId}/comments`

Query: `kind`, `status` (optional, select threads, see below). Returns the node's whole threads as `Page<Comment>`, not paged (`total` counts thread roots; `limit` echoes the number of rows returned). `404` for an unknown project or node.

#### `GET /api/v1/projects/{projectId}/comments`

Same for all live nodes of the project, used for the margin and badges. To keep it small a suggestion's payload here leaves out the heavy texts `originalMarkdown` and `replacementMarkdown` (everything else, hunks included, is there); `GET /comments/{id}` carries them, and so does the node list - except for finished suggestions (`accepted|rejected|failed|cancelled`), whose full texts are dropped there too (hunks, summary and the rest stay); `running`/`pending` ones keep everything in the node list. Query: `kind`, `status`, `limit` (default 1000, max 5000, like the outline list) and `offset`; they page the matching thread **roots**, `total` counts roots, and each returned root's replies come along.

#### `POST /api/v1/projects/{projectId}/outline/{nodeId}/comments`

Body: `bodyMarkdown` (required), `anchor` (optional), `parentId` (optional, makes it a reply to that row's thread). Creates a `kind=comment` row authored by the caller, `201` with the `Comment`. An `anchor` sent with a reply is ignored. `404` if `parentId` is not a live row of this node (or its thread was deleted meanwhile), `409` under a suggestion.

#### `PATCH /api/v1/comments/{commentId}`

Body: `bodyMarkdown`. Author only (`403` otherwise, also for suggestion/review rows); sets `editedAt`; returns the `Comment`.

#### `DELETE /api/v1/comments/{commentId}`

Soft delete, `204`. Author only (`403`); rows with no author (reviewer cards) can be dismissed by a member with `dismissReview` (`403 role_forbidden` otherwise). Deleting a `running` suggestion also stops its job (the owning process notices within a second). Deleting a thread root soft-deletes the whole thread (including other users' replies); deleting a reply only that reply.

#### `POST /api/v1/comments/{commentId}/resolve`

Body (optional): `{"resolved": true|false}`, default `true`. `true` sets the thread root's status to `resolved`; `false` reopens it (`open`, or `orphaned` if its anchor is unresolved). A comment thread needs `resolve`, or `resolveOwn` when the caller started it; a reviewer card needs `dismissReview` - resolving it is how it is dismissed (a review row has no author; a dismissed issue is not re-created by a later import). `403 role_forbidden` otherwise. `409` for a reply and for a suggestion row.

Outline badges: `openCommentCount` counts root `comment` rows that are `open` or `orphaned`; `pendingSuggestionCount` counts `suggestion` rows (root or not) that are `running` or `pending`.

Source: `api/application/comments.py:CommentService`, `api/application/reanchor.py`, `api/infrastructure/db/comment_repository.py`, `api/presentation/routers/comments.py`

### Reviewer issues (`kind=review`)

The graph import (`api/application/review_import.py`, called from `graph_import.py` for every imported leaf: full runs, resumes, regenerate runs, `outline: generate` runs) turns each issue of the engine's `section_reviews/<key>_revised.json` (else `<key>.json`) into one `kind=review` row: `authorId`/`authorName` null, `threadId = id`, `bodyMarkdown` = the issue's `description`, status `open` (`orphaned` if its quote cannot be found), `anchor` = the issue's `quote` resolved against the imported `contentMarkdown` (the engine's offsets are used when they still index the quote, else the quote is re-resolved tolerantly with `engine.util.anchors.resolve_quote`; `null` for a whole-section issue). `payload`:

| key | meaning |
|---|---|
| `issueKey` | stable identity, `sha256(type, quote, description)[:32]` |
| `type` | the reviewer's issue type (`coverage`, `terminology`, `consistency:term`, ...) |
| `severity` | `"major"` or `"minor"` (the engine's alias table; `critical` and its aliases fold into `major`) |
| `requiredFix` | what to change |
| `replaceFrom`, `replaceTo` | optional literal replacement inside the quote (`""` when none) |
| `quote` | the matched quote (`""` = whole section) |
| `okToKeep` | the section review's own verdict (the same on every issue of the section) |
| `source` | `"reviewer"` (the LLM reviewer), `"consistency"` (type `consistency:*`, the cross-section pass) or `"citation"` (the engine's removed-unknown-citations note) |
| `runId` | the run that produced it (string or `null`) |
| `outdated` | `true` only on a row a newer review no longer reports but a user had replied to (kept as resolved history) |
| `superseded` | `true` only on a soft-deleted row a newer review replaced (never returned by the API) |

The section verdict (`okToKeep`, `suggestedEdits`, `retrievalQueries`) is **not** a card: it is `OutlineNode.reviewSummary` (see **Outline**). `reviewerNotes` is still filled as before, but the web UI no longer reads it (the Review tab is gone; the cards and `reviewSummary` replace it).

**Idempotency.** Importing the same run again, a later run, a regenerate of one node and a resume never duplicate cards: issues are matched to the node's existing rows by `issueKey`. A known issue keeps its row with replies and state (only the anchor, payload and open/orphaned state are refreshed; `resolved` stays `resolved`); a new issue becomes a new row; an issue a user resolved or deleted does not come back, nor does a reworded one a person dismissed (issue #434: Dismiss, or accepting a copilot suggestion that changed nothing, marks the review row `payload.dismissed`, kept through later refreshes; an LLM reviewer's or consistency issue of the same `type` on the same quoted text, no more severe, is absorbed by one such row - or by a row the user deleted - unless an undismissed live row holds that place; whole-section issues, citation-check verdicts and rows resolved by a fix match by key only); a row whose issue the new review no longer reports is soft-deleted (`superseded`) if it is open and untouched, kept `resolved` + `outdated` if it has replies, and left alone if it is resolved. A review file without issues clears the open untouched rows; a node without a review file keeps its cards. Replacing the outline (`PUT /outline`, `outline: generate` run) strands the old cards with the old nodes as before. Review rows are not counted in `openCommentCount`.

#### `GET /api/v1/projects/{projectId}/outline/{nodeId}/review-rounds`

What each revision round of the section did (issue #310), oldest first: `{rounds: [{round, runId, summary, before, after, hunks: [{start, end, removed, added}], issues: [...], newIssues: [...], kept}]}`. `kept` (issue #319) is false for a round the engine undid because it left the section worse: the section kept `before`, while `after`, `hunks`, the outcomes and `newIssues` show what the discarded revision did; each of its issues links to its card even when the attempt fixed it, and the section's `fixedIssues`/`raisedIssues` leave the round out. `before`/`after` are the section's text before and after the round as the engine produced it; `hunks` are the word-level edits `before` -> `after` (code-point offsets into `before`, `engine.util.textdiff`, like a suggestion's). Each issue is one the round answered, numbered as the verifier saw it: `{number, type, severity, description, requiredFix, quote, start, end, outcome, note, openStart, openEnd, commentId, commentStatus}` - `start`/`end` locate its quote in `before` (null: whole section, or not found), `outcome` is the verifier's verdict (`fixed`, `open`, `unchecked` = no verdict, kept open, `citation_removed` = the round removed a citation the citation check found unsupported and kept the sentence uncited: not fixed, and not counted in `fixedIssues`, issue #363; `recited` / `rewritten` = A2b, the engine repaired the unsupported citation before the reviser - cited another excerpt of the project's sources the check found states the sentence, or rewrote the sentence to what its cited excerpt states - counted in `fixedIssues` even in an undone round, with `repair: {before, after, newKey}` (the sentence before and after, the key cited instead); a repair whose sentence the round's revision changed again is `open` with a note saying so; with repairs, the round's `before` is the repaired text), `note`/`openStart`/`openEnd` say what is still missing and where it still is in `after`, and `commentId`/`commentStatus` name the section's live review card for it (same type and description; for `citation_removed` the `unsupported_claim` card on the sentence, while its text is unchanged), null when there is none. `newIssues` are the serious problems the round introduced (`{type, severity, description, requiredFix, start, end}`, offsets into `after`). Imported from the engine's `section_revisions/<key>.json` with the section's review (table `node_review_rounds`): a run that reviews the section again replaces them (soft delete; none when it was not revised), a run that does not review it and the author's edits leave them alone. Empty for a section never revised or reviewed before this existed - a new run is the only way an existing book gets rounds. 404 for an unknown node. Source: `api/application/review_rounds.py`.

#### `GET /api/v1/projects/{projectId}/review`

The book-wide review overview (issue #310), only what the outline does not carry (per-node counts by severity, pages, tree and `reviewSummary` are the outline's): `{sections: [{nodeId, firstIssue: {commentId, type, severity, description}}], types: [{type, major, minor}]}`. `sections` has one entry per live node with open (`open`/`orphaned`) review issues, in no particular order; `firstIssue` is the one a reader meets first - majors before minors, then the margin's order (whole-section and orphaned issues, then by the stored anchor's position, then oldest) - with its `type` as imported and its `description` whitespace-collapsed and cut to 280 characters. `types` counts the open issues of the project per type family (lower case, the part before `:`, so `consistency:term` counts as `consistency`; a blank type is `other`), most frequent first, then most majors, then by name. `citations` (issue #386, A3b): `{checked, partial, flagged, unchecked, unsupportedClaims}` - the book's citation clusters by the status their chips show (the automatic citation check's verdicts: passed, found partial support, flagged, not auto-checked), read with the engine's `find_citations` and `merge_adjacent` (code skipped, adjacent markers one cluster; `\cite` and `\footnote{Source: ...}` included) in the engine's blocks: a stored verdict counts only while the block it judged stands unchanged in the section's current text; a cluster of several keys is flagged when one is, passed when one passes and all were judged, partly supported when all were judged and none passed. The editor's chips follow the same rule; one fixture (`app/src/features/editor/__fixtures__/citation-counts.json`) is run by both `tests/api/test_citation_counts.py` and the app's `citation-counts.test.ts`. Legacy `[@key]` markers show a not-auto-checked chip but are not counted (the engine never reads them). Parent nodes are not counted. `unsupportedClaims` counts the open `unsupported_claim` review cards. Reads only the nodes' id, parent, Markdown and evidence. Never a person's verification. 404 for an unknown project. Source: `api/application/review_overview.py`.

### Revisions and suggestions

The copilot (issue #182 phase 4). A *revision* asks the model to rewrite a section or a selected range; it is a `kind=suggestion` card: `running` while the job works, then `pending` (a diff awaiting accept/reject) or `failed`/`cancelled`; accepting writes the node's text (`accepted`), rejecting keeps it (`rejected`). It runs **in the API process** through `engine.revise` (one shared `ReviseClientPool`), needs no run and no work directory, and works on a project that never had one. The model is the project's `llmModel`, the endpoint the deployment's (`AUTOGENBOOK_LLM_BASE_URL`/`OPENROUTER_BASE_URL`), the key the caller's own LLM key when stored (policy `required` makes it mandatory, `409 llm_key_required`) else the deployment key - the same resolution runs use, including the environment's `AUTOGENBOOK_LLM_REASONING_EFFORT`, with an interactive timeout (90 s per request, one retry). Retrieval uses the knowledge base index of the project's most recent succeeded full/regenerate run (export runs are skipped), unless the saved index file is larger than `REVISION_MAX_KB_BYTES` (256 MB; the API pod is small): then the revision runs without retrieval and its `payload.warnings` says `sources too large to search during a revision`. The index is that of (`<workDir>/out/.kb_cache`, work dir from the database and required to lie under `RUNS_DIR`), restricted to the node's effective source scope; with no such run the model works from the section alone.

#### `POST /api/v1/projects/{projectId}/outline/{nodeId}/revisions`

Body (`extra="forbid"`):

```json
{
  "verb": "revise",                // "revise" (default) | "proofread" | "rewrite"
  "scope": "section",              // "section" (default) | "range"
  "anchor": { "quote": "...", "prefix": "", "suffix": "", "start": 12, "end": 40 },  // scope "range"; optional with threadId
  "instruction": "Add a short proof.",   // free text, <= REVISION_MAX_INSTRUCTION_CHARS (4000)
  "params": { "moreProofs": false, "moreExamples": false, "moreRigorous": false,
              "shorter": false, "longer": false, "citeSources": false,
              "fixIssueIds": [], "addressCommentIds": [] },   // <= 25 ids each
  "threadId": null                 // create the suggestion inside this comment/review thread
}
```

`202` with a discriminated body:

* `verb: "revise"` -> `{"kind": "suggestion", "suggestion": <Comment>}` - the new card, `status: "running"`, `authorId` = the caller, `anchor` = the resolved range (`null` for section scope), `threadId`/`parentId` = the thread root's id when `threadId` was given (else its own id / `null`), `payload` = the request echo (below).
* `verb: "proofread"` (issue #200) -> `{"kind": "suggestion", "suggestion": <Comment>}` like `revise`, with `payload.verb: "proofread"`: the section (or the range) is proofread in-process by `engine.proofread` - the deterministic typography (`engine.polish.typography`) plus the copy-editor's validated minimal edits (`AUTOGENBOOK_PROOFREAD_MODEL`, else the project's model). No instruction, params or `threadId` (`422`); no section length limit (the text is read in chunks); no retrieval. It counts against `PROOFREAD_MAX_SECTIONS` (`429 too_many_proofreads`), not `REVISION_MAX_PER_USER`. `hunkIndexes` work for a range proofread too (its hunks are single corrections over the whole section). Each hunk of the pending payload carries `kind`: `typography`, `grammar`, `spelling`, `punctuation`, `wording` or `terminology`. A pending proofread with no hunks found nothing to correct. Accept/reject/cancel work as for any suggestion; its job limit is `PROOFREAD_TIMEOUT_S` (900 s) and at most `PROOFREAD_CONCURRENCY` (2) proofreads of one API process talk to the model at once.
* `verb: "rewrite"` -> `{"kind": "run", "runId": "...", "run": <Run>}`: Rewrite stays on the regenerate run - the call is `RunService.regenerate_node` with the instruction as `promptModifier`, with exactly that endpoint's `404`/`409` reasons (no previous run, content-locked node, regenerate already queued, ...). `REVISION_MAX_INSTRUCTION_CHARS` applies to it as well. Only `instruction` is allowed with it (`422` for a `range` scope, an anchor, any param or a `threadId`).

Validation (`422` unless noted): `shorter` and `longer` together; nothing to do (no instruction, no param, no `threadId`); instruction too long; `fixIssueIds` must be `kind=review` roots and `addressCommentIds` `kind=comment` roots **of this node**, `threadId` a comment/review root of this node (the thread's text is passed to the model as a comment to address, a review thread as an issue to fix, and the thread is settled on accept); a `range` needs an anchor (the request's or the thread's); an anchor with `scope: "section"`. `409` with `code`: `section_too_large` (scope `section` on a body longer than `REVISION_MAX_SECTION_CHARS`, 60 000 - the message suggests selecting a passage; range scope is still allowed), `section_empty` (nothing to revise), `node_generating` (a run is generating the node), `anchor_orphaned` (the range no longer matches the section at the stored/exact/whitespace level - select it again), `revision_in_progress` (a revision of this node is already running; also what the loser of two simultaneous starts gets), `llm_key_required`, `llm_not_configured` (no key for an OpenRouter endpoint). `429 too_many_revisions`: the caller already has `REVISION_MAX_PER_USER` (3) revisions running (admission is serialised per user, so simultaneous starts cannot exceed it). `404` unknown project/node.

**Suggestion payload** (`Comment.payload` of a `kind=suggestion` row; keys are camelCase):

| key | when | meaning |
|---|---|---|
| `verb`, `scope`, `instruction`, `params` | always | the request echo (`params` exactly as sent plus the defaults, ids as strings) - "try again" is a new POST with the same values |
| `threadId` | always | the thread root's id or `null` |
| `baseContentHash` | always | sha256 hex of the node's `contentMarkdown` the job started from |
| `model`, `startedAt` | always | model id; ISO time |
| `originalMarkdown`, `replacementMarkdown` | `pending`/`accepted`/`rejected` | the section body the job saw and the full new body (heavy: not in the project-wide list) |
| `hunks` | same | `[{start, end, removed, added}]`: offsets (Unicode code points) into `originalMarkdown`, `original[start:end] == removed`; applying them reproduces `replacementMarkdown` |
| `anchor` | same | the range as resolved in `originalMarkdown` (`null` for section scope) |
| `summary`, `changesMade[]`, `warnings[]`, `droppedCitations[]` | same | what the model says it did; engine warnings; citation keys it invented and the engine removed |
| `usage` | `pending`, `failed`, `cancelled` | LLM usage totals (tokens, cost when known); kept on failures; recorded here only (runs account cost on the run row, there is no project-level ledger) |
| `finishedAt` | terminal | ISO time |
| `error` | `failed` | `{code, message}`, see below |
| `acceptedAt`, `acceptedBy`, `appliedHunks` | `accepted` | `appliedHunks` is the list of hunk indexes applied, or `null` for all |
| `rejectedAt`, `rejectedBy` / `cancelledBy` | `rejected` / `cancelled` | |

`bodyMarkdown` of a pending suggestion is the model's summary (empty while running and on failure). `error.code` / problem `code` additions in this round: `content_conflict` (PATCH node, accept; carries `currentContentHash`), `section_too_large` (start). `error.code`: `llm_model_unavailable` (the endpoint does not offer the model - retired, renamed or not available to the key; `message` names the model and points to the project settings; issue #431), `llm_auth` (provider rejected the key), `llm_rate_limited`, `llm_timeout`, `llm_error` (any other provider failure), `llm_config`, `unusable_output` (the model's answer did not parse, even after a repair), `anchor_orphaned`, `revision_failed` (the engine refused the answer, e.g. it echoed the surrounding text; `message` explains), `invalid_request`, `timeout` (the job exceeded `REVISION_TIMEOUT_S`), `interrupted` (the API process died or restarted), `internal`. Messages are fixed user-facing texts - provider error text, URLs and keys never reach them; the provider's error type/code and its scrubbed message are logged at warning level with the request id of the `POST` that started the revision.

#### `GET /api/v1/suggestions/{suggestionId}/events/stream`

Server-Sent Events of a revision; same conventions as the run stream: `id` is the event's `seq` (resume with `Last-Event-ID`), keep-alive pings every 15 s, the stream ends by itself after the terminal event, `404` before opening for an unknown/deleted/non-suggestion id. It only reads the database, so it works on any API replica and survives reconnects (progress events are persisted). Events:

* `event: progress`, `data: {seq, ts, stage, level, message, payload}`: the engine's stages `retrieve` (`payload.phase` `start`/`done`), `revise` (`start`, `model`, `done`, plus warnings such as throttling), `diff` (`start`/`done`, `payload.hunks`).
* exactly one terminal event, then the stream closes: `done` (the suggestion left `running`: `pending`, or already `accepted`/`rejected`), `failed` or `cancelled`; `data: {status, suggestion: <Comment, full payload>}`; its `id` is the last progress `seq` + 1.

#### `POST /api/v1/suggestions/{suggestionId}/accept`

Optional body `{"hunkIndexes": [0, 2], "expectedContentHash": "<64 hex>"}`. `hunkIndexes` (section scope only) applies just those hunks and must be unique, in range and non-empty (`422` otherwise); a partial accept does **not** settle the addressed threads/issues - only an accept of all hunks does. `expectedContentHash` is the `contentHash` of the section text the client shows (flush autosave first): `409 content_conflict` (with `currentContentHash`) if the stored text differs. `200` `{"suggestion": <Comment, accepted>, "node": <OutlineNode>}`. Only a `pending` suggestion (`409 not_pending`; the suggestion is re-read under the node lock, so the loser of two simultaneous accepts gets `not_pending`). One transaction, with the node row locked: the node's `contentMarkdown` is written (`actualWords` updated, and - like a content `PATCH` - a locked node whose text becomes blank is unlocked), the suggestion becomes `accepted`, the thread it lives in, the review rows in `fixIssueIds` and the comment threads in `addressCommentIds` become `resolved`, and the node's other cards are re-anchored. If the text changed since `baseContentHash` the suggestion is applied to the *current* text or refused, never merged blindly (`api/application/revision_apply.py`): a **range** suggestion re-resolves its anchor (which only follows text that is still unchanged: re-anchoring never fuzzily follows an edit of a suggestion's range, it orphans the anchor instead) and splices the new range text there if it is found at the stored/exact/whitespace level, **is demonstrably the selected copy** (the anchor's stored context agrees at that place, or the quote was unique when the suggestion was made - `payload.anchorUnique` - and still occurs exactly once; another copy of a repeated quote never qualifies), **and** the text now at the range is *exactly* the range text the model was given, with unchanged word characters just outside it - an edit inside the range, a paragraph break in it, or an edit glued to its boundary is the user's work and gives `stale`; a **section** suggestion needs every selected hunk's window (32 characters of original context, the `removed` text, 32 characters of context; for a pure insertion the seam between the two contexts) to occur **exactly once** in the current text, and the places not to overlap - no nearest-offset guessing, so repetitive text (identical list rows) is `stale`. Otherwise `409 stale` (nothing changes; the user asks again). Other `409` codes: `node_generating` (a regenerate run owns the node), `run_active` (a full run is queued/running and would overwrite an unlocked node), `invalid_suggestion`. A `contentLocked` node is accepted like a content `PATCH` is allowed (the lock protects against runs). `422` for `hunkIndexes` that are empty or sent for a range suggestion. `404` unless a live suggestion.

A suggestion **without hunks** (the copilot found nothing to change, issue #434) is accepted without touching the section: no content write, no section version (so neither the history nor the provenance record counts it as accepted wording), no re-anchoring, and none of `expectedContentHash`, `stale`, `node_generating` or `run_active` applies. What it settles (the review rows in `fixIssueIds`, the threads in `addressCommentIds`) becomes `resolved` - a dismissed review issue - and gets the copilot's explanation (the suggestion's `bodyMarkdown`) as a reply: `kind=comment`, `authorId: null`, `payload: {suggestionId, acceptedBy}`; the thread the suggestion itself lives in gets none (the suggestion shows there already). A settled review row is also marked `payload.dismissed`. The reply is a record of the dismissal: nobody edits it, and only the thread's deletion removes it. A suggestion counts as changing nothing only when `hunks` is empty **and** `replacementMarkdown` equals `originalMarkdown`.

#### `POST /api/v1/suggestions/{suggestionId}/reject`

`pending` -> `rejected`, `200` with the `Comment`; `409 not_pending` otherwise.

#### `POST /api/v1/suggestions/{suggestionId}/cancel`

`running` -> `cancelled`, `200` with the `Comment`. Author only (`403`), idempotent for a `cancelled` one, `409 not_running` for the other states and when the job recorded its result first (a finished result wins the race). Works from any replica (below).

**Pending suggestions and text that moved.** Cards follow the text: the anchor of a `running`/`pending` suggestion is re-anchored together with the other cards - but only when its quote is found unchanged (stored/exact/whitespace); otherwise its anchor is orphaned (`start`/`end` null, quote kept) - the status is never touched, and nothing is rewritten. The consequences are decided at accept time (above). There is no automatic "stale" flag; `baseContentHash` is there for clients that want one.

**Jobs, replicas and restarts.** A job is an asyncio task in one API process (its owner); everything other replicas need is in the database. State changes are compare-and-set on the suggestion row (`UPDATE ... WHERE status = <expected>`), so cancel, finish, accept, reject and crash recovery cannot clobber each other (the loser of a race gets a `409`/is a no-op). `revision_jobs` holds the owner id, a heartbeat (every `REVISION_HEARTBEAT_S`, 10 s; compared against the database clock) and a cancel flag; `revision_events` the progress events. The job row is deleted when the suggestion leaves `running`, its events are purged by the sweep `REVISION_EVENTS_KEEP_S` (5 min) after that - a reconnecting client of an old suggestion just gets the terminal event. Cancel on a replica that does not own the task flips the row; the owner polls its row every second, sees the status change (or a deleted row) and cancels its task; the owner itself stops at once and records the usage. At most one revision runs per node (unique partial index) and `REVISION_MAX_PER_USER` per user. Each job has an overall limit `REVISION_TIMEOUT_S` (300 s). On startup the process fails the `running` suggestions an earlier process of the same host left (`interrupted`); every replica also sweeps for `running` suggestions whose heartbeat is older than `REVISION_STALE_S` (45 s) and fails them the same way; on shutdown the jobs are cancelled and their suggestions become `interrupted`. Limits: a job dies with its process (the user retries), a process frozen for longer than `REVISION_STALE_S` gets its job failed although it might still finish (its late result is discarded), a job whose card, node or project is deleted stops within a second and its card ends `cancelled` (usage kept).

#### `POST /api/v1/projects/{projectId}/outline/{nodeId}/proofread`

No body. Proofreads a section, or every section under a chapter (issue #200): one `running` `proofread` suggestion (as with `verb: "proofread"` above, section scope) per section under the node - the node itself when it is a section - that has text, is not being generated and has no revision running; the others are skipped. `202` with `{"suggestions": [<Comment>, ...]}`, in outline order; follow each with `GET /suggestions/{id}/events/stream`. Its sections count against `PROOFREAD_MAX_SECTIONS` (20 per user, waiting or running; `429 too_many_proofreads` beyond), never against `REVISION_MAX_PER_USER`; the API process works through them `PROOFREAD_CONCURRENCY` at a time, and `PROOFREAD_TIMEOUT_S` starts once a section holds a slot (a `progress` event with `phase: "queued"` says it is waiting). A section a concurrent request claims meanwhile is skipped. For a single section the reason it cannot be proofread is the error: `409 section_empty`, `node_generating` or `revision_in_progress`; for a chapter `409 section_empty` when no section qualifies, `409 llm_key_required`/`llm_not_configured` as for revisions, `404` unknown project/node.

Source: `api/application/revisions.py` (`RevisionService`, `RevisionRunner`), `api/application/revision_apply.py`, `api/infrastructure/db/revision_repository.py`, `api/presentation/routers/revisions.py`

## Runs

Generation runs: driving the CLI as a subprocess, streaming its progress, and syncing its output back into outline nodes/files. `RunService` (API-side: create/list/get/cancel/export/regenerate/retry/events) is called from the routers below; `GenerationService` (worker-side, `api/worker/__main__.py`) is a separate process that actually claims queued runs and executes them — the two never run in the same process.

`Run` fields: `id`, `projectId`, `kind` (`full|regenerate_section|export|plan|citation_check|digest|alt_text` - `plan` is an outline proposal, issue #185; `citation_check` a citation check on demand, issue #386; `digest` chapter summaries, issue #449; `alt_text` text alternatives of figures, issue #459), `status` (`queued|running|succeeded|failed|cancelled`), `options` (the request options echoed back, plus `promptModifier` for a `regenerate_section` run, `checkKeys` for a `citation_check` run (the cli keys of the sections it checks), and `llmModel` — issue #128, always a concrete model id: resolved at creation from the request's own `llmModel` else the project's, and backfilled from the project/deployment default on read for a run row that predates this field. A `regenerate_section`, `citation_check`, `export` or retry run takes its base run's model while the LLM endpoint offers it (issue #433), else the project's, else the deployment's (`AUTOGENBOOK_LLM_MODEL`): "offers" is what `GET /system/models` lists (when it can be read), less a model whose latest run on the same work directory failed because the endpoint refused the model; a switch is the run's first event (`warning`, stage `setup`, payload `{llmModel, replacedModel}`), and a regenerate, check or retry for which the endpoint offers none of the three is refused with `409 llm_model_unavailable` naming the project's model (an export, which calls a model only to write a section missing from the work directory, keeps the base run's); `citationStyle` — issue #176, the project's style when the run was queued, `null` = the language default; and `extendedReviews` — issue #249, the project's setting when the run was queued), `baseRunId`/`targetNodeId` (nullable — set for `regenerate_section`/`export`, and for a `full` run created by `POST /runs/{id}/retry` (issue #124)), `exitCode`, `error` (a user-facing message: for an LLM endpoint failure the worker rewrites the CLI's raw exception text into `Generation with model <options.llmModel> failed: <reason>. <hint>.` naming the run's own model - a blocked/unknown model, rejected key, insufficient credits, rate limit, server error or unreachable endpoint each get their own reason and hint via `api/application/run_errors.py:describe_cli_failure` - a full run's model hint names the project settings or the run dialog, any other kind's the project settings (when the endpoint refused the model itself) or a new full run; any other failure keeps the CLI's own text, a run killed by `CLI_RUN_TIMEOUT_S` reports `killed by API after <n>s timeout`, and a run whose worker died on each of its `RUN_MAX_ATTEMPTS` claims (issue #179) reports `the worker stopped <n> times while running this run (out of memory?)`), `errorDetail` (nullable - the CLI's original error text when `error` was rewritten from it, `null` when `error` *is* the original text; the run detail page shows it collapsed under `error` as "Original error", the failure toast shows `error` only and tells the user to check the run details), `totalTokens`/`totalCostUsd` (nullable, summed from the CLI's `run_meta.json`), `queuedAt`/`startedAt`/`finishedAt`, `resumable` (`false` once the run's work directory has been swept, `RUNS_RETENTION_DAYS` after it finished — a swept run can no longer be the base of a `regenerate`/`export`/`retry`), `retryable` (`true` iff `POST /runs/{id}/retry` would pass its *intrinsic* preconditions on this run: `kind == full`, `status` in `{failed, cancelled}`, and its work directory plus `structure_graph.json` both still on disk — computed by the same `retry_blocker` helper the endpoint itself validates with, so the two can never drift apart; deliberately excludes the endpoint's other, transient 409 guards — a full run already queued/running, the project's queue being full, outline drift, a succeeded sibling on the same work directory), `queuePosition` (nullable int, issue #134 — 1-based position among the project's other `queued` runs; `null` once the run is `running` or terminal).

**Run queue (issue #134):** a project may hold **one `running` run** plus up to `MAX_QUEUED_RUNS_PER_PROJECT` (default 5, env `MAX_QUEUED_RUNS_PER_PROJECT`) **`queued`** runs at once — queueing several runs no longer requires waiting for each to finish first. Admission is decided by `queue_admission_blocker(blocked_by_full_run, laneRuns, cap)` (`api/application/runs.py`), called by every endpoint that queues a new run:

| New run | Blocked by | Result |
|---|---|---|
| `full` from `create` | nothing but the cap | `202` queued behind anything already in the lane |
| `regenerate_section` / `export` / `retry` | a `full` run already `queued` or `running` for the project (a queued `retry` counts too — it's itself `kind=full`) | `409` ("a full run is queued or running…") |
| `regenerate_section` / `export` / `retry` | only `regenerate_section`/`export`/`retry` runs ahead of it | `202` queued — executes sequentially against the shared work directory |
| `regenerate_section` | this node already has a `queued`/`running` regenerate (`status=drafting`) | `409` ("already has a regenerate queued or running…") |
| any kind | the project's lane already has `cap` `queued` runs | `409` ("project's run queue is full…") |

`regenerate_section`/`export`/`retry` are blocked by a queued/running `full` run (not the reverse) because all three resume a fixed base work directory and (for `regenerate_section`/`retry`) `project.lastRunId`, either of which a `full` run starting later would rewrite out from under them — `retry` itself creates a `kind=full` row, but unlike `create`'s run it resumes an existing `work_dir` (`options.resume=true`), so it's admitted the same way `regenerate_section`/`export` are, not the way `create` is. Only `create`'s `full` run reads the project/outline fresh when it starts, so it alone is exempt from the "blocked by a full run" rule and only has to respect the cap. Admission for one project is serialized across concurrent requests (a Postgres advisory lock held for the rest of the request's transaction) so two racing requests can't both read an under-cap/empty lane and both get admitted. `GET /projects/{projectId}/runs`'s `status` query param (below) is the way to fetch just a project's current lane (`queued`+`running`) instead of paging through its whole history.

The outline structural-edit guard (`OutlineService._reject_if_run_active`) and `DELETE /projects/{projectId}` are unchanged: both still `409` while the project has *any* `queued` or `running` run, not just a `running` one — a structural edit or project delete is unsafe for a run that hasn't started yet either.

#### `POST /api/v1/projects/{projectId}/runs`

Body (`RunOptionsIn`, `extra="forbid"`): `outline` (`project` default — use the project's own outline | `generate` — let the CLI structure it), `outputFormat` (nullable — defaults to the project's own `outputFormat`), `allowSubdivision` (default `true`), `enableWebRag`, `auditBook`, `auditBookMode` (`off|warn|strict`, default `warn`), `legacyTex`, `rebuildKb`, `failFastSchema`, `resume`, `exportTexOnly` (booleans, default `false` unless noted), `unlockAll` (boolean, default `false`, issue #113 — clear every content lock of the project as part of queueing this run, only after every validation/admission check has passed, so a rejected request never leaves the project unlocked with no run; `409 run_active` while another full run is queued or running, whose import would replace what was edited under the locks (issue #364); not a run option and not echoed back on `Run.options`), `llmModel` (nullable string, issue #128 — omitted/null uses the project's own `llmModel`; the resolved value is what `Run.options.llmModel` echoes back and what the worker sets `AUTOGENBOOK_LLM_MODEL` to for the CLI subprocess).

`legacyTex` and `auditBook` both require the resolved `outputFormat` (the explicit body value, or the project's own if omitted) to be `latex` or `pdf` — with `markdown`, `legacyTex` would otherwise "succeed" with no document assembled at all, and `auditBook` would silently be a no-op (both need a `tex_path` the markdown-only assembly path never produces).

`legacyTex` is also rejected when `outline` is `project` and any outline node is `contentLocked` (issue #113) unless `unlockAll` is set: the legacy path generates LaTeX, and a locked section's text is Markdown. Locked sections otherwise always apply to a `project`-outline full run — their text is written to `out/locked_sections/<nodeId>.md` in the run's own work dir (so locks keep working after older work dirs are swept) and referenced from `book_structure.json`; `generate` sends no outline, so locks are inapplicable there.

Status codes: `202`; `404` if the project doesn't exist; `409` if the project's queue is full (`MAX_QUEUED_RUNS_PER_PROJECT` queued runs already) or, under `LLM_KEY_POLICY=required`, if the starting user has no stored LLM key (problem body carries `code: "llm_key_required"`; `regenerate`, `retry`, `export`, outline proposals - refused before an unfinished proposal is cancelled -, citation checks, digest runs and alt-text runs apply the same rule - `queue_admission_blocker`'s `llm_key_missing`); `422` if `legacyTex` or `auditBook` is combined with a `markdown` output format, or `legacyTex` with a content-locked node.

Source: `api/application/runs.py:RunService.create`

#### `GET /api/v1/projects/{projectId}/runs`

Query: `status` (repeatable, e.g. `?status=queued&status=running` — omit for full history), `kind` (repeatable: `full|regenerate_section|export|plan|citation_check|digest|alt_text`, e.g. `?kind=plan&limit=1` for the latest outline proposal), `limit` (default 50, max 200), `offset` (default 0). Returns `Page<Run>`.

Status codes: `200`; `404` if the project doesn't exist.

Source: `api/application/runs.py:RunService.list`

#### `POST /api/v1/projects/{projectId}/outline/{nodeId}/regenerate`

Re-runs the CLI with `--resume` against the project's last succeeded `full`/`regenerate_section` run's work directory, with only the target node's section deleted first so the CLI only regenerates that one leaf (`kind=regenerate_section`). Body: `promptModifier` (nullable — appended to the node's `summary` the worker sends the writer agent).

The node must already have a `cliKey` (i.e. was produced by a prior run). Before queuing, the current project/outline is re-rendered to the same spec text the base run would have produced and hashed; if that hash doesn't match the outline the base run's import left (`<workDir>/imported_spec.sha256`, written after a succeeded `full` run's graph import - it includes the sub-sections the engine created, issue #237; a work directory from before that falls back to `structure_graph.json`'s `input_sha256`, the spec the engine was given; a writing setting - sub-prompt, math level, equation density - edited while that run was active is part of the recorded outline although the run's graph still has the old one), the outline has drifted structurally since — the endpoint rejects with `409` rather than let a `--resume` desync from a `structure_graph.json` it can no longer trust.

A `contentLocked` node is rejected with `409` ("unlock it first"): regenerating deletes `sections/<cliKey>.md`, which is precisely what the lock exists to prevent. Because a regenerate (and a retry) reuses the base run's `structure_graph.json`, the worker first syncs the outline's *current* locks into it (`sync_content_locks_into_graph`, the lock-side twin of the kb-scope sync): a node unlocked since the base run loses its stale `content_locked`/`content_file` and is generated, a node locked or edited-while-locked since gets its current text written to `out/locked_sections/`, and the CLI's `--resume` skips the context bookkeeping for a locked leaf whose kept text is already in `sections/`. Toggling `contentLocked` on any node is *not* outline drift — the flag is deliberately absent from the rendered spec the drift check hashes — so a lock toggle alone never turns a later regenerate into a `409`.

Status codes: `202`; `404` if the project/node doesn't exist; `409` if the node already has a `regenerate` queued/running (`status=drafting`), a `full` run is already queued/running for the project, the project's queue is full, the node has no `cliKey`, the node is `contentLocked`, there's no resumable base run, or the outline has drifted since the base run; `422` on request validation.

Source: `api/application/runs.py:RunService.regenerate_node`, `api/application/runs.py:GenerationService._prepare_regenerate`

#### `GET /api/v1/runs/{runId}`

Status codes: `200`; `404`.

Source: `api/application/runs.py:RunService.get`

#### `POST /api/v1/runs/{runId}/cancel`

Sets `cancelRequested`; a `queued` run is cancelled immediately, a `running` one is asked to stop (the worker's drain loop polls `cancelRequested` and asks the CLI subprocess to terminate within `cli_cancel_grace_s`).

Status codes: `202`; `404`; `409` if the run is already terminal (`succeeded`/`failed`/`cancelled`).

Source: `api/application/runs.py:RunService.cancel`

#### `POST /api/v1/runs/{runId}/exports`

Re-runs the CLI with `--resume --export-tex-only` against a succeeded run's work directory to (re)produce the Markdown and a LaTeX/PDF artifact (`kind=export`) from the book as it is now: before the CLI starts, every leaf's current `contentMarkdown` is written to its section file (`sections/<cliKey>.md`; a cleared leaf gets an empty one, a legacy LaTeX leaf is left alone) and content locks are synced as for a retry, so edits made in the editor since the base run are in the export (issue #236); no section is regenerated. This happens only while the outline still has the structure the last full run's import left: the base run works in the same directory as the project's `lastRunId` (a regenerate shares its base's) and `outlineVersion` equals the version recorded after that import (`<workDir>/imported_outline_version`; renames and text edits do not change it, inserts, deletes and moves do) - then each node's position is its key in the base graph; otherwise the export is built from the base run's files as they are and a `warning` event (stage `setup`) says so. The citation style is the project's at queue time. Body: `format` (`latex|pdf|docx`, required). `docx` (issue #364) is a Word document (artifact kind `docx`) built by pandoc from the same assembled document as the PDF: real Word headings with a table-of-contents field, citations and bibliography as the static text rendered in the project's style, figures with captions and credits, Word tables, formulas as Word equations, footnotes, the project language set on the document, typographic punctuation as in the PDF (quotes already typed, such as Czech „…“, kept). Only the book's own figures are embedded (pandoc runs sandboxed; any other image in the text becomes its alternative text). A Word build that fails fails the export run (the Markdown is still uploaded); a strict-audit failure skips it, as it does the PDF. A deployment-wide reference document for its styles: `AUTOGENBOOK_DOCX_REFERENCE`. Like every export it needs `run`; anyone who may read the project may download it.

Status codes: `202`; `404` if the run doesn't exist; `409` if the base run didn't succeed, its work directory no longer exists (swept, `resumable=false`), a `full` run is already queued/running for the project, or the project's queue is full.

Source: `api/application/runs.py:RunService.export`

#### `POST /api/v1/projects/{projectId}/citation-checks`

Checks the citations of the text as it now stands (issue #386, A4): a `citation_check` run on the starter's LLM key, in the work directory of the project's last full run. Body (`extra="forbid"`): `nodeId` (a section, or a chapter: every section under it; `null` or absent: the whole book) - only sections with text are checked, their cli keys listed in `options.checkKeys`. Before the engine starts, every leaf's current `contentMarkdown` is written to its section file (as an export does) and, beside them, the hash of each checked section's text (`out/citation_check_texts.json`). The engine (`--check-citations --check-keys ...`) runs the check a run ends with on each section: a citation the section's record already judged on the same sentence and excerpt keeps that verdict without a request (the judge also reads the neighbouring sentences, which are not part of that identity: a verdict is kept when only a neighbour changed, as within a run); one added by hand or through the copilot, or in an edited sentence, is judged against its key's chunk or page (a key naming a whole source cannot be judged and stays unchecked). If the check cannot run (switched off, or a judge request fails - a bad key, no credit) the run fails with that error and nothing is written back. It runs one request at a time (`AUTOGENBOOK_CONCURRENCY=1`) and does not count against the key's budget for runs (`LLM_USER_KEY_CONCURRENCY`, `AUTOGENBOOK_CONCURRENCY`): beside a book run on the same key it takes the gateway's fourth request; for that, one check is queued or running at a time per project, per person, and on the shared deployment key (two simultaneous requests in different projects can still both pass, a short-lived excess the client's adaptive limiter absorbs). Nothing is generated, no artifact is uploaded and no text is written back: the import writes, per section whose text is still the one that was checked, its citations' evidence (`ragCitations`, served by `GET .../citation-evidence`) and its `unsupported_citation` / `unsupported_claim` review cards (every other card, the rounds and the review summary are left as they are; a card the author dismissed stays dismissed). A section edited while it was being checked is skipped, and a `warning` event (stage `setup`) says how many were (another warning names sections whose results could not be saved). An export asked of a `citation_check` run exports from the run it checked in. Progress events (`N/M Checked the citations of section ...`), cancel, usage and queueing are those of any run; text edits stay allowed while it runs (structural outline edits are blocked as for every run). Needs `run`.

Status codes: `202` (the `Run`); `404` if the project or node doesn't exist; `409`: `llm_key_required`; a `full` run queued or running, or the project's queue full; `check_active` (a check is already queued or running for the project, for the person, or on the shared key); no succeeded full run to check against; `outline_changed` (a node was inserted, deleted or moved since the last full run's import - start a full run first); `nothing_to_check` (no section with text under the node).

Source: `api/application/runs.py:RunService.check_citations`, `GenerationService._prepare_citation_check`, `api/application/graph_import.py:import_citation_check`

#### `POST /api/v1/runs/{runId}/retry`

Resumes a `failed`/`cancelled` `full` run from its own work directory (issue #124): creates a new `full` run, `options.resume=True`, sharing the old run's work directory (`baseRunId` pointing at the run being resumed) — the same `regenerate`/`export` pattern of a new row over the old one's directory, scoped to `full` runs only (a `regenerate_section`/`export` run is already re-triggerable by clicking the same action again). No request body. The old run's row is left completely untouched — it stays the historical record of that attempt, and `project.lastRunId` is not touched until the new run actually succeeds.

Guards, in order (all `409` unless noted): `kind != full`; `status` not in `{failed, cancelled}`; the work directory or its `structure_graph.json` is missing (both surfaced up front as `retryable=false`, see above); a `full` run is already queued/running for the project, or the project's queue is full (retry itself creates a `kind=full` run, but — like `regenerate`/`export`, not `create` — it resumes a fixed existing `work_dir`, so it's blocked by another queued/running `full` run the same way they are, on top of respecting the cap); the current project/outline, re-rendered and hashed the same way `regenerate`'s drift check works, no longer matches the `input_sha256` the failed run's `structure_graph.json` recorded (catches an edit made between the failure and the retry — the CLI's own `--resume` short-circuit would otherwise silently start over from scratch at full cost instead of erroring); another run already sharing this work directory has `status=succeeded` (nothing left to resume). The worker itself re-checks the work directory/graph exist right before it starts the CLI subprocess, closing the window where the retention sweep removes the directory between queuing and claiming.

Status codes: `202`; `404` if the run doesn't exist; `409` per the guards above.

Source: `api/application/runs.py:RunService.retry`, `api/application/runs.py:retry_blocker`

#### `GET /api/v1/runs/{runId}/events`

Query: `afterSeq` (default 0 — only events with `seq > afterSeq`), `limit` (default 200, max 1000). Returns `Page<RunEvent>` (`offset` in the envelope echoes `afterSeq`, not a true offset). `RunEvent` fields: `seq`, `ts`, `level`, `stage`, `message`, `payload` (nullable, stage-specific).

Status codes: `200`; `404`.

Source: `api/application/runs.py:RunService.events`

#### `GET /api/v1/runs/{runId}/artifacts`

Query: `kind` (optional; one of `markdown|tex|pdf|structure_graph|book_structure|section|section_review|kb_sources|run_meta|llm_usage|audit_report|log|bib|markdown_bundle|other`; `markdown_bundle` is `<name>.zip`, the Markdown with its `figures/` folder, while `out/figures/` itself is not uploaded — restricts the page to that `ArtifactKind` only), `limit` (default 50, max 200), `offset` (default 0). Returns `Page<RunArtifact>`: `kind`, `relativePath` (within the run's output directory), `fileId`/`filename`/`sizeBytes`/`contentType` (the uploaded object-storage `File`).

Artifacts appear here incrementally while the run is still `running`, not only once it reaches a terminal status (issue #129): the worker's drain loop uploads each leaf's `sections/<key>.md` (and `section_reviews/<key>.json`, if produced) as soon as the CLI announces that section, ahead of the terminal `upload_artifacts` call that covers everything else (`markdown`/`tex`/`pdf`/`bib`/`log`/... and any section the incremental path missed, e.g. because the run was cancelled mid-upload). Without `?kind=`, results are ordered by `relativePath`, which sorts `section_reviews/*` ahead of `sections/*` — on a run with enough leaf sections, an unfiltered `limit: 200` page can fill up with reviews before every section is listed; use `?kind=section` (or the summary endpoint below) to fetch a kind's own full set instead of racing every other kind for the same page.

Status codes: `200`; `404`.

Source: `api/application/runs.py:RunService.artifacts`

#### `GET /api/v1/runs/{runId}/artifacts/summary`

Returns `{ countsByKind: { [kind: string]: number } }` — every `ArtifactKind` this run has at least one artifact for, with its total count. Lets a client (the "N of M sections generated" counter, `ArtifactsList`'s per-kind fetches) know each kind's size without paging through `GET /runs/{runId}/artifacts` to count it.

Status codes: `200`; `404`.

Source: `api/application/runs.py:RunService.artifact_counts_by_kind`

#### `GET /api/v1/runs/{runId}/events/stream`

Server-Sent Events. `404`s upfront if the run doesn't exist, then polls for new events every second (`_SSE_POLL_INTERVAL_S`) and forwards each as an SSE message: `event` is `"section"`/`"done"` verbatim, `"log"` for an info-level log event, or `"stage"` for anything else; `id` is the event's `seq` (so a client reconnecting with `Last-Event-ID` resumes from `afterSeq=<that id>`); `data` is the `RunEvent` JSON. The stream closes itself once a `"done"` event is sent, or immediately if the client disconnects.

Status codes: `200` (stream); `404` before the stream opens if the run doesn't exist.

Source: `api/presentation/routers/runs.py:stream_run_events`

## Behind every run: how a project turns into CLI output

Not a route — context for reading the endpoints above. A `full` run renders the project + outline to the CLI's TXT/JSON spec (the same renderer `GET /projects/{id}/spec` exposes), writes it into a fresh work directory under `RUNS_DIR`, downloads the project's sources into a local KB directory, and invokes the CLI as a subprocess (`api/infrastructure/cli/book_command.py`, `subprocess_runner.py`), parsing its stdout into `RunEvent`s as it goes. On success, the CLI's `structure_graph.json` is imported back into outline nodes (`cliKey`, `contentMarkdown`/`contentLatex`, `status`, review fields — `api/application/graph_import.py`), and every file the CLI produced is uploaded to object storage as a `RunArtifact`. A `regenerate_section`/`export` run reuses that same work directory via `--resume` instead of starting over — see the endpoint descriptions above for what each does before invoking the CLI, and `api/application/runs.py:GenerationService` for the full execution path (this is what `worker/__main__.py` runs against real queued runs; `RunService` only ever queues them).

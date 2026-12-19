# Operations

## Install / build

Install Python dependencies from the hashed locks (`scripts/lock_python_deps.sh` compiles them from `requirements.txt` and `api/requirements*.txt`):

```bash
pip install --require-hashes -r api/requirements-build.lock
pip install --require-hashes --no-build-isolation -r api/requirements-dev.lock
```

## Run locally

Run via the CLI entrypoint `main.py`. (`main.py:main`)

```bash
python main.py --mode book --input input/book/book_input.txt --out-dir output/book/out_book
```

The run context writes artifacts to `--out-dir` and stores metadata in `run_meta.json`. (`autogenbook/state.py:RunContext`, `autogenbook/llm_usage.py:write_run_meta`)

## Run in production

- Ensure `OPENROUTER_API_KEY` is set for OpenRouter or set `AUTOGENBOOK_LLM_BASE_URL` for local endpoints. (`openrouter_llm.py:OpenRouterLLM.__init__`)
- Install LuaLaTeX if you need PDF output. (`book_builder.py:compile_pdf`) The generated preamble needs more than a minimal TeX Live: on Debian/Ubuntu install `texlive-luatex texlive-latex-base texlive-latex-recommended texlive-latex-extra texlive-science texlive-lang-czechslovak` (`lastpage`, `xurl`, `physics`, `unicode-math`, Czech babel, ...) - the same set the root `Dockerfile` installs for the `api`/`worker` images. A `File \`lastpage.sty' not found` compile error means one of these bundles is missing.
- Use `--audit-mode strict` for CI-style gating when audits are enabled. (`autogenbook/audit/latex_auditor.py:audit_latex`, `autogenbook/pipelines/paper_pipeline.py:run_paper`)

The bare CLI itself has no container/orchestration logic (`main.py`, `autogenbook/orchestrator.py`); deployment of the web UI/API/worker stack is codified separately as a Docker Compose stack — see "Docker stack" below.

## Docker stack

`docker compose up --build` starts six services (`docker-compose.yml`):

- `web`: nginx, the only container published to the host (`${WEB_BIND_HOST:-127.0.0.1}:${WEB_PORT:-8080}`, loopback-only by default); proxies to `api` and serves the `app/` frontend build. Also rate-limits `/api/` (`limit_req`/`limit_conn` in `app/nginx.conf.template`), since the API has no throttling of its own, and sets `client_max_body_size`/`proxy_request_buffering off` from its own `MAX_UPLOAD_MB` env var (rendered into the config at container start via the base nginx image's `envsubst`-on-templates entrypoint) so it never rejects an upload the API's own `MAX_UPLOAD_MB` limit would accept — nginx's undeclared default (`1m`) previously rejected any upload over 1 MB before it reached the API at all. Caching policy for the frontend build: hashed `/assets/*` files are `Cache-Control: public, max-age=31536000, immutable` and a missing one is a real `404` (not the SPA fallback), while `index.html` - and every SPA route URL, which resolves to it - is `Cache-Control: no-cache` (always revalidated, a cheap ETag `304`), so a browser never keeps a previous deploy's `index.html` under the heuristic "fresh for 10% of its age" rule that applies when no `Cache-Control` is sent. API responses are `Cache-Control: no-store` from the API itself (`api/core/cache_headers.py:NoStoreMiddleware`) and are requested with `cache: 'no-store'` by the frontend (`app/src/api/client.ts`), so an API URL is never answered from a browser cache. (`docker-compose.yml:web`, `app/nginx.conf.template`, `app/Dockerfile`)
- `api`: FastAPI (`api/main.py:create_app`), on `frontend`+`backend`; runs `alembic -c api/alembic.ini upgrade head` before `uvicorn api.main:app` on container start, and is health-gated on `GET /api/v1/ready` (`api/presentation/routers/system.py:ready`), which checks the database through `api/core/db.py:get_session`. (`docker-compose.yml:api`)
- `worker`: the generation worker (`python -m api.worker`, `api/worker/__main__.py:main`), `backend`-only, `restart: unless-stopped`; shares the `runs_data` volume with `api` so run directories written by the worker are readable by the API. (`docker-compose.yml:worker`)
- `db`: `postgres:16-alpine`, `backend`-only, health-gated on `pg_isready`. (`docker-compose.yml:db`)
- `minio`: S3-compatible object storage, `backend`-only (no host port — uploads/downloads are proxied through `api`, not accessed directly), health-gated on `/minio/health/live`. (`docker-compose.yml:minio`)
- `minio-init`: one-shot `mc` job that creates the upload bucket; `api` and `worker` wait on its successful completion before starting. (`docker-compose.yml:minio-init`)

Named volumes: `postgres_data` (Postgres data directory), `minio_data` (object store data), `runs_data` (shared `/app/runs` run directories between `api` and `worker`), `kb_extract_cache` (`worker`-only `/app/kb_cache`: `rag_kb.py`'s content-hash-keyed cache of extracted-but-not-yet-chunked document text, deliberately outside `runs_data` so it survives `sweep_stale_work_dirs` deleting individual runs and is shared across every project/run rather than scoped to one). (`docker-compose.yml`)

Configuration for `api`/`worker` (`api/core/settings.py:Settings`) comes entirely from environment variables injected by `docker-compose.yml`, sourced from `.env` (copy `.env.example` first); containers do not read `.env` files themselves. Key variables: `DATABASE_URL`, `AUTH_JWT_SECRET`/`AUTH_TOKEN_TTL_H`/`AUTH_COOKIE_NAME`/`AUTH_COOKIE_SECURE` (`api` only, not `worker` - see **Authentication and user management** below), `S3_ENDPOINT_URL`/`S3_ACCESS_KEY`/`S3_SECRET_KEY`/`S3_BUCKET`, `RUNS_DIR`, `MAX_UPLOAD_MB`, `OUTLINE_IMPORT_MAX_MB`/`OUTLINE_IMPORT_MEMORY_MB`/`OUTLINE_IMPORT_TIMEOUT_S` (`api`-only, defaults 20/1536/60 - issue #185: the largest file `POST /outline/parse` reads, and the address space and wall time of the `python -m engine.outline` child process that parses it), `MAX_QUEUED_RUNS_PER_PROJECT` (`api`-only, default 5 - issue #134: how many `queued` runs one project may hold at once, enforced by `RunService`'s `queue_admission_blocker`), `LLM_KEY_ENCRYPTION_KEY`/`LLM_KEY_POLICY`/`LLM_USER_KEY_CONCURRENCY` (`api` and `worker` - per-user LLM keys, see **Authentication and user management** below), `KB_EXTRACT_CACHE_DIR`, `WORKER_CONCURRENCY`/`WORKER_POLL_INTERVAL_S`/`WORKER_STALE_S`/`RUN_MAX_ATTEMPTS` (worker-only: a run whose heartbeat goes stale is requeued, and each such lost claim uses one of its `RUN_MAX_ATTEMPTS` attempts - the claim after the last one fails the run with `the worker stopped <n> times while running this run (out of memory?)` instead of looping forever, issue #179; a graceful shutdown's release does not use one up), `SOURCE_JOB_CONCURRENCY`/`SOURCE_JOB_POLL_INTERVAL_S`/`SOURCE_JOB_STALE_S`/`SOURCE_JOB_MAX_ATTEMPTS`/`SOURCE_JOB_BACKOFF_BASE_S`/`SOURCE_JOB_TIMEOUT_S`/`SOURCE_JOB_UNKNOWN_KIND_CANCEL_H`/`SOURCE_JOB_RETENTION_DAYS` (upload-time source jobs, see **Source jobs** below), `RUNS_RETENTION_DAYS`, `CLI_RUN_TIMEOUT_S`/`CLI_CANCEL_GRACE_S` (worker-only: how long a CLI subprocess run may run before being killed, and the SIGTERM→SIGKILL grace period), `REWRITE_AUTHOR_LINE` (worker-only: whether the generated document's author line is rewritten from the project's stored authors after a run completes), plus the new engine's retrieval settings `AUTOGENBOOK_EMBED_MODEL`/`AUTOGENBOOK_EMBED_BASE_URL`/`AUTOGENBOOK_EMBED_API_KEY`/`AUTOGENBOOK_EMBED_CONCURRENCY`/`AUTOGENBOOK_RERANK`/`AUTOGENBOOK_RERANK_MODEL`/`AUTOGENBOOK_RERANK_BASE_URL`/`AUTOGENBOOK_RERANK_API_KEY`/`AUTOGENBOOK_DENSE` (a dedicated embedding/rerank key bypasses the chat concurrency limiter and is never replaced by a per-user key; `docs/DEPLOY_GUIDE.md` section 4), the LLM retry settings `OPENROUTER_REQUEST_TIMEOUT_S`/`OPENROUTER_MAX_RETRIES`/`AUTOGENBOOK_LLM_RETRY_BUDGET_S` (per-request timeout, retries of any transient error, and how long a throttled or unavailable endpoint keeps being retried beyond that; default 600 s), plus the CLI's own `OPENROUTER_API_KEY`/`AUTOGENBOOK_LLM_BASE_URL`/`AUTOGENBOOK_LLM_API_KEY`/`AUTOGENBOOK_FORCE_MINI_MODEL`/`TAVILY_API_KEY`/`MCP_GATEWAY_ENABLE`/`AUTOGENBOOK_KB_OCR`/`AUTOGENBOOK_KB_OCR_LANG`, passed through to both `api` and `worker`. `AUTOGENBOOK_KB_OCR` defaults to `1` here (unlike the CLI's own default of off): the image installs `tesseract-ocr`/`poppler-utils` (`Dockerfile`) precisely so scanned/image-only PDFs attached to a project still yield KB content instead of silently contributing zero chunks. `MAX_UPLOAD_MB` is also passed to `web` (same value, so nginx's `client_max_body_size` matches the API's own limit). All of the above are in `.env.example` and/or `docker-compose.yml`'s `x-app-env`/`worker` blocks. Three more `Settings` fields exist purely as code defaults, deliberately *not* exposed as env vars in `.env.example`/compose because they describe the Docker image's own internal layout rather than a deployment choice: `CLI_ENTRYPOINT` (`main.py`), `CLI_PYTHON` (`sys.executable`, i.e. the image's own venv interpreter), and `REPO_ROOT` (computed from `api/core/settings.py`'s own file location) — the worker always invokes the CLI that ships in the same image, so overriding these would only make sense for a from-source dev setup that doesn't use Compose at all. (`.env.example`, `api/core/settings.py:Settings`, `docker-compose.yml:web`)

### Authentication and user management

Every `/api/v1` route requires a login session except `POST /auth/login` and the health/ready probes (issue #96) — an httpOnly, `SameSite=Lax` JWT cookie, 24h TTL by default (`AUTH_TOKEN_TTL_H`). There is still no CORS middleware and no per-owner visibility filtering (`ProjectRepository.list_with_counts`/`.get` return every project to every logged-in user) — auth exists because the target hosting platform (CERIT-SC Kubernetes) requires it, not to segregate 4 mutually-trusted lab accounts from each other.

`AUTH_JWT_SECRET` has no default; the API refuses to boot without one at least 32 bytes long (`openssl rand -hex 32`). Set it, `AUTH_TOKEN_TTL_H`, `AUTH_COOKIE_NAME`, and `AUTH_COOKIE_SECURE` in `.env` (see `.env.example`) — `AUTH_COOKIE_SECURE=0` is only for plain-http LAN dev; anything reachable beyond `localhost` needs TLS in front of it (`AUTH_COOKIE_SECURE=1`, the default, sets the cookie's `Secure` attribute).

There is no self-service signup or password reset (no SMTP in this stack). Accounts are managed entirely with `python -m api.scripts.users` (run as `docker compose run --rm api python -m api.scripts.users ...` or, on the cluster, `kubectl exec deploy/api -- python -m api.scripts.users ...`):

```bash
docker compose run --rm api python -m api.scripts.users create --email you@example.com --name "Your Name"
docker compose run --rm api python -m api.scripts.users set-password --email you@example.com   # bumps password_changed_at, invalidating existing sessions
docker compose run --rm api python -m api.scripts.users list
docker compose run --rm api python -m api.scripts.users deactivate --email leaving@example.com
```

The password is read from `AUTOGENBOOK_USER_PASSWORD` or an interactive `getpass` prompt — never from argv, so it never lands in shell history or `docker top` output.

**Per-user LLM keys.** The deployment has one shared key (`OPENROUTER_API_KEY`/`AUTOGENBOOK_LLM_API_KEY`), and gateways such as e-INFRA's cap parallel requests per key (~4). Each user can instead store their own key, so their runs get their own budget. Only the key is per user - base URL, model list and model picker stay deployment-wide.

- `LLM_KEY_ENCRYPTION_KEY` (a Fernet key: `python -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"`) turns the feature on and encrypts keys at rest (`api/core/secrets.py`, columns `users.llm_api_key_*`, migration `0022`). Unset = disabled: `GET /auth/me` reports `llmKeyConfigurable: false`, `PUT /auth/me/llm-key` answers `409`, the worker never reads stored keys. A malformed value fails at boot. If it is lost/changed, every stored key becomes undecryptable and affected runs **fail** with a clear error (never a silent fallback to the shared key) until users re-enter their keys.
- `LLM_KEY_POLICY` = `optional` (default: users without a key run on the shared key) or `required` (`POST /projects/{id}/runs`, regenerate, retry and export all answer `409` code `llm_key_required` for a user with no usable key - a deactivated user counts as having none; the worker re-checks every run kind in case the policy changed after queueing. Export is not exempt: it runs as `--resume` and can still generate pending sections). `required` needs `LLM_KEY_ENCRYPTION_KEY`.
- `LLM_USER_KEY_CONCURRENCY` (default 4; `.env.example` and the ConfigMap set 3, one below the e-INFRA gateway's 4 per key, because the gateway counts a request as in flight slightly longer than the engine does): the gateway limit is per key, so at claim time the worker sets `AUTOGENBOOK_CONCURRENCY` to `max(1, LLM_USER_KEY_CONCURRENCY // (others + 1))` for a run executing with a user key, where `others` is that user's other `running` runs in any project. Runs already in flight keep the value they started with, so over-subscription is possible: the earlier run keeps its full budget until it finishes, and the engine's adaptive limiter backs off on 429 responses; runs on the shared key keep the deployment's own `AUTOGENBOOK_CONCURRENCY` (now actually forwarded to the CLI subprocess - it and `AUTOGENBOOK_LLM_REASONING_EFFORT` used to be missing from `book_command.ENV_ALLOWLIST`).
- Users manage their key in the web UI (account menu → Account settings). Admins can use `python -m api.scripts.users set-llm-key --email ...` (key from `AUTOGENBOOK_USER_LLM_KEY` or stdin/prompt, never argv) and `clear-llm-key --email ...`; `list` shows only whether a key is set and its last four characters.
- A run executing with a user key records an info event (stage `setup`, last four characters only) and a worker log line.

`WEB_BIND_HOST=0.0.0.0` (exposing the stack beyond `localhost`) is now acceptable behind TLS, since the login guard is the real access control rather than network isolation alone; `app/nginx.conf.template` still rate-limits `/api/` generally, plus a tighter dedicated backstop on `/api/v1/auth/login` against brute-forcing the 4 accounts.

## Source jobs (upload-time background work)

Issue #175: per-source work that should happen once, right after upload (bibliography lookup first; figure mining and upload-time indexing later), is a durable queue in Postgres (`source_jobs`) processed by the `worker` alongside runs. What an operator needs to know:

- **Kinds** are registered in code (`api/application/source_jobs.py:SOURCE_JOB_HANDLERS`, currently empty). Attaching a source queues one job per kind that applies to its file; `POST .../sources/{id}/jobs` queues one again (`docs/WEB_API_REFERENCE.md`). A worker only claims kinds it has handlers for, so during a rolling deploy an older worker leaves new kinds alone; with no kinds registered the worker starts no source-job loops at all.
- **Separate loops.** Each worker process runs `SOURCE_JOB_CONCURRENCY` (default 1; 0 disables them on that process) source-job loops next to its `WORKER_CONCURRENCY` run slots, so a multi-hour run never delays a short job. Loops poll every `SOURCE_JOB_POLL_INTERVAL_S` (2) and claim with `FOR UPDATE SKIP LOCKED`, so any number of replicas can share the queue.
- **Retries are capped.** Every claim counts an attempt. A handler error or a timeout (`SOURCE_JOB_TIMEOUT_S`, 1800) requeues the job after `SOURCE_JOB_BACKOFF_BASE_S * 2^(attempt-1)` seconds (30, 60, ..., at most an hour) until `SOURCE_JOB_MAX_ATTEMPTS` (3, stored on each job when it is queued) is reached, then it is `failed`. A handler can fail a job at once with `PermanentSourceJobError`. The stored `error` is shown to users, so it is either a message the handler chose (`SourceJobError`) or a generic text; the full exception is only logged. A worker that dies mid-job (OOM kill, node loss) stops heartbeating; after `SOURCE_JOB_STALE_S` (120; the worker heartbeats every quarter of it) the housekeeping sweep requeues the job under the same cap ("the worker running this job was lost (n of 3 attempts)"), so a job that kills its worker every time ends `failed` instead of looping.
- **Shutdown.** On SIGTERM a loop cancels its handler and hands the job back as `queued` without using up the attempt; a handler must be idempotent, since an attempt cut short by a crash is repeated.
- **One event loop.** Handlers run on the worker's event loop next to the run slots' heartbeats; blocking work goes through `ctx.run_sync` (a thread). A warning `the event loop was blocked for N s` in the `api.application.source_jobs` log names the job whose handler blocked it. Lease and schedule timestamps use the database clock, so pod clock skew does not matter.
- **Housekeeping.** Each worker process runs the housekeeping sweep in its own loop every `WORKER_POLL_INTERVAL_S`, independently of its slots, under the fleet-wide advisory lock (see **Scaling guidance**): stale runs, stale source jobs (plus cancelling active jobs of removed sources or projects, cancelling jobs queued longer than `SOURCE_JOB_UNKNOWN_KIND_CANCEL_H` (24) whose kind no handler is registered for, and deleting finished jobs older than `SOURCE_JOB_RETENTION_DAYS` (30) that are superseded by a newer job of the same kind or belong to a removed source), stale and orphaned work directories.
- **Table**: `source_jobs` keeps one row per attempt series (a re-queue after a terminal state adds a row; the API shows the newest per kind); rows cascade with their source or project.
- **Logs**: `api.application.source_jobs` (claims, outcomes, lost leases) and `api.worker` (stale recoveries).

## Copilot revisions (in-process)

Since issue #182 the API process itself calls the engine (`engine.revise`) for the Studio copilot's "Revise" actions (`POST .../outline/{nodeId}/revisions`, `docs/WEB_API_REFERENCE.md` "Revisions and suggestions"); runs and the worker are unaffected. What an operator needs to know:

- **No extra service.** It needs the LLM settings the API container already gets (`OPENROUTER_API_KEY`/`AUTOGENBOOK_LLM_API_KEY`, `AUTOGENBOOK_LLM_BASE_URL`/`OPENROUTER_BASE_URL`, `OPENROUTER_PRICING_DISABLE`, `OPENROUTER_HTTP_REFERER`, `HTTPS_PROXY`, ...) - the same variables, parsed by the engine - and read access to `RUNS_DIR` (the `runs_data` volume) for retrieval; without that volume or a previous run the copilot works without retrieval. A user's own stored LLM key (`LLM_KEY_ENCRYPTION_KEY`) is used for their revisions.
- **Settings** (`api/core/settings.py`): `REVISION_MAX_PER_USER` (3: revisions one user may have running; one per node is fixed), `REVISION_TIMEOUT_S` (300: wall-clock limit of one job), `REVISION_MAX_INSTRUCTION_CHARS` (4000), `REVISION_LLM_CONCURRENCY` (4: parallel requests per endpoint+key in the shared client pool), `REVISION_HEARTBEAT_S` (10), `REVISION_STALE_S` (45), `REVISION_MAX_SECTION_CHARS` (60000: longer sections are revised by selection only), `REVISION_MAX_KB_BYTES` (268435456: a saved knowledge-base index above this is not loaded into the API process - the API pod has 2Gi - and the revision runs without retrieval, with a warning) and `REVISION_EVENTS_KEEP_S` (300). `docker-compose.yml` passes `REVISION_MAX_PER_USER` and `REVISION_TIMEOUT_S` through (`.env.example`); `k8s/configmap.yaml` lists the four main ones; set the others in the container environment if needed.
- **Restarts and several replicas.** Jobs live in the API process that started them. A restart fails that process's running revisions (the card shows `interrupted`; the user asks again); with several `api` replicas a replica that restarts fails the jobs of its own earlier process at once and the others notice a dead owner after `REVISION_STALE_S`. Cancel and the SSE progress stream work on any replica (they go through the database), so no sticky routing is needed. Startup recovery by host name is a no-op on Kubernetes (a replaced pod gets a fresh name; the heartbeat sweep fails its jobs after `REVISION_STALE_S` instead) and `uvicorn --workers > 1` is unsupported. Liveness is compared against the database clock, not the pods' clocks. This assumes one API process per container/pod (the image's `uvicorn` command, no `--workers`): the instance id is `<hostname>:<random>`, and a starting process treats other ids with its own hostname as dead predecessors. A rolling deploy therefore interrupts the revisions running on the replica being replaced; give long deploys a quiet moment.
- **Tables**: `revision_jobs` (one row per job: owner, heartbeat, cancel flag) and `revision_events` (progress events) are small and only grow with use; both cascade with their suggestion.
- **Logs**: failures are logged as `api.application.revisions` (provider errors are mapped to fixed messages for users; keys are never logged).

## Logging and observability

- Console and file logs go to `out_dir/logs/run.log`. (`autogenbook/logging.py:get_logger`, `autogenbook/paths.py:default_run_paths`)
- LLM usage is appended to `out_dir/llm_usage.jsonl`. (`autogenbook/llm_usage.py:log_usage`)
- Audits write `audit_report.json` when enabled. (`autogenbook/audit/latex_auditor.py:audit_latex`)

## Scaling guidance

Runs are single-process and synchronous; scale by running multiple independent CLI processes, each with its own `--out-dir`. (`autogenbook/pipelines/*`, `book_builder.py:generate_contents`)

**Worker parallelism (issue #134):** a project holds one `running` run plus up to `MAX_QUEUED_RUNS_PER_PROJECT` `queued` ones (`api/application/runs.py:queue_admission_blocker`), and `SqlAlchemyRunQueue.claim`'s `SELECT ... FOR UPDATE SKIP LOCKED` lets multiple worker slots/replicas claim different projects' runs concurrently without double-claiming. The Kubernetes deployment (`k8s/worker.yaml`) runs 5 single-slot replicas (`replicas: 5`, `WORKER_CONCURRENCY=1` from `autogenbook-config`) rather than 1 replica with 5 slots, so a crash or an OOM from one oversized KB build/LuaLaTeX pass only ever takes down one in-flight run, and a rolling deploy drains one pod (one run) at a time. Compose achieves the same total concurrency either by raising `WORKER_CONCURRENCY` (one container, N async slots sharing its CPU/memory) or by leaving it at 1 and running `docker compose up --scale worker=N` (N containers, real process isolation, closer to the Kubernetes shape). Either way, housekeeping (`requeue_stale`, stale source-job recovery, the stale/orphaned work-dir sweeps) is still meant to run once per poll cycle across the whole fleet, not once per replica - every worker process runs it from its own housekeeping loop (`api/worker/__main__.py:_housekeeping_loop`, independent of whether its slots are busy), and `_run_housekeeping_sweeps` wraps it in a `pg_try_advisory_lock` (Postgres only; a no-op under sqlite) on a fixed key, so only whichever replica wins the lock that cycle actually sweeps.

## Backup / restore

- Preserve `--out-dir` to keep section files, structure graphs, and logs. (`autogenbook/state.py:RunContext`, `book_builder.py:generate_contents`)
- Preserve `.kb_cache` inside `--out-dir` to avoid rebuilding KBs. (`rag_kb.py:KnowledgeBase.build_from_directory`)
- In the Docker stack, also preserve the separate `kb_extract_cache` volume (`/app/kb_cache`) — the content-hash-keyed cache of extracted document text, shared across every project/run rather than scoped to one `--out-dir`. (`docker-compose.yml`, `rag_kb.py:KnowledgeBase.build_from_directory`)

## Outbound hosts of the bibliographic resolver

`engine/bibliography/http.py` is the resolver's only way out, and it only talks HTTPS to a fixed allow-list:
`doi.org` (DOI content negotiation) and the registration agencies it redirects to (`api.crossref.org`,
`data.crosscite.org` for DataCite, `data.medra.org`, `japanlinkcenter.org`), `api.crossref.org` (title search),
`openlibrary.org` (ISBN), `export.arxiv.org` (arXiv API) and `api.openalex.org` (title search;
`AUTOGENBOOK_BIB_OPENALEX=0` skips it). Redirects to any other host are refused, identifiers are validated before they become part of a URL,
timeouts are 3 s connect / 8 s read, and each host gets at most one request per second (arXiv: one per 3 s) per
process. An egress policy for the worker can allow exactly these hosts; `AUTOGENBOOK_BIB_LOOKUP=0` turns all of
them off (see `docs/CONFIGURATION.md`, "Bibliographic records").

## Security hardening checklist

- Keep API keys in environment variables, not in files. (`openrouter_llm.py:OpenRouterLLM.__init__`, `mcp_gateway.py:MCPGatewayClient.__init__`)
- Disable MCP gateway when not needed: `MCP_GATEWAY_ENABLE=0`. (`mcp_gateway.py:MCPGatewayClient.__init__`)
- Use local KB sources you trust; retrieval sanitizes some prompt-injection patterns but does not guarantee safety. (`autogenbook/retrieval/sanitize.py:sanitize_context_text`)
- Scientist mode patching enforces strict diff safety checks. (`autogenbook/runner/patch_apply.py:apply_unified_diff`)

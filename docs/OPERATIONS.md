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

## Before promoting: has the gateway changed a model? (E2)

The models are served by the university's gateway under names (`qwen3.8-flash-next`, `qwen4.0-35b`,
`qwen3-embedding-4b`), and what is behind a name can change without notice. Run the model-change
check before promoting a release (`docs/DEPLOY_GUIDE.md`, "Stages", step 3), and whenever output
quality seems to have moved:

```bash
# with the deployment's model settings (k8s/configmap.yaml) and the gateway key in the environment
python scripts/check_models.py              # check against the recorded baseline; exit 1 = a role regressed
python scripts/check_models.py record       # re-record the baseline (after a deliberate model change); commit it
python scripts/check_models.py --fake-llm   # the harness itself, no key, no network
```

It writes a dated report (`model-check-<UTC>.md` and `.json`, default `~/.cache/autogenbook/model-check/`)
with one verdict per role: writer, reviewer, judge, embeddings, vision.
- **unchanged**: the gateway reports what it reported before, and every measure is within its
  run-to-run noise, no two of them leaning the worse way. It means no change this suite can
  detect, not proof of the same weights: a small swap that keeps every measure within its band
  passes (a model's output is never identical twice: the first real check on an unchanged
  gateway flipped 3 citation flags and moved the judge on one of three leaves - all `unchanged`).
- **changed, within noise**: the gateway reports something else, a measure moved beyond its noise
  without getting worse, or two or more measures drifted the worse way, each within its noise.
- **regressed**: a deterministic check failed (a probe, the judge or the vision call failing
  counts), or a measure got worse beyond that noise.

A verdict carries a short qualifier: "the model changed (quantization)", "serving changed
(deployment_id)", or "beyond noise but not worse". A role that is `changed, within noise` because
its model changed deserves a look even though nothing measured got worse. The noise band of a
measure is how far the two recording runs differed, never less than one unit (one leaf, one flag,
one fact, one question), so two runs that happened to agree do not make every later one-unit move
a regression. The citation check's flips over 180 pairs are measured once, so their band is widened
to about the 95 % upper bound of a count seen once (m + 2√m).

Measured on 2026-12-26 with prod's models: a check took 7.3 minutes and 197k tokens (248 requests,
most of them embedding batches); `record` 15.1 minutes and 405k tokens. One request is in flight per
key: embeddings or reranking with a key of their own (`AUTOGENBOOK_EMBED_API_KEY`) run beside the chat requests, on that other key. The
check stops at the first 429 (exit 3, no verdict, nothing recorded) instead of waiting out a
throttled gateway the deployment shares; `record` refuses (exit 4) when a probe failed,
`/model/info` was readable in only one of its two runs, or a measurement failed (an unscored
citation pair, a failed or wrong-language tiny book, a failed judgement or description).
Local only, never in CI.

**What the gateway shows** (per configured name: `GET /models`, `GET /model/info` when the key may read
it, and one minimal request), and what a change of each field means:

| field | where | a change means |
|---|---|---|
| `upstream_model` (the model a name routes to, e.g. `mini` -> `inkling-2-mini`), `model_source` (Hugging Face repository), `quantization` | `/model/info` | **the model changed** - other weights, or the same weights at another precision |
| the response's `model`; the prompt tokens a fixed text costs; an embedding's dimension and the vectors of fixed sentences | probe request | **the model changed** (the tokens move with the tokenizer, the vectors with the embedding weights) |
| `deployment_id` | `/model/info` | **serving changed**: the gateway's entry for the name was recreated; the weights may or may not be new - the suite says whether it matters |
| `upstream_host` (a hash of the upstream `api_base`), `extra_body` (sampling the gateway adds: `max_tokens`, `repetition_penalty`), `max_input_tokens`/`max_output_tokens`, `mode`, listed | `/model/info`, `/models` | **serving changed**: another server, other limits or other sampling defaults - same weights, possibly different output |
| `system_fingerprint` | probe request | serving changed (vLLM reports none here); a field that differed between the two recording runs is not compared |

**What it cannot see:** new weights put behind the same name, repository and deployment (a new
revision of the same Hugging Face repository, a model re-uploaded in place, a server changing its
build). For an embedding model the probe vectors still catch it: a lowest cosine below the recorded
noise means other weights. For a chat model only the suite can: that silent swap is what the suite
is for.

**The suite** (recorded baseline: `scripts/bench_data/model_check/baseline.json`):
- **reviewer**: the citation check on its labelled regression set (`scripts/bench_data/citation_support`,
  180 Czech and English pairs, about 34 requests), judged by the check's own settings as a run would
  (`AUTOGENBOOK_CITATION_CHECK_*`, issue #461; prod: the single-stage check at the global effort, none).
  A deployment that turns the two-stage check on must re-record the baseline (`record`): its verdicts
  differ by design. It reports flags flipped against the baseline, compared with
  the flips between the two recording runs (the citation stream measured 1 of 23 flags flipping
  between two runs of the same model), and applies the rules of `bench_citation_support.py regress`. Also the serious issues the last review of the tiny
  book left open.
- **writer**: a tiny fixed Czech book (three leaves over the Czech bench knowledge base), written and
  reviewed by the engine. Failing any of these is a regression:
  - every section is written;
  - there is no schema failure;
  - every citation resolves;
  - every section is in Czech.

  Compared with noise: the share of sections within the page budget, the structured-output repairs,
  and the blind judge on the new sections against the recorded ones.
- **judge** (`AUTOGENBOOK_JUDGE_MODEL`, else `kimi-k3.1-pro`: another model family than the writer):
  it judges the recorded pair (the two recording runs' sections) again. This is compared
  with its recorded verdicts and with how far two judgements of that pair differed at recording.
- **embeddings**: the probe vectors (two runs of `qwen3-embedding-4b` agree to a cosine of about
  0.99983, not exactly: the band allows that, another embedding model is far below it), and dense
  recall@6 on the two bench knowledge bases (`input/bench/{cs,en}_book`). Recall is 1.0 on all four
  question sets today, so it can only show a drop.
- **vision**: the vision model describes a fixed chart (`chart.png`), and the check counts the title,
  labels and values it names.

Re-record (`record`, about twice the cost of a check) only after a model change was accepted on
purpose, and commit the new baseline with the reason.

## Docker stack

`docker compose up --build` starts six services (`docker-compose.yml`):

- `web`: nginx, the only container published to the host (`${WEB_BIND_HOST:-127.0.0.1}:${WEB_PORT:-8080}`, loopback-only by default); proxies to `api` and serves the `app/` frontend build. Also rate-limits `/api/` (`limit_req`/`limit_conn` in `app/nginx.conf.template`), since the API has no throttling of its own, per client address: the connecting peer, or - when the peer is one of `WEB_TRUSTED_PROXIES` (empty by default; on Kubernetes the ingress controller's pod network, `docs/DEPLOY_GUIDE.md` section 10) - the last address in its `X-Forwarded-For`, which `app/nginx-trusted-proxies.sh` turns into nginx's `set_real_ip_from` settings at container start (issue #327), and sets `client_max_body_size`/`proxy_request_buffering off` from its own `MAX_UPLOAD_MB` env var (rendered into the config at container start via the base nginx image's `envsubst`-on-templates entrypoint) so it never rejects an upload the API's own `MAX_UPLOAD_MB` limit would accept — nginx's undeclared default (`1m`) previously rejected any upload over 1 MB before it reached the API at all. The frontend build is served under `/app` (issue #355): `/app/`, `/app/login`, `/app/p/<id>`; `/` is the landing page (below), and every address the app had before - `/login`, `/join`, `/accounts`, `/p/...` - answers `301` (with `Cache-Control: no-store`, so no browser keeps the redirect if the image is rolled back) to the same path and query string under `/app` (the browser keeps the fragment, so one-time links handed out as `/join#<token>` still work, and the token never reaches nginx or a log). Redirects carry a path only (`absolute_redirect off`), never the container's own port; any other path is a plain `404`. The Kubernetes readiness probe asks for `/app/`. **The landing page at `/`** (issue #355) is static files, not the app: `app/scripts/build-landing.mjs` (run by `pnpm build`) writes `dist-landing/` - `en.html`, `cs.html` and `landing/` with a content-hashed stylesheet, script and the two Plus Jakarta Sans files (Latin, Latin Extended) - from `app/landing/` (the template, `texts.json` with every English and Czech text, `landing.css`, `landing.js`), the app's colour tokens (`src/index.css`, light and dark; the page follows the system theme) and the product's name (`src/lib/app-name.ts`, the one place it is written, read by the app too). nginx serves `/` as the page in the language of `?lang=` (its English / Česky links, which also set the `landing_lang` cookie for a year), else of that cookie, else of the browser's first `Accept-Language` (Czech when it starts with `cs`, English otherwise), with `Cache-Control: no-cache, private`, `Vary: Accept-Language, Cookie` and a Content-Security-Policy that allows only the site's own stylesheet, script, fonts and API (`default-src 'none'`, no inline script or style, `frame-ancestors 'none'`), plus `nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`. `/landing/*` is immutable. The page reads, switches language and links to sign-in with JavaScript off; only its request form needs the script, which posts to `POST /api/v1/access-requests` and shows the same "sent" state for every accepted answer (a separate message only for "could not reach the server" and "too many requests, wait a minute"). "Sign in" goes to `/app/`, which a signed-in visitor enters directly. `app/scripts/test-nginx-routes.sh` (CI) checks all of it against the built image. Caching policy for the frontend build: hashed `/app/assets/*` files are `Cache-Control: public, max-age=31536000, immutable` and a missing one is a real `404` (not the SPA fallback), while `index.html` - and every SPA route URL, which resolves to it - is `Cache-Control: no-cache` (always revalidated, a cheap ETag `304`), so a browser never keeps a previous deploy's `index.html` under the heuristic "fresh for 10% of its age" rule that applies when no `Cache-Control` is sent. API responses are `Cache-Control: no-store` from the API itself (`api/core/cache_headers.py:NoStoreMiddleware`) and are requested with `cache: 'no-store'` by the frontend (`app/src/api/client.ts`), so an API URL is never answered from a browser cache. (`docker-compose.yml:web`, `app/nginx.conf.template`, `app/Dockerfile`)
- `api`: FastAPI (`api/main.py:create_app`), on `frontend`+`backend`; runs `alembic -c api/alembic.ini upgrade head` before `uvicorn api.main:app` on container start, and is health-gated on `GET /api/v1/ready` (`api/presentation/routers/system.py:ready`), which checks the database through `api/core/db.py:get_session`. (`docker-compose.yml:api`)
- `worker`: the generation worker (`python -m api.worker`, `api/worker/__main__.py:main`), `backend`-only, `restart: unless-stopped`; shares the `runs_data` volume with `api` so run directories written by the worker are readable by the API. (`docker-compose.yml:worker`)
- `db`: `postgres:16-alpine`, `backend`-only, health-gated on `pg_isready`. (`docker-compose.yml:db`)
- `minio`: S3-compatible object storage, `backend`-only (no host port — uploads/downloads are proxied through `api`, not accessed directly), health-gated on `/minio/health/live`. (`docker-compose.yml:minio`)
- `minio-init`: one-shot `mc` job that creates the upload bucket; `api` and `worker` wait on its successful completion before starting. (`docker-compose.yml:minio-init`)

Named volumes: `postgres_data` (Postgres data directory), `minio_data` (object store data), `runs_data` (shared `/app/runs` run directories between `api` and `worker`), `kb_extract_cache` (`worker`-only `/app/kb_cache`: `rag_kb.py`'s content-hash-keyed cache of extracted-but-not-yet-chunked document text, deliberately outside `runs_data` so it survives `sweep_stale_work_dirs` deleting individual runs and is shared across every project/run rather than scoped to one). (`docker-compose.yml`)

Configuration for `api`/`worker` (`api/core/settings.py:Settings`) comes entirely from environment variables injected by `docker-compose.yml`, sourced from `.env` (copy `.env.example` first); containers do not read `.env` files themselves. Key variables: `DATABASE_URL`, `AUTH_JWT_SECRET`/`AUTH_TOKEN_TTL_H`/`AUTH_COOKIE_NAME`/`AUTH_COOKIE_SECURE` (`api` only, not `worker` - see **Authentication and user management** below), `S3_ENDPOINT_URL`/`S3_ACCESS_KEY`/`S3_SECRET_KEY`/`S3_BUCKET`, `RUNS_DIR`, `MAX_UPLOAD_MB`, `OUTLINE_IMPORT_MAX_MB`/`OUTLINE_IMPORT_MEMORY_MB`/`OUTLINE_IMPORT_TIMEOUT_S` (`api`-only, defaults 20/1536/60 - issue #185: the largest file `POST /outline/parse` reads, and the address space and wall time of the `python -m engine.outline` child process that parses it), `MAX_QUEUED_RUNS_PER_PROJECT` (`api`-only, default 5 - issue #134: how many `queued` runs one project may hold at once, enforced by `RunService`'s `queue_admission_blocker`), `LLM_KEY_ENCRYPTION_KEY`/`LLM_KEY_POLICY`/`LLM_USER_KEY_CONCURRENCY` (`api` and `worker` - per-user LLM keys, see **Authentication and user management** below), `KB_EXTRACT_CACHE_DIR`, `WORKER_CONCURRENCY`/`WORKER_POLL_INTERVAL_S`/`WORKER_STALE_S`/`RUN_MAX_ATTEMPTS` (worker-only: a run whose heartbeat goes stale is requeued, and each such lost claim uses one of its `RUN_MAX_ATTEMPTS` attempts - the claim after the last one fails the run with `the worker stopped <n> times while running this run (out of memory?)` instead of looping forever, issue #179; a graceful shutdown's release does not use one up), `SOURCE_JOB_CONCURRENCY`/`SOURCE_JOB_POLL_INTERVAL_S`/`SOURCE_JOB_STALE_S`/`SOURCE_JOB_MAX_ATTEMPTS`/`SOURCE_JOB_BACKOFF_BASE_S`/`SOURCE_JOB_TIMEOUT_S`/`SOURCE_JOB_UNKNOWN_KIND_CANCEL_H`/`SOURCE_JOB_RETENTION_DAYS` (upload-time source jobs, see **Source jobs** below), `FIGURES_MINE_MEMORY_MB`/`FIGURES_MINE_TIMEOUT_S` (worker-only, defaults 2048/1200 - issue #187: the address space and wall time of the `python -m engine.figures` child process the `figures` source job runs per source), `OMP_NUM_THREADS`/`OPENBLAS_NUM_THREADS` (forwarded to engine subprocesses when set; unset, every engine process runs OpenMP/OpenBLAS with one thread, because those libraries size their pools by the node's CPUs, not the container's quota - on a 128-CPU node the figure miner could not even allocate the pool under `FIGURES_MINE_MEMORY_MB`, issue #256; `engine/process.py:limit_native_threads`), `RUNS_RETENTION_DAYS`, `CLI_RUN_TIMEOUT_S`/`CLI_CANCEL_GRACE_S` (worker-only: how long a CLI subprocess run may run before being killed, and the SIGTERM→SIGKILL grace period), `REWRITE_AUTHOR_LINE` (worker-only: whether the generated document's author line is rewritten from the project's stored authors after a run completes), plus the new engine's retrieval settings `AUTOGENBOOK_EMBED_MODEL`/`AUTOGENBOOK_EMBED_BASE_URL`/`AUTOGENBOOK_EMBED_API_KEY`/`AUTOGENBOOK_EMBED_CONCURRENCY`/`AUTOGENBOOK_RERANK`/`AUTOGENBOOK_RERANK_MODEL`/`AUTOGENBOOK_RERANK_BASE_URL`/`AUTOGENBOOK_RERANK_API_KEY`/`AUTOGENBOOK_DENSE` (a dedicated embedding/rerank key bypasses the chat concurrency limiter and is never replaced by a per-user key; `docs/DEPLOY_GUIDE.md` section 4), the LLM retry settings `OPENROUTER_REQUEST_TIMEOUT_S`/`OPENROUTER_MAX_RETRIES`/`AUTOGENBOOK_LLM_RETRY_BUDGET_S` (per-request timeout, retries of any transient error, and how long a throttled or unavailable endpoint keeps being retried beyond that; default 600 s), plus the CLI's own `OPENROUTER_API_KEY`/`AUTOGENBOOK_LLM_BASE_URL`/`AUTOGENBOOK_LLM_API_KEY`/`AUTOGENBOOK_FORCE_MINI_MODEL`/`TAVILY_API_KEY`/`MCP_GATEWAY_ENABLE`/`AUTOGENBOOK_KB_OCR`/`AUTOGENBOOK_KB_OCR_LANG`, passed through to both `api` and `worker`. `AUTOGENBOOK_KB_OCR` defaults to `1` here (unlike the CLI's own default of off): the image installs `tesseract-ocr`/`poppler-utils` (`Dockerfile`) precisely so scanned/image-only PDFs attached to a project still yield KB content instead of silently contributing zero chunks. `MAX_UPLOAD_MB` is also passed to `web` (same value, so nginx's `client_max_body_size` matches the API's own limit). All of the above are in `.env.example` and/or `docker-compose.yml`'s `x-app-env`/`worker` blocks. Three more `Settings` fields exist purely as code defaults, deliberately *not* exposed as env vars in `.env.example`/compose because they describe the Docker image's own internal layout rather than a deployment choice: `CLI_ENTRYPOINT` (`main.py`), `CLI_PYTHON` (`sys.executable`, i.e. the image's own venv interpreter), and `REPO_ROOT` (computed from `api/core/settings.py`'s own file location) — the worker always invokes the CLI that ships in the same image, so overriding these would only make sense for a from-source dev setup that doesn't use Compose at all. (`.env.example`, `api/core/settings.py:Settings`, `docker-compose.yml:web`)

### Authentication and user management

Every `/api/v1` route requires a login session except `POST /auth/login` and the health/ready probes (issue #96) — an httpOnly, `SameSite=Lax` JWT cookie, 24h TTL by default (`AUTH_TOKEN_TTL_H`). There is no CORS middleware. Projects are private (issue #341): each is visible only to its owner and members, each limited by their role (`docs/WEB_API_REFERENCE.md`, **Authorization**). `PROJECT_ACCESS=observe` (default `enforce`) computes and logs every decision (`access would deny ...`, logger `api.access`) without refusing anything, for a first deploy on a live database; flip it to `enforce` in the ConfigMap and restart `api` (no code deploy).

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
- `LLM_KEY_POLICY` = `optional` (the code default and Compose's: users without a key run on the shared key) or `required` (`k8s/configmap.yaml`, so both Kubernetes stages since issue #481: everyone brings their own key). `required` needs `LLM_KEY_ENCRYPTION_KEY` - the API refuses to boot without it (both stages' Secrets have it). Under `required` a person with no key (none stored, or a deactivated account) can sign in, create and edit projects and attach sources, and is refused - `409` code `llm_key_required`, "This needs your own LLM API key. Add it in your account settings.", before any model call and before anything changes - wherever a model would be called on their behalf: a run of any kind (`POST /projects/{id}/runs`, regenerate, retry, export - not exempt: it runs as `--resume` and can still generate pending sections -, outline proposal - which then also leaves a proposal someone else is waiting for alone -, citation check, chapter summaries, text alternatives), a copilot revision or rewrite, and a proofread. (A stored key that no longer decrypts is refused by the copilot at once, and fails a run when the worker claims it, asking to set the key again.) The app says so where the person acted, with an **Account settings** action (the Run dialog blocks Start; a toast elsewhere; inline in the copilot's prompt window and on a suggestion card). The worker re-checks every run kind in case the policy changed after queueing (the run fails with that message; its toast offers Account settings too). Background work skips its model step rather than use the deployment key, and the source says why: the record lookup still asks DOI/ISBN/arXiv/title services but no model reads the file (a source left without a record shows a key icon, "No record: no usable LLM API key to read the file with", job `reason` `no_llm_key`, also for a stored key that no longer decrypts), and figures are mined without descriptions (job `reason` `no_llm_key`; the figures chip shows a key icon while the person looking has no key; a run describes the figures with its starter's key). Search in the book answers from the word index only (`index.state: unavailable`) and the app's search mode offers "Search by meaning needs your LLM API key". A run on a stored key the gateway rejects fails with "the LLM endpoint rejected an API key ... Check your key in your account settings and retry; if it is right, tell the administrator" (a dedicated embedding, rerank or vision key of the deployment would be answered the same way); a copilot suggestion on it fails with Account settings as its first action. Nothing checks a key when it is saved.
- `LLM_USER_KEY_CONCURRENCY` (default 4; `.env.example` and the ConfigMap set 3, one below the e-INFRA gateway's 4 per key, because the gateway counts a request as in flight slightly longer than the engine does): the gateway limit is per key, so at claim time the worker sets `AUTOGENBOOK_CONCURRENCY` to `max(1, LLM_USER_KEY_CONCURRENCY // (others + 1))` for a run executing with a user key, where `others` is that user's other `running` runs in any project. Runs already in flight keep the value they started with, so over-subscription is possible: the earlier run keeps its full budget until it finishes, and the engine's adaptive limiter backs off on 429 responses; runs on the shared key split the deployment's own `AUTOGENBOOK_CONCURRENCY` the same way across the runs `running` on the shared key at claim time (`max(1, N // (others + 1))`; unset leaves the CLI's default). The ConfigMap sets 3: measured on a 15-page Czech book (16 leaves, prod models), one run took 19 min 4 s at 1, 15 min 27 s at 2 and 8 min 20 s at 3, with 0 throttled requests and unchanged output (words, citations, language); with the split, a run that starts while others run on the shared key gets 1. A run keeps the budget it started with, so the worst case (a 3-run, then four more 1-runs) is 7 requests in flight on the 4-per-key gateway until the engine's adaptive limiter halves the first run on its first 429 (before: 5 x 1 = 5). Every run kind counts (a short outline proposal running at claim time leaves a book run at 1), and "on the shared key" is read from the starter's key as it is at claim time (a user who stores a key mid-run drops out of the count).
- Users manage their key in the web UI (account menu → Account settings). Admins can use `python -m api.scripts.users set-llm-key --email ...` (key from `AUTOGENBOOK_USER_LLM_KEY` or stdin/prompt, never argv) and `clear-llm-key --email ...`; `list` shows only whether a key is set and its last four characters.
- A run executing with a user key records an info event (stage `setup`, last four characters only) and a worker log line.

**Invite links (issue #348).** Project owners invite by e-mail from the members dialog: the app shows the link once and the owner hands it over. Someone without an account sets a name and password on `/join` and lands in the project with the invite's role; someone with an account signs in first. **Nothing verifies that the person who opens an invite owns its e-mail address** (there is no mail): the owner vouches for whom they hand the link to, and an invite for an address without an account creates that account. If that is not wanted, `ACCOUNT_INVITES=off` leaves account creation to administrators (owners then add existing accounts directly); an administrator can deactivate an account created by mistake. `ACCOUNT_INVITES` (default `on`) and `INVITE_TTL_H` (default 168) are plain API settings with code defaults - on Compose set them in `.env`; on Kubernetes add them to the stage's `[config]` (or `k8s/configmap.yaml`) and deploy with `--bootstrap` so the ConfigMap change reaches the stage.

**Which addresses may be invited (issue #355).** `ACCOUNT_EMAIL_DOMAINS` limits invites to addresses at the domains it lists (`k8s/configmap.yaml`: `muni.cz, mail.muni.cz`; Compose: empty, any address). An entry admits the domain and every domain under it, on a dot boundary (`muni.cz` admits `x@muni.cz`, `x@mail.muni.cz`, `x@fi.muni.cz`, not `x@evilmuni.cz` or `x@muni.cz.example.org`); a leading `=` admits that domain only (`=muni.cz, =mail.muni.cz` would admit exactly the two). Addresses are compared trimmed and lower-cased, and only an ASCII domain name matches (a look-alike Unicode letter never does). An invite outside the list answers `422 email_domain_not_allowed` and the members dialog says so before sending. The rule decides whom an invite is addressed to; as above, nothing proves that whoever opens the link owns that address. Not limited: accounts an administrator creates (the screen or `api.scripts.users`; the administrator is trusted), sharing a project with an existing account (it exists already), and accounts and invites made before the list was set. On Kubernetes the value is in the ConfigMap, so it reaches a stage with `--bootstrap`.

**Access requests (issue #355).** The public page's form posts `{displayName, email, note?}` to `POST /api/v1/access-requests` (public; the CSRF header is required like on every route). The answer is `202` with no body **whatever happens** - stored, the address already waiting, outside `ACCOUNT_EMAIL_DOMAINS`, an account with that address, `ACCESS_REQUESTS=off`, the hidden trap field (`website`) filled in, the sender already having `ACCESS_REQUEST_MAX_PER_SOURCE` (3) waiting, or `ACCESS_REQUEST_MAX_PENDING` (200) requests kept - and every answer takes at least 0.4 s (the database connection goes back to the pool before that wait), so neither the answer nor its timing tells anyone who has an account or who asked. A malformed body is a `422` whose errors never echo what was sent. Abuse limits: nginx's own zone for the route (5 a minute per visitor, burst 5, the marked `429` with `Retry-After: 60`; lookalike paths such as `/api/v1/access-requests/` are a plain `404` there, never the general `/api/` budget), a 4 KB body limit, at most one waiting request per address (by a unique index), at most `ACCESS_REQUEST_MAX_PER_SOURCE` waiting per sender (an IPv4 address or IPv6 /64, from the `X-Real-IP` nginx sets, stored only as a keyed hash in `source`), a ceiling of `ACCESS_REQUEST_MAX_PENDING` kept requests - new **or dismissed**, so dismissing does not make room, deleting does; caps are checked and the row inserted under one advisory lock, and a full table logs a warning (`access requests: N are kept...`, nothing of the request) - names up to 200 and notes up to 500 characters, one line each, without control, format or invisible characters (zero-width spaces, joiners, bidirectional marks, fillers, tags), a name with at least one letter or digit, and an ASCII address. **The form can still be filled with made-up addresses at an admitted domain** (nothing proves the sender owns one); from many networks that fills the ceiling and later requests are dropped silently until an administrator deletes the flood (one action on the accounts screen) - the warning in the API log says when. **Nothing the form sends reaches a log line**: nginx logs the route (and its 429s) with the `path_only` format (no query string, no referrer) and writes only critical error lines for it (its own refusals quote the whole request line; this also hides an "upstream unavailable" line for this route), uvicorn's access log drops its query string (`PrivateQueryFilter`), the API never logs the body (a database error is logged by its class name only), and a client's `X-Request-Id` is used only when it looks like an id (letters, digits, `.`, `_`, `-`, at most 64). Requests live in Postgres (`access_requests`, migration `0048`), not in nginx or a file. Administrators see them on the accounts screen (the count of new ones on the hub's Accounts button and the studio's account menu): **approve** creates the account and shows its one-time password link exactly as "create account" does - the administrator sends it, which is also what keeps someone who typed another person's address from getting in; an address that meanwhile has an account is approved with it and says so. **Dismiss** keeps the request, marked (it can still be approved); **delete** removes a new or dismissed request for good, one or all shown at once (its person never became a user - a deliberate exception to soft delete, so a stranger's name and address can really be removed); an approved request stays as the record of where the account came from.

**Administrators and one-time links (issue #348).** `python -m api.scripts.users set-admin --email …` (and `unset-admin`) is the only way to make an administrator; `list` shows `active,admin`. Administrators get an Accounts screen in the app: they create accounts, deactivate and reactivate them, and hand out one-time links (`<origin>/app/join#<token>`) that set a password - there is no mail, the administrator sends the link themselves. A link expires after `PASSWORD_LINK_TTL_H` (default 24), works once, and is replaced by a newer one; only its SHA-256 is stored (`account_tokens`, never deleted). `/api/v1/join` and `/api/v1/join/lookup` share nginx's `login_req` zone with the sign-in route (5 a minute, burst 5, per visitor), and that zone now answers with the marked `429` (with `Retry-After: 60`, so the app says "wait a minute" at once rather than retrying) instead of nginx's default 503. Deactivating an account (screen or CLI) ends its sessions for good and revokes its unused password links.

**Project owners and members (issue #341).** Every project has one owner (`projects.owner_id`) and any number of members, each an `editor`, `reviewer` or `reader` (`project_members`, soft-deleted on removal). Owners manage members in the app (`/api/v1/projects/{id}/members`, `docs/WEB_API_REFERENCE.md`, **Members**); `python -m api.scripts.projects` is the administrator's way to see and fix them without SQL:

```bash
docker compose run --rm api python -m api.scripts.projects list                    # every live project with its owner; --inactive-owner: only deactivated owners
docker compose run --rm api python -m api.scripts.projects members --project <id>
docker compose run --rm api python -m api.scripts.projects set-owner --project <id> --email new.owner@example.com   # the previous owner becomes an editor
docker compose run --rm api python -m api.scripts.projects share --project <id> --email someone@example.com --role reviewer
docker compose run --rm api python -m api.scripts.projects unshare --project <id> --email someone@example.com
```

Migration `0044_project_members` gives every project whose `owner_id` is NULL (created before accounts existed, including soft-deleted ones) an owner: the account `PROJECT_OWNER_FALLBACK_EMAIL` names when it is set and exists, else the starter of the project's earliest run, else the author of its earliest comment or suggestion, else the earliest-created active account. A deactivated owner stays owner. Each assignment is logged by the `migrate` job (compose) or the api pod (k8s, where the variable comes from the ConfigMap). To see beforehand what it will assign, run this read-only query on the database:

```sql
SELECT p.id, p.title, p.deleted_at IS NOT NULL AS deleted, u.email AS would_be_owner
FROM projects p
LEFT JOIN users u ON u.id = COALESCE(
  (SELECT r.started_by FROM runs r WHERE r.project_id = p.id AND r.started_by IS NOT NULL ORDER BY r.queued_at, r.id LIMIT 1),
  (SELECT c.author_id FROM node_comments c WHERE c.project_id = p.id AND c.author_id IS NOT NULL ORDER BY c.created_at, c.id LIMIT 1),
  (SELECT x.id FROM users x WHERE x.is_active ORDER BY x.created_at, x.id LIMIT 1))
WHERE p.owner_id IS NULL;
```

(`PROJECT_OWNER_FALLBACK_EMAIL`, when set, replaces every `would_be_owner`.) Migration `0046_project_owner_required` then makes `projects.owner_id` NOT NULL (the foreign key becomes RESTRICT: an owner's account cannot be deleted, only deactivated). It first runs 0044's assignment again; if a project still has no owner - only possible with no active account at all - the upgrade stops with `RuntimeError: N project(s) have no owner and there is no active account to give them to (<ids>)` and the new api pod crash-loops (the old one keeps serving during the rollout) until an account exists or `PROJECT_OWNER_FALLBACK_EMAIL` names one. Alembic runs pending migrations in one transaction, except that `0032_run_kind_plan` and `0053_run_kind_citation_check` commit what came before them (they add an enum value outside a transaction): from a database below 0032, a failure in `0046` leaves it at `0031` with 0032's enum value already added, never half-applied, and the next start resumes from there (0032 adds its value only if missing). The previous release's code serves the database meanwhile (measured from `0022` in the pre-prod check, #234). It locks `projects` (ACCESS EXCLUSIVE) and `users` (SHARE ROW EXCLUSIVE) briefly, giving up after 3 s and retrying with the next pod start if a long transaction holds them. Before deploying it, `SELECT count(*) FROM projects WHERE owner_id IS NULL;` should be 0 and `SELECT count(*) FROM users WHERE is_active;` at least 1. Migration `0045_project_collaborators`, in the release that starts checking access, makes every account that started a run, wrote a comment or suggestion, attached a source or queued a source job in a project it does not own an `editor` of it (unless it already has a membership row, live or removed; soft-deleted comments and sources count too), and gives uploads from before 0044 that a project holds as a live source to that project's owner; prune with `members` / `unshare`. Preview of what it adds:

```sql
SELECT p.id AS project, p.title, u.email AS becomes_editor
FROM (SELECT project_id, started_by AS user_id FROM runs WHERE started_by IS NOT NULL
      UNION SELECT project_id, author_id FROM node_comments WHERE author_id IS NOT NULL
      UNION SELECT project_id, requested_by FROM source_jobs WHERE requested_by IS NOT NULL
      UNION SELECT s.project_id, f.uploaded_by FROM project_sources s JOIN files f ON f.id = s.file_id
            WHERE f.uploaded_by IS NOT NULL) c
JOIN projects p ON p.id = c.project_id JOIN users u ON u.id = c.user_id
WHERE c.user_id IS DISTINCT FROM p.owner_id
  AND NOT EXISTS (SELECT 1 FROM project_members m WHERE m.project_id = c.project_id AND m.user_id = c.user_id)
ORDER BY p.title, u.email;
```

Both previews read tables of later revisions (`node_comments` from 0023, `source_jobs` from 0027, `files.uploaded_by` from 0044). On a database below them, use these instead: the owner preview without the comment line, and runs alone for the editors (at `0022` there are no comments, source jobs or members yet). The editor preview assumes every project has an owner (the first query lists none):

```sql
SELECT p.id, p.title, p.deleted_at IS NOT NULL AS deleted, u.email AS would_be_owner
FROM projects p
LEFT JOIN users u ON u.id = COALESCE(
  (SELECT r.started_by FROM runs r WHERE r.project_id = p.id AND r.started_by IS NOT NULL ORDER BY r.queued_at, r.id LIMIT 1),
  (SELECT x.id FROM users x WHERE x.is_active ORDER BY x.created_at, x.id LIMIT 1))
WHERE p.owner_id IS NULL;

SELECT p.id AS project, p.title, u.email AS becomes_editor
FROM (SELECT DISTINCT project_id, started_by AS user_id FROM runs WHERE started_by IS NOT NULL) c
JOIN projects p ON p.id = c.project_id JOIN users u ON u.id = c.user_id
WHERE c.user_id IS DISTINCT FROM p.owner_id
ORDER BY p.title, u.email;
```

The same migration adds `files.uploaded_by` and `source_jobs.requested_by`, written from then on (who uploaded a file, who queued a source job); older rows stay NULL.

`WEB_BIND_HOST=0.0.0.0` (exposing the stack beyond `localhost`) is now acceptable behind TLS, since the login guard is the real access control rather than network isolation alone; `app/nginx.conf.template` still rate-limits `/api/` generally, plus a tighter dedicated backstop on `/api/v1/auth/login` against brute-forcing the 4 accounts.

## Source jobs (upload-time background work)

Issue #175: per-source work that should happen once, right after upload (bibliography lookup first; figure mining and upload-time indexing later), is a durable queue in Postgres (`source_jobs`) processed by the `worker` alongside runs. What an operator needs to know:

- **Rebuilt tables (migration `0039_figure_tables`).** Adds `source_figures.table_rows`/`table_check` and queues one `figures` job (payload `{"backfill": "0039"}`, the first due 20 minutes after the upgrade, then one a minute) for every live source of a live project that has an active figure of kind `table`: it mines the source again (from the miner cache) and rebuilds its table pictures when `AUTOGENBOOK_TABLE_CHECK_MODEL` confirms them. Runs do not wait for it - the engine rebuilds tables it is handed without rows itself; such rows stay in the run (they are not written back), so until the source's figures job has rebuilt a table the editor shows its picture while the run's export prints the table.
- **Table pictures checked again (migration `0042_table_pictures_again`).** Issue #333 compares the two readings of a table picture as content (quote and dash variants, a leading bullet, a hyphen broken across lines and digit groups set apart by spaces are no disagreement; a comma or dot in a number always is), leaves a caption row read by one model out, allows cells up to 500 characters and keeps a table with TeX math as its picture. The migration queues one `figures` job (payload `{"backfill": "0042"}`, the first due 20 minutes after the upgrade, then one a minute) for every live source of a live project with an active table figure that has no rows, unless the source has a `figures` job queued or running already. The job mines the source again from the miner cache and checks its table pictures again; readings are cached by image and model (the checks are not part of the key), so a table read before costs no new model call. Rebuilt tables keep their rows.
- **Whose key a source job uses** (issue #341, "pays whoever starts something"): the person who queued it (`source_jobs.requested_by`: who attached the source, or re-queued the job) while they may still change the project's sources and their account is active; otherwise - jobs queued by migrations, or a requester who left or became a reviewer/reader - the project's owner (`SourceJobContext.payer`); when neither is active, the deployment key under `LLM_KEY_POLICY`. Under `LLM_KEY_POLICY=required` an editor with no key of their own gets no LLM step and no figure descriptions for their uploads, even when the owner has a key (as with their runs). Under `PROJECT_ACCESS=observe` the requester pays whatever their role. The book index's passage embeddings stay on the owner's key: nobody starts them.
- **Kinds** are registered in code (`api/application/source_job_kinds.py:SOURCE_JOB_HANDLERS`): `bibliography` (see below), `locators` (counts the pages of a PDF or slides of a PPTX source that has no `locatorCount`; it only reads the file - no look-up, no model call, the record and status stay - and is queued neither by an upload (the `bibliography` job fills the count there) nor by `POST .../jobs`; migration `0038_backfill_locator_counts` queues one, payload `{"backfill": "0038"}`, for every live uncounted PDF/PPTX source of a live project - the first due 20 minutes after the upgrade, then two seconds apart - and sets 0 on live DOCX/Markdown/text ones; a second run queues nothing, the downgrade removes the unstarted backfill jobs) and `figures` (issue #187), which mines the pictures, charts and diagrams of PDF/PPTX/DOCX and picture sources in a `python -m engine.figures` child process bounded by `FIGURES_MINE_MEMORY_MB` (the soft address-space limit; the hard limit is kept so LibreOffice can lift it for itself; a file that needs more fails the job at once) and `FIGURES_MINE_TIMEOUT_S` (the job waits for the miner to exit, then kills its process group, so nothing it started outlives it). Migration `0036_backfill_figures_jobs` queues one `figures` job (payload `{"backfill": "0036"}`) for every live source whose file the miner reads and that never had one - the sources uploaded before figures existed - due one minute apart (the claim takes the earliest due job first, so uploads made meanwhile are not stuck behind the backlog) and mined one at a time like uploads (each with its vision-description calls); a second run queues nothing, and its downgrade removes only the unstarted backfill jobs. Without descriptions the miner gets no `*_API_KEY` variables, stores images and thumbnails under `figures/<project>/<source>/` in the bucket and one `source_figures` row per figure (soft-deleted when a re-mine no longer finds it; user captions and exclusions survive re-mining). It asks the vision model (`AUTOGENBOOK_VISION_MODEL`) for descriptions only with a key usable for the job's payer under `LLM_KEY_POLICY` (see **Whose key a source job uses** above). A large PDF takes seconds to minutes; with `SOURCE_JOB_CONCURRENCY=1` other source jobs wait behind it. Attaching a source queues one job per kind that applies to its file; `POST .../sources/{id}/jobs` queues one again (`docs/WEB_API_REFERENCE.md`). A worker only claims kinds it has handlers for, so during a rolling deploy an older worker leaves new kinds alone; with no kinds registered the worker starts no source-job loops at all.
- **Separate loops.** Each worker process runs `SOURCE_JOB_CONCURRENCY` (default 1; 0 disables them on that process) source-job loops next to its `WORKER_CONCURRENCY` run slots, so a multi-hour run never delays a short job. Loops poll every `SOURCE_JOB_POLL_INTERVAL_S` (2) and claim with `FOR UPDATE SKIP LOCKED`, so any number of replicas can share the queue.
- **Retries are capped.** Every claim counts an attempt. A handler error or a timeout (`SOURCE_JOB_TIMEOUT_S`, 1800) requeues the job after `SOURCE_JOB_BACKOFF_BASE_S * 2^(attempt-1)` seconds (30, 60, ..., at most an hour) until `SOURCE_JOB_MAX_ATTEMPTS` (3, stored on each job when it is queued) is reached, then it is `failed`. A handler can fail a job at once with `PermanentSourceJobError`. The stored `error` is shown to users, so it is either a message the handler chose (`SourceJobError`) or a generic text; the full exception is only logged. A worker that dies mid-job (OOM kill, node loss) stops heartbeating; after `SOURCE_JOB_STALE_S` (120; the worker heartbeats every quarter of it) the housekeeping sweep requeues the job under the same cap ("the worker running this job was lost (n of 3 attempts)"), so a job that kills its worker every time ends `failed` instead of looping.
- **Shutdown.** On SIGTERM a loop cancels its handler and hands the job back as `queued` without using up the attempt; a handler must be idempotent, since an attempt cut short by a crash is repeated.
- **One event loop.** Handlers run on the worker's event loop next to the run slots' heartbeats; blocking work goes through `ctx.run_sync` (a thread). A warning `the event loop was blocked for N s` in the `api.application.source_jobs` log names the job whose handler blocked it. Lease and schedule timestamps use the database clock, so pod clock skew does not matter.
- **Housekeeping.** Each worker process runs the housekeeping sweep in its own loop every `WORKER_POLL_INTERVAL_S`, independently of its slots, under the fleet-wide advisory lock (see **Scaling guidance**): stale runs, stale source jobs (plus cancelling active jobs of removed sources or projects, cancelling jobs queued longer than `SOURCE_JOB_UNKNOWN_KIND_CANCEL_H` (24) whose kind no handler is registered for, and deleting finished jobs older than `SOURCE_JOB_RETENTION_DAYS` (30) that are superseded by a newer job of the same kind or belong to a removed source), stale and orphaned work directories.
- **Table**: `source_jobs` keeps one row per attempt series (a re-queue after a terminal state adds a row; the API shows the newest per kind); rows cascade with their source or project.
- **Logs**: `api.application.source_jobs` (claims, outcomes, lost leases) and `api.worker` (stale recoveries).
- **`bibliography`** (`api/application/bibliography.py`) runs for every PDF, DOCX, PPTX, MD and TXT source: it resolves the file with the engine (`engine/bibliography`: identifiers, title search, then the LLM on the deployment's mini model, with the payer's own key when they stored one) and stores the record on the source (`bibStatus`/`bibRecord`, `docs/WEB_API_REFERENCE.md`). It never overwrites a `manual` record, never replaces a record with none, and fills the legacy authors/year/DOI/URL only where they are empty. If the payer's stored key no longer decrypts, the job skips the LLM step (never the deployment key in its place). **The LLM step runs on the deployment's key whenever the payer has no key of their own - the migration's backfill included, one short mini-model call per existing source that no identifier or title search resolves.** Lookups that fail for a transient reason (network, 429/5xx, a spent rate budget) with no record found retry with backoff under the cap above; the last attempt then ends the job `succeeded` with the source `missing` and the reason as the job's `note` ("bibliographic services did not answer"), so the Sources table asks for the record instead of showing a failure; re-queue the job to try again later. An unreadable file fails at once. A scanned PDF (pages without a text layer, issue #401) has its first six and last two pages OCR'd with the options a run's KB build uses (`AUTOGENBOOK_KB_OCR`, `AUTOGENBOOK_KB_OCR_LANG`, the project's language) through the KB extractor's page cache in `KB_EXTRACT_CACHE_DIR`: a run then reads only the other pages (measured on a 47-page scan: 8 pages from the cache, 39 OCR'd; a second run reads the whole cached document). It costs about 1-1.5 s per page in the job (10-page Čapek scans took 9-12 s). When the scan gave no text to look up and no record was found, the job ends `succeeded`, the source `missing`, with `reason`/`note`: `scan` (OCR is off), `ocr_failed` (OCR failed on a page; such a reading is not cached, re-queue to try again) or `ocr_language` (no Tesseract model for the project's language: read as English). Scans attached before this were resolved without OCR and stay `missing` until their record lookup is re-queued (the record dialog's look-up-again action). Migration `0030_source_bibliography` queues one such job for every source that existed before it, so the first worker after the upgrade works through the backlog one source at a time per loop (each host is paced at one request per second). Runs stage each record as `kb/<source id>/record.csl.json` next to the file (regenerate, export and `alt_text` runs stage every source again in the reused work dir: the record and figures of each - so a record, an exclusion or a caption changed after the base run counts - and a source attached since in full, its file too, issue #466; the engine adds such a source to the base run's indexes without rebuilding the knowledge base: its citations resolve and its figures print and are drafted, its text is not searched; a source deleted since stays staged there, so the base run's citations of it still resolve; a figures sidecar that cannot be written again - images that cannot be fetched, another miner version - leaves the one there as it was) and pass `--no-bib-lookup`: the engine reads records, never looks them up. Settings: `AUTOGENBOOK_BIB_*` (`docs/CONFIGURATION.md`, "Bibliographic records"); the worker caches answers under `AUTOGENBOOK_BIB_CACHE_DIR` on the `kb_extract_cache` volume.

## Copilot revisions (in-process)

Since issue #182 the API process itself calls the engine (`engine.revise`) for the Studio copilot's "Revise" actions (`POST .../outline/{nodeId}/revisions`, `docs/WEB_API_REFERENCE.md` "Revisions and suggestions"); runs and the worker are unaffected. What an operator needs to know:

- **No extra service.** It needs the LLM settings the API container already gets (`OPENROUTER_API_KEY`/`AUTOGENBOOK_LLM_API_KEY`, `AUTOGENBOOK_LLM_BASE_URL`/`OPENROUTER_BASE_URL`, `OPENROUTER_PRICING_DISABLE`, `OPENROUTER_HTTP_REFERER`, `HTTPS_PROXY`, ...) - the same variables, parsed by the engine - and read access to `RUNS_DIR` (the `runs_data` volume) for retrieval; without that volume or a previous run the copilot works without retrieval. A user's own stored LLM key (`LLM_KEY_ENCRYPTION_KEY`) is used for their revisions.
- **Settings** (`api/core/settings.py`): `REVISION_MAX_PER_USER` (3: revisions one user may have running; one per node is fixed), `REVISION_TIMEOUT_S` (300: wall-clock limit of one job), `REVISION_MAX_INSTRUCTION_CHARS` (4000), `REVISION_LLM_CONCURRENCY` (4: parallel requests per endpoint+key in the shared client pool), `REVISION_HEARTBEAT_S` (10), `REVISION_STALE_S` (45), `REVISION_MAX_SECTION_CHARS` (60000: longer sections are revised by selection only), `REVISION_MAX_KB_BYTES` (268435456: a saved knowledge-base index above this is not loaded into the API process - the API pod has 2Gi - and the revision runs without retrieval, with a warning) `REVISION_EVENTS_KEEP_S` (300), and for the on-demand proofread (issue #200) `PROOFREAD_TIMEOUT_S` (900: wall-clock limit of one proofread job), `PROOFREAD_CONCURRENCY` (2: proofreads an API process runs at once; a chapter's sections queue behind it, and the time limit starts once a proofread holds a slot) and `PROOFREAD_MAX_SECTIONS` (20: sections one user may have waiting or being proofread; separate from `REVISION_MAX_PER_USER`, so proofreading never blocks revisions). The proofread's model is `AUTOGENBOOK_PROOFREAD_MODEL` (else the project's model) with `AUTOGENBOOK_PROOFREAD_REASONING_EFFORT`. Identifier lookups (`POST .../sources/{id}/bibliography/lookup`) also run in the API process, through one shared resolver, limited to `BIB_LOOKUP_PER_MINUTE` (20) per user and process. `docker-compose.yml` passes `REVISION_MAX_PER_USER` and `REVISION_TIMEOUT_S` through (`.env.example`); `k8s/configmap.yaml` lists the four main ones; set the others in the container environment if needed.
- **Restarts and several replicas.** Jobs live in the API process that started them. A restart fails that process's running revisions (the card shows `interrupted`; the user asks again); with several `api` replicas a replica that restarts fails the jobs of its own earlier process at once and the others notice a dead owner after `REVISION_STALE_S`. Cancel and the SSE progress stream work on any replica (they go through the database), so no sticky routing is needed. Startup recovery by host name is a no-op on Kubernetes (a replaced pod gets a fresh name; the heartbeat sweep fails its jobs after `REVISION_STALE_S` instead) and `uvicorn --workers > 1` is unsupported. Liveness is compared against the database clock, not the pods' clocks. This assumes one API process per container/pod (the image's `uvicorn` command, no `--workers`): the instance id is `<hostname>:<random>`, and a starting process treats other ids with its own hostname as dead predecessors. A rolling deploy therefore interrupts the revisions running on the replica being replaced; give long deploys a quiet moment.
- **Tables**: `revision_jobs` (one row per job: owner, heartbeat, cancel flag) and `revision_events` (progress events) are small and only grow with use; both cascade with their suggestion.
- **Logs**: failures are logged as `api.application.revisions` (provider errors are mapped to fixed messages for users; keys are never logged).

## Search in the book (worker loop, issue #292)

`POST /projects/{id}/search` (`docs/WEB_API_REFERENCE.md`) reads a passage index per project that the worker keeps current (`api/application/book_search.py:BookIndexer`):

- **What triggers it.** Nothing on the write paths: every worker process runs one book-index loop that every `BOOK_INDEX_POLL_S` (5) compares each live project's newest outline row (`max(outline_nodes.updated_at)`, deleted rows included, or the project row) with the index's `book_index_state.indexed_through`. Autosaves, runs, revisions, imports and deletes all count. A changed project is taken once it has been quiet for `BOOK_INDEX_QUIET_S` (10), or `BOOK_INDEX_MAX_DELAY_S` (60) after the loop first saw it behind (`dirty_since`), and checked once more `BOOK_INDEX_RECHECK_S` (300) after its last change (a transaction that committed late with an older timestamp). A project never indexed - every project at the first deploy - is simply due: no backfill job. A `pg_try_advisory_lock` lets one replica at a time run the loop. A pass does the words step of every due project, then embeds for at most 30 s, so fresh edits never wait behind a long backlog; a project whose step raises does not stop the others: its embedding backs off in its state row (`failures`, `retry_at`: 30 s, doubling, at most an hour, shared by every replica), a words step that raised is set aside the same way by the worker process that saw it (it costs no gateway request). The loop's clock is the worker's, the change times are the database's (`now()`): keep the clocks in sync (NTP). `BOOK_INDEX_ENABLED=0` turns it off (the search then answers from whatever is stored).
- **Words.** Only sections whose text, titles or language changed are split into passages again (`engine/retrieval/book.py`); the passages of deleted or emptied sections are dropped, with the vectors nothing uses any more; a section with text but no passage (only headings) is remembered as indexed (`bare_sections`). No gateway call. A worker process's first pass checks every live project, so a deploy that changes the splitter (`PASSAGE_VERSION`) or the tokeniser (`engine/retrieval/lexical.py:TOKENS_VERSION`, which also rebuilds the sources' BM25 cache of the next run) re-splits every section of every book, quiet ones too, CPU only; until then a search reports `building` (and a word whose tokens changed finds nothing in the passages tokenised the old way). A tokeniser change keeps each passage's digest, so every vector is reused and nothing is embedded again; a splitter change re-embeds the book.
- **Embeddings.** Passages whose indexed text has no vector are embedded in batches of 32 (`qwen3-embedding-4b`, all 2560 dimensions as float16: about 2.2 MB per 48k-word book in `book_passage_vectors`), one indexer request in flight per deployment; a short or malformed answer counts as a failure. The key is the project owner's own, else the deployment key (`LLM_KEY_POLICY=required` and no owner key: no embeddings, `embed_note = no_key`, retried every 10 minutes); a dedicated `AUTOGENBOOK_EMBED_API_KEY`/`_BASE_URL` wins, as in runs. While a run on the same (non-dedicated) key is running, one batch per key and pass, then a pause of `BOOK_INDEX_BUSY_PAUSE_S` (10) for that project - the run uses three of the gateway's four parallel requests per key. Searches are not counted against that: each search is one more request on the searching user's key (or the deployment key), as copilot revisions and proofreads are, so a user searching during their own run can briefly exceed four requests on their key (the client backs off on 429). A failed request backs off (30 s, doubling, at most an hour). A whole 420-passage book is 14 requests; an edit re-embeds only the passages it changed.
- **The search** loads a project's index into the API process (an LRU of 4 projects, reloaded when `book_index_state.version` moves) and embeds the query with the searching user's key, else the deployment key: one request per search (15 s timeout, no retries; the database connection is released first), on a fork of the copilot's shared client for that endpoint and key. This is an outbound call from the **API pod** to the LLM gateway; the API pod already makes such calls (copilot revisions, proofreads, identifier lookups) and has no egress policy, so nothing changes for the cluster, but an egress policy added to the API pod later must allow it. The worker's calls go through its existing NetworkPolicy rule to the gateway.
- **Data.** `book_index_state`, `book_passages`, `book_passage_vectors` (migration `0040_book_search`) are derived data, rebuilt from the outline; deleting them (or the downgrade) only costs re-indexing. A deleted project's rows go with it (foreign keys).

## Logging and observability

- Console and file logs go to `out_dir/logs/run.log`. (`autogenbook/logging.py:get_logger`, `autogenbook/paths.py:default_run_paths`)
- LLM usage is appended to `out_dir/llm_usage.jsonl`. (`autogenbook/llm_usage.py:log_usage`)
- Audits write `audit_report.json` when enabled. (`autogenbook/audit/latex_auditor.py:audit_latex`)
- New engine: the structured-output guard (issue #475, on by default, `AUTOGENBOOK_LLM_GUARD`) acts only when a
  structured reply at a reasoning effort degenerates. It then logs a warning event (stage `generate`, the section's
  `node_key`) in `out/events.jsonl` and the run's stdout, for example
  `[WARN] book.reviewer: the reply ran into a run of whitespace at reasoning effort low; asking once more at none` or
  `... the reply reached its 24000-token cap ...`; a broken stream logs `... the streamed reply broke (APITimeoutError);
  asking again unstreamed`. The stopped request is the ledger line with status `WhitespaceRunError` in
  `out/llm_usage.jsonl`; `run_meta.json` counts the outcomes in `stats.llm_guard` (`guarded`, `whitespace`, `capped`,
  `fell_back`, `failed`, `stream_errors`). A `failed` count means the retry at the fallback effort was cut off too: that
  request fails as a schema failure would. (`engine/llm/client.py:LLMClient._guarded`)

## Scaling guidance

Runs are single-process and synchronous; scale by running multiple independent CLI processes, each with its own `--out-dir`. (`autogenbook/pipelines/*`, `book_builder.py:generate_contents`)

**Worker parallelism (issue #134):** a project holds one `running` run plus up to `MAX_QUEUED_RUNS_PER_PROJECT` `queued` ones (`api/application/runs.py:queue_admission_blocker`), and `SqlAlchemyRunQueue.claim`'s `SELECT ... FOR UPDATE SKIP LOCKED` lets multiple worker slots/replicas claim different projects' runs concurrently without double-claiming. The Kubernetes deployment (`k8s/worker.yaml`) runs 5 single-slot replicas (`replicas: 5`, `WORKER_CONCURRENCY=1` from `autogenbook-config`) rather than 1 replica with 5 slots, so a crash or an OOM from one oversized KB build/LuaLaTeX pass only ever takes down one in-flight run, and a rolling deploy drains one pod (one run) at a time. Compose achieves the same total concurrency either by raising `WORKER_CONCURRENCY` (one container, N async slots sharing its CPU/memory) or by leaving it at 1 and running `docker compose up --scale worker=N` (N containers, real process isolation, closer to the Kubernetes shape). Either way, housekeeping (`requeue_stale`, stale source-job recovery, the stale/orphaned work-dir sweeps) is still meant to run once per poll cycle across the whole fleet, not once per replica - every worker process runs it from its own housekeeping loop (`api/worker/__main__.py:_housekeeping_loop`, independent of whether its slots are busy), and `_run_housekeeping_sweeps` wraps it in a `pg_try_advisory_lock` (Postgres only; a no-op under sqlite) on a fixed key, so only whichever replica wins the lock that cycle actually sweeps.

**Worker restarts and rolling deploys (issues #52, #179, #197):** a claimed run holds a lease that its worker renews every `WORKER_STALE_S / 10` seconds from the claim to the outcome, on a database connection of its own (`GenerationService._keep_lease`), so neither a long preparation (a large source on a slow object store) nor a long import gets a live run requeued. On SIGTERM (a rolling deploy, `docker compose stop`; Kubernetes' default grace period and compose's `stop_grace_period` are 30 s) what happens to a run depends on its phase:
- *Preparation* (work directory, source and figure staging, regenerate backups): stopped (a file write already under way in a thread still completes); the run goes back to `queued` without using up an attempt, and its log gets a `worker` event in the same transaction. If that hand-back itself fails (the database is gone), the run is left to the stale sweep like a killed worker's.
- *Generation* (the CLI): the CLI gets SIGTERM, saves what it finished and exits (SIGKILL after `CLI_CANCEL_GRACE_S`); the run goes back to `queued` the same way, with `resume` on once `structure_graph.json` exists. The next worker resumes it: finished sections are kept, the sections in flight are generated again.
- *Import* (artifact upload, outline import, the outcome): not interrupted; it normally ends well within the grace period. A worker killed before it ends leaves the run `running` until its lease is `WORKER_STALE_S` old; the run is then requeued with that attempt used, and the next claim runs the CLI with `--resume` (nothing left to generate) and imports again.
A worker that dies without SIGTERM (OOM kill, node loss) is handled like the last case in every phase.

## Backup / restore

- Preserve `--out-dir` to keep section files, structure graphs, and logs. (`autogenbook/state.py:RunContext`, `book_builder.py:generate_contents`)
- Preserve `.kb_cache` inside `--out-dir` to avoid rebuilding KBs. (`rag_kb.py:KnowledgeBase.build_from_directory`)
- In the Docker stack, also preserve the separate `kb_extract_cache` volume (`/app/kb_cache`) — the content-hash-keyed cache of extracted document text, shared across every project/run rather than scoped to one `--out-dir`. (`docker-compose.yml`, `rag_kb.py:KnowledgeBase.build_from_directory`)

## Section history (issue #364)

Every change of a section's text is kept in Postgres (`section_versions`): a run's text, an accepted
suggestion, a restore, and people's saves coalesced to one row per person and editing session
(10 minutes idle, at most an hour). A row is the size of the section's text, so a 350-page book
(about 150 sections of ~13 KB) grows by ~2 MB per full run plus its editing sessions. It is part of
the Postgres backup; there is no other store.

`SECTION_HISTORY_KEEP` (`api` and `worker`, default `0`) bounds it. `0` keeps every version forever.
`N > 0` keeps, per section, the `N` newest recorded versions (an editing session is one version; a
run's draft and review rounds, listed with its version, are not counted), plus two that are never
removed: the version holding the section's current text and the newest version a run wrote. A run's
replaced draft and review rounds go with that run's version, and those of runs without a version once
they are older than every kept version (the live review's rounds always stay). **Everything older is deleted for good** - this setting is
the one place where removing data is the point, and nothing inside the app brings it back. It applies
whenever a section gets a new version, in that write's transaction. To apply a lowered `N` to every
section at once: set it on the stage (its env file or ConfigMap override), restart `api` and `worker`,
then run `python -m api.scripts.history prune` once (`kubectl exec deploy/api -- python -m
api.scripts.history prune` on a stage; `docker compose run --rm api python -m api.scripts.history prune`
locally). A negative or non-numeric value stops the API and worker at boot.

## Notifications (issue #383)

There is no mail server; what needs a person reaches them in the app (`notifications`, one row per
recipient; who gets what is in `docs/WEB_API_REFERENCE.md`, **Notifications**). The `api` writes
them where people act (members, invites, comments, copilot suggestions), the `worker` when a run
ends. Writing one is best effort: the action is committed first, and a failure to store its
notification is logged (`notifications: could not store ...`) and costs only the notification.

**Delivery is polling.** Every signed-in tab asks `GET /api/v1/notifications/unread` once a minute
while it is visible (and when it becomes visible again); the list is read only when the bell is
opened. One poll is one indexed query over the person's unread rows, without comment texts (at most
`NOTIFICATIONS_PER_USER`), plus, for an administrator, one over the new access requests (at most
`ACCESS_REQUEST_MAX_PENDING`). 30 people with two tabs each make about one request a second.

**Retention.** `NOTIFICATIONS_KEEP_DAYS` (`api` and `worker`, default 90): older rows are never
listed, and the worker's housekeeping sweep deletes them for good. `NOTIFICATIONS_PER_USER`
(default 200): when a notification is written, its recipient's rows beyond the newest 200 are
deleted. Notifications are derived records, not anyone's work, so they are deleted rather than
soft-deleted; deleting an account deletes its notifications (`ON DELETE CASCADE`).

## Outbound hosts of the bibliographic resolver

`engine/bibliography/http.py` is the resolver's only way out, and it only talks HTTPS to a fixed allow-list:
`doi.org` (DOI content negotiation) and the registration agencies it redirects to (`api.crossref.org`,
`data.crosscite.org` for DataCite, `data.medra.org`, `japanlinkcenter.org`), `api.crossref.org` (title search),
`openlibrary.org` (ISBN), `export.arxiv.org` (arXiv API) and `api.openalex.org` (title search;
`AUTOGENBOOK_BIB_OPENALEX=0` skips it). Redirects to any other host are refused, identifiers are validated before they become part of a URL,
timeouts are 3 s connect / 8 s read, and each host gets at most one request per second (arXiv: one per 3 s) per
process. Two processes make these requests: the `worker` (the `bibliography` source job, on every upload) and the
`api` (`POST .../sources/{id}/bibliography/lookup`, when a user pastes a DOI, ISBN or arXiv id); generation runs
never do (`--no-bib-lookup`). An egress policy for both can allow exactly these hosts; `AUTOGENBOOK_BIB_LOOKUP=0` turns all of
them off (see `docs/CONFIGURATION.md`, "Bibliographic records").

## Security hardening checklist

- Keep API keys in environment variables, not in files. (`openrouter_llm.py:OpenRouterLLM.__init__`, `mcp_gateway.py:MCPGatewayClient.__init__`)
- Disable MCP gateway when not needed: `MCP_GATEWAY_ENABLE=0`. (`mcp_gateway.py:MCPGatewayClient.__init__`)
- Use local KB sources you trust; retrieval sanitizes some prompt-injection patterns but does not guarantee safety. (`autogenbook/retrieval/sanitize.py:sanitize_context_text`)
- Scientist mode patching enforces strict diff safety checks. (`autogenbook/runner/patch_apply.py:apply_unified_diff`)

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from api.domain.email_domains import EmailDomainRule

# HS256 with a secret shorter than this is trivially brute-forceable; PyJWT
# itself doesn't enforce a minimum length, so the check is ours.
_MIN_JWT_SECRET_BYTES = 32


def _default_repo_root() -> str:
    # api/core/settings.py -> api/core -> api -> repo root
    return str(Path(__file__).resolve().parents[2])


class Settings(BaseSettings):
    """Runtime configuration for the API and worker processes.

    Values come from environment variables injected by docker-compose;
    `.env` files are not read here since containers only ever see the
    variables compose explicitly passes through.
    """

    # `hide_input_in_errors`: a malformed secret (LLM_KEY_ENCRYPTION_KEY, AUTH_JWT_SECRET) must never be
    # echoed back in the boot-time ValidationError traceback.
    model_config = SettingsConfigDict(
        extra="ignore", case_sensitive=False, hide_input_in_errors=True
    )

    # No default: a hardcoded default bakes a guessable password into every
    # checkout. It's never actually relied on - `docker-compose.yml`'s
    # `x-app-env` anchor (used by both `api` and `worker`) always passes
    # `DATABASE_URL` explicitly, and `docs/DEVELOPER_GUIDE.md`'s documented
    # Alembic invocation always passes it explicitly on the command line too.
    database_url: str = Field(alias="DATABASE_URL")

    s3_endpoint_url: str = Field(default="http://minio:9000", alias="S3_ENDPOINT_URL")
    s3_access_key: str = Field(default="autogenbook", alias="S3_ACCESS_KEY")
    s3_secret_key: str = Field(default="change-this-secret", alias="S3_SECRET_KEY")
    s3_bucket: str = Field(default="autogenbook", alias="S3_BUCKET")

    # Not read by the API for anything functional - `docker-compose.yml`'s
    # `web` service alone binds this host (nginx is the only container
    # exposed to the host network; see its `ports:` comment for issue #50),
    # and forwards it here only so `default_credentials_warning` below can
    # tell whether this deployment is reachable beyond localhost.
    web_bind_host: str = Field(default="127.0.0.1", alias="WEB_BIND_HOST")

    runs_dir: str = Field(default="/app/runs", alias="RUNS_DIR")
    max_upload_mb: int = Field(default=200, alias="MAX_UPLOAD_MB")
    # Issue #185: largest file `POST /outline/parse` reads (parsed inside the
    # API process, so far below the source upload limit).
    outline_import_max_mb: int = Field(default=20, alias="OUTLINE_IMPORT_MAX_MB")
    # The file is parsed in a child process (`python -m engine.outline`) with
    # this much address space and wall time, so a hostile file (a zip bomb, a
    # PDF that crashes pdfium) can only take the child down.
    outline_import_memory_mb: int = Field(default=1536, alias="OUTLINE_IMPORT_MEMORY_MB")
    outline_import_timeout_s: float = Field(default=60.0, alias="OUTLINE_IMPORT_TIMEOUT_S")

    # Deliberately outside `runs_dir`: entries here are keyed by uploaded-file content
    # hash, not by run id, so they must survive `sweep_stale_work_dirs` deleting
    # individual runs' work directories and must be shared across every project/run
    # that happens to attach the same source file (see `rag_kb.py`'s extraction cache).
    kb_extract_cache_dir: str = Field(default="/app/kb_cache", alias="KB_EXTRACT_CACHE_DIR")

    # Issue #134: caps how many `queued` runs one project may hold at once -
    # `queue_admission_blocker` (`api/application/runs.py`) is the only
    # enforcement point; there is no schema-level backstop for this cap the
    # way `uq_runs_project_running` backstops "one running run per project",
    # since queueing several runs for one project is the whole point of the
    # feature, not a race to prevent.
    max_queued_runs_per_project: int = Field(default=5, alias="MAX_QUEUED_RUNS_PER_PROJECT")

    # Issue #341: `enforce` - a project is visible only to its owner and members, each
    # limited to what their role allows (`api.application.access`). `observe` - every
    # decision is computed and logged ("access would deny") but nothing is refused and
    # project lists are not filtered: for a first deploy on a live database.
    project_access: Literal["enforce", "observe"] = Field(default="enforce", alias="PROJECT_ACCESS")
    # Issue #348: how long a one-time password link (`/app/join#<token>`) stays usable.
    password_link_ttl_h: float = Field(default=24.0, gt=0, alias="PASSWORD_LINK_TTL_H")
    # Issue #348: whether project owners may hand out invite links (`off`: accounts come only
    # from administrators, and owners add existing accounts directly), and how long one lasts.
    account_invites: Literal["on", "off"] = Field(default="on", alias="ACCOUNT_INVITES")
    invite_ttl_h: float = Field(default=168.0, gt=0, alias="INVITE_TTL_H")
    # Issue #355: the domains whose addresses may be invited and may request access, e.g.
    # `muni.cz` (it and every domain under it) or `=muni.cz` (that domain only), separated by
    # commas or spaces; empty admits every address. `api.domain.email_domains`.
    account_email_domains: Annotated[EmailDomainRule, NoDecode] = Field(
        default_factory=EmailDomainRule, alias="ACCOUNT_EMAIL_DOMAINS"
    )
    # Issue #355: the public page's "request access" form (`POST /access-requests`). `off`: the
    # route answers as always and stores nothing. At most MAX_PENDING requests are kept (new or
    # dismissed: dismissing does not make room, deleting does), and one sender (IPv4 address or
    # IPv6 /64) has at most MAX_PER_SOURCE waiting; beyond either nothing more is stored.
    access_requests: Literal["on", "off"] = Field(default="on", alias="ACCESS_REQUESTS")
    access_request_max_pending: int = Field(default=200, ge=0, alias="ACCESS_REQUEST_MAX_PENDING")
    access_request_max_per_source: int = Field(default=3, ge=0, alias="ACCESS_REQUEST_MAX_PER_SOURCE")

    # Issue #383: in-app notifications are deleted for good once older than KEEP_DAYS (the
    # worker's housekeeping sweep, and never listed after that), and beyond each person's
    # newest PER_USER (when a new one is written).
    notifications_keep_days: int = Field(default=90, ge=1, alias="NOTIFICATIONS_KEEP_DAYS")
    notifications_per_user: int = Field(default=200, ge=1, alias="NOTIFICATIONS_PER_USER")

    worker_concurrency: int = Field(default=1, alias="WORKER_CONCURRENCY")
    worker_poll_interval_s: float = Field(default=2.0, alias="WORKER_POLL_INTERVAL_S")
    worker_stale_s: int = Field(default=300, alias="WORKER_STALE_S")
    # Attempts of a run whose worker died (stale heartbeat, e.g. OOM-killed)
    # before the next claim fails it instead of running it again: such a run
    # used to loop forever (issue #179). A graceful worker shutdown does not
    # use one up.
    run_max_attempts: int = Field(default=3, ge=1, alias="RUN_MAX_ATTEMPTS")
    runs_retention_days: int = Field(default=30, alias="RUNS_RETENTION_DAYS")
    # Issue #364: how many versions of each section's history to keep (`0`: all of them,
    # forever). Older ones are deleted for good when a section gets a new version, or by
    # `python -m api.scripts.history prune` for the whole deployment.
    section_history_keep: int = Field(default=0, ge=0, alias="SECTION_HISTORY_KEEP")

    # Issue #175: upload-time source jobs (`api.application.source_jobs`), run
    # by the worker in their own loops next to the run slots, so a long run
    # never delays a short per-source job.
    source_job_concurrency: int = Field(default=1, ge=0, alias="SOURCE_JOB_CONCURRENCY")
    source_job_poll_interval_s: float = Field(
        default=2.0, gt=0, alias="SOURCE_JOB_POLL_INTERVAL_S"
    )
    # A `running` job whose heartbeat is older than this lost its worker; the
    # housekeeping sweep requeues it (or fails it at the attempt cap). The
    # worker heartbeats every quarter of it while a handler runs.
    source_job_stale_s: float = Field(default=120.0, gt=0, alias="SOURCE_JOB_STALE_S")
    # Claims per job, counting crashes and lost workers; then `failed`.
    source_job_max_attempts: int = Field(default=3, ge=1, alias="SOURCE_JOB_MAX_ATTEMPTS")
    # Retry n waits `base * 2**(n-1)` seconds (capped at an hour).
    source_job_backoff_base_s: float = Field(
        default=30.0, ge=0, alias="SOURCE_JOB_BACKOFF_BASE_S"
    )
    # Wall-clock limit of one attempt; beyond it the attempt counts as failed.
    source_job_timeout_s: float = Field(default=1800.0, gt=0, alias="SOURCE_JOB_TIMEOUT_S")
    # Housekeeping: a job queued this long whose kind no handler is registered
    # for (removed or renamed) is cancelled; finished jobs older than the
    # retention that nobody shows (superseded, or of a deleted source) are deleted.
    source_job_unknown_kind_cancel_h: float = Field(
        default=24.0, gt=0, alias="SOURCE_JOB_UNKNOWN_KIND_CANCEL_H"
    )
    source_job_retention_days: float = Field(default=30.0, gt=0, alias="SOURCE_JOB_RETENTION_DAYS")
    # Issue #187: the `figures` source job runs `python -m engine.figures` with
    # these bounds (an address-space limit in MB, 0 = none; a wall-clock limit
    # that should stay below SOURCE_JOB_TIMEOUT_S).
    figures_mine_memory_mb: int = Field(default=2048, ge=0, alias="FIGURES_MINE_MEMORY_MB")
    figures_mine_timeout_s: float = Field(default=1200.0, gt=0, alias="FIGURES_MINE_TIMEOUT_S")
    rewrite_author_line: bool = Field(default=True, alias="REWRITE_AUTHOR_LINE")

    cli_entrypoint: str = Field(default="main.py", alias="CLI_ENTRYPOINT")
    cli_python: str = Field(default_factory=lambda: sys.executable, alias="CLI_PYTHON")
    repo_root: str = Field(default_factory=_default_repo_root, alias="REPO_ROOT")
    cli_cancel_grace_s: float = Field(default=15.0, alias="CLI_CANCEL_GRACE_S")
    # 3600s (1h) SIGKILLed any realistically-sized book run: a textbook
    # `totalPagesBudget` of 350 pages at `max_output_pages: 1.5`
    # subdivides into ~230 leaf sections, each needing several LLM calls
    # (write, review, revise) - easily several hours end to end. 21600s (6h)
    # gives that generous headroom while still bounding a truly stuck run
    # (issue #80). Still overridable via `CLI_RUN_TIMEOUT_S`.
    cli_run_timeout_s: float = Field(default=21600.0, alias="CLI_RUN_TIMEOUT_S")

    # No default: a stack that boots without a real secret would silently
    # accept every JWT signed with an empty/well-known key. Fails fast at
    # `Settings()` construction (a required field) rather than at the first
    # login attempt.
    auth_jwt_secret: str = Field(alias="AUTH_JWT_SECRET")
    # 24h, not the usual short-lived-access-token default (issue #96): a live
    # run view can hold `GET /runs/{id}/events/stream` open for up to
    # `CLI_RUN_TIMEOUT_S` (6h default), and with 4 trusted users a
    # refresh-token flow buys nothing over just living with a longer TTL.
    auth_token_ttl_h: float = Field(default=24.0, alias="AUTH_TOKEN_TTL_H")
    auth_cookie_name: str = Field(default="autogenbook_session", alias="AUTH_COOKIE_NAME")
    # `0` only for plain-http LAN dev - `localhost` counts as a secure
    # context in every browser, so compose on `127.0.0.1` keeps this `1`.
    auth_cookie_secure: bool = Field(default=True, alias="AUTH_COOKIE_SECURE")

    # Issue #128: the same env vars `openrouter_llm.py:OpenRouterLLM` reads for the CLI
    # subprocess (see `book_command.ENV_ALLOWLIST`), mirrored here so the API can (a) query the
    # configured endpoint's `GET /models` for discovery (`GET /system/models`) and (b) compute a
    # concrete default model for a project that hasn't set its own `llm_model` yet. Once a
    # project has one, these are never consulted again for that project's runs - only for new
    # projects and for the discovery endpoint.
    autogenbook_llm_base_url: str | None = Field(default=None, alias="AUTOGENBOOK_LLM_BASE_URL")
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1", alias="OPENROUTER_BASE_URL"
    )
    autogenbook_llm_api_key: str | None = Field(default=None, alias="AUTOGENBOOK_LLM_API_KEY")
    openrouter_api_key: str | None = Field(default=None, alias="OPENROUTER_API_KEY")
    autogenbook_llm_model: str | None = Field(default=None, alias="AUTOGENBOOK_LLM_MODEL")

    # Per-user LLM key: each user may store their own key (encrypted at rest with
    # this Fernet key) so their runs get their own parallel-request budget at the
    # gateway instead of sharing the deployment key's. Unset (the default) disables
    # the feature entirely - `/auth/me` reports `llm_key_configurable: false`, the
    # PUT route answers 409 and the worker never looks at stored keys. Generate one
    # with `python -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"`.
    llm_key_encryption_key: str | None = Field(default=None, alias="LLM_KEY_ENCRYPTION_KEY")
    # `optional`: a user without a stored key runs on the deployment key (as before).
    # `required`: starting a run without one is refused (409 `llm_key_required`).
    llm_key_policy: Literal["optional", "required"] = Field(
        default="optional", alias="LLM_KEY_POLICY"
    )
    # `AUTOGENBOOK_CONCURRENCY` for a run executing with a per-user key (the e-infra
    # gateway allows ~4 parallel requests per key). Runs on the shared key split
    # `AUTOGENBOOK_CONCURRENCY` (below) the same way.
    llm_user_key_concurrency: int = Field(default=4, ge=1, alias="LLM_USER_KEY_CONCURRENCY")
    # The engine's parallel-request budget on the shared deployment key (the CLI reads the same
    # variable). The worker splits it across the runs on that key that are `running` at claim
    # time, as it splits `LLM_USER_KEY_CONCURRENCY` across one user's runs; None = the CLI's
    # own default for every run.
    autogenbook_concurrency: int | None = Field(default=None, ge=1, alias="AUTOGENBOOK_CONCURRENCY")

    # Issue #292: the worker's book-index loop (`api.application.book_search`). Every poll
    # one replica checks which projects' outlines changed; a project is indexed once it has
    # been quiet for QUIET_S or its index is MAX_DELAY_S behind, and checked again RECHECK_S
    # after its last change. While a run on the same key runs, one embedding batch per
    # BUSY_PAUSE_S.
    book_index_enabled: bool = Field(default=True, alias="BOOK_INDEX_ENABLED")
    book_index_poll_s: float = Field(default=5.0, gt=0, alias="BOOK_INDEX_POLL_S")
    book_index_quiet_s: float = Field(default=10.0, ge=0, alias="BOOK_INDEX_QUIET_S")
    book_index_max_delay_s: float = Field(default=60.0, ge=0, alias="BOOK_INDEX_MAX_DELAY_S")
    book_index_recheck_s: float = Field(default=300.0, ge=0, alias="BOOK_INDEX_RECHECK_S")
    book_index_busy_pause_s: float = Field(default=10.0, ge=0, alias="BOOK_INDEX_BUSY_PAUSE_S")

    # Issue #182: in-process copilot revisions (`api/application/revisions.py`).
    # At most one running revision per outline node (enforced by a unique
    # index); these bound the rest.
    revision_max_per_user: int = Field(default=3, ge=1, alias="REVISION_MAX_PER_USER")
    # Issue #175: identifier lookups (`POST .../bibliography/lookup`) one user
    # may make per minute, per API process; they reach outside services.
    bib_lookup_per_minute: int = Field(default=20, ge=1, alias="BIB_LOOKUP_PER_MINUTE")
    # Wall-clock limit of one revision job (the model call plus retrieval and
    # diffing); the job fails with code `timeout` beyond it.
    revision_timeout_s: float = Field(default=300.0, gt=0, alias="REVISION_TIMEOUT_S")
    revision_max_instruction_chars: int = Field(
        default=4000, ge=1, alias="REVISION_MAX_INSTRUCTION_CHARS"
    )
    # Concurrent LLM requests the shared revision client pool allows per
    # endpoint+key (the engine's adaptive limiter backs off on 429 on top).
    revision_llm_concurrency: int = Field(default=4, ge=1, alias="REVISION_LLM_CONCURRENCY")
    # A job's owner refreshes its heartbeat every `revision_heartbeat_s`; any
    # replica fails a `running` suggestion whose heartbeat is older than
    # `revision_stale_s` (its process died) with code `interrupted`.
    revision_heartbeat_s: float = Field(default=10.0, gt=0, alias="REVISION_HEARTBEAT_S")
    revision_stale_s: float = Field(default=45.0, gt=0, alias="REVISION_STALE_S")
    # Safety limits: a section body above `revision_max_section_chars` is only
    # revised by selection (409 `section_too_large` for scope "section"); a
    # saved knowledge-base index above `revision_max_kb_bytes` is not loaded into
    # the API process (the revision runs without retrieval, with a warning).
    revision_max_section_chars: int = Field(
        default=60_000, ge=1, alias="REVISION_MAX_SECTION_CHARS"
    )
    revision_max_kb_bytes: int = Field(
        default=256 * 1024 * 1024, ge=0, alias="REVISION_MAX_KB_BYTES"
    )
    # Issue #200: the on-demand proofread runs as a revision job of its own
    # kind. It reads the section in chunks, so it takes longer than a revision
    # and has its own wall-clock limit; at most `proofread_concurrency` of an
    # API process's proofreads talk to the model at once (a chapter queues its
    # sections behind that).
    proofread_timeout_s: float = Field(default=900.0, gt=0, alias="PROOFREAD_TIMEOUT_S")
    proofread_concurrency: int = Field(default=2, ge=1, alias="PROOFREAD_CONCURRENCY")
    # Sections one user may have queued or running for proofreading at once
    # (a chapter request adds all of its sections). Revisions have their own
    # cap (`revision_max_per_user`), so a proofread chapter never blocks them.
    proofread_max_sections: int = Field(default=20, ge=1, alias="PROOFREAD_MAX_SECTIONS")
    # How long a finished revision's progress events are kept.
    revision_events_keep_s: float = Field(default=300.0, ge=0, alias="REVISION_EVENTS_KEEP_S")

    @field_validator("account_email_domains", mode="before")
    @classmethod
    def _parse_email_domains(cls, value: object) -> object:
        return EmailDomainRule.parse(value) if isinstance(value, str) else value

    @field_validator("autogenbook_concurrency", mode="before")
    @classmethod
    def _blank_concurrency_is_unset(cls, value: object) -> object:
        # Compose passes `AUTOGENBOOK_CONCURRENCY=` as an empty string when `.env` leaves it out.
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("llm_key_encryption_key", mode="before")
    @classmethod
    def _validate_llm_key_encryption_key(cls, value: object) -> str | None:
        # Blank means "unset": compose/k8s pass `LLM_KEY_ENCRYPTION_KEY=` through
        # as an empty string when the operator hasn't configured the feature.
        if value is None or not str(value).strip():
            return None
        key = str(value).strip()
        # Imported lazily: `api.core.secrets` is where "is this a valid Fernet key"
        # lives, and a malformed key must fail fast at boot rather than at the
        # first PUT /auth/me/llm-key (the same fail-fast stance as AUTH_JWT_SECRET).
        from api.core.secrets import validate_fernet_key

        validate_fernet_key(key)
        return key

    @model_validator(mode="after")
    def _validate_policy_needs_encryption_key(self) -> "Settings":
        # `required` without the means to store a key would lock every user out.
        if self.llm_key_policy == "required" and self.llm_key_encryption_key is None:
            raise ValueError(
                "LLM_KEY_POLICY=required needs LLM_KEY_ENCRYPTION_KEY to be set "
                "(users could not store a key otherwise)"
            )
        return self

    @field_validator("auth_jwt_secret")
    @classmethod
    def _validate_jwt_secret_length(cls, value: str) -> str:
        if len(value.encode("utf-8")) < _MIN_JWT_SECRET_BYTES:
            raise ValueError(
                f"AUTH_JWT_SECRET must be at least {_MIN_JWT_SECRET_BYTES} bytes long "
                f"(got {len(value.encode('utf-8'))}); generate one with `openssl rand -hex 32`"
            )
        return value


def llm_key_feature_enabled(settings: Settings) -> bool:
    """Whether per-user LLM keys are available on this deployment (a valid
    `LLM_KEY_ENCRYPTION_KEY` is configured)."""
    return settings.llm_key_encryption_key is not None


@lru_cache
def get_settings() -> Settings:
    return Settings()


# Mirrors `openrouter_llm.py:_FALLBACK_MODEL`/`default_model_name` without importing the CLI
# module (the CLI is an unmodified fork, issue #128's constraint) - what a fresh project's
# `llm_model` is initialized from when the deployment hasn't set `AUTOGENBOOK_LLM_MODEL`.
FALLBACK_LLM_MODEL = "openai/gpt-5-mini"
_DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def default_llm_model(settings: Settings) -> str:
    """The concrete model a new project's `llm_model` is initialized from
    (`ProjectService.create`) - `AUTOGENBOOK_LLM_MODEL` if the deployment set one,
    else `FALLBACK_LLM_MODEL`. Once a project has its own `llm_model`, this is never
    consulted again for it."""
    configured = (settings.autogenbook_llm_model or "").strip()
    return configured or FALLBACK_LLM_MODEL


def resolved_llm_base_url(settings: Settings) -> str:
    """The OpenAI-compatible base URL `GET /system/models` queries for its model list -
    `AUTOGENBOOK_LLM_BASE_URL`, then `OPENROUTER_BASE_URL`, then OpenRouter's own default."""
    return (
        (settings.autogenbook_llm_base_url or "").strip()
        or (settings.openrouter_base_url or "").strip()
        or _DEFAULT_OPENROUTER_BASE_URL
    )


def resolved_llm_api_key(settings: Settings) -> str | None:
    """The API key `GET /system/models` authenticates its `GET /models` call with -
    `OPENROUTER_API_KEY`, then `AUTOGENBOOK_LLM_API_KEY`, or `None` if neither is set (some
    OpenAI-compatible endpoints, e.g. a local LM Studio, need no key at all). Matches the CLI's
    own precedence (`openrouter_llm.py`'s `OpenRouterLLM.__init__`, `OPENROUTER_API_KEY` before
    `AUTOGENBOOK_LLM_API_KEY`) - issue #128 review, fix 8: this used to check them in the
    opposite order, so a deployment with both set could see this endpoint report a different
    model catalog than the one the CLI subprocess actually authenticates against."""
    api_key = (settings.openrouter_api_key or "").strip()
    if api_key:
        return api_key
    api_key = (settings.autogenbook_llm_api_key or "").strip()
    return api_key or None


DEFAULT_S3_SECRET_KEY = "change-this-secret"
# Loopback forms nginx's own `WEB_BIND_HOST` default/docs treat as "not
# exposed to the network" (docker-compose.yml's `web.ports` comment, issue
# #50) - kept in sync with that, not an exhaustive list of every way a host
# can mean "local only" (e.g. it doesn't special-case IPv6-mapped IPv4).
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def default_credentials_warning(settings: Settings) -> str | None:
    """Return a human-readable warning if `settings` still has the baked-in
    default S3/MinIO secret *and* the stack is bound beyond loopback (i.e.
    actually reachable from a network), or `None` if the deployment looks
    safe. A separate, explicitly-called function (not a validator) so it can
    be unit-tested directly and so the API can log rather than fail to boot -
    the default is intentionally fine for local dev.
    """
    if settings.s3_secret_key != DEFAULT_S3_SECRET_KEY:
        return None
    bind_host = settings.web_bind_host.strip().lower()
    if bind_host in _LOOPBACK_HOSTS:
        return None
    return (
        "SECURITY WARNING: S3_SECRET_KEY is still the default "
        f"({DEFAULT_S3_SECRET_KEY!r}) and WEB_BIND_HOST="
        f"{settings.web_bind_host!r} exposes this stack beyond localhost. "
        "Set a real S3_ACCESS_KEY/S3_SECRET_KEY (and MinIO's matching "
        "MINIO_ROOT_USER/MINIO_ROOT_PASSWORD) before exposing this "
        "deployment to a network."
    )

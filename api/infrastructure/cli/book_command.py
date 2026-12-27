"""Build the `main.py` (book mode) argv/env/cwd for one CLI subprocess run.

This module is the *only* place in the API that knows what command-line
flags the AutoGenBook CLI understands. `RunOptions` (`api/domain/models.py`)
is the API's own vocabulary; everything below translates it into concrete
`main.py` flags. If the CLI's flag surface changes, this is the only file
that should need to change with it.

We always run the CLI as a subprocess and never import/call it in-process,
because `main.py` and the modules it pulls in carry process-wide global
state and side effects that would leak across runs (or hang a server
process) if invoked as a library:

- `autogenbook.prompts.registry` is a single module-level dict swapped by
  `set_prompt_registry()` — concurrent or sequential in-process runs would
  clobber each other's active prompt pack.
- `autogenbook.llm_usage._OPENROUTER_USAGE_TOTALS` is a module-level dict
  that accumulates for the lifetime of the process; it is never reset
  between runs.
- `autogenbook.logging.get_logger` binds a file handler to whichever
  `out_dir` it sees first and keeps it for the life of the process.
- `mcp_gateway._GATEWAY` is a lazily-constructed singleton whose constructor
  can call `input()` when configuration is missing/ambiguous — fine for an
  interactive CLI, fatal for a server event loop.
- `main.py` sets process-wide environment variables at import time
  (`main.py:10-12`) and book-mode progress is communicated exclusively via
  `print()`, not a return value, exception, or callback.

A fresh `python main.py ...` subprocess sidesteps all of the above: it gets
its own process, its own globals, and its own stdout stream that
`subprocess_runner.py` turns into structured `RunEvent`s.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from api.domain.models import RunOptions
from engine.retrieval.ids import source_id_from_path

if TYPE_CHECKING:  # pragma: no cover - typing only
    from api.core.settings import Settings

# Environment variables forwarded from the parent (API/worker) process into
# the CLI subprocess, if present there. Everything else is dropped: the
# child gets a minimal, explicit environment rather than a full copy of the
# parent's.
ENV_ALLOWLIST: tuple[str, ...] = (
    "OPENROUTER_API_KEY",
    "AUTOGENBOOK_LLM_BASE_URL",
    "AUTOGENBOOK_LLM_API_KEY",
    "AUTOGENBOOK_LLM_MODEL",
    "AUTOGENBOOK_LLM_MINI_MODEL",
    "AUTOGENBOOK_FORCE_MINI_MODEL",
    "AUTOGENBOOK_KB_OCR",
    "AUTOGENBOOK_KB_OCR_LANG",
    "TAVILY_API_KEY",
    # Engine tuning set deployment-wide (`k8s/stages/*.toml`, ConfigMap): without these in
    # the allowlist the values never reached the `run_engine.py` subprocess, so the
    # per-replica parallelism/reasoning-effort settings were silently ignored.
    "AUTOGENBOOK_CONCURRENCY",
    "AUTOGENBOOK_LLM_REASONING_EFFORT",
    # The model that writes an answer the main model keeps giving in the wrong language.
    "AUTOGENBOOK_LLM_FALLBACK_MODEL",
    # How long a request keeps retrying a throttled/unavailable endpoint (engine/llm/retry.py).
    "AUTOGENBOOK_LLM_RETRY_BUDGET_S",
    # Engine (engine/) setting: sub-headings inside section bodies, off by default.
    "AUTOGENBOOK_BODY_HEADINGS",
    # A department's Word reference document for the .docx export's styles (issue #364).
    "AUTOGENBOOK_DOCX_REFERENCE",
    # Engine (engine/) retrieval settings. A dedicated embedding/rerank key (valid only for
    # those models, no parallel-request limit) is carried here and never overwritten by a
    # per-user chat key (see `build_command`): without it the engine falls back to the main
    # key, which is then the user's own.
    "AUTOGENBOOK_EMBED_MODEL",
    "AUTOGENBOOK_EMBED_BASE_URL",
    "AUTOGENBOOK_EMBED_API_KEY",
    "AUTOGENBOOK_EMBED_CONCURRENCY",
    "AUTOGENBOOK_RERANK",
    "AUTOGENBOOK_RERANK_MODEL",
    "AUTOGENBOOK_RERANK_BASE_URL",
    "AUTOGENBOOK_RERANK_API_KEY",
    "AUTOGENBOOK_DENSE",
    # The reviewer's own reasoning effort (review and verification, issue #249).
    "AUTOGENBOOK_REVIEWER_REASONING_EFFORT",
    # The section writer's own reasoning effort (draft, revisions, length adjustment).
    "AUTOGENBOOK_WRITER_REASONING_EFFORT",
    # The structured-output guard (on by default; issue #475): switch, whitespace run, cap, fallback effort.
    "AUTOGENBOOK_LLM_GUARD",
    "AUTOGENBOOK_LLM_GUARD_WHITESPACE_RUN",
    "AUTOGENBOOK_LLM_GUARD_MAX_TOKENS",
    "AUTOGENBOOK_LLM_GUARD_FALLBACK_EFFORT",
    # How the review loop revises: whole rewrites (default) or targeted paragraph operations (opt-in).
    "AUTOGENBOOK_REVISION_MODE",
    # The citation check's rule (issue #461): stage 1's effort, the two-stage switch, stage 2's model
    # and effort (empty: the engine's defaults, `engine/config.py:CitationCheckSettings`).
    "AUTOGENBOOK_CITATION_CHECK_REASONING_EFFORT",
    "AUTOGENBOOK_CITATION_CHECK_TWO_STAGE",
    "AUTOGENBOOK_CITATION_CHECK_SECOND_MODEL",
    "AUTOGENBOOK_CITATION_CHECK_SECOND_REASONING_EFFORT",
    "AUTOGENBOOK_CITATION_CHECK_SECOND_MAX_TOKENS",
    # A2b: the repair of unsupported citations before the reviser (on by default; `0` turns it off).
    "AUTOGENBOOK_CITATION_REPAIR",
    # ...and its opt-in second step, rewriting the sentence to its excerpt (off by default).
    "AUTOGENBOOK_CITATION_REWRITE",
    # The LLM copy-edit pass (engine.polish, issue #200).
    "AUTOGENBOOK_POLISH",
    "AUTOGENBOOK_POLISH_MODEL",
    "AUTOGENBOOK_POLISH_REASONING_EFFORT",
    "AUTOGENBOOK_POLISH_MAX_TOKENS",
    "AUTOGENBOOK_POLISH_CHUNK_WORDS",
    # Figure descriptions (engine/figures/describe.py): the image-capable model, and its own
    # endpoint/key when it is not served by the main LLM endpoint.
    "AUTOGENBOOK_VISION_MODEL",
    "AUTOGENBOOK_VISION_BASE_URL",
    "AUTOGENBOOK_VISION_API_KEY",
    # Table pictures rebuilt as tables (engine/figures/tables.py): the second vision model
    # whose transcription must agree cell for cell.
    "AUTOGENBOOK_TABLE_CHECK_MODEL",
    # Figures (issue #187): the switch that turns figure placement off.
    "AUTOGENBOOK_FIGURES",
    # OpenRouter client tuning (openrouter_llm.py) - not overridden by
    # `main.py`'s import-time env writes, so a parent-set value reaches the
    # client unlike OPENROUTER_INPUT_COST_PER_M/OPENROUTER_OUTPUT_COST_PER_M.
    "OPENROUTER_BASE_URL",
    "OPENROUTER_HTTP_REFERER",
    "OPENROUTER_X_TITLE",
    "OPENROUTER_MAX_RETRIES",
    # Per-request LLM timeout. Missing here before #181, so the ConfigMap's 900 s never reached
    # the engine subprocess, which used its 300 s default.
    "OPENROUTER_REQUEST_TIMEOUT_S",
    "OPENROUTER_PRICING_DISABLE",
    "OPENROUTER_PRICING_FUZZY",
    "OPENROUTER_PRICING_TIMEOUT",
    # Outbound proxy settings, needed for the CLI subprocess to reach the
    # LLM/Tavily endpoints from inside the worker/api container when the
    # deployment sits behind a corporate proxy.
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
    # Native thread-pool sizes (OpenMP, OpenBLAS) a deployment sets for its CPU quota; when
    # none is set the engine uses one thread (`engine/process.py:limit_native_threads`).
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "PATH",
    "HOME",
    "LANG",
)

# Variables forced regardless of the parent environment, so the child never
# blocks on stdin, never talks to the MCP gateway, and always writes
# UTF-8/unbuffered output that subprocess_runner.py can stream line by line.
FORCED_ENV: dict[str, str] = {
    "AUTOGENBOOK_NONINTERACTIVE": "1",
    # Deliberately NOT `AUTOGENBOOK_ASSUME_YES=1` (issue #79): that makes
    # `_ask_yes_no` answer *yes* everywhere, including
    # `book_pipeline.py`'s "Nahradit puvodni JSON touto revizi?"
    # (default "n") - so an `outline: "generate"` run silently replaces the
    # LLM's generated structure with its own redundancy-revision pass, with
    # no run option exposed for it and no event recording the decision.
    # `AUTOGENBOOK_NONINTERACTIVE` alone already makes every `_ask_yes_no`/
    # `_ask_text`/`_ask_choice` call fall through to its own default
    # instead of blocking on stdin.
    "MCP_GATEWAY_ENABLE": "0",
    "PYTHONUNBUFFERED": "1",
    "PYTHONUTF8": "1",
}

# Layout convention for a run's work directory. book_command owns this
# convention; whatever prepares `work_dir` (project/generation endpoints,
# out of scope for this module) must place inputs at these paths.
INPUT_FILENAME = "book_input.txt"
# Issue #384: the facts an export's statement of AI use is written from (`GenerationService`
# writes it for an export of a project that has the statement switched on).
AI_USE_FILENAME = "ai_use.json"
BOOK_STRUCTURE_FILENAME = "book_structure.json"
# Issue #185: the author's draft a `plan` run builds on, next to the spec.
PLAN_HINT_FILENAME = "plan_hint.txt"
# Issue #237: sha256 of the spec rendered from the outline as a succeeded full run left it -
# including the sub-sections the engine created, which `book_input.txt` (what the engine was
# given) lacks. Regenerate compares the current outline against this.
IMPORTED_SPEC_FILENAME = "imported_spec.sha256"
# Issue #236: the outline's structural version (`projects.outline_version`) right after a
# succeeded full run's import; an export writes the editor's text only while it is unchanged.
IMPORTED_OUTLINE_VERSION_FILENAME = "imported_outline_version"
# Issue #386: per section a citation check checks, the hash of the text it was given (in `out/`).
CHECKED_TEXTS_FILENAME = "citation_check_texts.json"
# The old CLI (`autogenbook/`): it knows no flag the new engine added after the switch.
LEGACY_ENTRYPOINT = "main.py"
OUT_DIRNAME = "out"
KB_DIRNAME = "kb"


def staged_source_path(source_id: uuid.UUID, filename: str) -> PurePosixPath:
    """Where a run stages a project source, relative to `KB_DIRNAME`: one
    directory per source, so two uploads of the same file name never collide."""
    return PurePosixPath(str(source_id), filename)


def kb_source_id(source_id: uuid.UUID, filename: str) -> str:
    """The engine's KB `source_id` of a staged project source - the
    `kb_<source_id>` prefix of every citation key of that source (the engine
    derives it from the path relative to the KB root)."""
    return source_id_from_path(Path(staged_source_path(source_id, filename)))


def engine_env(settings: "Settings", *, llm_api_key: str | None = None) -> dict[str, str]:
    """The environment of an engine subprocess (a run, or a source job such as
    figure mining): the allowlisted parent variables, `FORCED_ENV`, and the
    deployment's shared extraction cache.

    `llm_api_key` (per-user LLM key) is the already-decrypted key of the user
    the work is done for; it replaces the deployment key. Deliberately NOT
    touched: AUTOGENBOOK_EMBED_API_KEY / AUTOGENBOOK_RERANK_API_KEY - a
    configured dedicated retrieval key stays in force; when none is set the
    engine falls back to the main key, i.e. the user key. A dedicated vision
    key (AUTOGENBOOK_VISION_API_KEY) only stays when the vision role has an
    endpoint of its own (AUTOGENBOOK_VISION_BASE_URL); on the main endpoint
    the vision role uses the user's key too."""
    env: dict[str, str] = {}
    for key in ENV_ALLOWLIST:
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    env.update(FORCED_ENV)
    # Content-hash-keyed cache of extracted (pre-chunking) document text, shared across
    # every run/project on this deployment; see `rag_kb.py`'s `extract_cache_dir`.
    env["AUTOGENBOOK_KB_EXTRACT_CACHE_DIR"] = settings.kb_extract_cache_dir
    if llm_api_key:
        # Both names, because both CLI generations read them (`openrouter_llm.py` and
        # `engine/config.py`, `OPENROUTER_API_KEY` taking precedence) - setting only one
        # would let the deployment key in the other win. `OPENAI_API_KEY` is dropped so a
        # fallback to it can never resurrect a shared key.
        env["OPENROUTER_API_KEY"] = llm_api_key
        env["AUTOGENBOOK_LLM_API_KEY"] = llm_api_key
        env.pop("OPENAI_API_KEY", None)
        if not env.get("AUTOGENBOOK_VISION_BASE_URL", "").strip():
            env.pop("AUTOGENBOOK_VISION_API_KEY", None)
    return env


def build_command(
    work_dir: str | Path,
    options: RunOptions,
    settings: "Settings",
    *,
    author: str = "",
    llm_api_key: str | None = None,
    concurrency: int | None = None,
) -> tuple[list[str], dict[str, str], str]:
    """Build `(argv, env, cwd)` for one book-mode CLI subprocess run.

    `work_dir` holds this run's inputs (`book_input.txt`, an optional
    `kb/` directory) and is where `out/` (passed as `-o`) is created.
    `cwd` is deliberately the repo root, not `work_dir`: book mode resolves
    its prompt pack and audit `project_root` relative to the process's
    current directory (`autogenbook/pipelines/book_pipeline.py:550`), so all
    run-specific paths handed to the CLI must be absolute.

    `llm_api_key` (per-user LLM key) is the already-decrypted key of the user who started
    the run; when given it replaces whatever deployment key the allowlist copied from the
    parent environment. `concurrency` overrides `AUTOGENBOOK_CONCURRENCY` (a per-user key
    has its own parallel-request budget at the gateway). Both stay `None` for a run on the
    shared deployment key, which keeps the deployment's own values.
    """

    work_dir = Path(work_dir)
    out_dir = work_dir / OUT_DIRNAME
    input_path = work_dir / INPUT_FILENAME
    kb_dir = work_dir / KB_DIRNAME

    argv: list[str] = [
        str(settings.cli_python),
        str(settings.cli_entrypoint),
        "--mode",
        "book",
        "-i",
        str(input_path),
        "-o",
        str(out_dir),
    ]

    if options.outline == "project":
        argv += ["-j", BOOK_STRUCTURE_FILENAME, "--use-json"]
    elif options.outline == "generate":
        argv += ["--use-txt"]
    else:
        raise ValueError(f"Unknown RunOptions.outline: {options.outline!r}")

    if kb_dir.is_dir():
        argv += ["--kb-dir", str(kb_dir)]
    # The API owns the sources' bibliographic records (the `bibliography`
    # source job resolves them; runs stage them as sidecars,
    # `GenerationService._download_sources`): a run never looks them up.
    argv.append("--no-bib-lookup")
    if options.citation_style:
        argv += ["--citation-style", options.citation_style]
    if options.extended_reviews:
        argv.append("--extended-reviews")
    ai_use = work_dir / AI_USE_FILENAME
    if options.ai_statement and ai_use.is_file():
        argv += ["--ai-use", str(ai_use)]

    if options.output_format == "markdown":
        argv += ["--no-tex", "--no-pdf"]
    elif options.output_format == "latex":
        argv += ["--export-tex", "--no-pdf"]
    elif options.output_format == "pdf":
        argv += ["--export-tex"]
    elif options.output_format == "docx":
        argv += ["--export-docx", "--no-tex", "--no-pdf"]
    else:
        raise ValueError(f"Unknown RunOptions.output_format: {options.output_format!r}")

    if options.check_citations:
        # Issue #386: the citation check of the sections as they now stand, nothing generated.
        argv.append("--check-citations")
        if options.check_keys:
            argv += ["--check-keys", ",".join(options.check_keys)]
    if Path(str(settings.cli_entrypoint)).name != LEGACY_ENTRYPOINT:
        # Issue #449 (the new engine only): chapter summaries and key terms, a glossary.
        if options.draft_alt_texts:
            argv.append("--draft-alt-texts")
            if options.figure_keys:
                argv += ["--figure-keys", ",".join(options.figure_keys)]
        elif options.draft_digests:
            argv.append("--draft-digests")
            if options.digest_keys:
                argv += ["--digest-keys", ",".join(options.digest_keys)]
        elif options.digests:
            argv.append("--digests")
            if options.digest_keys:
                # Issue #484: a regenerate run drafts its own chapter's digest only.
                argv += ["--digest-keys", ",".join(options.digest_keys)]
    if options.plan_only:
        # Issue #185: an outline proposal, not a book.
        argv.append("--plan-only")
        if options.plan_node_key:
            argv += ["--plan-node", options.plan_node_key]
        hint = work_dir / PLAN_HINT_FILENAME
        if hint.is_file():
            argv += ["--plan-hint", str(hint)]
        if options.plan_instruction:
            # One argument: an instruction starting with "-" must not read as a flag.
            argv.append(f"--plan-instruction={options.plan_instruction}")

    if options.rebuild_kb:
        argv.append("--rebuild-kb")
    if options.resume:
        argv.append("--resume")
    if options.enable_web_rag:
        argv.append("--enable-web-rag")
    if options.audit_book:
        argv.append("--audit-book")
        if options.audit_book_mode != "warn":
            argv += ["--audit-book-mode", options.audit_book_mode]
    if options.legacy_tex:
        argv.append("--legacy-tex")
    if options.fail_fast_schema:
        argv.append("--fail-fast-schema")

    # `options.export_tex_only` has no CLI equivalent: an export-tex-only
    # re-run (issue #11) gets its effect entirely from `resume=True` plus
    # `GenerationService` not deleting any `sections/<key>.md` before
    # invoking the CLI, so it's a no-op *here*.
    #
    # `options.allow_subdivision` likewise has no flag in this argv, but it
    # is NOT a no-op overall: `GenerationService._prepare_work_dir` reads it
    # before the CLI ever runs, to decide `lock_nodes` when writing
    # `structure_graph.json` (`lock_nodes=not options.allow_subdivision`) -
    # book mode always calls `subdivide_graph` unconditionally
    # (`book_pipeline.py`), but a locked node is skipped by it. So this
    # field's effect is already baked into the graph this command's `-j`
    # flag points at by the time `build_command` runs.
    #
    # Content locks (issue #113) have no flag here either, by design: a
    # content-locked leaf's `content_locked: true` + `content_file` ride the
    # same `book_structure.json` `_prepare_work_dir` writes (with the text
    # itself under `out/locked_sections/<node id>.md`), and
    # `book_builder.py:generate_contents` honours them from there.

    env = engine_env(settings, llm_api_key=llm_api_key)
    # Issue #128: per-project/per-run model selection - this run's own resolved
    # `options.llm_model` always wins over whatever `AUTOGENBOOK_LLM_MODEL` the ENV_ALLOWLIST
    # loop in `engine_env` may have copied from the parent (API/worker) process's environment.
    if options.llm_model:
        env["AUTOGENBOOK_LLM_MODEL"] = options.llm_model
    if author.strip():
        # Issue #78: `project.authors` was never reaching the CLI -
        # `book_pipeline.py` only ever reads `g.graph["author"]` (empty for a
        # fresh graph) or falls back to an interactive prompt that
        # `AUTOGENBOOK_NONINTERACTIVE=1` turns into `""`. This env var is a
        # fallback `book_pipeline.py` checks before that prompt, so every
        # generated book/chapter carries the project's authors regardless of
        # `RunOptions.outline` (works for both `--use-json` and `--use-txt`,
        # unlike writing straight into `book_structure.json`, which only the
        # `--use-json` path would ever read).
        env["AUTOGENBOOK_BOOK_AUTHOR"] = author.strip()
    if concurrency is not None:
        env["AUTOGENBOOK_CONCURRENCY"] = str(concurrency)
    if options.check_citations or options.draft_digests or options.draft_alt_texts:
        # One request at a time: beside a run on the same key (3 of the gateway's 4 parallel
        # requests per key) a whole-book check never takes more than the last one.
        env["AUTOGENBOOK_CONCURRENCY"] = "1"

    return argv, env, str(settings.repo_root)

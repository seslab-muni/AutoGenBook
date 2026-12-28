# Engine rewrite: design and plan

Status: decided (September 2026). Owner: Patrik Procházka. Tracking: epic #158 (sub-issues #150 to #157)
on `seslab-muni/AutoGenBook`, milestone "Engine rewrite".

## 1. Decision

We are rewriting the AutoGenBook generation engine from scratch as a **new Python package that
lives next to the current CLI**, so both engines can be run on the same inputs and compared. The
**external contract stays frozen** (section 3): the FastAPI service and the web UI must not need
any change to switch engines beyond pointing `CLI_ENTRYPOINT` at the new entrypoint.

The current CLI is a fork of `pkonas/AutoGenBook`. Upstream has a single commit (June 2026) and no
activity since, so keeping the CLI mergeable with it is no longer a goal. Once the new engine wins
the side-by-side benchmark, the old engine is deleted and the GitHub fork relationship is detached
(section 9).

Non-goals for the first milestone:

- Changing the API or the frontend. Anything the new engine wants to expose beyond the contract goes
  into *additional* files or flags that the old engine simply does not produce.
- Scientist, proposal and reviewer modes. They are dropped; the old CLI stays on a git tag.
- API and frontend support for paper and presentation. The web stack only invokes `--mode book`
  today; paper and presentation are ported as CLI output types first (section 8) and wired into the
  web stack in later issues.
- Any change to `api/` or `app/` before the switch. The engine writes `events.jsonl` and supports
  streaming, but the API adopts them in a follow-up issue after the switch.

## 2. Why the current engine is slow, and what else is wrong with it

Facts, with the code they come from. These drive the design in section 4.

**Wall-clock time is dominated by strictly sequential LLM round trips.**

- Every leaf section runs, in order: writer, reviewer, reviser, reviewer again, up to two
  length-control passes, and the context-memory agent (`book_builder.py:generate_contents`,
  lines ~938-1114). That is four to seven calls per section with no concurrency anywhere.
- Sections are serialised by two data dependencies: the previous section's full text is an input to
  the writer (`n_previous_sections = 1`), and the context-memory update produced after section N is
  an input to section N+1. A forty-leaf book is therefore ~200 sequential network calls.
- The LLM client is the synchronous `openai` SDK with a 300 s timeout and a retry loop
  (`openrouter_llm.py:_chat_once`). There is no streaming, no JSON mode, and no structured
  outputs; JSON is scraped from free text and repaired with extra LLM calls (`agents/base.py`,
  up to three parse attempts plus two schema repairs per agent call).
- JSON/TXT outline generation and the "redundancy" revision pass are two more sequential calls on
  two separate client instances before any section is written.

**Quality and correctness problems that a rewrite should not carry over.**

- Usage accounting records only the *last* LLM call of each agent run; repair and retry calls are
  not itemised in `llm_usage.jsonl` (`agents/base.py:run`).
- The reviser receives the review as a Python `repr()` of a dict, not JSON (`book_builder.py:1035`).
- Final Markdown output leaves `\cite{...}` and `\footnote{Source: ...}` raw; citations are only
  resolved into a bibliography on the LaTeX path (`_apply_iso690_citations_v3`).
- The API imports citations from section Markdown by matching `[cite_key]` tokens
  (`api/application/graph_import.py:_CITATION_TOKEN_RE`), but the writer prompt asks for
  `\cite{cite_key}`. Citation import therefore silently finds nothing today.
- On `--resume`, the "previous section" list is not rebuilt from already-generated sections, so the
  first regenerated section sees `previous_sections="(none)"`.
- Agent I/O logs are keyed by a second-resolution timestamp and overwrite each other.
- `main.py` hardcodes token prices at import time, bypassing the OpenRouter pricing lookup.
- Prompts live in a process-global registry that must be set before agents are constructed;
  unknown `{placeholders}` are silently left in the prompt.
- Several code paths still call `input()`; the API works around this with environment flags.
- `book_builder.py` (4.8k lines) and `proposal_pipeline.py` (4.8k lines) are single-file monoliths;
  each mode duplicates graph, retrieval, assembly and PDF logic.

## 3. The frozen contract

This is what `api/` actually depends on today. It was derived from
`api/infrastructure/cli/{book_command,stdout_parser,subprocess_runner,artifacts}.py`,
`api/application/{runs,graph_import,book_spec}.py` and `tests/api/fake_cli.py`. The new engine
must honour every item in 3.1 to 3.5. Anything not listed here is free to change.

### 3.1 Invocation

`<CLI_PYTHON> <CLI_ENTRYPOINT> --mode book -i <work_dir>/book_input.txt -o <work_dir>/out` plus:

| Flag | When the API sends it |
|---|---|
| `-j book_structure.json --use-json` | outline mode "project" (`-j` is relative to `-o`) |
| `--use-txt` | outline mode "generate" |
| `--kb-dir <work_dir>/kb` | when the directory exists; one sub-directory per project source |
| `--no-tex --no-pdf` / `--export-tex --no-pdf` / `--export-tex` / `--export-docx --no-tex --no-pdf` | output format markdown / latex / pdf / docx (issue #364: `engine/assemble/docx.py`, from the document the PDF is built from; a failure is a warning) |
| `--resume` | retries, per-node regenerate, exports |
| `--rebuild-kb`, `--enable-web-rag`, `--audit-book [--audit-book-mode off|strict]`, `--legacy-tex`, `--fail-fast-schema` | per-run options |
| `--plan-only [--plan-node KEY] [--plan-hint FILE] [--plan-instruction TEXT]` | outline proposals (issue #185, run kind `plan`): KB, then chapters (from the spec, the hint and each source's heading map) and each chapter's sections, or only `KEY`'s sections in the `-j` structure; writes `structure_graph.json` and `plan.json` (the proposal as a draft tree, rewritten as sections arrive) and no sections |

The process is started with `cwd = repo root`, stderr merged into stdout, in its own session;
cancel is SIGTERM then SIGKILL after 15 s; the run timeout is SIGKILL after 6 h. Exit code 0 is
success, anything else is failure. The engine must therefore be **fully non-interactive** and must
flush stdout line by line.

Environment reaching the child (allow-listed by the API): `OPENROUTER_API_KEY`,
`AUTOGENBOOK_LLM_BASE_URL`, `AUTOGENBOOK_LLM_API_KEY`, `AUTOGENBOOK_LLM_MODEL`,
`AUTOGENBOOK_LLM_MINI_MODEL`, `AUTOGENBOOK_FORCE_MINI_MODEL`, `AUTOGENBOOK_KB_OCR`,
`AUTOGENBOOK_KB_OCR_LANG`, `AUTOGENBOOK_KB_EXTRACT_CACHE_DIR`, `AUTOGENBOOK_BOOK_AUTHOR`,
`TAVILY_API_KEY`, the `OPENROUTER_*` client knobs, proxy/SSL/`PATH`/`HOME`/`LANG`, and the forced
`AUTOGENBOOK_NONINTERACTIVE=1`, `MCP_GATEWAY_ENABLE=0`, `PYTHONUNBUFFERED=1`, `PYTHONUTF8=1`.

### 3.2 Inputs the API writes

- `book_input.txt`: `Title:`, `Summary:`, `Target readers:`, `Total pages:`, optional
  `Additional requirements:`; in project mode also `##`-style headings `<title> (N pages)` with
  `- ` bullets. The engine hashes this file (`input_sha256`).
- `out/book_structure.json` (project mode): top-level `title, summary, n_pages, target_readers,
  equation_frequency_level, do_consider_outline, do_consider_previous_sections,
  additional_requirements, max_depth, max_output_pages, childs[]`; per child `title, summary
  (may end with a "Writing instructions: ..." block), n_pages, needsSubdivision, childs,
  structure_locked, content_locked, content_file, kb_scope, kb_sources`.
- `out/locked_sections/<uuid>.md`: bodies of content-locked leaves, referenced by `content_file`.
- `kb/<source_id>/<filename>`: project sources. `kb_sources` entries are paths relative to `kb/`.

### 3.3 Stdout protocol

Lines are classified by prefix with `str.startswith`: `[KB]`, `[JSON]`, `[SUBDIVIDE]`, `[GEN]`,
`[MD]`, `[LATEX]`, `[PDF]`, `[RESUME]`, `[WARN]`, `[INFO]`, `[TOKENS]`, `[COST]`; anything else is
a plain log line. Python traceback shapes are promoted to error level. `[TOKENS]`/`[COST]` are
displayed only, never parsed.

Section progress is **not** taken from stdout. The API polls `out/structure_graph.json` once a
second and emits a `section` event for every node whose `content_file_path` becomes non-empty,
then uploads `sections/<key>.md` and `section_reviews/<key>*.json` for that node.

### 3.4 Files in `out/` the API reads or edits

| File | Fields the API depends on |
|---|---|
| `structure_graph.json` | `graph.input_sha256`; `nodes{key}.title/summary/n_pages/content_file_path/kb_scope/kb_sources/content_locked/structure_locked/content_file`; `edges` as `[parent, child]` rooted at `"book"`; keys `"1"`, `"1-2"`, ... in DFS order. The API **writes** into this file before regenerate/retry (clears `content_file_path`, rewrites `summary`, syncs scopes and locks). |
| `sections/<key>.md` | section body; word count and citation tokens `[cite_key]` are extracted from it |
| `section_reviews/<key>.json`, `<key>_revised.json` | `issues[] {severity, type, description, required_fix}`. Additive fields (issue #182, the importer ignores them): `quote`, `start`, `end`, `replace_from`, `replace_to` (section 4.9) |
| `section_citations/<key>.json` | Issue #367: what stands behind each citation of the finished section - `{version: 1, citations: [{start, end, span, at, keys: [{key, excerpt, verdict, reason}]}]}` (`engine/pipeline/support.py:citation_records`), one entry per marker (a cluster): its place in the section, the sentence it belongs to with the marker in it (`span`; the marker at `at`, code points), and per key as written the excerpt the check reads (the writer's excerpt under that key, else the KB chunk or page window; empty for a whole source) and the check's verdict (`supported`, `partial`, `unsupported`, null: not judged) with the judge's reason when not `supported`. Written at the end of each leaf, after the final check, before the section file, and again when a consistency patch rewrites the finished section (its citations are checked again against the excerpts this record names, so unchanged ones keep their verdict without a request); kept for a content-locked section; absent when the section cites nothing. The API stores it on the node's citations and serves it per section (`GET .../citation-evidence`) |
| `section_revisions/<key>.json` | Issue #310: one entry per revision round of the review loop - `{version: 1, rounds: [{round, before, after, summary, issues[] {number, type, severity, description, required_fix, quote, start, end, outcome: fixed\|open\|unchecked\|citation_removed, note, open_quote, open_start, open_end}, new_issues[] {type, severity, description, required_fix, quote, start, end}, kept, dropped_citations[]}]}` (`engine/pipeline/rounds.py`; offsets are code points into `before`, `open_*` and new issues' into `after`). Issue #363: `citation_removed` is an `unsupported_citation` issue the round answered by removing the citation and keeping the sentence uncited; `open_quote` is that sentence, which the review carries on as an `unsupported_claim` issue (not repeated under `new_issues`). Issue #319: `dropped_citations` are the keys the reviser invented (not in the KB and not in `before`), removed from `after` before the verifier saw it; `kept` is false for a round that left the section worse (`engine.pipeline.rounds.made_worse`: it fixed none of the serious issues it answered and introduced a serious problem whose passage `before` did not have) - the loop undoes it, the text stays `before`, and the next round, if any, starts from that `before`, answers the same review and is told what the undone attempt introduced. A round that fixed a serious issue is kept even when it broke something; what it broke is open in its review. Written only for a leaf the loop revised, reset by its draft, trimmed by a resumed revise pass. The API imports it with the review (`api/application/review_rounds.py`) |
| `kb_sources.json` | `cite_keys{}` and `rids{}` mapping to `{source_path, loc, excerpt}`; `chunks[].source_path` (parent directory = source id, used for per-source chunk counts); `sources{}` (#174): every KB file by engine `source_id`, also one without chunks, `{source_path, pages?|slides?}` |
| `kb_figures.json` | (issue #187) `version` 1, `figures[]`: a figure record (`id`, `source_id`, `rel_path`, `locator`, `number`, `label`, `caption`, `description`, `kind`, `excluded`, `credit_key`, `width`, `height`, `sha256`, `phash`, ...) plus `asset_path`, `source_path` and `credit` (section 4.10); `sources[]` (optional): every source file the figures were collected from, relative to `out/` - a run that keeps the knowledge base (an export, `--draft-alt-texts`) refreshes the figures from each source's sidecar and mines only a source not listed (issue #466). Sections place figures with `![caption](fig:<id>)` and refer to them with `[fig:<id>]`. |
| `run_meta.json` | `finished_at` (ISO, must be after the run started), `token_totals{}` and `cost_totals_usd{}` (values summed), `error` (failure text). `status` is ignored. |
| `regen_history/` | written by the API for rollback; the engine must not touch it |
| `logs/cli_stdout.log` | written by the API |

Artifact upload walks `out/` (skipping `.kb_cache/` and `*.bak`) and classifies `sections/*.md`,
`section_reviews/*.json`, `logs/*`, the known top-level JSON files, `*.bib`, `*.md`, `*.tex`,
`*.pdf`. When the book places figures, `figures/<figure id>.<png|jpg>` holds their images (the
Markdown and the LaTeX source refer to them there) and `<name>.zip` bundles the Markdown with them. The final book is found **by extension**, so its file name is free. The `**Author:**` line
of the final `.md` is rewritten by the API.

`llm_usage.jsonl`, `context_memory.json`, `agent_logs/`, `audit_report.json` and
`section_polish/<key>.json` (the copy-edit log, section 4.6) are uploaded but never parsed. Their
formats are ours to change.

### 3.5 Run kinds and resume semantics

- **Full run**: fresh work dir, no `--resume`.
- **Retry**: same work dir, `--resume`, inputs re-rendered; must skip every leaf whose section file
  exists and whose `input_sha256` matches.
- **Regenerate one node**: same work dir, `--resume`, the API has deleted `sections/<key>.md`,
  cleared that node's `content_file_path`, and possibly appended `Writing instructions: ...` to its
  `summary`. The engine must regenerate exactly that leaf, with full context from its neighbours.
- **Export**: same work dir, `--resume --export-tex [--no-pdf]`, nothing deleted; the engine must
  generate nothing and only assemble LaTeX/PDF from existing sections.
- Resume is refused (and the outline regenerated) when `graph.input_sha256` differs from the current
  input hash. This guard is relied on by the API's drift checks; keep it.

## 4. Architecture of the new engine

### 4.1 Package and entrypoint

```
engine/                      new package (python -m engine)
  cli.py                     argparse; accepts the full contract surface plus new flags
  config.py                  RunConfig: argv + env resolved once, immutable, no globals
  events.py                  EventSink: contract stdout prefixes + structured out/events.jsonl
  spec/                      book_input.txt parser; pydantic models for book_structure.json
  graph/                     DocGraph (tree + node attrs), structure_graph.json reader/writer
  llm/                       async client, structured output, retries, usage ledger, pricing
  prompts/                   own prompt pack (rewritten) + strict typed renderer
  retrieval/                 extraction (with the existing content-hash cache), chunking,
                             BM25 index, scope filters, context formatting, kb_sources.json
  agents/                    typed Agent[In, Out]: outline, subdivide, writer, reviewer,
                             reviser, length, glossary, consistency
  revision.py                engine.revise: in-process revision of one section/range (4.9)
  util/anchors.py            text-quote anchors over a section's Markdown (4.9)
  util/textdiff.py           word-level hunks in code-point offsets (4.9)
  pipeline/                  plan (task DAG), scheduler (asyncio), book stages, resume rules
  assemble/                  citations resolver, Markdown builder, pandoc -> LuaLaTeX, audit
run_engine.py                two-line shim so CLI_ENTRYPOINT can point at a file
```

`engine/` is the working name. When the old CLI is removed the package can take over the
`autogenbook` name and `main.py` becomes the shim (section 9).

### 4.2 Concurrency model

The core is `asyncio` with the `AsyncOpenAI` client. The pipeline builds an explicit **task DAG**
per run and a scheduler executes it under a global semaphore (`--concurrency N`, env
`AUTOGENBOOK_CONCURRENCY`, default 4) plus adaptive backoff: 429/503 responses halve the effective
concurrency for a cooldown window and it recovers gradually, instead of every worker sleeping and
retrying at once. The limiter learns a ceiling (`engine/llm/limiter.py`): a level throttled right
after the limiter climbed to it, or throttled twice, becomes N-1, and a 429 that names the
gateway's own limit (`Limit type: max_parallel_requests. Current limit: N`) caps it at N-1 for the
run; after ten quiet minutes the ceiling is probed one level higher (each failed probe doubles
that wait). The production provider is the e-INFRA CZ endpoint (section 4.3), which
publishes no rate limits, so the cluster default is set from the concurrency sweep in the
benchmark harness (section 6), not guessed.

Task types for book mode, in dependency order:

1. `kb.build` (CPU-bound, runs in a thread; extraction is per-file parallel).
2. `outline.generate` (only in TXT mode; the redundancy revision is folded into the same prompt
   and the result is a single structured object).
3. `subdivide(node)` for every node that needs it, level by level, siblings in parallel.
4. `glossary` (new): one call that reads the whole outline and produces the book-level
   terminology sheet, notation conventions, and audience/tone guide. This replaces the incremental
   context memory as the primary consistency mechanism and is available to every writer from the
   start.
5. `draft(leaf)`: writer with outline, glossary, sibling summaries, retrieved context. **No
   dependency on other leaves**, so all leaves run in parallel up to the concurrency limit.
6. `review(leaf)` then `revise(leaf)` then `length(leaf)`: per-leaf chain, still independent across
   leaves. Review and revision are one round by default; a second round only when the first revision
   still has a major issue.
7. `consistency` (new, sequential and cheap): reads section summaries, defined terms and citations
   from all leaves, flags duplicated coverage, contradicting definitions and dangling
   cross-references, and emits targeted patches for at most a configurable number of sections.
   This is where the old context-memory agent's value is recovered, at O(1) calls instead of O(N).
8. `assemble.markdown`, then optionally `assemble.latex` and `assemble.pdf`.

Each task persists its result the moment it finishes (section file, graph node update, review
JSON) and the graph file is written atomically. The scheduler is therefore checkpointed at task
granularity, which is what makes `--resume` and single-node regenerate correct by construction:
a resumed run rebuilds the DAG, marks tasks whose outputs exist as done, and only runs the rest.

A `--context-mode chained` option keeps the old behaviour (each leaf depends on the previous
leaf's text) so the benchmark can separate "better prompts" from "parallelism".

Expected effect: a forty-leaf book goes from ~200 sequential calls to roughly
`3 + ceil(40 / concurrency) * 3 + 2` sequential rounds, i.e. five to eight times faster
wall-clock at concurrency 4 with the same number of tokens, and fewer tokens once repair loops are
gone.

### 4.3 LLM client and structured output

- **Production provider: e-INFRA CZ** (`https://llm.ai.e-infra.cz/v1/`), an OpenAI-compatible
  Open WebUI gateway authenticated with a bearer key from `chat.ai.e-infra.cz`, hosting open models
  (gpt-oss-120b, Kimi K2.6, DeepSeek R1, Qwen 3 and others; list them via `/v1/models`). It
  publishes no rate limits or quotas and does not document structured-output support. OpenRouter
  and LM Studio remain supported through the same OpenAI-compatible client.
- One `AsyncOpenAI` client per run; base URL, key and model resolution keep the current env
  precedence (`AUTOGENBOOK_LLM_*` over `OPENROUTER_*`, `openai/gpt-5-mini` default, mini-model
  override).
- Every agent output is a pydantic model. The client asks for it with
  `response_format={"type": "json_schema", ...}` generated from the model; if the provider rejects
  that, it falls back to `json_object` mode; if that fails too, to prompt-only JSON. The chosen
  level is probed once per run and model and cached, so e-INFRA models that lack schema support do
  not pay a failed request per call. A single repair call is the last resort, and it is itemised in
  the usage ledger like any other call.
- Reasoning effort: `AUTOGENBOOK_LLM_REASONING_EFFORT` (`none`, `minimal`, `low`, `medium`, `high`,
  `xhigh`; unset by default) is sent as the OpenAI `reasoning_effort` field with every chat
  request. A model that rejects the field has it dropped for the rest of the run. On e-INFRA,
  gpt-oss-120b reasons by default (about 1,500 hidden tokens per call, reported in
  `reasoning_content` and not counted as reasoning tokens); `low` is the recommended setting.
- Cost: provider-reported cost when present; OpenRouter list prices only when the base URL is
  OpenRouter; otherwise cost is reported as unknown (null), never as a made-up number.
- Retries: transient errors only, exponential backoff with jitter; `Retry-After` (or the
  `Limit resets at` of a LiteLLM-style 429 body) is a lower bound. Every transient error is
  retried `OPENROUTER_MAX_RETRIES` times; a throttled or unavailable endpoint (429/502/503)
  beyond that for `AUTOGENBOOK_LLM_RETRY_BUDGET_S` seconds per request (default 600; copilot
  revisions at most 30). Rerank requests get the count only (the fused order is their fallback).
  Per-request timeout is configurable and defaults to 300 s as today.
- Late passes never lose text: every stage after a leaf's draft (review, revise, length) and each
  consistency patch runs through `engine/pipeline/passes.py` (`LeafText.offer` refuses an empty
  replacement; `run_pass` keeps the last accepted text when the pass fails). A failed pass is a
  warning and is listed per section in `run_meta.json` `stats.passes_skipped`; only a failed draft
  leaves a section without text, and the run error then names each such section and its cause.
- Streaming is supported by the client from day one so section text can be surfaced live later,
  but the first milestone does not depend on it.
- The usage ledger records **every** request (label, model, tokens, provider-reported cost or
  estimated cost) to `llm_usage.jsonl` and aggregates into `run_meta.json` with the contract keys.
  Prices come from the OpenRouter pricing endpoint with a cached fallback; no hardcoded rates.

### 4.4 Prompts

- A new prompt pack under `engine/prompts/<type>/`, written from scratch in our own words (see
  section 9 on licensing), one file per agent role, Markdown with a small YAML header naming its
  required placeholders.
- **All prompts are English; the output language follows the spec.** The writer is told the
  document language (detected from `book_input.txt`, overridable with `--language`) and every
  agent is instructed to keep it. Open models behave better on English instructions than on mixed
  Czech/English ones, and it keeps one prompt pack per document type.
- The renderer is strict: a missing or unknown placeholder is an error at load time, not a silent
  `{cite_key}` in the prompt. Global policy blocks are composed explicitly, not injected by magic.
- Prompt tests: every pack is loaded and rendered with sample inputs in the unit suite (replacing
  `smoke_prompts`).

### 4.5 Retrieval

Retrieval is where the new engine gains the most quality. The current KB collapses whitespace and
cuts fixed 1800-character windows (mid-sentence, across page breaks, headers and footers in every
chunk), extracts PDFs with `pypdf`, tokenises without lemmatisation (Czech inflection splits one
concept into many BM25 terms) and is lexical only, so a Czech section query against English sources
shares almost no tokens. That last case is the project's main real use.

Decided design, all behind a `Retriever` protocol:

- **Extraction**: `pypdfium2` for PDF text with block information, `pdfplumber` for tables (kept
  whole), running headers/footers removed, line-break hyphenation repaired; OCR knobs unchanged.
  PyMuPDF is not used (AGPL). Extraction reuses the existing content-hash cache directory so a
  warm `KB_EXTRACT_CACHE_DIR` stays warm.
- **Chunking**: paragraph and sentence boundaries to a token budget (default 400 tokens), never
  inside a sentence, heading path prefixed to the indexed text. Small-to-big: the retrieval unit is
  the chunk, the context handed to agents is the enclosing paragraph or section up to the budget.
- **Lexical**: `bm25s` over `simplemma`-lemmatised, accent-insensitive tokens.
- **Dense**: multilingual embeddings from the OpenAI-compatible `/v1/embeddings` endpoint. e-INFRA
  serves `qwen3-embedding-4b`, `multilingual-e5-large-instruct`, `nomic-embed-text-v2-moe`,
  `nomic-embed-text-v1.5` and `mxbai-embed-large` on vLLM. Default is `qwen3-embedding-4b`
  (strongest multilingual, 32k context, instruction-aware); the e5 and nomic-v2 models are
  benchmarked as alternatives, the two English-centric ones are not defaults. A local
  `multilingual-e5-small` is the fallback without an endpoint. Vectors are cached per content hash
  and model; brute-force cosine in NumPy, no vector database.
- **Fusion and reranking**: reciprocal rank fusion of both top-30 lists, then e-INFRA's
  `qwen3-reranker-4b` through vLLM's rerank or score endpoint (whichever the gateway proxies),
  down to `k` (default 6); listwise LLM reranking with the mini model is the fallback. The gateway
  serves the Qwen3 reranker as a bare classifier, so the client applies the model's own
  `<Instruct>/<Query>/<Document>` template (without it the reranker scored below fused order on
  every benchmark set; with it, above). Source diversification and the 6000-char context cap stay.
- **Queries**: the per-section query drops the book summary; the pipeline supplies one to three
  focused queries (section summary, glossary terms, writer/reviewer-generated queries) whose results
  are fused.
- **Unchanged observable outputs**: `rid`/`cite_key` naming, `kb_sources.json` shape,
  `kb_scope`/`kb_sources` inheritance, the `[<rid>] ... cite_key="..."` context block format, and
  the per-fingerprint index persisted under `out/.kb_cache/`.
- Web retrieval (Tavily) is a second `Retriever`; the MCP gateway is dropped.
- **Evaluation**: `scripts/bench_retrieval.py` reports recall@6 and MRR per retriever on generated
  question sets per benchmark KB, including Czech questions against English sources. Hybrid plus
  rerank must beat the old KB on every set before phase 3 merges.
- **Search in the book** (issue #292, `engine/retrieval/book.py`): the same pieces over a second
  corpus, the book's own sections. `split_passages` cuts a section's Markdown into passages (a
  paragraph, a list with the sentence introducing it, a table, a code block, a figure caption; a
  paragraph, list or table over 220 tokens between sentences, items or rows) that keep their
  character range in the section, so a hit opens at its place; citation and figure markers are not
  indexed.
  `BookSearch` fuses lemmatised BM25 and dense cosine by RRF, with two measured differences from
  source retrieval: the word side contributes only passages that hold every query word in some
  form once the embeddings ran (partial word matches pushed paraphrases down; without embeddings
  they are kept), and meaning hits need cosine 0.35 (questions the book does not answer then come
  back empty). Queries carry their own instruction, all 2560
  dimensions are kept (cutting them cost recall; float16 storage did not), and there is no
  reranker (slower and worse on both books). Measured in appendix A.7.

### 4.6 Citations and assembly

- Section Markdown uses **`[cite_key]`** as the inline citation marker. That is proper Markdown,
  it is what `graph_import.py` already parses, and it fixes the silent import bug in section 2.
  For compatibility the resolver also accepts `\cite{...}` and `\footnote{Source: RID:...}`.
- Stored Markdown stays style-neutral; the citation style is applied once, at assembly (epic #177):
  `engine/assemble/citeproc.py` renders every citation cluster of the document plus the reference
  list in one pandoc `--citeproc` call, in the `--citation-style` CSL style (`engine/styles/*.csl`,
  default the language's ISO 690 numeric style; `ieee` for papers), and the rendered text goes into
  the Markdown, so Markdown, LaTeX and PDF (and the web preview, which the API renders through the
  same function) agree. A KB marker cites its source document with the page as locator; the item is
  the source's bibliographic record (`kb_sources.json` `sources[<id>].csl`, staged by the API, or
  resolved by the engine for bare CLI runs and cached in `bib_records.json`), else a minimal item
  named after the file - those sources are listed in a warning and are audit errors in strict mode.
  `references.csl.json` and `refs.bib` (converted by pandoc) are written for download. Without pandoc
  the references are numbered per source instead. Unknown keys are reported as audit findings,
  never silently dropped.
- LaTeX is produced by pandoc from the Markdown with our own template, then compiled with
  LuaLaTeX. `pylatex` and `latex2markdown` are not used.
- The audit (unknown citations, missing figures, unsupported numeric claims) runs on the Markdown
  and writes `audit_report.json`; strict mode blocks PDF emission exactly as today.
- **The outline is the only structure.** Section bodies carry no headings of their own: the
  writer and reviser prompts say so, and `normalize_body` rewrites whatever a model
  still emits (`#` headings, standalone `**Title**` / `***Title***` lines, setext headings,
  `---` rules) into one canonical form: a run-in bold lead-in ending with a period at the start
  of the paragraph it introduces (`**Resource integration.** Value emerges ...`; `.:!?` already
  present is kept, a period is added otherwise; before a list, equation, table or code block the
  lead-in stays a paragraph of its own; rules are dropped) when the draft is cleaned. At assembly
  the headings left in a section - the author's own, typed in the Write view - are kept,
  re-leveled so the top-most starts one level below the node heading (in either direction: a body
  written for a deeper node moves up), keeping their relative depth, capped at `######`; so the
  Write view, the Markdown and the PDF show the same headings. `--body-headings` (env
  `AUTOGENBOOK_BODY_HEADINGS=1`) lets the writer use sub-headings too and keeps them when cleaning.
  Slides keep the older ATX-only rule (`lead_ins=False`): headings become standalone `**label**`
  lines and `slide_body` drops rules.
- **Typography and citation-marker repair (issue #200).** `clean_body` (and the copilot's
  `engine.revise` output) also repairs citation markers models mangle - `[**key**]`, `[*key*]`,
  `` [`key`] ``, `**[key]**`, a marker glued to the previous word (`word[key]`), which the citation
  grammar rightly does not read as markers, so they were lost - and applies
  `engine.polish.typography.normalize` for the section's language: plain characters for U+2011,
  U+202F, zero-width and soft hyphens; `„…“` (cs, sk, de) or `“…”` (en) for straight quotes; a
  spaced hyphen becomes an en dash; ascending numeric ranges (`1939-1945`, at most four digits)
  get an en dash; `...` becomes `…`; doubled spaces collapse; in Czech `k/s/z/v` are
  vocalised before the matching consonants (`ke kořenům`, `ze standardní`, `ve fázi`; not after a
  one-letter variable, `x, y a z`). Code, math (also raw `\begin{…}` environments),
  citations, figures (`![…](…)`, `[fig:<id>]`), links, URLs, HTML, headings, tables, indented code
  and blocks whose layout depends on spacing (setext headings, simple tables) are
  masked (`engine.polish.protect`) and come back byte for byte; the rules are idempotent.
  Non-breaking spaces after one-letter words are set at typesetting time by `luavlna` in the
  LaTeX templates, so the Markdown carries no invisible characters.
- **Copy-edit pass (`polish`, issue #200).** `polish` is the last per-section stage (`STAGES`,
  after `length`; book and paper - slides are not copy-edited), so it runs through the late-pass
  seam (`engine/pipeline/passes.py`): a failure keeps the text and is reported in
  `stats.passes_skipped`, and a resumed run polishes a section whose `length` stage finished. Like
  every later stage it outranks new drafts, so a started section is finished and written before
  the next one starts; it is a no-op with `--no-polish` / `AUTOGENBOOK_POLISH=0`. It sends the section's paragraphs, with every
  protected span masked as `⟦n⟧`, in chunks of about 350 words to the copy-editor model(s)
  (`AUTOGENBOOK_POLISH_MODEL`, default the mini model). The model returns minimal edits
  (`{p, find, replace, type}`, schema `CopyEdits`); `engine/polish/edits.py` accepts an edit only
  if it names one unique place in its paragraph, keeps the masked tokens whole, Markdown markup
  (list markers, escapes and strike-through included), line breaks, numbers with their sign,
  separators and unit, number words and negations (English and Czech words, contractions,
  negative prefixes), is at most 20 words and, when long, similar to what
  it replaces; the accepted edits of a section may change at most 10% of it (or 200 characters),
  and every protected span must come back byte for byte. With several models the union of their
  accepted edits applies (an overlapping edit of a later model is rejected). Applied and rejected
  edits with reasons are logged per pass in `section_polish/<key>.json` (`{"passes": [{"stage":
  "section" | "consistency", "models", "applied": [{start, end, removed, added, kind,
  paragraph}], "rejected": [...], "failed_chunks": [...]}]}`), and `run_meta.json:stats.polish`
  sums them. A consistency patch is polished again. English text names its spelling variant in
  every prompt, the writer's included: `British English` unless the spec's or `--language`'s tag
  is `en-US`. The editor's on-demand proofread is `engine.proofread` (in-process, like
  `engine.revise`): typography hunks plus copy-edit hunks over the section or a range, one hunk
  per correction with its `kind`; a range that cuts a formula or code span is widened to the whole
  span for masking; its English variant (like `engine.revise`'s) is the tag's or, without a
  region in the tag, the text's own. `scripts/bench_polish.py` measures a configuration on `input/bench/polish/` (62
  hand-annotated errors in 6 Czech sections): good and harmful edit rates (judge model), gold
  recall, tokens and time. Recall of the default in-run editor is about 30%: the pass reduces
  errors, it does not remove them all.

### 4.7 Events

The stdout prefixes in 3.3 are produced by one `EventSink`, so the protocol lives in one file.
The same sink writes `out/events.jsonl` with structured records (`ts, stage, level, node_key,
message, payload`) that the API can adopt later to replace stdout parsing and graph polling.

### 4.8 Configuration and interactivity

All settings resolve once into an immutable `RunConfig` from argv and env. There is no `input()`
anywhere; `AUTOGENBOOK_NONINTERACTIVE` and `AUTOGENBOOK_ASSUME_YES` are accepted and ignored.

### 4.9 Anchors and `engine.revise` (issue #182)

Two additions for the Studio margin workspace. Neither changes the frozen contract: they add
fields and an entry point.

**Anchors.** `engine/util/anchors.py` (pure stdlib; the API imports it too) implements the W3C
text-quote selector `{quote, prefix, suffix, start, end}` over a section's Markdown source.
Offsets are **Unicode code points** (Python `str` indices), `end` exclusive, `prefix`/`suffix` up
to 32 code points, `start`/`end` both `null` = orphaned; offsets that are not plain ints are
ignored. The rule throughout: **a false-positive match is worse than an orphan**.

* `make_anchor(text, start, end)`; `resolve_anchor(text, anchor)`; `resolve_quote(text, quote,
  *, prefix="", suffix="", fuzzy=True)`; and `resolve_anchor_detailed` / `resolve_quote_detailed`
  returning `(anchor, level)` with level in `stored | exact | whitespace | tolerant | fuzzy |
  orphan` (the anchor shape never changes).
* Ladder: stored offsets (trusted only if the quote is unique or the stored prefix/suffix agree
  there) -> exact (several: context agreement, then distance to the stored start) -> whitespace
  -> NFC -> (`resolve_quote` only) typographic tolerance: curly vs straight quotes, dashes,
  non-breaking spaces, zero-width characters, Markdown `*`/`_`/backtick markers (the span is
  widened over adjacent delimiters), surrounding quote marks and ellipses, an ellipsis for elided
  text (each segment at least 12 characters, total span at most 4x the quote + 200, exactly one
  chain) -> bounded fuzzy match -> orphan. The tolerant view also drops the engine's own `[kb_...]` /
  `[web_...]` citation markers, but keeps `*` and `_` inside math (`$...$`) and code spans; spans
  never stop inside an emphasis delimiter or between a base character and its combining marks.
* Context first. With a stored prefix/suffix, the occurrences whose surroundings still agree (at
  least 12 characters each side, or all there are) are the candidates, regardless of word
  boundaries - a sub-word anchor such as the `x` of `$x_1$` keeps its place; several agreeing: the
  one nearest the stored start; none: a short quote is orphaned, a longer one falls back to the best
  partial agreement. Without any context the quote must be unique; a repeated bare quote is
  orphaned (stored offsets alone are not evidence), except a repeated sentence of 30+ characters
  in `resolve_quote`, where the first occurrence is the same text. Short bare quotes (under 12
  characters and 3 words) must additionally sit on word boundaries, and under 4 characters need a
  stored offset. Occurrence scans are capped at 2000; beyond that only a window around the stored
  offset is searched.
* Fuzzy: quotes of 20-600 characters are aligned with `difflib` in a few regions around seed hits
  and the stored offset; the span must be within 15 % of the quote's length, snap outward to word
  boundaries and reach similarity 0.8 (anchors) / 0.85 (quotes); several about-equally similar
  places (siblings such as "Theorem 1." / "Theorem 2.") are refused unless context or the stored
  offset decides. Longer quotes are anchored by their first and last 200 characters (both must
  match, at a distance within 5 % of the quote's length; an end that misses exactly is matched
  approximately on its own, but only where the other end puts it).
* A found anchor's `quote` is the text actually matched, so `text[start:end] == quote`.

**Anchored review issues.** `ReviewIssue` gains `quote` (verbatim span, one sentence or less),
`start`, `end` and the optional literal-replacement pair `replace_from`/`replace_to`. The model
supplies only `quote` and the pair (`start`/`end` are hidden from its schema, `null` or non-string
values are coerced to `""`, and offsets a model sends anyway are dropped). The engine resolves
each quote with `resolve_quote` against the section file as it lies on disk and writes the offsets
into `section_reviews/<key>.json` and `<key>_revised.json`. This runs after every write of
`sections/<key>.md` (`BookRun._anchor_reviews`: generation, the consistency patch, and the
re-materialisation of a content lock), so the offsets always index the final text, not the draft
that was reviewed. A quote that no longer occurs gets `null` offsets; so does every issue without
a quote (offsets of another text are never kept). The quote is rewritten to the matched text; a
`replace_from`/`replace_to` pair is kept only if `replace_from` still occurs in it (adjusted to
the text's spelling), otherwise both are cleared. The offsets index the whole file
(`sections/<key>.md` has no header or front matter; `api/application/graph_import.py` reads it
unchanged into `content_markdown`). Consistency findings and the removed-citation note carry no
quote and stay unanchored. The full-run reviser sees the review without offsets and without empty
optional fields (`SectionReview.for_reviser`), so its prompt is unchanged for quote-less issues.

**`engine.revise(request, sink) -> ReviseResult`** (`engine/revision.py`, exported next to
`engine.run`) revises one section's existing text in-process: no run directory, no
`structure_graph.json`, no queue, no files. `ReviseRequest` carries the body, the free-text
instruction, typed `ReviseParams` (`more_proofs`, `more_examples`, `more_rigorous`, `shorter`,
`longer`, `cite_sources`, `fix_issues`, `address_comments`; rendered into the prompt
deterministically), a `SectionBrief` (the chapter options), `LLMSettings`, an optional
`ReviseRetrieval` (a saved `KnowledgeBase`; lexical search off the event loop) and
`allow_fuzzy_anchor`.

* `scope="section"`: the model returns the whole revised body; it is diffed against the original
  (`engine/util/textdiff.py`: hierarchical line/sentence/word diff over tokens that carry their
  trailing whitespace, with a patience fallback for repetitive blocks and a 2.5 s budget that is
  checked inside every loop; hunks are code-point offsets over the original, always reproduce the
  revision, and merged hunks stay under 400 characters. Blocks that degrade to one whole-block hunk
  are reported in `warnings`).
  A body that shrinks below half without `shorter` adds a warning (`ReviseResult.warnings`).
* `scope="range"`: the anchor is resolved first; only `stored`/`exact`/`whitespace` matches are
  accepted unless `allow_fuzzy_anchor` (otherwise `AnchorOrphaned`). The model returns only the
  replacement; the engine strips a head/tail that echoes the surrounding text, rejects a
  replacement that repeats 200+ characters from the 1500 characters around the range (fenced code
  and display math exempt; a repeated whole line is not an echo) and one that echoes the section
  marker; a replacement far longer than the range only warns. It then splices the answer in. For
  a replacement the text outside the range is verified unchanged (`startswith`/`endswith`). An
  empty replacement deletes the range: whole lines go with their line break, the next line keeps
  its indentation, the blank lines at the seam are the larger of the two sides (a table or tight
  list stays one block), inside a line only horizontal whitespace at the seam changes; the check
  there is exact too - what is dropped is the range plus whitespace at the seam, nothing else - and
  `warnings` says so.
* A code fence the model wraps around everything is removed only if it is a `markdown`/`md` fence
  or a bare one around several paragraphs of prose for a request that is not about code, and never
  when the original is itself fenced;
  CRLF line endings are kept; with a knowledge base, `\cite{}` forms become `[key]` and keys that
  are new and unknown are dropped (known = the whole original section).
* Prompts (`prompts/book/copilot_reviser.md`, `copilot_range.md`) put every user-supplied block
  between per-call random delimiters and say that only the request and requirements blocks are
  instructions; issue and comment texts are rendered on one line. The full-run `reviser.md` is
  untouched. The document brief, glossary, outline and neighbours are delimited data blocks too;
  `document_kind` must be one of `book`, `paper`, `presentation`.
* Errors: `InputError` for a bad request; everything else is a `ReviseError` carrying `.usage`:
  `AnchorOrphaned`, `ReviseConfigError` (no API key), `ReviseAuthError`, `ReviseRateLimited`,
  `ReviseTimeout`, `ReviseProviderError`, `ReviseUnusableOutput`.
* Events: stages `retrieve`, `revise`, `diff` (payload `{"phase": ...}`). Cancelling the awaiting
  task closes the client, sets the diff worker's stop flag (it ends within about 100 ms; the
  difflib call it may be inside finishes first) and emits a `revise` event with
  `payload.phase == "cancelled"` and the usage spent so far. Retrieval failures and malformed
  requests are `ReviseError` / `InputError`.

*Integration helpers.* `ReviseClientPool` shares the HTTP client, limiter and the per-model
structured-output probe between calls (`await pool.revise(request, sink)`; one pool per API
process and event loop, not thread-safe; each call keeps its own usage). Idle base clients are
bounded (`max_clients`, LRU, closed on eviction); throttle notices go to the sinks of the calls in
flight; calls that wait on a probe that failed because the endpoint is down (auth, connection,
5xx) share its failure instead of queueing a timeout each. A transport belongs to the pool. `interactive_llm_settings`
builds `LLMSettings` with the full run's environment parsing (`config.llm_settings_from_env`) and
interactive defaults (90 s, one retry, never looser than the environment's limits; model, key and
endpoint overridable per project - the environment key is never sent to a different `base_url`:
give `api_key` then; `reasoning_effort` is a parameter, not inherited). `await load_revision_retrieval(
work_dir)` loads the index a run saved under `<work_dir>/out/.kb_cache` (never builds, returns
`None` when absent or unusable) with the citation index prebuilt, cached per index file (the two
most recent; `work_dir` must be server-derived, the index is a pickle).

*Newlines.* Review offsets index the text as `Path.read_text(encoding="utf-8")` returns it
(universal newlines: `\r\n` and lone `\r` read as `\n`), which is what `graph_import` stores in
`content_markdown`; a section file that is not valid UTF-8 gets null offsets. `engine.revise`
instead indexes the string it is given, unchanged, and keeps its CRLF line endings.

### 4.10 Figures (issue #187)

`engine/figures/` mines pictures, charts and diagrams from sources:
`python -m engine.figures <file> --out <dir> [--root <kb dir>] [--describe] [--max-memory-mb N]` writes
`<dir>/figures.json` and one image per figure and prints a one-line JSON summary (`--max-memory-mb`
sets the soft address-space limit and keeps the hard one, so a helper such as LibreOffice can lift it again;
the API's `figures` source job passes `FIGURES_MINE_MEMORY_MB`). PyMuPDF is not used (AGPL).

- **PDF** (`pdf.py`, pypdfium2): every image, path and shading object's bounds (Form XObjects
  walked with their matrices) go on a coarse occupancy grid; connected groups are regions. Before
  that, a render-free pass drops page furniture (objects at the same place on >= 25% of the pages),
  shapes bleeding off the page, text-bearing background panels, glyphs drawn as paths and header/
  footer bars. Short labels touching a region join it (running-text lines never do); parts of one
  drawing separated only by white space are merged; a wide line of the neighbouring column beside
  a drawing does not join it. Regions that are small or invisible (clipped away: nothing but text
  shows when rendered) are dropped. A caption ("Figure 3.2:", "Obr. 3", "Abb. 2", ...) above or
  below is attached, the side chosen per page so that the most regions get one; a short line set
  apart from a caption (neither aligned nor centred with it) does not continue it. Boxed text, ruled tables and drawings of one to three
  paths (counted by segments, so a diagram drawn as one path is no "lone box") are kept only when
  a figure caption no other region claims sits next to them (#232: outlined flowcharts, one-path
  diagrams); with such a caption, a drawing of grey hairlines counts its strokes thickened, which
  the coarse ink measure would miss. Geometry is in the crop box within the media box (what
  pdfium renders). Each region is rendered at up to 200 dpi (long side <= 2000
  px; PNG for line art, JPEG for photographs). One page is open at a time and only the region is
  rendered (#178): peak memory is flat in the page count (~100 MB for 30 and for 300 pages).
- **PPTX/DOCX**: rendered to PDF by LibreOffice when it is installed (`render_office.py`;
  headless, own process group killed whole on timeout, scrubbed environment, hardened private
  profile; the Docker image ships it) and mined like a PDF,
  so charts, SmartArt and drawn diagrams are found (`origin` "rendered"; PPTX keeps `slide_N`,
  DOCX `figure_N` locators; never cached when rendering failed). Without LibreOffice, or when it
  fails, `office.py` takes the embedded raster pictures
  (cropped as shown) with the nearest caption-like text box (PPTX) or the following caption
  paragraph (DOCX). Uncaptioned regions that are mostly text on light cards or boxes (slide
  layouts, sidebars) are not figures.
- **Image files** (png, jpg, webp, gif, tif, bmp) are one figure each, re-encoded (metadata
  dropped, 60 MP limit); a file name made of words becomes the caption.
- **Junk filter** (`filters.py`, whole document): blank, repeated (same 64-bit dHash on >= 3
  pages: logos), duplicate, small (uncaptioned, < 3% of the page), decorative (uncaptioned on the
  first page: covers). Excluded figures stay in the manifest with their reason. At most 200 per
  source.
- **Ids** follow chunk ids: `fig_<source_id>_<page_N|slide_N|figure_N|image>_<j>`. A figure's
  credit cites `kb_<source_id>_<page_N|slide_N|chunk>_<j>`: a real chunk at the locator, or the
  reserved index 0. Results are cached by content hash under `AUTOGENBOOK_KB_EXTRACT_CACHE_DIR`
  and rebound to the current relative path on a hit.

Measured on 32 PDFs of the PA194 sources (every mined figure looked at by hand): 213 kept, about
15 of them not figures (covers and logos on inner pages, page-wide text boxes, a few ruled tables
kept as figures); 93 of the 94 captioned figures the text layer has were found. Mining a 180-page,
photo-heavy book takes about 10 s. Re-measured for #232 on 25 + 77 PA194 PDFs (every caption line
of the text layer checked by hand where no mined figure carried it): 236 of 245 captioned figures
found before, 241 after; the figures that appeared or disappeared were each looked at.

**Vision** (`describe.py`, optional): `AUTOGENBOOK_VISION_MODEL` names a model that accepts
images; each kept figure is sent once (a 1024 px JPEG with its caption and context) for a `kind`
and a short description, cached by image hash and model. Decorative or useless pictures are set
aside. Without a vision model, or with one that refuses images, figures keep their caption text.

**Placement** (book mode; `--no-figures` / `AUTOGENBOOK_FIGURES=0` turn it off): the `kb.figures`
task (after `kb.embed`) collects the figures of every KB source (`engine/figures/kb.py`: the API's
`.figures/` sidecar when it matches the file, else mined), describes them, gives each a credit key
and writes `kb_figures.json`. A section's writer is offered up to one figure per 1.5 pages (at most
3, plus one spare) by `engine/figures/select.py`: figures on the same or an adjacent page/slide as
the section's retrieved passages (language-free, so English sources serve a Czech book), refined
by embedding similarity; only figures with a caption, description or context; never a figure
reserved for or placed in another section. The writer places `![caption](fig:<id>)` as a
paragraph and refers to it with `[fig:<id>]`; `engine/figures/markers.py:check_figures` keeps
only offered ids, one placement each, and references to placed figures, after every stage that
rewrites the text (revise, length, consistency patches keep only what was placed). Every placed
figure is referred to: one the prose never names gets `([fig:<id>])` at the end of the paragraph
that introduces it, inside its final punctuation ("... soubory modelu (obr. 1.1)."); a figure with
no prose paragraph right before it is left as it is. Mined PDF crops stop 2.5 pt short of the
caption's text box (`_CAPTION_CLEARANCE`): accents and anti-aliasing reach past it.

**Assembly** (`engine/assemble/figures.py`): figures are numbered per chapter in a book ("3.2"),
labelled per language ("Obrázek 3.2", "Figure 3.2"; references "obr. 3.2", "Fig. 3.2") and
credited "Zdroj: [<credit key>]" - an ordinary citation marker that the citation step then
resolves, so the credit follows the reference style. A reference in parentheses of its own right
after a citation joins it when the style prints the citation in one parenthesis: "(9, s. 3; tab.
2.1)", "(Vargo & Lusch, 2008, p. 3; see Tab. 2.1)" (#337; `citeproc.ADJOIN_OPEN`); after a
citation in square brackets ("[9] (Tab. 2.1)") or a footnote it keeps its own. Figures of a source the user marked as their
own work get no credit. LaTeX gets pandoc figures (captions without LaTeX's own label, floats kept
within their section by `placeins`).

## 5. Testing strategy

- **Unit tests** (`tests/engine/`, pytest, no network): spec parsing, graph keys and DFS order,
  DAG construction and resume marking, scope resolution, chunking, citation resolution, event
  formatting, prompt rendering.
- **Fake LLM**: a deterministic in-process LLM that returns schema-valid objects from fixtures and
  records calls. Every pipeline test runs against it, so the whole book pipeline is exercised in
  CI in seconds.
- **Contract tests**: run the engine end to end with the fake LLM into a temp work dir and assert
  the file set, JSON fields and stdout prefixes of section 3, for each run kind (full, retry,
  regenerate, export, markdown/latex/pdf). These are the tests that let the API switch engines
  without its own suite noticing. `tests/api/fake_cli.py` stays as the API's own fixture.
- **Golden runs**: a small real book input plus a two-file KB, run with a recorded-response LLM,
  compared against committed outputs to catch accidental prompt or assembly drift.

## 6. Benchmark harness (first deliverable)

**Switch bar (decided):** the new engine must be *not worse in quality* on the benchmark books,
meaning a blind pairwise judge win rate not significantly below 50% and no regression on the
deterministic metrics, with zero contract-test failures and a green API end-to-end suite. Speed is
the expected bonus, not a gate.

`scripts/bench_engines.py` runs both engines on the same input, KB and model, and writes a
comparison table:

- Wall-clock time, number of LLM requests, prompt/completion tokens, cost.
- Deterministic quality metrics: page-budget adherence per section, share of citation tokens that
  resolve, unknown-citation count, duplicated-paragraph rate across sections, heading structure
  matching the outline, and `language_findings_per_1k_words`: what the deterministic typography
  layer (`engine.polish.typography.findings`) would still change in the final sections.
- LLM-as-judge rubric (pairwise, blind, both orders) on a sample of sections: grounding,
  coherence with neighbours, pedagogy, adherence to the section summary.

Benchmark inputs: `input/book/book_input.txt` (Czech, explicit outline) plus one English
TXT-only spec. The new engine runs a **concurrency sweep** (1, 2, 4, 8) against e-INFRA to
record throughput and error rate per level; the cluster default is taken from that table. The
harness is written before the engine so parity can be measured from the first end-to-end run.

## 7. Phases

Each phase is one sub-issue of the epic and one or more PRs against `seslab-muni/AutoGenBook`;
no phase changes `api/` or `app/`.

1. **Harness and contract**: `scripts/bench_engines.py`, `tests/engine/` skeleton with the fake
   LLM and the contract test list (initially skipped).
2. **Core**: `engine/{config,events,spec,graph,llm,prompts}` with unit tests. The CLI parses the
   full contract and can run `--export-tex` on an existing work dir (assembly only), which
   already exercises graph reading, citation resolution and pandoc.
3. **Retrieval**: structure-aware extraction and chunking, lemmatised BM25 plus e-INFRA embeddings
   with reranking, scopes, `kb_sources.json`; must beat the old KB on the retrieval eval.
4. **Book pipeline**: outline, subdivide, glossary, draft, review/revise, length, polish, consistency,
   scheduler, resume rules. Contract tests go green. First benchmark run.
5. **Parity and switch**: fix gaps found by the benchmark; concurrency sweep on e-INFRA; run the
   API's e2e suite against the new engine via `CLI_ENTRYPOINT=run_engine.py`; deploy to the
   cluster with the new entrypoint (one config change, instant rollback by reverting it).
6. **Paper type** (section 8).
7. **Presentation type** (section 8).
8. **Cleanup**: delete the old engine, rename the package, update `README.md` and `docs/`,
   detach the fork (section 9). Only after phases 6 and 7 are merged, so there is no period
   without paper or presentation generation.

## 8. Paper and presentation types

Decided: the engine keeps **three document types, book, paper and presentation**, because each
has a genuinely different structure. Scientist, proposal and reviewer are dropped. The core is
type-agnostic by construction (spec, graph, scheduler, agents, assembly), so a type is a spec
parser, a prompt pack, a stage list and an assembler.

**Paper.** Academic structure (abstract, introduction, related work, method, results, discussion,
conclusion) with a reference list in the `--citation-style` CSL style (default `ieee`), produced through the same
graph and scheduler as book. Citations are **KB first**: by default every reference comes from
the uploaded sources. `--enable-web-rag` adds web hits (Tavily) only for items whose DOI or URL
resolves at generation time; unverified references are never emitted. The related-work section
is built from those verified items.

**Presentation.** Full parity with the current mode: slide deck as structured Markdown, exported
to **PPTX and Beamer PDF**, plus **narration text per slide and TTS audio** (OpenRouter TTS model
or local Coqui XTTS/VITS as today). Slides are leaves in the graph, so drafting is parallel like
book sections; narration is a per-slide task that depends on the slide, and TTS a task that
depends on the narration. Media generation runs in a thread pool, not on the LLM semaphore.
One slide's failed narration or audio (429/502/timeout past the retries and the retry budget, a
reply that does not validate or is in the wrong language, an empty narration or clip) leaves that
slide without them, as a warning listed in `run_meta.json` `stats.media_skipped` (slide key ->
`narration`/`tts`); the deck and the other slides' media are made and `--resume` adds the missing
ones. The run fails when no slide got its narration or no clip was made (an outage), and on any
other error such as a bad key or model (issue #205).

API and frontend support for paper and presentation is out of scope for this epic and gets its
own issues once the CLI types exist.

## 9. Removing the old CLI and detaching the fork

Order of operations, after phase 5 is deployed and stable:

1. Delete `main.py`, `book_builder.py`, `rag_kb.py`, `mcp_gateway.py`, `openrouter_llm.py`,
   `autogenbook/`, `prompts/`, `src/autogenbook/`, the old `tests/test_*.py`, and the old smoke
   modules. Trim `requirements.txt` (drop `pylatex`, `latex2markdown`, `networkx`, `matplotlib`,
   `pandas`, `scikit-learn` unless a ported mode needs them).
2. Rename `engine/` to `autogenbook/` and make `main.py` the shim so `CLI_ENTRYPOINT` can return
   to its default.
3. Licensing: upstream is Apache 2.0 and `LICENSE` already exists in the repo. A clean-room rewrite
   with its own prompts owes upstream nothing beyond that. Add a short `NOTICE` file stating that
   the project originated as a fork of `pkonas/AutoGenBook` (Apache 2.0) and keep it after the code
   is gone; git history retains the original commit, which is fine.
4. Detach on GitHub: repository Settings, Danger Zone, "Leave fork network". This is irreversible
   and keeps history, issues and pull requests. Then `git remote remove upstream` locally. Do this
   last, so the upstream remote stays available for reference until nothing depends on it.

## 10. Decisions log

Settled in the September 2026 review:

| Topic | Decision |
|---|---|
| Package name | `engine/` during side-by-side; renamed to `autogenbook/` at cleanup |
| Document types | book, paper, presentation; scientist/proposal/reviewer dropped |
| Presentation outputs | full parity: Markdown slides, PPTX, Beamer PDF, narration, TTS |
| Paper citations | KB first; web opt-in with DOI/URL verification; no unverified references |
| Consistency pass | patches at most three sections automatically, reports the rest |
| Concurrency | default 4 with adaptive backoff; cluster value from the e-INFRA sweep |
| Provider | e-INFRA CZ endpoint in production; OpenRouter and LM Studio still supported |
| Prompt language | English prompts; output language follows the spec |
| Switch bar | not worse in quality (blind judge, deterministic metrics), contract and e2e green; speed is a bonus |
| Deleting the old CLI | only after book, paper and presentation all run on the new engine |
| API scope | `api/` and `app/` frozen until the switch; `events.jsonl` and streaming adopted afterwards |
| Retrieval | hybrid from the start: lemmatised BM25 + e-INFRA `qwen3-embedding-4b` + e-INFRA `qwen3-reranker-4b`; structure-aware chunking; no PyMuPDF |
| Python | 3.12, matching the Docker image |

## Appendix A. Running the tests and benchmarks locally

Everything below runs from a fresh clone on Linux or macOS with Python 3.12 or newer (the image and CI use 3.14). Commands are run
from the repository root unless a step says otherwise.

### A.1 Clone and virtualenv

```bash
git clone https://github.com/seslab-muni/AutoGenBook.git
cd AutoGenBook
python3.14 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r api/requirements-build.lock
pip install --require-hashes --no-build-isolation -r api/requirements-dev.lock   # engine, old CLI, API and pytest
```

Optional system tools. Tests that need a missing tool skip cleanly instead of failing:

- `pandoc` for the LaTeX, Beamer and paper `.tex` tests.
- `lualatex` and `bibtex` for the PDF tests. On Debian/Ubuntu, install `texlive-luatex`, `texlive-latex-extra`, `texlive-lang-czechslovak` and `texlive-bibtex-extra`.

Optional Python extras are imported only when used (`pip install '.[local-embeddings]'`,
`pip install '.[tts-local]'`).

### A.2 Test suites

```bash
pytest tests/engine                              # engine: contract, golden, unit tests; fake LLM, no network
pytest tests/engine --bench -m bench             # benchmark harness checks and retrieval evals only (off by default)
python -m unittest discover -s tests -p "test_*.py"   # the old CLI's suite (unchanged)
AUTH_JWT_SECRET="$(openssl rand -hex 32)" pytest tests/api   # the API's suite (uses tests/api/fake_cli.py)
python -m autogenbook.smoke_prompts              # old prompt packs
```

`tests/engine/test_contract_*` is the frozen contract of section 3: argv, stdout, `structure_graph.json`, sections, reviews, `kb_sources.json`, `run_meta.json` and run kinds, for book, paper and presentation.

The golden runs (`test_golden_{book,paper,presentation}.py`) replay recorded LLM replies. After an intentional prompt or assembly change, re-record them with `ENGINE_UPDATE_GOLDEN=1 pytest tests/engine/test_golden_*.py`.

`ENGINE_TEST_COQUI=1` enables the single test that loads a real Coqui model. It is off by default because loading a model may download it.

Tests marked `bench` (`test_bench_scripts.py`, the "new BM25 is not worse than the old KB" eval in
`test_retrieval.py`) are measurement, not regression checks: `pytest tests/engine` deselects them
so the CI job stays inside its 15-minute limit. `--bench` includes them, `--bench -m bench` runs
only them. **Benchmarks are run locally only**, by hand, when a change is to be measured: the
`bench` tests with `--bench`, and `scripts/bench_engines.py` / `scripts/bench_retrieval.py` as in
sections A.3 and A.4. There is no CI job for them, by design.

### A.3 Retrieval benchmark: old KB vs new hybrid (e-INFRA)

```bash
export AUTOGENBOOK_LLM_BASE_URL=https://llm.ai.e-infra.cz/v1/
export AUTOGENBOOK_LLM_API_KEY=...            # your e-INFRA CZ API token
unset OPENROUTER_API_KEY                      # it takes precedence over AUTOGENBOOK_LLM_API_KEY (API rule)
# Embedding/reranker models default to qwen3-embedding-4b / qwen3-reranker-4b on the same
# endpoint; override with AUTOGENBOOK_EMBED_MODEL / AUTOGENBOOK_RERANK_MODEL if the names differ
# (curl -s -H "Authorization: Bearer $AUTOGENBOOK_LLM_API_KEY" "$AUTOGENBOOK_LLM_BASE_URL"models).
# hybrid-llmrerank additionally needs a chat model: export AUTOGENBOOK_LLM_MINI_MODEL=<model id>

python scripts/bench_retrieval.py --retriever old,bm25-plain,bm25-lemma,dense,hybrid,hybrid-rerank --k 6   # = --retriever all
python scripts/bench_retrieval.py --retriever hybrid-llmrerank,dense:local --k 6   # LLM listwise rerank; local e5 (needs the extra)
```

Both benchmark KBs (`input/bench/cs_book`, `input/bench/en_book`) and both question languages run by default. The script writes a Markdown table of recall@1/3/k, MRR and cold/warm build time, plus JSON, under `output/bench/retrieval-<timestamp>/`.

Reranked rows are strict: if the reranker is unavailable or fails, the row is reported under "Failed runs" and the script exits 1, instead of silently reporting fused-order numbers.

`--fake-llm` proves the script works without a key, but its dense and rerank numbers are meaningless.

### A.4 Engine benchmark: old vs new at concurrency 1 and 4, and the sweep

Both engines see the same environment. Set the endpoint as in A.3, then:

```bash
export AUTOGENBOOK_LLM_MODEL=...          # chat model id on the endpoint (same for both engines)
export AUTOGENBOOK_LLM_MINI_MODEL=...     # smaller model for reference formatting and the fallback reranker
export AUTOGENBOOK_LLM_REASONING_EFFORT=low   # optional; sent by the new engine only
export AUTOGENBOOK_JUDGE_MODEL=...        # judge model (or --judge-model); use another family than the writer

# Old (sequential) vs new at concurrency 1 and 4, with the blind pairwise judge (both orders)
python scripts/bench_engines.py --compare --input input/bench/en_book --concurrency 1,4 --judge
python scripts/bench_engines.py --compare --input input/bench/cs_book --concurrency 1,4 --judge

# Concurrency sweep of the new engine: throughput, errors and 429s per level
python scripts/bench_engines.py --engine new --input input/bench/en_book --sweep 1,2,4,8

# Paper and presentation types
python scripts/bench_engines.py --compare --input input/bench/en_paper --concurrency 1,4 --judge
python scripts/bench_engines.py --compare --input input/bench/en_presentation --concurrency 1,4

# Reuse an old-engine run instead of repeating it (it is the slow one)
python scripts/bench_engines.py --compare --old-run output/bench/<ts>/old --input input/bench/en_book --concurrency 4 --judge
```

Every run starts through the API's own `build_command` and `subprocess_runner`. The script writes `report.md`, `report.json`, every work dir and every stdout log under `output/bench/<timestamp>/`.

Append `--fake-llm` to any command to smoke-test the harness without a key. Those numbers are **fake-LLM smoke numbers**: timings, token counts and quality metrics measure the harness, not a model.

### A.5 API end to end against the new engine

The switch is a single setting: `CLI_ENTRYPOINT=run_engine.py` for the `api` and `worker` services (`docker-compose.engine.yml`). To exercise the web stack with the deterministic fake LLM, with no key and no network, add `docker-compose.engine-fake.yml`:

```bash
cp .env.example .env
echo "AUTH_JWT_SECRET=$(openssl rand -hex 32)" >> .env
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.engine.yml -f docker-compose.engine-fake.yml"
$COMPOSE up -d --wait --build
$COMPOSE exec -T -e AUTOGENBOOK_USER_PASSWORD='E2ePassw0rd!' api \
  python -m api.scripts.users create --email e2e@example.com --name "E2E User"

AUTH_JWT_SECRET="$(openssl rand -hex 32)" pytest tests/api   # API suite (host venv from A.1)
pytest tests/engine/test_contract_api_e2e.py                 # API adapter -> run_engine.py, no Docker

cd app
pnpm install
pnpm exec playwright install --with-deps chromium   # once per machine
pnpm e2e                                            # Playwright smoke + a11y against http://127.0.0.1:8080
```

To run the stack against a real endpoint instead, drop `docker-compose.engine-fake.yml` and set `AUTOGENBOOK_LLM_BASE_URL`, `AUTOGENBOOK_LLM_API_KEY` and `AUTOGENBOOK_LLM_MODEL` in `.env`. Rolling back means removing `docker-compose.engine.yml`, so the services run `main.py` again.

### A.6 Review-loop benchmark: does the review/revise loop improve a section (issue #249)

Every book run keeps each leaf's draft and the text after each revision round, with the review of each, in
`out/.kb_cache/engine/versions/<key>.json` (`engine.pipeline.state.VersionLog`; the engine never reads it back and the
API does not upload it). A round the loop undid (issue #319) is there with `kept: false`, its text and the
verifier's review of it; the next round revised the text before it, and the benchmark's `last` is the last
kept round. `scripts/bench_review.py` reads these logs:

```bash
B=output/bench/review   # anywhere
# 1. A base run of a book (any CLI run; the env as in A.4, the judge in AUTOGENBOOK_JUDGE_MODEL or --judge).
python -m engine --mode book -i input/bench/cs_book/book_input.txt -o $B/base --kb-dir input/bench/cs_book/kb --no-pdf --no-tex
# 2. Is round 2 better than round 1, round 1 better than the draft? (blind, random order, seeded)
python scripts/bench_review.py judge --judge kimi-k3.1-pro \
  --pair "r1-vs-draft=$B/base:draft,$B/base:round1" "r2-vs-r1=$B/base:round1,$B/base:round2"
# 3. A variant of the loop on exactly the same drafts: replay, then run the engine with --resume
python scripts/bench_review.py replay --from $B/base --to $B/variant
<variant env> python -m engine --mode book -i input/bench/cs_book/book_input.txt -o $B/variant --kb-dir input/bench/cs_book/kb --no-pdf --no-tex --resume
python scripts/bench_review.py judge --pair "variant=$B/base:last,$B/variant:last"
# 4. Tokens, wall time, revision rounds and review issue counts per run
python scripts/bench_review.py cost $B/base $B/variant
```

The judge sees the section's brief, its excerpts and the two texts as "Text 1"/"Text 2" and answers per criterion
(grounding, coverage, structure, redundancy, language, overall) which is better or a tie, and counts each text's claims
the excerpts do not support. The report gives, per pair, how often B beat A, A beat B and ties over n sections, with a
two-sided sign test over the decided ones. Labels: `draft`, `round1`, `round2`, `last` (the last revision round's text,
the draft when a leaf was not revised) and `final` (the section file, after length and polish). Run one book or one
judge batch at a time: the e-INFRA key allows about four parallel requests.

Results of December 2026 (issue #249; Czech 15-page book, 16 leaves, all variants replayed from the same drafts; prod
model qwen3.8-flash-next; B:A over 16 sections):

| loop | vs the loop before #249 (2 fresh reviews, effort none) | loop tokens |
|---|---|---|
| verification, up to 2 rounds ("Extended reviews"), reviewer effort none | 6:10 | 477k vs 682k |
| verification, round 2 gated (default), reviewer effort none | 3:13 | 414k |
| gated, reviewer effort low | 7:9 | 454k |
| gated, reviewer effort low, targeted revision with the whole-rewrite fallback (opt-in) | 7:9 (English book: 8:4) | 493k |

Targeted revision (`engine/pipeline/targeted.py`) against a whole rewrite was not worse on structure and redundancy
over two comparisons (structure 9:9, redundancy 9:10), but its structure lost when the operations restructured more
than about a third of the paragraphs (4:19 against 4:3 below), hence `FULL_REWRITE_SHARE = 0.35`. With that fallback
50-60 % of its revisions were whole rewrites anyway and the loop took more tokens (493k-644k against 454k), so the
whole rewrite is the default and targeted revision an opt-in (`AUTOGENBOOK_REVISION_MODE=targeted`).

**Re-measured on 26 December 2026 (issue #398, D7).** The approved plan makes targeted revision the default
only if, on both bench books, it is at least as good as the whole rewrite on fixed issues and citation support,
and not worse on the judge.
- **Method.** Each book was run once in the default mode. Its drafts were then replayed with
  `AUTOGENBOOK_REVISION_MODE=targeted` (`replay`, then `--resume`). All drafts are byte-identical between the
  modes.
- **Models.** Prod model `qwen3.8-flash-next`; judge `kimi-k3`, effort low.
- **Source of the figures.** `bench_review.py outcomes` and `judge`.

| book | mode | issue verdicts: fixed | round 1 / round 2 fixed | serious issues open at the end | citations left flagged / sentences left uncited | loop tokens per round | targeted rounds rewritten whole | median hunks / words touched per kept round |
|---|---|---|---|---|---|---|---|---|
| Czech (38 leaves) | whole rewrite | 145 of 175 (0.83) | 136/158, 9/17 | 22 | 0 / 7 | 30.8k | - | 11 / 27 % |
| | targeted | 147 of 187 (0.79) | 142/167, 5/20 | 33 | 3 / 6 | 34.8k | 23 of 45 | 9 / 30 % |
| English (12 leaves) | whole rewrite | 48 of 59 (0.81) | 43/50, 5/9 | 6 | 2 / 2 | 25.5k | - | 8 / 17 % |
| | targeted | 37 of 42 (0.88) | 34/39, 3/3 | 10 | 0 / 0 | 29.4k | 1 of 9 | 11 / 17 % |

How to read the columns:
- **Verdicts** are the verifier's, per round: an issue left open in round 1 is judged again in round 2.
- **Serious issues open at the end** are the major and critical issues each leaf's last review still lists. At
  the end of the Czech book: grounding 3 vs 6, length 6 vs 6, unsupported claims 7 vs 6.
- **Loop tokens** cover the reviewer, reviser, verifier and citation check, without consistency patches.
  Totals were 1.29M vs 1.57M (Czech) and 357k vs 265k (English, where targeted ran fewer rounds). Total run time
  is not comparable, because a replay skips drafting.
- **Fallbacks** are the rounds the engine rewrote whole after all (`operations.fallback` in the version log).
- **The reviewer runs again in a replay.** The English replay's first reviews found similar totals (57 vs 58)
  but fewer major issues (14 vs 18), so 3 leaves needed no revision there that did in the base run. Part of that book's gap is the
  reviewer's variance, not the revision mode.

The judge, targeted (B) against the whole rewrite (A), over the sections, with a two-sided sign test. The p
values are uncorrected across 6 criteria and 4 comparisons, so a single p near .05 is a hint, not a result.

| book | texts | overall B:A:tie | grounding | redundancy | structure |
|---|---|---|---|---|---|
| Czech | loop output (`last`) | 16:19:3 (p 0.74) | 12:17 | 5:18 (p 0.01) | 11:13 |
| | after length and polish (`final`) | 13:22:3 (p 0.18) | 12:17 | 7:15 | 10:16 |
| English | loop output | 2:8:2 (p 0.11) | 2:7 | 3:3 | 0:3 |
| | after length and polish | 5:4:3 (p 1.0) | 3:5 | 4:3 | 1:4 |

Judge details:
- **Czech, by kind of round.** Where targeted applied paragraph operations in every round, redundancy is 1:8:6.
  Where it only fell back to a whole rewrite, overall is 7:7 and redundancy 4:7. So the redundancy loss is
  concentrated where paragraph operations applied, though the counts are small.
- **English, on the 7 leaves both modes revised.** Overall is 2:5 on the loop output and 4:2:1 after polish.
  The 3 leaves only the base run revised all go to the whole rewrite at `last`, so the caveat above applies to
  the judge too.

Result: **the whole rewrite stays the default.** Targeted revision is not shown to be at least as good:
- In the Czech book it left 3 citations flagged against none. Its share of fixed verdicts was smaller (0.79 vs
  0.83, within noise: equal in round 1, 5 of 20 against 9 of 17 in second rounds). It ended with more serious
  issues open (33 vs 22).
- The judge leaned to the whole rewrite overall in both books, except the English polished texts. Only
  Czech redundancy reached p < .05, uncorrected.
- English favoured targeted on fixed verdicts and flags, on fewer issues. Even there it ended with more serious
  issues open: 10 vs 6, or 6 vs 4 without the book-level consistency findings.
  - Its 4 open coherence issues are new issues from rounds where operations applied.
  - 3 of its 4 duplicated-coverage flags are on leaves the replay did not revise.
- Per round it took more loop tokens in both books (+13 %, +15 %).
- It did not make "what the review changed" smaller to read: median hunks and the share of words touched per
  kept round are about the same.

To become the default, targeted revision would have to:
- fall back to a whole rewrite far less often. About half of its Czech rounds did, and those paid for both
  requests.
- stop leaving repeated or ill-joined material where it inserts or replaces paragraphs. This is the Czech
  redundancy result and the English coherence issues.
- fix what a first round left open as often as a rewrite does (5 of 20 against 9 of 17).

### A.7 Book-search benchmark: paraphrased questions against a book's own text (issue #292)

`scripts/bench_book_search.py` measures search in a book (section 4.5) on question sets written by hand from the
book's text: a paraphrase in other words than the book's (`paraphrase`) or a name, term or number (`keyword`), each
with the section and a verbatim span of the passage that answers it, plus questions the book does not answer. A
generated set would flatter the model that wrote it. Books and question sets are not in the repository (one is the
owner's textbook); the file format is in the script's docstring, `tests/engine/fixtures/book_search/` is a small
example.

```bash
set -a; . ./.env; set +a   # e-INFRA endpoint and key; one request at a time
python scripts/bench_book_search.py --book cs=<engine out dir> --questions cs=<questions.json> \
    --book en=<book.md> --questions en=<questions.json>
```

Results of 24 December 2026 (`qwen3-embedding-4b`, the book-search query instruction, all 2560 dimensions, 50
questions per book, 41 paraphrases and 9 keywords; latency is the whole query, the embedding request included,
sequential, from this machine). Every row runs without a similarity floor (0) except the default and the reranked
default, which run at the default floor 0.35:

| book | variant | floor | R@1 | R@5 | R@10 | paraphrase R@5 | keyword R@5 | p50 / p95 ms |
|---|---|---|---|---|---|---|---|---|
| Czech, generated, 60 pages (16 sections, 195 passages, 23k words) | words only (lemmatised BM25) | - | 0.56 | 0.82 | 0.88 | 0.78 | 1.00 | 9 / 10 |
| | embeddings only | 0 | 0.78 | 0.88 | 0.92 | 0.88 | 0.89 | 182 / 1259 |
| | hybrid, every word match fused | 0 | 0.78 | 0.90 | 0.96 | 0.88 | 1.00 | 190 / 1262 |
| | hybrid, only passages with every word | 0 | 0.78 | 0.90 | 0.94 | 0.88 | 1.00 | 191 / 1274 |
| | **the same at floor 0.35 (default)** | 0.35 | 0.78 | 0.90 | 0.94 | 0.88 | 1.00 | 188 / 1262 |
| | default + reranker (`qwen3-reranker-4b`) | 0.35 | 0.42 | 0.76 | 0.90 | 0.80 | 0.56 | 1439 / 3734 |
| English, the PA194 textbook (51 sections, 420 passages, 48k words) | words only | - | 0.34 | 0.52 | 0.58 | 0.41 | 1.00 | 4 / 5 |
| | embeddings only | 0 | 0.54 | 0.80 | 0.88 | 0.80 | 0.78 | 160 / 359 |
| | hybrid, every word match fused | 0 | 0.48 | 0.72 | 0.82 | 0.66 | 1.00 | 164 / 363 |
| | hybrid, only passages with every word | 0 | 0.56 | 0.84 | 0.90 | 0.80 | 1.00 | 164 / 363 |
| | **the same at floor 0.35 (default)** | 0.35 | 0.56 | 0.82 | 0.88 | 0.78 | 1.00 | 170 / 367 |
| | default + reranker | 0.35 | 0.60 | 0.76 | 0.88 | 0.73 | 0.89 | 760 / 1614 |

- The query instruction written for this task beat the source-retrieval one (embeddings only, R@1 0.78 vs 0.72 Czech,
  0.54 vs 0.48 English).
- Fewer dimensions cost recall (embeddings only, English R@5: 2560 0.80, 1024 0.74, 512 0.76, 256 0.62); float16
  storage of the 2560 dimensions changed no rank. A 48k-word book is 2.2 MB of float16 vectors.
- The reranker over the default adds 0.6-1.25 s per query (p50) and loses recall at 5 in both books (Czech 0.90 to
  0.76, keywords 1.00 to 0.56; English 0.82 to 0.76).
- Questions the book does not answer (10 per book): their best passage scored at most 0.36 (Czech) and 0.28 (English)
  against at least 0.41 and 0.32 for the answered ones; with the 0.35 floor 1 of 20 returned anything (0.30: 7 of
  20), at the cost of one English answer at rank 5.
- Weak matches (issue #318, run of 24 December 2026, the same books and questions): when the embeddings ran and
  nothing holds every word or reaches the floor, the closest passages are listed as `weak` (at most 3, none more
  than 0.05 under the closest). 19 of the 20 unanswerable questions got only weak matches (the 20th passes the floor
  at 0.357, as before); their closest passages scored 0.23-0.34 in Czech and 0.16-0.28 in English and are unrelated
  (systems dynamics, "How to read this book"); the margin cut one passage of 57. Of the 100 answerable questions, 6
  have their right passage under the floor, 2 (English) got only weak matches and for 1 of them the right passage
  was the second weak match (0.335; the other's was at rank 57). No cosine bound: the Czech off-topic questions
  reached 0.342, above the owner's English case on the dev book ("T-shape is important", 0.328), so a bound either
  hides that case or keeps the off-topic ones. Recall and the share of unanswerable questions with real hits are
  unchanged (the weak matches are not counted there).
- Compound words (the same issue): a hyphenated compound with a one-letter part is one token with its letter
  ("T-shaped" -> `tshape`, "S-D" -> `sd`). Words-only recall on both books and the source-retrieval benchmark
  (`scripts/bench_retrieval.py`, bm25-plain and bm25-lemma on both KBs and question sets) are unchanged to the
  third decimal; the benchmark KBs hold one such word, the sources of the two benchmark books 228 (English: S-D 61,
  T-shaped 24, G-D 23, e-commerce 25) and 54 (Czech books' sources: T-shaped 27).
- Czech inflection: the word index lemmatises (`engine/retrieval/lexical.py`, simplemma), so "služeb" finds
  "služby". Without it (accent-folded spellings only) Czech words-only R@5 fell from 0.82 to 0.68 (paraphrases 0.78
  to 0.61); English moved within noise (0.52 vs 0.56). A hit counts as `exact` when every query word occurs in the
  passage as its lemma or its spelling.
- When the query is not embedded (nothing embedded yet, no usable key, a failed request) the word side keeps its
  partial matches: the every-word limit applies only once the embeddings ran.
- Caveats: one generated Czech book and one English book, 50 questions each (a difference of 0.04 is two questions);
  a 60-page book makes recall at 10 easier than a 300-page one would.

### A.8 Citation-support benchmark: does the cited excerpt support the sentence (issue #354)

A citation key names one retrieved excerpt (or a page of a source), so every cited sentence of a finished run can be
paired with the text it cites (`engine/pipeline/support.py`: the excerpt the writer was shown under that key, from the
run's version log, else the knowledge-base chunk). `scripts/bench_citation_support.py` lists the pairs, a person labels
them by hand (`supports`, `related` - same topic, the sentence's point is not in the excerpt -, `unrelated`,
`neighbour` - it supports the sentence before or after), and detectors are scored against the labels:

```bash
set -a; . ./.env; set +a   # e-INFRA endpoint and key; one book run or one scoring batch at a time
python scripts/bench_citation_support.py sample <run out dir> --kb <its kb dir> --out items.jsonl   # --n 150: a sample
python scripts/bench_citation_support.py sheet items.jsonl --grouped > sheet.txt   # read, then write labels.jsonl
python scripts/bench_citation_support.py score items.jsonl --method judge --model qwen3.8-flash-next --effort none --out judge.jsonl
python scripts/bench_citation_support.py score items.jsonl --method rerank --out rerank.jsonl   # or embed
python scripts/bench_citation_support.py report items.jsonl --labels labels.jsonl --scores judge.jsonl rerank.jsonl
```

`judge` is the engine's checker (`judge_support`, prompt `book/citation_support`, one request per section): it says per
pair `supported`, `partial` (the point is there, a detail is not) or `unsupported`; the report flags `unsupported`
(threshold 0.25) or also `partial` (0.75). `rerank` and `embed` score the sentence against the excerpt with
`qwen3-reranker-4b` / `qwen3-embedding-4b`. Books, labels and scores are not in the repository (the sources include the
owner's teaching material).

Results of 25 December 2026, labelled by hand (`supports` when the excerpt states the sentence's main point, the
writer's own framing or explanation of it included), every cited pair of three runs of two books written with prod's
models:

| book | pairs | supports | related | unrelated | neighbour |
|---|---:|---:|---:|---:|---:|
| Czech, 60 pages, 5 sources (run of 20 December) | 124 | 79.0 % | 18.5 % | 2.4 % | 0 |
| the same spec, current main | 82 | 78.0 % | 20.7 % | 1.2 % | 0 |
| English, 30 pages, 25 sources (current main) | 124 | 79.8 % | 20.2 % | 0 | 0 |

So about one citation in five names a source that is on the topic but does not say what the sentence says - the writer
attaches the nearest key to its own elaboration, generalisation or framing. With several sources the problem is not
rarer than with one; an excerpt about something else entirely is rare.

| detector (flag) | Czech P / R | English P / R | requests, tokens per book |
|---|---|---|---|
| reranker (best threshold) | 0.40 / 0.58 | | one request per pair |
| judge qwen3.8-flash-next, effort low, `unsupported` | 0.94 / 0.58 | 0.85 / 0.44 | 13-16, 74-90k, ~30 s each |
| judge qwen3.8-flash-next, effort none, `unsupported` | 0.90 / 0.69; current main 0.91 / 0.56 | 0.94 / 0.60 | 13-16, 38-50k, ~7 s each |
| judge deepseek-v4.1-flash, effort none, `unsupported` | | 0.88 / 0.60 | 13, 38k |
| any judge, `partial` or `unsupported` | 0.41-0.44 / 0.92-0.96 | 0.41-0.53 / 0.84-1.00 | |

The reranker scores relevance, and the excerpt was retrieved because it is relevant to the section: it cannot tell
"on the topic" from "says this" (precision 0.40 against a base rate of 0.21; no threshold is usable as a filter
before the judge). Effort `low` made the judge slower and no better. `partial` is mostly the writer's own framing of
a supported point, so flagging it would put a card on every fourth citation.

**The engine check** (`engine/pipeline/support.py:SupportCheck`, on by default, `AUTOGENBOOK_CITATION_CHECK=0` turns it
off) uses the judge with the main model at the global effort and flags `unsupported` only: a false alarm costs the
author a card and the section a revision round, and `unsupported` was right 9 times in 10. A flagged sentence is a major
`unsupported_citation` review issue (a grounding type, so it earns the gated second round). The review pass judges the
draft beside the reviewer and adds the unsupported sentences as the round's first retrieval queries; the reviser is told
to cite an excerpt that states the sentence, drop the citation or remove/soften the claim, never to keep claim and key
and change a number; after each round the engine re-checks (its verdict replaces the verifier's on these issues, and an
unsupported citation the round wrote is a new serious issue, so a round that only makes them is undone); the finished
text (after length and polish) is checked once more and its open ones replace the check's issues in the review file;
so is a section a book-level consistency patch rewrote (issue #367: before, the patch's new text was never checked).
A round that removes the citation and keeps the sentence (the usual answer, below) has not sourced the claim (issue
#363): the sentence must still be in the revised text - as the issue quoted it, without its markers, up to the fuzzy
quote match - with no citation at all; then the issue counts as answered (`IssueCheck.citation_removed`, the round's
outcome `citation_removed`, not counted as fixed) and the sentence becomes a major `unsupported_claim` issue ("Unsupported
claim") for the author, counted on the outline and in the overview like any other open issue. It is not a grounding
type, so in the default loop it earns no revision round of its own (with Extended reviews, like any open major issue,
it may); a later round that cites a supporting excerpt for it fixes it, one that leaves it uncited keeps it open. The
issue's sentence is found by its quote without markers first and then clipped to one sentence of the revised text, so a
cited neighbour never makes it look cited; one claim per sentence, and only a serious issue the verifier raised on the
sentence stands in for it. The final check keeps it while the sentence stands uncited, when its new citation cannot be
judged, and when a later pass changed or removed the sentence (then it is a whole-section issue), and drops it when the
sentence is cited again and the check judged that citation. A sentence the revision removed or rewrote past recognition is the verifier's, as
before; so is a citation issue the reviewer raised (`grounding`, `citation`). `stats.citation_support.uncited` counts
the claims left so in finished sections.
Each (sentence, key, excerpt) is judged once per run, so later checks ask only about what changed (a pair the judge
gave no verdict on is asked about again); `run_meta.json` `stats.citation_support` counts this process only, a resume
starts afresh. The writer is told
up front that a key supports only what its excerpt states (`common/citations`).

Real runs on 25 December 2026 with prod's models, before (main at `d3bb5d7`) and after (this check), every cited pair
labelled by hand (the after sets by the same person, who knew which run had the check):

| book | not supporting before | after | flagged and left open after | check requests, tokens | run minutes before / after |
|---|---:|---:|---:|---:|---:|
| English, 30 pages, 25 sources | 25 / 124 (20.2 %) | 4 / 129 (3.1 %) | 1 | 33, 69k | 14.8 / 13.8 |
| Czech, 60 pages, 5 sources | 18 / 82 (22.0 %) | 9 / 120 (7.5 %) | 0 | 35, 73k | 29.6 / 18.0 |
| English, 5 pages, one source (#354's case) | 3 / 37 (8.1 %) | 7 / 37 (18.9 %) | 0 | 10, 16k | 2.9 / 7.3 |

During the two larger runs the check found 41 and 26 unsupported pairs; the revisions fixed 28 and 23 of them (in a
sample of the English fixes the reviser removed the citation and kept the sentence, uncited; it found no other excerpt
and changed no number - over all rounds of the two runs about 36 of the 51 "fixed" were such removals (a string match over the rounds files), which issue #363
now reports as `unsupported_claim` instead), and made 6 new ones each, which the next round or the final check answered. The run adds
about one request per section and revision round (~2k tokens each) and 5-7 revision rounds per book (the loop's own
requests); wall time stayed within the run-to-run variation of the gateway. On the one-source book the writer cited
the source only for sentences about the Analytical Engine, but the check let through the summary and inference
sentences that remained (it judged them `partial` or `supported`): what it does not catch is a sentence that draws its
own conclusion from an excerpt that states the premises.

### A.9 The citation check measured on a labelled Czech and English set (issue #371)

Before the app shows any per-book "supported" numbers, the check of A.8 is measured on a set made for
it: 180 (sentence, excerpt) pairs, 90 Czech and 90 English, from the writers' drafts of eight runs on 25
December 2026 with prod's models (writer `qwen3.8-flash-next` at effort none), four books whose sources
are Wikipedia articles, so the set is in the repository: `scripts/bench_data/citation_support/` (its
README has the provenance, the CC BY-SA 4.0 licence, the guideline and the limits). Drafts, because the
finished text is what the check already let through and revised. Labels by error type: `supports` (the
excerpt states every specific fact of the sentence; framing does not count against it), `related` (on
topic, does not state it, or misses a specific fact), `unrelated`, `neighbour` (the citation sits on
the wrong sentence) and `inference` (a conclusion of its own from facts the excerpt states). Two
independent labellings, both by language-model agents (no lecturer was available; a person can fill
in the CSV sheet and replace them): Cohen's kappa 0.72 over the labels, 0.89 over supports / does not
support, disagreements decided by reading both texts.

The set: 116 `supports`, 44 `related` (16 of them missing a single specific fact), 19 `inference`, 1
`unrelated`, no `neighbour`; 35 of 90 Czech and 29 of 90 English pairs do not support their sentence.
The rate is higher than A.8's one in five because the labels are stricter (a missing date, place or
descriptor counts) and because drafts come before the check.

Today's check (`judge_support`, flagging `unsupported`; the main model at effort none), 95 % Wilson
intervals:

| language | pairs | not supporting | flagged | precision | recall | recall, sections resampled |
|---|---:|---:|---:|---|---|---|
| all | 180 | 64 | 23 | 1.00 (0.86-1.00) | 0.36 (0.25-0.48) | 0.19-0.52 |
| Czech | 90 | 35 | 13 | 1.00 (0.77-1.00) | 0.37 (0.23-0.54) | 0.17-0.61 |
| English | 90 | 29 | 10 | 1.00 (0.72-1.00) | 0.34 (0.20-0.53) | 0.12-0.57 |

The pairs are not independent: 180 pairs cite 43 distinct excerpts, the Czech ones come 72 of 90 from
one book (four runs of one spec, some sentences nearly repeated across runs) and the English 59 of 90
from one, and the judge reads a section's pairs in one request. The Wilson intervals assume independent
pairs; the last column resamples whole sections (2,000 rounds) and is the more honest width - still
optimistic, since the same excerpt cited in sections of different runs counts as separate clusters. Precision has
no resampled interval (every flag was right); its Wilson lower bound is the guide. A "no language gap"
reading is confounded with book and topic.

Per error type (all languages): `related` 19 of 44 flagged (0.30-0.58), `inference` 3 of 19
(0.06-0.38), `unrelated` 1 of 1, `supports` 0 of 116 (a false alarm rate of 0.00-0.03). Of the 16 pairs
missing only one specific fact the check flagged 1 (it calls 12 of them `partial`); of the other 48 it
flagged 22 (0.46). So: when the check flags, it is right; it catches about a third of the citations
that do not state their sentence, about half leaving single-detail gaps aside, and rarely a sentence
that draws its own conclusion. No difference between Czech and English is visible at this size (the
intervals overlap almost entirely). Two more runs of the same check flagged 22 pairs each: the stored
re-run's flags differ from the published run's by one pair (an `inference` pair flipped to
`partial`; six verdicts differ in all, mostly between `partial` and `supported`), the
other (Czech 13, English 9; its per-pair verdicts were not kept) by at least one: the gateway's
run-to-run variation.

Measured as alternatives, not adopted:

| variant | flagged | precision | recall | requests, tokens |
|---|---:|---|---|---|
| today's check | 23 | 1.00 (0.86-1.00) | 0.36 (0.25-0.48) | 34, 80k (a re-run: 32, 80k, 22 flagged) |
| the judge reads the whole cited page instead of the excerpt | 24 | 0.96 (0.80-0.99) | 0.36 (0.25-0.48) | 34, 172k |
| a cheaper judge: the mini model `deepseek-v4.1-flash`, effort none | 29 | 0.97 (0.83-0.99) | 0.44 (0.32-0.56) | 33, 74k |
| today's judge flagging `partial` too | 67 | 0.81 | 0.84 | 34, 80k |

The whole page doubles the tokens and changes nothing (each catches 6 errors the other misses). The
mini model catches 5 errors today's check misses and misses none it catches, with one false alarm, at
the same cost: a paired McNemar test on the 64 errors gives p = 0.06, not clearly better on 180 pairs,
so the check is unchanged; it is the first thing to re-measure on a larger set. Flagging `partial` would catch most errors, but put a card on 37 % of all citations,
13 of them on supported ones: a product decision (A3b/A2b), not a measurement.

**What each status means on this set** (issue #387: the owner chose to show `partial` as a status of
its own, with no card). The editor shows four statuses; the run of the table above puts the 180 pairs
under the first three, and how many of each are truly supported (labelled `supports`) is the honest
reading of a chip:

| the chip says | pairs | truly supported | the others |
| --- | --- | --- | --- |
| Auto-check passed (`supported`) | 113 | 103, 0.91 (0.84-0.95) | 4 related, 6 inference |
| Auto-check found partial support (`partial`) | 44 | 13, 0.30 (0.18-0.44) | 21 related, 10 inference |
| Auto-check flagged (`unsupported`) | 23 | 0, 0.00 (0.00-0.14) | 19 related, 3 inference, 1 unrelated |

Of the 64 pairs that are not supported, 23 are flagged, 31 partly supported and 10 passed; the re-run
gives 116 / 42 / 22 with 104 / 12 / 0 supported. A passed chip is right nine times in ten; a partly
supported one is more often a sentence the excerpt does not state than one it does, which is what its
name and half-shaded icon say; "Not auto-checked" (a key the check cannot judge, an edit since the
run) has no figure.

**Regression mode.** When the gateway changes a model, run (local only, never in CI; about 35 requests):

```bash
set -a; . ./.env; set +a
python scripts/bench_citation_support.py regress scripts/bench_data/citation_support/set.jsonl \
    --labels scripts/bench_data/citation_support/labels.jsonl --expect scripts/bench_data/citation_support/expected.json --effort none
```

It scores the set with the judge as the gateway serves it now and compares it pair by pair with the
verdicts recorded in `expected.json` (the run of the table above; `--record` rewrites it). It exits 1,
with a `CITATION CHECK REGRESSION` banner naming the pairs that flipped, when a pair is left without a
verdict, when a supported pair is newly flagged, or when the correct flags of a language (or of all)
drop by 3 or more net - runs of the same check differed by one; an `expected.json` without verdicts
for every labelled pair is refused. Every number of this section is
reproducible from the committed score files (`scores/`, read with `report ... --scores`). The harness is
tested against the fake LLM (`tests/engine/test_bench_scripts.py`, marked `bench`).

#### Judge configurations that catch more (issue #461)

The December benchmark (C.4) found about 0.82 of the new engine's final citations supported, while its own check
reported 0-1 unsupported per book: on this set the check finds about a third of what is unsupported (recall 0.36
above). So the judge was measured again on the 180 pairs, one configuration at a time on the e-INFRA gateway
(27 December 2026, at most 2 requests in flight), under two rules: flag `unsupported` (today's check) and flag
`unsupported` or `partial`. Every score file is in `scores/`; the table is
`bench_citation_support.py compare set.jsonl --labels labels.jsonl --baseline scores/judge_qwen_none.jsonl --scores ...`.
"catches" and "false alarms" are paired McNemar tests against today's check on the same pairs (gained / lost, exact
p); "partial" is how many pairs the judge called `partial` and, in brackets, how many of them are truly supported;
tokens and seconds are per pair (seconds at 2 in flight unless marked, so they compare models, not runs).

| configuration | rule | language | flagged | precision | recall | recall, sections resampled | partial (supported) | tokens | s | catches | false alarms |
|---|---|---|---:|---|---|---|---|---:|---:|---|---|
| today: qwen3.8-flash-next, effort none (A.9, 3 in flight) | unsupported | all | 23 | 1.00 (0.86-1.00) | 0.36 (0.25-0.48) | 0.19-0.52 | 44/180 (13) | 446 | 0.76 | +0 -0 (1.000) | +0 -0 (1.000) |
| today: qwen3.8-flash-next, effort none (A.9, 3 in flight) | unsupported or partial | all | 67 | 0.81 (0.70-0.88) | 0.84 (0.74-0.91) | 0.69-0.97 | 44/180 (13) | 446 | 0.76 | +31 -0 (<0.001) | +13 -0 (<0.001) |
| the same, stored re-run (A.9, in-flight count not recorded) | unsupported | all | 22 | 1.00 (0.85-1.00) | 0.34 (0.24-0.47) | 0.19-0.49 | 42/180 (12) | 446 | 0.28 | +0 -1 (1.000) | +0 -0 (1.000) |
| the same, stored re-run (A.9, in-flight count not recorded) | unsupported or partial | all | 64 | 0.81 (0.70-0.89) | 0.81 (0.70-0.89) | 0.67-0.94 | 42/180 (12) | 446 | 0.28 | +29 -0 (<0.001) | +12 -0 (<0.001) |
| qwen, effort low | unsupported | all | 20 | 1.00 (0.84-1.00) | 0.31 (0.21-0.43) | 0.16-0.48 | 45/180 (7) | 704 | 1.26 | +2 -5 (0.453) | +0 -0 (1.000) |
| qwen, effort low | unsupported or partial | all | 65 | 0.89 (0.79-0.95) | 0.91 (0.81-0.96) | 0.83-0.98 | 45/180 (7) | 704 | 1.26 | +36 -1 (<0.001) | +7 -0 (0.016) |
| qwen, effort low, re-run | unsupported | all | 21 | 1.00 (0.85-1.00) | 0.33 (0.23-0.45) | 0.18-0.51 | 46/180 (10) | 708 | 1.49 | +3 -5 (0.727) | +0 -0 (1.000) |
| qwen, effort low, re-run | unsupported or partial | all | 67 | 0.85 (0.75-0.92) | 0.89 (0.79-0.95) | 0.81-0.97 | 46/180 (10) | 708 | 1.49 | +34 -0 (<0.001) | +10 -0 (0.002) |
| qwen, effort medium | unsupported | all | 23 | 1.00 (0.86-1.00) | 0.36 (0.25-0.48) | 0.20-0.53 | 44/180 (10) | 815 | 1.75 | +4 -4 (1.000) | +0 -0 (1.000) |
| qwen, effort medium | unsupported or partial | all | 67 | 0.85 (0.75-0.92) | 0.89 (0.79-0.95) | 0.81-0.97 | 44/180 (10) | 815 | 1.75 | +34 -0 (<0.001) | +10 -0 (0.002) |
| deepseek-v4.1-flash, effort none (A.9, 3 in flight) | unsupported | all | 29 | 0.97 (0.83-0.99) | 0.44 (0.32-0.56) | 0.25-0.63 | 53/180 (23) | 412 | 0.71 | +5 -0 (0.062) | +1 -0 (1.000) |
| deepseek-v4.1-flash, effort none (A.9, 3 in flight) | unsupported or partial | all | 82 | 0.71 (0.60-0.79) | 0.91 (0.81-0.96) | 0.82-0.98 | 53/180 (23) | 412 | 0.71 | +35 -0 (<0.001) | +24 -0 (<0.001) |
| deepseek-v4.1-flash-thinking | unsupported | all | 34 | 1.00 (0.90-1.00) | 0.53 (0.41-0.65) | 0.36-0.70 | 43/180 (17) | 927 | 2.61 | +12 -1 (0.003) | +0 -0 (1.000) |
| deepseek-v4.1-flash-thinking | unsupported or partial | all | 77 | 0.78 (0.67-0.86) | 0.94 (0.85-0.98) | 0.86-1.00 | 43/180 (17) | 927 | 2.61 | +37 -0 (<0.001) | +17 -0 (<0.001) |
| deepseek-v4.1-flash-thinking, re-run (1 in flight) | unsupported | all | 31 | 0.97 (0.84-0.99) | 0.47 (0.35-0.59) | 0.29-0.66 | 43/180 (13) | 856 | 3.69 | +10 -3 (0.092) | +1 -0 (1.000) |
| deepseek-v4.1-flash-thinking, re-run (1 in flight) | unsupported or partial | all | 74 | 0.81 (0.71-0.88) | 0.94 (0.85-0.98) | 0.86-1.00 | 43/180 (13) | 856 | 3.69 | +37 -0 (<0.001) | +14 -0 (<0.001) |
| kimi-k3.1-pro, effort none | unsupported | all | 24 | 1.00 (0.86-1.00) | 0.38 (0.27-0.50) | 0.22-0.53 | 50/180 (14) | 460 | 0.70 | +3 -2 (1.000) | +0 -0 (1.000) |
| kimi-k3.1-pro, effort none | unsupported or partial | all | 74 | 0.81 (0.71-0.88) | 0.94 (0.85-0.98) | 0.87-1.00 | 50/180 (14) | 460 | 0.70 | +37 -0 (<0.001) | +14 -0 (<0.001) |
| glm-5.4, effort none | unsupported | all | 22 | 1.00 (0.85-1.00) | 0.34 (0.24-0.47) | 0.19-0.52 | 33/180 (1) | 1017 | 10.20 | +4 -5 (1.000) | +0 -0 (1.000) |
| glm-5.4, effort none | unsupported | cs | 14 | 1.00 (0.78-1.00) | 0.40 (0.26-0.56) | 0.19-0.64 | 18/90 (1) | 1017 | 10.20 | +2 -1 (1.000) | +0 -0 (1.000) |
| glm-5.4, effort none | unsupported | en | 8 | 1.00 (0.68-1.00) | 0.28 (0.15-0.46) | 0.05-0.52 | 15/90 (0) | 1017 | 10.20 | +2 -4 (0.688) | +0 -0 (1.000) |
| glm-5.4, effort none | unsupported or partial | all | 55 | 0.98 (0.90-1.00) | 0.84 (0.74-0.91) | 0.70-0.97 | 33/180 (1) | 1017 | 10.20 | +31 -0 (<0.001) | +1 -0 (1.000) |
| glm-5.4, effort none | unsupported or partial | cs | 32 | 0.97 (0.84-0.99) | 0.89 (0.74-0.95) | 0.69-1.00 | 18/90 (1) | 1017 | 10.20 | +18 -0 (<0.001) | +1 -0 (1.000) |
| glm-5.4, effort none | unsupported or partial | en | 23 | 1.00 (0.86-1.00) | 0.79 (0.62-0.90) | 0.59-1.00 | 15/90 (0) | 1017 | 10.20 | +13 -0 (<0.001) | +0 -0 (1.000) |
| glm-5.3-flash, effort none (1 in flight) | unsupported | all | 23 | 1.00 (0.86-1.00) | 0.36 (0.25-0.48) | 0.21-0.52 | 41/180 (7) | 1308 | 6.12 | +4 -4 (1.000) | +0 -0 (1.000) |
| glm-5.3-flash, effort none (1 in flight) | unsupported or partial | all | 64 | 0.89 (0.79-0.95) | 0.89 (0.79-0.95) | 0.79-0.98 | 41/180 (7) | 1308 | 6.12 | +34 -0 (<0.001) | +7 -0 (0.016) |
| qwen, effort none, corrected prompt | unsupported | all | 64 | 0.84 (0.74-0.91) | 0.84 (0.74-0.91) | 0.75-0.93 | 6/180 (2) | 472 | 0.30 | +31 -0 (<0.001) | +10 -0 (0.002) |
| qwen, effort none, corrected prompt | unsupported or partial | all | 70 | 0.83 (0.72-0.90) | 0.91 (0.81-0.96) | 0.82-0.98 | 6/180 (2) | 472 | 0.30 | +35 -0 (<0.001) | +12 -0 (<0.001) |

- **Reasoning effort alone does not move recall.** `qwen3.8-flash-next` at effort low (two runs) and medium flags
  about as many `unsupported` as at none (recall 0.31-0.36); `high` was not run. At low its `partial` holds fewer
  supported pairs (7 and 10 of 45-46, against 13 of 44), which is why its "or partial" row is more precise.
- **Other models.** `deepseek-v4.1-flash-thinking` is the only judge whose `unsupported` catches clearly more with no
  precision cost (12 more errors, p = 0.003, in its first run; its second run caught 10 more and lost 3, with one
  false alarm). `kimi-k3.1-pro` judges like today's model; `glm-5.4` flags as few `unsupported`, but its `partial`
  is almost always a real error: 1 of its 33 `partial` pairs is supported, and all 16 pairs that miss a single
  specific fact are `partial` there. It is slow on this gateway (10 s per pair at 2 in flight, about 110 s per
  section request). Every model got a probe first (`probe30.json`, 33 pairs of 8 whole sections; `scores/probe30/`).
  `gpt-oss-120b` (effort low) was dropped after it: 15 s and 2,700 tokens per pair,
  one section without a verdict. `glm-5.3-flash`, the faster glm, keeps less of
  that: 7 of its 41 `partial` pairs are supported.
- **Two judges that must both pass a pair** (`combine`, `scores/combined/`): flagging `unsupported`,
  deepseek-thinking with any second judge adds at most one catch over deepseek-thinking alone (with `partial`
  flagged too, at most two, at precision 0.67-0.78), at about twice the cost. No judge exposes a confidence, so a stricter second question
  for low-confidence `supported` verdicts could not be tried.
- **A corrected prompt.** The misses have a visible prompt cause: the prompt defines `partial` as "states the main
  point, but the sentence adds a specific fact ... or an additional cause or consequence", so a missing date, place or
  name and an unstated conclusion land in `partial`, which the check does not act on (12 of the 15 single-detail
  misses, 10 of the 16 `inference` misses). One corrected prompt (`prompt_strict/book/citation_support.md`: every
  specific fact and every conclusion must be stated, `partial` only for a stated fact worded more strongly) was
  written from the labelling guideline before it was scored, and a third of the pairs (`holdout.json`, 62 pairs, whole
  excerpt clusters, per language; `bench_citation_support.py holdout` rebuilds it) held out; the misses of all 180
  had been read before the split. The held-out third has only 2 of the 19 `inference` pairs, so it tests the
  missing-detail half of the correction more than the conclusion half. On the held-out pairs
  it flags with precision 0.90 (0.74-0.96) and recall 0.90 (0.74-0.96), today's check 1.00 and 0.48, today's check
  flagging `partial` too 0.85 and 0.97; on all 180, 0.84 and 0.84 against 0.81 and 0.84. So it moves the line between
  `partial` and `unsupported` to where flagging `partial` already puts it, and judges no better: not adopted.

**Two-stage checks** (`cascade`, computed from the stored verdicts, no new requests): stage 1 is the fast judge; its
`unsupported` is flagged, its `supported` passes, and only its `partial` pairs (about a quarter) go to a slower
judge, which flags them when it says `unsupported` or `partial`. The variants: stage 2 flags on `unsupported` only;
stage 2 also sees the pairs stage 1 passes but `deepseek-v4.1-flash` (effort none) does not call `supported`.

| two-stage check | language | to stage 2 | flagged | precision | recall | recall, sections resampled | tokens | s | catches | false alarms |
|---|---|---:|---:|---|---|---|---:|---:|---|---|
| qwen none -> glm-5.4 | all | 24% | 52 | 0.98 (0.90-1.00) | 0.80 (0.68-0.88) | 0.64-0.94 | 694 | 3.26 | +28 -0 (<0.001) | +1 -0 (1.000) |
| qwen none -> glm-5.4, stage 2 flags `unsupported` only | all | 24% | 27 | 1.00 (0.88-1.00) | 0.42 (0.31-0.54) | 0.25-0.60 | 694 | 3.26 | +4 -0 (0.125) | +0 -0 (1.000) |
| qwen none -> glm-5.4, also what deepseek-v4.1-flash does not pass | all | 34% | 55 | 0.98 (0.90-1.00) | 0.84 (0.74-0.91) | 0.70-0.97 | 1208 | 4.99 | +31 -0 (<0.001) | +1 -0 (1.000) |
| qwen none -> glm-5.3-flash | all | 24% | 56 | 0.93 (0.83-0.97) | 0.81 (0.70-0.89) | 0.66-0.94 | 766 | 2.26 | +29 -0 (<0.001) | +4 -0 (0.125) |
| qwen none -> deepseek-thinking (two stage-2 runs) | all | 24% | 59 | 0.90 (0.80-0.95) | 0.83 (0.72-0.90) | 0.68-0.96 | 673 | 1.40 | +30 -0 (<0.001) | +6 -0 (0.031) |
|  | all | 24% | 58 | 0.91 (0.81-0.96) | 0.83 (0.72-0.90) | 0.68-0.96 | 655 | 1.67 | +30 -0 (<0.001) | +5 -0 (0.062) |
| qwen none -> deepseek-thinking, stage 2 flags `unsupported` only | all | 24% | 34 | 1.00 (0.90-1.00) | 0.53 (0.41-0.65) | 0.36-0.70 | 673 | 1.40 | +11 -0 (<0.001) | +0 -0 (1.000) |
| qwen none -> deepseek-thinking, also what deepseek-v4.1-flash does not pass | all | 34% | 69 | 0.86 (0.75-0.92) | 0.92 (0.83-0.97) | 0.84-0.99 | 1178 | 2.37 | +36 -0 (<0.001) | +10 -0 (0.002) |
| qwen low -> glm-5.4 | all | 25% | 52 | 0.98 (0.90-1.00) | 0.80 (0.68-0.88) | 0.65-0.94 | 958 | 3.81 | +29 -1 (<0.001) | +1 -0 (1.000) |
| qwen low -> glm-5.3-flash | all | 25% | 57 | 0.95 (0.86-0.98) | 0.84 (0.74-0.91) | 0.73-0.95 | 1031 | 2.79 | +32 -1 (<0.001) | +3 -0 (0.250) |
| **qwen low -> deepseek-thinking** | all | 25% | 59 | 0.95 (0.86-0.98) | 0.88 (0.77-0.94) | 0.78-0.96 | 936 | 1.91 | +34 -1 (<0.001) | +3 -0 (0.250) |
| **qwen low -> deepseek-thinking** | cs | 25% | 32 | 0.97 (0.84-0.99) | 0.89 (0.74-0.95) | 0.73-1.00 | 936 | 1.91 | +18 -0 (<0.001) | +1 -0 (1.000) |
| **qwen low -> deepseek-thinking** | en | 25% | 27 | 0.93 (0.77-0.98) | 0.86 (0.69-0.95) | 0.75-1.00 | 936 | 1.91 | +16 -1 (<0.001) | +2 -0 (0.500) |
| the same, stage 2 re-run | all | 25% | 59 | 0.95 (0.86-0.98) | 0.88 (0.77-0.94) | 0.78-0.96 | 918 | 2.18 | +34 -1 (<0.001) | +3 -0 (0.250) |
| the same, stage 1 re-run | all | 26% | 63 | 0.89 (0.79-0.95) | 0.88 (0.77-0.94) | 0.78-0.96 | 945 | 2.16 | +33 -0 (<0.001) | +7 -0 (0.016) |
| the same, both re-runs | all | 26% | 61 | 0.90 (0.80-0.95) | 0.86 (0.75-0.92) | 0.75-0.95 | 927 | 2.44 | +32 -0 (<0.001) | +6 -0 (0.031) |

The tokens and seconds of a two-stage row are estimates (stage 2's whole-set cost times the share it would judge),
not measurements: a slow stage-2 model pays per request more than per pair, so they are lower bounds (the run
costs below are measured per request). The cascade keeps most of the slow judge's accuracy at the cost of judging a
quarter of the pairs twice. The rules
were chosen on all 180 pairs, the held-out third included, so the held-out row is no independent test here (it was
for the prompt); it is easier than the rest (most of its errors are `related`), and the other two thirds are the
harder test:

| configuration | pairs | flagged | precision | recall | catches | false alarms |
|---|---|---:|---|---|---|---|
| today's check | held-out third (62 pairs) | 14 | 1.00 (0.78-1.00) | 0.48 (0.31-0.66) | +0 -0 (1.000) | +0 -0 (1.000) |
| today's judge flagging `partial` too | held-out third (62 pairs) | 33 | 0.85 (0.69-0.93) | 0.97 (0.83-0.99) | +14 -0 (<0.001) | +5 -0 (0.062) |
| deepseek-thinking alone | held-out third (62 pairs) | 17 | 1.00 (0.82-1.00) | 0.59 (0.41-0.74) | +4 -1 (0.375) | +0 -0 (1.000) |
| glm-5.4 alone, flagging `partial` too | held-out third (62 pairs) | 27 | 1.00 (0.88-1.00) | 0.93 (0.78-0.98) | +13 -0 (<0.001) | +0 -0 (1.000) |
| qwen none -> glm-5.4 | held-out third (62 pairs) | 27 | 1.00 (0.88-1.00) | 0.93 (0.78-0.98) | +13 -0 (<0.001) | +0 -0 (1.000) |
| qwen none -> deepseek-thinking | held-out third (62 pairs) | 30 | 0.93 (0.79-0.98) | 0.97 (0.83-0.99) | +14 -0 (<0.001) | +2 -0 (0.500) |
| **qwen low -> deepseek-thinking** | held-out third (62 pairs) | 27 | 1.00 (0.88-1.00) | 0.93 (0.78-0.98) | +13 -0 (<0.001) | +0 -0 (1.000) |
| the same, stage 1 re-run | held-out third (62 pairs) | 29 | 0.93 (0.78-0.98) | 0.93 (0.78-0.98) | +13 -0 (<0.001) | +2 -0 (0.500) |
| today's check | the other two thirds (118 pairs) | 9 | 1.00 (0.70-1.00) | 0.26 (0.14-0.42) | +0 -0 (1.000) | +0 -0 (1.000) |
| today's judge flagging `partial` too | the other two thirds (118 pairs) | 34 | 0.76 (0.60-0.88) | 0.74 (0.58-0.86) | +17 -0 (<0.001) | +8 -0 (0.008) |
| deepseek-thinking alone | the other two thirds (118 pairs) | 17 | 1.00 (0.82-1.00) | 0.49 (0.33-0.64) | +8 -0 (0.008) | +0 -0 (1.000) |
| glm-5.4 alone, flagging `partial` too | the other two thirds (118 pairs) | 28 | 0.96 (0.82-0.99) | 0.77 (0.61-0.88) | +18 -0 (<0.001) | +1 -0 (1.000) |
| qwen none -> glm-5.4 | the other two thirds (118 pairs) | 25 | 0.96 (0.80-0.99) | 0.69 (0.52-0.81) | +15 -0 (<0.001) | +1 -0 (1.000) |
| qwen none -> deepseek-thinking | the other two thirds (118 pairs) | 29 | 0.86 (0.69-0.95) | 0.71 (0.55-0.84) | +16 -0 (<0.001) | +4 -0 (0.125) |
| **qwen low -> deepseek-thinking** | the other two thirds (118 pairs) | 32 | 0.91 (0.76-0.97) | 0.83 (0.67-0.92) | +21 -1 (<0.001) | +3 -0 (0.250) |
| the same, stage 1 re-run | the other two thirds (118 pairs) | 34 | 0.85 (0.70-0.94) | 0.83 (0.67-0.92) | +20 -0 (<0.001) | +5 -0 (0.062) |

**What a run would pay.** In the December books the check sent 24 requests (English) and 85 (Czech), about 10 s each,
16 % and 15 % of the run's LLM time. One check of the snapshot's finished books (below), 1 request in flight, measured
  per request: today's judge about 4 s; at effort low 11-16 s; deepseek-thinking on the `partial` pairs of a section
  6-16 s; glm-5.4 30-63 s even for one or two pairs. For one pass over the English book the two-stage check with
  stage 1 at effort low took 15 stage-1 requests and 163 s, and 94 s of stage 2, against about 65 s today; over
  the Czech book (36 sections with citations) 36 requests and 561 s, and 428 s of stage 2, against about 155 s.
  (Stage 2 was measured in two batches, the `partial` pairs of the effort-none stage 1 first and then those only
  effort low added, so 16 and 40 requests; in a run it is at most one request per section and check.) A run checks
  each section 1.6-2.4 times (the requests above), three sections at a time, so the estimate is about 1.5-2 more
  minutes on the English book and 8-11 on the Czech one, before any revision round the new flags cause; stage 1 at
  effort none saves about half of that, glm-5.4 as stage 2 costs about 25 minutes more on the Czech book. These are
  estimates from request times, not a measured run.

**On the snapshot's finished books** (new engine, run 1: every cited pair of the final
sections, as C.4 collected them, today's verdicts stored), the check as it ran left 3 flags in 3 of 15 English sections
and none in 36 Czech ones. The same finished text under the two-stage checks:

| book | citations | today | qwen none -> deepseek-thinking | qwen low -> deepseek-thinking | qwen none -> glm-5.4 |
|---|---:|---|---|---|---|
| English | 90 | 3 (3 sections) | 9 (7 sections) | 8 (8 sections) | 8 (7 sections) |
| Czech | 285 | 0 | 40 (23 of the 36 sections with citations) | 45 (23 sections) | 26 (20 sections) |

In a run the revision loop would answer these first, so they bound what the author would be left with; Part 2 of
issue #461 measures it. Stage 2's reason names what is missing (deepseek-thinking on a labelled pair: "The excerpt gives the imperial
coronation date 5 April 1355, but it does not say the coronation took place in Rome or that it was the peak of
Karel's career"), so a card for a stage-2 `partial` can say what to fix in one step.

The owner chose the two-stage check with stage 1 at effort low, to become the default only if end-to-end runs of both
bench books held up (issue #461, Part 2). They did not; see the next subsection.

#### The two-stage check on finished books: no measurable gain (issue #461, Part 2)

The two-stage check (`AUTOGENBOOK_CITATION_CHECK_TWO_STAGE=1`; stage 1 the main model at effort low, stage 2
`deepseek-v4.1-flash-thinking` on stage 1's `partial` pairs) was run end to end on both bench books on 27 December
2026: production's models and the environment of C.7, engine concurrency 3, one run at a time, no 429 that was not
retried. Two variants: a stage-2 `partial` (a missing detail) as a **major** card, which forces a revision round like
any citation issue, and as a **minor** card, which never forces a round (an `unsupported` stays major). "Before" is the
benchmark's new run 1 (C.1), its second run the noise reference; the code differs from theirs by the merges since
`bc06586`.

| | English: before (run 1 / run 2) | detail major | detail minor | Czech: before (run 1 / run 2) | detail major | detail minor |
|---|---|---|---|---|---|---|
| wall time | 464 / 500 s | 621 s | 562 s | 1,638 / 2,237 s | 2,768 s | 2,522 s |
| tokens | 491k / 491k | 644k | 605k | 1.98M / 1.99M | 2.53M | 2.32M |
| check requests, stage 1 / stage 2 | 24 / - | 35 / 15 | 30 / 20 | 85 / - | 106 / 49 (and 3 timed out¹) | 92 / 49 |
| sections at the round limit (2 rounds), with a serious issue still open | 1 (0) / 2 (0) of 15 | 4 (4) of 15 | 4 (2) of 14 | 8 (7) / 6 (5) of 38 | 20 (9) | 12 (9) |
| final check verdicts: supported / partial / unsupported (of them missing detail) | 77 / 13 / 0 | 81 / 0 / 4 (2) | 90 / 0 / 7 (6) | 229 / 56 / 0 | 315 / 0 / 5 (4); 4 not judged (table rows) | 287 / 0 / 35 (31) |
| check cards left for the author | - | 2 major | 1 major, 4 minor | - | 5 major | 4 major, 30 minor |
| `unsupported_claim` cards (a citation the revision removed) | 3 / 3 | 5 | 3 | 6 / 14 | 6 | 17 |
| words; sections within ±25 % of the page budget | 5,689; 15 of 15 | 5,710; 13 of 15 | 5,972; 14 of 14 | 32,273; 35 of 38 | 32,112; 35 of 38 | 31,576; 36 of 38 |

¹ The detail-major arms ran before stage 2's answer was capped (`AUTOGENBOOK_CITATION_CHECK_SECOND_MAX_TOKENS`, added
for the minor arms): three Czech stage-2 attempts ran into the client's 300 s timeout and were retried, which adds to
that arm's wall time.

**Do the sources support the final citations?** 60 final citations per arm and book (seed 461; all three arms of a book
mixed in one blind sheet of 180, the method of C.4), labelled by two fresh language-model agents; agreement on supports /
not 172 and 177 of 180:

| book | before | detail major | detail minor |
|---|---|---|---|
| English: supported by both labellers, of 60 (95 % CI) | 51, 0.85 (0.74-0.92) | 52 (0.76-0.93), p 0.79 | 52 (0.76-0.93), p 0.79 |
| Czech | 51, 0.85 (0.74-0.92) | 52 (0.76-0.93), p 0.79 | 53 (0.78-0.94), p 0.59 |

(Mean of the two labellings: English 0.87 / 0.89 / 0.89, Czech 0.86 / 0.88 / 0.88; p of a two-proportion test against
before.) What the check's final verdict means on these samples, against the agreed labels:

| book, arm | passed: truly supported | partial (amber, no card) | flagged: truly not supported |
|---|---|---|---|
| English, before | 48 of 52 (3 not, 1 split) | 3 of 8 supported (4 not, 1 split) | - |
| English, detail major | 52 of 57 (3 not, 2 split) | - | 2 of 3 (1 split) |
| English, detail minor | 51 of 55 (2 not, 2 split) | - | 3 of 5 (1 supported, 1 split) |
| Czech, before | 51 of 53 (1 not, 1 split) | 0 of 7 supported (7 not) | - |
| Czech, detail major | 52 of 59 (5 not, 2 split) | - | 1 of 1 |
| Czech, detail minor | 53 of 58 (5 not) | - | 2 of 2 |

What this shows:
- **The labelled set's gain does not reach the finished book.** On drafts, the two-stage check's recall was 0.88
  against 0.36 (the table above). On the finished books the share of supported citations is 0.87 to 0.89 in
  English and 0.86 to 0.88 in Czech: not distinguishable at 60 per arm. The labelled set is made of *draft*
  citations, before the review loop; precision and recall measured there do not predict what is left in a finished
  book, where the loop has already removed most of what any check finds, and what is left is what neither rule sees.
- **It costs.** English +62-98 s and +23 % tokens with detail cards minor; Czech +5 to +15 min and +17 %. With detail
  cards major, 11 of the 20 Czech sections at the round limit got their second round only for missing-detail cards,
  which the round then often failed to settle (English 3-1-2: the same detail flagged before and after it); with
  them minor, the limit hits come from reviewer grounding issues and from new `unsupported` flags on what a round
  rewrote (English 4 of 14, against 1-2 before; Czech 12, against 6-8).
- **The amber `partial` status does real work on finished text.** All 7 Czech and 4 of the 8 English amber citations
  of the before samples are truly unsupported (one more split). The two-stage check resolves those pairs, and in Czech
  it passes some that were truly unsupported: "passed" fell from 51 of 53 truly supported to 53 of 58. On these
  samples a minor card on every amber citation, at no model cost, would have been right 4-5 of 8 times in English
  and 7 of 7 in Czech.
- **What neither rule finds**: the citations that pass and are truly unsupported (English 2-3 of 52-57 by both
  labellers and 1-2 more by one, Czech 1-5 of 53-59 and up to 2 more by one) are mostly a sentence that applies or generalises a short excerpt: a definition cited for a claim about
  what strengthens or follows from it ("... in line with the goal of building AI literacy" against an excerpt that
  only defines AI literacy, cited 3 times in Czech), a table cited for a generalisation ("the standard switching
  technology of the era"), a causal link ("paved the way"), or a missing descriptor ("special-purpose"). Few contain
  numbers (2 of 13 in English, none in Czech); they are 14-33 words long and cluster on a few excerpts (five Czech
  ones on `genai_teaching_guide.md` chunks 20-21; four English ones on the table on page 2 of `stored_program.pdf`). A
  check aimed at them would be an `inference` question, not a stricter `partial`.

So the check stays single-stage by default (issue #461): `AUTOGENBOOK_CITATION_CHECK_TWO_STAGE` and the stage
settings are in place (docs/CONFIGURATION.md) and default to today's rule, the app's figures are unchanged, and
the bench (`bench_citation_support.py score|regress --rule engine`) and `scripts/check_models.py` judge by whatever
rule a deployment sets. The on-demand citation check (#391) uses the run's check and so follows the setting; the
chapter-summary judge (#447) keeps today's single-stage judge, with which it was measured. The score files, sheets
and labels of these runs are kept with the raw data (C.7), not in the repository.

### A.10 Checking the citations an author adds (issue #390, A4)

`--check-citations` (with `--check-keys 1-1,2-3`, else every leaf with text) runs only the final
citation check of a run on the sections as they stand in `out/sections/` (`BookRun.run_check`):
per section the excerpts its citation record names (`recorded_excerpts`) and the verdicts it holds
(`SupportCheck.remember`: the same sentence, key and excerpt keep their verdict, no request), so only
what changed since - a citation added by hand or through the copilot, an edited sentence - is
judged, against the key's chunk or page in the saved knowledge base, never a new search (a key's
single recorded text stands in for a sentence the record lacks only for a chunk key; a new page or
source citation gets its own page window). A section without text is skipped. The check being
off, or a judge request failing, fails the run: in this mode the check is the whole job. It writes
each section's `section_citations/<key>.json` and replaces the check's issues in its review
(`replace_support_issues`: an `unsupported_claim` goes once its sentence cites an excerpt that is
judged again), anchored to the text; nothing is generated (`run_kind: "check"`, `stats.checked`).
The web app runs it as a `citation_check` run with concurrency 1.

Measured on a real English book (4 sections, about 6 pages, prod's models, 25 Dec):

| what was checked | requests | pairs judged | seconds | tokens |
| --- | --- | --- | --- | --- |
| the whole book, nothing changed since the run | 0 | 0 | 2 | 0 |
| the whole book after 9 citations added by hand | 2 | 8 | 8 | 7.3k |
| the whole book with no record to reuse (a run before #369) | 4 | 27 | 21 | 14.7k |

At most one request was in flight. Of the 9 hand citations (page keys, as the editor's picker writes
them, labelled beforehand from the cited page):
- the 4 true ones passed;
- the 2 false ones were flagged, each with a review card;
- the half-true one came back `partial`;
- the whole-source one was not judged;
- one fact taken from page 2 but cited as page 1 passed. A page key was judged against the chunks that
  start on that page, and a chunk running past the page break carries the next page's first lines. Fixed by
  issue #392: on a rebuilt knowledge base, all 8 judgeable citations now get the right verdict (see below).

Re-judged without its record, the same book got a different verdict on 5 of 27 pairs (2 flags lost, 2
new). The check then reads knowledge-base windows, not the excerpts the writer was shown. This is why
the recorded excerpts and verdicts are reused. A 60-page book with every citation new would take
about 40 requests and 3-4 minutes, one at a time.

A copilot suggestion that adds a citation is left unchecked when it is accepted, until the author
asks: the check spends the acceptor's key, an accepted suggestion is often edited further at once
(which would make a check at accept time stale), and "Not auto-checked" says exactly what is known.

### A.11 Repairing an unsupported citation (A2b)

With `AUTOGENBOOK_CITATION_REPAIR=1`, in each revision round, before the reviser, the engine repairs the
sentences the citation check found unsupported (`engine/pipeline/repair.py`, `BookRun._repair_support`). Both
steps are off by default; see the result below.
1. **Re-cite.** The project's sources are searched for the sentence. Each candidate is judged against the
   excerpt every later check reads for its key, never the search's own text, so the verdict holds to the
   final check. The unsupported key is replaced by a candidate the check finds states the sentence; the words
   stay.
2. **Rewrite (opt-in, `AUTOGENBOOK_CITATION_REWRITE=1`).** The sentence is rewritten to what its cited excerpt
   says. A rewrite is kept only when:
   - its citation markers are exactly the old ones;
   - a second request classifies it as narrowing or correcting the original, not replacing it;
   - the check passes the new sentence.
3. **Leave.** Otherwise the reviser gets the issue as before (#366).

The round records each repair: outcome `recited` / `rewritten`, with the sentence before and after and the
key cited instead.
- The round's `before` is the repaired text, so the reviser's diff starts after the repair, and an undone
  round reverts to the repaired text.
- A repair is recorded as standing only while its sentence is in the text the round leaves. If the reviser
  rewrote it again, the outcome is `open` and the check judges the sentence anew.
- Only sentences the review raised as unsupported citations are repaired. A grounding issue a reviewer
  raised on the same sentence stays the reviser's, and its quote follows the repaired text.
- The repair's judge verdicts join the run's check, so later checks of the same pair reuse them.
- Run statistics: `citation_support.recited`, `.rewritten`, and `.repair_left`, counted per round.
- The same loop serves papers, so papers get the repair too.
- A round left with nothing to revise after its repairs still makes one verifier request; that request is
  the re-check.

**Measured on 26 December 2026.** The drafts of the D7 runs (A.6) were replayed with the repair on, against
the D7 whole-rewrite runs (same drafts, repair off). Prod model `qwen3.8-flash-next`.

| book | run | unsupported sentences in the loop | re-cited | rewritten | left to the reviser: fixed / citation removed / still open | flagged / uncited at the end |
|---|---|---|---|---|---|---|
| Czech | repair off | 14 | - | - | 7 / 7 / 0 | 0 / 7 |
| | first version (rewrite on, no faithfulness check, search text judged) | 13 | 1 | 5 | 3 / 3 / 1 | 2 / 3 |
| | shipped logic, rewrite on | 14 | 1 | 1 | 5 / 5 / 2 | 2 / 5 |
| | after the review's fixes, re-cite only | 9 | 3 entries (2 sentences) | - | 3 / 3 / 0 | 1 / 3 |
| English | repair off | 4 | - | - | 1 / 2 / 1 | 2 / 2 |
| | shipped logic, rewrite on | 2 | 0 | 0 | 2 / 0 / 0 | 0 / 0 |

Reading the table:
- The reviewer and the check run again in a replay, so the number of unsupported sentences and the end state
  vary between runs. The differences at the end (0 vs 2 flagged in Czech, 2 vs 0 in English) are within that
  variance, not an effect of the repair.
- The first version's one re-citation did not hold. The verifier flagged it, the next round put the old key
  back, and the final check flagged that one. The first version had judged the search's text, not the
  excerpt later checks read; the shipped logic judges the latter.
- The two "shipped logic" rows predate the review's fixes. Those fixes tighten when a rewrite is attempted
  and how repairs are recorded. The row "after the review's fixes" was run with re-citation only.
- Re-citation was rare: 1, 1 and 2 sentences in the Czech runs, none in English. These bench books have 2 and
  5 sources, so a sentence rarely has a second excerpt that states it.
- In the run after the review's fixes, one sentence (4-4) has two entries. The reviser put its old key back
  in round 1, and round 2 re-cited it again; the exact "did the repair stand" check that now records this as
  `open` came after that run. Another (9-3) was put back by round 2 and ended flagged. Only one re-citation
  is in the final text.

**Hand check.** Two independent labellers, this workstream and an agent blind to the first labels, labelled
the repaired sentences with the #374 guideline. The items and both label sets are in
`scripts/bench_data/citation_repair/`.
- Of the repairs in these runs, 8 are labelled: 3 re-citations and 5 rewrites.
- The 2 left out, both from the first version, had no excerpt in the final record:
  - `cs-repair:9-3`, the re-citation that did not hold (see above);
  - `cs-repair:2-1`, a rewrite that clearly replaced the claim and that the reviser then overwrote.

| item | kind | support (A / B) | the rewrite against the original (A / B) |
|---|---|---|---|
| 1 | re-cited (shipped logic) | supports / supports | - |
| 2 | rewritten (shipped logic, faithfulness check passed) | supports / supports | replaced / corrected |
| 3 | rewritten (first version) | supports / supports | replaced / replaced |
| 4 | rewritten (first version) | supports / supports | corrected / replaced |
| 5 | rewritten (first version) | supports / supports | narrowed / narrowed |
| 6 | rewritten (first version) | supports / supports | replaced / replaced |
| 7 | re-cited (after the fixes) | no / partial | - |
| 8 | re-cited (after the fixes) | no / no | - |

Result:
- **Both steps are off by default.** The mechanism, its recording in the rounds, and "what the review changed"
  ship for the owner to switch on.
- **Re-citation.** The check passed all 3 re-citations, but only 1 is truly supported (A and B). One was
  `no` to both labellers; the other `no` to A and `partial` to B. Choosing among several candidates the one
  the check passes picks up the check's occasional false `supported`. On the labelled set about 1 passed pair
  in 10 is wrong; here the candidates were chosen because they passed.
- **Rewriting.** Every rewrite is supported by its excerpt, but both labellers found that 3 of the 5 changed
  what the sentence asserts instead of narrowing or correcting it; they differ only on which ones. Counting
  the excluded 2-1, at least 4 of 6. One of them (item 2) had passed the faithfulness check.
- **Small samples:** 3 re-citations, 5 rewrites.

To enable either by default, it would need:
- **For re-citation**, a stronger bar than one `supported`: for example two independent judges, or the
  candidate judged `supported` twice, re-measured on a project with more overlapping sources.
- **For rewriting**, a reliable way to keep the claim: on these runs neither the prompt nor the
  faithfulness check did.

### A.12 A page citation reads only its page (issue #392)

**The cause.** The extractor glues a paragraph broken by a page break back together
(`_join_cross_page_paragraphs`), and the glued block keeps the page it starts on. Its continuation (the next
page's first lines) therefore landed in the earlier page's chunks, and a page key such as
`[kb_<source>_page_1]` was judged against text from page 2.

**The fix.**
- A glued block records where each later page begins in it (`Block.page_breaks`, offsets into its text),
  and its chunks carry this as `Chunk.page_breaks`.
- A page key's window takes, from each chunk of the source, only the text on that page (`page_text`): a
  chunk's own page up to its first break, plus any continuation of the previous page's paragraph that falls
  on this page.
- A sentence the break cuts counts for both pages, so a citation of it by either page reads it whole, and a
  word hyphenated across the break stays inside it. The reach is bounded: at most 200 characters on either
  side (`REACH`), cut at the nearest full stop. Footnote markers such as `[ 12 ]` stop the sentence splitter
  from ending a sentence, so without the bound a "sentence" ran on for hundreds of characters.
- An over-long paragraph is split into pieces made of its sentences. Its breaks are mapped through those
  sentences, with no text search, so whitespace and closing quotes or brackets cannot move them.
- A second glue on the same page is not a page change.

**What does not change.**
- A chunk keeps the page it starts on, so no chunk key changes.
- Chunk keys (`..._page_3_1`) still read their whole chunk, as the writer was shown it.

**Older knowledge bases.** A source extracted before this change has no page breaks and keeps the old window
until it is extracted again: a new source, or `--rebuild-kb`, which forces a fresh extraction. Nothing is
re-extracted on its own, so no OCR or extraction cost lands on existing projects. A section whose citation
record was written before this change also keeps the page excerpt the record holds: a re-check reads the
recorded excerpt first.

**Measured.**
- On the labelled set of A.9, all 180 pairs cite chunk keys, so no pair's excerpt changes. Precision and
  recall stay 1.00 and 0.36 by construction.
- On the nine hand citations of A.10, re-judged on a knowledge base rebuilt with this change:
  - 15 page breaks in the 5 PDFs, carried by 16 chunks; each falls at the start of the next page's text;
  - the most any page now takes from a neighbouring page is 190 characters (the bounded cut sentence);
  - the wrong-page citation ("Assembly of the computer began in June 1944", cited as page 1, stated on page
    2) went from `supported` to `unsupported`, and its page-1 window no longer holds the sentence;
  - the other 7 judgeable citations kept their verdicts, so all 8 now match their labels;
  - that is one judge run before and one after.

### A.13 Writing from quotes (A5, a prototype)

**What it does.** With `AUTOGENBOOK_WRITE_FROM_QUOTES=1` (off by default, CLI only), a book section is
written in two steps:
1. **Select.** An agent (`book/quotes`) selects, from the section's retrieved excerpts, the spans the
   section will rest on: one or two whole sentences each, copied from one excerpt and given under its cite
   key, with the point the section will make with it.
2. **Check, deterministically.** The engine keeps a quote only where it stands word for word, from a
   word's start to a word's end, in the excerpt the selector was shown, or in the chunk or the page its key
   names in the knowledge base (`engine/pipeline/quotes.py:check_quotes`; whitespace, case, typographic
   quotes and dashes are folded).
   A page key is checked against the text on that page only (A.12).
3. **Write.** The writer (`book/writer_quotes`) is shown only the kept quotes and cites each one's key.
   It writes in the book's language; the quotes stay in the sources' language.
4. **Judge.** The review loop and its citation check run as for any draft, with the same retrieved
   excerpts, so the verdicts compare.

The kept and dropped quotes are saved per section in `.kb_cache/engine/quotes/<key>.json` (never uploaded).

**Measured.** Real runs of both bench books with prod's models, each with today's loop and with
quotes. The Czech outline comes from the spec, so both Czech runs share it. The English outline is
generated: `en-quotes-same` and a second run of today's loop (`en-base2`) were written on `en-base`'s
outline, the latter to show how far two runs of the same setup differ. Data:
`scripts/bench_data/quote_writing/`.

| run | draft: cited sentences | draft: found unsupported | final citations | passed | partly supported | unsupported | tokens | minutes |
|---|---|---|---|---|---|---|---|---|
| cs, today's loop | 254 | 7 (2.8 %) | 330 | 284 (86 %) | 45 | 1 | 1.97 M | 30.6 |
| cs, quotes | 233 | 8 (3.4 %) | 321 | 263 (82 %) | 57 | 1 | 2.07 M | 28.8 |
| en, today's loop | 91 | 3 (3.3 %) | 82 | 59 (72 %) | 20 | 3 | 0.62 M | 9.4 |
| en, today's loop, again | 78 | 4 (5.1 %) | 90 | 71 (79 %) | 17 | 2 | 0.52 M | 8.8 |
| en, quotes, same outline | 80 | 1 (1.3 %) | 82 | 62 (76 %) | 20 | 0 | 0.54 M | 7.8 |
| en, quotes, own outline | 80 | 0 | 81 | 71 (88 %) | 10 | 0 | 0.58 M | 8.9 |

- **The deterministic check dropped nothing.** 298 quotes were selected (178 Czech, 120 English), and all
  298 stood verbatim in what their key names (measured with the check before review added the whole-word
  rule and the wider dash folding). The selector copies reliably. The citations that fall short do so
  by what the sentence adds beyond its quote (the labellers' `inference` and `related` cases), which a
  verbatim check cannot see.
- **The judge's verdicts are as reliable in both modes.** Two independent labellers (#374's guideline,
  agreement 69 of 72) labelled 72 citations sampled from the final records: 10 passed and 8 partly
  supported per run, from both languages and both modes, shuffled and blind to run and verdict.

  | mode | passed, truly supported | partly supported, truly supported |
  |---|---|---|
  | today's loop | 38 of 40 labels (0.95) | 11 of 32 (0.34) |
  | quotes | 38 of 40 (0.95) | 14 of 32 (0.44) |

  So a passed citation is as trustworthy in both modes. This sample measures final texts, unlike A.9,
  which measured the check on drafts. Each cell is 20 items (16 for partly supported), labelled twice, so
  0.34 against 0.44 is within noise.
- **Weighted by those rates (pooled over both languages), the share of citations that are truly supported:**
  - Czech: 0.86 with today's loop, 0.86 with quotes;
  - English: 0.77 and 0.81 with today's loop; 0.83 with quotes on the same outline, 0.89 on its own outline.

  With each language's own rates the two books point in opposite directions (Czech 0.92 against 0.83,
  English 0.71 against 0.85), and each of those cells holds only 10 items (8 for partly supported): no consistent difference is
  detectable at this sample size.
- **Unsupported at the end.** Czech: 1 and 1. English: 3 and 2 with today's loop, 0 and 0 with quotes.
  The draft check found fewer unsupported English sentences with quotes too (1 and 0 against 3 and 4).
  These counts are small, and the check finds about a third of what is unsupported (recall 0.36, A.9).
- **What the final figures mix.** Only the draft is written from quotes. The reviser and the later passes
  still see the full retrieved excerpts, so a final text's citations mix the quote writer's and the
  reviser's.
- **The blind pairwise judge** (`kimi-k3.1-pro`, seed 249, sign test) finds no difference in the final
  texts: overall 19 to 19 in Czech and 9 to 8 in English. Grounding and coverage of the brief are also
  undecided (Czech 20 to 16 and 20 to 13; English 8 to 7 and 5 to 4). On the drafts it leaned to today's loop
  in English (11 to 5 overall, p 0.21). In Czech the quote drafts were better structured (18 to 7, p 0.04,
  uncorrected) but not better overall (16 to 22). Two runs of today's loop on the same outline differed
  more than any pair above (14 to 3 overall, p 0.01): run-to-run variation is larger than the effect of
  writing from quotes.
- **Cost:** within a run's variation. Czech used 5 % more tokens and 6 % less time; English used 14 % fewer
  tokens than the first run of today's loop and 4 % more than the second.

**Recommendation: drop.**
- The verbatim check, the one part the mode adds, never fired.
- The blind judge finds the final texts level in both languages.
- The cost is the same.
- The share of truly supported citations shows no consistent difference: the Czech book leans slightly to
  today's loop, the English one to quotes.
- The sample is small. The English hint (fewer unsupported citations) is the one thing worth re-measuring
  on more books before reconsidering.

The setting stays off. The code is small (`engine/pipeline/quotes.py`, two prompts) and can be removed in
one change if the owner agrees; it is kept for now so the measurement can be repeated on other books.
Removed in #483 (issue #482): the owner agreed with the recommendation, as the measurement found no gain;
the code can still be read in #419, and the measurement's data stays in `scripts/bench_data/quote_writing/`.

### A.14 Cards with nothing to do, and a replaced term in the wrong case (issue #372)

The issue reported two things from one Czech run: a consistency patch that pasted a replaced term in
its dictionary form ("nazývanou Univerzita pražská"), and review cards whose required fix says that
nothing needs fixing. Both were counted first, on 14 real runs of the two bench books with prod's models
(7 Czech, 7 English; the runs of A.6, A.11 and A.13).

**No-op cards.**
- Over the 14 runs, 1,938 distinct required fixes (counted per run; 1,891 across all runs) were read. 7 of
  them open by saying nothing needs to change, 4 of them consistency findings and 3 reviewer issues of type
  `length`. All 7 are minor; both languages; at most two per run.
- None of the 7 is a bare no-op: each goes on, to explain why nothing is needed ("expanding to 20+
  prompts will bring the length to target") or to ask for something after all ("... but monitor for
  clarity. If Section X claims ..., soften to ...", "... but ensure ...", "if expanding, add a sentence ...").
  The shape the issue reported ("None. This is correct.") did not occur in these runs.
- **The fix.**
  - An issue is dropped before it becomes a card only when its whole required fix says that nothing needs
    to change and says nothing more (`engine/pipeline/text.py:no_fix_needed`): "None.", "No change needed.",
    "Keep as is.", "This is correct.", "Žádná změna není nutná.", "Bez úprav.", or several of them in a row.
  - A fix that goes on is kept, whatever it says next. A guard that looked for the request in what followed
    could not tell "No change needed; the term should be replaced" from a real no-op, so the rule does not
    try: an explanation after "No change needed" keeps a card that could have gone, which is harmless.
  - An issue with a literal replacement, or of type grounding, citation or `unsupported_*`, is never dropped.
- Where it applies:
  - to the reviewer's issues and the verifier's new issues. The reviewer's verdict changes only when a
    dropped issue was serious and no serious one is left, so such an issue no longer sends a section to
    revision on its own;
  - to the consistency pass's findings, which are listed in `consistency_report.json` when dropped
    (`dropped_no_change`).
  - Every drop is logged at debug level.
- The reviewer and consistency prompts now also say that an issue whose fix is no change is not an issue.
  They are what is meant to stop the 7 kinds above.
- Over the 1,938 real fixes the rule drops none, and 63 written change requests that open like a no-op
  are all kept.

**Declension after a consistency patch.**
- A patch is a reviser rewrite of the section (not a find-and-replace), and the polish runs on the
  patched text. In the 7 Czech runs, 14 sections were patched; the polish right after the patch corrected
  15 grammar errors in them (English: 17 patched, 1 correction, a tense). Most were agreement around a
  replaced or rewritten noun ("nástroje, kteří" to "které"; "Integrity znamená" to "Integrita znamená"). Some of these may have been in the text before the
  patch: the text before a patch is not kept, so the count is an upper bound on what the patch introduced.
- In the final texts of the first 5 Czech runs, all 33 sentences that contain a term the patch instructions
  named read correctly (read by this workstream's agent, not by a native speaker; a nominative where the
  sentence needs another case is the error looked for). The case of the issue ("nazývanou Univerzita pražská") was not seen again.
- **The fix.** Every consistency patch now tells the reviser to inflect a replaced term to fit its sentence
  and adjust the words agreeing with it (`INFLECT_REPLACED_TERMS`), and the consistency prompt asks for the
  same in its patch instructions.
- **After the change**, one English and one Czech run (the same bench books and models; one run each, so a
  hint, not a result):
  - the Czech consistency pass now writes the rule into its own instructions ("Ensure the term 'AI
    gramotnost' is inflected correctly according to Czech grammar rules in each sentence (e.g. 'rozvoj AI
    gramotnosti')");
  - the polish after the patches made 1 grammar correction in 3 patched Czech sections. Before the change
    it was 15 in 14, about one per section. English: 0 in 2;
  - the sentences holding the replaced terms read correctly ("rozvíjet takzvanou AI gramotnost",
    "poskytuje formativní zpětnou vazbu");
  - the two runs used this PR's first rule, which dropped every reviewer issue that merely opened like a
    no-op, without a record, so they cannot show whether the prompt lines reduced such fixes. No
    consistency finding in them was dropped.
- Not covered: a reviewer's literal replacement (`replace_from`/`replace_to`) in an ordinary revision round
  carries the same risk and is not given this rule.

### A.15 Chapter summaries, key terms and a glossary (issue #447)

`--digests` closes each chapter with a short summary and its key terms (one-sentence definitions),
and closes the book with a glossary built from those terms, just before the reference list. All of
it is drafted only from the chapter's own text (`engine/digest.py`):

- **One writer request per chapter** (`book/digest`, label `book.digest`). It returns summary sentences and
  key terms. Each item names the section it rests on and quotes a short passage of that section
  verbatim. The candidate terms are the ones the run already collected: the writer's `key_terms` of
  the chapter's sections, plus the planned glossary's terms that occur in the chapter. Definitions
  written for earlier chapters are listed in the prompt, and a term used in the same sense keeps that
  wording.
- **Checks.** An item is dropped when its quote is not in the named section (`resolve_quote`, tolerant of
  typography), or when it names a section outside the chapter. A term is also dropped when it does not
  occur in its section (a loose prefix test that allows Czech endings), or when the chapter already has it.
  Then the citation-support judge (A.8, ledger label `book.digest_support`) checks, in one request,
  each "term: definition" against the paragraph around its quote (widened to 400-1500 characters)
  and each summary sentence against its whole section (at most 6000 characters around the quote). Only `supported` is kept. `partial` is dropped too, with the judge's reason:
  a digest item has no other check, so "the item adds something its passage does not state" is not
  good enough. A duplicate term is dropped after the verdicts. With the check off
  (`AUTOGENBOOK_CITATION_CHECK=0`) no digest is drafted at all: `--draft-digests` fails and a run
  skips the step with a warning. The term test folds diacritics and allows the Czech alternations
  (`dům`/`domu`, `účet`/`účtu`). Section keys the model wraps in brackets are read anyway.
- A key term points to the section of its quote: the one that defines or explains it (the prompt asks for that
  section and for the section's hedges to be kept).
- **In a run**, the chapters the run wrote a section of are summarised after every section is final and
  after the consistency pass. The chapters are done one at a time, so each one sees the definitions
  the earlier ones settled (in book order). The task is optional: if it fails, that chapter has no
  digest and the run still succeeds. A resumed run that writes sections also redrafts chapters whose
  own digest is missing or was drafted from another text (an interrupted or failed digest step); a
  resume with nothing to write is an export, which drafts nothing and names the chapters without a
  digest (`--draft-digests` drafts them). `--digests --digest-keys 3` drafts the digests of those
  chapters only (the web app's regenerate run names its section's chapter, issue #484).
- **`--draft-digests`** (`--digest-keys 1,3`, else every chapter with text) drafts digests from the
  sections as they stand and generates nothing else (`run_kind: "digest"`).
- **Output and stats.** Results go to `out/digests.json`, one entry per chapter key: `summary` and `terms`
  (with `section`, the verbatim `quote` it rests on and `support`), `basis` (`basis_hash` of the
  chapter's sections that have text), `dropped` (each dropped item with its reason, and the judge's
  `judge` reason where it gave one) and `stats`. A full run deletes the file first; a chapter whose
  text was cleared loses its entry. `run_meta.json`
  `stats.digests` gives per chapter how many items were drafted and kept, and why the others were dropped.
- **Exports with `--digests`** print `out/digests.json` (the web app writes the authors' current
  digests there, the file and each entry marked `"source": "authors"`; an export drafts nothing) through
  `engine/assemble/glossary.py`. An engine-drafted entry whose `basis` no longer matches its chapter
  is left out with a warning; the authors' entries are printed as they are. A chapter with text and no
  digest is named in a warning, except in the authors' file (the web app's outline shows those chapters).
  Terms are escaped as
  Markdown text, and definitions and summaries cannot open a list or carry raw HTML:
  - Each chapter ends with "Summary" / "Key terms" ("Shrnutí" / "Klíčové pojmy" in a Czech book).
    These headings are unnumbered and stay out of the table of contents (`.unnumbered .unlisted`;
    Word's contents field still lists them).
  - The glossary ("Glossary" / "Slovník pojmů") comes before the references, in alphabetical order.
    A Czech book uses Czech collation: č, ř, š, ž and ch are letters of their own.
  - A term that chapters define differently is printed with every definition and its sections. The
    glossary shows the conflict; it never picks one.
  - Each pointer links to its section's heading (`{#sec_<key>}`, no hyphen, which babel-czech makes
    active in label names). In LaTeX/PDF that is `\hyperref`,
    in Word a bookmark link, and in the Markdown file a link to the anchor that viewers derive from
    the heading text.
- **Statement of AI use.** When an export prints digests, the statement counts them
  (`AiUse.digests`, `digests_edited`): "The system drafted the summary and key terms of n chapters;
  people edited m of them. The glossary is compiled from these key terms." / "Systém navrhl shrnutí a
  klíčové pojmy n kapitol; lidé je u m z nich upravili. Slovník pojmů je sestaven z těchto klíčových
  pojmů." The engine counts only digests the export prints, and drops the glossary sentence when
  no printed digest has terms.

**Measured (27 Dec 2026)** on the two bench books, using the texts the benchmark runs wrote
(`--draft-digests` on copies; the English book has 3 chapters, the Czech one 10). Settings were prod's: writer
`qwen3.8-flash-next` at effort none, the same model as judge, concurrency 1. Round 1 judged a summary sentence
against the paragraph around its quote; round 2 (the current code) judges it against its whole section and asks
for one section per sentence. Round 2 changed both the judge's excerpt and the writer prompt, so the two effects
are not separated. In round 1, 32 of the 36 dropped summary sentences were dropped as `partial` and 4 as
`unsupported`. The longest section is 11,903 characters, so the 6000-character window around a quote was used.

| | en (3 chapters) | cs (10 chapters) |
| --- | --- | --- |
| key terms kept / drafted (round 2) | 15 / 16 (5.0 per chapter) | 52 / 61 (5.2 per chapter) |
| summary sentences kept / drafted, round 1 | 0 / 10 | 16 / 42 |
| summary sentences kept / drafted, round 2 | 13 / 14 (4.3 per chapter) | 40 / 40 (4.0 per chapter) |
| requests, tokens, time (round 2) | 6, 26.9k, 27 s | 20, 194k, 131 s |
| added to the book's run (its tokens, time) | +5.5 % (491k), +6 % (464 s) | +9.8 % (1.98M), +8 % (1638 s) |

The higher share kept in round 2 could also mean a more lenient judge. To check that, two blind labellers (an Opus
and a Sonnet agent, one after the other; neither saw the round, the verdict or the other's labels) labelled 90
items against the section each rests on: supported / partly (adds something of substance) / not supported. The
items were drawn at random within each group. They agreed on 86 of the
90 labels, and on supported-or-not for 87.

| items (sample) | supported by both labellers |
| --- | --- |
| round 2 summary sentences kept (32) | 30 (94 %) |
| round 1 summary sentences kept (16) | 16 |
| round 1 summary sentences dropped (14) | 12: the paragraph judge dropped sentences the section states |
| key terms kept (20) | 18 (90 %) |
| key terms dropped (8) | 3: the other 5 were rightly dropped as partly supported |

What the author sees is about 9 in 10 supported, for summary sentences (30 of 32) as for definitions (18 of 20);
these samples are small. Round 1's 0 of 10 in English is most likely the paragraph judge: its reasons name points
that other paragraphs of the same section state, and in round 2, 8 of 9 sampled English sentences are supported.
Only 1 of round 1's 10 English drops is in the labelled sample, though (it was supported). The items that were
left wrong:
- a summary sentence that drops the section's hedge ("often described as the first published program" became
  "the first published program");
- definitions that bring in a detail from another section (silicon for the transistor; "inclusive education",
  which the section uses but does not define);
- a definition generalised from one tool's features.
The shared judge prompt (`book/citation_support`) does not count a dropped hedge or an added judgement as
`partial`, which is why the first of these got through. The writer prompt now asks for the section's hedges to be
kept, and for a definition to rest on a section that defines or explains the term. Both changes came after the
measurement and are not measured. The digest therefore stays a draft the author reads: the app marks it as drafted
by the system until a person edits it.

### A.16 Text alternatives of figures (C2, first step)

The vision model's `description` of a figure (written when it is mined, for the author, in English,
from the source's caption) is not a text alternative. Until this step every export used the caption
as the picture's alternative text: Markdown `![caption](…)`, Word's picture description
("Figure 1.2: caption"), LaTeX `\includegraphics[alt={caption}]`.

`--draft-alt-texts` (`--figure-keys a,b`, else every figure the sections place) drafts each placed
figure's text alternative with the vision model (`engine/figures/alt.py`, prompt `figures/alt`,
ledger label `figures.alt`), one figure at a time. The model sees the picture, the caption the book
prints under it and the paragraph of the book that refers to it. The rules: at most 40 words in
the book's language, what the picture shows that the caption does not, for a chart the trend and
the key values that can be read off it, nothing beyond what is visible, never "Image of …".
`clean_alt` removes a leftover English opening of that kind (not a Czech one, whose case ending would dangle), quotes around the whole text, the book's markers and line breaks. Nothing else is
generated (`run_kind: "alt_text"`). Without a vision model the run fails; one figure's failure
leaves that figure without a draft (a warning). The drafts go to `out/figure_alts.json`, one entry
per figure id: `{alt, state, drafted}`. The web API writes the authors' current ones there before
an export: `state` is `drafted` or `confirmed`, and `drafted` is false for one a person wrote.

Exports print only a text alternative a person confirmed or wrote (`state: confirmed`,
`engine.figures.alt.printed_alts`). A draft nobody checked is not printed: the figure keeps the
caption as its alternative text, as one without any does. The reason is the measurement below. A
blind reader cannot see that an alt text is wrong, and a product whose promise is checked text does
not hand over unchecked descriptions. This is a decision the owner may reverse; the alternative is
to export drafts too, marked nowhere.

The export says so (issue #480): one warning event (stage `markdown`) names the sections, by number
as the outline shows them, whose printed pictures carry only their caption
(`engine.assemble.figures.captioned_warning`), e.g. "Alt text not confirmed in sections 1.2 and 2.1
(3 figures): exported with their captions as the alternative text." The web app's export dialog
shows the same fact for the current text before an export (see `docs/WEB_UI.md`).

Where it prints:
- Markdown: `![alt](figures/…)` with the caption line below.
- Word: the picture's description (`descr`).
- LaTeX: `![caption](…){width=… alt="…"}`, which pandoc turns into `\includegraphics[…,alt={…}]`.

What a screen reader gets from the PDF: nothing from `alt`. The book template does not declare
`\DocumentMetadata`, so the PDF is not tagged, and LaTeX passes `alt` on only into a tagged PDF (the
LaTeX tagging project; LuaLaTeX with `\DocumentMetadata{tagging=on}`, still experimental for many
packages in TeX Live 2025). Tagging the PDF is a step of its own and is not promised here (no PDF/UA).
The Word and Markdown exports carry the text alternative now.

The statement of AI use declares the confirmed text alternatives that began as the system's drafts
(`AiUse.alts_confirmed`). It counts from what the export prints, not from the facts file, and does
not count a text a person wrote (`drafted: false`):
- EN: "People confirmed or corrected the text alternatives of 3 figures that the system had drafted."
- CS: "Lidé potvrdili nebo opravili textové alternativy 3 obrázků, které navrhl systém."

Measured on 2026-12-27 with production's vision model (`qwen4.0-35b`, concurrency 1).
- The sample is small: 26 drafts of 9 distinct pictures, placed in 5 contexts of a Czech test book.
  It has few charts, and the results are for Czech only; English was not measured.
- 11 of the drafts had no sentence referring to the figure, so the model saw no paragraph.
- The run took 26 requests, 31,933 tokens and about 22 s, with no rate limit hit.

Two blind labellers (Opus, Sonnet) judged each draft against the picture. They agreed on accuracy for
22 of 26:

| | Opus | Sonnet |
|---|---|---|
| Accurate | 13 | 14 |
| Minor slip | 11 | 9 |
| Wrong | 2 | 3 |
| Invented values | 2 | 2 |

- Invented values: 2 of 26. Both were drafts of one levels diagram, each naming a label that is not
  in the picture.
- Every draft was in Czech. None repeated the caption or opened with "Image of". Drafts ran 17 to 33
  words.
- Would a blind student follow the referring paragraph with the draft? Taking the stricter of the two
  labels: enough 4, partly 19, not enough 3. The labellers disagreed on this for 15 of 26.

## Appendix B. Contract notes from the implementation

These are places where section 3 and the current API code disagree or are silent. Where they disagree, the engine follows the API code.

- **API key precedence.** `OPENROUTER_API_KEY` wins over `AUTOGENBOOK_LLM_API_KEY` when both are set (`api/core/settings.py`, and the old client). Unset the OpenRouter key when targeting another endpoint.
- **Citation tokens.** Section files store one `[cite_key]` bracket per key (`[a] [b]`). The API's importer (`graph_import._CITATION_TOKEN_RE`) only reads single-key brackets. `\cite{}`, `\footnote{Source: ...}` and `[a; b]` written by a model are rewritten outside code; the final document renders adjacent markers as `[1, 2]`.
- **Writing instructions.** The API strips only a trailing `\n\nWriting instructions: ...` paragraph. TXT outline bullets (`- Writing instructions: ...`) are therefore moved into that shape when the spec is parsed.
- **Resume.** Refused when `input_sha256`, `input_path` or `doc_type` differ. A refused resume regenerates the outline from the TXT, unless `--use-json`, when the content changed or cannot be proven unchanged. A graph without a stored hash is accepted and stamped, as `tests/api/fake_cli.py` does. A graph this engine saved before subdivision finished (`subdivision_complete: false`) is subdivided on resume.
- **`run_meta.json` `run_kind`.** The values are `full`, `resume` and `export` (informational; the API keeps its own kind).
- **Engine state.** Engine state lives under `out/.kb_cache/engine/`, which the API does not upload. A full run clears it along with stale section and review files, keeping content-lock sources.
- **Web references.** Cited web references are added to `kb_sources.json` `cite_keys`/`rids` (never `chunks`), with extra `kind`/`title`/`url`/`doi` fields that the API ignores.
- **Graph root.** The root is `book` for every document type. The old presentation mode used `presentation`, and its slides lived in `slides/<key>.md`; here slides are `sections/<key>.md`.
- **Strict audit.** It exits 4 whenever it finds errors, including Markdown-only runs.
- **PDF output.** A PDF produced by a nonstop LuaLaTeX run with errors is kept, and the errors are reported as `[WARN]`. Failing explicitly requested LaTeX (`--export-tex`, `--presentation-tex`) fails the run; a paper's default `.tex` failing under `--no-pdf` is only a warning.
- **`kb_sources.json` `page_keys`.** These stay path-dependent, as in the old engine.
- **Engine-only settings.** The web stack forwards these to the engine subprocess through `ENV_ALLOWLIST` in `api/infrastructure/cli/book_command.py`: `AUTOGENBOOK_CONCURRENCY`, `AUTOGENBOOK_LLM_REASONING_EFFORT`, `AUTOGENBOOK_LLM_RETRY_BUDGET_S`, `OPENROUTER_REQUEST_TIMEOUT_S`, `OPENROUTER_MAX_RETRIES`, `AUTOGENBOOK_BODY_HEADINGS`, `AUTOGENBOOK_REVIEWER_REASONING_EFFORT`, `AUTOGENBOOK_WRITER_REASONING_EFFORT`, `AUTOGENBOOK_LLM_GUARD`, `AUTOGENBOOK_LLM_GUARD_WHITESPACE_RUN`, `AUTOGENBOOK_LLM_GUARD_MAX_TOKENS`, `AUTOGENBOOK_LLM_GUARD_FALLBACK_EFFORT`, `AUTOGENBOOK_REVISION_MODE`, `AUTOGENBOOK_CITATION_REPAIR`, `AUTOGENBOOK_CITATION_REWRITE`, `AUTOGENBOOK_EMBED_MODEL/BASE_URL/API_KEY/CONCURRENCY`, `AUTOGENBOOK_RERANK` and `AUTOGENBOOK_RERANK_MODEL/BASE_URL/API_KEY`, and `AUTOGENBOOK_DENSE`; unset ones keep the engine defaults (concurrency 4, the model's own reasoning effort, embeddings and reranking on the LLM base URL with the e-INFRA model names). `AUTOGENBOOK_TTS_*` is still not forwarded. A dedicated retrieval key (`AUTOGENBOOK_EMBED_API_KEY`/`AUTOGENBOOK_RERANK_API_KEY` differing from the chat key, or a different `*_BASE_URL`) makes embedding and rerank requests bypass the chat limiter (`engine/llm/client.py:_call(limited=False)`; a 429 on them never touches the chat limiter) and embeds `AUTOGENBOOK_EMBED_CONCURRENCY` (default 8) documents and batches at a time (never more than that many requests in flight); the key is never replaced by a per-user chat key. Without a dedicated key retrieval requests use the main key, are limited and sequential.
- **Flags not ported.** `--presentation-video`, `--presentation-image-model`, `--no-image` and `--presentation-citations` (slide images and video) are rejected with exit 2. `--paper-input` is new, and `-i` still works for every mode.

## Appendix C. Benchmark snapshot of 26-27 December 2026: old engine against new engine (issue #154)

A dated snapshot, for the record and the release notes. Production has run the new engine since the switch,
so this is not a gate. It repeats September's comparison (`docs/ENGINE_COMPARISON.md`, sections 5 and 6) with
production's models and settings. It also adds what the product now promises and September did not measure:
whether the sources support the citations. Facts come first (C.1 to C.5), then interpretation (C.6). Raw reports,
every work directory and the labelling sheets are not in the repository (C.7).

**Headline.** The old engine was measured in two arms (C.1). "As shipped" is the old code against today's gateway,
which leaves `qwen3.8-flash-next` thinking at its default effort. "Effort none" is the same code with production's
effort setting added to its requests. Each cell says which arm it comes from.

| | September (gpt-oss-120b, English only) | English book now | Czech book now |
|---|---|---|---|
| wall time, old as shipped / old effort none / new | 929 s / - / 397 s | 3,703 s / 632 s / 465-502 s | 5.6 h / 53 min / 27-37 min |
| sections within ±25 % of the page budget, old (both arms) / new | 12 % / 82 % | 0 and 2 of 16 / 15 of 15 | 14 and 15 of 38 / 35 of 38 |
| blind judge, new wins: vs old as shipped / vs old effort none | 23 of 24 (and 24, 24; positional pairs, C.8) / - | ~~19, 21 / 24 of 24~~ re-judged on sections of the same topic: 7 of 12, 5 of 10 / 13 of 14 judgements (6, 5 / 7 pairs, C.9) | 22, 23 (the cut pair re-judged whole: still new) / 24 of 24 (re-judged whole, C.9) |
| citations the sources support (two blind labellings, 25 per run): old as shipped / old effort none / new | not measured | 0.78 / 0.62 / 0.82 | 0.74 / 0.76 / 0.82 |
| old-engine sections not in the book's language (as shipped / effort none) | - | 0 / 0 | 8 of 38 / 0 |
| lookup recall@6 on Czech questions over English sources, old KB / hybrid + rerank | 0.51-0.57 / 1.00 | 0.59 / 1.00 | 0.51 / 1.00 |

### C.1 What was run

- **Code**: `main` at `bc06586`. The old engine is `main.py` (the forked CLI); the new engine is
  `run_engine.py`. Both were started by `scripts/bench_engines.py` through the API's own `build_command` and
  `subprocess_runner`, so they got the same argv and environment as a production run (Markdown output,
  `--no-bib-lookup`, outline from the TXT spec).
- **Inputs**: `input/bench/en_book` (English, 12 pages, outline generated) and `input/bench/cs_book` (Czech,
  79 pages, explicit outline, English sources). Neither changed.
- **Gateway**: e-INFRA (`https://llm.ai.e-infra.cz/v1/`), the only endpoint used. `OPENROUTER_API_KEY`,
  `TAVILY_API_KEY` and `OPENAI_API_KEY` were unset. `MCP_GATEWAY_ENABLE=0` and `OPENROUTER_PRICING_DISABLE=1`
  were set. A guard in the benchmark's own virtualenv (an audit hook in its `sitecustomize`, outside the
  repository) refused to resolve `openrouter.ai`, `tavily.com`, `api.openai.com` and `api.anthropic.com`, and
  logged every host any process resolved. It was installed after the gateway identity query below and before the
  first run; from then on the only hosts were the gateway and `127.0.0.1` (C.5).
  From the code: the old book pipeline takes its base URL only from `AUTOGENBOOK_LLM_BASE_URL`; its OpenRouter
  price lookup runs only for an `openrouter.ai` base URL; and web retrieval needs `--enable-web-rag`, which the
  API never passes.
- **Settings**: `k8s/configmap.yaml` at `bc06586`:

  | setting | value |
  |---|---|
  | writer `AUTOGENBOOK_LLM_MODEL` | `qwen3.8-flash-next`, effort `none` |
  | reviewer effort | `low` |
  | mini, polish, proofread models | `deepseek-v4.1-flash`, effort `none` |
  | fallback model | `gpt-oss-120b` |
  | vision, table check | `qwen4.0-35b`, `gemma4` (unused: no figures in the bench sources) |
  | concurrency | 3 (new engine) |
  | other | `AUTOGENBOOK_KB_OCR=1`, `AUTOGENBOOK_KB_OCR_LANG=auto`, `AUTOGENBOOK_LLM_RETRY_BUDGET_S=600`, `OPENROUTER_REQUEST_TIMEOUT_S=900`, `OPENROUTER_MAX_RETRIES=1` |
  | retrieval | engine defaults: `qwen3-embedding-4b`, `qwen3-reranker-4b` |
  | judge | `kimi-k3` |

- **What the gateway served** (free `GET /model/info`, the identity fields `scripts/check_models.py` reads,
  26 December 14:50 UTC):

  | name | upstream model | source | quantisation | gateway `max_tokens` |
  |---|---|---|---|---|
  | `qwen3.8-flash-next` | `qwen3.8-flash-next` | `Qwen/Qwen3.8-Flash-Next-FP8` | fp8 | 48,000 |
  | `deepseek-v4.1-flash` | `deepseek-v4.1-flash` | `deepseek-ai/DeepSeek-V4.1-Flash-1214` | fp8 | 64,000 |
  | `gpt-oss-120b` | `gpt-oss-120b` | `openai/gpt-oss-120b` | mxfp4 | 32,000 |
  | `kimi-k3` (judge) | **`kimi-k3.1-pro`** | `moonshotai/Kimi-K3.1-Pro` | mxfp4 | 48,001 |
  | `qwen3-embedding-4b`, `qwen3-reranker-4b` | same names | - | - | - |

  The judge's name, `kimi-k3`, routes to `kimi-k3.1-pro`. September did not record what it routed to.

- **Two old-engine arms.** The old engine sends no `reasoning_effort`, so on today's gateway
  `qwen3.8-flash-next` thinks at its default effort:
  - **as shipped**: unchanged, against the gateway directly.
  - **with production's effort**: the same code, behind a local pass-through proxy that adds
    `"reasoning_effort": "none"` to every chat-completion body. This is the field the new engine's client sends at
    production's setting (`engine/llm/client.py`). The proxy changes nothing else in the request or the response,
    and it logged every request: all 375 chat requests of the two runs carried the added field, and they
    used 0 reasoning tokens and returned 0 characters of reasoning content.

  The old engine runs its requests one at a time in both arms. The new engine ran at concurrency 3.
- **Repeats**: each book got two new-engine runs. Each run was judged against the same old-engine run, as
  shipped: run 1 inside `bench_engines.py --compare`, run 2 by the same `judge()` over the finished work dirs. The
  second Czech run ran at the same time as the first run's judge (4 requests in flight), and the gateway answered
  429 four times (retried). The judges also ran next to other runs: the second English judge next to the Czech
  as-shipped run, and the English effort-none judge and the second Czech judge next to the Czech effort-none run.
  Each of those overlaps had 2-3 requests in flight. The old engine's wall times are therefore not idle-gateway
  times.

### C.2 Books: speed, cost and the deterministic metrics

One row per run. "Old, as shipped" is the old engine unchanged; "old, effort none" is the old engine with
production's effort setting (C.1).

**English book** (`en_book`, 12 pages):

| run | model | wall time | requests¹ | tokens² | completion tokens | leaves | 429 | within ±25 % of budget | mean abs. deviation | length / budget, median (max) | citations | wrong language³ |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|
| September, old | gpt-oss-120b | 929 s | 92 | 429k | 155k | 17 | 0 | 11.8 % | 0.94 | - | 48 | - |
| September, new @ c4 | gpt-oss-120b | 397 s | 140 | 317k | 101k | 11 | 2 | 81.8 % | 0.17 | - | 37 | - |
| old, as shipped | qwen3.8-flash-next | 3,703 s | ≥ 87 | 981k | ≥ 434k | 16 | 0 | 0 of 16 | 0.65 | 1.50 (2.56) | 92 | 0 |
| old, effort none | qwen3.8-flash-next | 632 s | 117 | 612k | 97k | 16 | 0 | 2 of 16 | 0.81 | 1.73 (2.80) | 46 | 0 |
| new, run 1 @ c3 | qwen3.8-flash-next | 465 s | 220 | 491k | 122k | 15 | 0 | 15 of 15 | 0.11 | 1.05 (1.19) | 90 | 0 |
| new, run 2 @ c3 | qwen3.8-flash-next | 502 s | 218 | 491k | 128k | 15 | 0 | 15 of 15 | 0.13 | 1.09 (1.25) | 78 | 0 |

**Czech book** (`cs_book`, 79 pages, 38 leaves from the spec's outline; not measured in September):

| run | wall time | requests¹ | tokens² | completion tokens | leaves | 429 | within ±25 % of budget | mean abs. deviation | length / budget, median (max) | citations | wrong language³ |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|
| old, as shipped | 20,004 s (5.6 h) | ≥ 204 | 5.89M | ≥ 2.74M | 38 | 0 | 14 of 38 | 0.40 | 1.44 (1.88) | 283 | **8** |
| old, effort none | 3,167 s (53 min) | 256 | 2.97M | 461k | 38 | 0 | 15 of 38 | 0.43 | 1.35 (2.08) | 143 | 0 |
| new, run 1 @ c3 | 1,639 s (27 min) | 679 | 1.98M | 524k | 38 | 0 | 35 of 38 | 0.15 | 0.99 (1.75) | 285 | 0 |
| new, run 2 @ c3 | 2,238 s (37 min)⁴ | 665 | 1.99M | 566k | 38 | 4 | 35 of 38 | 0.17 | 0.97 (2.73) | 290 | 0 |

In every run, all citations resolve to a source, no paragraph is duplicated across sections, and the headings
match the outline (1.0). The new engine needed no schema repairs.

¹ The ledger's request count. The new engine's count includes embedding and rerank requests. The old engine's
ledger keeps only the last call of each agent run, so its count is a lower bound. For the effort-none arm the proxy
counted every chat request: English 117, as in the ledger; Czech 258, against 256 in the ledger. The old
engine's completion tokens are the ledger's too, so they are a lower bound where the requests are (as shipped: the
run_meta totals exceed the ledger by 224k tokens in English and 469k in Czech).
² `run_meta.json` totals. The new engine's include embeddings, deepseek (the polish pass: 37k English, 263k Czech)
and the citation check. The old engine's "cost USD" in the raw reports comes from prices hard-coded in `main.py`.
The gateway charges nothing, so cost is not reported here.
³ `engine.spec.language.language_mismatch` per section. The harness column is empty for the old engine because its
graph records no language, so the count was computed separately.
⁴ It ran next to a judge, at 4 requests in flight, and was throttled 4 times.

**What happened to the old engine as shipped on the Czech book.** 22 of its calls (14 writer, 7 revision, 1 length
pass) ran until the gateway's 48,000-token completion cap and returned empty content. This is qwen3.8-flash-next's default thinking
running away; it happened on none of the English book's calls. Sections where only a writer call was capped
were still written normally. When a revision call came back empty, the section ended up as English filler from the
length pass instead:
"1. This section has been expanded to provide a clearer and more complete explanation. 2. The original meaning has
been preserved...". This happened to 8 of the 38 Czech sections. 7 of them had a capped revision call. In the eighth (2-4), the first
length-pass call was capped, and a second length call, with a 123-token prompt, wrote the filler. Those 8 sections
carry no citations. 14 of the 38 writer drafts came back empty and were written again.

### C.3 Books: the blind pairwise judge

`scripts/bench_engines.py:judge`, judge `kimi-k3`: 12 section pairs, sampled with seed 7, each judged in both orders
(24 judgements). The outlines differ, so English sections are paired by position in the book; the Czech outline
comes from the spec, so Czech sections are paired by key. (The positional pairing and a 12,000-character cut were
fixed after the snapshot; C.8 lists the numbers they could have touched, and C.9 re-judges them: **the snapshot's
three English rows below compared sections about different topics and are superseded by C.9; September's English
rows were paired the same way and were not re-judged**; the Czech rows stand.)

| pair | new wins | old wins | ties | new win rate (95 % CI) | grounding new:old:tie | language new:old:tie |
|---|---:|---:|---:|---|---|---|
| September, English, judge gpt-oss-120b | 23 | 1 | 0 | 0.96 (0.80-0.99) | 20:3:1 | - |
| September, English, judge kimi-k3, two new runs | 24, 24 | 0, 0 | 0 | 1.00 | 19:2:3, 22:0:2 | - |
| English, new 1 vs old as shipped | 19 | 5 | 0 | 0.79 (0.60-0.91) | 12:6:6 | 12:4:8 |
| English, new 2 vs old as shipped | 21 | 3 | 0 | 0.88 (0.69-0.96) | 8:7:9 | 15:2:7 |
| English, new 1 vs old effort none | 24 | 0 | 0 | 1.00 (0.86-1.00) | 22:2:0 | 18:0:6 |
| Czech, new 1 vs old as shipped⁵ | 22 | 2 | 0 | 0.92 (0.74-0.98) | 15:9:0 | 12:9:3 |
| Czech, new 2 vs old as shipped⁵ | 23 | 1 | 0 | 0.96 (0.80-0.99) | 14:8:2 | 11:10:3 |
| Czech, new 1 vs old effort none | 24 | 0 | 0 | 1.00 (0.86-1.00) | 22:1:1 | 19:2:3 |

⁵ 3 of the 12 sampled Czech pairs (6 of the 24 judgements) are old-engine sections that were replaced by English
filler (C.2). Both new runs were paired with the same old sections. So on the other 9 pairs the new engine won at
least 16 (run 1) and 17 (run 2) of the 18 judgements.

Since September the harness added a fifth criterion, `language`, and it now counts a judgement without an answer
apart instead of as a tie (none occurred here).

**Why the old engine with effort none does worse at the judge (24:0) than as shipped (19:5, 21:3, 22:2, 23:1).** (The English figures here are positional and superseded by C.9; there the gap is larger, 13:1 against 7:5 and 5:5.) A
saner opponent losing more often could point at a fault in the harness, so the comparison was checked
(`arms_check`, `rejudge` and `blindread` in the raw data):

- *The pairing and the prompt are the same for both arms.*
  - Czech pairs by key and title: 38 of 38 titles match in both arms.
  - English paired by position, in both arms: each run generates its own outline, so 0 of 16 titles match.
  - The judge sees "Version A" and "Version B", never an engine name, in both orders. It is given the new engine's
    section title and summary.
  - The old engine ran with the same argv in both arms. Its agent logs show the same agents and prompt inputs.
  - The proxy adds only the effort field: it re-serialises the request JSON with that one key added and passes the
    response through. Its log of 375 requests shows every one with the field added, status 200 and 0 reasoning
    tokens (C.1). The log does not record the bodies.
- *The effort-none texts are complete.* In the 24 sampled sections of the fair arm:
  - every section is in the book's language and ends on a full sentence;
  - none is filler;
  - their length over the 12 sampled sections is like the as-shipped arm's in English (620 words per section
    against 627; the new engine 374). In Czech it is 12 % longer (1,276 against 1,140; the new engine 892).
  - The judge read at most 12,000 characters of each text (`bench_engines.judge` at the time; C.8). 4 of the 12 sampled Czech
    effort-none sections are longer (2-2, 3-1, 4-1, 8-2), so 8 of the 24 Czech judgements saw the old text cut off.
    The as-shipped sample has 1 such section (2-2), and no new-engine or English section is cut. On the 8 Czech
    pairs not cut, the new engine still won all 16 judgements, so the cut does not make the 24:0.
- *They cite half as much, from the first draft on.*

  | old-engine run | writer drafts: citations / words | final sections: citation markers per page |
  |---|---|---|
  | English, as shipped | 90 / 7,198 | 7.7 |
  | English, effort none | 38 / 10,052 | 3.8 |
  | Czech, as shipped (24 drafts not empty) | 238 / 22,162 | 3.5 |
  | Czech, effort none | 127 / 34,673 | 1.8 |
  | (new engine, for comparison: English 7.5, Czech 3.6 per page) | | |

  The effort-none reviewer also rejected more: it asked for a revision of every English section (16 revisions,
  against 7 as shipped) and for 36 Czech revisions against 24. The grounding criterion moved accordingly: 22:2 and
  22:1 for the new engine against the effort-none arm, against 12:6, 8:7, 15:9 and 14:8 against the as-shipped arm.
- *The English positional pairing is a weakness of the harness that both arms share.*
  - In a positional pair, the old text may be on another topic than the section title and summary the judge is
    given. Then it loses adherence and coherence for reasons other than its quality.
  - The blind reader below found this in 2 of the 3 English pairs it read.
  - It affects every English row of the table above, in both arms (September's too). The Czech rows do not have
    it.
- *An independent reader agrees.* A separate Opus agent read 6 fair-arm pairs blind: indices 0, 4 and 8 of each
  book's sample, the order randomised, citation markers normalised so that `\cite{}` gives nothing away. It would
  give the new engine's text to a student in all 6. It also judged the new text better in its own right in all 6
  (Czech: "an essay about a template rather than a template", a table collapsed onto one line, a filler opening;
  English: repetition and a factual slip). That is 6 of 6 agreement with the judge's verdicts on those pairs. One of the six
  (Czech 2-2) was cut at 12,000 characters for the reader as for the judge, and the reader names the cut; the other
  five were whole.
- *Order and reasons*: the judge (`kimi-k3`, the harness's prompt) was asked again, in both orders and with its stated reasons kept,
  about pairs 0, 4 and 8 of each book's sample, for both arms: 12 pairs, 24 judgements.
  - *Order*: all 12 pairs got the same winner in both orders.
  - *Winners*: in the as-shipped arm the old engine won 2 of the 6 pairs. In the fair arm it won none.
  - *Grounding*: in the as-shipped pairs the judge gave grounding to the old engine in 9 of 12 judgements. In the
    fair-arm pairs it gave it 0 of 12 (new 10, tie 2).
  - *Its reasons where the old engine won (as shipped)*:
    - "its historical claims are more carefully qualified and its citations are distributed across the specific
      claims they support" (English 2-2);
    - "provides wording that can actually be reused in a syllabus ... Its citations are specific" (Czech appendix 9-3).
  - *Its reasons against the effort-none old texts*:
    - "excessively discursive", "describes a policy rather than supplying genuinely copy-ready syllabus wording";
    - "disproportionately long and digressive, omits Consensus ... its Markdown table is malformed";
    - in English, "discusses Ada Lovelace, Note G ... rather than the assigned Manchester Baby section. Its claims are
      largely unsupported by its single citation". The off-topic part is the positional pairing again.
  - *As shipped, where the new engine won*, the judge still credited the old text's sourcing ("somewhat stronger
    source anchoring, and more idiomatic Czech, but it is excessively long, drifts").

  So the order does not change the verdicts, and the reasons point the same way as the draft counts: with thinking
  the old text is better sourced, and without it, it is thinly cited and discursive.

Reading:
- With production's effort, the old engine's writer cites about a third as often per word: 3.8 and 3.7 citations
  per 1,000 draft words, against 12.5 and 10.7 as shipped. Its drafts are as long in Czech (912 against 923 words per
  non-empty draft) and 40 % longer in English (628 against 450). The grounding criterion swings against it.
- With thinking on, the same prompts cite about three times as often per word. That is the most likely source of
  the as-shipped arm's extra judgements. The original judging keeps only totals, so this cannot be confirmed pair by
  pair. The re-judged pairs point the same way.
- The old engine's design leans on the model's thinking, which production's setting turns off. The new engine gets
  its grounding from its loop (review, revision, the citation check) at effort none.

### C.4 Citation support: do the sources say what the sentences say?

Every cited (sentence, key) pair of each run's final sections was collected the way
`scripts/bench_citation_support.py sample` collects them. For the new engine, the excerpt is the one the writer was
shown under that key (the version log). For the old engine, it is the same thing, taken from the
`retrieved_context` in its agent logs (the block format is the same). `\cite{a,b}` was rewritten to `[a] [b]` first,
and the same sentence splitter and citation index were used. Two measures:

1. **The automatic check** (`score --method judge`: the engine's own citation checker, `qwen3.8-flash-next` at
   effort none) on every pair. Its measured reliability on the labelled set of A.9: flagging `unsupported` was right
   9 times in 10 and found about 0.56-0.69 of the unsupported pairs. Caveat: the new engine revises its sections
   against this checker during the run, so this measure favours it.
2. **Two blind labellings**: 25 pairs sampled per run (seed 154) from new run 1 and the old engine as shipped, 50
   per language, shuffled together. Each labelling was made by a separate language-model agent that saw only the
   sheet: the sentence, its neighbours, the paragraph with the judged marker as `[*]` and the others as `[·]`, and
   the excerpt. Neither saw the engine, the other labelling or the check. They used the guideline of
   `scripts/bench_data/citation_support/README.md`. Agreement on supports / not: English 48 of 50 and Czech 48 of
   50 (kappa 0.88 in both); 47 and 46 of 50 on all five labels. The effort-none arm was added later: 25 pairs per
   book from it went on a third sheet (50 pairs, both languages), labelled the same way by two more fresh agents
   (agreement 49 of 50, kappa 0.95). That sheet holds only old-engine pairs, so its labellers could not compare
   the engines, but they could not tell which engine wrote them either. Both labellers of every sheet are models,
   not people.

| run | pairs | check: supported / partial / unsupported | labelled `supports` (A / B), of 25 | share supported (mean of A and B) |
|---|---:|---|---|---|
| English, old as shipped | 92 | 78 / 8 / 6 | 20 / 19 | 0.78 (both agree: 19 of 25, CI 0.57-0.89) |
| English, new run 1 | 90 | 75 / 12 / 3 | 21 / 20 | 0.82 (20 of 25, CI 0.61-0.91) |
| English, new run 2 | 78 | 60 / 17 / 1 | - | - |
| English, old effort none | 46 | 31 / 12 / 3 | 16 / 15 | 0.62 (15 of 25, CI 0.41-0.77) |
| Czech, old as shipped | 282 (in 29 of 38 sections) | 224 / 42 / 16 | 19 / 18 | 0.74 (18 of 25, CI 0.52-0.86) |
| Czech, new run 1 | 285 | 233 / 52 / 0 | 20 / 21 | 0.82 (20 of 25, CI 0.61-0.91) |
| Czech, new run 2 | 290 | 243 / 46 / 1 | - | - |
| Czech, old effort none | 143 (in 35 of 38 sections)⁶ | 89 / 35 / 19 | 19 / 19 | 0.76 (19 of 25, CI 0.57-0.89) |

Not supporting, by the labels: `related` (on the topic, a specific fact missing) and `inference` in both engines.
There were 3 `neighbour` labels on 2 Czech old-engine pairs, and no `unrelated`.

⁶ The first collection missed 14 Czech effort-none pairs whose `\cite{}` was glued to the preceding word
(`semestru\cite{...}`). The check counts are over all 143. The labelled sample was drawn from the 129 found first,
so those 14 could not be sampled. The 143 were scored afresh; on the 129 scored both times, 5 verdicts changed
(the check's own run-to-run noise, about 4 %). 3 of the 143 excerpts are the knowledge-base chunk, not what the writer was shown.
In the Czech as-shipped arm 282 of 283 markers were paired.

### C.5 Lookup

`scripts/bench_retrieval.py --k 6` on both bench KBs and both question sets (the same 41 and 44 questions as in
September). Old and BM25 rows are local; dense, hybrid and rerank go to the gateway, which this run reached one
request at a time (September's query times were at concurrency 4).

| KB / questions | old KB (Sept.) | old KB now | bm25-lemma | dense | hybrid | hybrid + rerank (production) (Sept.) |
|---|---|---|---|---|---|---|
| cs_book / English | 0.927 | 0.927 | 1.000 | 1.000 | 1.000 | 1.000 (1.000) |
| cs_book / Czech | 0.512 | 0.512 | 0.537 | 1.000 | 0.902 | 1.000 (1.000) |
| en_book / English | 0.977 | 0.977 | 1.000 | 1.000 | 1.000 | 1.000 (1.000) |
| en_book / Czech | 0.568 | **0.591** | 0.636 | 1.000 | 1.000 | 1.000 (1.000) |

All figures are recall@6. Every new-engine row equals September's to the third decimal, recall@1 and MRR included,
except one: dense on en_book/English has MRR@6 0.985 against 0.989.
The old KB moved by one question in each of two sets. en_book/Czech: recall@1 went from 0.477 to 0.500, recall@3
from 0.545 to 0.568, recall@6 from 0.568 to 0.591 and MRR from 0.508 to 0.531. en_book/English: recall@1 went from
0.864 to 0.841 and MRR from 0.913 to 0.902. Its code (`rag_kb.py`) and the inputs are unchanged since September, except for a 3-line `auto`
OCR-language mapping that does not touch text-layer PDFs (en_book gave the same numbers with OCR off). The likely cause
is the dependency refresh (`pypdf` 7.3.1 now); this was not verified. Query latency with the reranker is 29-35 s
per set (155 s for cs_book/Czech) at one request at a time, against 20-34 s in September at four.

No old-engine counterpart:
- **Book search** (`scripts/bench_book_search.py`) was not run. It needs a hand-written question set for each book's
  own text, and none exists for the bench books (A.7's sets belong to the owner's books).
- **OCR** (`scripts/bench_ocr.py --synthetic`): this machine has only Tesseract's English model, so only the `eng`
  rows ran. English fixture: word precision and recall 1.00. Czech fixture with the English model: precision 0.52,
  recall 0.53, 8 % of the words with a háček or čárka right. These are the same figures as the script's recorded
  baseline. The Czech model (`ces+eng`, what `auto` uses for a Czech book) was not measured here.

Hosts resolved by every process of the benchmark after the guard was installed: `llm.ai.e-infra.cz` and `127.0.0.1`
only (the guard's log).

### C.6 What the numbers can and cannot carry

Interpretation, from the evidence above:

- **The model changed, and it explains most of the old engine's slowdown.** September ran both engines on
  gpt-oss-120b; production now runs qwen3.8-flash-next.
  - Shipped as it is, the old engine cannot set its effort, so on today's gateway it pays for the model's default
    thinking. English completion tokens went from 155k to 434k and wall time from 929 s to 3,703 s. On the Czech
    book that thinking ran away 22 times into the 48,000-token cap.
  - With production's effort, the same old code took 632 s on the English book, faster than in September. So
    "27 min against 5.6 h" on the Czech book is mostly the cost of the model's default thinking, which the old
    engine cannot switch off. It is not a property of the rewrite alone. The fair speed comparison is the effort-none arm:
    English 632 s against 465-502 s; Czech 3,167 s against 1,639 s.
- **The new engine got slower than September on the English book** (397 s to 465-502 s; 140 to about 220
  requests; 317k to 491k tokens). In the same period it gained the review/revise loop with its gated second round,
  the citation check after every round and on the final text, the polish pass and the consistency pass. It also ran
  at concurrency 3 instead of 4. That is where the extra requests go (the ledger labels them); the extra time was
  not apportioned between those causes.
- **Length**: the new engine kept 15/15 English sections and 35/38 Czech sections within ±25 % of budget, in both
  runs. The old engine overshoots in both arms (English median 1.50 and 1.73 times the budget).
- **The judge** (corrected in C.9): in Czech it prefers the new engine in every comparison, 22-24 of 24. In
  English, on the few sections of the same topic, the old engine as shipped is not measurably behind the new one
  (7 of 12 and 5 of 10 judgements to new), and the old engine at production's effort loses 13 of 14. The rest of this bullet
  was written about the positional English pairs of C.3:
  - The old engine as shipped takes more judgements than it did in September (1-5 of 24 now, 0-1 then), mostly on
    grounding and pedagogy in English (grounding 6 and 7, pedagogy 8 and 8) and on grounding and language in Czech
    (grounding 9 and 8, language 9 and 10, pedagogy 0).
  - With production's effort the old engine takes none (24:0 on both books in C.3; 13:1 in English on the
    same-topic pairs, C.9). The checks in C.3 find the
    comparison sound and the effort-none texts complete, but citing about a third as often per draft word. So the old engine's prose gains
    from the model's thinking, which is the same thinking that makes it slow and, on the Czech book, broken.
  - One run per arm cannot say more than that. The writer model, the judge's upstream (`kimi-k3` now routes to
    `kimi-k3.1-pro`) and the fifth criterion all changed since September.
  - Two new-engine runs judged against the same old run differed by 1-2 judgements (English 19 against 21, Czech
    22 against 23). That is the noise to read every judge row against.
- **Citation support** is the measure the product now promises. By the labels, the share of supported citations
  was:
  - English: new 0.82; old 0.78 as shipped and 0.62 with effort none.
  - Czech: new 0.82; old 0.74 as shipped and 0.76 with effort none.

  With 25 pairs per run the 95 % intervals overlap in every pair, so even the largest gap (0.82 against 0.62) is
  not significant at this size. What the new engine does show is a checked book: the automatic check left 0 and 1
  citations it judged unsupported in the two Czech new-engine books, against 16 and 19 in the two old ones. The
  caveat in C.4 applies: the new engine revises against this checker. The old shipped Czech book also has 8 sections
  without any citation (C.2), which a per-citation share cannot see.
- **Lookup** has not moved since September: hybrid with reranking has recall@6 of 1.00 on all four sets, the old KB
  0.51-0.59 on the Czech questions over English sources.
- **What one run cannot carry**: the old engine ran once per book and arm; every C.3 judge row is 12 sampled pairs, C.9's English
  rows 5-7;
  the citation samples are 25 per run.

### C.7 Raw data and how to repeat it

The raw harness reports (`report.md`/`report.json` per run and judge), the retrieval reports, the gateway identity,
the citation items, check scores, sheets, both labellings, the analysis and the proxy logs are in the research
directory of this snapshot (`preprod-push/research/bench-2026-12/`), outside the repository. The work dirs (sections,
logs, `llm_usage.jsonl`) stay on the benchmark machine. The repository holds the inputs and the scripts.

```bash
# the environment: gateway URL and key, and the prod ConfigMap values of C.1
unset OPENROUTER_API_KEY TAVILY_API_KEY OPENAI_API_KEY
export AUTOGENBOOK_LLM_MODEL=qwen3.8-flash-next AUTOGENBOOK_LLM_MINI_MODEL=deepseek-v4.1-flash \
  AUTOGENBOOK_LLM_REASONING_EFFORT=none AUTOGENBOOK_REVIEWER_REASONING_EFFORT=low \
  AUTOGENBOOK_LLM_FALLBACK_MODEL=gpt-oss-120b AUTOGENBOOK_POLISH_MODEL=deepseek-v4.1-flash \
  AUTOGENBOOK_POLISH_REASONING_EFFORT=none AUTOGENBOOK_CONCURRENCY=3 AUTOGENBOOK_JUDGE_MODEL=kimi-k3 \
  AUTOGENBOOK_KB_OCR=1 AUTOGENBOOK_KB_OCR_LANG=auto OPENROUTER_PRICING_DISABLE=1 MCP_GATEWAY_ENABLE=0
# pandoc 3.14 on PATH (the engine renders citations with pandoc citeproc, also for Markdown)

python scripts/bench_engines.py --compare --input input/bench/en_book --concurrency 3 --judge --out B/en_book
python scripts/bench_engines.py --engine new --input input/bench/en_book --concurrency 3 --out B/en_book_rep
python scripts/bench_engines.py --compare --input input/bench/cs_book --concurrency 3 --judge --out B/cs_book
python scripts/bench_engines.py --engine new --input input/bench/cs_book --concurrency 3 --out B/cs_book_rep
# the old engine with production's effort: a pass-through that adds "reasoning_effort": "none" to each
# chat-completion body, and AUTOGENBOOK_LLM_BASE_URL pointed at it for that run only
AUTOGENBOOK_LLM_BASE_URL=http://127.0.0.1:8765/v1/ python scripts/bench_engines.py --engine old --input input/bench/en_book --out B/en_book_oldnone
# a judge over two finished work dirs: bench_engines.judge(reuse_run(old), reuse_run(new), samples=12, model="kimi-k3")

python scripts/bench_retrieval.py --retriever old,bm25-plain,bm25-lemma,dense,hybrid,hybrid-rerank --k 6
python scripts/bench_ocr.py --synthetic tests/engine/fixtures/ocr/services-en.txt --languages eng

# citation support: pairs per run (new engine), the engine's check, then a blind sheet for two labellers
python scripts/bench_citation_support.py sample B/en_book/new_c3/out --kb B/en_book/new_c3/kb --tag en-new --out en-new.jsonl
python scripts/bench_citation_support.py score en-new.jsonl --method judge --model qwen3.8-flash-next --effort none --concurrency 2 --out en-new.judge.jsonl
```

The old engine's pairs need its agent logs for the excerpts and its `\cite{}` markers rewritten (C.4). The small
scripts that did that, the proxy and the judge-only call are kept with the raw data, not in the repository: the old
engine is to be deleted (section 9).

### C.8 Two harness weaknesses, fixed after the snapshot (issue #462)

The snapshot was not re-run. Two weaknesses of `bench_engines.judge` described in C.3 were fixed afterwards. This
is which published numbers each one could have touched:

- **English sections paired by position.** The judge now pairs a section only with one on the same topic: the same
  key and title, else the same title, else titles that share at least two content words, one to one. Sections
  without a counterpart are listed in the report and not judged. It never pairs by position.
  - Touched: every English row of the C.3 table (19:5, 21:3 and 24:0), the English judge cell of the headline
    ("19, 21 / 24"), the English pairs of C.3's re-judge ("Order and reasons") and of its blind reader, and
    September's English rows, which were paired the same way.
  - Not touched: the Czech rows. All 38 of 38 Czech sections pair by key and title in both arms, before and after
    the fix.
  - Under the fixed pairing, the snapshot's English work dirs give 6 pairs (old as shipped against new run 1; 10
    old and 9 new sections without a counterpart), 5 (against new run 2) and 7 (old effort none against new run 1).
    So a 12-pair English sample of these books cannot be repeated: two outlines generated separately share about
    half their topics. The report now says when it has fewer pairs than asked for, and records each sampled pair
    with how it was paired.
- **Texts cut at 12,000 characters.** The judge and the language audit now read each section whole, up to
  `--judge-max-chars` (default 60,000 characters, within the judges' context). A longer text is cut and counted in
  the report.
  - Touched: only Czech judgements of long old-engine sections. Czech, new 1 vs old effort none (24:0, and the
    headline's "/ 24"): 8 of the 24 judgements (sections 2-2, 3-1, 4-1 and 8-2). Czech, new 1 and new 2 vs old as
    shipped (22:2 and 23:1, the headline's "22, 23"): 2 of 24 each (section 2-2). Also pair 0 (Czech 2-2) of C.3's
    re-judge and of its blind reader, who names the cut. C.3 reports that the new engine won all 16 judgements on
    the 8 effort-none pairs that were not cut.
  - Not touched: the English rows (the longest English section has 6,431 characters) and every new-engine text in
    the judged samples. One unsampled new-engine section has 12,400 characters. Whether September's texts were cut
    was not checked.
  - Appendix C publishes no language-audit numbers.

### C.9 The judge re-run on sections of the same topic (issue #462)

A script using the fixed harness's pairing, prompt and judge call (`rejudge_462.py`, kept with the raw data) was run
on the snapshot's own work dirs, judge calls only, no new book runs: the same judge (`kimi-k3`; on 26 December it
routed to `kimi-k3.1-pro`, C.1, not re-checked), the same prompt, both presentation orders, every text whole.
English: every pair of sections on the same topic that the fixed pairing finds, for each of the snapshot's three
English comparisons (September's were not re-run). Czech: the
12 sampled pairs of new run 1 against the old engine at effort none, and the one as-shipped pair (2-2) whose old
text had been cut, for both new runs. 64 judgements, all answered; each verdict is kept with its reason in the
research directory (C.7, `rejudge-462.jsonl`).

| comparison | published (C.3) | re-judged | new win rate (95 % CI) | pairs: new / old / split between the orders |
|---|---|---|---|---|
| English, new 1 vs old as shipped | 19:5 of 24 (12 positional pairs) | 7:5 of 12 | 0.58 (0.32-0.81) | 6 pairs: 3 / 2 / 1 |
| English, new 2 vs old as shipped | 21:3 of 24 | 5:5 of 10 | 0.50 (0.24-0.76) | 5 pairs: 2 / 2 / 1 |
| English, new 1 vs old effort none | 24:0 of 24 | 13:1 of 14 | 0.93 (0.69-0.99) | 7 pairs: 6 / 0 / 1 |
| Czech, new 1 vs old effort none | 24:0 of 24 (8 judgements of a cut old text) | 24:0 of 24 | 1.00 (0.86-1.00) | 12 pairs: 12 / 0 / 0 |
| Czech, new 1 and new 2 vs old as shipped, pair 2-2 (cut) | in 22:2 and 23:1 | 2:0 and 2:0 | - | to new in both (run 1 as in C.3's re-judge; run 2 was not judged pair by pair before) |

By criterion (new : old : tie):

| comparison | grounding | coherence | pedagogy | adherence | language |
|---|---|---|---|---|---|
| English, new 1 vs old as shipped | 7:4:1 | 10:2:0 | 4:8:0 | 7:4:1 | 6:2:4 |
| English, new 2 vs old as shipped | 1:4:5 | 7:3:0 | 2:8:0 | 7:2:1 | 2:4:4 |
| English, new 1 vs old effort none | 11:0:3 | 12:2:0 | 11:3:0 | 12:1:1 | 11:0:3 |
| Czech, new 1 vs old effort none | 21:1:2 | 17:5:2 | 24:0:0 | 24:0:0 | 22:1:1 |

What changed and what it rests on:
- **English, against the old engine as shipped**: the published 19:5 and 21:3 came mostly from pairs of sections
  about different topics, where the old text lost adherence and coherence for being off the brief: only 4 and 3 of
  the 12 positional pairs were on the same topic, and adherence fell from 22:2 and 24:0 to 7:4:1 and 7:2:1. On the
  6 and 5 pairs of the same topic the two engines are not measurably apart: 12 of 22 judgements to new, and the old
  engine as shipped (with the model's default thinking) wins pedagogy 16 of 22 and splits grounding. (The two runs
  share 4 of the old sections, so the 22 are not independent.)
- **English, against the old engine at production's effort**: the new engine still wins clearly, 13 of 14.
- **Czech**: nothing changes. Re-judged with whole texts, the 8 judgements that had read a cut old text go to the
  new engine as before (C.3 had found 16 of 16 on the pairs not cut; section 8-2 was 12,002 characters, so only three
  of the four lost real text). 22:2 and 23:1 still rest on the original judging apart from pair 2-2, which is sound:
  the Czech pairing was by key.
- **What so few pairs can carry**: the 6 and 5 pairs against the old engine as shipped (12 and 10 judgements, the
  two orders of a pair not independent) cannot tell a win rate of 0.5 from one of about 0.75: both intervals span
  about 0.25-0.8. Against effort none: 0.69-0.99 over 14 judgements, 0.56-0.99 over its 7 pairs (a split counted as
  half), so a clear but modest win. The defensible English statement is "no measurable difference
  against the old engine as shipped; a clear win against it at production's effort". A larger English comparison
  needs books whose outlines share their sections (an outline in the spec, as the Czech book has), not more
  sampling of these two.
- **Order**: 3 of the 18 English same-topic pairs split between the two orders, each going to the text shown first;
  the 13 Czech pairs were all consistent.
- The pairing found 6, 5 and 7 English pairs of 15-16 sections: two outlines generated separately from the same spec
  share a third to a half of their topics. A title-word pair can still differ in emphasis (for example "Leibniz's Stepped Drum
  and Repeated Addition" against "... and the Principle of Finite Differences"), and the judge is given only the new
  section's brief (C.3); both favour the new engine slightly, if at all.

## Appendix D. A thinking writer and a worked-example prompt, 27 December 2026 (issue #475)

**Question.** C.9 found that the old engine as shipped, whose writer thinks, beat the new engine on the
judge's pedagogy criterion. The reasons it gave name worked examples and step-by-step explanations. Two
things were confounded there: the old writer thinks, and it writes twice the length asked for. This
appendix tests the new engine alone, on the same outline in every arm. It asks whether the text teaches
better when the writer runs at reasoning effort `low` (B) or `medium` (C) instead of production's `none`
(A), or when the writer stays at `none` and its prompt asks for a worked example (D). It also asks what
each costs.

**Answer in one paragraph.** On the English book a thinking writer teaches clearly better: B won 28 of
30 judgements against A (pedagogy 27:3), against a judge noise of 13:17 between two runs of A. The win
survives at equal length. The prompt change (D) did not get there: 17:13, inside the noise. But a
thinking writer also breaks. At effort `low`, `qwen3.8-flash-next` sometimes closes a quotation with an
unescaped ASCII `"` inside the JSON string the engine asks for. Under grammar-guided decoding that ends
the string, and the model then emits whitespace until the 48,000-token cap: 7 of 43 answered writing requests on
the Czech book, 1 of 12 in an English rerun, 6 to 10 minutes each. Effort `none` never did this.
On the Czech book a writer at `low` without a guard had to be stopped. With a guard that stops a
whitespace run and asks again at `none` it finished, at +41 % wall time; the judge gave it 22:10 against A, only a little above the Czech noise (20:12 between two runs of A), while a blind reader preferred it 8 of 10. But it also
cut 2 of 38 sections off mid-sentence, the same quote failure in a form no guard sees. A plan written
at `low` in plain text and then drafted at `none` (F) did not get B's gain. Production's default
stays `none`. Merged: a guard for the reviewer, which runs at `low` today and had the same whitespace
loop in 4 of 7 Czech runs (#479). What can be offered, and what it costs: D.7.

### D.1 What was run

- **Code**: `main` at `5bece88` plus the per-writer setting of #477 (merged as `0032e76`). Arm D: the same
  plus one sentence in `engine/prompts/book/writer.md` (branch `feat/475-worked-example-prompt`, not
  merged). The guard and the plan arm: branches `feat/475-writer-output-cap` and `feat/475-writer-plan`
  (D.5, D.6).
- **Settings**: `k8s/configmap.yaml` as in C.1 (writer `qwen3.8-flash-next` at effort `none`, reviewer
  `low`, mini/polish `deepseek-v4.1-flash` at `none`, concurrency 3). Each arm changes only
  `AUTOGENBOOK_WRITER_REASONING_EFFORT` (new in #477). It governs every request of a run that writes a
  section's text: the draft, each revision (including consistency patches) and the length adjustment.
  Planning, the glossary, the citation check, the consistency report, captions and polish keep their
  own efforts. A logging pass-through in front of the gateway recorded the effort each request carried.
  In every arm the draft, revision and length requests carried the arm's effort, review and
  verification `low`, and all other requests `none`.
- **One outline for all arms**: the benchmark's run 1 of each book (C.1) is the plan. Its
  `structure_graph.json` (after subdivision) was copied with every section cleared, together with its
  glossary, and resumed with `--resume`. So no arm made an outline, subdivision or glossary request,
  and all arms wrote the same 15 English and 38 Czech sections under the same keys. Every pair is
  paired by key; no topic matching. The benchmark's run 1 itself (same plan, code `bc06586`) is a
  second sample of A, called A1.
- **Gateway**: e-INFRA only. The OpenRouter, Tavily and OpenAI keys were unset, and an audit hook in the
  experiment's virtualenv refused every host but the gateway and the loopback (its log: only those
  two). The runs went one at a time. They had no judge request beside them, except English B's first
  run, which overlapped the first noise judgement. The key also answered 429 sometimes when nothing
  of this experiment was in flight (1 of 10 probes over ten minutes), so some other client used it at
  times. Each run's 429 count is in the tables.
- **Runs not in the tables**:
  - B2, a rerun of English B, stopped after 3 sections on gateway 502s and 429s; its one capped draft
    is counted in D.5.
  - Bcap, Czech B resumed on its 5 capped sections with a 12,000-token cap added by the pass-through,
    to capture their requests (D.5); its 2 capped drafts are counted in D.5.
  - Runs cut by a gateway outage and by the key's rotation were set aside and run again.
- **Judge**: `scripts/bench_engines.py`'s prompt and judge call (`kimi-k3`, which routes to
  `kimi-k3.1-pro`, the same as on 26 December). Each text was read whole, in both orders: all 15
  English sections and a fixed sample of 16 Czech sections (seed 475). A pair "goes to" an arm when
  both orders agree; otherwise it is a split. All raw verdicts with their reasons are in the research
  directory (D.8).

### D.2 English book: the judge

| comparison | judgements cand:base:tie | cand win rate (95 % CI) | pairs: cand / base / split | grounding | coherence | pedagogy | adherence | language |
|---|---|---|---|---|---|---|---|---|
| A1 (second A run) vs A | 13:17:0 of 30 | 0.43 (0.27-0.61) | 4 / 6 / 5 | 9:6:15 | 14:12:4 | 9:19:2 | 5:16:9 | 7:4:19 |
| B (writer low) vs A | 28:2:0 of 30 | 0.93 (0.79-0.98) | 13 / 0 / 2 | 13:5:12 | 22:7:1 | 27:3:0 | 14:3:13 | 16:0:14 |
| B with the guard (writer low, second run) vs A | 26:4:0 of 30 | 0.87 (0.7-0.95) | 12 / 1 / 2 | 6:8:16 | 19:8:3 | 25:3:2 | 13:6:11 | 22:1:7 |
| C (writer medium) vs A | 23:7:0 of 30 | 0.77 (0.59-0.88) | 10 / 2 / 3 | 13:3:14 | 17:10:3 | 24:5:1 | 15:8:7 | 17:3:10 |
| D (none + worked-example prompt) vs A | 17:13:0 of 30 | 0.57 (0.39-0.73) | 7 / 5 / 3 | 10:7:13 | 14:10:6 | 13:12:5 | 14:10:6 | 7:3:20 |
| F (plan at low, write at none) vs A | 17:13:0 of 30 | 0.57 (0.39-0.73) | 7 / 5 / 3 | 8:5:17 | 14:10:6 | 14:15:1 | 9:9:12 | 6:5:19 |
| F (plan at low, write at none) vs B | 5:25:0 of 30 | 0.17 (0.07-0.34) | 2 / 12 / 1 | 8:9:13 | 7:20:3 | 8:21:1 | 2:18:10 | 1:18:11 |

- **Noise**: A1 against A (the same plan and settings, a day apart, two code versions) is 13:17, and 5
  of its 15 pairs split between the orders. A judgement difference of a few in 30 is noise.
- **B (low)**: 28:2 overall, 27:3 on pedagogy. 13 pairs go to B, none to A and 2 split. This is the
  largest effect in the table, and both orders agree on almost every pair.
- **C (medium)**: 23:7, pedagogy 24:5:1. Clearly better than A. B and C were each judged against A,
  not against each other, and their intervals overlap. So "low over medium" is a matter of cost (C
  took about 1.5x B's writing time, D.3), not of measured quality.
- **D (prompt)**: 17:13, pedagogy 13:12:5: inside the noise. A crude count of example markers ("for
  example", "suppose", "consider" ...) in the drafts finds them in 3 of 15 D drafts, against 1 in A, 4
  in B and 6 in C. At effort `none` the extra instruction barely changes what the writer drafts.
- **The judge's reasons** for B and C are those C.9 gave for the old engine: "explains the
  card-to-row and hole-to-thread-lift relationship step by step", "introduces warp and weft, ...
  follows the cards row by row". (It also praised C's 1-1-2 for "the requested numerical example using
  x², with correct differences"; D.4 finds that example's procedure wrong.) Where A won, it was "more concise and polished" or "more carefully qualified".

**Does the preference follow length?** B's sections are longer than A's (median 472 against 390
words). A has 3 of its 15 sections outside the page budget (one short, two long), B none. Per
section, words B/A against the verdicts:

| comparison | sections | overall cand:A | pedagogy cand:A:tie |
|---|---:|---|---|
| A1 vs A, A1 within ±10 % of A's length | 9 | 9:9 | 7:10:1 |
| B vs A, all | 15 | 28:2 | 27:3:0 |
| B vs A, B within ±10 % of A's length | 9 | 17:1 | 15:3:0 |
| B vs A, B not longer than A | 5 | 9:1 | 7:3:0 |
| B vs A, without A's 3 sections outside the budget | 12 | 23:1 | 23:1:0 |
| C vs A, within ±10 % | 4 | 7:1 | 8:0:0 |
| C vs A, without A's out-of-budget sections | 12 | 19:5 | 22:2:0 |
| D vs A, within ±10 % | 10 | 14:6 | 10:8:2 |

B's win survives at equal length: 17:1 on the 9 sections within 10 % of A's length. B stays within
its page budget (15 of 15). So it is not "a thinking writer fills its page budget". For C the
equal-length subset is too small (4 sections) to separate the two.

### D.3 English book: what it costs

| arm | wall s | requests | tokens total | completion | reasoning (all) | writing calls: reasoning / completion | writing latency sum s | max writing call s | runaway | 429 |
|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|
| A1 | 464.87 | 220 | 490,841 | 122,228 | - | - / - | 275.4 | 12.739 | - | - |
| A | 441.27 | 210 | 476,777 | 125,333 | 73,961 | 0 / 28,661 | 291.7 | 15.284 | 0 | 0 |
| B | 903.34 | 188 | 451,561 | 143,613 | 100,933 | 46,332 / 69,941 | 737.5 | 91.765 | 0 | 1 |
| Bg | 523.29 | 191 | 468,025 | 144,292 | 94,817 | 40,358 / 67,291 | 627.1 | 66.884 | 0 | 0 |
| C | 785.47 | 229 | 598,917 | 209,036 | 146,026 | 79,276 / 115,049 | 1122.0 | 81.516 | 0 | 0 |
| D | 465.49 | 204 | 473,935 | 122,357 | 69,223 | 0 / 28,188 | 303.5 | 14.429 | 0 | 0 |
| F | 601.14 | 221 | 549,939 | 150,332 | 90,968 | 0 / 29,049 | 330.6 | 18.419 | 0 | 0 |
| G | 459.46 | 207 | 463,132 | 116,934 | 67,185 | 0 / 27,542 | 307.2 | 13.17 | 0 | 0 |

| arm | words/section (median) | total words | length ratio (median) | in ±25 % of budget | citations | per page | check final: supported / partial / unsupported | first review: issues (serious) | open serious after | sections by rounds 0/1/2 | schema repairs |
|---|---:|---:|---:|---:|---:|---:|---|---|---:|---|---:|
| A1 | 376 | 5,689 | 1.05 | 15 of 15 | 90 | 7.5 | 77 / 13 / 0 | 57 (20) | 6 | 4/10/1 | 0 |
| A | 390 | 5,932 | 1.14 | 12 of 15 | 80 | 6.67 | 60 / 18 / 2 | 47 (15) | 8 | 4/10/1 | 0 |
| B | 472 | 6,954 | 1.19 | 15 of 15 | 75 | 6.25 | 61 / 14 / 0 | 41 (12) | 3 | 7/8/0 | 0 |
| Bg | 460 | 6,771 | 1.12 | 14 of 15 | 72 | 6.0 | 58 / 13 / 1 | 52 (14) | 3 | 6/9/0 | 0 |
| C | 465 | 6,860 | 1.2 | 14 of 15 | 90 | 7.5 | 73 / 16 / 1 | 51 (20) | 5 | 3/11/1 | 0 |
| D | 400 | 6,270 | 1.15 | 14 of 15 | 95 | 7.92 | 71 / 24 / 0 | 53 (15) | 7 | 5/8/2 | 0 |
| F | 411 | 6,035 | 1.14 | 14 of 15 | 84 | 7.0 | 76 / 8 / 0 | 57 (15) | 8 | 5/9/1 | 0 |
| G | 413 | 5,946 | 1.1 | 13 of 15 | 72 | 6.0 | 56 / 16 / 0 | 51 (18) | 5 | 5/9/1 | 0 |

Arms: A1 is the benchmark's run 1 (same plan, code `bc06586`, no pass-through log). Bg is a second
run of B, with the writer guard of D.5 (no request was stopped). G is production's settings with the
guard of #479 (D.5). "Writing" requests are the draft, the revisions and the length adjustment.

- Wall time: B's first run (903 s) ran next to the judge and drew a 429, so the engine's limiter
  throttled it. A clean second run of B with the guard (Bg, no request stopped) took 523 s, +19 % against A. The writing requests alone took 292 s in A, 738 s in B and
  1,122 s in C (latency summed over requests; at concurrency 3 the wall time is lower). The median
  draft took 8 s in A, 18 s in B and 19 s in C.
- Tokens per book: A 477k, B 452k, C 599k. B makes fewer requests: 7 of its 15 sections passed the
  first review, against 4 in A. Writing requests used 46k reasoning tokens in B and 79k in C. In the
  English runs B and C, no request reached a cap: the largest writing request used 9.6k tokens.
- Review: first-review issues 47 (15 serious) in A, 41 (12) in B, 51 (20) in C. Serious issues still
  open after the loop: A 8, B 3, C 5, D 7 (including the consistency pass's book-level findings).
- Citations: 80, 75, 90, 95. The check's final verdicts (supported/partial/unsupported): A 60/18/2,
  B 61/14/0, C 73/16/1, D 71/24/0. Citation support labelled blind (30 final citations per arm, two
  labellers, the C.4 sheet method): A 23 of 30 (0.77), B 22 of 30 (0.73). The two labellings agreed on
  all 60 items, so they are not strong evidence of independence (both were Opus agents with the same
  guideline).

### D.3b Czech book

Arms run: A, the noise pair A1, and B. B without the guard was stopped at 14 of 38 sections for
runaway requests (D.5), so B was run again with the guard (Bg). C was not run on Czech: on the English
book it cost about 1.5x B's writing time without a measured quality advantage over B, and it sends an
effort too, so it meets the same failure. D and F
were inside the noise on the English book.

| comparison | judgements cand:base:tie | cand win rate (95 % CI) | pairs: cand / base / split | grounding | coherence | pedagogy | adherence | language |
|---|---|---|---|---|---|---|---|---|
| A1 (second A run) vs A | 20:12:0 of 32 | 0.62 (0.45-0.77) | 8 / 4 / 4 | 12:13:7 | 15:11:6 | 21:10:1 | 15:12:5 | 11:12:9 |
| B with the guard (writer low) vs A | 22:10:0 of 32 | 0.69 (0.51-0.82) | 10 / 4 / 2 | 9:15:8 | 23:6:3 | 21:9:2 | 15:9:8 | 19:11:2 |

- **Noise is larger on the Czech book**: A1 against A is 20:12. The Czech judge rewards length: on the sections where A1 is more than 10 % longer than A it gave A1 10:0:0 of 10, on those within 10 % 6:10:0 of 16.
- **B with the guard**: 22:10 of 32 (pedagogy 21:9:2), a little above that noise but not clearly outside it (the intervals overlap). At equal length it leans to B: within 10 % of A's length 9:3:0 of 12, where A1 got 6:10:0 of 16; more than 10 % longer: 11:3:0 of 14.
- So on the Czech book the judge shows at most a small gain for B, not the English one; the blind reader (below) leans the same way.

| | A (none) | B with the guard (low) |
|---|---|---|
| wall time | 1,912 s | 2,703 s (+41 %) |
| tokens | 1.87M | 2.03M (+8 %) |
| reasoning tokens, writing requests | 0 | 64k |
| writing requests stopped at a whitespace run, asked again at none | - | 14 of 95, all recovered, after a median of 11 s (5-55 s) |
| sections within ±25 % of the page budget | 35 / 38 | 32 / 38 |
| words per section (median) | 813 | 867 |
| citations; check final supported / partial / unsupported | 317; 259 / 57 / 1 | 298; 245 / 50 / 2 |
| serious issues open at the end; sections by rounds 0/1/2 | 17; 3/30/5 | 17; 4/26/8 |
| sections that end mid-sentence | 0 | 2 (2-1, 2-4, both at `„…`) |
| 429s | 0 | 3 of 413 logged chat requests |

The blind reader (one agent, 10 of the 16 sampled pairs, order randomised) would give B's text to a
teacher in 8 of 10 pairs (95 % interval 0.49-0.94). On the English book the same kind of reader gave B
7, C 9 and D 5 of 10 pairs against A (D 3 to A, 2 "either"). Its reasons: more practical, with filled-in prompts, prompts at several levels and
step-by-step workflows. In 2 pairs A covered the brief better. It also noted that the more detailed
texts carry more invented specifics, and that one of B's texts is cut off mid-sentence (2-4).

### D.4 Are the worked examples right?

The point of a thinking writer is its examples, and nothing in the loop checks a computation. So one
blind agent listed every worked example, computation or step-by-step illustration in each of the 45
English sections of A, B and C (arms unnamed, shuffled, each section with the excerpts its citations
name). It marked each one correct, wrong (arithmetic or logic) or invented (specifics not in the
excerpts). A second agent re-checked every one marked wrong or invented.

| arm | examples (sections with one) | correct | wrong (confirmed) | invented (confirmed) |
|---|---|---:|---:|---:|
| A (none) | 5 (5) | 5 | 0 | 0 |
| B (low) | 6 (5) | 4 | 2: "to multiply by seven ... turn the crank once for each digit position" (1-1-2), contradictory steps in an absolute-value loop (2-2-2) | 0 |
| C (medium) | 9 (5) | 8 | 1: the x² table's update steps in the wrong order, giving 3 instead of 1 (1-1-2) | 0 (1 claimed, overturned by the second agent) |

The same audit on the 16 judged Czech sections of A and of B with the guard (32 sections, blind; the
second agent confirmed all 17 flagged examples):

| arm | examples (sections with one) | correct | wrong | invented |
|---|---|---:|---:|---:|
| Czech A (none) | 30 (10) | 21 | 4: an APA example that omits the date of use the same paragraph requires (2-4, three times), rubric descriptors on the wrong criterion (5-3) | 5: tool workflows (Eduaide.Ai, Quizizz, Diffit, Brisk Teaching) and a context-window size no excerpt states (3-3, 8-2, 3-4) |
| Czech B with guard (low) | 34 (10) | 26 | 5: a prompt template missing elements its own source lists (3-1, 3-4), the APA date again (2-4), a dated example whose prediction depends on when it is read (1-3), a non-Czech term (3-1) | 3: a vendor training-data policy, "ISO 690 is the standard at VUT", "models are programmed never to say I don't know" (8-2, 2-4, 1-3) |

On the Czech book flawed examples are common in both arms: 9 of 30 at `none` and 8 of 34 at `low`.
The rate does not depend on thinking. The new engine as it runs today puts unsupported specifics
into its illustrations, most often tool features and procedures the excerpts do not describe. None
of the loop's checks look at them: the citation check judges cited sentences, and these sentences
carry no citation, or one the reviewer accepted.

- A thinking writer gives more examples (C nearly twice as many as A), and 1 to 2 of them per book were
  wrong.
- The reviewer flagged C's x² procedure as "mathematically incorrect" (major), but the revision did not
  fix it and the verifier passed it.
- On B's 1-1-2, whose multiplication example is wrong, the judge's two orders split. But pedagogy went to
  B in both, one reason noting the example was "questionable".
- So the judge does not punish a wrong example; it rewards having one. A thinking writer as a default
  needs something that checks each computation step. That was not built or measured here.

### D.5 The runaway, its cause and a guard

**What happened.** Czech B (writer `low`, no guard) was stopped after 14 of 38 sections. 7 of its 43
answered writing requests (a JSON repair included) had run to the gateway's 48,000-token completion limit (finish `length`), 6 to 10
minutes each: 5 drafts (one of them the JSON repair of a cut-off draft) and 2 revisions. Their
reasoning was short, 550-860 tokens, so the runaway was in the answer. The English rerun B2 had one
too (completion 48,000, reasoning 130). No writing request at effort `none` ever did this: 0 of 92 in
Czech A, 0 in the December runs. December's 22 capped old-engine requests are a different thing:
48,000 of 48,000 reasoning tokens each, thinking that ran away, as Appendix C says.

**Why.** The capped requests of Czech B were resumed with a logging pass-through that kept each reply's
tail and where its first long whitespace run begins. Every junction logged (6 in the replays, 14 of 14 in
the guarded run) looks the same: `… pod pojmem „umělá inteligence"⇥\n⇥\n …`, `… aby „unikli"⇥ ⇥ …`. The
writer opens a Czech quotation with `„` and closes it with an unescaped ASCII `"`. Under the gateway's
grammar-guided JSON decoding (`response_format: json_schema`, served by vLLM) that quote ends the
`body_markdown` string. The grammar then allows only whitespace, a comma or a closing brace, and the
model, which meant to go on writing, emits whitespace until its limit. In the drafts, Czech A (`none`)
has 79 `„` and none closed by an ASCII quote; the 14 Czech B drafts (`low`) have 10, 2 of them closed
by an ASCII quote.

**What stops it.** Two captured draft requests (sections 1-2 and 4-4) were replayed one at a time
with `max_tokens` 8,000:

| variant | replies that looped | replies that parse |
|---|---|---|
| as the engine sends it (effort low, `json_schema`) | 3 of 9 | 6 of 9 |
| effort `none`, `json_schema` | 0 of 6 | 6 of 6 |
| vLLM `structured_outputs.disable_any_whitespace` (passed through by the gateway; the schema must then move into `structured_outputs`) | 3 of 6 | 3 of 6 |
| vLLM `structured_outputs.whitespace_pattern` `"[ ]?"` | 5 of 6 | 1 of 6 |
| stop sequences of raw whitespace runs | 2 of 6 (once it cut a valid reply) | 3 of 6 |
| `json_object` | 3 of 6 | 3 of 6 |
| prompt-only JSON (the schema in the system prompt) | 0 of 8 | 0 of 8 (the same quote breaks the JSON) |
| no `response_format` and no schema in the prompt | 0 of 6 | 0 of 6 (plain prose) |
| one prompt line: no ASCII double quote inside text, use `„…“` | 5 of 12 | 7 of 12 |
| streamed, aborted at 64 whitespace characters in a row | 5 of 6 aborted, 15-23 s in | 1 of 6 |

The whitespace options do not help because the whitespace is the legal whitespace after a string
that closed early, not whitespace the grammar should forbid. Only effort `none` avoided the failure.
Streaming catches it within seconds.

**It needs a reasoning effort.** Over all of the pass-through logs of this experiment, writing requests stopped
at a whitespace run or cut off by one:
- Czech: 0 of 195 at effort `none`, 23 of 144 at `low`;
- English: 0 of 134 at `none`, 1 of 70 at `low`, 0 of 38 at `medium`.
Every one of them sent an effort. The reviewer at `low` shows the same in its own logs (below).

**It also truncates silently.** The same early quote can be followed by a properly closed JSON object.
The section then ends mid-sentence, and its JSON is valid, so no check notices. Across every run's
final sections:
- Czech at `low`: 1 of 14 sections in B, 2 of 38 in B with the guard (`… v kategorii „povoleno s
  deklarací`, `… (např. „Použití generativních nástrojů`);
- at `none`: 0 of 38 in each of Czech A, the two December runs, and 0 in all English runs.
The whitespace guard cannot see this; only moving the body out of the JSON (D.6b) removes it.

**The guard.** Behind settings on the experiment branch, with the measured version going to `main` as a
general guard for every structured request sent with an effort (#479):
- the request is streamed and aborted at 64 whitespace characters in a row;
- it is capped as a backstop;
- an aborted or cut-off request is asked once more at effort `none`, never sent to a JSON repair (the
  repair of a runaway runs away again: one of Czech B's capped requests was a repair).

Czech B with the guard (writer `low`, the same plan) ran to the end:
- 14 of 95 writing requests (15 %) were aborted, after a median of 11 s (5-55 s);
- all 14 were asked again at `none` and all succeeded;
- none reached the cap and none failed;
- the run took 2,703 s against A's 1,912 s, and 2.03M tokens against 1.87M.

**The reviewer does it too, today.** The reviewer and verifier run at effort `low` in production, and
they also write Czech text into JSON (`quote`, `description`):
- 1 Czech SectionReview in the guarded run reached 48,000 tokens (2,366 of them reasoning) after 467 s;
- the unguarded new-engine book runs whose `run_meta.json` records the reviewer at `low`, from the
  December benchmark (2 Czech), #461's check runs (2 Czech) and this experiment (Czech A, B, Bg; the
  English runs): 4 of 531 Czech review and verification requests reached the cap, in 4 of 7 Czech
  runs, 4.5-8 minutes each; 0 of 279 English in 11 runs. Left out: Bcap (a copy of B's ledger), the
  runs cut off by the outage and the key rotation, and G (whose reviewer is guarded);
- In the guarded run that review's reply still parsed (`ok_to_keep` true, no issues), so the section
  went on without a revision, and nothing told the author.
That is what #479 fixes, at production's settings.

### D.6 Think first, write without thinking (arm F, a prototype)

The findings point to it: thinking helps the text, thinking while writing JSON breaks it, and asking
for an example without thinking (D) did not help. F separates the two. Before each draft, one
request at effort `low` plans the section in plain text, with no schema and so no JSON to break:
- the points in order, with their cite keys;
- a worked example built from the excerpts and checked step by step;
- what to leave to the neighbours.
The normal writer request at `none` then gets the plan at the end of its brief. It is a prototype
behind `AUTOGENBOOK_WRITER_PLAN` (branch `feat/475-writer-plan`, off by default, not merged), with a
fake-LLM test.

The plans were good. For example, 1-1-2's works the x² table step by step, correctly. All 15 plans
finished normally (10k reasoning tokens, 173 s summed, at most 18 s each).

| | F vs A | F vs B |
|---|---|---|
| judgements F:other | 17:13 of 30 | 5:25 of 30 |
| pedagogy | 14:15:1 | 8:21:1 |

F costs 601 s against A's 441 s and 550k tokens against 477k. 14 of 15 sections are within the
budget. The check's final verdicts are 76/8/0. The worked-example audit found 7 examples: 6 correct,
1 invented (a crank on Pascal's machine). Against A, F is inside the judge's noise; against B it
loses. The writer at `none` turns a good plan into text little better than A's, so B's gain comes
from thinking while writing, not from having a plan. F was therefore not run on the Czech book.

### D.6b The structural fix: the body out of the JSON (an estimate, not built)

The failure needs two things: prose inside a JSON string, and a grammar that ends the string at the
first ASCII quote. If the section body is not a JSON string, a quote in it cannot end anything.
- **The contract.** The writer, the reviser, the length adjustment and the targeted reviser return
  `body_markdown` (or paragraph `text`) inside a JSON object, and so do the paper writer, the slide
  writer and the copilot's reviser (`SectionDraft`, `SectionRevision`, `LengthAdjustment`,
  `TargetedRevision`, `SlideDraft`, `RangeRevision` in `engine/agents/models.py`). The alternative:
  the body as plain Markdown between two delimiter lines, then a small JSON object with the metadata
  (`summary`, `key_terms`, `citations_used`, `figures_used`, `changes_made`). It would be requested
  without `response_format` (prompt-only), so no grammar acts on the body.
- **What has to change.**
  - The structured-output path (`engine/llm/client.py`, `engine/llm/structured.py`) needs a third kind
    of reply, "delimited body + JSON tail": parse, validate the tail against the same pydantic model
    with the body filled in, and repair only the tail.
  - The language guard (`engine/agents/base.py`) reads `text_fields` and works unchanged on the parsed
    object.
  - The 8 prompts that describe the reply (`book/writer`, `writer_quotes`, `reviser`,
    `reviser_targeted`, `length`, `copilot_reviser`, `paper/writer`, `presentation/slide_writer`)
    change their "What to return" part.
  - The fake LLM's responders for those schemas.
  - The golden recordings (`tests/engine/test_golden_*`): re-recorded.
  - The about 28 test files that build these replies.
  - Nothing after the agent changes: `clean_body`, the review loop, assembly, the API and the app see
    the same `SectionDraft` object.
- **Risks.** The summary and the change list are prose too and stay in the JSON tail. A quote there
  breaks only a short tail, which the repair can afford, but the guard should stay for it. Without a
  grammar some models add chatter around the delimiters; the parser must tolerate that. The JSON
  repair ladder must not resend the whole body.
- **Size.** About 2-3 days: the client (~150 lines), the prompts, the fake and the tests. Then a
  measured run on both bench books at production's settings and at effort `low`, for schema failures,
  quality (judge) and cost, before it replaces the JSON body.

### D.7 What the numbers can and cannot carry, and the recommendation

**What the numbers can carry.**
- Two books and one plan each. The English book's 15 sections give 30 judgements per comparison, and
  pairs from the same arm are not independent. The Czech comparison is a fixed sample of 16 of 38
  sections.
- One judge model (`kimi-k3.1-pro`). The noise pair (A1 against A) is one pair of runs, and its
  13:17 is the measured spread.
- B's 28:2 is far outside that spread, and B's second English sample with the guard (26:4 of 30, pedagogy 25:3:2) points
  the same way. C's and F's results are weaker.
- The worked-example audits, the citation labels and the blind readers are model agents' judgements,
  not people's. A blind reader is one agent on 10 pairs without a noise baseline: 8 of 10 has a 95 %
  interval of 0.49-0.94. F's example audit was one agent on F alone, not re-checked.
- The judge's intervals count both orders as independent; the effective sample is the pairs (15
  English, 16 Czech).
- Wall times: one run per arm and book on a shared gateway. B's first English run is inflated by a
  judge beside it and a 429. Czech Bg drew 3 429s in 413 requests (A: 0).
- What cannot be carried: anything about other models or other kinds of books. The runaway depends
  on this model's handling of Czech quotation marks under this gateway's grammar decoding.

**Recommendation.**
1. **Keep the writer at effort `none`** (production's setting, unchanged). A thinking writer teaches
   better on the English book: clearly, at equal length, twice. On the Czech book the judge shows at
   most a small gain (22:10 against a noise of 20:12; 9:3 at equal length), and a blind reader
   preferred B in 8 of 10 pairs.
   But at `low` it breaks in two ways the loop does not see:
   - it runs into a whitespace loop: 15 % of Czech writing requests. The guard now catches and
     recovers them, about 250 s of request time per book. The whole arm costs +41 % wall time in Czech
     (thinking, the recoveries, 3 429s and a slower final phase) and +19 % in English (thinking
     alone: no request stopped, no 429);
   - it silently truncates a section mid-sentence: 2 of 38 Czech sections with the guard, 1 of 14
     without, against 0 at `none`. Nothing catches that today.
   Switching the default would trade a better explanation for occasional broken text, and the product
   promises checked text. Wrong worked examples are not specific to `low` (D.4): on the Czech book
   `none` had as many.
2. **Do not adopt the worked-example prompt (D) or the plan-first writer (F)**: neither is outside the
   noise against A. Their branches stay unmerged.
3. **Merged: the structured-output guard (#479)**, on by default. Its only effect at production's
   settings is on the reviewer and verifier (`low`), whose whitespace loops stalled 4 of 7 Czech runs
   for 4.5-8 minutes and accepted a truncated review.
4. **What would make a thinking writer safe** (the owner's decision, not done here):
   - (a) the body out of the JSON (D.6b), which removes both failures at the source;
   - (b) then a writer at `low` measured again on both books, including truncation and the example
     audit;
   - (c) a reviewer instruction or check that verifies every computation step of a worked example.
     The reviewer flagged one wrong example and the reviser did not fix it; the judge rewards having
     one. Measure it the same way.
5. **Independent of the effort**: on the Czech book, 9 of 30 examples at `none` were wrong or carried
   unsupported specifics, mostly tool features no source describes. That is today's production text
   and deserves its own issue.

### D.8 Raw data

All verdicts with their reasons (`judge/verdicts.jsonl`), the per-call pass-through logs, the metrics,
the blind reader's and the example auditors' files with their keys, the label sheets, the captured
requests and the replay logs are in `preprod-push/research/writer-thinking/`, outside the repository.
The run directories stay on the benchmark machine. The scripts there are `arm.py` (an arm on the
shared plan), `judge.py` / `judge_pool.py`, `summarize.py`, `metrics.py`, `length_vs_verdict.py`,
`logproxy.py` and `replay.py`.

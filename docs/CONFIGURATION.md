# Configuration

## Configuration sources and precedence

1. CLI flags (highest priority). (`main.py:parse_args`)
2. Environment variables used by specific subsystems. (`openrouter_llm.py`, `rag_kb.py`, `mcp_gateway.py`, `autogenbook/pipelines/*`)
3. Defaults embedded in code (lowest priority). (`main.py:parse_args`, `openrouter_llm.py:LLMConfig`, `rag_kb.py:KnowledgeBase.build_from_directory`)

Model override precedence for proposal/reviewer: CLI flag first, then environment variable. (`autogenbook/pipelines/proposal_pipeline.py:_resolve_model_override`, `autogenbook/pipelines/reviewer_pipeline.py:_resolve_model_override`)

## CLI flags

See `docs/API_REFERENCE.md` for the full CLI reference. (`docs/API_REFERENCE.md`)

## Config files

| File | Purpose | Source |
| --- | --- | --- |
| `book_structure.json` | Default structure JSON for book mode. | `main.py:parse_args` |
| `paper_structure.json` | Default structure JSON for paper mode (auto-selected). | `main.py:main` |
| `presentation_structure.json` | Default structure JSON for presentation mode (auto-selected). | `main.py:main` |
| `input/book/book_input.txt` | Sample book input. | `input/book/book_input.txt` |
| `input/paper/paper_input.txt` | Sample paper input. | `input/paper/paper_input.txt` |
| `input/presentation/presentation_input.txt` | Sample presentation input. | `input/presentation/presentation_input.txt` |
| `input/proposal/proposal_input.txt` | Sample proposal input (requires language line). | `autogenbook/pipelines/proposal_pipeline.py:run_proposal`, `input/proposal/proposal_input.txt` |

### Per-node keys in `book_structure.json` (book mode)

Every node under `childs` accepts, besides `title` / `summary` / `n_pages`:

| Key | Type | Effect | Source |
| --- | --- | --- | --- |
| `needsSubdivision` | bool | Ask the subdivider to split this node into sub-sections (implied when the node has `childs`). | `book_builder.py:_normalize_book_child`, `book_builder.py:subdivide_graph` |
| `structure_locked` | bool | Never subdivide this node; set automatically for nodes taken from an explicit TXT outline. | `book_builder.py:subdivide_graph` |
| `kb_scope`, `kb_sources` | `"selected"`/`"all"`, list | Restrict (or lift a restriction on) which `--kb-dir` sources this node's sections may retrieve from; inherited by descendants. | `book_builder.py:resolve_kb_sources` |
| `content_locked` | bool | Leaf only: keep the text in `content_file` byte-for-byte instead of generating the section, while still feeding it into `context_memory.json` / `previous_sections` for later sections. Implies `structure_locked`. | `book_builder.py:_load_locked_section`, `book_builder.py:generate_contents` |
| `content_file` | string | Path to the locked text; relative paths resolve against `--out-dir` (same rule as `-j`). Missing/unreadable/blank files log a `[WARN]` and the section is generated normally. | `book_builder.py:_load_locked_section` |

## Environment variables

### OpenRouter

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `OPENROUTER_API_KEY` | Yes (OpenRouter) | Required for OpenRouter; optional for local endpoints. | `openrouter_llm.py:OpenRouterLLM.__init__` |
| `OPENROUTER_HTTP_REFERER` | No | Optional header for OpenRouter requests. | `openrouter_llm.py:OpenRouterLLM.__init__` |
| `OPENROUTER_X_TITLE` | No | Optional header for OpenRouter requests. | `openrouter_llm.py:OpenRouterLLM.__init__` |
| `OPENROUTER_INPUT_COST_PER_M` | No | Used for cost estimation if set. | `openrouter_llm.py:OpenRouterLLM.__init__`, `main.py` |
| `OPENROUTER_OUTPUT_COST_PER_M` | No | Used for cost estimation if set. | `openrouter_llm.py:OpenRouterLLM.__init__`, `main.py` |
| `OPENROUTER_MAX_RETRIES` | No | Default `3` retries for transient errors. | `openrouter_llm.py:_chat_once` |
| `OPENAI_API_KEY` | No | Optional fallback API key for OpenAI-compatible servers. | `openrouter_llm.py:OpenRouterLLM.__init__` |

### AutoGenBook general

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_LLM_BASE_URL` | No | Override OpenAI-compatible base URL for all LLM calls. | `openrouter_llm.py:OpenRouterLLM.__init__` |
| `AUTOGENBOOK_LLM_API_KEY` | No | Optional API key override for non-OpenRouter endpoints. | `openrouter_llm.py:OpenRouterLLM.__init__` |
| `AUTOGENBOOK_LLM_MODEL` | No | Base chat model (`openai/gpt-5-mini` if unset), used wherever no more specific model override is given — book/paper mode, the book redundancy check, and proposal/reviewer roles left unset. Needed for non-OpenRouter/OpenAI-compatible endpoints. | `openrouter_llm.py:default_model_name` |
| `AUTOGENBOOK_LLM_FALLBACK_MODEL` | No | New engine only: the model that writes an agent's answer when the main model keeps answering in another language than the document's. Every agent that writes document text (outline, metadata, plan, subdivision, glossary, section writer, reviser, length, copilot, paper and slide writers, narration) checks its answer's language (`engine/spec/language.py:language_mismatch`; block quotes, tables, list items, code, citations and quotations are left out, and a text under 8 words is not judged); a mismatch is asked for once more with the mismatch named, then sent to this model (not under `AUTOGENBOOK_FORCE_MINI_MODEL`); still wrong, a late pass keeps its earlier text, a draft fails its section, and an outline, metadata or plan step fails the run. The copilot only warns (its user may ask for a translation). Counts land in `run_meta.json` `stats.language` (`checked`, `mismatches`, `fixed_by_retry`, `fixed_by_fallback`, `failed`, `kept`). Unset: no fallback step. | `engine/agents/base.py:Agent.run` |
| `AUTOGENBOOK_LLM_MINI_MODEL` | No | Cheap chat model used only when `AUTOGENBOOK_FORCE_MINI_MODEL` is on; falls back to `AUTOGENBOOK_LLM_MODEL` if unset. Set this to a smaller/cheaper model id from your endpoint to cut costs on dev/test runs. The new engine uses it for its `mini` roles (figure captions, the default copy-editor, the bibliography job's record reading); when the endpoint does not offer it, the run's (the project's) model answers in its place, a run says so in a `warning` event and the bibliography job in a worker log warning naming this variable (issue #433). | `openrouter_llm.py:mini_model_name`, `engine/llm/client.py:LLMClient.in_place_of` |
| `AUTOGENBOOK_FORCE_MINI_MODEL` | No | Forces `AUTOGENBOOK_LLM_MINI_MODEL` for every LLM call in the run, even ones with an explicit stronger model override. Meant for cheap dev/test runs — leave unset (or `0`) in production so each role gets its intended model. | `openrouter_llm.py:OpenRouterLLM.__init__` |
| `AUTOGENBOOK_EMBED_MODEL` / `AUTOGENBOOK_EMBED_BASE_URL` / `AUTOGENBOOK_EMBED_API_KEY` | No | New engine only (`engine/config.py`): embedding model, endpoint and key for dense retrieval; base URL and key fall back to the main LLM ones. A key or base URL that differs from the main one counts as a dedicated key: embedding requests then bypass the chat concurrency limiter. | `engine/config.py:RunConfig.from_args`, `engine/retrieval/service.py:prepare_dense` |
| `AUTOGENBOOK_EMBED_CONCURRENCY` | No | New engine only: embedding requests (documents and batches) in flight at once when the embedding key is dedicated (default `8`, minimum `1`); otherwise batches run sequentially. | `engine/llm/client.py:LLMClient.embed` |
| `AUTOGENBOOK_RERANK` / `AUTOGENBOOK_RERANK_MODEL` / `AUTOGENBOOK_RERANK_BASE_URL` / `AUTOGENBOOK_RERANK_API_KEY` | No | New engine only: reranker mode (`none`/`remote`/`llm`), model, endpoint and key, same fallback and dedicated-key rule as the embedding variables. | `engine/config.py:RunConfig.from_args`, `engine/retrieval/rerank.py:RemoteReranker` |
| `AUTOGENBOOK_VISION_MODEL` / `AUTOGENBOOK_VISION_BASE_URL` / `AUTOGENBOOK_VISION_API_KEY` | No | New engine only: a model that accepts images, used to describe and classify figures mined from sources (`python -m engine.figures --describe` and book runs). Unset (the default): figures keep only their caption text. Endpoint and key fall back to the main LLM ones; a model that rejects images turns descriptions off for the rest of the run with one warning. | `engine/config.py:llm_settings_from_env`, `engine/figures/describe.py:FigureDescriber` |
| `AUTOGENBOOK_TABLE_CHECK_MODEL` | No | New engine only: a second image-capable model on the vision endpoint. A figure the vision model classes as a table is rebuilt as a real table (numbered and labelled as a table, cells printed as text) only when an independent check confirms every cell: the PDF's text layer inside the table's box, or - for a picture of a table - this model's own transcription agreeing cell for cell (as content: quote and dash variants, a bullet or a line-break hyphen are no disagreement, a comma or dot in a number is). A table with TeX math stays a picture. Unset: only tables a PDF prints as text are rebuilt; the rest are printed as their pictures. | `engine/figures/tables.py`, `engine/config.py:llm_settings_from_env` |
| `AUTOGENBOOK_FIGURES` | No | New engine only: `0` turns figure placement off in book runs (same as `--no-figures`). Default on: figures mined from the knowledge base's PDF/PPTX/DOCX/image sources are offered to the section writers. | `engine/config.py:RunConfig.from_args`, `engine/pipeline/book.py:task_kb_figures` |
| `AUTOGENBOOK_SOFFICE` | No | New engine only: the LibreOffice binary figure mining renders PPTX/DOCX with (charts, SmartArt and drawn diagrams become figures). Default: `soffice` or `libreoffice` on `PATH`; an empty value turns rendering off, and without LibreOffice only embedded pictures are mined. In the Docker stack only the `worker` image (the root `Dockerfile`'s `worker` target) has LibreOffice; the `api` image does not need it (issue #230). Runs headless in its own process group (killed whole on timeout), with a scrubbed environment, a private profile that disables macros and untrusted links, and a 180 s timeout; memory is bounded by the container. | `engine/figures/render_office.py` |
| `AUTOGENBOOK_DENSE` | No | New engine only: dense backend `auto`/`remote`/`local`/`none`. | `engine/config.py:RunConfig.from_args` |
| `AUTOGENBOOK_EXTENDED_REVIEWS` | No | New engine only: `1` gives a section a second revision round whenever a major issue is still open after the first (same as `--extended-reviews`; the web app sets the flag from the project's "Extended reviews"). Default off: after the first revision the reviewer verifies each of its issues, and a second round runs only for a critical issue or a major grounding/citation issue still open (issue #249). Either way a round that fixed none of its serious issues and introduced a serious problem is undone, the text before it kept (issue #319). | `engine/config.py:RunConfig.from_args`, `engine/pipeline/book.py:_pass_revise` |
| `AUTOGENBOOK_REVIEWER_REASONING_EFFORT` | No | New engine only: reasoning effort of the section reviewer (its review and its verification of each revision; `none` ... `xhigh`). Empty = `AUTOGENBOOK_LLM_REASONING_EFFORT` (issue #249). The Kubernetes ConfigMap sets `low`, measured on `qwen3.8-flash-next` (it is sent to whatever model a project runs on, like the global effort): with `scripts/bench_review.py` it beat `none` 13:3 overall, at ~1.5x the time per review, ~3.7x per verification and ~10 % more loop tokens (`k8s/configmap.yaml`). | `engine/config.py:RunConfig.from_args`, `engine/pipeline/book.py:_review_body` |
| `AUTOGENBOOK_WRITER_REASONING_EFFORT` | No | New engine only: reasoning effort of every request of a run that writes a section's text: the draft, each revision (the review loop's and the consistency pass's) and the length adjustment (`none` ... `xhigh`). Empty = `AUTOGENBOOK_LLM_REASONING_EFFORT`, which planning, the glossary, the citation check and its repair, the consistency report, a paper's abstract and figure captions keep; the studio's copilot is not a run and is not affected. Not set in the Kubernetes ConfigMap. Measured on both bench books (`docs/ENGINE_REWRITE.md` appendix D): at `low` the writer teaches better (English judge 28:2 against `none`), but with `qwen3.8-flash-next` under the gateway's grammar-guided JSON it then sometimes closes a quotation with an unescaped ASCII `"`, which ends the JSON string: the reply runs into whitespace until the output limit (23 of 144 Czech and 1 of 70 English writing requests at `low`, 0 of 329 at `none`; the guard of `AUTOGENBOOK_LLM_GUARD` stops and recovers it) or the section is silently cut off mid-sentence (3 of 52 Czech sections at `low`, 0 at `none`; nothing catches that). So it stays unset (issue #475). | `engine/config.py:RunConfig.from_args`, `engine/pipeline/book.py` |
| `AUTOGENBOOK_LLM_GUARD` / `AUTOGENBOOK_LLM_GUARD_WHITESPACE_RUN` / `AUTOGENBOOK_LLM_GUARD_MAX_TOKENS` / `AUTOGENBOOK_LLM_GUARD_FALLBACK_EFFORT` | No | New engine only: the structured-output guard, **on by default** (`0` turns it off). It acts only on structured requests sent with a reasoning effort (`minimal` ... `xhigh`): with production's settings the reviewer's review and verification (`low`). Requests at `none`, or that send no effort (unset, `default`), are sent exactly as before. A guarded request is streamed (the endpoint's read timeout then applies per chunk; the cap bounds the reply), carries `max_tokens` = `MAX_TOKENS` (default 24,000, reasoning included; a caller's own smaller limit wins; an endpoint that refuses it because prompt + cap exceed its context gets the request again without it), and is stopped as soon as its reply shows a run of whitespace outside its JSON strings (default 64 characters). A reply stopped or cut off at its limit is not sent to a JSON repair but asked once more at `FALLBACK_EFFORT` (default `none`); cut off again, or refused at that effort, the request fails as a schema failure would. A stream that breaks is asked again unstreamed. So the reply is the same unless it degenerates into whitespace or reaches its limit; at effort `high`/`xhigh` long reasoning can reach 24,000 and is then answered at `none`. The ledger records a stopped attempt with 0 tokens (its partial usage is not reported). Why: under grammar-guided JSON a quotation closed with an unescaped ASCII `"` ends the JSON string early and the model then emits whitespace until the gateway's 48,000-token limit; 4 of 531 Czech review and verification requests at effort `low` did that in the unguarded bench runs of December and of issues #461 and #475 (4.5-8 minutes each, in 4 of 7 Czech book runs), 0 of 279 English in 11 runs (`docs/ENGINE_REWRITE.md` appendix D). `run_meta.json` counts the outcomes (`stats.llm_guard`). | `engine/config.py:LLMSettings`, `engine/llm/client.py:LLMClient._guarded` |
| `AUTOGENBOOK_REVISION_MODE` | No | New engine only: how the review loop revises a section. `full` (default): the whole section rewritten. `targeted` (opt-in): the reviser sees the section masked (citations, formulas, code, figures, links and headings as tokens) and numbered by paragraph and returns operations (replace a passage, rewrite, insert, delete or move a paragraph) that the engine validates and applies (`engine/pipeline/targeted.py`), rewriting the section whole when they would restructure more than a third of it or none applies. The default follows the #249 measurement (targeted revision was level with the whole rewrite on quality, but 50-60 % of its revisions fell back to a whole rewrite anyway and the loop cost more tokens) and its re-measurement on 26 December 2026 (issue #398, both bench books, `docs/ENGINE_REWRITE.md` A.6): targeted revision was not shown to be at least as good - in the Czech book it left 3 citations flagged against none and more serious issues open, the judge leaned to the whole rewrite on the loop output in both books, and per round it took more tokens. Either way a placed figure survives a revision unless the review asks to remove it. | `engine/config.py:RunConfig.from_args`, `engine/pipeline/book.py:_revise_body` |
| `AUTOGENBOOK_CITATION_CHECK` | No | New engine only: `0` turns the citation check off. Default on: one request per section asks whether each cited excerpt states the sentence citing it (how it judges: the five `AUTOGENBOOK_CITATION_CHECK_*` settings below); one that does not is a major `unsupported_citation` review issue (shown as "Unsupported citation"). The revision answers it by citing an excerpt that does state the sentence, removing the citation or removing/softening the claim; the engine re-checks after every round (the verifier's verdict on these issues is replaced by the re-check) and checks the finished text once more, so a remaining one is always an open issue on the section. A revision that removes the citation and keeps the sentence leaves a major `unsupported_claim` issue ("Unsupported claim") on it, never an unsourced claim nobody is told about (issue #363). Measured on hand-labelled citations of three book runs (issue #354): about one citation in five does not state its sentence; the check flags about 6 in 10 of those and is right about 9 times in 10 when it flags (`docs/ENGINE_REWRITE.md` A.8). On a labelled set of 90 Czech and 90 English drafts with stricter labels (issue #371, `docs/ENGINE_REWRITE.md` A.9) it was right every time it flagged (precision 1.00, 95 % CI 0.86-1.00) and caught about a third (recall 0.36, 0.25-0.48), about the same in both languages. | `engine/config.py:RunConfig.from_args`, `engine/pipeline/support.py`, `engine/pipeline/book.py:_pass_review` |
| `AUTOGENBOOK_CITATION_CHECK_TWO_STAGE` | No | New engine only: `1` turns on the two-stage citation check (issue #461). Default off: the single-stage check, which flags only what the judge calls `unsupported` (`partial` stays a status of its own, with no card). On, the pairs stage 1 calls `partial` (about a quarter) go to a second model: its `unsupported` is a major card, its `partial` a minor missing-detail card that names the detail and never forces a revision round, its `supported` passes; a stage-2 answer that fails or is cut off leaves its pairs partly supported, asked again at the next check. The app shows a missing-detail citation as flagged (red) although its card is minor. On the labelled drafts of `docs/ENGINE_REWRITE.md` A.9 (stage 1 at `low`): precision 0.95 (0.86-0.98), recall 0.88 (0.77-0.94) against 1.00 and 0.36; on the two finished bench books it did not raise the share of supported citations (0.87 to 0.89 and 0.86 to 0.88) and cost +23 % and +17 % tokens and more sections at the round limit, hence off. Book runs and the on-demand citation check follow it; the chapter-summary judge does not. | `engine/config.py:CitationCheckSettings`, `engine/pipeline/support.py:SupportCheck` |
| `AUTOGENBOOK_CITATION_CHECK_REASONING_EFFORT` | No | New engine only: the citation check's own reasoning effort (stage 1, the run's main model), `none` ... `xhigh`. Empty = `AUTOGENBOOK_LLM_REASONING_EFFORT`, as before (issue #461). The two-stage check was measured with `low` (with `none`: precision 0.90-0.91, recall 0.83 on the labelled set). | `engine/config.py:CitationCheckSettings` |
| `AUTOGENBOOK_CITATION_CHECK_SECOND_MODEL` | No | New engine only: stage 2's model. Default `deepseek-v4.1-flash-thinking` (on e-INFRA; measured beside `glm-5.4`, as precise but 30-63 s a request, and `glm-5.3-flash`). One the endpoint does not offer is replaced by the run's model, as for the other roles. | `engine/config.py:CitationCheckSettings` |
| `AUTOGENBOOK_CITATION_CHECK_SECOND_REASONING_EFFORT` | No | New engine only: stage 2's reasoning effort, `none` ... `xhigh`, or `default` (the default): no effort is sent and the model uses its own (a `-thinking` alias thinks). | `engine/config.py:CitationCheckSettings`, `engine/llm/client.py` |
| `AUTOGENBOOK_CITATION_CHECK_SECOND_MAX_TOKENS` | No | New engine only: the most tokens stage 2 may answer with, thinking included (default 8000, at least 1000). On the bench books its longest answer was about 4,500 tokens and two requests ran on to the 300 s timeout; a capped answer gives no verdict, so the pair stays partly supported, without a card, and is asked again at the next check. | `engine/config.py:CitationCheckSettings`, `engine/pipeline/support.py:SupportCheck` |
| `AUTOGENBOOK_CITATION_REPAIR` | No | New engine only: `1` turns on the repair of unsupported citations (A2b). Off by default: on real runs 2 of 3 re-citations were not supported by the excerpt they then cited (`docs/ENGINE_REWRITE.md` A.11). When on, in each revision round, before the reviser, every sentence the citation check found unsupported is re-cited when it can be - the project's sources are searched for it, and the unsupported key is replaced by one whose excerpt (as every later check reads it) the check finds states the sentence; the words stay - else left to the reviser as before (it may cite another excerpt, soften the claim or remove the citation, issue #363). The round records a re-citation (outcome `recited`, with the sentence before and after and the key cited instead), and "what the review changed" shows it. Costs a retrieval search per unsupported sentence and one judge request for all candidates. Measured on real runs: `docs/ENGINE_REWRITE.md` A.11. | `engine/config.py:RunConfig.from_args`, `engine/pipeline/repair.py`, `engine/pipeline/book.py:_repair_support` |
| `AUTOGENBOOK_CITATION_REWRITE` | No | New engine only: with `AUTOGENBOOK_CITATION_REPAIR=1`, `1` adds the repair's second step (A2b): a sentence with one citation of one key that no excerpt of the sources states is rewritten to what its cited excerpt says (one request with only that sentence and that excerpt), and kept only when its citations are exactly the old ones (as the engine reads them) and it stays one sentence, a second request finds it narrows or corrects the original rather than replacing it, and the check passes the new sentence (outcome `rewritten`). Off by default: on real runs both labellers found that 3 of 5 rewrites changed the claim instead (`docs/ENGINE_REWRITE.md` A.11). | `engine/config.py:RunConfig.from_args`, `engine/pipeline/repair.py` |
| `AUTOGENBOOK_POLISH` | No | New engine only: `0` skips the LLM copy-edit pass after each section (same as `--no-polish`); the deterministic typography always runs. Default on. | `engine/config.py:polish_settings_from_env` |
| `AUTOGENBOOK_POLISH_MODEL` | No | In-run copy-editor model(s), comma-separated; with several, the union of their validated edits is applied. Empty = `AUTOGENBOOK_LLM_MINI_MODEL`. One the endpoint does not offer is replaced by the run's model (a `warning` event; `section_polish/<key>.json` lists the model that edited). | `engine/config.py:PolishSettings`, `engine/polish/copyedit.py:copyedit` |
| `AUTOGENBOOK_POLISH_REASONING_EFFORT` / `AUTOGENBOOK_PROOFREAD_REASONING_EFFORT` | No | Reasoning effort of the in-run copy-editor / the editor's proofread (`none` ... `xhigh`); empty = the model's default. | `engine/config.py:polish_settings_from_env` |
| `AUTOGENBOOK_POLISH_MAX_TOKENS` / `AUTOGENBOOK_POLISH_CHUNK_WORDS` | No | Output cap of one copy-edit request, reasoning included (default `6000`; a chunk that hits it stays unedited), and the words per request (default `350`). | `engine/config.py:polish_settings_from_env` |
| `AUTOGENBOOK_PROOFREAD_MODEL` | No | Model(s) of the editor's on-demand proofread (API, in-process). Empty = the project's model. One the endpoint does not offer is replaced by the project's model, and the suggestion card's warnings say so (issue #433). | `engine/config.py:PolishSettings`, `engine/proofread.py` |
| `AUTOGENBOOK_FAIL_FAST_SCHEMA` | No | Fail immediately on schema validation errors. | `main.py:main`, `autogenbook/agents/base.py:BaseAgent._validate_with_repair` |
| `AUTOGENBOOK_NONINTERACTIVE` | No | Skips interactive prompts in book/proposal flows. | `autogenbook/pipelines/book_pipeline.py:_ask_choice`, `autogenbook/pipelines/proposal_pipeline.py:_is_noninteractive` |
| `AUTOGENBOOK_ASSUME_YES` | No | Auto-accepts yes/no prompts in book flow. | `autogenbook/pipelines/book_pipeline.py:_ask_yes_no` |
| `AUTOGENBOOK_SMOKE_FAST` | No | Fast smoke mode (skips full LLM runs). | `autogenbook/smoke_test.py:main` |

### Knowledge base (KB)

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_KB_OCR` | No | Enable OCR for PDFs if true (requires `pytesseract`/`pdf2image` plus the `tesseract-ocr`/`poppler-utils` system packages; defaults to `1` in the Docker Compose stack, `docker-compose.yml`). | `rag_kb.py:KnowledgeBase.build_from_directory` |
| `AUTOGENBOOK_KB_OCR_LANG` | No | OCR language: Tesseract's `-l` value, or `auto` - the new engine reads scanned pages in the book's language and English (`ces+eng` for Czech; the image carries the Czech and Slovak models), this CLI takes `auto` as `eng` (default `eng` here, `auto` in the engine and the deployment). | `rag_kb.py:KnowledgeBase.build_from_directory` |
| `AUTOGENBOOK_KB_HEADING_CHUNKS` | No | Chunk Markdown by headings if true. | `rag_kb.py:KnowledgeBase.build_from_directory` |

### Bibliographic records (resolver)

New engine only (`engine/bibliography/`). The resolver turns a source file into one CSL-JSON record with a status
(`verified` from a DOI/arXiv/ISBN lookup or a title search whose DOI record agrees on the full title, the first
author and the year printed on the first pages; `suggested` from any other title-search hit or the LLM, which must
name the work's authors; `missing`). A book cites only `verified` and `manual` records: a `suggested` one is cited
by its file name, named in a `references` warning and reported by the audit as `SOURCE_RECORD_UNCONFIRMED` (an
error in `--audit-mode strict`) until it is confirmed (issue #241). A source marker naming a page (slide) its
file does not have (`[kb_<id>_page_400]` of a 180-page PDF) is never dropped: the source is cited without the
locator, a `references` warning names the marker and the audit reports `CITE_LOCATOR_OUT_OF_RANGE` (an error in strict mode). Run it on one file
with `python -m engine resolve-source <file> [--out record.json] [--id <csl id>] [--no-bib-lookup] [--no-llm] [--language <code>]`
(prints the result JSON; exit 0 with a record, 3 when `missing`). A scan's pages (no text layer) are OCR'd with
`AUTOGENBOOK_KB_OCR=1` in the book's language (`--language`, `AUTOGENBOOK_KB_OCR_LANG`) by the KB's own extractor,
each page cached in `AUTOGENBOOK_KB_EXTRACT_CACHE_DIR`, so a KB build later reads only the pages the lookup did not
(issue #401); the result's `reading` says why a scan gave little to look up (`scan`: OCR off, `ocr-failed`,
`ocr-language`: no model for the language). An OCR reading has no font sizes, so a scan's record is accepted on
its title printed on the first pages - with its subtitle, or a short title as a line of its own. The LLM step uses the mini model
(`AUTOGENBOOK_LLM_MINI_MODEL`) of the configured LLM endpoint.

A KB file alone in its directory may carry its record in `record.csl.json` beside it (the result JSON of
`resolve-source --out`: the CSL item under `record`, its `status`); the KB never indexes that file, and
`kb_sources.json` attaches it as `sources[<source_id>].csl` / `.bib_status`
(`engine/bibliography/sidecar.py`). The engine CLI's `--no-bib-lookup` (`RunConfig.bib`) switches lookups off
for a run. In the web stack the API owns the records: the worker's `bibliography` source job resolves each
upload, runs stage the stored record as that sidecar and always pass `--no-bib-lookup`
(`docs/OPERATIONS.md`, "Source jobs"). Both `api` (identifier lookups) and `worker` read the variables below;
`docker-compose.yml`, `.env.example` and `k8s/configmap.yaml` set them, with the worker's cache on the
`kb_extract_cache` volume.

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_BIB_LOOKUP` | No | `0` disables every outbound lookup (doi.org, Crossref, Open Library, arXiv, OpenAlex); the resolver then only reads the file and, when configured, asks the LLM. Same as `--no-bib-lookup`. Default on. | `engine/config.py:bib_settings_from_env` |
| `AUTOGENBOOK_BIB_CONTACT` | No | E-mail appended to the lookup User-Agent as `mailto:` (Crossref's polite pool). Empty by default: no address is sent. | `engine/config.py:bib_settings_from_env`, `engine/bibliography/http.py:BibHttp` |
| `AUTOGENBOOK_BIB_OPENALEX` | No | `0` skips the OpenAlex title search (run after Crossref and the LLM step; it finds works Crossref does not index, e.g. NeurIPS papers and repository copies). Default on, but it runs only when `AUTOGENBOOK_OPENALEX_API_KEY` (a free key) is set: keyless OpenAlex shares a small daily budget per IP address, and once a server has spent it every search answers 429. | `engine/config.py:bib_settings_from_env`, `engine/bibliography/resolve.py:Resolver` |
| `AUTOGENBOOK_OPENALEX_API_KEY` | No | Free OpenAlex API key (own daily budget). Without it OpenAlex shares a small keyless daily budget per IP address and answers 429 once it is spent; the resolver then records a lookup error and goes on. Never written to the cache. | `engine/bibliography/providers.py:openalex_search` |
| `AUTOGENBOOK_BIB_TIMEOUT_S` | No | Deadline for resolving one file, LLM step included (default `120`, minimum `5`); whatever was found by then stands and the result carries a lookup error, so a retry may do better. Each single lookup has its own 20 s deadline, queueing for the host included. | `engine/config.py:bib_settings_from_env`, `engine/bibliography/resolve.py:Resolver.resolve_file` |
| `AUTOGENBOOK_BIB_CACHE_DIR` | No | On-disk cache of lookup answers (`http/`, 90 days; definite misses 7 days; transient failures never) and whole-file results keyed by content hash (`files/`). Default `~/.cache/autogenbook/bibliography` when `HOME` is set, else no cache. | `engine/config.py:bib_settings_from_env`, `engine/bibliography/resolve.py:Resolver.resolve_file` |

### Citation styles

Citations are rendered by pandoc's citeproc (`engine/assemble/citeproc.py`, pandoc pinned in the root `Dockerfile` and CI) in a CSL style from `engine/styles/`. Pick one with `--citation-style <id>` (CLI) or a project's `citationStyle` (web UI/API, forwarded to the run as that flag and used by the editor's preview, `GET /api/v1/projects/{id}/citations`). Without one, a Czech or Slovak book gets `iso690-numeric-cs`, any other `iso690-numeric-en` (`engine/assemble/styles.py:default_style_id`). Without pandoc a run falls back to numbered references and the preview answers `503 pandoc_missing`.

| Id | Title | Format |
| --- | --- | --- |
| `apa` | APA Style 7th edition | author-date |
| `chicago-author-date` | Chicago Manual of Style 18th edition (author-date) | author-date |
| `chicago-notes-bibliography` | Chicago Manual of Style 18th edition (notes and bibliography) | note |
| `harvard-cite-them-right` | Cite Them Right 12th edition (author-date/Harvard) | author-date |
| `ieee` | IEEE Reference Guide version 11.29.2023 | numeric |
| `iso690-author-date-cs` | ISO-690 (author-date, Čeština) | author-date |
| `iso690-author-date-en` | ISO-690 (author-date, English) | author-date |
| `iso690-numeric-brackets-cs` | ISO-690 (numeric, brackets, Čeština) | numeric |
| `iso690-numeric-cs` | ISO-690 (numeric, parentheses, Čeština) | numeric |
| `iso690-numeric-en` | ISO-690 (numeric, English) | numeric |
| `modern-language-association` | MLA Handbook 9th edition (in-text citations) | author |
| `nlm-citation-sequence` | NLM/Vancouver: Citing Medicine 2nd edition (citation-sequence) | numeric |

Aliases: `numeric` -> `ieee`, `harvard` -> `harvard-cite-them-right`, `mla` -> `modern-language-association`, `vancouver` -> `nlm-citation-sequence`, `chicago` -> `chicago-author-date`, `footnote` -> `chicago-notes-bibliography`, `bibtex` -> `ieee`.

To add a style, copy an independent style (no `<link rel="independent-parent">`) from the official repository (https://github.com/citation-style-language/styles) into `engine/styles/` unchanged, keep its licence and authors, and update the commit in `engine/styles/NOTICE`; its file name without `.csl` is the new id, offered by `GET /api/v1/citation-styles` and accepted by the CLI and the API at once. The locale follows the book language (`engine/assemble/citeproc.py:csl_locale`).

### MCP retrieval cache

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_MCP_CACHE_DIR` | No | Cache directory for MCP tool results. | `autogenbook/retrieval/mcp_papers.py:MCPPaperRetriever.__post_init__` |
| `AUTOGENBOOK_MCP_CACHE_TTL_S` | No | Cache TTL (seconds). | `autogenbook/retrieval/mcp_papers.py:MCPPaperRetriever.__post_init__` |
| `AUTOGENBOOK_MCP_CACHE_MAX_FILES` | No | Cache size limit. | `autogenbook/retrieval/mcp_papers.py:MCPPaperRetriever.__post_init__` |

### Proposal-specific

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_PROPOSAL_LLM1_MODEL` .. `AUTOGENBOOK_PROPOSAL_LLM5_MODEL` | No | Model overrides for proposal pipeline roles. | `autogenbook/pipelines/proposal_pipeline.py:_resolve_model_override` |
| `AUTOGENBOOK_PROPOSAL_LLM1_BASE_URL` .. `AUTOGENBOOK_PROPOSAL_LLM5_BASE_URL` | No | Per-role base URL overrides. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| `AUTOGENBOOK_PROPOSAL_PREV_SECTIONS` | No | Number of previous sections kept for context. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| `AUTOGENBOOK_LLM1_MAX_ROUNDS` | No | Max LLM1 rounds in proposal outline loop. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| `AUTOGENBOOK_PROPOSAL_SECTION_CHUNK_CHARS` | No | Chunk size for section prompts. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| `AUTOGENBOOK_PROPOSAL_SECTION_MAX_CHUNKS` | No | Max chunks per section prompt. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| `AUTOGENBOOK_PROPOSAL_REVIEW_CHUNK_CHARS` | No | Chunk size for final review prompts. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |
| `AUTOGENBOOK_PROPOSAL_FINAL_REVIEW_REPAIRS` | No | Final review repair attempts. | `autogenbook/pipelines/proposal_pipeline.py:run_proposal` |

### Reviewer-specific

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `AUTOGENBOOK_REVIEWER_LLM1_MODEL` | No | Reviewer LLM1 model override. | `autogenbook/pipelines/reviewer_pipeline.py:_resolve_model_override` |
| `AUTOGENBOOK_REVIEWER_LLM2_MODEL` | No | Reviewer LLM2 model override. | `autogenbook/pipelines/reviewer_pipeline.py:_resolve_model_override` |
| `AUTOGENBOOK_REVIEWER_LLM1_BASE_URL` | No | Reviewer LLM1 base URL override. | `autogenbook/pipelines/reviewer_pipeline.py:run_reviewer` |
| `AUTOGENBOOK_REVIEWER_LLM2_BASE_URL` | No | Reviewer LLM2 base URL override. | `autogenbook/pipelines/reviewer_pipeline.py:run_reviewer` |

### Tavily

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `TAVILY_API_KEY` | No | Enables Tavily web search. | `autogenbook/retrieval/tavily.py:search_web` |

### MCP gateway

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `MCP_GATEWAY_ENABLE` | No | Enable/disable MCP gateway. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_URL` | No | Base URL for the gateway. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_TRANSPORT` | No | Transport (`sse` or `streaming`). | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_RPC_PATH` | No | RPC path (default `/mcp`). | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_SSE_PATH` | No | SSE path (default `/sse`). | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_MESSAGE_PATH` | No | Message path (default `/message`). | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_RPC_URL` | No | Override full RPC URL. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_SSE_URL` | No | Override full SSE URL. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_MESSAGE_URL` | No | Override full message URL. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_TIMEOUT` | No | Gateway timeout seconds. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_CACHE_TTL` | No | Tool list cache TTL seconds. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_SSE_TIMEOUT` | No | SSE stream timeout. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_SSE_ENDPOINT_TIMEOUT` | No | SSE endpoint discovery timeout. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_API_KEY` | No | Gateway API key. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_API_HEADER` | No | Header name for API key. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_API_PREFIX` | No | Prefix for API key header. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_GATEWAY_PROMPT_ECHO` | No | Echo API key prompt. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_PROTOCOL_VERSION_SSE` | No | MCP protocol version for SSE. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_PROTOCOL_VERSION_HTTP` | No | MCP protocol version for streamable HTTP. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_CLIENT_NAME` | No | MCP client name. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_CLIENT_VERSION` | No | MCP client version. | `mcp_gateway.py:MCPGatewayClient.__init__` |
| `MCP_CLIENT_CAPABILITIES_JSON` | No | JSON for MCP client capabilities. | `mcp_gateway.py:MCPGatewayClient._client_capabilities` |

### Python runtime

| Variable | Required | Default / Behavior | Source |
| --- | --- | --- | --- |
| `PYTHONUTF8` | No | Set to `1` at startup to enforce UTF-8. | `main.py` |
| `PYTHONIOENCODING` | No | Set in smoke tests for UTF-8 output. | `autogenbook/smoke_test.py:_run` |

## Web service (`api`/`worker`) configuration

The tables above cover the CLI (`main.py`) itself. The separate FastAPI service and generation worker under `api/` have their own configuration surface (`api/core/settings.py:Settings`, environment-variable driven, injected by `docker-compose.yml`'s `x-app-env`/`worker` blocks and sourced from `.env`/`.env.example`) plus a test-only `TEST_DATABASE_URL` and Alembic's `DATABASE_URL`-driven migrations. It reuses several of the CLI variables above (`OPENROUTER_API_KEY`, `AUTOGENBOOK_LLM_*`, `TAVILY_API_KEY`, `MCP_GATEWAY_ENABLE`, `AUTOGENBOOK_KB_OCR*`) by passing them through to the CLI subprocess the worker launches. Per-user LLM keys add `LLM_KEY_ENCRYPTION_KEY` (Fernet key; unset disables the feature), `LLM_KEY_POLICY` (`optional`, the code default and Compose's, or `required`: `k8s/configmap.yaml` sets `required` for both Kubernetes stages since issue #481, so nobody's work runs on the deployment key there; `required` needs `LLM_KEY_ENCRYPTION_KEY` or the API refuses to boot, and both stages' Secrets have it; a promotion with `--bootstrap` brings it to prod, after which accounts without a stored key are refused at every model call until they store one - `docs/DEPLOY_GUIDE.md` section 18) and `LLM_USER_KEY_CONCURRENCY` (default 4; becomes the CLI's `AUTOGENBOOK_CONCURRENCY` for runs using a user's own key) - see **Authentication and user management** in `docs/OPERATIONS.md`. Upload-time source jobs (issue #175, **Source jobs** in `docs/OPERATIONS.md`) add `SOURCE_JOB_CONCURRENCY` (default 1: source-job loops per worker process, next to the run slots; 0 disables them), `SOURCE_JOB_POLL_INTERVAL_S` (2), `SOURCE_JOB_STALE_S` (120: a running job whose heartbeat is older is recovered by the housekeeping sweep), `SOURCE_JOB_MAX_ATTEMPTS` (3: claims per job, counting crashes and lost workers, before it is `failed`; read by the API when it queues a job), `SOURCE_JOB_BACKOFF_BASE_S` (30: retry n waits `base * 2^(n-1)` seconds, at most an hour) `SOURCE_JOB_TIMEOUT_S` (1800: wall-clock limit of one attempt), `SOURCE_JOB_UNKNOWN_KIND_CANCEL_H` (24: a job queued this long whose kind has no handler is cancelled) and `SOURCE_JOB_RETENTION_DAYS` (30: finished jobs this old are deleted once superseded or their source is removed). The `figures` source job (issue #187) adds `FIGURES_MINE_MEMORY_MB` (2048: soft address-space limit of the `python -m engine.figures` child process, hard limit untouched, 0 = none) and `FIGURES_MINE_TIMEOUT_S` (1200: its wall-clock limit; keep it below `SOURCE_JOB_TIMEOUT_S`); the vision role's `AUTOGENBOOK_VISION_MODEL`/`_BASE_URL`/`_API_KEY` reach both runs and that job (a per-user key replaces the vision key unless the vision role has its own `AUTOGENBOOK_VISION_BASE_URL`). Search in the book (issue #292, **Search in the book** in `docs/OPERATIONS.md`) adds `BOOK_INDEX_ENABLED` (1: the worker's book-index loop), `BOOK_INDEX_POLL_S` (5), `BOOK_INDEX_QUIET_S` (10: a project is indexed once its outline has been quiet this long), `BOOK_INDEX_MAX_DELAY_S` (60: or once its index is this far behind), `BOOK_INDEX_RECHECK_S` (300: checked again this long after its last change) and `BOOK_INDEX_BUSY_PAUSE_S` (10: one embedding batch per this many seconds while a run on the same key runs); it embeds with `AUTOGENBOOK_EMBED_MODEL`/`_BASE_URL`/`_API_KEY` like runs. Accounts (issue #348) add `PASSWORD_LINK_TTL_H` (24: how long a one-time password link stays usable), `ACCOUNT_INVITES` (`on`: project owners invite by e-mail with invite links; `off`: they add existing accounts directly) and `INVITE_TTL_H` (168: how long an invite link lasts); none is in `k8s/configmap.yaml`, so the code defaults apply until a stage sets them. `ACCOUNT_EMAIL_DOMAINS` (issue #355; empty: any address) lists the domains whose addresses may be invited, separated by commas or spaces: `muni.cz` admits it and every domain under it (`mail.muni.cz`, `fi.muni.cz`; not `evilmuni.cz` or `muni.cz.example.org`), `=muni.cz` that domain only; a malformed entry stops the API at boot. `k8s/configmap.yaml` sets `muni.cz, mail.muni.cz`. The public page's request form (issue #355, **Access requests** in `docs/OPERATIONS.md`) adds `ACCESS_REQUESTS` (`on`; `off`: the route answers as always and stores nothing) `ACCESS_REQUEST_MAX_PENDING` (200: requests kept at once, new or dismissed - deleting makes room, dismissing does not; beyond it nothing more is stored and a warning is logged) and `ACCESS_REQUEST_MAX_PER_SOURCE` (3: requests one sender - an IPv4 address or IPv6 /64, stored only as a keyed hash - may have waiting); requests are limited to `ACCOUNT_EMAIL_DOMAINS` too. Word export (issue #364) adds `AUTOGENBOOK_DOCX_REFERENCE` (empty: pandoc's default styles): a `.docx` whose Normal, Heading 1-n, Title, Caption, Table and Footnote styles every Word export takes - how a department supplies its own template; the engine reads it in the worker, so the file must be in the worker's image or a mounted volume, and a path that names no file fails the run's configuration. Section history (issue #364) adds `SECTION_HISTORY_KEEP` (0: every version of every section is kept forever; `N > 0`: each section keeps its `N` newest versions plus its current text's and its newest run's, older ones deleted for good - **Section history** in `docs/OPERATIONS.md`; not in `k8s/configmap.yaml`, so the default applies). In-app notifications (issue #383, **Notifications** in `docs/OPERATIONS.md`) add `NOTIFICATIONS_KEEP_DAYS` (90: older notifications are never listed and the worker's housekeeping sweep deletes them) and `NOTIFICATIONS_PER_USER` (200: each person's newest kept, older ones deleted when a new one is written); neither is in `k8s/configmap.yaml`. Project ownership (issue #341) adds `PROJECT_OWNER_FALLBACK_EMAIL` (empty: read once by migration `0044`, which gives every project without an owner to that account - **Project owners and members** in `docs/OPERATIONS.md`). See `docs/OPERATIONS.md` for the full `api`/`worker` variable list and `docs/DEVELOPER_GUIDE.md` for the `pytest`/Alembic workflow.

**`AUTOGENBOOK_LLM_MODEL` on the web stack (issue #128):** unlike every other CLI variable this
reuses verbatim, this one is now only a deployment-wide *default*, not a value the worker forwards
into every run unchanged. `ProjectService.create` reads it (falling back to `openai/gpt-5-mini` if
also unset) exactly once, to initialize a new project's own `llmModel` column - from then on that
column, and optionally a per-run `llmModel` override (`POST /projects/{id}/runs`), is what
`api/infrastructure/cli/book_command.py:build_command` actually sets `AUTOGENBOOK_LLM_MODEL` to in
the CLI subprocess env, regardless of what this variable is set to on the `api`/`worker`
containers. Changing it after projects already exist only affects *new* projects going forward.
The web UI's model pickers (project settings, start-run dialog) are fed by
`GET /api/v1/system/models`, which queries the same endpoint `AUTOGENBOOK_LLM_BASE_URL`/
`OPENROUTER_BASE_URL` points at for its available models (on a LiteLLM gateway such as e-INFRA's,
without the embedding, rerank and transcription models its `/model/info` declares).
`AUTOGENBOOK_LLM_MINI_MODEL`/
`AUTOGENBOOK_FORCE_MINI_MODEL` are unaffected by any of this - they stay a CLI-only,
deployment-level knob the API/UI don't expose; a user who wants a cheap run simply picks a
cheap model in the picker instead.

# Architecture

## High-level overview

This document describes the original CLI (`main.py`, `autogenbook/`). Production (`k8s/configmap.yaml`) and the `docker-compose.engine.yml` overlay run the rewritten engine instead (`run_engine.py`, `engine/`, via `CLI_ENTRYPOINT`, which defaults to `main.py`), with the same argv/stdout/`out/` contract; its architecture is in `docs/ENGINE_REWRITE.md`.

The CLI (`main.py`) parses arguments, creates a `RunContext`, and dispatches to a mode-specific pipeline via the orchestrator. (`main.py:parse_args`, `main.py:main`, `autogenbook/state.py:RunContext`, `autogenbook/orchestrator.py:run`)

Each pipeline orchestrates prompt loading, retrieval, section generation, and output assembly. (`autogenbook/pipelines/*`, `autogenbook/prompts/*_loader.py`, `book_builder.py:generate_contents`, `autogenbook/retrieval/manager.py:RetrievalManager`)

## Component breakdown

### CLI and orchestration

- Argument parsing and defaults are defined in `main.py:parse_args`. (`main.py:parse_args`)
- Mode dispatch happens in `autogenbook/orchestrator.py:run`. (`autogenbook/orchestrator.py:run`)

### Pipelines

- Book: `autogenbook/pipelines/book_pipeline.py:run_book`. (`autogenbook/pipelines/book_pipeline.py:run_book`)
- Paper: `autogenbook/pipelines/paper_pipeline.py:run_paper`. (`autogenbook/pipelines/paper_pipeline.py:run_paper`)
- Scientist: `autogenbook/pipelines/scientist_pipeline.py:run_scientist`. (`autogenbook/pipelines/scientist_pipeline.py:run_scientist`)
- Proposal: `autogenbook/pipelines/proposal_pipeline.py:run_proposal`. (`autogenbook/pipelines/proposal_pipeline.py:run_proposal`)
- Reviewer: `autogenbook/pipelines/reviewer_pipeline.py:run_reviewer`. (`autogenbook/pipelines/reviewer_pipeline.py:run_reviewer`)

### Agents and schemas

- Agents build prompts and validate outputs against Pydantic schemas, with optional JSON repair. (`autogenbook/agents/base.py:BaseAgent`, `autogenbook/schemas/*`, `autogenbook/schemas/validate.py`)

### Retrieval and KB

- Local KB uses BM25 over chunked documents. (`rag_kb.py:KnowledgeBase`)
- Retrieval normalizes items into `RetrievalItem` with stable IDs for citations. (`autogenbook/retrieval/manager.py:RetrievalManager`, `autogenbook/retrieval/types.py:RetrievalItem`)
- Web retrieval uses MCP gateway tools and/or Tavily. (`autogenbook/retrieval/mcp_papers.py:MCPPaperRetriever`, `autogenbook/retrieval/tavily.py:TavilyRetriever`, `mcp_gateway.py:MCPGatewayClient`)

### Output assembly

- Book assembly uses `book_builder.build_latex_document`; paper/scientist use `_build_paper_latex`. (`book_builder.py:build_latex_document`, `autogenbook/pipelines/paper_pipeline.py:_build_paper_latex`, `autogenbook/pipelines/scientist_pipeline.py:_build_paper_latex`)
- PDF compilation uses `lualatex` via `book_builder.compile_pdf`. (`book_builder.py:compile_pdf`)
- The engine (`engine/`, what the web stack runs) converts the assembled Markdown with pandoc and builds the PDF with LuaLaTeX in a temporary directory. Document text never runs TeX or Lua: the reader takes no raw LaTeX or YAML metadata (`-raw_tex-raw_attribute-yaml_metadata_block`), `engine/assemble/filters/tex_guard.lua` lets math through only when every control sequence and environment in it is on an allowlist of ordinary mathematics (anything else - `\input`, `\directlua`, `\begin{input}`, `^^` escapes, unknown macros - is set as literal code), and LuaLaTeX runs with `-no-shell-escape` in an environment holding no API keys. The worker and engine processes are non-dumpable (`engine/process.py:hide_environment`), so LuaLaTeX/LibreOffice children cannot read their `/proc/<pid>/environ`. Every engine entry point also defaults `OMP_NUM_THREADS` to 1 before numpy loads (`engine/process.py:start_engine_process`), so OpenBLAS does not size its pool by the node's CPUs inside a small container. (`engine/assemble/latex.py:markdown_to_latex`, `compile_pdf`, `tex_env`)
- Markdown export uses `latex2markdown` via `book_builder.export_markdown`. (`book_builder.py:export_markdown`)

### Audit and logging

- LaTeX auditing detects unknown cites, missing figures, and numeric evidence gaps. (`autogenbook/audit/latex_auditor.py:audit_latex`)
- Run metadata and LLM usage are written to `run_meta.json` and `llm_usage.jsonl`. (`autogenbook/llm_usage.py:write_run_meta`, `autogenbook/llm_usage.py:log_usage`)

## Data flow and control flow

### Component diagram

```mermaid
graph TD
  CLI[main.py] --> Orchestrator[autogenbook/orchestrator.py]
  Orchestrator --> Pipelines[autogenbook/pipelines/*]
  Pipelines --> Prompts[prompts/<mode>]
  Pipelines --> LLM[openrouter_llm.py]
  Pipelines --> Retrieval[rag_kb.py + autogenbook/retrieval/*]
  Retrieval --> MCP[mcp_gateway.py]
  Pipelines --> Outputs[out_dir artifacts]
```

Sources: `main.py:main`, `autogenbook/orchestrator.py:run`, `autogenbook/pipelines/*`, `openrouter_llm.py:OpenRouterLLM`, `rag_kb.py:KnowledgeBase`, `autogenbook/retrieval/manager.py:RetrievalManager`, `mcp_gateway.py:MCPGatewayClient`, `autogenbook/state.py:RunContext`

### Sequence diagram (book mode)

```mermaid
sequenceDiagram
  participant User
  participant CLI as main.py
  participant Orchestrator as orchestrator.run
  participant Book as book_pipeline.run_book
  participant KB as KnowledgeBase
  participant LLM as OpenRouterLLM
  participant Builder as book_builder

  User->>CLI: python main.py --mode book
  CLI->>Orchestrator: run(args)
  Orchestrator->>Book: run_book(args)
  Book->>KB: build_from_directory (if kb)
  Book->>LLM: generate_book_json_from_txt
  Book->>Builder: build_graph_from_book_json
  Book->>Builder: subdivide_graph
  loop leaf sections
    Builder->>LLM: BookSectionWriterAgent
    Builder->>LLM: BookSectionReviewerAgent (optional)
    Builder->>LLM: ContextMemoryAgent
  end
  Builder->>Builder: build_latex_document
  Builder->>Builder: compile_pdf / export_markdown
```

Sources: `main.py:main`, `autogenbook/orchestrator.py:run`, `autogenbook/pipelines/book_pipeline.py:run_book`, `rag_kb.py:KnowledgeBase.build_from_directory`, `book_builder.py:generate_book_json_from_txt`, `book_builder.py:build_graph_from_book_json`, `book_builder.py:subdivide_graph`, `book_builder.py:generate_contents`, `autogenbook/agents/*`, `book_builder.py:build_latex_document`, `book_builder.py:compile_pdf`, `book_builder.py:export_markdown`

### Deployment diagram (logical)

```mermaid
graph LR
  Local[Local machine]
  Local -->|HTTP| OpenRouter[OpenRouter API]
  Local -->|HTTP (optional)| MCP[MCP Gateway]
  Local -->|HTTP (optional)| Tavily[Tavily Search]
```

Sources: `openrouter_llm.py:OpenRouterLLM`, `mcp_gateway.py:MCPGatewayClient`, `autogenbook/retrieval/tavily.py:search_web`

## Concurrency model

All pipelines run synchronously and sequentially; there are no explicit threads or async tasks in the core loops. (`autogenbook/pipelines/*`, `book_builder.py:generate_contents`)

Subprocesses are used for LaTeX compilation and for scientist experiments. (`book_builder.py:compile_pdf`, `autogenbook/pipelines/scientist_pipeline.py:_run_experiment`)

## State and persistence

- Run context tracks `run_id`, output paths, and is written to `run_meta.json`. (`autogenbook/state.py:RunContext`, `autogenbook/llm_usage.py:write_run_meta`)
- Book/paper structure graphs are stored as JSON for resume. (`autogenbook/graph/doc_graph.py:save_graph_json`)
- Section files are written under `out_dir/sections/`. (`book_builder.py:generate_contents`, `autogenbook/pipelines/paper_pipeline.py:run_paper`)

## Error handling

Pipelines return non-zero exit codes for missing inputs or audit failures and propagate exceptions for unexpected errors. (`autogenbook/pipelines/book_pipeline.py:run_book`, `autogenbook/pipelines/paper_pipeline.py:run_paper`, `autogenbook/pipelines/proposal_pipeline.py:run_proposal`)

## Web service layer (`api/`)

The CLI described above is also wrapped by a separate FastAPI service (`api/core`, `api/domain`, `api/application`, `api/infrastructure`, `api/presentation`, `api/worker`) plus a React/TanStack frontend (`app/`), run together via Docker Compose. The worker invokes the same CLI (`main.py`) as a subprocess per generation run rather than importing pipeline code directly, so this layer adds a service boundary around the CLI without changing the architecture above it. This is a distinct architecture from — and not covered further by — this document; see `docs/WEB_API_REFERENCE.md` for the HTTP API/worker design and `docs/OPERATIONS.md` for the Compose service topology.

One exception to "the CLI as a subprocess": the Studio copilot (issue #182) calls the new engine in-process from the API (`api/application/revisions.py` -> `engine.revise`, one shared `ReviseClientPool`; jobs are asyncio tasks with their state, heartbeat and progress events in the database so any replica can stream or cancel them). The margin cards beside a section (`node_comments`: comments, reviewer issues imported from `section_reviews/`, copilot suggestions) are kept attached to the text by one re-anchoring function (`api/application/reanchor.py`, built on `engine/util/anchors.py`) that every writer of a node's content calls in its transaction.

## Extension points

- Add a new mode by creating a pipeline module, registering it in the orchestrator, and adding CLI flags. (`autogenbook/orchestrator.py:run`, `main.py:parse_args`)
- Add or edit prompt packs by editing files under `prompts/<mode>` and loader maps. (`autogenbook/prompts/*_loader.py`, `autogenbook/smoke_prompts.py`)
- Add new schemas for agent outputs under `autogenbook/schemas` and wire them into agents. (`autogenbook/agents/base.py:BaseAgent`, `autogenbook/schemas/*`)

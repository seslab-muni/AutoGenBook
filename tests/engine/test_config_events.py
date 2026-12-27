"""RunConfig precedence and EventSink formatting (#151)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from api.infrastructure.cli.stdout_parser import parse_line
from engine.cli import build_parser
from engine.config import RunConfig
from engine.errors import ConfigError
from engine.events import CompositeSink, JsonlSink, MemorySink, StreamSink, format_line


def _cfg(argv: list[str], env: dict[str, str]) -> RunConfig:
    return RunConfig.from_args(build_parser().parse_args(argv), env)


def test_llm_env_precedence(tmp_path: Path) -> None:
    base = ["-i", "x.txt", "-o", str(tmp_path / "out")]
    cfg = _cfg(base, {})
    assert cfg.llm.base_url == "https://openrouter.ai/api/v1"
    assert cfg.llm.model == "openai/gpt-5-mini" and cfg.llm.mini_model == "openai/gpt-5-mini"
    assert cfg.llm.api_key is None and cfg.concurrency == 4 and cfg.llm.timeout_s == 300

    env = {
        "OPENROUTER_BASE_URL": "https://or.example/v1",
        "AUTOGENBOOK_LLM_BASE_URL": "https://llm.ai.e-infra.cz/v1/",
        "AUTOGENBOOK_LLM_API_KEY": "einfra",
        "AUTOGENBOOK_LLM_MODEL": "glm-5.3",
        "AUTOGENBOOK_LLM_MINI_MODEL": "deepseek-v4.1-flash",
        "AUTOGENBOOK_CONCURRENCY": "8",
        "OPENROUTER_REQUEST_TIMEOUT_S": "120",
        "OPENROUTER_MAX_RETRIES": "5",
    }
    cfg = _cfg(base, env)
    assert cfg.llm.base_url == "https://llm.ai.e-infra.cz/v1/"
    assert cfg.llm.api_key == "einfra"
    assert (cfg.llm.model, cfg.llm.mini_model) == ("glm-5.3", "deepseek-v4.1-flash")
    assert cfg.llm.resolve("main") == "glm-5.3" and cfg.llm.resolve("mini") == "deepseek-v4.1-flash"
    assert cfg.concurrency == 8 and cfg.llm.timeout_s == 120 and cfg.llm.max_retries == 5
    # Embedding/rerank endpoints default to the LLM endpoint and key.
    assert cfg.retrieval.embed_base_url == cfg.llm.base_url and cfg.retrieval.embed_api_key == "einfra"
    assert cfg.retrieval.embed_model == "qwen3-embedding-4b" and cfg.retrieval.rerank_model == "qwen3-reranker-4b"

    # OPENROUTER_API_KEY wins over AUTOGENBOOK_LLM_API_KEY (the API's own precedence).
    assert _cfg(base, {**env, "OPENROUTER_API_KEY": "or"}).llm.api_key == "or"
    # --llm-base-url beats the environment; --concurrency beats AUTOGENBOOK_CONCURRENCY.
    cfg = _cfg(base + ["--llm-base-url", "http://localhost:1234/v1", "--concurrency", "2"], env)
    assert cfg.llm.base_url == "http://localhost:1234/v1" and cfg.concurrency == 2
    # Force-mini routes every role to the mini model.
    forced = _cfg(base, {**env, "AUTOGENBOOK_FORCE_MINI_MODEL": "1"})
    assert forced.llm.resolve("main") == "deepseek-v4.1-flash"


def test_paths_and_output_toggles(tmp_path: Path) -> None:
    out = tmp_path / "out"
    cfg = _cfg(["-i", "x.txt", "-o", str(out), "-j", "book_structure.json", "--use-json"], {})
    assert cfg.json_path == out.resolve() / "book_structure.json"  # -j relative to -o
    assert (cfg.md_output, cfg.tex_output, cfg.pdf_output) == (True, False, False)
    cfg = _cfg(["-i", "x.txt", "-o", str(out), "--export-tex", "--no-pdf"], {})
    assert (cfg.tex_output, cfg.pdf_output) == (True, False)
    cfg = _cfg(["-i", "x.txt", "-o", str(out), "--export-tex"], {})
    assert (cfg.tex_output, cfg.pdf_output) == (True, True)
    cfg = _cfg(["-i", "x.txt", "-o", str(out), "--no-tex", "--no-pdf"], {})
    assert (cfg.tex_output, cfg.pdf_output) == (False, False)
    assert not cfg.docx_output and cfg.docx_reference is None
    cfg = _cfg(["-i", "x.txt", "-o", str(out), "--export-docx", "--no-tex", "--no-pdf"], {})
    assert (cfg.docx_output, cfg.tex_output, cfg.pdf_output) == (True, False, False)
    reference = tmp_path / "department.docx"
    reference.write_bytes(b"PK")
    cfg = _cfg(["-i", "x.txt", "-o", str(out), "--export-docx"], {"AUTOGENBOOK_DOCX_REFERENCE": str(reference)})
    assert cfg.docx_reference == reference
    cfg = _cfg(["-i", "x.txt", "-o", str(out), "--audit-book", "--audit-book-mode", "strict"], {})
    assert cfg.audit_enabled and cfg.audit_mode == "strict"
    assert not _cfg(["-i", "x.txt", "-o", str(out), "--audit-book", "--audit-book-mode", "off"], {}).audit_enabled
    paper = _cfg(["--mode", "paper", "-o", str(out)], {})
    assert paper.input_path.name == "paper_input.txt" and paper.json_path.name == "paper_structure.json"
    assert paper.tex_output and paper.pdf_output


def test_invalid_env_values_are_config_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        _cfg(["-i", "x", "-o", str(tmp_path)], {"AUTOGENBOOK_CONCURRENCY": "many"})
    with pytest.raises(ConfigError):
        _cfg(["-i", "x", "-o", str(tmp_path), "--concurrency", "0"], {})
    with pytest.raises(ConfigError):
        _cfg(["-i", "x", "-o", str(tmp_path)], {"AUTOGENBOOK_RERANK": "magic"})
    missing = {"AUTOGENBOOK_DOCX_REFERENCE": str(tmp_path / "missing.docx")}
    with pytest.raises(ConfigError, match="AUTOGENBOOK_DOCX_REFERENCE"):
        _cfg(["-i", "x", "-o", str(tmp_path), "--export-docx"], missing)
    _cfg(["-i", "x", "-o", str(tmp_path)], missing)  # only checked when Word is asked for


def test_config_is_immutable_and_describe_hides_keys(tmp_path: Path) -> None:
    cfg = _cfg(["-i", "x", "-o", str(tmp_path)], {"AUTOGENBOOK_LLM_API_KEY": "secret"})
    with pytest.raises(Exception):
        cfg.concurrency = 9  # type: ignore[misc]
    assert "secret" not in json.dumps(cfg.describe(), default=str)


@pytest.mark.parametrize(
    "stage,prefix,api_stage",
    [
        ("kb", "[KB]", "kb"), ("json", "[JSON]", "json"), ("subdivide", "[SUBDIVIDE]", "subdivide"),
        ("generate", "[GEN]", "generate"), ("markdown", "[MD]", "markdown"), ("latex", "[LATEX]", "latex"),
        ("pdf", "[PDF]", "pdf"), ("docx", "[DOCX]", "docx"), ("resume", "[RESUME]", "resume"), ("info", "[INFO]", "info"),
        ("tokens", "[TOKENS]", "tokens"), ("cost", "[COST]", "cost"),
    ],
)
def test_every_stage_prints_its_contract_prefix(stage: str, prefix: str, api_stage: str) -> None:
    line = format_line(stage, "hello")
    assert line == f"{prefix} hello"
    assert parse_line(line) == (api_stage, "info", "hello")


def test_warnings_print_warn_and_messages_stay_single_line() -> None:
    assert format_line("generate", "boom", "warning") == "[WARN] boom"
    assert parse_line(format_line("generate", "boom", "warning"))[:2] == ("warning", "warning")
    assert format_line("kb", "a\nb\r\nc") == "[KB] a b  c"
    assert format_line("log", "plain") == "plain"


def test_stream_and_jsonl_sinks(tmp_path: Path) -> None:
    buffer = io.StringIO()
    memory = MemorySink()
    sink = CompositeSink(StreamSink(buffer), JsonlSink(tmp_path / "events.jsonl"), memory)
    sink.emit("generate", "Starting section 'A'", node_key="1-2", payload={"i": 1})
    sink.emit("generate", "hidden", level="debug")
    sink.close()
    assert buffer.getvalue() == "[GEN] Starting section 'A'\n"
    records = [json.loads(l) for l in (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert records[0]["stage"] == "generate" and records[0]["node_key"] == "1-2" and records[0]["payload"] == {"i": 1}
    assert set(records[0]) == {"ts", "stage", "level", "node_key", "message", "payload"}
    assert len(records) == 2 and records[1]["level"] == "debug"
    assert memory.lines() == ["[GEN] Starting section 'A'"]


def test_reasoning_effort_env(tmp_path: Path) -> None:
    base = ["-i", "x", "-o", str(tmp_path)]
    assert _cfg(base, {}).llm.reasoning_effort is None
    assert _cfg(base, {"AUTOGENBOOK_LLM_REASONING_EFFORT": " Low "}).llm.reasoning_effort == "low"
    with pytest.raises(ConfigError, match="AUTOGENBOOK_LLM_REASONING_EFFORT"):
        _cfg(base, {"AUTOGENBOOK_LLM_REASONING_EFFORT": "tiny"})


def test_reviewer_reasoning_effort_env(tmp_path: Path) -> None:
    base = ["-i", "x", "-o", str(tmp_path)]
    assert _cfg(base, {}).reviewer_reasoning_effort is None
    assert _cfg(base, {"AUTOGENBOOK_REVIEWER_REASONING_EFFORT": " LOW "}).reviewer_reasoning_effort == "low"
    with pytest.raises(ConfigError, match="AUTOGENBOOK_REVIEWER_REASONING_EFFORT"):
        _cfg(base, {"AUTOGENBOOK_REVIEWER_REASONING_EFFORT": "tiny"})


def test_writer_reasoning_effort_env(tmp_path: Path) -> None:
    base = ["-i", "x", "-o", str(tmp_path)]
    assert _cfg(base, {}).writer_reasoning_effort is None
    assert _cfg(base, {"AUTOGENBOOK_WRITER_REASONING_EFFORT": ""}).writer_reasoning_effort is None
    assert _cfg(base, {"AUTOGENBOOK_WRITER_REASONING_EFFORT": " Medium "}).writer_reasoning_effort == "medium"
    with pytest.raises(ConfigError, match="AUTOGENBOOK_WRITER_REASONING_EFFORT"):
        _cfg(base, {"AUTOGENBOOK_WRITER_REASONING_EFFORT": "tiny"})


def test_writer_token_cap_env(tmp_path: Path) -> None:
    base = ["-i", "x", "-o", str(tmp_path)]
    cfg = _cfg(base, {})
    assert (cfg.writer_token_cap_base, cfg.writer_token_cap_per_word, cfg.writer_length_fallback_effort) == (0, 6.0, "none")
    cfg = _cfg(base, {"AUTOGENBOOK_WRITER_TOKEN_CAP_BASE": "12000", "AUTOGENBOOK_WRITER_TOKEN_CAP_PER_WORD": "4.5",
                      "AUTOGENBOOK_WRITER_LENGTH_FALLBACK_EFFORT": "Minimal"})
    assert (cfg.writer_token_cap_base, cfg.writer_token_cap_per_word, cfg.writer_length_fallback_effort) == (12000, 4.5, "minimal")
    assert _cfg(base, {}).writer_whitespace_run == 0
    assert _cfg(base, {"AUTOGENBOOK_WRITER_WHITESPACE_RUN": "64"}).writer_whitespace_run == 64
    with pytest.raises(ConfigError, match="AUTOGENBOOK_WRITER_LENGTH_FALLBACK_EFFORT"):
        _cfg(base, {"AUTOGENBOOK_WRITER_LENGTH_FALLBACK_EFFORT": "tiny"})


def test_empty_concurrency_and_reasoning_effort_mean_default(tmp_path: Path) -> None:
    # docker-compose passes `AUTOGENBOOK_CONCURRENCY=${AUTOGENBOOK_CONCURRENCY:-}` etc., so an
    # unset deployment variable reaches the engine as an empty string, not as an absent one.
    base = ["-i", "x.txt", "-o", str(tmp_path / "out")]
    cfg = _cfg(base, {"AUTOGENBOOK_CONCURRENCY": "", "AUTOGENBOOK_LLM_REASONING_EFFORT": "  "})
    assert cfg.concurrency == 4
    assert cfg.llm.reasoning_effort is None


def test_body_headings_flag_and_env(tmp_path: Path) -> None:
    base = ["-i", "x", "-o", str(tmp_path)]
    assert _cfg(base, {}).body_headings is False
    assert _cfg(base + ["--body-headings"], {}).body_headings is True
    assert _cfg(base, {"AUTOGENBOOK_BODY_HEADINGS": "1"}).body_headings is True
    assert _cfg(base, {"AUTOGENBOOK_BODY_HEADINGS": "off"}).body_headings is False
    assert _cfg(base, {}).describe()["body_headings"] is False


def test_dedicated_retrieval_key_and_embed_concurrency(tmp_path: Path) -> None:
    base = ["-i", "x.txt", "-o", str(tmp_path / "out")]
    main = {"AUTOGENBOOK_LLM_API_KEY": "main-key", "AUTOGENBOOK_LLM_BASE_URL": "http://gw/v1"}
    r = _cfg(base, main).retrieval
    assert (r.embed_dedicated, r.rerank_dedicated, r.embed_concurrency) == (False, False, 8)
    r = _cfg(base, {**main, "AUTOGENBOOK_EMBED_API_KEY": "main-key"}).retrieval
    assert not r.embed_dedicated
    r = _cfg(base, {**main, "AUTOGENBOOK_EMBED_API_KEY": "other", "AUTOGENBOOK_RERANK_API_KEY": "other"}).retrieval
    assert r.embed_dedicated and r.rerank_dedicated
    r = _cfg(base, {**main, "AUTOGENBOOK_RERANK_BASE_URL": "http://other/v1"}).retrieval
    assert r.rerank_dedicated and not r.embed_dedicated
    assert _cfg(base, {"AUTOGENBOOK_EMBED_CONCURRENCY": "0"}).retrieval.embed_concurrency == 1
    assert _cfg(base, {"AUTOGENBOOK_EMBED_CONCURRENCY": "3"}).retrieval.embed_concurrency == 3
    with pytest.raises(ConfigError, match="AUTOGENBOOK_EMBED_CONCURRENCY"):
        _cfg(base, {"AUTOGENBOOK_EMBED_CONCURRENCY": "many"})
    described = json.dumps(_cfg(base, {**main, "AUTOGENBOOK_EMBED_API_KEY": "other"}).describe())
    assert "other" not in described and "embed_dedicated" in described


def test_dedicated_detection_normalises_the_base_url(tmp_path: Path) -> None:
    base = ["-i", "x.txt", "-o", str(tmp_path / "out")]
    main = {"AUTOGENBOOK_LLM_API_KEY": "main-key", "AUTOGENBOOK_LLM_BASE_URL": "https://gw.example/v1"}

    def embed(**extra: str):
        return _cfg(base, {**main, **extra}).retrieval

    assert not embed(AUTOGENBOOK_EMBED_BASE_URL="https://gw.example/v1/").embed_dedicated
    assert not embed(AUTOGENBOOK_EMBED_BASE_URL="HTTPS://GW.Example/v1").embed_dedicated
    assert not embed(AUTOGENBOOK_RERANK_BASE_URL="https://GW.example/v1//").rerank_dedicated
    r = embed(AUTOGENBOOK_EMBED_BASE_URL="https://other.example/v1")
    assert r.embed_dedicated and not r.embed_key_dedicated
    r = embed(AUTOGENBOOK_EMBED_API_KEY="other-key", AUTOGENBOOK_EMBED_BASE_URL="https://gw.example/v1/")
    assert r.embed_dedicated and r.embed_key_dedicated


def test_no_bib_lookup_flag_switches_lookups_off_and_describe_hides_the_contact(tmp_path: Path) -> None:
    base = ["-i", "x", "-o", str(tmp_path)]
    env = {"AUTOGENBOOK_BIB_CONTACT": "someone@example.org", "AUTOGENBOOK_OPENALEX_API_KEY": "oa-secret"}
    assert _cfg(base, env).bib.lookup is True
    cfg = _cfg([*base, "--no-bib-lookup"], env)
    assert cfg.bib.lookup is False and cfg.bib.contact == "someone@example.org"
    described = json.dumps(cfg.describe(), default=str)
    assert '"lookup": false' in described
    assert "someone@example.org" not in described and "oa-secret" not in described

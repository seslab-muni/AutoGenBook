"""`scripts/bench_review.py outcomes` (issue #398) on a hand-built run: a fast unit test, so it runs in
CI (the harness tests in `test_bench_scripts.py` are `bench`-marked)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_bench_review_outcomes_counts_exactly(tmp_path) -> None:
    """`outcomes` on a hand-built run: verdicts per round, the end state from the last review, the
    loop's tokens without the writer, failed attempts or consistency patches (whose time still
    counts), the targeted fallbacks from the version log, and the median of an even count."""
    bench = _load("bench_review")
    out = tmp_path / "out"
    (out / "section_revisions").mkdir(parents=True)
    (out / "section_reviews").mkdir()
    (out / bench.VERSIONS).mkdir(parents=True)
    issue = lambda outcome, severity="major", type_="grounding": {"outcome": outcome, "severity": severity, "type": type_}  # noqa: E731
    (out / "section_revisions" / "1.json").write_text(json.dumps({"rounds": [
        {"before": "a b c d", "after": "a x c d", "issues": [issue("fixed"), issue("open")], "new_issues": [], "kept": True},
        {"before": "a x c d", "after": "a x c d y", "issues": [issue("fixed"), issue("citation_removed")], "new_issues": [{}], "kept": False},
    ]}), encoding="utf-8")
    (out / "section_revisions" / "2.json").write_text(json.dumps({"rounds": [
        {"before": "p q", "after": "r s", "issues": [issue("open", "critical")], "new_issues": [], "kept": True},
    ]}), encoding="utf-8")
    (out / "section_reviews" / "1.json").write_text(json.dumps({"issues": [issue("x"), issue("x")]}), encoding="utf-8")
    (out / "section_reviews" / "1_revised.json").write_text(json.dumps({"issues": [issue("x", "minor"), issue("x", "major", "length")]}), encoding="utf-8")
    (out / "section_reviews" / "2.json").write_text(json.dumps({"issues": [issue("x", "critical", "grounding")]}), encoding="utf-8")
    (out / bench.VERSIONS / "1.json").write_text(json.dumps({"texts": {
        "draft": {"body": "a b c d"}, "round1": {"operations": {"applied": [{}]}}, "round2": {"operations": {"applied": [], "fallback": "full_rewrite"}},
    }}), encoding="utf-8")
    rows = [
        {"kind": "chat", "label": "book.writer", "status": "ok", "total_tokens": 1000, "latency_s": 60},
        {"kind": "chat", "label": "book.reviewer", "status": "ok", "total_tokens": 10, "latency_s": 30},
        {"kind": "chat", "label": "book.reviser", "status": "RateLimitError", "total_tokens": 0, "latency_s": 30},
        {"kind": "chat", "label": "book.reviser", "status": "ok", "total_tokens": 20, "latency_s": 30},
        {"kind": "chat", "label": "book.verifier", "status": "ok", "total_tokens": 30, "latency_s": 30},
        {"kind": "chat", "label": "book.consistency", "status": "ok", "total_tokens": 500, "latency_s": 30},
        {"kind": "chat", "label": "book.reviser", "status": "ok", "total_tokens": 40, "latency_s": 30},
    ]
    (out / "llm_usage.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    (out / "run_meta.json").write_text(json.dumps({"stats": {"citation_support": {"flagged": 1, "uncited": 2}}}), encoding="utf-8")

    r = bench.run_outcomes(out)
    assert r["issue_verdicts"] == 5 and r["outcomes"] == {"fixed": 2, "open": 2, "citation_removed": 1}
    assert r["fixed_share"] == 0.4
    assert r["fixed_share_by_round"] == {"1": {"fixed": 1, "of": 3, "share": 0.333}, "2": {"fixed": 1, "of": 2, "share": 0.5}}
    assert r["open_serious_verdicts"] == 2 and r["new_issues"] == 1
    assert r["open_serious_at_end"] == 2 and r["open_serious_at_end_by_type"] == {"length": 1, "grounding": 1}
    assert (r["flagged_citations"], r["uncited_claims"]) == (1, 2)
    assert (r["rounds"], r["rounds_kept"]) == (3, 2)
    assert r["targeted_fallbacks"] == {"applied": 1, "full_rewrite": 1}
    assert r["consistency_patches"] == 1
    assert r["loop_tokens"] == 60 and r["loop_tokens_per_round"] == 20
    assert r["loop_request_minutes"] == 2.0  # every loop attempt's time, the failed one included; the patch not
    assert r["hunks_per_round_median"] == 1.0  # (1 + 1) / 2
    assert r["words_touched_median"] == pytest.approx((0.25 + 1.0) / 2, abs=1e-3)
    assert "full_rewrite 1" in bench.render_outcomes([r])

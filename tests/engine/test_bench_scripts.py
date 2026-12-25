"""The benchmark harness runs end to end without any key (issue #150)."""

from __future__ import annotations

import importlib.util
import json
from collections import Counter
import sys
from pathlib import Path

import pytest

# Benchmark harness checks: deselected by default, run locally with `pytest tests/engine --bench`
# (see conftest.py). Not part of CI.
pytestmark = pytest.mark.bench

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_bench_engines_against_the_api_fake_cli(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_CLI_STEP_SLEEP_S", "0")
    bench = _load("bench_engines")
    out = tmp_path / "bench"
    code = bench.main(["--engine", "fake", "--input", "input/bench/cs_book", "--out", str(out)])
    assert code == 0
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    [run] = report["runs"]
    assert run["exit_code"] == 0
    assert run["quality"]["sections_present"] == run["quality"]["leaves"] == 2
    assert run["quality"]["citation_resolution_rate"] == 1.0
    assert (out / "report.md").read_text(encoding="utf-8").startswith("# Engine benchmark")


def test_quality_metrics_units(tmp_path) -> None:
    bench = _load("bench_engines")
    assert bench.effective_lines("a\n\n" + "x" * 181) == 1 + 3
    assert bench.wilson(0.5, 0) == (0.0, 1.0)
    lo, hi = bench.wilson(0.5, 40)
    assert lo < 0.5 < hi


def test_quality_metrics_language_findings(tmp_path) -> None:
    bench = _load("bench_engines")
    out = tmp_path / "out"
    (out / "sections").mkdir(parents=True)
    graph = {"graph": {"language": "cs"}, "nodes": {"book": {"title": "B"}, "1": {"title": "S", "n_pages": 1}}, "edges": [["book", "1"]]}
    (out / "structure_graph.json").write_text(json.dumps(graph), encoding="utf-8")
    (out / "sections" / "1.md").write_text('Jde k kořenům a "citace" - konec. ' + "slovo " * 94, encoding="utf-8")
    assert bench.quality_metrics(out)["language_findings_per_1k_words"] == 30.0


def test_bench_retrieval_old_baseline_on_one_kb(tmp_path) -> None:
    bench = _load("bench_retrieval")
    code = bench.main(["--retriever", "old", "--kb", "input/bench/en_book", "--out", str(tmp_path)])
    assert code == 0
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    rows = report["results"]
    assert report["errors"] == [] and {r["set_name"] for r in rows} == {"en", "cs"}
    assert all(0.0 <= r["recall"] <= 1.0 and r["n"] >= 30 for r in rows)


def test_relevance_normalisation() -> None:
    bench = _load("bench_retrieval")
    assert bench.is_relevant("the von Neumann archi-\ntecture was", "von neumann architecture")
    assert bench.is_relevant("Příliš ŽLUŤOUČKÝ kůň", "prilis zlutoucky")
    assert not bench.is_relevant("abc", "abd")


def test_bench_engines_paper_mode_argv(tmp_path) -> None:
    bench = _load("bench_engines")
    spec = bench.prepare_work_dir(REPO_ROOT / "input" / "bench" / "en_paper", tmp_path / "w")
    assert spec["mode"] == "paper" and (tmp_path / "w" / "paper_input.txt").is_file()
    book = ["py", "run_engine.py", "--mode", "book", "-i", str(tmp_path / "w" / "book_input.txt"), "-o", "out", "--use-txt", "--export-tex"]
    argv = bench._mode_argv(book, spec, tmp_path / "w", "latex")
    assert argv[2:6] == ["--mode", "paper", "-i", str(tmp_path / "w" / "paper_input.txt")]
    assert "--export-tex" not in argv and argv[-1] == "--no-pdf"
    assert bench._mode_argv(book, spec, tmp_path / "w", "markdown")[-2:] == ["--no-tex", "--no-pdf"]


def test_bench_engines_presentation_mode_argv(tmp_path) -> None:
    bench = _load("bench_engines")
    spec = bench.prepare_work_dir(REPO_ROOT / "input" / "bench" / "en_presentation", tmp_path / "w")
    book = ["py", "run_engine.py", "--mode", "book", "-i", str(tmp_path / "w" / "book_input.txt"), "-o", "out", "--use-txt", "--no-tex", "--no-pdf"]
    argv = bench._mode_argv(book, spec, tmp_path / "w", "markdown")
    assert argv[2:6] == ["--mode", "presentation", "-i", str(tmp_path / "w" / "presentation_input.txt")]
    assert argv[-1] == "--presentation-pptx" and "--no-pdf" not in argv
    assert bench._mode_argv(book, spec, tmp_path / "w", "pdf")[-2:] == ["--presentation-pptx", "--presentation-tex"]


def test_judge_model_precedence() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("bench_engines_judge", REPO_ROOT / "scripts" / "bench_engines.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    env = {"AUTOGENBOOK_JUDGE_MODEL": "kimi-k3", "AUTOGENBOOK_LLM_MINI_MODEL": "mini", "AUTOGENBOOK_LLM_MODEL": "main"}
    assert module.resolve_judge_model("flag-model", env) == "flag-model"
    assert module.resolve_judge_model(None, env) == "kimi-k3"
    assert module.resolve_judge_model(None, {**env, "AUTOGENBOOK_JUDGE_MODEL": " "}) == "mini"
    assert module.resolve_judge_model(None, {"AUTOGENBOOK_LLM_MODEL": "main"}) == "main"
    assert module.resolve_judge_model(None, {}) == "openai/gpt-5-mini"


def test_bench_polish_harness_against_the_fake_llm(tmp_path) -> None:
    bench = _load("bench_polish")
    assert bench.main(["--models", "fake", "--fake-llm", "--judge", "fake", "--only", "cs_ml", "cs_os", "--out", str(tmp_path)]) == 0
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    row = report["results"][0]
    assert row["sections"] == 2 and row["gold"] == 24 and row["typography_per_1k_after"] == 0.0
    assert row["gold_recall"] > 0  # the typography gold in cs_os is caught deterministically
    assert "| fake |" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_model_sweep_helpers(tmp_path) -> None:
    bench = _load("bench_engines")
    assert bench.parse_models("a, b@default ,c@low") == [("a", None), ("b", ""), ("c", "low")]
    assert bench.pick_judge("kimi,glm", {"kimi", "x"}) == "glm"
    assert bench.pick_judge("kimi", {"kimi"}) == "kimi"  # nothing else on offer: the only one
    assert bench.reuse_run(tmp_path) is None
    failed = bench.RunRecord("new", "m@low", str(tmp_path), 1, 3.0, model="m")
    (tmp_path / bench.RUN_RECORD).write_text(json.dumps(failed.__dict__), encoding="utf-8")
    assert bench.reuse_run(tmp_path) is None  # a failed run is run again


def test_bench_review_replay_judge_and_cost(tmp_path) -> None:
    """The review-loop harness on fake runs: the version log a run keeps, a
    replay from its drafts (no draft is written again), pairwise judgements
    with win/tie counts, and the cost table."""
    sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
    from fake_llm import FakeLLM
    from helpers import api_run, make_work_dir

    bench = _load("bench_review")
    base = make_work_dir(tmp_path, name="base")
    assert api_run(base, FakeLLM(), outline="generate").exit_code == 0
    replay = make_work_dir(tmp_path, name="replay", with_kb=True)
    assert bench.main(["replay", "--from", str(base / "out"), "--to", str(replay / "out"), "--input", str(replay / "book_input.txt")]) == 0
    fake = FakeLLM()
    run = api_run(replay, fake, outline="generate", resume=True)
    assert run.exit_code == 0, run.text
    assert not fake.chat_calls("SectionDraft") and fake.chat_calls("SectionReview")

    out = tmp_path / "report"
    pairs = [f"round1=base:draft,base:round1".replace("base", str(base / "out")),
             f"replay=a:last,b:last".replace("a:", f"{base / 'out'}:").replace("b:", f"{replay / 'out'}:")]
    assert bench.main(["judge", "--fake-llm", "--out", str(out), "--pair", *pairs]) == 0
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    first, second = report["pairs"]
    assert 0 < first["n"] < 12 and first["judge_calls"] == first["n"]  # only revised leaves have a round 1
    assert second["n"] == second["same_draft"] == 12  # the replay started from the base run's drafts
    for pair in report["pairs"]:
        for c in pair["criteria"].values():
            assert c["a_wins"] + c["b_wins"] + c["ties"] == pair["n"]
    assert (out / "report.md").read_text(encoding="utf-8").startswith("# Review-loop benchmark")

    assert bench.main(["cost", str(base / "out")]) == 0
    cost = bench.run_cost(base / "out")
    assert cost["roles"]["book.reviewer"]["requests"] >= 12 and sum(cost["revision_rounds"].values()) == 12
    assert bench.sign_test(8, 2) == pytest.approx(0.109375) and bench.sign_test(0, 0) == 1.0


def test_bench_review_maps_the_blind_order_back_to_a_and_b() -> None:
    """The judge always prefers "Text 1" and finds 3 unsupported claims in it:
    unflipped that is A, flipped (B shown first) it is B."""
    import asyncio

    bench = _load("bench_review")

    class Judge:
        async def structured(self, messages, output, **_kw):
            assert "Text 1:" in messages[1]["content"]
            return output(unsupported_1=3, unsupported_2=0, grounding="Text 1", coverage="1", structure="tie",
                          redundancy="2", language=" TIE ", overall="1", reason="r")

    leaf = bench.Leaf("1", "T", "S", 100, "en", {"draft": "old text", "round1": "new text"}, {}, {"draft": "[a] x", "round1": "[b] y"})
    plain = asyncio.run(bench.judge_leaf(Judge(), "m", None, leaf, leaf, "draft", "round1", False))
    flipped = asyncio.run(bench.judge_leaf(Judge(), "m", None, leaf, leaf, "draft", "round1", True))
    assert plain.verdict == {"grounding": "A", "coverage": "A", "structure": "tie", "redundancy": "B", "language": "tie", "overall": "A"}
    assert flipped.verdict == {"grounding": "B", "coverage": "B", "structure": "tie", "redundancy": "A", "language": "tie", "overall": "B"}
    assert (plain.unsupported_a, plain.unsupported_b) == (3, 0) and (flipped.unsupported_a, flipped.unsupported_b) == (0, 3)
    with pytest.raises(ValueError):  # an answer the judge did not mean is asked again, not counted as a tie
        bench.PairVerdict(unsupported_1=0, unsupported_2=0, grounding="A", coverage="1", structure="1", redundancy="1", language="1", overall="1")
    # Both texts' excerpts reach the judge, alternating, so a cut favours neither side.
    assert bench._union_context("[a] x\n\n[c] z", "[b] y") == "[a] x\n\n[b] y\n\n[c] z"


def test_bench_book_search_end_to_end_with_the_fake_llm(tmp_path) -> None:
    bench = _load("bench_book_search")
    fixture = REPO_ROOT / "tests" / "engine" / "fixtures" / "book_search"
    code = bench.main([
        "--fake-llm", "--book", f"en={fixture / 'book.md'}", "--questions", f"en={fixture / 'questions.json'}",
        "--dims", "8", "--floors", "0.3", "--out", str(tmp_path),
    ])
    assert code == 0
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["books"]["en"]["sections"] == 3  # the References chapter is dropped
    variants = {row["variant"] for row in report["rows"]}
    assert variants == {
        "lexical", "lexical-plain", "dense", "hybrid", "hybrid-w05", "hybrid-exact", "hybrid-exact fp16",
        "hybrid-exact (default)", "hybrid-exact-rerank",
    }
    reranked = next(row for row in report["rows"] if row["variant"] == "hybrid-exact-rerank")
    assert reranked["floor"] == bench.MIN_SIMILARITY and reranked["unanswered_with_hits"] is not None
    floored = next(row for row in report["rows"] if row["floor"] == 0.3)
    assert 0.0 <= floored["unanswered_with_hits"] <= 1.0
    assert all(0.0 <= row["recall"]["5"] <= 1.0 and row["n"] == 4 for row in report["rows"])
    assert (tmp_path / "report.md").read_text(encoding="utf-8").startswith("# Book-search benchmark")


def test_bench_citation_support_sample_score_and_report(tmp_path) -> None:
    """The citation-support harness on a fake run: every cited pair with the
    excerpt its key names, the fake judge's scores, and the report against
    hand labels."""
    sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
    from fake_llm import FakeLLM
    from helpers import api_run, make_work_dir

    bench = _load("bench_citation_support")
    work = make_work_dir(tmp_path)
    assert api_run(work, FakeLLM(), outline="generate").exit_code == 0
    items_path, scores_path, labels_path = tmp_path / "items.jsonl", tmp_path / "judge.jsonl", tmp_path / "labels.jsonl"
    assert bench.main(["sample", str(work / "out"), "--kb", str(work / "kb"), "--out", str(items_path)]) == 0
    items = bench.read_jsonl(items_path)
    assert items and all(i["excerpt"] and i["sentence"] and i["origin"] in {"shown", "kb"} for i in items)
    assert bench.main(["sample", str(work / "out"), "--n", "3", "--out", str(tmp_path / "three.jsonl")]) == 0
    assert len(bench.read_jsonl(tmp_path / "three.jsonl")) == 3
    assert "# Section" in bench.grouped_sheet(items) and "SENTENCE:" in bench.sheet(items, 300)

    assert bench.main(["score", str(items_path), "--method", "judge", "--fake-llm", "--out", str(scores_path)]) == 0
    cost, *rows = bench.read_jsonl(scores_path)
    assert cost["requests"] == cost["sections"] and len(rows) == len(items)
    labels = [{"id": item["id"], "label": "supports" if n % 2 else "unrelated"} for n, item in enumerate(items)]
    bench.write_jsonl(labels_path, labels)
    assert bench.main(["report", str(items_path), "--labels", str(labels_path), "--scores", str(scores_path)]) == 0
    text = bench.report(items, {r["id"]: r["label"] for r in labels}, [scores_path])
    assert "| unrelated |" in text and "| 0.25 |" in text

    labels = {"a": "supports", "b": "related", "c": "unrelated", "d": "neighbour"}
    table = bench.threshold_table(labels, {"a": 1.0, "b": 0.0, "c": None}, [0.25, 0.0])
    # A pair the detector gave no score (c) or that is missing from its file (d) is not flagged: a miss.
    assert table[0]["flagged"] == 1 and table[0]["precision"] == 1.0 and table[0]["recall"] == round(1 / 3, 3)
    assert table[1]["flagged"] == 0 and table[1]["precision"] is None  # nothing flagged: no precision


def test_bench_citation_support_set_agreement_and_regression(tmp_path) -> None:
    """Issue #371: runs tagged and pooled, a sample per language, a CSV sheet a person can fill in,
    the agreement of two labellings, per-language metrics with intervals, and the regression mode
    that fails loudly when the judge's numbers fall below their recorded interval."""
    sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
    from fake_llm import FakeLLM
    from helpers import api_run, make_work_dir

    bench = _load("bench_citation_support")
    pools = []
    for tag, lang in (("a", "en"), ("b", "cs")):
        work = make_work_dir(tmp_path / tag)
        assert api_run(work, FakeLLM(), outline="generate").exit_code == 0
        path = tmp_path / f"{tag}.jsonl"
        assert bench.main(["sample", str(work / "out"), "--kb", str(work / "kb"), "--tag", tag, "--lang", lang, "--out", str(path)]) == 0
        pools.append(str(path))
    rows = bench.read_jsonl(Path(pools[0]))
    assert all(r["id"].startswith("a-") and r["section"].startswith("a/") and r["lang"] == "en" for r in rows)
    assert any(r["page"] for r in rows)  # the whole cited page, for the page-context judge
    items_path = tmp_path / "set.jsonl"
    assert bench.main(["pick", *pools, "--per-lang", "4", "--out", str(items_path)]) == 0
    items = bench.read_jsonl(items_path)
    assert Counter(i["lang"] for i in items) == {"en": 4, "cs": 4}

    # A person's sheet: a CSV with an empty label column, read back as labels.
    sheet = tmp_path / "sheet.csv"
    assert bench.main(["sheet", str(items_path), "--csv", str(sheet)]) == 0
    import csv
    with sheet.open(encoding="utf-8", newline="") as handle:
        filled = list(csv.DictReader(handle))
    assert filled and all(row["label"] == "" for row in filled)
    for n, row in enumerate(filled):
        row["label"] = "supports" if n % 3 else "inference"
    with sheet.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(filled[0]))
        writer.writeheader()
        writer.writerows(filled)
    human = bench.read_labels(sheet)
    first = tmp_path / "first.jsonl"
    bench.write_jsonl(first, [{"id": i, "label": label} for i, label in human.items()])
    text = bench.agreement(items, bench.read_labels(first), human)
    assert "| all | 8 | 8 | 1.0 |" in text

    assert bench.kappa(["a", "b", "a", "b"], ["a", "b", "b", "b"]) == 0.5
    assert bench.wilson(0, 0) is None and bench.wilson(9, 10) == (0.596, 0.982)

    # Record the fake judge's numbers, then the same judge passes and a worse one fails, loudly.
    expect = tmp_path / "expected.json"
    args = ["regress", str(items_path), "--labels", str(first), "--expect", str(expect), "--fake-llm"]
    assert bench.main([*args, "--record"]) == 0
    assert bench.main(args) == 0
    data = json.loads(expect.read_text(encoding="utf-8"))
    data["metrics"]["all"]["recall_ci"] = [1.01, 1.0]  # nothing can reach it: a regression
    expect.write_text(json.dumps(data), encoding="utf-8")
    assert bench.main(args) == 1

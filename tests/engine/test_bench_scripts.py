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


def _book_run(root: Path, sections: list[tuple[str, str, str]]):
    """A finished run directory with leaf `sections` (key, title, text) under `book`."""
    out = root / "out"
    (out / "sections").mkdir(parents=True)
    nodes = {"book": {"title": "B"}, **{key: {"title": title, "summary": f"About {title}."} for key, title, _t in sections}}
    graph = {"graph": {"target_readers": "students"}, "nodes": nodes, "edges": [["book", key] for key, _ti, _t in sections]}
    (out / "structure_graph.json").write_text(json.dumps(graph), encoding="utf-8")
    for key, _title, text in sections:
        (out / "sections" / f"{key}.md").write_text(text, encoding="utf-8")
    return root


def test_judge_pairs_sections_by_topic_never_by_position() -> None:
    """Issue #462: two outlines generated from a TXT spec differ; a section is paired only with
    one of the same topic (the same key and title, the same title, or titles sharing two content
    words), one to one, and what has no counterpart is reported, not paired by position."""
    bench = _load("bench_engines")

    def s(key: str, title: str) -> dict:
        return {"key": key, "title": title, "text": title, "pos": 0.0}

    same = [s("1-1", "Co je AI?"), s("1-2", "Etické principy")]
    pairs, info = bench._pair_sections(same, [s("1-1", "Co je AI?"), s("1-2", "Etické principy")])
    assert [(a["key"], b["key"]) for a, b in pairs] == [("1-1", "1-1"), ("1-2", "1-2")]
    assert info["paired_by"] == {"key": 2, "title": 0, "words": 0} and not info["unmatched_a"] and not info["unmatched_b"]

    old = [s("1-1", "Pascal's Adding Machine and Automatic Carrying"), s("1-2", "Punched Cards as a Sequence of Instructions"),
           s("2-1", "Finite Differences and Repeated Addition"), s("2-2", "Leibniz's Stepped Drum and Repeated Addition"),
           s("3-1", "Summary")]
    new = [s("1-1-1", "Pascal’s Adding Machine and the Problem of Carrying"), s("1-1-2", "The Mechanics of the Jacquard Loom"),
           s("1-2-1", "Leibniz’s Stepped Drum and the Principle of Finite Differences"), s("2-1", "Mechanising Finite Differences"),
           s("3", "summary")]
    pairs, info = bench._pair_sections(old, new)
    assert [(a["key"], b["key"]) for a, b in pairs] == [("1-1", "1-1-1"), ("2-1", "2-1"), ("2-2", "1-2-1"), ("3-1", "3")]
    assert info["paired_by"] == {"key": 0, "title": 1, "words": 3}
    assert info["unmatched_a"] == ["Punched Cards as a Sequence of Instructions"]
    assert info["unmatched_b"] == ["The Mechanics of the Jacquard Loom"]
    assert info["by"] == ["words", "words", "words", "title"]
    # Nothing in common: no pairs at all, never a positional guess.
    pairs, info = bench._pair_sections([s("1", "Plate tectonics")], [s("1-1", "Karel IV.")])
    assert pairs == [] and info["unmatched_a"] == ["Plate tectonics"] and info["unmatched_b"] == ["Karel IV."]
    assert bench._pair_sections([], [s("1", "A")])[0] == [] and bench._pair_sections([s("1", "A")], [])[0] == []
    # A title that repeats (a "Summary" per chapter) or is empty is no topic: those are left unmatched.
    pairs, info = bench._pair_sections([s("1-3", "Summary"), s("2-3", "Summary"), s("3-1", "")],
                                       [s("2-4", "Summary"), s("3-4", "Summary"), s("4-1", "")])
    assert pairs == [] and len(info["unmatched_a"]) == 3
    pairs, _info = bench._pair_sections([s("1-3", "Review Questions"), s("2-3", "Review Questions")],
                                        [s("2-4", "Review Questions"), s("3-4", "Review Questions")])
    assert pairs == []
    # Function words do not make a shared topic.
    pairs, _info = bench._pair_sections([s("1", "Learning from Data with Python")], [s("2", "Escaping from Prison with a Spoon")])
    assert pairs == []


def test_judge_reads_whole_sections_and_reports_pairing(tmp_path, monkeypatch) -> None:
    """Issue #462: the judge reads each section whole (the December judge cut at 12,000
    characters); only past `max_chars` is a text cut, and the judgement counts it."""
    bench = _load("bench_engines")
    long_old, long_new = "Stará verze. " * 1500, "Nová verze. " * 1600  # ~19,500 and ~19,200 characters
    old_dir = _book_run(tmp_path / "old", [("1-1", "Co je AI?", long_old), ("1-2", "Etické principy", "krátký text")])
    new_dir = _book_run(tmp_path / "new", [("1-1", "Co je AI?", long_new), ("2-9", "Úplně jiné téma", "jiný text")])
    prompts: list[str] = []

    class Client:
        class chat:
            class completions:
                @staticmethod
                def create(*, model, messages, response_format):
                    prompts.append(messages[0]["content"])
                    content = json.dumps({"winner": "A", **{c: "A" for c in bench.CRITERIA}})
                    return type("R", (), {"choices": [type("C", (), {"message": type("M", (), {"content": content})()})()]})()

    monkeypatch.setattr(bench, "_judge_client", lambda: Client())
    old = bench.RunRecord(engine="old", label="old", work_dir=str(old_dir), exit_code=0, wall_s=1.0)
    new = bench.RunRecord(engine="new", label="new", work_dir=str(new_dir), exit_code=0, wall_s=1.0)
    result = bench.judge(old, new, samples=12, model="judge-model")
    assert result["pairs"] == 1 and result["judgements"] == 2 and result["texts_cut"] == 0
    assert all(long_old.strip() in p and long_new.strip() in p for p in prompts)
    assert result["unmatched_old"] == ["Etické principy"] and result["unmatched_new"] == ["Úplně jiné téma"]
    report = bench.render_report([old, new], [result], [])
    assert "without a counterpart, not judged: Etické principy" in report and "by key and title 1" in report

    assert result["sampled"] == [{"old_key": "1-1", "new_key": "1-1", "by": "key"}]
    assert "only 1 pair(s) of the 12 asked for" in report

    prompts.clear()
    result = bench.judge(old, new, samples=12, model="judge-model", max_chars=5000)
    assert result["texts_cut"] == 2 and all(long_old.strip() not in p for p in prompts)
    assert "2 text(s) longer than 5000 characters, cut there" in bench.render_report([old, new], [result], [])

    # The language audit reads whole sections too, and counts only the cut texts it audited.
    class AuditClient:
        class chat:
            class completions:
                @staticmethod
                def create(*, model, messages, response_format):
                    prompts.append(messages[0]["content"])
                    content = json.dumps({"errors": [], "naturalness": 4})
                    return type("R", (), {"choices": [type("C", (), {"message": type("M", (), {"content": content})()})()]})()

    monkeypatch.setattr(bench, "_judge_client", lambda: AuditClient())
    prompts.clear()
    audit = bench.language_audit(old, samples=12, model="judge-model", language="Czech")
    assert audit["sections"] == 2 and audit["texts_cut"] == 0 and any(long_old.strip() in p for p in prompts)
    audit = bench.language_audit(old, samples=12, model="judge-model", language="Czech", max_chars=5000)
    assert audit["texts_cut"] == 1
    assert "1 audited section(s) were cut" in bench.render_report([old], [], [], [audit])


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

    assert bench.main(["outcomes", str(base / "out"), str(replay / "out")]) == 0
    outcome = bench.run_outcomes(base / "out")
    assert outcome["issue_verdicts"] == sum(outcome["outcomes"].values()) > 0
    assert outcome["loop_tokens"] > 0 and outcome["rounds"] >= outcome["rounds_kept"] > 0
    assert outcome["hunks_per_round_median"] is not None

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
    assert bench.wilson(0, 0) is None and bench.wilson(9, 10) == (0.595844, 0.982124)

    # Record the fake judge's verdicts; the same judge passes.
    expect = tmp_path / "expected.json"
    args = ["regress", str(items_path), "--labels", str(first), "--expect", str(expect), "--fake-llm"]
    assert bench.main([*args, "--record"]) == 0
    assert bench.main(args) == 0
    assert set(json.loads(expect.read_text(encoding="utf-8"))["verdicts"]) == {i["id"] for i in items}

    # The draft of each section (the version log), before the review loop touched it.
    drafts = tmp_path / "drafts.jsonl"
    work = make_work_dir(tmp_path / "d")
    assert api_run(work, FakeLLM(), outline="generate").exit_code == 0
    assert bench.main(["sample", str(work / "out"), "--kb", str(work / "kb"), "--text", "draft", "--out", str(drafts)]) == 0
    draft_items = bench.read_jsonl(drafts)
    assert draft_items and all(i["excerpt"] for i in draft_items)
    assert len(bench.pick([*draft_items, *draft_items], 100, 1)) == len(draft_items)  # a pool passed twice counts once


def test_bench_citation_support_regression_and_metrics_units() -> None:
    """The paired regression check against recorded verdicts, the per-label metrics, McNemar and the
    whole cited page of a source-level key (issue #371)."""
    bench = _load("bench_citation_support")
    items = [{"id": f"{lang}{n}", "lang": lang, "section": f"{lang}/{n // 3}"} for lang in ("cs", "en") for n in range(6)]
    labels = {i["id"]: ("supports" if n % 2 else ("related" if n % 4 == 0 else "inference")) for n, i in enumerate(items)}
    positives = sorted(i for i, label in labels.items() if label in bench.NOT_SUPPORTING)
    before = {i: (0.0 if i in positives else 1.0) for i in labels}  # every error flagged
    assert bench.regressions(items, labels, dict(before), before) == []
    worse = dict(before)
    lost = [positives[0], positives[1], positives[-1]]  # two Czech, one English: a net loss of 3 in all only
    for i in lost:
        worse[i] = 0.5
    found = bench.regressions(items, labels, worse, before)
    assert len(found) == 1 and found[0].startswith("all:") and all(i in found[0] for i in lost)
    two = {**before, positives[0]: 0.5, positives[1]: 0.5}
    assert bench.regressions(items, labels, two, before) == []  # within the run-to-run variation
    alarm = dict(before)
    alarm[next(i for i in labels if labels[i] == "supports")] = 0.0
    assert any("supported" in line for line in bench.regressions(items, labels, alarm, before))
    missing = dict(before)
    missing[positives[0]] = None
    assert any("without a verdict" in line for line in bench.regressions(items, labels, missing, before))

    metrics = bench.judge_metrics(items, labels, worse)
    assert metrics["all"]["not_supporting"] == 6 and metrics["all"]["true_flags"] == 3 and metrics["all"]["precision"] == 1.0
    assert metrics["cs"]["true_flags"] == 1 and metrics["en"]["true_flags"] == 2
    assert metrics["cs"]["by_label"]["supports"] == {"pairs": 3, "flagged": 0, "rate": 0.0, "ci": bench.wilson(0, 3)}
    assert bench.mcnemar({"a", "b"}, {"b", "c", "d"}, {"a", "b", "c", "d"}) == (1, 2, 1.0)
    boot = bench.section_bootstrap(items, labels, before, rounds=50)
    assert boot["all"]["recall"] == (1.0, 1.0)

    SRC = "13c7c9ca_38b8_4b7f_bb39_c6484f9635f5_analytical_efeae901"

    class Chunk:
        def __init__(self, cite_key, page, text):
            self.cite_key, self.source_id, self.page, self.slide, self.text = cite_key, SRC, page, None, text

    class Kb:
        chunks = [Chunk(f"kb_{SRC}_page_2_1", 2, "first"), Chunk(f"kb_{SRC}_page_2_2", 2, "second"), Chunk(f"kb_{SRC}_page_3_1", 3, "other")]

    assert bench.page_text(Kb(), f"kb_{SRC}_page_2_2") == "first\n\nsecond"
    assert bench.page_text(Kb(), f"kb_{SRC}_page_2") == "first\n\nsecond"  # a source-level page marker
    assert bench.page_text(Kb(), "kb_unknown") == "" and bench.page_text(None, f"kb_{SRC}_page_2_1") == ""


def test_bench_citation_support_regress_refuses_a_record_without_verdicts(tmp_path) -> None:
    """A recorded baseline without per-pair verdicts would make every run pass: refused."""
    bench = _load("bench_citation_support")
    items = [{"id": "a", "lang": "en", "section": "s", "sentence": "S.", "excerpt": "E.", "key": "k", "start": 0, "end": 2}]
    items_path, labels_path, expect = tmp_path / "set.jsonl", tmp_path / "labels.jsonl", tmp_path / "expected.json"
    bench.write_jsonl(items_path, items)
    bench.write_jsonl(labels_path, [{"id": "a", "label": "supports"}])
    expect.write_text(json.dumps({"metrics": {}}), encoding="utf-8")
    with pytest.raises(SystemExit, match="no verdicts"):
        bench.main(["regress", str(items_path), "--labels", str(labels_path), "--expect", str(expect), "--fake-llm"])



def test_bench_citation_support_throttle_guard_waits_once_then_stops() -> None:
    """Issue #461: the shared key's rule. The first 429 waits and sends the request once more;
    a second 429 stops the run, and every request after it fails without reaching the endpoint."""
    import asyncio

    import httpx

    bench = _load("bench_citation_support")
    answers = iter([429, 200, 429, 429])
    sent: list[int] = []

    class Endpoint(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            sent.append(1)
            return httpx.Response(next(answers))

    async def scenario() -> None:
        guard = bench.ThrottleGuard(Endpoint(), wait_s=0)
        async with httpx.AsyncClient(transport=guard) as client:
            assert (await client.post("http://gw/v1/chat/completions", content=b"{}")).status_code == 200
            assert guard.throttled == 1 and not guard.stopped
            with pytest.raises(bench.Throttled):
                await client.post("http://gw/v1/chat/completions", content=b"{}")
            assert guard.stopped and guard.throttled == 2
            calls = len(sent)
            with pytest.raises(bench.Throttled):
                await client.post("http://gw/v1/chat/completions", content=b"{}")
            assert len(sent) == calls  # stopped: nothing more reaches the endpoint

    asyncio.run(scenario())


def test_bench_citation_support_prompt_variant_compare_combine_and_split(tmp_path) -> None:
    """Issue #461: a judge prompt read from another pack root, judge configurations side by side
    with paired tests against a baseline, two judges that must both pass a pair, and a held-out split."""
    bench = _load("bench_citation_support")
    set_dir = REPO_ROOT / "scripts" / "bench_data" / "citation_support"
    items = bench.read_jsonl(set_dir / "set.jsonl")[:12]
    items_path = tmp_path / "items.jsonl"
    bench.write_jsonl(items_path, items)

    root = tmp_path / "pack"
    (root / "book").mkdir(parents=True)
    source = (REPO_ROOT / "engine" / "prompts" / "book" / "citation_support.md").read_text(encoding="utf-8")
    (root / "book" / "citation_support.md").write_text(source.replace("Role: citation checker", "Role: a strict citation checker"), encoding="utf-8")
    agent = bench.judge_agent(str(root))
    assert "a strict citation checker" in agent.messages({"claims": "1. Claim: x", "excerpts": "[E1]"})[0]["content"]
    assert bench.judge_agent(None) is None
    out = tmp_path / "variant.jsonl"
    assert bench.main(["score", str(items_path), "--method", "judge", "--fake-llm", "--prompt-root", str(root), "--out", str(out)]) == 0
    assert bench.read_jsonl(out)[0]["prompt"] == str(root)

    ids = [i["id"] for i in items]
    labels = {i: ("supports" if n % 3 else "related") for n, i in enumerate(ids)}
    labels_path = tmp_path / "labels.jsonl"
    bench.write_jsonl(labels_path, [{"id": i, "label": label} for i, label in labels.items()])

    def scores(name: str, verdicts: dict[str, str]) -> Path:
        path = tmp_path / f"{name}.jsonl"
        meta = {"method": "judge", "model": name, "effort": "none", "pairs": len(ids), "sections": 1,
                "requests": 1, "total_tokens": 120 * len(ids), "seconds": 1.2 * len(ids)}
        bench.write_jsonl(path, [meta, *({"id": i, "score": bench.JUDGE_SCORES[v], "verdict": v} for i, v in verdicts.items())])
        return path

    positives = [i for i in ids if labels[i] != "supports"]
    supports = [i for i in ids if labels[i] == "supports"]
    base = scores("base", {i: "supported" for i in ids} | {positives[0]: "unsupported"})
    # The candidate catches every error, one of them only as `partial`, and calls one supported pair `partial`.
    cand = scores("cand", {i: "supported" for i in ids} | {i: "unsupported" for i in positives[1:]}
                  | {positives[0]: "partial", supports[0]: "partial"})
    table = bench.compare(items, labels, base, [cand])
    row = next(line for line in table.splitlines() if line.startswith("| cand | unsupported | all |"))
    assert f"+{len(positives) - 1} -1" in row and "| 120 | 1.20 |" in row
    row = next(line for line in table.splitlines() if line.startswith("| cand | unsupported or partial | all |"))
    assert f"| 2/{len(ids)} (1) |" in row and f"+{len(positives) - 1} -0" in row and "+1 -0" in row

    both = bench.combine([base, cand])
    assert both[0]["requests"] == 2 and both[0]["total_tokens"] == 240 * len(ids)
    by_id = {r["id"]: r for r in both[1:]}
    assert by_id[positives[0]]["score"] == 0.0 and by_id[supports[0]]["score"] == 0.5 and by_id[supports[1]]["score"] == 1.0

    # Two stages: base's `partial`/`unsupported`/`supported` decide, cand judges what base calls `partial`.
    first = scores("first", {i: "supported" for i in ids} | {positives[0]: "unsupported", positives[1]: "partial", supports[0]: "partial"})
    rows = bench.cascade(first, cand, flags2=frozenset({"unsupported", "partial"}))
    by_id = {r["id"]: r for r in rows[1:]}
    assert by_id[positives[0]]["score"] == 0.0 and by_id[positives[0]]["stage"] == 1
    assert by_id[positives[1]]["score"] == 0.0 and by_id[positives[1]]["stage"] == 2  # cand: unsupported
    assert by_id[supports[0]]["score"] == 0.0  # cand: partial, flagged under the default stage-2 flags
    assert by_id[positives[2]]["score"] == 1.0  # base passed it: stage 2 never sees it
    assert rows[0]["cascade"]["stage2_share"] == round(2 / len(ids), 3)
    strict = {r["id"]: r for r in bench.cascade(first, cand, flags2=frozenset({"unsupported"}))[1:]}
    assert strict[supports[0]]["score"] == 1.0
    wider = {r["id"]: r for r in bench.cascade(first, cand, flags2=frozenset({"unsupported", "partial"}), also_when=cand)[1:]}
    assert wider[positives[2]]["score"] == 0.0 and wider[positives[2]]["stage"] == 2  # cand disagrees with base's pass

    split = tmp_path / "split.json"
    split.write_text(json.dumps({"ids": ids[:4]}), encoding="utf-8")
    assert [i["id"] for i in bench.select(items, split, "held")] == ids[:4]
    assert [i["id"] for i in bench.select(items, split, "dev")] == ids[4:]
    assert bench.select(items, None, "held") == items
    assert bench.main(["compare", str(items_path), "--labels", str(labels_path), "--baseline", str(base),
                       "--scores", str(cand), "--split", str(split), "--part", "held"]) == 0


def test_bench_citation_support_holdout_split_is_by_excerpt() -> None:
    """The held-out third of the labelled set keeps every excerpt cluster whole: no excerpt is
    cited both by a held-out pair and by a development pair."""
    bench = _load("bench_citation_support")
    set_dir = REPO_ROOT / "scripts" / "bench_data" / "citation_support"
    items = bench.read_jsonl(set_dir / "set.jsonl")
    held = set(json.loads((set_dir / "holdout.json").read_text(encoding="utf-8"))["ids"])
    assert held <= {i["id"] for i in items} and 50 <= len(held) <= 70
    assert not {i["excerpt"] for i in items if i["id"] in held} & {i["excerpt"] for i in items if i["id"] not in held}


def test_bench_citation_support_throttle_guard_pauses_every_request_and_never_sends_after_a_stop() -> None:
    """Two requests in flight both throttled count as one episode: both wait, then each is sent once
    more with the same body; a request throttled again stops the run, and the request still waiting
    fails without reaching the endpoint."""
    import asyncio

    import httpx

    bench = _load("bench_citation_support")
    bodies: list[bytes] = []
    answers = iter([429, 429, 200, 429])

    class Endpoint(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            bodies.append(request.content)
            await asyncio.sleep(0)
            return httpx.Response(next(answers))

    async def scenario() -> list:
        guard = bench.ThrottleGuard(Endpoint(), wait_s=0.01)
        async with httpx.AsyncClient(transport=guard) as client:
            results = await asyncio.gather(
                client.post("http://gw/v1/chat/completions", content=b"first"),
                client.post("http://gw/v1/chat/completions", content=b"second"),
                return_exceptions=True,
            )
            assert guard.stopped and guard.throttled == 2
            sent = len(bodies)
            with pytest.raises(bench.Throttled):
                await client.post("http://gw/v1/chat/completions", content=b"third")
            assert len(bodies) == sent
            return results

    results = asyncio.run(scenario())
    assert sorted(bodies[:2]) == [b"first", b"second"] and sorted(bodies[2:]) == [b"first", b"second"]
    assert sum(isinstance(r, httpx.Response) and r.status_code == 200 for r in results) == 1
    assert sum(isinstance(r, bench.Throttled) for r in results) == 1


def test_bench_citation_support_committed_scores_reproduce(tmp_path) -> None:
    """The committed two-stage files follow from their stage files, the held-out split from the set,
    and a published cell of docs/ENGINE_REWRITE.md A.9 from the committed score files."""
    bench = _load("bench_citation_support")
    root = REPO_ROOT / "scripts" / "bench_data" / "citation_support"
    items = bench.read_jsonl(root / "set.jsonl")
    assert bench.holdout(items) == json.loads((root / "holdout.json").read_text(encoding="utf-8"))["ids"]
    rows = bench.cascade(root / "scores" / "judge_qwen_low.jsonl", root / "scores" / "judge_deepseek_thinking.jsonl",
                         flags2=frozenset({"unsupported", "partial"}))
    committed = bench.read_jsonl(root / "scores" / "cascade" / "qwen_low__dsthink.jsonl")
    assert [(r["id"], r["score"]) for r in rows[1:]] == [(r["id"], r["score"]) for r in committed[1:]]
    labels = bench.read_labels(root / "labels.jsonl")
    table = bench.compare(items, labels, root / "scores" / "judge_qwen_none.jsonl", [root / "scores" / "cascade" / "qwen_low__dsthink.jsonl"])
    assert "| qwen_low__dsthink | unsupported | all | 59 | 0.95 (0.86-0.98) | 0.88 (0.77-0.94) |" in table
    out = tmp_path / "c.jsonl"
    assert bench.main(["cascade", str(root / "scores" / "judge_qwen_none.jsonl"), str(root / "scores" / "judge_glm54_none.jsonl"),
                       "--stage2-flags", "unsupported", "--out", str(out)]) == 0
    assert bench.read_jsonl(out)[0]["cascade"]["stage2_flags"] == ["unsupported"] and bench.read_jsonl(out)[0]["estimated"]
    assert bench.main(["combine", str(root / "scores" / "judge_qwen_none.jsonl"), str(root / "scores" / "judge_deepseek_none.jsonl"),
                       "--out", str(tmp_path / "b.jsonl")]) == 0
    with pytest.raises(SystemExit):
        bench.main(["compare", str(root / "set.jsonl"), "--labels", str(root / "labels.jsonl"),
                    "--baseline", str(out), "--scores", str(out), "--part", "held"])


def test_bench_citation_support_scores_the_engines_two_stage_check(tmp_path, monkeypatch) -> None:
    """Issue #461: `--rule engine` scores the check as a run configures it - two stages when they are
    switched on, each row with stage 1's verdict - and the single stage by default."""
    bench = _load("bench_citation_support")
    root = REPO_ROOT / "scripts" / "bench_data" / "citation_support"
    items = bench.read_jsonl(root / "set.jsonl")[:12]
    items_path, out = tmp_path / "items.jsonl", tmp_path / "s.jsonl"
    bench.write_jsonl(items_path, items)
    monkeypatch.setenv("AUTOGENBOOK_CITATION_CHECK_TWO_STAGE", "1")
    monkeypatch.setenv("AUTOGENBOOK_CITATION_CHECK_REASONING_EFFORT", "low")
    assert bench.main(["score", str(items_path), "--method", "judge", "--rule", "engine", "--fake-llm", "--out", str(out)]) == 0
    cost, *rows = bench.read_jsonl(out)
    assert cost["effort"] == "low" and cost["second"]["model"] == "deepseek-v4.1-flash-thinking" and cost["second"]["max_tokens"] == 8000
    assert all("first" in r and "detail" in r for r in rows)
    monkeypatch.delenv("AUTOGENBOOK_CITATION_CHECK_TWO_STAGE")  # the default: today's single stage
    assert bench.main(["score", str(items_path), "--method", "judge", "--rule", "engine", "--fake-llm", "--out", str(out)]) == 0
    cost, *rows = bench.read_jsonl(out)
    assert "second" not in cost and all("first" not in r for r in rows)

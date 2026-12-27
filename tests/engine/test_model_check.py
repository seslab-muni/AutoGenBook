"""The model-change check (`scripts/check_models.py`, E2): its verdict rules, and the whole command
against the deterministic fake (those are `bench`: deselected unless `--bench`, never in CI)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load():
    if "check_models" in sys.modules:
        return sys.modules["check_models"]
    spec = importlib.util.spec_from_file_location("check_models", REPO_ROOT / "scripts" / "check_models.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_models"] = module
    spec.loader.exec_module(module)
    return module


def test_a_measure_moves_within_its_noise_or_beyond_it() -> None:
    mc = _load()
    assert mc._num(0.8, 0.8, 0.05, higher_is_better=True, measure="m").state == "same"
    assert mc._num(0.8, 0.76, 0.05, higher_is_better=True, measure="m").state == "within noise"
    assert mc._num(0.8, 0.7, 0.05, higher_is_better=True, measure="m").state == "worse"
    assert mc._num(0.8, 0.9, 0.05, higher_is_better=True, measure="m").state == "better"
    assert mc._num(2, 4, 1, higher_is_better=False, measure="repairs").state == "worse"
    assert mc._num(None, 3, 0, higher_is_better=True, measure="m").state == "changed"


def test_the_verdict_of_a_role() -> None:
    mc = _load()
    finding = mc.Finding
    assert mc.verdict([finding("a", 1, 1, 0, "same")]) == "unchanged"
    # Output moving within its noise is what an unchanged model does.
    assert mc.verdict([finding("a", 1, 2, 1, "within noise"), finding("b", 3, 3, 1, "same")]) == "unchanged"
    # ... but several measures all drifting the worse way are a change.
    drifting = [finding("a", 1.0, 0.7, 0.34, "within noise", "worse"), finding("b", 0, 1, 1, "within noise", "worse")]
    assert mc.verdict(drifting) == "changed, within noise"
    assert mc._num(1.0, 0.7, 0.34, higher_is_better=True, measure="m").leaning == "worse"
    assert mc.verdict([finding("a", 1, 1, 0, "same"), finding("gateway: quantization", "fp8", "bf16", None, "changed")]) == (
        "changed, within noise"
    )
    assert mc.verdict([finding("a", 1, 2, 1, "within noise"), finding("b", 1, 3, 0, "better")]) == "changed, within noise"
    assert mc.verdict([finding("a", 1, 0, 0, "worse"), finding("b", None, None, None, "same")]) == "regressed"
    assert mc.verdict([finding("tiny book: 1 section(s) not in Czech", None, None, None, "failed")]) == "regressed"


def test_the_gateways_report_is_compared_on_its_stable_fields_only() -> None:
    mc = _load()
    before = {"model_source": "https://huggingface.co/Qwen/Qwen3.8-Flash-Next-FP8", "quantization": "fp8",
              "deployment_id": "029c", "system_fingerprint": "a", "probe_prompt_tokens": 30}
    now = dict(before, system_fingerprint="b")
    assert mc.identity_changes(before, now, unstable={"system_fingerprint"}) == []
    changed = mc.identity_changes(before, dict(now, quantization="bf16", deployment_id="3a18"), unstable={"system_fingerprint"})
    assert [f.measure for f in changed] == ["gateway (serving changed): deployment_id", "gateway (model changed): quantization"]
    # A probe that failed is a failed check, not six changed fields; nor is /model/info gone.
    failed = mc.identity_changes(dict(before, model_info_readable=True), {"probe_error": "HTTP 502"}, unstable=set())
    assert [f.state for f in failed] == ["failed", "changed"] and len(failed) == 2


def test_the_noise_two_recording_runs_measure() -> None:
    mc = _load()
    ident = {"m": {"deployment_id": "x", "system_fingerprint": "1", "probe_prompt_tokens": 30}}
    first = {"identity": ident, "vectors": {"e": [[1.0, 0.0], [0.0, 1.0]]},
             "retrieval": {"cs_book/cs": 0.5}, "book": {"page_budget_in_range": 1.0, "repairs": 1, "open_serious_issues": 2},
             "vision": {"facts": ["a", "b", "c"]}}
    second = {"identity": {"m": dict(ident["m"], system_fingerprint="2")}, "vectors": {"e": [[0.999, 0.01], [0.0, 1.0]]},
              "retrieval": {"cs_book/cs": 0.55}, "book": {"page_budget_in_range": 0.667, "repairs": 2, "open_serious_issues": 2},
              "vision": {"facts": ["a", "b"]}}
    judge = [{"verdicts": {"1": "now", "2": "tie", "3": "before"}}, {"verdicts": {"1": "now", "2": "now", "3": "before"}}]
    noise, unstable = mc.measure_noise(first, second, judge)
    assert unstable == ["system_fingerprint"]
    assert noise["retrieval"] == {"cs_book/cs": 0.05} and noise["repairs"] == 1 and noise["open_serious_issues"] == 0
    assert noise["page_budget_in_range"] == 0.333 and noise["vision_facts"] == 1
    assert (noise["judge_net"], noise["judge_agreement"]) == (1, 2)  # the larger of the two judgements
    assert 0.99 < noise["vector_min_cosine"] < 1.0
    # A field one run could not read is not "unstable" (it would never be compared again).
    second["identity"]["m"]["deployment_id"] = None
    assert mc.measure_noise(first, second, judge)[1] == ["system_fingerprint"]
    assert mc.gateway_gaps(first, {"identity": {"m": {"probe_error": "HTTP 429"}}}) == ["m: probe HTTP 429"]


def test_record_refuses_a_failed_measurement() -> None:
    mc = _load()
    good = {"citation": {"verdicts": {"a": 1.0}}, "vision": {"facts": ["year"]},
            "book": {"exit_code": 0, "sections_present": 3, "leaves": 3, "schema_failures": 0}}
    assert mc.measure_gaps(good, good, [{"verdicts": {"1": "tie"}, "failures": []}]) == []
    bad = {"citation": {"verdicts": {"a": None}}, "vision": {"error": "SchemaError", "facts": []},
           "book": {"exit_code": 1, "sections_present": 2, "leaves": 3, "schema_failures": 0}}
    english = dict(good, book=dict(good["book"], wrong_language_sections=1))  # a reference the judge must not use
    assert len(mc.measure_gaps(good, english, [])) == 1
    gaps = mc.measure_gaps(good, bad, [{"verdicts": {"1": "failed"}, "failures": ["1: SchemaError"]}])
    assert len(gaps) == 4 and all("second run" in g for g in gaps[:3]) and "judgement 1" in gaps[3]


def test_a_noise_band_is_never_less_than_one_unit() -> None:
    mc = _load()
    assert mc.band({"repairs": 0}, "repairs", 1) == 1
    assert mc.band({"repairs": 3}, "repairs", 1) == 3
    assert mc._num(0, 1, mc.band({}, "repairs", 1), higher_is_better=False, measure="repairs").state == "within noise"


def test_the_chart_facts_are_found_in_czech_and_english() -> None:
    mc = _load()
    cs = "Sloupcový graf „Studenti podle fakult (2025)“: Informatika 1 200, Přírodověda 900, Filozofie 600."
    en = "A bar chart of students by faculty in 2025: Informatics (1,200), Natural sciences (900) and Philosophy (600)."
    assert mc.chart_facts(cs) == set(mc.CHART_FACTS)
    assert mc.chart_facts(en) == set(mc.CHART_FACTS)
    assert mc.chart_facts("A blue diagram.") == set()


def test_the_roles_follow_the_deployments_settings() -> None:
    mc = _load()
    roles = mc.role_models({
        "AUTOGENBOOK_LLM_BASE_URL": "https://gateway.example/v1", "AUTOGENBOOK_LLM_MODEL": "qwen3.8-flash-next",
        "AUTOGENBOOK_LLM_MINI_MODEL": "deepseek-v4.1-flash", "AUTOGENBOOK_REVIEWER_REASONING_EFFORT": "low",
        "AUTOGENBOOK_LLM_REASONING_EFFORT": "none", "AUTOGENBOOK_VISION_MODEL": "qwen4.0-35b",
    })
    assert {r: roles[r]["model"] for r in roles} == {
        "writer": "qwen3.8-flash-next", "reviewer": "qwen3.8-flash-next", "judge": "kimi-k3.1-pro",
        "embeddings": "qwen3-embedding-4b", "vision": "qwen4.0-35b",
    }
    assert (roles["writer"]["effort"], roles["reviewer"]["effort"]) == ("none", "low")
    # The writer's own effort (issue #475) wins over the global one, for the writer only.
    own = mc.role_models({"AUTOGENBOOK_LLM_REASONING_EFFORT": "none", "AUTOGENBOOK_WRITER_REASONING_EFFORT": "Low"})
    assert (own["writer"]["effort"], own["reviewer"]["effort"]) == ("low", "none")
    # The two-stage citation check (issue #461, off by default) adds its stage 2 as a role of its own.
    two = mc.role_models({"AUTOGENBOOK_CITATION_CHECK_TWO_STAGE": "1"})
    assert two["citation_check_second"]["model"] == "deepseek-v4.1-flash-thinking" and two["citation_check_second"]["effort"] == "default"
    assert "api_key" not in json.dumps(roles)


async def test_the_check_stops_at_the_first_429() -> None:
    import httpx

    mc = _load()
    sent: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        return httpx.Response(429 if len(sent) == 1 else 200, json={})

    guard = mc.StopAt429(inner=lambda: httpx.MockTransport(answer))
    async with httpx.AsyncClient(transport=guard()) as http:
        assert (await http.get("https://gateway.example/v1/models")).status_code == 429
        with pytest.raises(mc.GatewayStopped):
            await http.get("https://gateway.example/v1/models")
    async with httpx.AsyncClient(transport=guard()) as other:  # every transport of the check
        with pytest.raises(mc.GatewayStopped):
            await other.post("https://gateway.example/v1/chat/completions")
    assert sent == ["/v1/models"] and guard.tripped == "gateway.example"


@pytest.mark.bench
def test_record_then_check_against_the_fake(tmp_path: Path) -> None:
    """The whole command: a baseline recorded twice over, a check that finds nothing, then a check that
    finds each kind of change it is meant to (a redeployed model, a regressed citation check, other
    embeddings, a vision model that names less)."""
    mc = _load()
    baseline, out = tmp_path / "baseline.json", tmp_path / "reports"
    assert mc.main(["record", "--fake-llm", "--baseline", str(baseline)]) == 0
    assert mc.main(["--fake-llm", "--baseline", str(baseline), "--out", str(out)]) == 0
    [report_path] = out.glob("model-check-*.json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["overall"] == "unchanged" and set(report["roles"]) == {"writer", "reviewer", "judge", "embeddings", "vision"}
    assert (out / report_path.name.replace(".json", ".md")).read_text(encoding="utf-8").startswith("# Model check")
    report_path.unlink()

    data = json.loads(baseline.read_text(encoding="utf-8"))
    writer = data["roles"]["writer"]["model"]
    data["identity"][writer]["deployment_id"] = "an-earlier-deployment"
    labels = _load_labels()
    for item_id in [i for i in data["citation"]["verdicts"] if labels.get(i) in {"related", "unrelated"}][:5]:
        data["citation"]["verdicts"][item_id] = 0.0  # the baseline flagged these: now they are missed
    embed = data["roles"]["embeddings"]["model"]
    data["vectors"][embed] = [[-x for x in vec] for vec in data["vectors"][embed]]
    data["vision"]["facts"] = sorted(mc.CHART_FACTS)
    baseline.write_text(json.dumps(data), encoding="utf-8")
    assert mc.main(["--fake-llm", "--baseline", str(baseline), "--out", str(out)]) == 1
    [report_path] = out.glob("model-check-*.json")
    roles = json.loads(report_path.read_text(encoding="utf-8"))["roles"]
    assert roles["writer"]["verdict"] == "changed, within noise"
    assert any("deployment_id" in f["line"] for f in roles["writer"]["findings"])
    assert roles["reviewer"]["verdict"] == "regressed"
    assert roles["embeddings"]["verdict"] == "changed, within noise"
    assert roles["vision"]["verdict"] == "regressed"
    assert roles["judge"]["verdict"] == "unchanged"


def _load_labels() -> dict[str, str]:
    path = REPO_ROOT / "scripts" / "bench_data" / "citation_support" / "labels.jsonl"
    rows = (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    return {row["id"]: row["label"] for row in rows}


def test_a_check_without_a_baseline_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    mc = _load()
    assert mc.main(["--fake-llm", "--baseline", str(tmp_path / "none.json"), "--out", str(tmp_path)]) == 2
    assert "record" in capsys.readouterr().err


class _CountingTransport:
    """The fake's transport, answering 429 at the `at`-th request (as a busy gateway would)."""

    def __init__(self, inner, at: int, counter: list[int]) -> None:
        self.inner, self.at, self.counter = inner, at, counter

    async def handle_async_request(self, request):  # noqa: ANN001, ANN201
        import httpx

        self.counter.append(1)
        if len(self.counter) == self.at:
            return httpx.Response(429, json={"error": "busy"})
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


@pytest.mark.bench
@pytest.mark.parametrize("at", [1, 40, 150])
def test_a_429_anywhere_stops_the_check_with_exit_3_and_nothing_recorded(tmp_path: Path, monkeypatch, at: int) -> None:
    import contextlib

    mc = _load()
    sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
    from fake_llm import FakeLLM

    fake, sent = FakeLLM(), []

    @contextlib.contextmanager
    def guarded(_enabled: bool):
        yield mc.StopAt429(inner=lambda: _CountingTransport(fake.transport(), at, sent))

    monkeypatch.setattr(mc, "_fake", guarded)
    baseline = tmp_path / "baseline.json"
    assert mc.main(["record", "--fake-llm", "--baseline", str(baseline)]) == 3
    assert not baseline.exists() and len(sent) == at  # nothing left after the 429


def test_a_writer_the_judge_finds_worse_regresses(monkeypatch) -> None:
    mc = _load()
    finals = {k: {"title": k, "summary": "", "target_words": 100, "language": "cs", "text": "x", "context": ""} for k in "123"}
    book = {"exit_code": 0, "leaves": 3, "sections_present": 3, "schema_failures": 0, "wrong_language_sections": 0,
            "citation_resolution_rate": 1.0, "page_budget_in_range": 1.0, "repairs": 0, "open_serious_issues": 0, "finals": finals}
    roles = {"writer": {"model": "w"}, "reviewer": {"model": "w"}, "judge": {"model": "j"}, "embeddings": {"model": "e"}}
    baseline = {"roles": roles, "identity": {}, "noise": {"judge_net": 0}, "book": book}
    now = {"roles": roles, "identity": {}, "vectors": {}, "book": dict(book)}
    monkeypatch.setattr(mc, "judge_pairs", lambda *_a, **_k: {"verdicts": {"1": "before", "2": "before", "3": "tie"}, "failures": []})
    assert mc.compare(baseline, now, {}, lambda: None)["writer"]["verdict"] == "regressed"  # 2 > the floor of 1
    monkeypatch.setattr(mc, "judge_pairs", lambda *_a, **_k: {"verdicts": {"1": "before", "2": "tie", "3": "tie"}, "failures": []})
    assert mc.compare(baseline, now, {}, lambda: None)["writer"]["verdict"] == "unchanged"  # 1: within the noise


@pytest.mark.bench
def test_one_request_in_flight_with_the_settings_a_real_check_uses(tmp_path: Path) -> None:
    import os

    mc = _load()
    sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
    from fake_llm import FakeLLM

    fake = FakeLLM()
    mc.record(mc.real_env(mc.fake_env(dict(os.environ))), fake.transport, tmp_path, set())
    assert fake.max_in_flight == 1 and len(fake.calls) > 100

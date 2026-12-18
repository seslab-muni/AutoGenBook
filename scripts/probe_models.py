"""Capability probe for the chat models of an OpenAI-compatible endpoint.

For each model: does it answer, what it routes to (LiteLLM `/v1/model/info`,
when the gateway exposes it), `json_schema` / `json_object` structured output,
whether `reasoning_effort` is accepted and what it changes, tool calling, image
input (a generated bar chart the model has to read), streaming time to first
token and output tokens/s on a ~600-token Czech writing task, and a short burst
of concurrent requests (any 429/503).

Usage (from the repo root; the usual LLM environment as for the engine):

    python scripts/probe_models.py                       # every chat model the endpoint lists
    python scripts/probe_models.py --models glm-5.3,kimi-k3.1-pro --out output/probe/x
    python scripts/probe_models.py --skip speed,burst    # the cheap checks only

The load is deliberately small: models are probed one after another, one
request at a time, except the burst (`--burst`, default 3 parallel requests).
Output: `report.md` + `report.json` under `--out` (default
`output/probe/<timestamp>/`).
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[1]

NON_CHAT_MODES = {"embedding", "rerank", "audio_transcription", "audio_speech", "image_generation", "evaluation", "moderation"}
THROTTLED = {429, 503}
CHECKS = ("basic", "json_schema", "json_object", "effort", "tools", "vision", "speed", "burst")

SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "paragraph": {"type": "string"}, "keywords": {"type": "array", "items": {"type": "string"}}},
    "required": ["title", "paragraph", "keywords"],
    "additionalProperties": False,
}
JSON_PROMPT = (
    "Napiš česky jeden odstavec (asi 80 slov) pro učebnici o tom, co je Turingův stroj. "
    "Vrať JSON s klíči title, paragraph a keywords (pole 3 klíčových slov)."
)
SPEED_PROMPT = (
    "Jsi autor vysokoškolské učebnice. Napiš česky souvislý výkladový text o rozsahu přibližně 450 slov "
    "na téma „Von Neumannova architektura a koncept programu uloženého v paměti“. Vysvětli hlavní části "
    "(procesor, paměť, řadič, vstup a výstup), proč bylo uložení programu v paměti zlomové a jaké má tato "
    "architektura omezení (von Neumannovo úzké hrdlo). Piš plynulými odstavci bez nadpisů a odrážek."
)
TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_source",
        "description": "Look up a bibliographic record by DOI.",
        "parameters": {"type": "object", "properties": {"doi": {"type": "string"}}, "required": ["doi"]},
    },
}
VISION_PROMPT = (
    "Describe this figure for a figure caption. State its title, how many bars there are, the label and "
    "colour of each bar, and which bar is tallest. Be factual and brief."
)


# ------------------------------------------------------------------ helpers
def endpoint() -> tuple[str, str]:
    base = (os.environ.get("AUTOGENBOOK_LLM_BASE_URL") or os.environ.get("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1").rstrip("/")
    key = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("AUTOGENBOOK_LLM_API_KEY") or "local"
    return base, key


def get_json(url: str, key: str, timeout: float = 30.0) -> Any:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def gateway_catalog(base: str, key: str) -> dict[str, dict[str, Any]]:
    """id -> {target, mode, source, context, vision_flag}: what LiteLLM says about each id.
    Empty when the gateway has no `/model/info` (not LiteLLM)."""
    out: dict[str, dict[str, Any]] = {}
    try:
        info = get_json(f"{base}/model/info", key).get("data") or []
    except Exception:  # noqa: BLE001 - optional metadata
        return out
    for entry in info:
        params, meta = entry.get("litellm_params") or {}, entry.get("model_info") or {}
        target = str(params.get("model") or "").removeprefix("hosted_vllm/")
        extra = params.get("extra_body") or {}
        if extra.get("chat_template_kwargs"):
            target += " " + json.dumps(extra["chat_template_kwargs"], separators=(",", ":"))
        router = params.get("complexity_router_config")
        if router:
            target = "router: " + ", ".join(f"{k.lower()}={'/'.join(v)}" for k, v in sorted((router.get("tiers") or {}).items()))
        out[entry["model_name"]] = {
            "target": target,
            "mode": meta.get("mode") or ("chat" if "chat" in (meta.get("capabilities") or []) else None),
            "capabilities": meta.get("capabilities"),
            "source": meta.get("model_source"),
            "quantization": meta.get("quantization"),
            "context": meta.get("context_size") or meta.get("max_input_tokens"),
            "max_output": extra.get("max_tokens"),
            "vision_flag": bool(meta.get("supports_vision")) or "multimodal" in (meta.get("capabilities") or []),
            "router": bool(router),
        }
    return out


def chart_png() -> bytes:
    """A small bar chart (title, three labelled coloured bars): what a figure mined from a PDF looks like."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (480, 320), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=20)
    except TypeError:  # Pillow < 10.1
        font = ImageFont.load_default()
    draw.text((140, 12), "Enrolment 2024", fill="black", font=font)
    draw.line((50, 280, 450, 280), fill="black", width=2)
    for x, h, colour, label in ((90, 120, "red", "Brno"), (210, 210, "green", "Praha"), (330, 70, "blue", "Ostrava")):
        draw.rectangle((x, 280 - h, x + 70, 280), fill=colour)
        draw.text((x + 5, 288), label, fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def vision_score(text: str) -> tuple[int, list[str]]:
    """How many of the chart's six facts the description gets right."""
    t = text.casefold()
    facts = {
        "title": "enrolment" in t or "enrollment" in t,
        "count": bool(re.search(r"\b(3|three|tři)\b", t)),
        "labels": all(city in t for city in ("brno", "praha", "ostrava")),
        "colours": all(c in t for c in ("red", "green", "blue")),
        "tallest": bool(re.search(r"praha[^.]{0,80}(tallest|highest|largest)|(tallest|highest|largest)[^.]{0,80}praha", t)),
        "year": "2024" in t,
    }
    return sum(facts.values()), [k for k, ok in facts.items() if not ok]


def _err(exc: BaseException) -> str:
    status = getattr(exc, "status_code", None)
    msg = str(getattr(exc, "message", "") or exc)
    return f"{status or type(exc).__name__}: {msg[:200]}"


def _usage(resp: Any) -> dict[str, int]:
    u = getattr(resp, "usage", None)
    if not u:
        return {}
    details = getattr(u, "completion_tokens_details", None)
    return {
        "prompt": int(u.prompt_tokens or 0),
        "completion": int(u.completion_tokens or 0),
        "reasoning": int(getattr(details, "reasoning_tokens", 0) or 0) if details else 0,
    }


def _reasoning_text(message: Any) -> str:
    return str(getattr(message, "reasoning_content", None) or getattr(message, "reasoning", None) or "")


# ------------------------------------------------------------------- checks
class Prober:
    def __init__(self, client: Any, model: str, max_tokens: int) -> None:
        self.client, self.model, self.max_tokens = client, model, max_tokens

    def call(self, messages: list[dict[str, Any]], *, retry: bool = True, **kwargs: Any) -> tuple[Any, float]:
        """One request; a 429/503 (the gateway's per-key parallel limit, a busy backend) is
        retried with backoff unless `retry` is off (the burst check counts them instead)."""
        kwargs.setdefault("max_tokens", self.max_tokens)
        for attempt in range(5 if retry else 1):
            started = time.perf_counter()
            try:
                resp = self.client.chat.completions.create(model=self.model, messages=messages, **kwargs)
                return resp, round(time.perf_counter() - started, 2)
            except Exception as exc:  # noqa: BLE001
                if not retry or getattr(exc, "status_code", None) not in THROTTLED or attempt == 4:
                    raise
                time.sleep(5 * 2**attempt)
        raise AssertionError("unreachable")

    def basic(self) -> dict[str, Any]:
        resp, wall = self.call([{"role": "user", "content": "Odpověz jedním slovem: jaké je hlavní město Česka?"}])
        msg = resp.choices[0].message
        return {
            "ok": "prah" in (msg.content or "").casefold(),
            "wall_s": wall,
            "served_model": getattr(resp, "model", None),
            "content": (msg.content or "")[:80],
            "reasoning_chars": len(_reasoning_text(msg)),
            "usage": _usage(resp),
            "finish": resp.choices[0].finish_reason,
        }

    def _structured(self, response_format: dict[str, Any]) -> dict[str, Any]:
        resp, wall = self.call([{"role": "user", "content": JSON_PROMPT}], response_format=response_format)
        content = resp.choices[0].message.content or ""
        try:
            data = json.loads(content)
            valid = isinstance(data, dict) and all(k in data for k in SCHEMA["required"]) and isinstance(data.get("keywords"), list)
        except ValueError:
            data, valid = None, False
        return {"ok": valid, "wall_s": wall, "usage": _usage(resp), "finish": resp.choices[0].finish_reason,
                "sample": content[:120] if not valid else ""}

    def json_schema(self) -> dict[str, Any]:
        return self._structured({"type": "json_schema", "json_schema": {"name": "Paragraph", "schema": SCHEMA, "strict": True}})

    def json_object(self) -> dict[str, Any]:
        return self._structured({"type": "json_object"})

    def effort(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for level in ("none", "low", "high"):
            try:
                resp, wall = self.call([{"role": "user", "content": "Kolik je 17 * 23? Odpověz jen číslem."}],
                                       extra_body={"reasoning_effort": level})
                msg = resp.choices[0].message
                out[level] = {"accepted": True, "wall_s": wall, "usage": _usage(resp),
                              "reasoning_chars": len(_reasoning_text(msg)), "correct": "391" in (msg.content or "")}
            except Exception as exc:  # noqa: BLE001
                out[level] = {"accepted": False, "error": _err(exc)}
        return out

    def tools(self) -> dict[str, Any]:
        resp, wall = self.call(
            [{"role": "user", "content": "Find the bibliographic record for DOI 10.1145/3442188.3445922."}],
            tools=[TOOL], tool_choice="auto",
        )
        calls = resp.choices[0].message.tool_calls or []
        args = {}
        if calls:
            try:
                args = json.loads(calls[0].function.arguments or "{}")
            except ValueError:
                args = {}
        return {"ok": bool(calls) and calls[0].function.name == "lookup_source" and "3442188" in str(args.get("doi", "")),
                "wall_s": wall, "calls": len(calls)}

    def vision(self, png: bytes) -> dict[str, Any]:
        url = "data:image/png;base64," + base64.b64encode(png).decode()
        resp, wall = self.call([{"role": "user", "content": [
            {"type": "text", "text": VISION_PROMPT},
            {"type": "image_url", "image_url": {"url": url}},
        ]}])
        text = resp.choices[0].message.content or ""
        score, missed = vision_score(text)
        return {"ok": score >= 5, "score": f"{score}/6", "missed": missed, "wall_s": wall, "usage": _usage(resp), "text": text[:400]}

    def speed(self, effort: str | None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"stream": True, "stream_options": {"include_usage": True}, "max_tokens": max(self.max_tokens, 6000)}
        if effort:
            kwargs["extra_body"] = {"reasoning_effort": effort}
        first_any = first_content = None
        chunks: list[str] = []
        usage: dict[str, int] = {}
        stream, opened = self.call([{"role": "user", "content": SPEED_PROMPT}], **kwargs)
        started = time.perf_counter() - opened  # the accepted request's start, not a throttled one's
        for chunk in stream:
            now = time.perf_counter()
            if chunk.usage:
                usage = _usage(chunk)
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if (delta.content or _reasoning_text(delta)) and first_any is None:
                first_any = now
            if delta.content:
                if first_content is None:
                    first_content = now
                chunks.append(delta.content)
        end = time.perf_counter()
        text = "".join(chunks)
        out_tokens = usage.get("completion") or 0
        gen_s = end - (first_any or started)
        return {
            "effort": effort or "default",
            "wall_s": round(end - started, 2),
            "ttft_s": round((first_any or end) - started, 2),
            "ttfc_s": round((first_content or end) - started, 2),
            "completion_tokens": out_tokens,
            "reasoning_tokens": usage.get("reasoning", 0),
            "tok_s": round(out_tokens / gen_s, 1) if out_tokens and gen_s > 0 else None,
            "words": len(text.split()),
            "sample": text[:160],
        }

    def burst(self, n: int) -> dict[str, Any]:
        def one(_: int) -> str:
            try:
                self.call([{"role": "user", "content": "Napiš jednu větu o počítačích."}], retry=False,
                          max_tokens=min(self.max_tokens, 1500))
                return "ok"
            except Exception as exc:  # noqa: BLE001
                return str(getattr(exc, "status_code", None) or type(exc).__name__)

        started = time.perf_counter()
        with ThreadPoolExecutor(n) as pool:
            statuses = list(pool.map(one, range(n)))
        return {"ok": all(s == "ok" for s in statuses), "statuses": statuses, "wall_s": round(time.perf_counter() - started, 2)}


def probe_model(client: Any, model: str, checks: set[str], *, max_tokens: int, burst: int, png: bytes,
                log: Callable[[str], None]) -> dict[str, Any]:
    p = Prober(client, model, max_tokens)
    result: dict[str, Any] = {"model": model}

    def run(name: str, fn: Callable[[], Any]) -> None:
        if name not in checks:
            return
        try:
            result[name] = fn()
        except Exception as exc:  # noqa: BLE001 - one failing check must not stop the probe
            result[name] = {"ok": False, "error": _err(exc)}
        log(f"  {model} {name}: {json.dumps(result[name], ensure_ascii=False)[:300]}")

    run("basic", p.basic)
    if not (result.get("basic") or {}).get("ok", "basic" not in checks) and "error" in (result.get("basic") or {}):
        return result  # does not answer at all: skip the rest
    run("json_schema", p.json_schema)
    run("json_object", p.json_object)
    run("effort", p.effort)
    run("tools", p.tools)
    run("vision", lambda: p.vision(png))
    if "speed" in checks:
        speeds = []
        efforts = [None] + [e for e in ("none", "low") if (result.get("effort") or {}).get(e, {}).get("accepted")]
        for effort in efforts:
            try:
                speeds.append(p.speed(effort))
            except Exception as exc:  # noqa: BLE001
                speeds.append({"effort": effort or "default", "error": _err(exc)})
            log(f"  {model} speed: {json.dumps(speeds[-1], ensure_ascii=False)[:300]}")
        result["speed"] = speeds
    run("burst", lambda: p.burst(burst))
    return result


# ------------------------------------------------------------------- report
def _mark(check: dict[str, Any] | None) -> str:
    if not check:
        return "-"
    if "error" in check:
        return "err " + str(check["error"]).split(":")[0]
    return "yes" if check.get("ok") else "no"


def render(results: list[dict[str, Any]], catalog: dict[str, dict[str, Any]], aliases: dict[str, str]) -> str:
    lines = [f"# Model probe ({datetime.now(timezone.utc).isoformat(timespec='seconds')})", ""]
    lines += ["| model | routes to | context | answers | json_schema | json_object | reasoning_effort (none/low/high) | tools | vision | burst |",
              "|---|---|---:|---|---|---|---|---|---|---|"]
    for r in results:
        cat = catalog.get(r["model"], {})
        eff = r.get("effort") or {}
        eff_s = "/".join(("ok" if (eff.get(k) or {}).get("accepted") else "rej") if eff else "-" for k in ("none", "low", "high"))
        vis = r.get("vision") or {}
        vis_s = _mark(vis) + (f" {vis['score']}" if "score" in vis else "")
        burst = r.get("burst") or {}
        lines.append(
            f"| {r['model']} | {cat.get('target') or '-'} | {cat.get('context') or '-'} | {_mark(r.get('basic'))} | "
            f"{_mark(r.get('json_schema'))} | {_mark(r.get('json_object'))} | {eff_s} | {_mark(r.get('tools'))} | {vis_s} | "
            f"{','.join(burst.get('statuses') or []) or _mark(burst)} |"
        )
    lines += ["", "Streaming, ~450-word Czech text (one request each):", "",
              "| model | effort | TTFT s | first content s | wall s | completion tok | reasoning tok | tok/s | words |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in results:
        for s in r.get("speed") or []:
            if "error" in s:
                lines.append(f"| {r['model']} | {s['effort']} | error: {s['error'][:60]} | | | | | | |")
                continue
            lines.append(f"| {r['model']} | {s['effort']} | {s['ttft_s']} | {s['ttfc_s']} | {s['wall_s']} | "
                         f"{s['completion_tokens']} | {s['reasoning_tokens']} | {s['tok_s']} | {s['words']} |")
    if aliases:
        lines += ["", "Aliases (same deployment as the model in the table):", ""]
        lines += [f"- `{a}` -> {t}" for a, t in sorted(aliases.items())]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    import openai

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--models", default=None, help="comma list; default: every chat model the endpoint lists, aliases answered once")
    parser.add_argument("--skip", default="", help=f"comma list of checks to skip ({', '.join(CHECKS)})")
    parser.add_argument("--max-tokens", type=int, default=4000, help="per request (thinking models need room to reason)")
    parser.add_argument("--burst", type=int, default=3, help="parallel requests in the burst check")
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)

    base, key = endpoint()
    client = openai.OpenAI(base_url=base, api_key=key, timeout=args.timeout, max_retries=0)
    catalog = gateway_catalog(base, key)
    listed = [m["id"] for m in get_json(f"{base}/models", key).get("data") or []]
    aliases: dict[str, str] = {}
    if args.models:
        models = [m.strip() for m in args.models.split(",") if m.strip()]
    else:
        # One probe per deployment: an id whose target is another listed id is an alias of it.
        chat = [m for m in listed if (catalog.get(m, {}).get("mode") or "chat") not in NON_CHAT_MODES and not catalog.get(m, {}).get("router")]
        chat = [m for m in chat if m != "all-proxy-models"]
        groups: dict[str, list[str]] = {}
        for m in chat:
            groups.setdefault(catalog.get(m, {}).get("target") or m, []).append(m)
        models = []
        for target, ids in sorted(groups.items()):
            # The id that names the deployment itself, else the most specific (longest) one.
            canonical = target if target in ids else max(ids, key=lambda i: (len(i), i))
            models.append(canonical)
            aliases.update({i: canonical for i in ids if i != canonical})
    checks = set(CHECKS) - {c.strip() for c in args.skip.split(",") if c.strip()}
    out_root = Path(args.out) if args.out else REPO_ROOT / "output" / "probe" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_root.mkdir(parents=True, exist_ok=True)
    png = chart_png()
    (out_root / "chart.png").write_bytes(png)

    def log(msg: str) -> None:
        print(msg, file=sys.stderr, flush=True)

    results = []
    for model in models:
        log(f"[probe] {model}")
        results.append(probe_model(client, model, checks, max_tokens=args.max_tokens, burst=args.burst, png=png, log=log))
        (out_root / "report.json").write_text(json.dumps({"results": results, "catalog": catalog, "aliases": aliases},
                                                         ensure_ascii=False, indent=2), encoding="utf-8")
    report = render(results, catalog, aliases)
    (out_root / "report.md").write_text(report, encoding="utf-8")
    print(report)
    log(f"[probe] report written to {out_root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

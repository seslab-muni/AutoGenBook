"""`python -m engine resolve-source <file> [--out record.json] [--no-bib-lookup]`.

Prints the `ResolveResult` as JSON. Lookups follow `AUTOGENBOOK_BIB_*`; the
LLM step runs when an LLM endpoint is configured (`AUTOGENBOOK_LLM_*` /
`OPENROUTER_API_KEY`, mini model) unless `--no-llm`. Exit 0 with a record,
3 when the result is `missing`, 2 for usage errors.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import IO, Sequence

import httpx

from engine.bibliography.resolve import Resolver, ResolveResult
from engine.config import bib_settings_from_env, llm_settings_from_env
from engine.errors import EngineError
from engine.events import MemorySink
from engine.retrieval.extract import SUPPORTED_EXTS
from engine.retrieval.ids import source_id_from_path
from engine.util.fs import atomic_write_json

EXIT_MISSING = 3


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m engine resolve-source",
        description="Resolve the bibliographic record (CSL-JSON) of one source file.",
    )
    p.add_argument("file", type=Path, help="PDF, DOCX, PPTX, MD or TXT source")
    p.add_argument("--out", type=Path, default=None, help="also write the result JSON here")
    p.add_argument("--id", default=None, help="CSL id of the record (default: the KB source id of the file name)")
    p.add_argument("--no-bib-lookup", action="store_true", help="no outbound lookups (env AUTOGENBOOK_BIB_LOOKUP=0)")
    p.add_argument("--no-llm", action="store_true", help="skip the LLM extraction step")
    return p


def main(
    argv: Sequence[str] | None = None,
    *,
    env: dict[str, str] | None = None,
    stdout: IO[str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    env = dict(os.environ) if env is None else env
    out = stdout or sys.stdout
    if not args.file.is_file() or args.file.suffix.lower() not in SUPPORTED_EXTS:
        print(f"resolve-source: not a supported source file: {args.file}", file=sys.stderr)
        return 2
    try:
        result = asyncio.run(_resolve(args, env, transport))
    except EngineError as exc:
        print(f"resolve-source: {exc}", file=sys.stderr)
        return exc.exit_code
    payload = result.to_json()
    if args.out is not None:
        atomic_write_json(args.out, payload)
    out.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return 0 if result.record is not None else EXIT_MISSING


async def _resolve(args: argparse.Namespace, env: dict[str, str], transport: httpx.AsyncBaseTransport | None) -> ResolveResult:
    from engine.llm.client import LLMClient
    from engine.llm.usage import UsageLedger

    settings = bib_settings_from_env(env, lookup=not args.no_bib_lookup)
    llm_settings = llm_settings_from_env(env)
    llm = None
    if not args.no_llm and (llm_settings.api_key or not llm_settings.is_openrouter):
        llm = LLMClient(llm_settings, ledger=UsageLedger(None), sink=MemorySink(), concurrency=1, transport=transport)
    record_id = args.id or source_id_from_path(Path(args.file.name))
    try:
        async with Resolver(settings, llm=llm, transport=transport) as resolver:
            return await resolver.resolve_file(args.file, id=record_id)
    finally:
        if llm is not None:
            await llm.aclose()

"""`python -m engine.figures <file> --out <dir> [--describe]`: mine one
source's figures (and describe them with the vision model).

Writes `<dir>/figures.json` and the figure images, and prints the manifest
summary as one JSON line (the API's worker reads it). `--describe` uses the
LLM environment (`AUTOGENBOOK_VISION_MODEL`, `AUTOGENBOOK_LLM_BASE_URL`,
`AUTOGENBOOK_LLM_API_KEY`, ...); without a vision model it is a no-op.
`--max-memory-mb` caps the process's address space before the file is opened
(a hostile or huge file then fails with MemoryError instead of exhausting the
machine). Only the soft limit is set, the hard one is kept: a helper the miner
starts that needs more (LibreOffice is launched with
`ulimit -S -v "$(ulimit -H -v)"`) can lift the soft limit it inherits."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Sequence

if TYPE_CHECKING:
    from engine.figures.mine import SourceFigures


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m engine.figures", description="Mine the figures of one source file.")
    parser.add_argument("file", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="directory for figures.json and the images")
    parser.add_argument("--root", type=Path, default=None, help="knowledge-base root the figure ids are relative to (default: the file's directory)")
    parser.add_argument("--cache-dir", type=Path, default=None, help="miner cache (default: AUTOGENBOOK_KB_EXTRACT_CACHE_DIR)")
    parser.add_argument("--force", action="store_true", help="ignore the cache")
    parser.add_argument("--max-figures", type=int, default=200)
    parser.add_argument("--no-office-render", action="store_true", help="never render PPTX/DOCX through LibreOffice")
    parser.add_argument("--describe", action="store_true", help="describe the figures with the vision model, if one is configured")
    parser.add_argument("--max-memory-mb", type=int, default=0, help="soft address-space limit of this process in MB (0: none; the hard limit is kept)")
    args = parser.parse_args(argv)
    # Imported here, after `start_engine_process` capped the native thread pools.
    from engine.figures.mine import MineOptions, mine_source, supported

    if args.max_memory_mb > 0:
        _limit_memory(args.max_memory_mb)
    path: Path = args.file.expanduser().resolve()
    if not path.is_file() or not supported(path):
        print(json.dumps({"error": f"not a supported file: {path.name}"}), file=sys.stderr)
        return 2
    cache = args.cache_dir or (Path(os.environ["AUTOGENBOOK_KB_EXTRACT_CACHE_DIR"]) if os.environ.get("AUTOGENBOOK_KB_EXTRACT_CACHE_DIR") else None)
    options = MineOptions(cache_dir=cache, force=args.force, max_figures=args.max_figures, office_render=not args.no_office_render)
    root = (args.root or path.parent).expanduser().resolve()
    result = mine_source(path, root, args.out.expanduser().resolve(), options)
    summary: dict[str, object] = {"source_id": result.source_id, "figures": len(result.figures), "from_cache": result.from_cache}
    warnings = list(result.warnings)
    if args.describe:
        described, disabled, tables = asyncio.run(_describe(result, cache, path))
        summary |= {"described": described, "describe_disabled": disabled, "tables": tables}
        if disabled:
            warnings.append(f"figure descriptions are off: {disabled}")
    summary |= {"kept": len(result.kept), "warnings": warnings}
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def _limit_memory(megabytes: int) -> None:
    """Set the soft RLIMIT_AS (never above the hard limit, which stays)."""
    import resource

    limit = megabytes * 1024 * 1024
    _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    if hard != resource.RLIM_INFINITY:
        limit = min(limit, hard)
    resource.setrlimit(resource.RLIMIT_AS, (limit, hard))


async def _describe(result: SourceFigures, cache: Path | None, source: Path) -> tuple[int, str, dict[str, object]]:
    from engine.config import llm_settings_from_env
    from engine.events import MemorySink
    from engine.figures.describe import FigureDescriber
    from engine.llm.client import LLMClient
    from engine.llm.usage import UsageLedger

    settings = llm_settings_from_env(dict(os.environ))
    if not settings.vision_model:
        return 0, "no vision model is configured", {}
    llm = LLMClient(settings, ledger=UsageLedger(None), sink=MemorySink(), concurrency=2)
    try:
        outcome = await FigureDescriber(llm, cache_dir=cache).describe(result, source=source)
    finally:
        await llm.aclose()
    tables = {"rebuilt": outcome.tables.rebuilt, "pictures": outcome.tables.pictures} if outcome.tables else {}
    return outcome.described + outcome.cached, outcome.disabled, tables


if __name__ == "__main__":
    from engine.process import start_engine_process

    start_engine_process()
    raise SystemExit(main())

"""`python -m engine.figures <file> --out <dir>`: mine one source's figures.

Writes `<dir>/figures.json` and the figure images, and prints the manifest
summary as one JSON line (the API's worker reads it)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Sequence

from engine.figures.mine import MineOptions, mine_source, supported


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m engine.figures", description="Mine the figures of one source file.")
    parser.add_argument("file", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="directory for figures.json and the images")
    parser.add_argument("--root", type=Path, default=None, help="knowledge-base root the figure ids are relative to (default: the file's directory)")
    parser.add_argument("--cache-dir", type=Path, default=None, help="miner cache (default: AUTOGENBOOK_KB_EXTRACT_CACHE_DIR)")
    parser.add_argument("--force", action="store_true", help="ignore the cache")
    parser.add_argument("--max-figures", type=int, default=200)
    parser.add_argument("--no-office-render", action="store_true", help="never render PPTX/DOCX through LibreOffice")
    args = parser.parse_args(argv)
    path: Path = args.file.expanduser().resolve()
    if not path.is_file() or not supported(path):
        print(json.dumps({"error": f"not a supported file: {path.name}"}), file=sys.stderr)
        return 2
    cache = args.cache_dir or (Path(os.environ["AUTOGENBOOK_KB_EXTRACT_CACHE_DIR"]) if os.environ.get("AUTOGENBOOK_KB_EXTRACT_CACHE_DIR") else None)
    options = MineOptions(cache_dir=cache, force=args.force, max_figures=args.max_figures, office_render=not args.no_office_render)
    root = (args.root or path.parent).expanduser().resolve()
    result = mine_source(path, root, args.out.expanduser().resolve(), options)
    print(json.dumps({
        "source_id": result.source_id, "figures": len(result.figures), "kept": len(result.kept),
        "from_cache": result.from_cache, "warnings": result.warnings,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

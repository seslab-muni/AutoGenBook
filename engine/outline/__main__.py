"""`python -m engine.outline FILE [--ext .docx] [--max-depth 3]`: parse an
outline file and print `{"nodes": [...], "warnings": [...]}` as JSON.

The API runs this in a child process with memory and time limits, so a
hostile upload (a zip bomb, a PDF that crashes pdfium) can take down only the
child. Exit status 2 means the file is not readable as an outline (the
message is on stderr); anything else non-zero is a crash.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from engine.outline.parse import OutlineParseError, parse_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m engine.outline", description=__doc__.splitlines()[0])
    parser.add_argument("file", type=Path)
    parser.add_argument("--ext", default=None, help="file type when the name has none, e.g. .docx")
    parser.add_argument("--max-depth", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        result = parse_file(args.file, args.max_depth, ext=args.ext)
    except OutlineParseError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    json.dump({"nodes": [node.to_json() for node in result.nodes], "warnings": result.warnings}, sys.stdout, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    from engine.process import start_engine_process

    start_engine_process()
    raise SystemExit(main())
